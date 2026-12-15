"""Очки сезона и задания сезона (как «Сезон 4» в Liberty, в нашем стиле).

Очки начисляет только сервер — по событиям, которые он видит сам: убийства (подтверждённые
пачки убийств), сообщения чата, покупки и продажи на маркете. Кнопка не нужна: задание
выполнено — очки начислены сразу, игроку приходит уведомление.

Сезон длится месяц: начинается 1-го числа в 18:00 МСК и заканчивается 1-го числа следующего
месяца в 18:00 МСК. Ежедневные задания сбрасываются в 00:00 МСК, недельные — в понедельник.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from aiohttp import web
from sqlalchemy import select

import metrics
from db import SessionLocal
from models import GramTx, SeasonPts

log = logging.getLogger("season")
MSK = timezone(timedelta(hours=3))

# id, раздел, название, нужно, очков, счётчик. Недельные «убить»: 25 000 (решение владельца 28.11; было 100 000 —
# при пределе сервера 2,5 убийства/с это минимум 11 часов непрерывного боя на одно задание)
TASKS = [
    ("perm_mbuy", "perm", "Покупка на маркете — за каждый GRAM", 1, 10, "mbuy"),
    ("d_chat", "day", "Отправить 10 сообщений в игровой чат", 10, 30, "chat"),
    ("d_mbuy", "day", "Купить на маркете на 3 GRAM", 3, 100, "mbuy"),
    ("d_msell", "day", "Продать на маркете на 3 GRAM", 3, 100, "msell"),
    ("w_f1", "week", "Убить 25 000 монстров в Нижних цехах (1 этаж)", 25000, 300, "kill_f1"),
    ("w_f2", "week", "Убить 25 000 монстров в Глубинных цехах (2 этаж)", 25000, 300, "kill_f2"),
    ("w_farm", "week", "Убить 25 000 монстров в полях (фарм-зоны)", 25000, 300, "kill_farm"),
    ("w_pot", "week", "Выпить зелье силы 10 раз", 10, 50, "pot_atk"),
    ("w_tower", "week", "Участвовать в Кровавой башне 3 раза", 3, 200, "tower"),
    ("w_boss", "week", "Ударить мирового босса 3 раза", 3, 200, "wboss"),
]
SOON = set()                       # события ещё не открыты — задание видно, но пока недоступно
FIELDS = {"scrapfields", "reactor_ruins", "iron_canyon", "farm1", "season1", "world"}   # фарм-зоны, сезонная зона и Мир идут в «убить в полях»
POT_GAP = 9 * 60                                # зелье действует 10 минут — засчитываем не чаще раза в 9 минут

_st = {}                                         # uid -> состояние сезона (в памяти, сбрасывается в базу раз в 20 с)
_dirty = set()
_push = None


def now_msk():
    return datetime.now(MSK)


def season_key(dt=None):
    dt = dt or now_msk()
    start = dt.replace(day=1, hour=18, minute=0, second=0, microsecond=0)
    if dt < start:
        dt = (dt.replace(day=1) - timedelta(days=1))
    return f"{dt.year}-{dt.month:02d}"


def season_end(key):
    y, m = map(int, key.split("-"))
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return int(datetime(y, m, 1, 18, 0, tzinfo=MSK).timestamp())


def day_key(dt=None):
    return (dt or now_msk()).strftime("%Y-%m-%d")


def week_key(dt=None):
    dt = dt or now_msk()
    return (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d")


def _period(st, scope):
    """Счётчики дня/недели: при смене дня или недели обнуляются."""
    key = day_key() if scope == "day" else week_key() if scope == "week" else "all"
    box = st["data"].setdefault(scope, {})
    if box.get("key") != key:
        box.clear()
        box["key"] = key
    box.setdefault("c", {})
    box.setdefault("done", [])
    return box


async def _load(uid):
    key = season_key()
    st = _st.get(uid)
    if st and st["season"] == key:
        return st
    if st and uid in _dirty:
        # сезон сменился, а очки прошлого ещё в памяти: сначала записать их. Раньше состояние сразу заменялось
        # новым сезоном — очки последних секунд перед 18:00 МСК (до 20 с) терялись, а это могло стоить места в рейтинге
        try:
            await flush()
        except Exception:
            log.exception("сезон: не удалось записать очки прошлого сезона uid=%s", uid)
        cur = _st.get(uid)
        if cur and cur["season"] == key:
            return cur
    async with SessionLocal() as s:
        row = (await s.execute(select(SeasonPts).where(SeasonPts.tg_id == uid, SeasonPts.season == key))).scalar_one_or_none()
    st = {"season": key, "pts": row.pts if row else 0, "data": json.loads(row.data or "{}") if row else {},
          "pts_t": (getattr(row, "pts_t", 0) or 0) if row else 0}
    # Пока шёл запрос к базе, другое событие этого игрока (чат, убийство) могло уже загрузить и изменить
    # его очки. Раньше их состояние здесь перезаписывалось свежим из базы — прибавка терялась. Берём уже
    # загруженное (между проверкой и записью нет await, поэтому гонки тут нет).
    cur = _st.get(uid)
    if cur and cur["season"] == key:
        return cur
    _st[uid] = st
    return st


async def add(uid, counter, amount=1):
    """Событие для заданий: counter — chat, mbuy, msell, kill_f1, kill_f2, kill_farm, pot_atk."""
    if not uid or amount <= 0:
        return
    try:
        st = await _load(uid)
    except Exception:
        log.exception("сезон: не удалось загрузить очки uid=%s", uid)
        return
    gained, names = 0, []
    for tid, scope, title, need, pts, ctr in TASKS:
        if ctr != counter or ctr in SOON:
            continue
        box = _period(st, scope)
        c = box["c"]
        c[tid] = round(c.get(tid, 0) + amount, 4)
        if scope == "perm":                     # постоянное: очки за каждую целую единицу
            paid = box.setdefault("paid", {}).get(tid, 0)
            whole = int(c[tid] // need)
            if whole > paid:
                gained += (whole - paid) * pts
                box["paid"][tid] = whole
        elif tid not in box["done"] and c[tid] >= need:
            box["done"].append(tid)
            gained += pts
            names.append(title)
    _dirty.add(uid)
    if gained:
        st["pts"] += gained
        st["pts_t"] = int(time.time())
        metrics.inc("season.pts", gained)
        if _push:
            text = ("Задание сезона: " + names[0] + f" · +{gained} очков") if names else f"+{gained} очков сезона"
            try:
                await _push(uid, {"t": "spts", "pts": st["pts"], "gain": gained, "text": text})
            except Exception:
                pass


# Защита от «стирки» на маркете: два своих аккаунта гоняют один лот туда-обратно, платя только 5% комиссии,
# и набирают очки в рейтинг с призами в USDT. В задания идёт не больше PAIR_CAP GRAM в день с одним и тем же
# контрагентом (отдельно для покупки и продажи) — дневные задания «на 3 GRAM» выполняются как раньше.
PAIR_CAP = 3.0


async def add_trade(buyer, seller, amount):
    """Сделка на маркете: покупателю — mbuy, продавцу — msell, с лимитом на пару в день."""
    if not buyer or not seller or buyer == seller or amount <= 0:
        return
    for uid, other, ctr in ((buyer, seller, "mbuy"), (seller, buyer, "msell")):
        try:
            st = await _load(uid)
        except Exception:
            log.exception("сезон: не удалось загрузить очки uid=%s", uid)
            continue
        pairs = _period(st, "day").setdefault("pair", {})        # обнуляется вместе с днём
        key = f"{ctr}:{other}"
        used = pairs.get(key, 0)
        take = round(max(0.0, min(amount, PAIR_CAP - used)), 4)
        if take <= 0:
            continue
        pairs[key] = round(used + take, 4)
        await add(uid, ctr, take)


def kill_counter(loc):
    return "kill_f1" if loc == "sector1" else "kill_f2" if loc == "sector2" else "kill_farm" if loc in FIELDS or str(loc).startswith("elite") else None


_flush_lock = asyncio.Lock()


async def flush():
    """Записать изменившиеся очки в базу.

    Раньше flush вызывался параллельно (каждый запрос рейтинга + фоновый цикл раз в 20 с): два вызова
    вставляли одну и ту же новую строку, второй падал целиком, а список изменённых уже был очищен —
    очки этой пачки не попадали в базу и терялись при перезапуске. Теперь вызовы идут по очереди,
    строка создаётся через «вставить, если нет», а при ошибке игроки возвращаются в список на запись."""
    from sqlalchemy import update
    from db_atomic import insert_ignore
    async with _flush_lock:
        if not _dirty:
            return
        batch = list(_dirty)
        _dirty.clear()
        now = int(time.time())
        try:
            async with SessionLocal() as s:
                for uid in batch:
                    st = _st.get(uid)
                    if not st:
                        continue
                    await s.execute(insert_ignore(SeasonPts.__table__, tg_id=uid, season=st["season"], pts=0, data="{}", updated=now, pts_t=0))
                    await s.execute(update(SeasonPts).where(SeasonPts.tg_id == uid, SeasonPts.season == st["season"])
                                    .values(pts=st["pts"], data=json.dumps(st["data"]), updated=now, pts_t=st.get("pts_t") or 0)
                                    .execution_options(synchronize_session=False))
                await s.commit()
        except Exception:
            _dirty.update(batch)                         # не записали — запишем в следующий раз
            raise


async def flush_loop():
    while True:
        await asyncio.sleep(20)
        try:
            await flush()
        except Exception:
            log.exception("сезон: не удалось сохранить очки")
        for uid in [u for u, st in _st.items() if u not in _dirty and st["season"] != season_key()]:
            _st.pop(uid, None)


# ---------- билет сезона ----------
_ticket = {}                                    # uid -> (сезон, есть билет, когда проверяли)


def season_start(key):
    y, m = map(int, key.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return season_end(f"{y}-{m:02d}")


async def has_ticket(uid):
    """Куплен ли билет текущего сезона (по журналу покупок GRAM; кэш на минуту)."""
    key = season_key()
    hit = _ticket.get(uid)
    if hit and hit[0] == key and time.time() - hit[2] < 60:
        return hit[1]
    async with SessionLocal() as s:
        row = (await s.execute(select(GramTx.id).where(GramTx.tg_id == uid, GramTx.kind == "shop",
                                                       GramTx.ref.like(f"shop:{uid}:season:%"),
                                                       GramTx.ts >= season_start(key)).limit(1))).first()
    _ticket[uid] = (key, bool(row), time.time())
    return bool(row)


def forget_ticket(uid):
    _ticket.pop(uid, None)


def state_view(st):
    tasks = []
    for tid, scope, title, need, pts, ctr in TASKS:
        box = _period(st, scope)
        prog = box["c"].get(tid, 0)
        done = tid in box.get("done", [])
        tasks.append({"id": tid, "scope": scope, "title": title, "need": need, "pts": pts, "prog": prog,
                      "done": done, "soon": ctr in SOON})
    return {"ok": True, "season": st["season"], "ends": season_end(st["season"]) * 1000, "pts": st["pts"], "tasks": tasks}


def setup(app, read_auth, push_to_player):
    global _push
    _push = push_to_player
    pot_t = {}

    async def api_state(request):
        body, user = await read_auth(request)
        v = state_view(await _load(user["id"]))
        v["ticket"] = await has_ticket(user["id"])
        return web.json_response(v)

    async def api_event(request):
        body, user = await read_auth(request)
        uid = user["id"]
        if body.get("kind") == "pot_atk" and time.time() - pot_t.get(uid, 0) >= POT_GAP:
            pot_t[uid] = time.time()
            await add(uid, "pot_atk", 1)
        return web.json_response(state_view(await _load(uid)))

    app.router.add_post("/api/season/state", api_state)
    app.router.add_post("/api/season/event", api_event)

    async def api_pass(request):
        """Пропуск сезона: {} — опыт и полученные награды; {lv, prem} — забрать награду уровня lv."""
        body, user = await read_auth(request)
        uid, admin = user["id"], bool(user.get("admin"))
        import saveguard
        async with saveguard.player_lock(uid):                  # заодно с сохранением — по очереди
            st = await _load(uid)
            p = await _pass_state(uid, st)
            if body.get("lv") is not None:
                try:
                    lv = int(body.get("lv"))
                except (TypeError, ValueError):
                    lv = -1
                err = pass_claim(uid, st, lv, bool(body.get("prem")), admin or await has_ticket(uid))
                if err:
                    return web.json_response({"ok": False, "error": err, **pass_view(p)})
                await flush()                                   # награда — сразу в базу, не через 20 с
        return web.json_response({"ok": True, **pass_view(p)})

    app.router.add_post("/api/season/pass", api_pass)


# ===================== ПРОПУСК СЕЗОНА =====================
# Раньше опыт пропуска и награды за его уровни (до 6 000 лома за уровень, ядра, сферы) считал только телефон:
# сервер о них не знал — их можно было подделать, а учёт ресурсов (RES_LEDGER=on) срезал бы их честным игрокам.
# Теперь опыт копит сервер (за убийства, которые он подтвердил, и за удачную заточку на сервере), награду игрок
# забирает через /api/season/pass, а сервер записывает приход в учёт ресурсов и проверку сохранений.
# Зеркало seasonNeed / seasonReward из game.html (сверяет test_season_pass.py).
PASS_LV = 30
PASS_KILL, PASS_BOSS, PASS_ENCH = 1, 20, 5      # опыт пропуска: враг, главарь, удачная заточка (как в игре)


def pass_need(n):
    return 300 + 100 * (n - 1)


PASS_MAX = sum(pass_need(i) for i in range(1, PASS_LV + 1))


def pass_level(xp):
    lv, left = 0, xp
    while lv < PASS_LV and left >= pass_need(lv + 1):
        left -= pass_need(lv + 1)
        lv += 1
    return lv


def pass_reward(lv, prem):
    """Награда уровня lv (как seasonReward в игре): {id: число}. Лом, ядра и сферы сервер учитывает."""
    if not prem:
        return ({"sph_cu": 1 + lv // 10} if lv % 5 == 0 else {"kit_l": 2} if lv % 3 == 0
                else {"cores": 5 + lv} if lv % 4 == 0 else {"scrap": 200 * lv})
    return ({"g_core_5": 1} if lv == 30 else {"wcls": 1} if lv == 15 else {"sph_ti": 1} if lv % 5 == 0
            else {"bookcls": 1} if lv % 2 == 0 else {"cores": 10 + lv})


def _same_season(client_id, key):
    """Сезон в сохранении телефона («2026-1») и на сервере («2026-01»)."""
    try:
        return tuple(int(x) for x in str(client_id).split("-")) == tuple(int(x) for x in key.split("-"))
    except ValueError:
        return False


async def _pass_state(uid, st):
    """Пропуск игрока в текущем сезоне. Первый раз — переносим из сохранения то, что телефон уже насчитал
    в ЭТОМ сезоне (опыт и полученные награды): иначе честный игрок потерял бы прогресс при обновлении."""
    p = st["data"].get("pass")
    if isinstance(p, dict):
        return p
    p = {"xp": 0, "f": [], "p": []}
    try:
        from models import GameSave
        async with SessionLocal() as s:
            raw = (await s.execute(select(GameSave.data).where(GameSave.tg_id == uid))).scalar_one_or_none()
        S = (json.loads(raw) or {}).get("S") if raw else None
        old = S.get("season") if isinstance(S, dict) else None
        if isinstance(old, dict) and _same_season(old.get("id"), st["season"]):
            xp = old.get("xp")
            p["xp"] = int(min(PASS_MAX, max(0, xp))) if isinstance(xp, (int, float)) and not isinstance(xp, bool) else 0
            for k, src in (("f", "free"), ("p", "prem")):
                p[k] = sorted({x for x in (old.get(src) or []) if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= PASS_LV})
    except Exception:
        log.exception("пропуск: не удалось перенести прогресс из сохранения uid=%s", uid)
    cur = st["data"].get("pass")                 # пока ждали базу, пропуск мог создать другой запрос
    if isinstance(cur, dict):
        return cur
    st["data"]["pass"] = p
    _dirty.add(uid)
    metrics.inc("season.pass_migrated")
    return p


def pass_view(p):
    return {"xp": p["xp"], "lv": pass_level(p["xp"]), "free": list(p["f"]), "prem": list(p["p"])}


async def pass_add(uid, n):
    """Опыт пропуска за событие, которое сервер подтвердил сам."""
    if not uid or n <= 0:
        return
    try:
        st = await _load(uid)
        p = await _pass_state(uid, st)
    except Exception:
        log.exception("пропуск: не удалось загрузить uid=%s", uid)
        return
    if p["xp"] < PASS_MAX:
        p["xp"] = min(PASS_MAX, p["xp"] + n)
        _dirty.add(uid)


def pass_claim(uid, st, lv, prem, ticket):
    """Забрать награду уровня lv. Возвращает текст ошибки или None. Приход — в учёт ресурсов и проверку сохранений."""
    p = st["data"]["pass"]
    if not 1 <= lv <= PASS_LV:
        return "Нет такой награды"
    if pass_level(p["xp"]) < lv:
        return f"Награда откроется на {lv} уровне пропуска"
    if prem and not ticket:
        return "Премиум-награды — только с билетом сезона"
    box = p["p" if prem else "f"]
    if lv in box:
        return "Награда уже получена"
    box.append(lv)
    box.sort()
    _dirty.add(uid)
    rew = pass_reward(lv, prem)
    import ledger
    import saveguard
    money = {k: v for k, v in rew.items() if k in ("scrap", "cores")}
    ledger.add(uid, money)
    saveguard.note_grant(uid, {**money, "sph": rew.get("sph_cu", 0) + rew.get("sph_ti", 0)})
    metrics.inc("season.pass_claim")
    return None


# ===================== РЕЙТИНГ СЕЗОНА И ПРИЗЫ =====================
# Топ-20 по очкам сезона. После конца сезона итоги фиксируются (таблица season_prizes),
# админ подтверждает выплату, затем победитель забирает приз в GRAM кнопкой «Забрать».
PRIZES_USDT = {1: 100, 2: 50, 3: 50, **{p: 10 for p in range(4, 11)}, **{p: 5 for p in range(11, 21)}}
TOP_N = 20
# Призовой фонд (решение владельца 16.12.2026): 20% выручки магазина за сезон, но не больше прежней таблицы
# (320 USDT). Места делят фонд в тех же долях, что в PRIZES_USDT: при полном фонде — ровно как раньше.
PRIZE_SHARE = 0.20
PRIZE_MAX = sum(PRIZES_USDT.values())


async def prize_pool(s, key):
    """Призовой фонд сезона в USDT: PRIZE_SHARE от покупок в магазине за сезон, не больше PRIZE_MAX."""
    from sqlalchemy import func
    from config import GRAM_USD
    spent = (await s.execute(select(func.coalesce(func.sum(GramTx.amount), 0)).where(
        GramTx.kind == "shop", GramTx.ts >= season_start(key), GramTx.ts < season_end(key)))).scalar() or 0
    usdt = max(0, -int(spent)) / 1e9 * GRAM_USD
    return round(min(PRIZE_MAX, usdt * PRIZE_SHARE), 2)


def place_usdt(place, pool):
    """Приз места при фонде pool: доля места в PRIZES_USDT, в USDT с центами."""
    return round(PRIZES_USDT.get(place, 0) * pool / PRIZE_MAX, 2) if PRIZE_MAX else 0.0


def prev_season(key):
    y, m = map(int, key.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y}-{m:02d}"


async def _nicks(s, ids):
    from models import GameSave
    if not ids:
        return {}
    rows = (await s.execute(select(GameSave.tg_id, GameSave.nick, GameSave.name).where(GameSave.tg_id.in_(ids)))).all()
    return {a: _public(b, c) for a, b, c in rows}


def _public(nick, tg_name=""):
    """Имя для призового рейтинга — как везде в игре (webserver.public_name). Раньше без позывного здесь
    показывалось имя из Telegram как есть: в рейтинге с призами мог стоять «Администратор»."""
    try:
        from webserver import public_name
    except Exception:                                  # тесты без aiohttp: только проверенный позывной
        return str(nick)[:16] if nick else "Пилот"
    return public_name(nick, tg_name)


async def top(s, key, limit=TOP_N, pool=None):
    """Лучшие по очкам: при равенстве выше тот, кто набрал раньше. Призы — от фонда сезона (prize_pool)."""
    if pool is None:
        pool = await prize_pool(s, key)
    from sqlalchemy import func
    # при равенстве — кто раньше набрал эти очки (pts_t); у старых строк его нет — тогда по updated, как раньше
    reached = func.coalesce(func.nullif(SeasonPts.pts_t, 0), SeasonPts.updated)
    rows = (await s.execute(select(SeasonPts.tg_id, SeasonPts.pts).where(SeasonPts.season == key, SeasonPts.pts > 0)
                            .order_by(SeasonPts.pts.desc(), reached.asc()).limit(limit))).all()
    names = await _nicks(s, [r[0] for r in rows])
    return [{"place": i + 1, "id": str(uid), "nick": names.get(uid, "Пилот"), "pts": pts, "usdt": place_usdt(i + 1, pool)}
            for i, (uid, pts) in enumerate(rows)]


async def finalize(key):
    """Зафиксировать призёров прошедшего сезона (один раз)."""
    from models import SeasonPrize
    import gram
    from config import GRAM_USD
    if time.time() < season_end(key):
        return False
    await flush()                                          # последние очки из памяти — в базу
    async with SessionLocal() as s:
        if (await s.execute(select(SeasonPrize.tg_id).where(SeasonPrize.season == key).limit(1))).first():
            return False
        winners = await top(s, key)
        now = int(time.time())
        for w in winners:
            s.add(SeasonPrize(season=key, tg_id=int(w["id"]), place=w["place"], pts=w["pts"], nick=w["nick"][:40],
                              usdt=int(round(w["usdt"])), nano=int(w["usdt"] / GRAM_USD * gram.NANO), status="wait", created=now))
        if not winners:                                    # пустой сезон — отметка, чтобы не проверять снова
            s.add(SeasonPrize(season=key, tg_id=0, place=0, status="none", created=now))
        await s.commit()
    log.warning("Сезон %s: итоги зафиксированы, призёров %s", key, len(winners))
    asyncio.create_task(_notify_winners(key, winners))
    return True


async def _notify_winners(key, winners):
    """Победителям — сообщение от бота в Telegram."""
    import botlang
    import gram
    bot = gram.BOT.get("bot")
    if not bot:
        return
    for w in winners:
        try:
            lang = await botlang.lang_of(int(w["id"]))                   # на языке игрока (botlang.py)
            await bot.send_message(int(w["id"]), botlang.t("season_win", lang, key=key, place=w["place"], pts=w["pts"], usdt=w["usdt"]))
        except Exception as e:
            log.info("сезон: не удалось уведомить %s: %s", w["id"], e)
        await asyncio.sleep(0.05)


def setup_rating(app, read_auth, push_to_player):
    from models import SeasonPrize
    import gram

    async def api_top(request):
        body, user = await read_auth(request)
        key = season_key()
        try:
            await finalize(prev_season(key))
        except Exception:
            log.exception("сезон: итоги прошлого сезона")
        await flush()
        st = await _load(user["id"])
        async with SessionLocal() as s:
            pool = await prize_pool(s, key)
            rows = await top(s, key, pool=pool)
            mine = next((r for r in rows if r["id"] == str(user["id"])), None)
            if not mine and st["pts"] > 0:
                higher = (await s.execute(select(SeasonPts.tg_id).where(SeasonPts.season == key, SeasonPts.pts > st["pts"]))).all()
                mine = {"place": len(higher) + 1, "pts": st["pts"]}
            prize = (await s.execute(select(SeasonPrize).where(SeasonPrize.tg_id == user["id"], SeasonPrize.status.in_(["wait", "approved"]))
                                     .order_by(SeasonPrize.season.desc()))).scalars().first()
            pending = None
            if user.get("admin"):
                ps = (await s.execute(select(SeasonPrize).where(SeasonPrize.status == "wait", SeasonPrize.tg_id != 0))).scalars().all()
                if ps:
                    pending = {"season": ps[0].season, "count": len(ps), "usdt": sum(p.usdt for p in ps), "gram": gram.g(sum(p.nano for p in ps))}
            hist = (await s.execute(select(SeasonPrize).where(SeasonPrize.place.between(1, 3), SeasonPrize.tg_id != 0)
                                    .order_by(SeasonPrize.season.desc(), SeasonPrize.place).limit(9))).scalars().all()
        history = {}
        for h in hist:
            history.setdefault(h.season, []).append({"place": h.place, "nick": _public("", h.nick), "pts": h.pts, "usdt": h.usdt})
        from config import GRAM_USD
        return web.json_response({"ok": True, "season": key, "top": rows, "me": mine, "rate": GRAM_USD,
                                  "history": [{"season": k, "top": v} for k, v in history.items()],
                                  "prizes": {str(k): place_usdt(k, pool) for k in PRIZES_USDT},
                                  "pool": pool, "pool_max": PRIZE_MAX, "pool_share": PRIZE_SHARE,
                                  "prize": {"season": prize.season, "place": prize.place, "usdt": prize.usdt, "gram": gram.g(prize.nano),
                                            "status": prize.status} if prize else None, "admin_pending": pending})

    async def api_claim(request):
        body, user = await read_auth(request)
        uid = user["id"]
        async with SessionLocal() as s:
            p = (await s.execute(select(SeasonPrize).where(SeasonPrize.tg_id == uid, SeasonPrize.status == "approved")
                                 .order_by(SeasonPrize.season.desc()))).scalars().first()
            if not p:
                return web.json_response({"ok": False, "error": "Нет наград к выдаче"})
            p.status = "claimed"
            ok = await gram.move(s, uid, p.nano, "season_prize", f"season_prize:{p.season}:{uid}", f"Приз сезона {p.season}: {p.place} место")
            if not ok:
                return web.json_response({"ok": False, "error": "Не удалось зачислить"})
            try:
                await s.commit()
            except Exception:
                log.exception("сезон: приз uid=%s уже выдан?", uid)
                return web.json_response({"ok": False, "error": "Награда уже получена"})
            bal = (await gram.wallet_of(s, uid)).balance
        log.warning("Сезон %s: приз выдан uid=%s, %s место, %s USDT", p.season, uid, p.place, p.usdt)
        return web.json_response({"ok": True, "gram": gram.g(p.nano), "balance": gram.g(bal)})

    async def api_approve(request):
        body, user = await read_auth(request)
        if not user.get("admin"):
            raise web.HTTPForbidden()
        async with SessionLocal() as s:
            ps = (await s.execute(select(SeasonPrize).where(SeasonPrize.status == "wait", SeasonPrize.tg_id != 0))).scalars().all()
            for p in ps:
                p.status = "approved"
            await s.commit()
        for p in ps:
            await push_to_player(p.tg_id, {"t": "pinfo",
                                           "text": f"🏆 Приз сезона {p.season} ({p.place} место) готов: забери во вкладке «Рейтинг» окна «Сезон»"})
        log.warning("Сезон: админ %s подтвердил выплаты, призёров %s", user["username"], len(ps))
        return web.json_response({"ok": True, "count": len(ps)})

    app.router.add_post("/api/season/top", api_top)
    app.router.add_post("/api/season/claim", api_claim)
    app.router.add_post("/api/season/approve", api_approve)


def cleanup(online_ids):
    """Раз в минуту: очки ушедших игроков, уже записанные в базу, держать в памяти незачем (при входе
    они загрузятся снова); проверки билета старше 5 минут — тоже. Раньше копились за весь сезон."""
    if _flush_lock.locked():
        return                                    # идёт запись: игрок мог быть в пачке, его очки ещё нужны
    now = time.time()
    for uid in [u for u in _st if u not in online_ids and u not in _dirty]:
        _st.pop(uid, None)
    for uid in [u for u, v in _ticket.items() if now - v[2] > 300]:
        _ticket.pop(uid, None)
