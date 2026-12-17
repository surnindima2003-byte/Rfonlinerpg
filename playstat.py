"""Активность игрока по суткам: убийства и время в сети. Нужна для отчёта перед выводом GRAM (решение владельца
15.12.2026): к заявке прикладываются доход с маркета за 7 дней, убийств в сутки и часов в сети — аккаунт, который
сидит в игре по 19 часов и только продаёт, виден сразу.

Убийства копятся в памяти (note_kills из items.process_kills), раз в минуту tick пишет их в базу вместе с минутой
в сети каждому, кто подключён. После перезапуска теряется не больше минуты.
"""
import logging
import time

from sqlalchemy import case, func, select, update

import db
from db import SessionLocal
from models import GramTx, PlayDay

log = logging.getLogger("playstat")

TICK = 60
CHUNK = 400
REPORT_DAYS = 7
KEEP_DAYS = 60                   # старше — удаляется
_kills = {}                      # uid -> убийства с прошлой записи


def today():
    return int(time.time() // 86400)


def note_kills(uid, n=1):
    if n > 0:
        _kills[uid] = _kills.get(uid, 0) + int(n)


def _insert_ignore_many(rows):
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    ins = pg_insert(PlayDay.__table__) if db.IS_PG else sqlite_insert(PlayDay.__table__)
    return ins.values(rows).on_conflict_do_nothing()


async def write(s, online_ids, kills, day, secs=TICK):
    """Записать в сессию s минуту в сети для online_ids и убийства kills {uid: n} за сутки day (без commit)."""
    ids = sorted(set(online_ids) | {u for u, n in kills.items() if n > 0})
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        await s.execute(_insert_ignore_many([{"tg_id": u, "day": day, "kills": 0, "secs": 0} for u in part]))
        on = [u for u in part if u in online_ids]
        if on:
            await s.execute(update(PlayDay).where(PlayDay.tg_id.in_(on), PlayDay.day == day)
                            .values(secs=PlayDay.secs + secs).execution_options(synchronize_session=False))
        kd = {u: kills[u] for u in part if kills.get(u, 0) > 0}
        if kd:
            await s.execute(update(PlayDay).where(PlayDay.tg_id.in_(list(kd)), PlayDay.day == day)
                            .values(kills=PlayDay.kills + case(kd, value=PlayDay.tg_id, else_=0))
                            .execution_options(synchronize_session=False))


async def tick(online_ids):
    """Раз в минуту (webserver.cleanup_loop): минута в сети всем подключённым и накопленные убийства."""
    global _kills
    kills, _kills = _kills, {}
    online = set(online_ids)
    if not online and not kills:
        return
    day = today()
    try:
        async with SessionLocal() as s:
            await write(s, online, kills, day)
            if int(time.time()) % 3600 < TICK:           # раз в час — чистка старых суток
                await s.execute(PlayDay.__table__.delete().where(PlayDay.day < day - KEEP_DAYS))
            await s.commit()
    except Exception:
        log.exception("playstat")
        for u, n in kills.items():                     # не потерять убийства: запишутся в следующую минуту
            note_kills(u, n)


def _flags(r):
    out = []
    if r["hours_max"] >= 16:
        out.append(f"до {r['hours_max']:g} ч в сети за сутки")
    if r["kills_max"] >= 6000:
        out.append(f"до {r['kills_max']} убийств за сутки")
    if r["market_in"] > 0 and r["paid_in"] == 0 and r["market_out"] == 0:
        out.append("только продаёт: не пополнял и не покупал")
    return out


async def report(s, uid, days=REPORT_DAYS, now=None):
    """Отчёт перед выводом за последние days суток (включая сегодня). Суммы GRAM — в нано (как в GramTx)."""
    now = time.time() if now is None else now
    d0 = int(now // 86400) - days + 1
    rows = (await s.execute(select(PlayDay.day, PlayDay.kills, PlayDay.secs).where(
        PlayDay.tg_id == uid, PlayDay.day >= d0).order_by(PlayDay.day))).all()
    by = {d: (k or 0, sec or 0) for d, k, sec in rows}
    per = [{"day": d, "kills": by.get(d, (0, 0))[0], "hours": round(by.get(d, (0, 0))[1] / 3600, 1)} for d in range(d0, d0 + days)]
    t0 = d0 * 86400

    async def total(*kinds):
        v = (await s.execute(select(func.coalesce(func.sum(GramTx.amount), 0)).where(
            GramTx.tg_id == uid, GramTx.kind.in_(kinds), GramTx.ts >= t0))).scalar()
        return int(v or 0)

    n_sold = int((await s.execute(select(func.count()).select_from(GramTx).where(
        GramTx.tg_id == uid, GramTx.kind == "market_sell", GramTx.ts >= t0))).scalar() or 0)
    active = [p for p in per if p["kills"] or p["hours"]]
    r = {"days": per,
         "kills_avg": round(sum(p["kills"] for p in per) / days), "kills_max": max(p["kills"] for p in per),
         "hours_avg": round(sum(p["hours"] for p in per) / days, 1), "hours_max": max(p["hours"] for p in per),
         "active_days": len(active),
         "market_in": await total("market_sell"), "market_n": n_sold, "market_out": -await total("market_buy"),
         "paid_in": await total("deposit", "stars"), "shop": -await total("shop"),
         "mob_in": await total("mob")}                              # GRAM с монстров (17.12.2026)
    r["flags"] = _flags(r)
    return r
