"""Напоминания в Telegram за 30 минут до событий по расписанию.

Бот — только вход в игру: команд нет, есть кнопка «Играть» и эти напоминания. Сейчас по расписанию идут
мировой босс (пн, ср, пт, вс в 20:00 МСК) и «Кровавая башня» (каждый день в 20:30 МСК, запись 5 минут);
остальные события доступны всегда — о них напоминать нечего.

* Кому: игрокам, заходившим в игру за последние ACTIVE_DAYS дней, кроме выключивших напоминания кнопкой
  под сообщением и заблокировавших бота (таблица bot_notify, переживает вайп).
* Один раз на каждое начало: какие напоминания уже ушли, хранится в meta (META_KEY) — перезапуск сервера
  в окне напоминания не присылает его второй раз. Если сервер лежал в 19:30, напомним позже, но до начала.
* Рассылка не быстрее ~20 сообщений в секунду (лимит Telegram — 30); на «подождите» (RetryAfter) ждём
  столько, сколько просит Telegram, и отправляем снова; заблокировавших бота отмечаем и больше не пишем им.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import metrics
import tower
import worldboss

log = logging.getLogger("notify")

MSK = timezone(timedelta(hours=3))
AHEAD = 30 * 60                 # за сколько секунд до начала напоминаем
ACTIVE_DAYS = 14                # кто не заходил дольше — не тревожим
PAUSE = 0.05                    # между сообщениями (~20 в секунду)
TICK = 30                       # как часто проверяем расписание
META_KEY = "notify_sent"

EVENTS = (
    ("boss", lambda now: worldboss.next_start(now)),
    ("tower", lambda now: tower.next_open(now)),
)


def due(now, sent):
    """[(событие, начало)] — до начала не больше AHEAD секунд, и об этом начале ещё не напоминали."""
    out = []
    for key, nxt in EVENTS:
        start = int(nxt(now))
        if 0 < start - now <= AHEAD and sent.get(key) != start:
            out.append((key, start))
    return out


def text(key, start):
    hm = datetime.fromtimestamp(start, MSK).strftime("%H:%M")
    if key == "boss":
        return (f"⚔ Через 30 минут — мировой босс «{worldboss.NAME}» (в {hm} МСК).\n"
                "Портал в логово откроется в ангаре. Бей вместе со всеми и забирай добычу!")
    return (f"🩸 Через 30 минут открывается «Кровавая башня» (в {hm} МСК).\n"
            "Запись всего 5 минут — заходи в игру заранее.")


def keyboard(on=True):
    """Под напоминанием: «Играть» и выключение (или обратное включение) напоминаний."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    from config import WEBAPP_URL
    rows = [[InlineKeyboardButton(text="🎮 Играть", web_app=WebAppInfo(url=WEBAPP_URL))]] if WEBAPP_URL else []
    rows.append([InlineKeyboardButton(text="🔕 Не присылать напоминания", callback_data="ntf:off") if on
                 else InlineKeyboardButton(text="🔔 Снова присылать напоминания", callback_data="ntf:on")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def broadcast(bot, ids, msg, kb, sleep=asyncio.sleep):
    """Отправить всем; вернуть {"sent": число, "blocked": [id заблокировавших бота]}."""
    sent, blocked = 0, []
    for uid in ids:
        for attempt in range(3):
            try:
                await bot.send_message(uid, msg, reply_markup=kb)
                sent += 1
            except Exception as e:                      # aiogram.exceptions — по имени, чтобы модуль не зависел от aiogram
                wait = getattr(e, "retry_after", None)
                if wait is not None and attempt < 2:
                    await sleep(float(wait))
                    continue
                if type(e).__name__ == "TelegramForbiddenError":
                    blocked.append(uid)                 # заблокировал бота или ни разу его не запускал
                else:
                    log.info("напоминание %s не ушло: %s", uid, e)
            break
        await sleep(PAUSE)
    return {"sent": sent, "blocked": blocked}


# ---------- база ----------

async def recipients(now):
    from sqlalchemy import select
    from db import SessionLocal
    from models import BotNotify, GameSave
    async with SessionLocal() as s:
        ids = set((await s.execute(select(GameSave.tg_id).where(GameSave.updated >= int(now) - ACTIVE_DAYS * 86400))).scalars().all())
        skip = set((await s.execute(select(BotNotify.tg_id).where((BotNotify.off == True) | (BotNotify.blocked == True)))).scalars().all())  # noqa: E712
    return sorted(ids - skip)


async def set_flag(uid, **flags):
    """Запись в bot_notify: off (выключил напоминания) и/или blocked (бот заблокирован)."""
    from sqlalchemy import update
    from db import SessionLocal
    from db_atomic import insert_ignore
    from models import BotNotify
    async with SessionLocal() as s:
        await s.execute(insert_ignore(BotNotify.__table__, tg_id=uid, off=False, blocked=False, updated=0))
        await s.execute(update(BotNotify).where(BotNotify.tg_id == uid).values(updated=int(time.time()), **flags)
                        .execution_options(synchronize_session=False))
        await s.commit()


async def _load_sent():
    from sqlalchemy import select
    from db import SessionLocal
    from models import Meta
    try:
        async with SessionLocal() as s:
            row = (await s.execute(select(Meta).where(Meta.key == META_KEY))).scalar_one_or_none()
        data = json.loads(row.value) if row and row.value else {}
        return {k: int(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        log.exception("напоминания: не удалось прочитать, что уже отправлено")
        return {}


async def _save_sent(sent):
    from sqlalchemy import update
    from db import SessionLocal
    from db_atomic import insert_ignore
    from models import Meta
    value = json.dumps(sent)
    async with SessionLocal() as s:
        await s.execute(insert_ignore(Meta.__table__, key=META_KEY, value=value))
        await s.execute(update(Meta).where(Meta.key == META_KEY).values(value=value).execution_options(synchronize_session=False))
        await s.commit()


async def _send(bot, key, start):
    try:
        ids = await recipients(time.time())
        res = await broadcast(bot, ids, text(key, start), keyboard())
        for uid in res["blocked"]:
            await set_flag(uid, blocked=True)
        metrics.inc("notify." + key, res["sent"])
        log.info("Напоминание «%s»: отправлено %s из %s, бот заблокирован у %s", key, res["sent"], len(ids), len(res["blocked"]))
    except Exception:
        log.exception("напоминание «%s» не разослано", key)


async def loop(bot):
    sent = await _load_sent()
    while True:
        try:
            for key, start in due(time.time(), sent):
                sent[key] = start
                await _save_sent(sent)                  # сначала отметка: перезапуск посреди рассылки не повторит её
                asyncio.create_task(_send(bot, key, start))
        except Exception:
            log.exception("напоминания: ошибка проверки расписания")
        await asyncio.sleep(TICK)


# ---------- кнопки под напоминанием ----------

def _router():
    from aiogram import F, Router
    from aiogram.types import CallbackQuery
    r = Router()

    @r.callback_query(F.data.in_({"ntf:off", "ntf:on"}))
    async def toggle(cb: CallbackQuery):
        off = cb.data == "ntf:off"
        await set_flag(cb.from_user.id, off=off, blocked=False)
        await cb.answer("Напоминания выключены" if off else "Напоминания включены")
        try:
            await cb.message.edit_reply_markup(reply_markup=keyboard(on=not off))
        except Exception:
            pass
    return r


try:
    router = _router()
except ImportError:                                     # тесты без aiogram
    router = None
