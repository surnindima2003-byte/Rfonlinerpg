"""Общие мобы: у всех игроков в локации одни и те же мобы.

Раскладка мобов (номер, тип, место) в игре детерминирована: у всех телефонов номер N в локации —
один и тот же моб. Сервер хранит только то, что меняется: полученный урон, смерть и возрождение.

  телефон → сервер   {"t":"mhit", "loc", "h":[[номер, тип, урон], ...]}   (пачкой раз в ~150 мс)
  сервер → все в локации:
     {"t":"mhp",  "loc", "u":[[номер, hp, max], ...]}  — прочность изменилась (раз в тик мира)
     {"t":"mdie", "loc", "i", "by", "iid"}             — моб убит; by — кто нанёс больше всего урона
     {"t":"mres", "loc", "i"}                           — моб возродился
  сервер → вошедшему в локацию: {"t":"mstate", "loc", "dead":[[номер, сек]], "hp":[[номер, hp, max]]}

Движение и атаки: моба «ведёт» тот игрок, за которым он гонится (владелец). Его телефон считает
ИИ моба — путь, стены, удары по себе — и шлёт позицию; сервер пересылает её остальным, и они
видят того же моба в том же месте. Моб без владельца стоит (подземелье) или бродит по общему
для всех расписанию (поле), поэтому тоже совпадает у всех.
  телефон → сервер   {"t":"mctl", "loc", "i":[номера]}            — «моб гонится за мной», просьба вести
                     {"t":"mpos", "loc", "m":[[номер, x, y, угол, атак], ...]}  — только от владельца
  сервер → все в локации: {"t":"mown", "loc", "i", "uid"}  (uid 0 — владельца нет)
  сервер → каждому в локации свой {"t":"mmv", "loc", "m":[[номер, x, y, угол, атак, владелец], ...]}:
     как снимки игроков — мобы рядом (сетка, всё ближе NEAR гарантированно) каждый шаг, дальние раз в секунду
     (последние позиции). Раньше каждый шаг все движения уходили всем: при 100 игроках в одной локации
     ~185 КБ/с на игрока (tools/bench_server.py).

Лут и опыт получает тот, кто нанёс больше всего урона (а не «добивший»), — так нельзя
украсть чужого моба последним ударом. Его убийство сервер заранее отмечает в mobguard,
поэтому обычная выдача лута (items.process_kills) работает без изменений.
"""
import itertools
import math
import time

import json

import metrics
import mobguard
import pveguard
from config import NEAR_RADIUS

ARENA = {"arena_fear", "lobby", "tower"}      # на арене волны свои у каждого, в ангаре мобов нет
RESPAWN, RESPAWN_BOSS = 10, 300
RESPAWN_ELITE = 45                   # элитные пачки (el…) возвращаются не сразу — зал можно зачистить
REGEN_AFTER = 12                     # без ударов столько секунд — моб полностью восстанавливается
OWNER_STALE = 2.0                    # владелец не присылал позицию столько секунд — моб свободен
MAX_IDX = 5000

_mobs = {}                           # loc -> {номер: {...}}
_dirty = {}                          # loc -> set(номер) — прочность изменилась, разослать в тик
_own = {}                            # loc -> {номер: {"uid", "t", "x", "y", "a", "n", "type"}}
_moved = {}                          # loc -> set(номер) — позиция изменилась, разослать в тик
_iid = itertools.count(int(time.time()) % 100000 * 1000 + 7_000_000_000)


_budget = {}                         # uid -> [запас урона, время] — бюджет урона по общим мобам
LVL_GAP = 12                         # как в items.process_kills: моб сильнее предела уровня на 12+ не засчитывается

# Особые зоны со своими правилами (coop.py — залы «Сотрудничества»): префикс локации -> (allow, killed).
#   allow(loc, номер, тип) — можно ли сейчас бить этого моба (только текущий этап забега);
#   killed(loc, номер, тип, победитель, время) — моб убит (счётчик этапа).
# В таких зонах убитые мобы не возрождаются (до конца забега, потом reset), а моб выше уровня пилота на LVL_GAP
# урон всё равно получает: уровни этапов заданы событием (до 60), и без этого телефон «убивал» моба только у себя.
# Лут и опыт за такого моба items.process_kills по-прежнему не засчитает — правило LVL_GAP там не тронуто.
NO_RESPAWN = 6 * 3600
_rules = {}
# Особые мобы со своими правилами по префиксу типа (worldthrone.py — босс трона в Мире). У правила:
#   alive(loc, номер) — моб сейчас есть (босс ещё не вернулся — удары по нему не принимаются);
#   killed(loc, номер, моб, победитель, время, hub) -> (когда вернётся, поля для mdie, кому засчитать бой) —
#     у босса добыча не одному победителю, а каждому, кто снёс заметную долю прочности;
#   regen_after — через сколько секунд без ударов моб восстанавливается (у босса дольше: успеть вернуться после гибели).
_type_rules = {}


def set_rules(prefix, allow, killed):
    _rules[prefix] = (allow, killed)


def set_type_rule(prefix, rule):
    _type_rules[prefix] = rule


def _trule(typ):
    if isinstance(typ, str):
        for pre, r in _type_rules.items():
            if typ.startswith(pre):
                return r
    return None


def _rule(loc):
    if isinstance(loc, str):
        for pre, r in _rules.items():
            if loc.startswith(pre):
                return r
    return None


def reset(loc):
    """Забыть всё о мобах локации (новый забег в том же зале)."""
    for d in (_mobs, _dirty, _own, _moved):
        d.pop(loc, None)


def _mob(loc, i, typ):
    """Состояние моба номер i. None — такого моба здесь быть не может, или под этим номером другой моб.

    Тип присылает телефон, поэтому сервер проверяет, что такой моб вообще водится в этой локации
    (иначе можно «призвать» главаря подземелья в поле). Раньше другой тип под тем же номером сбрасывал моба
    на полную прочность — так можно было отнять чужого почти убитого моба. Теперь такие удары отбрасываются:
    раскладка мобов у всех телефонов одинаковая, честный клиент другой тип не пришлёт."""
    if mobguard.mob_level(typ, loc) is None:
        return None
    rule = _rule(loc)
    if rule and not rule[0](loc, i, typ):
        return None                                           # залы «Сотрудничества»: только текущий этап, свой тип
    m = _mobs.setdefault(loc, {}).get(i)
    if m is not None:
        return m if m["type"] == typ else None
    tr = _trule(typ)
    if tr and not tr.alive(loc, i):
        return None                                           # босс ещё не вернулся (например, после перезапуска сервера)
    hp = mobguard.mob_hp(typ)
    if hp is None:
        return None
    m = _mobs[loc][i] = {"type": typ, "hp": hp, "max": hp, "dmg": {}, "dead_until": 0, "last": 0}
    return m


def _take_budget(uid, lvl, dmg, now):
    """Сколько урона из dmg засчитать: не больше, чем игрок его уровня может нанести (как mobguard.on_hits).
    Без этого одно сообщение mhit убивало главаря целиком, а _kill ещё и записывал бой в mobguard как
    «виденный» — то есть обходил даже MOB_GUARD=on."""
    cap = mobguard.dps_cap(lvl)
    tokens, t0 = _budget.get(uid, (cap * mobguard.BUDGET_SECONDS, now))
    tokens = min(cap * mobguard.BUDGET_SECONDS, tokens + (now - t0) * cap)
    take = min(dmg, tokens)
    _budget[uid] = (tokens - take, now)
    if take < dmg:
        metrics.inc("mobs.budget_cut")
    return take


def on_hits(info, d, hub):
    """Удары одного игрока по общим мобам."""
    loc = d.get("loc")
    if loc != info.get("loc") or loc in ARENA or not isinstance(d.get("h"), list):
        return
    now = time.time()
    metrics.inc("mobs.hit_msgs")
    lvl = info.get("lvl_cap") or info.get("lvl") or 1          # уровень, подтверждённый сервером
    for h in d["h"][:60]:
        try:
            i, typ, dmg = int(h[0]), str(h[1])[:24], int(h[2])
        except (TypeError, ValueError, IndexError):
            continue
        if not 0 <= i < MAX_IDX or dmg <= 0:
            continue
        m = _mob(loc, i, typ)
        if m is None:
            metrics.inc("mobs.bad_type")
            continue
        if m["dead_until"] > now:
            continue
        if not info.get("admin") and mobguard.mob_level(typ, loc) > lvl + LVL_GAP and not _rule(loc):
            continue                                          # слишком сильный моб — его убийство всё равно не засчитают
        dmg = min(dmg, m["max"])                              # один пакет не больше полной прочности
        if not info.get("admin"):
            dmg = _take_budget(info["id"], lvl, dmg, now)
            if dmg <= 0:
                continue
        m["hp"] -= dmg
        m["last"] = now
        m["dmg"][info["id"]] = m["dmg"].get(info["id"], 0) + dmg
        _dirty.setdefault(loc, set()).add(i)
        if m["hp"] <= 0:
            _kill(loc, i, m, hub, now)


def cleanup(online_ids):
    """Раз в минуту: бюджет ушедших игроков не нужен."""
    for uid in [u for u in _budget if u not in online_ids]:
        _budget.pop(uid, None)


def on_claim(info, d, hub):
    """Моб погнался за игроком — отдаём его вести этому игроку, если у моба нет живого владельца."""
    loc = d.get("loc")
    if loc != info.get("loc") or loc in ARENA or not isinstance(d.get("i"), list):
        return
    now, own = time.time(), _own.setdefault(loc, {})
    for i in d["i"][:40]:
        try:
            i = int(i)
        except (TypeError, ValueError):
            continue
        if not 0 <= i < MAX_IDX:
            continue
        m = _mobs.get(loc, {}).get(i)
        if m and m["dead_until"] > now:
            continue
        o = own.get(i)
        if o and o["uid"] != info["id"] and now - o["t"] < OWNER_STALE:
            continue                                          # уже ведёт другой игрок
        if not o or o["uid"] != info["id"]:
            own[i] = {"uid": info["id"], "t": now, "x": None, "y": None, "a": 0, "n": 0}
            hub.to_loc(loc, {"t": "mown", "loc": loc, "i": i, "uid": info["id"]})
        else:
            o["t"] = now


def on_pos(info, d):
    """Позиции мобов от их владельца."""
    loc = d.get("loc")
    if loc != info.get("loc") or not isinstance(d.get("m"), list):
        return
    now, own, swings = time.time(), _own.get(loc, {}), 0
    for row in d["m"][:60]:
        try:
            i, x, y, a, n = int(row[0]), float(row[1]), float(row[2]), float(row[3]), int(row[4])
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(a)):
            continue                                          # "nan"/"inf" строкой: не рассылаем другим
        o = own.get(i)
        if not o or o["uid"] != info["id"]:
            continue                                          # чужого моба двигать нельзя
        if o.get("seen") and n > o.get("n", 0):
            swings += n - o.get("n", 0)                       # замахи моба на владельца с прошлого mpos (pveguard)
        o.update(t=now, x=max(0.0, min(8000.0, x)), y=max(0.0, min(8000.0, y)), a=round(a, 2), n=n, seen=True)
        _moved.setdefault(loc, set()).add(i)
    if swings:
        pveguard.on_swings(info, swings)


NEAR = NEAR_RADIUS if NEAR_RADIUS > 0 else 1300.0
_far = {}                               # loc -> {номер: (строка JSON, x, y, владелец)} — движения для дальних, раз в секунду


def _free(loc, i, hub):
    _far.get(loc, {}).pop(i, None)                     # иначе дальние позже получили бы его с прежним владельцем
    if _own.get(loc, {}).pop(i, None):
        hub.to_loc(loc, {"t": "mown", "loc": loc, "i": i, "uid": 0})


def _kill(loc, i, m, hub, now):
    winner = max(m["dmg"].items(), key=lambda kv: kv[1])[0]
    iid = next(_iid)
    rule, tr, extra, credit = _rule(loc), _trule(m["type"]), {}, [winner]
    if tr:
        dead_until, extra, credit = tr.killed(loc, i, m, winner, now, hub)
    else:
        dead_until = now + (NO_RESPAWN if rule else RESPAWN_BOSS if mobguard.is_boss(m["type"]) else RESPAWN_ELITE if m["type"].startswith("el") else RESPAWN)
    # засчитываем «виденный» бой победителю (у особых мобов — каждому, кому положена добыча),
    # чтобы его обычная заявка на убийство прошла проверку. Номер моба в бою — для добычи, которая зависит от места
    # (чертежи спотов Мира: mobguard.fight_idx); телефон его не подделает — бой записывает только сервер
    for uid in credit:
        fights = mobguard._fights.setdefault(uid, {})
        if len(fights) >= mobguard.MAX_FIGHTS:
            fights.pop(next(iter(fights)))
        fights[iid] = [m["type"], m["max"], now, now, i]
    m["dead_until"] = dead_until
    m["dmg"] = {}
    m["hp"] = m["max"]
    _dirty.get(loc, set()).discard(i)
    hub.to_loc(loc, {**extra, "t": "mdie", "loc": loc, "i": i, "by": winner, "iid": iid})
    _own.get(loc, {}).pop(i, None)
    _moved.get(loc, set()).discard(i)
    _far.get(loc, {}).pop(i, None)
    metrics.inc("mobs.shared_kill")
    if rule:
        rule[1](loc, i, m["type"], winner, now)


CELL = NEAR / 2                         # сетка: клетка в половину ближней зоны, соседство ±2 клетки — всё ближе NEAR
                                        # гарантированно приходит каждый шаг (как у снимков игроков), лишнего — немного


def _cell(x, y):
    return int(x // CELL), int(y // CELL)


def _send_moves(hub, loc, rows, slow):
    """Каждому в локации — «mmv». Обычный шаг: движения этого шага из соседних клеток сетки (клетка = NEAR/2,
    5×5 вокруг игрока). Сообщение собирается один раз на клетку, а не на игрока: проверка «моб × игрок» на 100
    игроках стоила ~11 мс на шаг. Медленный шаг (раз в секунду): всем — все накопленные движения. Свои мобы
    тоже приходят — телефон владельца их пропускает (uid === NET.id)."""
    far = _far.setdefault(loc, {})
    far.update(rows)
    conns = [c for c in hub.by_loc.get(loc, ()) if not getattr(c, "closing", False)]
    head = '{"t":"mmv","loc":' + json.dumps(loc) + ',"m":['
    if slow:
        if far and conns:
            text = head + ",".join(r[0] for r in far.values()) + "]}"
            for c in conns:
                c.push(text)
            metrics.inc("mobs.mmv_sent", len(conns))
        _far.pop(loc, None)
        return
    if not rows or not conns:
        return
    grid = {}
    for r in rows.values():
        grid.setdefault(_cell(r[1], r[2]), []).append(r[0])
    cache = {}
    for c in conns:
        me = c.info
        cell = _cell(me.get("x", 0) or 0, me.get("y", 0) or 0)
        text = cache.get(cell)
        if text is None:
            cx, cy = cell
            part = [f for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2) for f in grid.get((cx + dx, cy + dy), ())]
            text = cache[cell] = (head + ",".join(part) + "]}") if part else ""
        if text:
            c.push(text)
            metrics.inc("mobs.mmv_sent")


def tick(hub, slow=True):
    """Раз в тик мира: позиции ведомых мобов, прочность, возрождение, восстановление.
    slow — «медленный» шаг (раз в секунду): дальним игрокам уходят накопленные движения мобов."""
    now = time.time()
    for loc in set(_own) | (set(_far) if slow else set()):
        own = _own.get(loc, {})
        online = {c.uid for c in hub.by_loc.get(loc, ())}   # раньше any(...) по всем игрокам для каждого моба
        for i, o in list(own.items()):
            if now - o["t"] > OWNER_STALE or o["uid"] not in online:
                _free(loc, i, hub)                             # владелец ушёл, умер или отстал — моб свободен
        moved = _moved.pop(loc, None)
        rows = {}
        for i in moved or ():
            o = own.get(i)
            if o and o["x"] is not None:
                row = [i, round(o["x"], 1), round(o["y"], 1), o["a"], o["n"], o["uid"]]
                rows[i] = (json.dumps(row, separators=(",", ":")), row[1], row[2], o["uid"])
        if rows or slow:
            _send_moves(hub, loc, rows, slow)
        if not own:
            _own.pop(loc, None)
    for loc, mobs in list(_mobs.items()):
        if loc not in hub.by_loc:                            # в локации никого — состояние не нужно
            if all(m["dead_until"] <= now for m in mobs.values()):
                _mobs.pop(loc, None)
                _dirty.pop(loc, None)
                continue
        for i, m in list(mobs.items()):
            if m["dead_until"]:
                if m["dead_until"] <= now:
                    m["dead_until"] = 0
                    hub.to_loc(loc, {"t": "mres", "loc": loc, "i": i})
                    mobs.pop(i, None)
            elif m["hp"] < m["max"] and now - m["last"] > _regen_after(m["type"]) and not _rule(loc):   # монстры события не лечатся
                m["hp"], m["dmg"] = m["max"], {}
                _dirty.setdefault(loc, set()).add(i)
        dirty = _dirty.pop(loc, None)
        if dirty:
            u = [[i, max(0, int(mobs[i]["hp"])), mobs[i]["max"]] for i in dirty if i in mobs]
            if u:
                hub.to_loc(loc, {"t": "mhp", "loc": loc, "u": u})
            for i in dirty:                                    # полностью здоровых живых забываем
                m = mobs.get(i)
                if m and not m["dead_until"] and m["hp"] >= m["max"]:
                    mobs.pop(i, None)


def _regen_after(typ):
    tr = _trule(typ)
    return getattr(tr, "regen_after", REGEN_AFTER) if tr else REGEN_AFTER


def state(loc):
    """Снимок для игрока, только что вошедшего в локацию."""
    now = time.time()
    mobs = _mobs.get(loc, {})
    own = _own.get(loc, {})
    return {"t": "mstate", "loc": loc,
            "own": [[i, o["uid"], o["x"], o["y"]] for i, o in own.items() if o["x"] is not None],
            "dead": [[i, round(m["dead_until"] - now, 1)] for i, m in mobs.items() if m["dead_until"] > now],
            "hp": [[i, max(0, int(m["hp"])), m["max"]] for i, m in mobs.items() if not m["dead_until"] and m["hp"] < m["max"]]}
