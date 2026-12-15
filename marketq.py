"""Поиск и фильтры маркета на сервере и средняя цена за 7 дней (решение владельца 15.12.2026).

Раньше маркет отдавал только 200 последних лотов, и нужную вещь среди них было не найти. Теперь все лоты держатся
в памяти (обновляются раз в LOTS_TTL секунд и сразу после выставления, снятия и покупки), а фильтр и сортировка —
здесь. Модуль без aiohttp и realtime: его можно проверять отдельно.
"""
import json
import time

from sqlalchemy import select

from models import MarketHist, MarketLot

MARKET_PAGE = 200            # лотов в одном ответе
LOTS_TTL, AVG_TTL, AVG_DAYS = 10, 300, 7
_lots = {"t": 0.0, "rows": []}            # все лоты в памяти: поиск и фильтры — на сервере, а не по последним 200
_avg = {"t": 0.0, "v": {}}                # средняя цена за штуку за 7 дней: "id:грейд" -> (нано-GRAM, сделок)


def lots_dirty():
    _lots["t"] = 0.0


async def market_rows(s):
    if time.time() - _lots["t"] > LOTS_TTL:
        rows = (await s.execute(select(MarketLot.id, MarketLot.seller_id, MarketLot.seller_nick, MarketLot.item,
                                       MarketLot.price, MarketLot.created))).all()
        out = []
        for lid, sid, nick, item, price, created in rows:
            try:
                it = json.loads(item)
            except ValueError:
                continue
            out.append({"id": lid, "seller_id": str(sid), "seller": nick, "item": it, "price": price, "created": created})
        _lots.update(t=time.time(), rows=out)
    return _lots["rows"]


async def market_avg(s):
    """Средняя цена за штуку по сделкам последних 7 дней (по записям продавцов)."""
    if time.time() - _avg["t"] > AVG_TTL:
        since = int(time.time()) - AVG_DAYS * 86400
        acc = {}
        for item, price in (await s.execute(select(MarketHist.item, MarketHist.price).where(
                MarketHist.kind == "sell", MarketHist.ts >= since))).all():
            try:
                it = json.loads(item)
                key, n = f'{it["id"]}:{int(it.get("g", 0) or 0)}', max(1, int(it.get("n", 1) or 1))
            except (ValueError, KeyError, TypeError):
                continue
            a = acc.setdefault(key, [0, 0])
            a[0] += price / n
            a[1] += 1
        _avg.update(t=time.time(), v={k: (int(v[0] / v[1]), v[1]) for k, v in acc.items()})
    return _avg["v"]


def market_filter(rows, body):
    """Поиск и фильтры маркета: ids — какие предметы (телефон переводит раздел и строку поиска в список id),
    g — грейд, sort — new / cheap / dear, offset — с какого лота. Без параметров — 200 новых, как раньше."""
    ids = body.get("ids")
    ids = {str(x)[:24] for x in ids[:2000]} if isinstance(ids, list) else None
    try:
        g = int(body["g"]) if body.get("g") not in (None, "", "all") else None
    except (TypeError, ValueError, OverflowError):
        g = None
    try:
        off = max(0, min(100000, int(body.get("offset", 0) or 0)))
    except (TypeError, ValueError, OverflowError):
        off = 0
    out = [r for r in rows if (ids is None or r["item"].get("id") in ids) and (g is None or int(r["item"].get("g", 0) or 0) == g)]
    sort = body.get("sort")
    if sort == "cheap":
        out.sort(key=lambda r: (r["price"] / max(1, int(r["item"].get("n", 1) or 1)), -r["created"]))
    elif sort == "dear":
        out.sort(key=lambda r: (-r["price"] / max(1, int(r["item"].get("n", 1) or 1)), -r["created"]))
    else:
        out.sort(key=lambda r: (-r["created"], -r["id"]))
    return out[off:off + MARKET_PAGE], len(out)
