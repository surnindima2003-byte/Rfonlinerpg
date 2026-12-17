"""Сводка экономики для админа (решение владельца 16.12.2026): деньги игры за сутки, неделю и сезон одним экраном.

GRAM: пришло (TON, звёзды), потрачено в магазине, прошло через маркет и комиссия, выведено и ждёт вывода,
рефералка, призы и GRAM с монстров, сколько лежит на счетах и сколько из этого можно вывести. Плюс средние цены снаряжения
на маркете по грейдам за 7 дней, лом у активных игроков и призовой фонд текущего сезона.
Только чтение — ничего не меняет.
"""
import json
import time

from sqlalchemy import func, select

from models import GameSave, GramTx, GramWallet, GramWithdrawal, MarketHist

NANO = 10 ** 9
KINDS = ("deposit", "stars", "shop", "market_buy", "market_sell", "withdraw", "refund", "ref", "season_prize", "mob")
GRADES = ("серый", "зелёный", "синий", "золотой")


def _g(v):
    return round(int(v or 0) / NANO, 4)


async def _flows(s, since):
    """Суммы операций GRAM по видам с момента since (нано, со знаком, как в журнале)."""
    rows = (await s.execute(select(GramTx.kind, func.coalesce(func.sum(GramTx.amount), 0)).where(
        GramTx.ts >= since, GramTx.kind.in_(KINDS)).group_by(GramTx.kind))).all()
    by = {k: int(v or 0) for k, v in rows}
    get = lambda k: by.get(k, 0)
    market_in = -get("market_buy")                         # покупатели заплатили
    market_fee = market_in - get("market_sell")            # продавцы получили меньше на комиссию
    paid = (await s.execute(select(func.count(), func.coalesce(func.sum(GramWithdrawal.amount), 0),
                                   func.coalesce(func.sum(GramWithdrawal.payout), 0)).where(
        GramWithdrawal.status == "paid", GramWithdrawal.updated >= since))).first()
    wd_fee = int(paid[1] or 0) - int(paid[2] or 0)
    shop = -get("shop")
    costs = get("ref") + get("season_prize") + get("mob")        # GRAM с монстров (17.12.2026) — расход игры, как призы
    return {"deposit": _g(get("deposit")), "stars": _g(get("stars")), "shop": _g(shop),
            "market": _g(market_in), "market_fee": _g(market_fee),
            "withdraw_req": _g(-get("withdraw") - get("refund")), "withdraw_paid": _g(paid[2]), "withdraw_n": int(paid[0] or 0),
            "ref": _g(get("ref")), "prizes": _g(get("season_prize")), "mob": _g(get("mob")),
            "house": _g(shop + market_fee + wd_fee - costs)}


async def _prices(s, since):
    """Средняя цена снаряжения за вещь по грейдам (сделки за период, записи продавцов)."""
    acc = [[0, 0] for _ in GRADES]
    for item, price in (await s.execute(select(MarketHist.item, MarketHist.price).where(
            MarketHist.kind == "sell", MarketHist.ts >= since))).all():
        try:
            it = json.loads(item)
        except ValueError:
            continue
        if not str(it.get("id", "")).startswith(("g_", "u_")):
            continue
        g = max(0, min(3, int(it.get("g", 0) or 0)))
        acc[g][0] += int(price or 0)
        acc[g][1] += 1
    return [{"grade": GRADES[i], "avg": _g(a / n) if n else None, "deals": n} for i, (a, n) in enumerate(acc)]


async def _scrap(s, since, limit=3000):
    """Лом и ядра у игроков, заходивших за период (из сохранений; не больше limit самых свежих)."""
    total_scrap = total_cores = n = 0
    rows = (await s.execute(select(GameSave.data).where(GameSave.updated >= since)
                            .order_by(GameSave.updated.desc()).limit(limit))).all()
    for (data,) in rows:
        try:
            S = (json.loads(data) or {}).get("S") or {}
            total_scrap += max(0, int(S.get("scrap", 0) or 0))
            total_cores += max(0, int(S.get("cores", 0) or 0))
            n += 1
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
    return {"players": n, "scrap": total_scrap, "cores": total_cores, "scrap_avg": round(total_scrap / n) if n else 0}


async def summary(s, now=None):
    import seasonpts
    now = int(time.time() if now is None else now)
    key = seasonpts.season_key()
    periods = {"day": now - 86400, "week": now - 7 * 86400, "season": seasonpts.season_start(key)}
    bal = (await s.execute(select(func.coalesce(func.sum(GramWallet.balance), 0),
                                  func.coalesce(func.sum(GramWallet.locked), 0)))).first()
    pend = (await s.execute(select(func.count(), func.coalesce(func.sum(GramWithdrawal.amount), 0)).where(
        GramWithdrawal.status == "pending"))).first()
    total, locked = int(bal[0] or 0), int(bal[1] or 0)
    return {"flows": {k: await _flows(s, t) for k, t in periods.items()},
            "balances": {"total": _g(total), "stars": _g(min(total, locked)), "withdrawable": _g(max(0, total - locked)),
                         "pending_n": int(pend[0] or 0), "pending": _g(pend[1])},
            "prices": await _prices(s, now - 7 * 86400),
            "scrap": await _scrap(s, now - 7 * 86400),
            "season": {"key": key, "pool": await seasonpts.prize_pool(s, key), "pool_max": seasonpts.PRIZE_MAX,
                       "share": seasonpts.PRIZE_SHARE}}
