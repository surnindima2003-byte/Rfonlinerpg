"""Уровни гильдии: 30 мест у любой гильдии и 30 уровней, каждый даёт всем участникам немного характеристик.

Дизайн — docs/superpowers/specs/2026-11-28-guild-levels-design.md (решения владельца 28.11.2026).
Зеркало — game.html → gLevelBonus / upCost (сверяет test_guild_levels).

* атака, броня и прочность (доли к итоговым значениям): уровни 2–10 по +0,2%, 11–20 по +0,3%, 21–30 по +0,5%
  (на 30-м +9,8%);
* вехи: 5 — +3% опыта; 10 — +1% крита; 15 — +5% лома с врагов; 20 — +2% скорости атаки; 25 — ещё +3% опыта;
  30 — ещё +1% крита и +2% скорости атаки;
* переход n → n+1 стоит round(10 000 · n^1,7) лома из казны, округлённо до тысячи; выше 30 не улучшить.

Сервер помнит уровень гильдии игроков в сети (remember — из webserver.apply_guild) и расширяет свои пределы
ровно на их бонус: PvP (pvpguard), урон по боссам (bossguard), предел БМ рейтинга.
"""
SLOTS = 30
LEVEL_MAX = 30
STEPS = ((2, 10, 0.002), (11, 20, 0.003), (21, 30, 0.005))      # (с уровня, по уровень, прибавка за уровень)
MILESTONES = {5: {"xp": 0.03}, 10: {"crit": 1}, 15: {"scrap": 0.05}, 20: {"rate": 0.02},
              25: {"xp": 0.03}, 30: {"crit": 1, "rate": 0.02}}
KEYS = ("atk", "def", "hp", "crit", "rate", "xp", "scrap")


def _build():
    table, cur = [None], dict.fromkeys(KEYS, 0)
    for lv in range(1, LEVEL_MAX + 1):
        for lo, hi, step in STEPS:
            if lo <= lv <= hi:
                for k in ("atk", "def", "hp"):
                    cur[k] += step
        for k, v in MILESTONES.get(lv, {}).items():
            cur[k] += v
        table.append({k: round(v, 6) for k, v in cur.items()})
    return table


_TABLE = _build()
_lv = {}                         # uid -> уровень гильдии игрока в сети (нет записи — не в гильдии)


def clamp(level):
    """Уровень гильдии 1…30: мусор — 1, старые гильдии выше 30 (дешёвые старые цены) — 30."""
    try:
        return max(1, min(LEVEL_MAX, int(level)))
    except (TypeError, ValueError, OverflowError):
        return 1


def bonus(level):
    """Бонус участникам гильдии этого уровня: atk/def/hp/rate/xp/scrap — доли, crit — проценты."""
    return dict(_TABLE[clamp(level)])


def up_cost(level):
    """Цена улучшения с уровня level на level+1 (лом из казны); None — выше не улучшить."""
    level = clamp(level)
    if level >= LEVEL_MAX:
        return None
    return round(10_000 * level ** 1.7 / 1000) * 1000


def remember(uid, level):
    _lv[uid] = clamp(level)


def forget(uid):
    _lv.pop(uid, None)


def level_of(uid):
    """Уровень гильдии игрока в сети; 0 — не в гильдии (или ещё не загружено)."""
    return _lv.get(uid, 0)


def bonus_of(uid):
    return bonus(_lv[uid]) if uid in _lv else dict(_TABLE[1])


def dps_k(b):
    """Во сколько раз бонус гильдии поднимает наибольший честный урон в секунду (атака, скорость атаки, крит:
    сила крита в игре до ~3,1 — на каждый процент шанса крита урон растёт не больше чем на 2,5%)."""
    return (1 + b["atk"]) * (1 + b["rate"]) * (1 + b["crit"] * 0.025)


def bm_k(b):
    """Во сколько раз бонус гильдии может поднять боевую мощь (атака/броня/прочность по ≤9,8%, крит и скорость
    атаки в БМ складываются с весами ниже этого запаса)."""
    return 1 + b["atk"] + b["rate"] + b["crit"] / 100


def cleanup(online_ids):
    """Раз в минуту: ушедшие из сети (при входе уровень загрузится снова)."""
    for uid in [u for u in _lv if u not in online_ids]:
        _lv.pop(uid, None)
