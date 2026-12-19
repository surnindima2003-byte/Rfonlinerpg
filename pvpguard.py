"""Защита PvP и передвижения: сервер сам ведёт CP и прочность игроков в бою и проверяет скорость.

Раньше прочность в PvP считал только телефон жертвы: изменённый клиент мог просто не отнимать урон
(«бессмертие») и никогда не присылать pvp_dead. Теперь:

* Пределы. Прочность, CP и броня из сообщения pos ограничены сверху тем, что вообще возможно на
  подтверждённом сервером уровне при купленных паками очках навыка (таблицы HP_AB/DEF_AB по формуле игры).
* Бой. После первого удара игрок 10 секунд «в бою». Сервер сам вычитает урон из своих CP и прочности.
  Отчёты телефона в бою принимаются только вниз; рост прочности — лишь в пределах «бюджета лечения»
  (регенерация, ремкомплекты, подхил), CP в бою не восстанавливаются, как и в игре.
* Смерть. Если по расчёту сервера прочность кончилась, смерть засчитывается сервером, даже если телефон
  жертвы молчит. Урон по прочности сервер считает с запасом (HP_FACTOR): честный телефон всегда умирает
  раньше и сам сообщает о смерти, поэтому честных игроков сервер «раньше времени» не убивает.
* Скорость. Перемещение между двумя pos ограничено запасом пути (MOVE_RATE в секунду, MOVE_BURST на рывки
  и телепорт-умения). Переход между локациями, смерть и возрождение проверку сбрасывают.

Режимы (переменные окружения):
  PVP_GUARD  = on | shadow | off   (по умолчанию on)
  MOVE_GUARD = on | shadow | off   (по умолчанию shadow: сначала смотрим /metrics, потом включаем)
  LOC_GUARD  = on | shadow | off   (по умолчанию shadow) — вход в локацию и переподключение, см. ниже
В режиме shadow нарушения только считаются в метриках (pvpguard.*, moveguard.*, locguard.*).

Вход в локацию. Раньше смена локации сбрасывала проверку скорости и сервер принимал любые координаты:
«ушёл» в другую локацию, «вернулся» с нужными координатами — телепорт. Теперь в новую локацию честно попадают
только у её точки входа (ENTRY — зеркало buildLoc в game.html, сверяет test_loc_guard.py).
Переподключение. Раньше первое сообщение после входа принималось как есть: переподключился — оказался где угодно.
Теперь сервер помнит последнюю точку игрока RESUME_SEC секунд после отключения и продолжает проверку скорости с неё.
"""
import guildlevels
import logging
import math
import os
import time

from collections import deque

import metrics
from config import env_float      # пустая переменная в Railway не роняет сервер

PVP_MODE = os.getenv("PVP_GUARD", "on").strip().lower()
MOVE_MODE = os.getenv("MOVE_GUARD", "shadow").strip().lower()
LOC_MODE = os.getenv("LOC_GUARD", "shadow").strip().lower()
log = logging.getLogger("moveguard")

COMBAT_SEC = 10.0          # столько секунд после удара игрок считается в бою
HP_FACTOR = 0.55           # доля урона по прочности, которую сервер засчитывает (клиент режет урон пассивками до 45%)
# Броня режет удар в доле K/(K + броня), K = DEF_K × (40 + 8 × уровень жертвы) — зеркало game.html → pvpDefMult.
# Раньше броня вычиталась (−половина брони с удара) и при упоре удара в предел полностью гасила обычные удары.
DEF_K = 4


def def_mult(df, lvl):
    k = DEF_K * (40 + 8 * max(1, int(lvl or 1)))
    return k / (k + max(0.0, float(df or 0)))
MOVE_RATE = env_float("MOVE_RATE", 460)     # пикселей в секунду (быстрейший класс с бонусами ~300)
MOVE_BURST = env_float("MOVE_BURST", 650)   # запас на рывок (1150 px/с × 0,15 с) и телепорт 360

# Точки входа локаций — куда ставит робота buildLoc в game.html (сверяет test_loc_guard.py).
# Робота может немного сдвинуть от камня (pushOut), а напарника в «Сотрудничестве» — на 70 px: отсюда ENTRY_R.
ENTRY = {
    "lobby": [(800, 930)],                                                    # ангар (город)
    "scrapfields": [(1100, 1980)], "reactor_ruins": [(1100, 1980)], "iron_canyon": [(1100, 1980)],   # поля
    "sector1": [(210, 1510)], "sector2": [(210, 1510)],                       # подземелья: начало коридора (DG.corrY)
    "farm1": [(900, 960)], "season1": [(900, 960)],                           # крест: CROSS.C, CROSS.C + 60
    "arena_fear": [(650, 470)],                                               # «Страх»: FEAR.spawn
    "tower": [(140, 450)],                                                    # Кровавая башня
    "wboss": [(900, 1440)],                                                   # логово мирового босса: WBL.spawn
    "world": [(360, 1400)],                                                   # Мир: WORLD.spawn
}
ENTRY_PREFIX = {"elite": [(1300, 1150)], "coop": [(400, 2125)],               # экземпляры: ELITE.spawn, CPL.spawn
                "pvp": [(260, 550), (1540, 550)]}                             # арены PvP: базы команд (arena.BASE)
ENTRY_R = env_float("LOC_ENTRY_R", 300)
RESUME_SEC = env_float("LOC_RESUME_SEC", 120)
RESUME_SLACK = 3 * MOVE_RATE      # место выхода телефон запоминает раз в 3 с (rememberSpot): после сбоя — до 3 с пути
_last = {}                        # tg_id -> (loc, x, y, время отключения)


def entries(loc):
    """Точки входа локации или None, если локация неизвестна (тогда вход не проверяем)."""
    if loc in ENTRY:
        return ENTRY[loc]
    for pre, pts in ENTRY_PREFIX.items():
        if isinstance(loc, str) and loc.startswith(pre) and loc[len(pre):].isdigit():
            return pts
    return None


def nearest_entry(loc, x, y):
    pts = entries(loc)
    if not pts:
        return None
    return min(pts, key=lambda q: math.hypot(q[0] - x, q[1] - y))


def entry_ok(loc, x, y):
    q = nearest_entry(loc, x, y)
    return q is None or math.hypot(q[0] - x, q[1] - y) <= ENTRY_R


def remember(info):
    """Отключение: запомнить последнюю точку (на RESUME_SEC секунд) — переподключение продолжит проверку с неё."""
    if LOC_MODE == "off" or info.get("admin") or not info.get("mv"):
        return
    now = _now()
    if len(_last) > 20000:
        for k in [k for k, v in _last.items() if now - v[3] > RESUME_SEC]:
            del _last[k]
    _last[info["id"]] = (info.get("loc"), info.get("x", 0), info.get("y", 0), now)


def resume(info):
    """Подключение: если игрок отключился недавно, в режиме on продолжаем с его последней точки.
    В режиме shadow только запоминаем её, чтобы сравнить с первым сообщением (метрика locguard.resume_far)."""
    if LOC_MODE == "off" or info.get("admin"):
        return False
    r = _last.pop(info["id"], None)
    now = _now()
    if not r or now - r[3] > RESUME_SEC or r[0] is None:
        return False
    if LOC_MODE == "on":
        info["loc"], info["x"], info["y"] = r[0], r[1], r[2]
        info["mv"] = {"tok": MOVE_BURST + RESUME_SLACK, "t": now}
    else:
        info["resume_chk"] = r
    return True


def _entry_check(info, nx, ny, nloc, first):
    """Новая локация (или первое сообщение после входа): True — точку принимаем."""
    if LOC_MODE == "off":
        return True
    if first:
        r = info.pop("resume_chk", None)              # только shadow: как далеко от места отключения появился игрок
        if r and r[0] == nloc and math.hypot(nx - r[1], ny - r[2]) > MOVE_BURST + RESUME_SLACK:
            metrics.inc("locguard.resume_far")
            log.warning("Переподключение далеко от места выхода: uid=%s %s (%.0f, %.0f) → (%.0f, %.0f)",
                        info.get("id"), nloc, r[1], r[2], nx, ny)
        return True                                   # первое сообщение без запомненной точки — как раньше
    if entry_ok(nloc, nx, ny):
        return True
    metrics.inc("locguard.bad_entry")
    log.warning("Вход в локацию не у точки входа: uid=%s %s → %s (%.0f, %.0f)", info.get("id"), info.get("loc"), nloc, nx, ny)
    if LOC_MODE != "on":
        return True
    q = nearest_entry(nloc, nx, ny)
    info["x"], info["y"] = float(q[0]), float(q[1])  # сервер ставит робота к входу и шлёт телефону поправку
    return False

# Частота обычных ударов по пилотам. Наибольшая честная скорость атаки класса (ударов в секунду) со всем, что ускоряет,
# и самым сильным баффом скорости умения 10 уровня — считает tools/stat_caps.js (aps), сверяет test_pvp_caps.py.
# Раньше был один предел на всех — удар не чаще раза в 0,3 с (3,3 в секунду): сильный Снайпер с «Разгоном» честно
# бьёт до 6,7 раза в секунду, и сервер срезал его удары, а медленному Стражу читер мог ускорить удары почти вдвое.
APS_MAX = {"guard": 3.61, "reaper": 4.92, "sniper": 6.73, "techno": 3.27, "ghost": 4.57, "glyph": 4.12, "medic": 3.44, "-": 6.24}
APS_SLACK = 1.15           # запас на колебания времени (кадры, сеть)
HIT_BURST = 3.0            # удары, пришедшие пачкой после задержки сети, не теряются


def hit_rate_ok(info, now=None):
    """Обычный удар по пилоту не чаще, чем честно бьёт самый быстрый робот этого класса (ведро токенов в info)."""
    now = _now() if now is None else now
    rate = APS_MAX.get(info.get("cls") or "-", APS_MAX["-"]) * APS_SLACK * (1 + guildlevels.bonus_of(info.get("id"))["rate"])
    tok = min(HIT_BURST, info.get("hit_tok", HIT_BURST) + (now - info.get("hit_tt", now)) * rate)
    info["hit_tt"] = now
    if tok < 1:
        info["hit_tok"] = tok
        return False
    info["hit_tok"] = tok - 1
    return True


# Удары умениями по пилотам. Раньше сервер проверял только «не чаще раза в 0,8 с» и не знал перезарядок умений:
# изменённый телефон слал «Шоковый удар» каждые 0,8 с — урон ×4 без перерыва и оглушение, из которого не выйти.
# Для каждого класса — умения, которые бьют пилота: [самая короткая честная перезарядка (10 ур. умения и наибольшее
# сокращение перезарядки), оглушает, замедляет]. Считает tools/stat_caps.js (skills), сверяет test_pvp_caps.py.
SKILLS = {
    "guard": [[7.84, 1, 0], [5.92, 0, 1], [8.56, 1, 0]],
    "reaper": [[7.2, 0, 0], [8.56, 0, 1]],
    "sniper": [[4.56, 0, 0], [5.92, 0, 0]],
    "techno": [[2.04, 0, 0], [4.09, 1, 0]],
    "ghost": [[5.28, 0, 0], [7.84, 0, 1]],
    "glyph": [[8.02, 0, 1], [5.55, 0, 0]],
    "medic": [[4.56, 0, 0]],
}
SKILL_WIN = 30.0           # окно учёта: за 30 с честно — каждое умение раз в перезарядку и ещё раз в начале боя
SKILL_CD_SLACK = 0.95      # запас на колебания времени прихода сообщений


def _allowed(cds):
    return sum(int(SKILL_WIN // (cd * SKILL_CD_SLACK)) + 1 for cd in cds)


def skill_check(info, want_stun, want_slow, now=None):
    """Удар умением по пилоту: (принят, оглушение разрешено, замедление разрешено).
    За последние SKILL_WIN секунд ударов умениями (и отдельно оглушений, замедлений) не больше, чем честно позволяют
    перезарядки умений класса. Без класса умений нет."""
    now = _now() if now is None else now
    sk = SKILLS.get(info.get("cls") or "")
    if not sk:
        return False, False, False
    log = info.get("sk_log")
    if log is None:
        log = info["sk_log"] = deque()
    while log and now - log[0][0] > SKILL_WIN:
        log.popleft()
    if len(log) >= _allowed([x[0] for x in sk]):
        return False, False, False
    stun = bool(want_stun) and sum(1 for e in log if e[1]) < _allowed([x[0] for x in sk if x[1]])
    slow = bool(want_slow) and sum(1 for e in log if e[2]) < _allowed([x[0] for x in sk if x[2]])
    log.append((now, stun, slow))
    return True, stun, slow


_state = {}                # uid -> {"hp", "cp", "t", "heal", "heal_t"}


def _now():
    return time.monotonic()


# ---------- пределы ----------
# Честный максимум по формуле stat() из game.html (считает tools/stat_caps.js, сверяет test_pvp_caps.py).
# Для уровня L пара (a, b): прочность не больше a + b·u, где u — очки улучшения «Прочность». В a уже лучшее,
# что игрок может надеть и собрать: золотое +15 своего класса (и уникальный сет), комплект, полный кодекс, руны, лучшие дрон,
# артефакт, крылья, плащ, зелье, «Живучесть» 10 и «Монолит» 10 у Глифоносца (множители классов — на итог stat()).
# Сервер знает только уровень и купленные очки — остальное берётся по максимуму. Раньше предел шёл от предела
# боевой мощи: на 1 ур. 2 613 прочности и 392 брони (меньше, чем у честного игрока с кодексом), а на 30 ур.
# 32 000 прочности и 320 000 CP (больше любого честного).
HP_AB = [
    (7740, 98.987), (7773, 98.977), (7806, 98.977), (7841, 98.974), (9033, 100.927),
    (9071, 100.907), (9101, 100.927), (9138, 100.924), (9173, 100.91), (10697, 102.857),
    (10731, 102.867), (10765, 102.86), (10801, 102.857), (10837, 102.854), (12703, 104.804),
    (12737, 104.804), (12769, 104.807), (12807, 104.797), (12842, 104.807), (14953, 106.747),
    (14988, 106.737), (15026, 106.74), (15061, 106.74), (15095, 106.744), (17510, 108.687),
    (17545, 108.684), (17582, 108.68), (17619, 108.684), (17656, 108.677), (20386, 110.634),
    (20423, 110.627), (20462, 110.627), (20497, 110.627), (20536, 110.627), (23495, 112.574),
    (23536, 112.56), (23569, 112.574), (23610, 112.567), (23643, 112.574), (40817, 114.497),
    (40854, 114.51), (40888, 114.5), (40927, 114.504), (40961, 114.504), (40996, 116.444),
    (41031, 116.444), (41067, 116.45), (41102, 116.437), (41136, 116.444), (41175, 116.447),
]
DEF_AB = [
    (2926, 6.99), (2928, 6.994), (2930, 6.99), (2932, 6.994), (3019, 6.994),
    (3020, 6.997), (3023, 6.994), (3025, 6.994), (3028, 6.994), (3064, 6.99),
    (3065, 6.994), (3070, 6.994), (3073, 6.99), (3074, 6.994), (3183, 6.994),
    (3187, 6.997), (3189, 6.994), (3191, 6.99), (3193, 6.994), (3297, 6.994),
    (3299, 6.994), (3303, 6.994), (3306, 6.994), (3307, 6.994), (3416, 6.994),
    (3419, 6.994), (3422, 6.997), (3423, 6.997), (3426, 6.994), (3603, 6.99),
    (3605, 6.994), (3608, 6.99), (3609, 6.994), (3612, 6.994), (3732, 6.994),
    (3735, 6.997), (3740, 6.99), (3741, 6.994), (3744, 6.994), (5958, 8.04),
    (5959, 8.044), (5963, 8.037), (5965, 8.044), (5968, 8.044), (6011, 8.044),
    (6014, 8.044), (6017, 8.044), (6020, 8.044), (6021, 8.044), (6025, 8.047),
]
UP_MAX = 300                 # очков в одном улучшении («Прочность», «Броня», «CP»)
PTS_PER_LEVEL = 3           # очков навыка за уровень
CP_PER_POINT = 200           # улучшение «CP»: +200 за очко (раньше сервер его не учитывал и срезал CP)
PACK_PTS = {"p_std": 1, "p_elite": 5, "p_legend": 10, "p_epic": 20}   # очки навыка в паках магазина GRAM
CAP_SLACK = 1.03            # запас на округления в формулах игры
_pts = {}                   # uid -> очки, купленные паками (None/нет — ещё не загружены: предел по максимуму)
# Самоцветы Кодекса в таблицы не входят: сколько их сдано, сервер знает у каждого игрока сам (items.GEM_CX).
# Их плоский бонус к прочности и броне игра дальше умножает (класс, «Живучесть», руны, дрон, зелье) — наибольшие
# множители считает tools/stat_caps.js (gemK). Без сданных самоцветов пределы прежние, даже на 1 уровне.
GEM_K = (3.882, 2.683)
_gem = {}                   # uid -> (прочность, броня) — плоский бонус сданных самоцветов (items.gem_bonus)


def set_points(uid, n):
    _pts[uid] = max(0, int(n or 0))


def set_gems(uid, hp, df):
    """Бонус самоцветов игрока: загружается при входе в мир и меняется при сдаче в Кодекс."""
    _gem[uid] = (max(0, int(hp or 0)), max(0, int(df or 0)))


def add_pack(uid, pack):
    """Покупка пака: очки навыка из него сразу расширяют предел (иначе честный покупатель упёрся бы в него)."""
    if uid in _pts:
        _pts[uid] += PACK_PTS.get(pack, 0)


def points(lvl, bought):
    """Сколько очков игрок мог вложить в одно улучшение: 3 за уровень + купленные, не больше UP_MAX."""
    if bought is None:
        return UP_MAX
    return max(0, min(UP_MAX, PTS_PER_LEVEL * (max(1, lvl) - 1) + bought))


def caps(lvl, bought=None, gem=(0, 0)):
    """Наибольшие честные (прочность, CP, броня) на уровне lvl при bought купленных очках и плоском бонусе
    самоцветов gem = (прочность, броня)."""
    lvl = max(1, int(lvl or 1))
    L = min(len(HP_AB), lvl)                    # выше потолка уровней игры — как на последнем
    u = points(lvl, bought)
    a, b = HP_AB[L - 1]
    da, db = DEF_AB[L - 1]
    max_hp = int((a + b * u + GEM_K[0] * gem[0]) * CAP_SLACK) + 20
    max_def = int((da + db * u + GEM_K[1] * gem[1]) * CAP_SLACK) + 20
    return max_hp, max_hp * 10 + CP_PER_POINT * u, max_def


def sanitize(info, lvl):
    """Ограничить прочность, CP и броню из pos возможным на уровне игрока. Админов не трогаем."""
    if info.get("admin"):
        return
    bought = _pts.get(info.get("id"))
    max_hp, max_cp, max_def = caps(lvl, bought, _gem.get(info.get("id"), (0, 0)))
    # бонус уровня гильдии (до +9,8% прочности и брони на 30-м) — множитель к итогу в игре (guildlevels)
    g = guildlevels.bonus_of(info.get("id"))
    if g["hp"] or g["def"]:
        cp_part = max_cp - max_hp * 10
        max_hp = int(max_hp * (1 + g["hp"])) + 1
        max_def = int(max_def * (1 + g["def"])) + 1
        max_cp = max_hp * 10 + cp_part
    cp_extra = CP_PER_POINT * points(lvl, bought)
    info["mhp"] = max(1, min(info.get("mhp", 1), max_hp))
    info["mcp"] = max(1, min(info.get("mcp", 1), max_cp, info["mhp"] * 10 + cp_extra))
    info["hp"] = max(0, min(info.get("hp", 0), info["mhp"]))
    info["cp"] = max(0, min(info.get("cp", 0), info["mcp"]))
    if info.get("df") is None:
        info["df_eff"] = max_def                 # старый клиент не присылает броню — считаем по максимуму (урон меньше)
    else:
        info["df_eff"] = max(0, min(int(info["df"]), max_def))


# ---------- бой ----------
def in_combat(uid):
    st = _state.get(uid)
    return bool(st) and _now() - st["t"] < COMBAT_SEC


def combat_left(uid):
    """Сколько секунд игрок ещё «в бою» после последнего удара по нему (0 — не в бою)."""
    st = _state.get(uid)
    return max(0.0, COMBAT_SEC - (_now() - st["t"])) if st else 0.0


def _heal_budget(st, mhp):
    """Запас лечения: копится (20 + 5% прочности) в секунду, не больше 200 + 25% прочности."""
    now = _now()
    cap = 200 + 0.25 * mhp
    st["heal"] = min(cap, st["heal"] + (now - st["heal_t"]) * (20 + 0.05 * mhp))
    st["heal_t"] = now
    return st["heal"]


CP_CREDIT_SEC = 3.0         # столько секунд сервер принимает рост CP от полученного лечения (см. heal)


def _cp_credit(st):
    return st.get("cpc", 0.0) if _now() - st.get("cpc_t", 0.0) < CP_CREDIT_SEC else 0.0


def on_report(info):
    """Вызывать после разбора pos. В бою отчёт телефона принимается только в пределах правил."""
    uid = info["id"]
    if not in_combat(uid):
        _state.pop(uid, None)
        return
    st = _state[uid]
    mhp = info.get("mhp", 1)
    rep_hp, rep_cp = info.get("hp", 0), info.get("cp", 0)
    if rep_hp <= st["hp"]:
        st["hp"] = rep_hp                        # честный телефон обычно показывает меньше — верим
    else:
        grow = min(rep_hp - st["hp"], _heal_budget(st, mhp))
        st["heal"] -= grow
        st["hp"] += grow
        if rep_hp - st["hp"] > 1:
            metrics.inc("pvpguard.hp_clamped")
    # CP в бою растут только от лечения: в 10 раз больше прироста прочности (баланс 4 сезона)
    healed = max(0.0, st["hp"] - st.get("hp_prev", st["hp"]))
    if rep_cp > st["cp"]:
        credit = _cp_credit(st)
        grow = min(rep_cp - st["cp"], healed * 10 + credit)
        st["cpc"] = credit - max(0.0, grow - healed * 10)
        st["cp"] += grow
    else:
        st["cp"] = rep_cp
    st["hp_prev"] = st["hp"]
    st["hp"] = min(st["hp"], mhp)
    info["hp"], info["cp"] = int(st["hp"]), int(st["cp"])


def on_hit(victim, dmg):
    """Сервер вычитает удар из своих CP и прочности жертвы. Возвращает True, если по его расчёту это смерть."""
    uid = victim["id"]
    now = _now()
    st = _state.get(uid)
    if not st or now - st["t"] >= COMBAT_SEC:
        st = _state[uid] = {"hp": float(victim.get("hp", 0)), "cp": float(victim.get("cp", 0)), "t": now,
                            "heal": 150 + 0.1 * victim.get("mhp", 1), "heal_t": now}   # запас на ремкомплект в начале боя
    st["t"] = now
    eff = max(1.0, dmg * def_mult(victim.get("df_eff", 0), victim.get("lvl", 1)))
    absorbed = min(st["cp"], eff)
    st["cp"] -= absorbed
    st["hp"] -= (eff - absorbed) * HP_FACTOR
    victim["cp"], victim["hp"] = int(max(0, st["cp"])), int(max(0, st["hp"]))
    if st["hp"] <= 0:
        metrics.inc("pvpguard.server_death")
        return PVP_MODE == "on"
    return False


def heal(uid, amount, mhp, mcp=0, cp_k=10):
    """Лечение Ремонтника сервер видит сам: добавляем к своей прочности и к CP (от союзника ×10, себе в PvP ×1 —
    как healCP на телефоне). Раньше добавлялась только прочность, а она в бою почти всегда полная (удары сначала
    съедают CP), поэтому лечение в PvP сервер не засчитывал и мог «убить» вылеченного раньше, чем он погиб у себя."""
    st = _state.get(uid)
    if not st or amount <= 0:
        return
    grow = max(0.0, min(float(amount), float(mhp) - st["hp"]))
    st["hp"] += grow
    st["hp_prev"] = st.get("hp_prev", st["hp"] - grow) + grow   # этот прирост уже засчитан — on_report не удвоит CP
    gain = float(amount) * cp_k
    st["cp"] += gain
    if mcp and mcp > 0:
        st["cp"] = min(float(mcp), st["cp"])
    # Отчёт телефона может прийти раньше, чем телефон узнал о лечении: тогда сервер опустит CP до отчёта,
    # а следующий отчёт (уже с лечением) примет только в пределах этого «кредита» (живёт CP_CREDIT_SEC).
    st["cpc"] = _cp_credit(st) + gain
    st["cpc_t"] = _now()


def clear(uid):
    _state.pop(uid, None)


# ---------- скорость ----------
def check_move(info, nx, ny, nloc, ndead):
    """True — перемещение правдоподобно. Состояние хранится в info["mv"]."""
    if MOVE_MODE == "off" or info.get("admin"):
        return True
    now = _now()
    mv = info.get("mv")
    # Запас сбрасывается только при смене локации. Раньше его сбрасывала и смена флага dead, который присылает
    # телефон: чередуя dead, можно было телепортироваться в любую точку даже при MOVE_GUARD=on.
    # Честному клиенту это не мешает: погибший робот стоит на месте, а возрождается уже в ангаре (смена локации).
    if not mv or nloc != info.get("loc"):
        info["mv"] = {"tok": MOVE_BURST, "t": now}
        return _entry_check(info, nx, ny, nloc, first=not mv)
    mv["tok"] = min(MOVE_BURST, mv["tok"] + (now - mv["t"]) * MOVE_RATE)
    mv["t"] = now
    dist = math.hypot(nx - info.get("x", nx), ny - info.get("y", ny))
    if dist <= mv["tok"]:
        mv["tok"] -= dist
        return True
    metrics.inc("moveguard.too_fast")
    if MOVE_MODE != "on":
        mv["tok"] = 0
        return True
    return False


def cleanup():
    now = _now()
    for uid in [u for u, st in _state.items() if now - st["t"] > COMBAT_SEC * 3]:
        _state.pop(uid, None)
