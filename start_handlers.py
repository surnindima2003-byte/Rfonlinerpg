"""Бот — только вход в игру: /start с кнопкой «Играть» (и реферальной ссылкой) и напоминания о событиях
(notify.py). Других команд нет (профиль и рейд в чате убраны): всё происходит в самой игре.
Тексты — на языке игрока (botlang.py)."""
import logging

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo
from sqlalchemy import select

import botlang
from bot_utils import too_fast
from config import WEBAPP_URL
from db import SessionLocal
from models import GameSave

router = Router()
log = logging.getLogger("bot")


def play_keyboard(lang="ru"):
    # Кнопка, открывающая игру внутри Telegram
    if not WEBAPP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=botlang.t("play", lang), web_app=WebAppInfo(url=WEBAPP_URL))]])


@router.message(CommandStart())
async def cmd_start(message: Message):
    import funnel
    import notify
    uid = message.from_user.id
    lang = await botlang.lang_of(uid, message.from_user.language_code)
    funnel.mark(uid, "bot_start")
    # реферальная ссылка: t.me/бот?start=ref_<id пригласившего>
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_") and parts[1][4:].isdigit():
        import gram
        if await gram.bind_referral(uid, int(parts[1][4:])):
            await message.answer(botlang.t("ref_ok", lang))
    try:
        await notify.set_flag(uid, blocked=False)      # снова написал боту — напоминания ему снова доходят
    except Exception:
        log.exception("bot_notify: не удалось снять отметку блокировки")
    if WEBAPP_URL:
        try:                                            # кнопка меню чата — тоже на языке игрока
            await message.bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonWebApp(
                text=botlang.t("menu_play", lang), web_app=WebAppInfo(url=WEBAPP_URL)))
        except Exception as e:
            log.info("кнопка меню для %s: %s", uid, e)
    async with SessionLocal() as s:
        nick = (await s.execute(select(GameSave.nick).where(GameSave.tg_id == uid))).scalar()
    hello = botlang.t("hello_back", lang, nick=nick) if nick else botlang.t("hello_new", lang)
    await message.answer(f"{hello}\n\n{botlang.t('start_body', lang)}", reply_markup=play_keyboard(lang))


@router.message(F.chat.type == "private", F.text)
async def any_text(message: Message):
    """Команд нет: на любое сообщение — подсказка с кнопкой (не чаще раза в 30 секунд)."""
    if too_fast("hint", message.from_user.id, 30):
        return
    lang = await botlang.lang_of(message.from_user.id, message.from_user.language_code)
    await message.answer(botlang.t("hint", lang), reply_markup=play_keyboard(lang))
