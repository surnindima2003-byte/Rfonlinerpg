"""GRAM (бывший Toncoin) в игре: серверный баланс, пополнение из блокчейна TON, покупки и вывод.

Как работает пополнение: у игры один кошелёк (GAME_WALLET), у каждого игрока свой код-комментарий.
Сервер раз в 15 секунд читает входящие переводы через toncenter и зачисляет их по комментарию.
Сид-фраза кошелька на сервере не хранится: выплаты администратор делает сам и отмечает их в админке.
"""
import asyncio
import json
import logging
import math
import re
import secrets
import time

import aiohttp
from aiohttp import web
from sqlalchemy import select, func, update
from sqlalchemy.orm.attributes import set_committed_value

from config import TON_NETWORK, GAME_WALLET, TONCENTER_KEY, GRAM_WITHDRAW_MIN, GRAM_WITHDRAW_FEE, STAR_USD, GRAM_USD, STAR_PACKS, TP_STONE_PRICE
from db import SessionLocal
from models import GramWallet, GramTx, GramWithdrawal, GameSave, Meta, Referral, RefEarn, StarPayment

log = logging.getLogger("gram")
NANO = 1_000_000_000
API = "https://testnet.toncenter.com/api/v2" if TON_NETWORK != "mainnet" else "https://toncenter.com/api/v2"
ADDR_RE = re.compile(r"^(EQ|UQ|kQ|0Q)[A-Za-z0-9_-]{46}$|^-?\d:[0-9a-fA-F]{64}$")
# цены магазина задаёт только сервер
# обычные цены паков (как в game.html → PACKS, поле base). Постоянной скидки нет: дешевле бывает только
# на распродаже, которую запускает администратор (раздел «Распродажа» ниже)
_BASE = {"p_start": 1, "p_base": 5, "p_std": 20, "p_elite": 100, "p_legend": 180, "p_epic": 600, "p_cores": 10,
         "d_start": 30, "d_base": 65, "d_adv": 220, "d_sup": 370, "d_top": 550, "d_admin": 700}
PACK_PRICES = {"season": 15, "u1": 25, "u2": 40, "u3": 80, "x_books": 5, "x_pots": 1, **_BASE}
# дроны-компаньоны (как в game.html → DRONES, src "gram")
PACK_PRICES.update({"dr_nova": 15, "dr_aegis": 30, "dr_phantom": 60, "dr_sol": 120})
# руны: без ограничения на число покупок (состав паков — items.py → PACK_ITEMS)
PACK_PRICES.update({"rn_base": 8, "rn_pro": 15, "rn_war": 20, "rn_bastion": 20, "rn_storm": 20, "rn_fortune": 25})
# артефакты (состав — items.py → PACK_ITEMS)
PACK_PRICES.update({"ar_crown": 40, "ar_eye": 60, "ar_heart": 60, "ar_relic": 100})
# крылья (состав — items.py → PACK_ITEMS, wn_*)
PACK_PRICES.update({"wn_seraph": 45, "wn_void": 70, "wn_phoenix": 90, "wn_storm": 130})
# плащи (состав — items.py → PACK_ITEMS, cl_*)
PACK_PRICES.update({"cl_royal": 40, "cl_night": 65, "cl_ember": 85, "cl_aurora": 120})

# ---------- распродажа ----------
# Администратор в игре выбирает скидку, срок и разделы магазина. Распродажа хранится в таблице meta,
# цену со скидкой считает сервер — и при показе магазина, и при списании. Билет сезона в распродажи не входит.
SHOP_TABS = {"packs": "Паки", "dops": "Допы", "boost": "Усиление", "drones": "Дроны", "runes": "Руны",
             "artifacts": "Артефакты", "wings": "Крылья", "cloaks": "Плащи"}          # вкладки game.html → renderShop
SALE_KEY = "shop_sale"
SALE_PCT = (5, 90)                 # скидка, %
SALE_HOURS = (1, 24 * 14)          # срок: от часа до двух недель
SALE_TTL = 30                      # раз в столько секунд распродажа перечитывается из базы (если серверов несколько)
_sale = {"v": None, "at": 0.0}


def pack_tab(pack):
    """Вкладка магазина, где лежит пак ("" — билет сезона и камни телепортации: в распродажи не входят)."""
    if pack in ("u1", "u2", "u3") or pack.startswith("x_"):
        return "boost"
    for pre, tab in (("dr_", "drones"), ("p_", "packs"), ("d_", "dops"), ("rn_", "runes"), ("ar_", "artifacts"),
                     ("wn_", "wings"), ("cl_", "cloaks")):
        if pack.startswith(pre):
            return tab
    return ""


def sale_active(sale, now=None):
    now = time.time() if now is None else now
    return bool(sale) and sale.get("start", 0) <= now < sale.get("end", 0)


def sale_price(pack, sale, now=None):
    """Цена пака сейчас: обычная или со скидкой распродажи (None — такого пака нет).
    Считается в целых сотых GRAM с округлением вверх от половины — так же, как game.html → packPrice."""
    base = PACK_PRICES.get(pack)
    if base is None or not sale_active(sale, now) or pack_tab(pack) not in sale.get("tabs", ()):
        return base
    return (round(base * 100) * (100 - int(sale["pct"])) + 50) // 100 / 100


def sale_view(sale, now=None):
    """Распродажа для игры. left — сколько осталось: по нему игра ведёт таймер (часы телефона могут врать)."""
    now = time.time() if now is None else now
    if not sale_active(sale, now):
        return None
    return {"pct": int(sale["pct"]), "tabs": list(sale["tabs"]), "end": int(sale["end"] * 1000), "left": int((sale["end"] - now) * 1000)}


def sale_parse(body, now=None):
    """Распродажа из формы админки: (распродажа, None) или (None, что не так)."""
    try:
        pct, hours = int(body.get("pct", 0)), float(body.get("hours", 0))
    except (TypeError, ValueError, OverflowError):
        return None, "Скидка и срок должны быть числами"
    if not SALE_PCT[0] <= pct <= SALE_PCT[1]:
        return None, f"Скидка — от {SALE_PCT[0]} до {SALE_PCT[1]}%"
    if not (math.isfinite(hours) and SALE_HOURS[0] <= hours <= SALE_HOURS[1]):
        return None, "Срок — от 1 часа до 14 дней"
    raw = body.get("tabs")
    chosen = {t for t in raw if isinstance(t, str)} if isinstance(raw, list) else set()
    tabs = [t for t in SHOP_TABS if t in chosen]
    if not tabs:
        return None, "Выбери хотя бы один раздел магазина"
    now = time.time() if now is None else now
    return {"pct": pct, "tabs": tabs, "start": int(now), "end": int(now + hours * 3600)}, None


def price_mismatch(price, expect):
    """Игрок видел другую цену (распродажа началась или закончилась, пока он выбирал) — текст ошибки, иначе None."""
    try:
        seen = float(expect)
    except (TypeError, ValueError, OverflowError):
        return "Магазин обновился: закрой игру и открой её снова"     # старая версия игры не присылает цену
    if not math.isfinite(seen) or abs(seen - price) > 0.0001:
        return "Цена изменилась: теперь " + f"{price:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " GRAM"
    return None


async def sale_get():
    """Текущая распродажа (или None). Читается из базы не чаще раза в SALE_TTL секунд."""
    if time.time() - _sale["at"] >= SALE_TTL:
        _sale["at"] = time.time()
        try:
            raw = await _meta_get(SALE_KEY)
            v = json.loads(raw) if raw else None
            _sale["v"] = v if isinstance(v, dict) and {"pct", "tabs", "start", "end"} <= set(v) else None
        except Exception as e:                       # база недоступна: остаётся то, что было
            log.warning("Распродажа: не удалось прочитать из базы: %s", e)
    return _sale["v"]


async def sale_set(sale):
    await _meta_set(SALE_KEY, json.dumps(sale) if sale else "")
    _sale.update(v=sale, at=time.time())


def sale_broadcast(sale):
    """Всем в сети: магазин сразу показывает или убирает скидку, игра сообщает о начале распродажи."""
    try:
        from webserver import hub
        import realtime
    except Exception:
        return
    note = realtime.encode({"t": "sale", "sale": sale_view(sale)})
    for c in list(hub.conns.values()):
        c.push(note)


def g(nano):
    return round(nano / NANO, 4)


async def wallet_of(s, uid):
    """Кошелёк игрока. Новый создаётся отдельной короткой транзакцией: так он не зависит от того,
    чем закончится текущая операция, а два одновременных запроса не создадут два кошелька."""
    w = (await s.execute(select(GramWallet).where(GramWallet.tg_id == uid))).scalar_one_or_none()
    if w:
        return w
    from db_atomic import insert_ignore
    ins = insert_ignore(GramWallet.__table__, tg_id=uid, memo="MW" + secrets.token_hex(4).upper(),
                        balance=0, spent=0, locked=0, created=int(time.time()))
    if _sqlite():
        await s.execute(ins)                             # SQLite: одна запись за раз, вложенная транзакция ждала бы саму себя
        await s.commit()
    else:
        async with SessionLocal() as s2:
            await s2.execute(ins)
            await s2.commit()
    return (await s.execute(select(GramWallet).where(GramWallet.tg_id == uid))).scalar_one()


async def move(s, uid, amount, kind, ref, note="", keep_locked=False):
    """Изменить баланс и записать операцию. False — не хватает средств.

    Баланс меняется одним атомарным UPDATE с условием, а не «прочитать → посчитать → записать»:
    запросы к базе идут параллельно (потоки db.py), и два одновременных списания иначе
    оба увидели бы старый баланс и оба прошли. keep_locked=True — списать можно только
    выводимые GRAM (без полученных за звёзды).
    """
    w = await wallet_of(s, uid)
    cond = [GramWallet.tg_id == uid]
    if amount < 0:
        floor = func.coalesce(GramWallet.locked, 0) if keep_locked else 0
        cond.append(GramWallet.balance + amount >= floor)
    res = await s.execute(update(GramWallet).where(*cond).values(balance=GramWallet.balance + amount)
                          .returning(GramWallet.balance).execution_options(synchronize_session=False))
    row = res.first()
    if row is None:
        return False
    set_committed_value(w, "balance", row[0])          # объект в сессии видит новый баланс, но не перезапишет его
    s.add(GramTx(tg_id=uid, kind=kind, amount=amount, ref=ref, note=note[:200], ts=int(time.time())))
    return True


async def adjust_locked(s, uid, delta):
    """Атомарно изменить «игровые» GRAM из звёзд (не ниже нуля)."""
    w = await wallet_of(s, uid)
    new = func.coalesce(GramWallet.locked, 0) + delta
    res = await s.execute(update(GramWallet).where(GramWallet.tg_id == uid)
                          .values(locked=func.max(new, 0) if _sqlite() else func.greatest(new, 0))
                          .returning(GramWallet.locked).execution_options(synchronize_session=False))
    row = res.first()
    if row is not None:
        set_committed_value(w, "locked", row[0])
    return w


def _sqlite():
    import db
    return not db.IS_PG


# ---------- реферальная система ----------
REF_RATES = {1: 0.05, 2: 0.02}          # 5% с покупок друга, 2% с покупок друзей друга
REF_NEW_LVL = 3                         # привязать к пригласившему можно только новичка: не выше этого уровня
BOT_USERNAME = {"name": ""}             # заполняет main.py при запуске


async def bind_referral(uid, inviter_id):
    """Привязать нового игрока к пригласившему. Только один раз, не себя, без замкнутого круга."""
    if not inviter_id or inviter_id == uid:
        return False
    async with SessionLocal() as s:
        if (await s.execute(select(Referral).where(Referral.tg_id == uid))).scalar_one_or_none():
            return False
        save = (await s.execute(select(GameSave).where(GameSave.tg_id == uid))).scalar_one_or_none()
        # старых игроков задним числом не привязываем. Раньше проверка срабатывала, только если игрок не заходил
        # больше часа: активный игрок любого уровня открывал ссылку своего второго аккаунта — и тот получал 5% со всех
        # его покупок (постоянная скидка). Теперь привязывается только новичок: до 3 уровня и без покупок
        if save and save.data and (save.lvl or 1) > REF_NEW_LVL:
            return False
        spent = (await s.execute(select(GramWallet.spent).where(GramWallet.tg_id == uid))).scalar_one_or_none()
        if spent:
            return False                                   # уже покупал в магазине — не новичок (кошелёк создаётся и без покупок)
        up = (await s.execute(select(Referral).where(Referral.tg_id == inviter_id))).scalar_one_or_none()
        if up and up.inviter_id == uid:
            return False                                   # A пригласил B, B не может пригласить A
        if not (await s.execute(select(GameSave).where(GameSave.tg_id == inviter_id))).scalar_one_or_none():
            return False                                   # пригласивший должен быть игроком
        s.add(Referral(tg_id=uid, inviter_id=inviter_id, created=int(time.time())))
        await s.commit()
    log.info("Реферал: %s приглашён игроком %s", uid, inviter_id)
    return True


async def pay_referrals(s, buyer, spent_nano, locked_nano=0):
    """Бонус из выручки игры: 5% пригласившему, 2% пригласившему пригласившего.

    locked_nano — сколько из покупки оплачено GRAM из звёзд. Та же доля бонуса тоже из звёзд: тратить в игре
    можно, вывести нельзя. Иначе через второй аккаунт-«друга» звёзды превращались в выводимые GRAM."""
    from webserver import push_to_player
    notes = []
    cur, level = buyer, 1
    while level <= 2:
        row = (await s.execute(select(Referral).where(Referral.tg_id == cur))).scalar_one_or_none()
        if not row:
            break
        bonus = int(spent_nano * REF_RATES[level])
        if bonus > 0:
            await move(s, row.inviter_id, bonus, "ref", f"ref{level}:{buyer}:{time.time_ns()}", f"Реферальный бонус {int(REF_RATES[level]*100)}%")
            locked_part = min(bonus, int(bonus * max(0, locked_nano) // spent_nano)) if spent_nano > 0 else 0
            if locked_part > 0:
                await adjust_locked(s, row.inviter_id, locked_part)
            s.add(RefEarn(inviter_id=row.inviter_id, friend_id=buyer, level=level, amount=bonus, ts=int(time.time())))
            notes.append((row.inviter_id, bonus))
        cur, level = row.inviter_id, level + 1
    return notes


# ---------- пополнение звёздами ----------
BOT = {"bot": None}                       # заполняет main.py


async def credit_stars(uid, stars, charge_id):
    """Зачислить GRAM за оплату звёздами. Возвращает сумму в нано-GRAM или 0, если платёж уже учтён."""
    nano = int(stars * STAR_USD / GRAM_USD * NANO)
    async with SessionLocal() as s:
        if (await s.execute(select(StarPayment).where(StarPayment.charge_id == charge_id))).scalar_one_or_none():
            return 0
        s.add(StarPayment(charge_id=charge_id, tg_id=uid, stars=stars, gram=nano, ts=int(time.time())))
        await move(s, uid, nano, "stars", "stars:" + charge_id, f"Пополнение: {stars} ⭐")
        await adjust_locked(s, uid, nano)
        await s.commit()
    import funnel
    funnel.mark(uid, "pay")
    log.info("Звёзды: игрок %s, %s ⭐ → %s GRAM", uid, stars, g(nano))
    try:
        from webserver import push_to_player
        await push_to_player(uid, {"t": "gram", "text": f"Пополнение: +{g(nano)} GRAM за {stars} ⭐"})
    except Exception:
        pass
    return nano


async def migrate_locked_column():
    """Добавить колонку locked в уже существующую таблицу кошельков (SQLite не делает это сам)."""
    from db import engine
    from sqlalchemy import text
    with engine.begin() as conn:
        from sqlalchemy import inspect
        cols = [c["name"] for c in inspect(conn).get_columns("gram_wallets")]
        if cols and "locked" not in cols:
            conn.execute(text("ALTER TABLE gram_wallets ADD COLUMN locked BIGINT DEFAULT 0"))
            log.info("Кошельки: добавлена колонка locked")


# ---------- наблюдатель входящих переводов ----------
DEP_PAGE = 40                 # транзакций за запрос
DEP_MAX_PAGES = 25            # за один круг читаем не больше ~1000 транзакций, остальное — на следующих кругах
DEP_CURSOR = "dep_last_lt"    # в meta: lt, до которого (включительно) все транзакции кошелька уже обработаны
DEP_RESUME = "dep_resume"     # в meta: с какой транзакции продолжить догон, если за круг всё не прочитать
DEP_SLEEP = 15                # пауза между кругами, с
DEP_SLEEP_CATCHUP = 2         # пауза, пока догоняем накопившуюся очередь, с


def _lt(tx):
    try:
        return int((tx.get("transaction_id") or {}).get("lt") or 0)
    except (TypeError, ValueError):
        return 0


def _txid(tx):
    t = tx.get("transaction_id") or {}
    return str(t.get("lt") or ""), str(t.get("hash") or "")


async def _meta_get(key):
    async with SessionLocal() as s:
        row = (await s.execute(select(Meta).where(Meta.key == key))).scalar_one_or_none()
    return row.value if row and row.value else ""


async def _meta_set(key, value):
    from db_atomic import insert_ignore
    async with SessionLocal() as s:
        await s.execute(insert_ignore(Meta.__table__, key=key, value=value))
        await s.execute(update(Meta).where(Meta.key == key).values(value=value).execution_options(synchronize_session=False))
        await s.commit()


async def _get_cursor():
    try:
        return int(await _meta_get(DEP_CURSOR) or 0)
    except ValueError:
        return 0


async def _set_cursor(lt):
    await _meta_set(DEP_CURSOR, str(lt))


async def _get_resume():
    """Точка продолжения догона: {"lt", "hash", "top"} или None.
    lt/hash — самая старая уже прочитанная транзакция, top — lt самой новой из окна, которое догоняем."""
    raw = await _meta_get(DEP_RESUME)
    try:
        r = json.loads(raw) if raw else None
        if isinstance(r, dict) and r.get("lt") and r.get("hash") and int(r.get("top") or 0) > 0:
            return r
    except (TypeError, ValueError):
        pass
    return None


async def _set_resume(r):
    await _meta_set(DEP_RESUME, json.dumps(r) if r else "")


async def fetch_new_transactions(http, last_lt, start=None):
    """Транзакции кошелька новее last_lt, от новых к старым. Возвращает (список, дочитано).

    start — {"lt", "hash"}: читать не с самой новой транзакции, а с этой (она уже обработана и пропускается).
    «Дочитано» — дошли до уже обработанного (last_lt) или до начала истории кошелька. Если нет (за круг больше
    DEP_MAX_PAGES страниц), вызывающий запоминает самую старую прочитанную и в следующий раз продолжает с неё.
    Раньше в этом случае курсор сразу прыгал на самую новую транзакцию — более старые переводы не зачислялись
    никогда, хотя лог обещал «догоним на следующем круге». Первый запуск (last_lt = 0): только последняя страница."""
    params = {"address": GAME_WALLET, "limit": DEP_PAGE, "archival": "true"}
    if start:
        params.update(lt=str(start["lt"]), hash=str(start["hash"]))
    out, pages = [], 0
    while True:
        async with http.get(API + "/getTransactions", params=params, timeout=aiohttp.ClientTimeout(total=20)) as r:
            data = await r.json(content_type=None)
        if not isinstance(data, dict) or not data.get("ok"):
            err = data.get("error") if isinstance(data, dict) else data
            raise RuntimeError(f"toncenter: {str(err or data)[:200]}")
        raw = data.get("result") or []
        # страница, запрошенная с lt+hash, начинается с этой самой транзакции: она уже прочитана
        page = [tx for tx in raw if _txid(tx)[1] != params["hash"]] if params.get("hash") else raw
        pages += 1
        for tx in page:
            if last_lt and _lt(tx) <= last_lt:
                return out, True                       # дошли до уже обработанного
            out.append(tx)
        if not last_lt:
            return out, True                           # первый запуск: как раньше, только последняя страница
        if len(raw) < DEP_PAGE or not page:
            return out, True                           # история кошелька кончилась
        if pages >= DEP_MAX_PAGES:
            return out, False                          # остальное — на следующем круге, с самой старой прочитанной
        lt, h = _txid(page[-1])
        params = {**params, "lt": lt, "hash": h}
        if not TONCENTER_KEY:
            await asyncio.sleep(1.1)                   # без ключа toncenter пускает 1 запрос в секунду


async def deposit_step(http):
    """Один круг приёма пополнений. Возвращает паузу до следующего круга (с)."""
    last_lt = await _get_cursor()
    resume = await _get_resume() if last_lt else None
    txs, complete = await fetch_new_transactions(http, last_lt, start=resume)
    if txs:
        await process_transactions(txs)
    # курсор двигаем только после обработки: упали посередине — на следующем круге пройдём ещё раз,
    # повторно ничего не зачислится (ref «dep:<hash>» уникален)
    top = int(resume["top"]) if resume else max((_lt(tx) for tx in txs), default=0)
    if complete or not txs:
        if top > last_lt:
            await _set_cursor(top)
        if resume:
            await _set_resume(None)
            log.warning("Приём GRAM: накопившиеся переводы обработаны, курсор lt=%s", top)
        return DEP_SLEEP
    # за круг всё не прочитали: продолжаем с самой старой прочитанной. Курсор не двигаем, пока окно не дочитано
    lt, h = _txid(txs[-1])
    await _set_resume({"lt": lt, "hash": h, "top": top})
    log.warning("Приём GRAM: прочитано %s новых транзакций, догоняю более старые (с lt=%s)", len(txs), lt)
    return DEP_SLEEP_CATCHUP


async def deposit_watcher():
    if not GAME_WALLET:
        log.warning("GAME_WALLET не задан: приём GRAM выключен")
        return
    log.info("Приём GRAM: сеть %s, кошелёк игры %s", TON_NETWORK, GAME_WALLET)
    headers = {"X-API-Key": TONCENTER_KEY} if TONCENTER_KEY else {}
    async with aiohttp.ClientSession(headers=headers) as http:
        while True:
            pause = DEP_SLEEP
            try:
                pause = await deposit_step(http)
            except Exception as e:
                log.warning("toncenter: %s", e)
            await asyncio.sleep(pause)


def deposit_problem(tx):
    """Почему входящий перевод нельзя зачислить автоматически, или None.

    Входящий перевод на обычный кошелёк ничего не отправляет в ответ. Если в транзакции есть исходящие сообщения,
    деньги, скорее всего, ушли обратно: так бывает, когда кошелёк игры ещё ни разу не отправлял переводы
    (не развёрнут) и на него приходит bounceable-перевод, или когда перевод не прошёл. Раньше такой перевод
    зачислялся: игрок получал GRAM в игре и свои монеты обратно на кошелёк."""
    msg = tx.get("in_msg") or {}
    if msg.get("bounced"):
        return "возврат нашей же выплаты"
    outs = [o for o in (tx.get("out_msgs") or []) if isinstance(o, dict)]
    if not outs:
        return None
    if any(o.get("destination") and o.get("destination") == msg.get("source") for o in outs):
        return "вернулся отправителю"
    return "в транзакции есть исходящие сообщения"


def deposit_info(tx):
    """Входящий перевод: (сумма в нано, ref, код-комментарий, отправитель, причина не зачислять) или None,
    если это не входящий перевод (наша выплата, пустое сообщение)."""
    msg = tx.get("in_msg") or {}
    try:
        value = int(msg.get("value") or 0)
    except (TypeError, ValueError):
        value = 0
    src = str(msg.get("source") or "")
    h = _txid(tx)[1]
    if value <= 0 or not src or not h:
        return None
    comment = str(msg.get("message") or "").strip().upper()
    return value, "dep:" + h, comment, src, deposit_problem(tx)


async def process_transactions(txs):
    from webserver import push_to_player        # поздний импорт, чтобы избежать цикла
    for tx in reversed(txs):
        info = deposit_info(tx)
        if not info:
            continue
        value, ref, comment, src, problem = info
        async with SessionLocal() as s:
            if (await s.execute(select(GramTx).where(GramTx.ref == ref))).scalar_one_or_none():
                continue
            w = (await s.execute(select(GramWallet).where(GramWallet.memo == comment))).scalar_one_or_none() if comment else None
            if w and not problem:
                await move(s, w.tg_id, value, "deposit", ref, "Пополнение " + src[:48])
                await s.commit()
                log.info("Зачислено %s GRAM игроку %s", g(value), w.tg_id)
                await push_to_player(w.tg_id, {"t": "gram", "text": f"Пополнение: +{g(value)} GRAM"})
                continue
            # перевод без кода, с чужим кодом или вернувшийся отправителю — показываем администратору
            # («Переводы без кода» в админке), запись с тем же ref не даст обработать его повторно
            note = (comment or "без комментария")[:40] + " от " + src[:48]
            if problem:
                note = "не зачислен: " + problem + " · " + note
                log.warning("Приём GRAM: перевод %s на %s GRAM не зачислен (%s), код %s", ref, g(value), problem, comment or "—")
            s.add(GramTx(tg_id=0, kind="unmatched", amount=value, ref=ref, note=note[:200], ts=int(time.time())))
            await s.commit()
        if w and problem == "вернулся отправителю":
            await push_to_player(w.tg_id, {"t": "gram", "text": f"Перевод на {g(value)} GRAM вернулся на твой кошелёк, поэтому в игре он не зачислен"})


# Номер покупки (pid) присылает телефон. Если ответ потерялся (обрыв связи, 502 от прокси), телефон спрашивает
# «прошла ли покупка pid» (op "shopcheck") и выдаёт пак — раньше GRAM списывались, а пак не выдавался. Повтор того же
# pid второй раз не спишет: ref в журнале уникален. Ответ покупки хранится час — с вещами, которые учёл сервер.
PID_RE = re.compile(r"^[A-Za-z0-9]{8,24}$")
DONE_TTL = 3600
_done = {}                                   # (uid, pid) -> (время, ответ покупки)


def _shop_ref(uid, pack, pid):
    return f"shop:{uid}:{pack}:{pid}" if pid else f"shop:{uid}:{pack}:{time.time_ns()}"


def _remember_done(uid, pid, payload):
    now = time.time()
    for k in [k for k, (t, _) in _done.items() if now - t > DONE_TTL]:
        _done.pop(k, None)
    _done[(uid, pid)] = (now, payload)


async def _already(s, w, uid, pack, pid):
    """Покупка с этим номером уже прошла: её ответ (вещи — если сервер ещё помнит) или None."""
    if not pid:
        return None
    hit = _done.get((uid, pid))
    if hit:
        return {**hit[1], "dup": True}
    ref = (await s.execute(select(GramTx.ref).where(GramTx.tg_id == uid, GramTx.kind == "shop", GramTx.ref.like(f"shop:{uid}:%:{pid}")))).scalar()
    if not ref:
        return None
    # сервер перезапускался: вещей из ответа уже не вспомнить — телефон выдаст пак по его описанию
    return {"ok": True, "dup": True, "pack": ref.split(":")[2], "balance": g(w.balance), "spent": g(w.spent or 0), "items": []}


async def bought_points(s, uid):
    """Очки навыка, купленные паками магазина (по журналу покупок: ref «shop:<uid>:<пак>:<время>»).
    Нужны пределам PvP (pvpguard): очки из паков законно поднимают прочность и CP выше уровня."""
    import pvpguard
    refs = (await s.execute(select(GramTx.ref).where(GramTx.tg_id == uid, GramTx.kind == "shop"))).scalars().all()
    total = 0
    for ref in refs:
        parts = str(ref).split(":")
        if len(parts) >= 3:
            total += pvpguard.PACK_PTS.get(parts[2], 0)
    return total


async def _spend(s, w, uid, pack, price, push_to_player, sale_pct=0, pid=""):
    """Покупка пака в магазине GRAM (вызывается под очередью покупок игрока)."""
    dup = await _already(s, w, uid, pack, pid)
    if dup:
        return web.json_response(dup)
    nano = int(round(price * NANO))
    if pack == "season":
        import seasonpts
        if await seasonpts.has_ticket(uid):
            return web.json_response({"ok": False, "error": "Билет этого сезона уже куплен"})
    locked_before = (await s.execute(select(GramWallet.locked).where(GramWallet.tg_id == uid))).scalar() or 0
    if not await move(s, uid, -nano, "shop", _shop_ref(uid, pack, pid), "Магазин: " + pack + (f" (распродажа −{sale_pct}%)" if sale_pct else "")):
        return web.json_response({"ok": False, "error": "Не хватает GRAM"})
    await adjust_locked(s, uid, -nano)                # сначала тратятся игровые GRAM из звёзд
    from_locked = min(locked_before, nano)            # столько покупки оплачено звёздами
    await s.execute(update(GramWallet).where(GramWallet.tg_id == uid).values(spent=GramWallet.spent + nano)
                    .execution_options(synchronize_session=False))
    set_committed_value(w, "spent", (w.spent or 0) + nano)
    notes = await pay_referrals(s, uid, nano, from_locked)
    import items
    minted = await items.mint_pack(s, uid, pack)                  # вещи пака регистрируются сервером
    import saveguard
    saveguard.note_purchase(uid, pack)                                 # большой прирост в следующем сохранении — это покупка
    await s.commit()
    import pvpguard
    pvpguard.add_pack(uid, pack)                                       # очки навыка из пака — сразу в пределы PvP
    import vip
    vip.forget(uid)
    if pack == "season":
        import seasonpts
        seasonpts.forget_ticket(uid)                                # билет сразу даёт +60% к дропу                                                # новый VIP действует на дроп сразу
    for who, bonus in notes:
        await push_to_player(who, {"t": "gram", "text": f"Реферальный бонус: +{g(bonus)} GRAM"})
    payload = {"ok": True, "pack": pack, "balance": g(w.balance), "spent": g(w.spent), "items": minted}
    if pid:
        _remember_done(uid, pid, payload)
    return web.json_response(payload)


# ---------- API игрока ----------
async def api_gram(request):
    from webserver import read_auth, push_to_player
    body, user = await read_auth(request)
    op, uid = request.match_info["op"], user["id"]
    sale = await sale_get() if op in ("state", "spend") else None     # до открытия сессии: в SQLite чтение meta не ждёт её
    async with SessionLocal() as s:
        w = await wallet_of(s, uid)
        if op == "state":
            hist = (await s.execute(select(GramTx).where(GramTx.tg_id == uid).order_by(GramTx.ts.desc()).limit(40))).scalars().all()
            wds = (await s.execute(select(GramWithdrawal).where(GramWithdrawal.tg_id == uid).order_by(GramWithdrawal.created.desc()).limit(10))).scalars().all()
            return web.json_response({"ok": True, "balance": g(w.balance), "spent": g(w.spent), "memo": w.memo, "address": GAME_WALLET, "network": TON_NETWORK,
                                      "locked": g(min(w.balance, w.locked or 0)), "withdrawable": g(max(0, w.balance - (w.locked or 0))),
                                      "star_rate": STAR_USD / GRAM_USD, "gram_usd": GRAM_USD, "star_packs": STAR_PACKS,
                                      "min": GRAM_WITHDRAW_MIN, "fee": GRAM_WITHDRAW_FEE, "tp_price": TP_STONE_PRICE, "sale": sale_view(sale),
                                      "hist": [{"kind": x.kind, "amount": g(x.amount), "note": x.note, "ts": x.ts * 1000} for x in hist],
                                      "wds": [{"id": x.id, "amount": g(x.amount), "payout": g(x.payout), "address": x.address, "status": x.status, "ts": x.created * 1000} for x in wds]})
        if op == "shopcheck":
            # прошла ли покупка с этим номером (ответ на неё потерялся). Сама ничего не покупает
            pid = str(body.get("pid", ""))
            if not PID_RE.match(pid):
                return web.json_response({"ok": False, "error": "Неверный номер покупки"})
            import saveguard
            async with saveguard.player_lock(("shop", uid)):          # дождаться покупки, если она ещё идёт
                dup = await _already(s, w, uid, "", pid)
            return web.json_response(dup or {"ok": True, "done": False})
        if op == "spend":
            pack = str(body.get("pack", ""))
            pid = str(body.get("pid", ""))
            pid = pid if PID_RE.match(pid) else ""
            price = sale_price(pack, sale)
            if pack.startswith("tp:"):
                # камни телепортации у Торговца: «tp:<сколько>», цена — за штуку (камни выдаёт телефон)
                try:
                    n = int(pack[3:])
                except ValueError:
                    n = 0
                price = round(TP_STONE_PRICE * n, 4) if 1 <= n <= 999 else None
            if price is None:
                return web.json_response({"ok": False, "error": "Нет такого пака"})
            # списываем ровно ту цену, которую игрок видел: если распродажа началась или закончилась, пока он
            # выбирал, — не покупаем, а присылаем новую цену (магазин перерисуется)
            wrong = None if pack.startswith("tp:") else price_mismatch(price, body.get("expect"))
            if wrong:
                return web.json_response({"ok": False, "error": wrong, "price": price, "sale": sale_view(sale)})
            pct = int(sale["pct"]) if sale and not pack.startswith("tp:") and price != PACK_PRICES.get(pack) else 0
            import saveguard
            # покупки игрока — по очереди: иначе два одновременных запроса билета сезона оба проходили
            # проверку «билета ещё нет» и списывали GRAM дважды
            async with saveguard.player_lock(("shop", uid)):
                return await _spend(s, w, uid, pack, price, push_to_player, pct, pid)
        if op == "withdraw":
            address = str(body.get("address", "")).strip()
            try:
                amount = float(body.get("amount", 0))
            except (TypeError, ValueError, OverflowError):
                amount = 0
            if not math.isfinite(amount):
                amount = 0                               # "nan" проходил обе проверки ниже и ронял запрос (500)
            if not ADDR_RE.match(address):
                return web.json_response({"ok": False, "error": "Проверь TON-адрес"})
            if amount < GRAM_WITHDRAW_MIN or amount > 1_000_000:
                return web.json_response({"ok": False, "error": f"Минимальный вывод {GRAM_WITHDRAW_MIN} GRAM"})
            pending = (await s.execute(select(func.count()).select_from(GramWithdrawal).where(GramWithdrawal.tg_id == uid, GramWithdrawal.status == "pending"))).scalar()
            if pending >= 3:
                return web.json_response({"ok": False, "error": "Не больше трёх заявок одновременно"})
            nano = int(round(amount * NANO))
            if nano > w.balance - (w.locked or 0):
                return web.json_response({"ok": False, "error": f"Для вывода доступно {g(max(0, w.balance - (w.locked or 0)))} GRAM. GRAM из звёзд вывести нельзя"})
            # условие «не трогать GRAM из звёзд» проверяется в том же UPDATE, а не отдельным чтением
            if not await move(s, uid, -nano, "withdraw", f"wd:{uid}:{time.time_ns()}", "Заявка на вывод", keep_locked=True):
                return web.json_response({"ok": False, "error": "Для вывода не хватает GRAM. GRAM из звёзд вывести нельзя"})
            save = (await s.execute(select(GameSave).where(GameSave.tg_id == uid))).scalar_one_or_none()
            s.add(GramWithdrawal(tg_id=uid, nick=(save.nick if save and save.nick else user["name"])[:16], address=address, amount=nano,
                                 payout=int(nano * (1 - GRAM_WITHDRAW_FEE)), created=int(time.time()), updated=int(time.time())))
            await s.commit()
            return web.json_response({"ok": True, "balance": g(w.balance)})
        if op == "stars":
            try:
                stars = int(body.get("stars", 0))
            except (TypeError, ValueError):
                stars = 0
            if stars not in STAR_PACKS:
                return web.json_response({"ok": False, "error": "Нет такого пакета"})
            if not BOT["bot"]:
                return web.json_response({"ok": False, "error": "Бот ещё запускается, попробуй через минуту"})
            from aiogram.types import LabeledPrice
            import botlang
            gram_amount = stars * STAR_USD / GRAM_USD
            link = await BOT["bot"].create_invoice_link(
                title=f"{gram_amount:.2f} GRAM",
                description=botlang.t("invoice_desc", await botlang.lang_of(uid), stars=stars, gram=f"{gram_amount:.4f}"),   # язык игрока
                payload=f"stars:{uid}:{stars}", currency="XTR", prices=[LabeledPrice(label=f"{gram_amount:.2f} GRAM", amount=stars)])
            return web.json_response({"ok": True, "link": link})
        if op == "ref":
            direct = (await s.execute(select(Referral).where(Referral.inviter_id == uid).order_by(Referral.created.desc()))).scalars().all()
            ids = [r.tg_id for r in direct]
            second = int((await s.execute(select(func.count()).select_from(Referral).where(Referral.inviter_id.in_(ids)))).scalar() or 0) if ids else 0
            # в PostgreSQL SUM(bigint) приходит как Decimal — его не умеет JSON, поэтому сразу в int
            earned = int((await s.execute(select(func.coalesce(func.sum(RefEarn.amount), 0)).where(RefEarn.inviter_id == uid))).scalar() or 0)
            per = {}
            for fid, lvl_, amt in (await s.execute(select(RefEarn.friend_id, RefEarn.level, func.sum(RefEarn.amount)).where(RefEarn.inviter_id == uid).group_by(RefEarn.friend_id, RefEarn.level))).all():
                per[fid] = per.get(fid, 0) + int(amt or 0)
            saves = {r.tg_id: r for r in (await s.execute(select(GameSave).where(GameSave.tg_id.in_(ids)))).scalars().all()} if ids else {}
            friends = [{"nick": (saves[f].nick if f in saves and saves[f].nick else "Пилот"), "lvl": (saves[f].lvl if f in saves else 1),
                        "earned": g(per.get(f, 0)), "ts": r.created * 1000} for f, r in zip(ids, direct)]
            name = BOT_USERNAME["name"]
            link = f"https://t.me/{name}?start=ref_{uid}" if name else ""
            return web.json_response({"ok": True, "link": link, "count": len(ids), "second": second, "earned": g(earned), "friends": friends[:100]})
    raise web.HTTPBadRequest(text="bad op")


# ---------- API администратора ----------
async def _admin_sale(body, user):
    """Распродажа: get — что идёт сейчас; start — новая (заменяет текущую); stop — закончить досрочно."""
    action = body.get("action")
    if action == "start":
        sale, err = sale_parse(body)
        if err:
            return web.json_response({"ok": False, "error": err})
        sale["by"] = user["id"]
        await sale_set(sale)
        log.info("Распродажа: −%s%% на %s до %s (админ %s)", sale["pct"], ",".join(sale["tabs"]),
                 time.strftime("%d.%m %H:%M", time.gmtime(sale["end"] + 3 * 3600)), user["id"])
        sale_broadcast(sale)
    elif action == "stop":
        await sale_set(None)
        log.info("Распродажа остановлена (админ %s)", user["id"])
        sale_broadcast(None)
    elif action != "get":
        raise web.HTTPBadRequest(text="bad action")
    _sale["at"] = 0                                   # get и после записи — свежие данные из базы
    return web.json_response({"ok": True, "sale": sale_view(await sale_get()), "tabs": SHOP_TABS,
                              "pct": list(SALE_PCT), "hours": list(SALE_HOURS)})


async def api_gram_admin(request):
    from webserver import read_auth, push_to_player
    body, user = await read_auth(request)
    if not user["admin"]:
        raise web.HTTPForbidden(text="not admin")
    op = request.match_info["op"]
    if op == "sale":
        return await _admin_sale(body, user)
    async with SessionLocal() as s:
        if op == "list":
            wds = (await s.execute(select(GramWithdrawal).where(GramWithdrawal.status == "pending").order_by(GramWithdrawal.created))).scalars().all()
            # отчёт перед выводом (решение владельца 15.12.2026): маркет за 7 дней, убийств в сутки, часов в сети
            import playstat
            reps = {}
            for uid_ in {x.tg_id for x in wds}:
                r_ = await playstat.report(s, uid_)
                for k in ("market_in", "market_out", "paid_in", "shop", "mob_in"):
                    r_[k] = g(r_[k])
                reps[uid_] = r_
            um = (await s.execute(select(GramTx).where(GramTx.kind == "unmatched").order_by(GramTx.ts.desc()).limit(20))).scalars().all()
            total = int((await s.execute(select(func.coalesce(func.sum(GramWallet.balance), 0)))).scalar() or 0)   # Decimal → int для JSON
            return web.json_response({"ok": True, "network": TON_NETWORK, "address": GAME_WALLET, "total": g(total),
                                      "wds": [{"id": x.id, "nick": x.nick, "address": x.address, "amount": g(x.amount), "payout": g(x.payout), "ts": x.created * 1000,
                                               "rep": reps.get(x.tg_id)} for x in wds],
                                      "unmatched": [{"amount": g(x.amount), "note": x.note, "ts": x.ts * 1000} for x in um]})
        if op == "decide":
            try:
                wd_id = int(body.get("id", 0))
            except (TypeError, ValueError, OverflowError):
                wd_id = 0
            wd = (await s.execute(select(GramWithdrawal).where(GramWithdrawal.id == wd_id))).scalar_one_or_none()
            if not wd or wd.status != "pending":
                return web.json_response({"ok": False, "error": "Заявка уже обработана"})
            action = body.get("action")
            if action not in ("paid", "reject"):
                raise web.HTTPBadRequest(text="bad action")
            # два нажатия подряд: статус меняет только первый запрос
            claimed = await s.execute(update(GramWithdrawal).where(GramWithdrawal.id == wd.id, GramWithdrawal.status == "pending")
                                      .values(status="paid" if action == "paid" else "rejected", updated=int(time.time()))
                                      .execution_options(synchronize_session=False))
            if claimed.rowcount != 1:
                return web.json_response({"ok": False, "error": "Заявка уже обработана"})
            if action == "paid":
                wd.tx_hash = str(body.get("tx", ""))[:120]
                text = f"Вывод {g(wd.payout)} GRAM выполнен"
            elif action == "reject":
                await move(s, wd.tg_id, wd.amount, "refund", f"refund:{wd.id}", "Возврат: заявка отклонена")
                text = f"Заявка на вывод отклонена, {g(wd.amount)} GRAM вернулись на баланс"
            else:
                raise web.HTTPBadRequest(text="bad action")
            await s.commit()
            # след в журнале сервера: какой админ и что решил по заявке (деньги — должен быть виден автор)
            log.warning("Вывод GRAM: заявка %s игрока %s на %s GRAM — %s, админ @%s%s", wd.id, wd.tg_id, g(wd.amount),
                        "выплачено" if action == "paid" else "отклонено, сумма возвращена", user["username"] or user["id"],
                        f", tx {wd.tx_hash}" if action == "paid" and wd.tx_hash else "")
            await push_to_player(wd.tg_id, {"t": "gram", "text": text})
            return web.json_response({"ok": True})
        if op == "credit":
            # тестовые начисления разрешены только в тестовой сети
            if TON_NETWORK == "mainnet":
                return web.json_response({"ok": False, "error": "В основной сети начислять GRAM вручную нельзя"})
            target = str(body.get("target", "me")).strip().lstrip("@").lower()
            if target in ("", "me"):
                uid = user["id"]
            else:
                from webserver import admin_find
                row = await admin_find(s, target)                    # по @нику или id игрока
                if not row:
                    return web.json_response({"ok": False, "error": "Игрок не найден"})
                uid = row.tg_id
            try:
                amount = float(body.get("amount", 10))
            except (TypeError, ValueError, OverflowError):
                amount = 10.0
            amount = max(0.01, min(10000.0, amount if math.isfinite(amount) else 10.0))
            await move(s, uid, int(amount * NANO), "test", f"test:{uid}:{time.time_ns()}", "Тестовое начисление")
            await s.commit()
            await push_to_player(uid, {"t": "gram", "text": f"Тестовое начисление: +{amount} GRAM"})
            return web.json_response({"ok": True})
    raise web.HTTPBadRequest(text="bad op")


async def migrate_market_to_gram():
    """Лоты маркета раньше стоили лом. При переходе на GRAM старые лоты снимаются, предметы возвращаются продавцам."""
    from models import MarketLot, Grant
    async with SessionLocal() as s:
        done = (await s.execute(select(Meta).where(Meta.key == "market_gram"))).scalar_one_or_none()
        if done:
            return
        lots = (await s.execute(select(MarketLot))).scalars().all()
        for lot in lots:
            it = json.loads(lot.item)
            s.add(Grant(tg_id=lot.seller_id, kind="item", payload=json.dumps({"amount": it.get("n", 1), "item": it["id"], "grade": it.get("g", 0)}),
                        by_admin="market", created=int(time.time())))
        await s.execute(MarketLot.__table__.delete())
        s.add(Meta(key="market_gram", value="1"))
        await s.commit()
        if lots:
            log.info("Маркет переведён на GRAM: %s старых лотов возвращены продавцам", len(lots))


def setup(app):
    app.router.add_post("/api/gram/admin/{op}", api_gram_admin)
    app.router.add_post("/api/gram/{op}", api_gram)
