"""Бот — только вход в игру: /start с кнопкой «Играть» (и реферальной ссылкой) и напоминания о событиях
(notify.py). Других команд нет (профиль и рейд в чате убраны): всё происходит в самой игре."""
import logging

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from sqlalchemy import select

from bot_utils import too_fast
from config import WEBAPP_URL
from db import SessionLocal
from models import GameSave

router = Router()
log = logging.getLogger("bot")


def play_keyboard():
    # Кнопка, открывающая игру внутри Telegram
    if not WEBAPP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎮 Играть", web_app=WebAppInfo(url=WEBAPP_URL))]])


@router.message(CommandStart())
async def cmd_start(message: Message):
    import funnel
    import notify
    uid = message.from_user.id
    funnel.mark(uid, "bot_start")
    # реферальная ссылка: t.me/бот?start=ref_<id пригласившего>
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_") and parts[1][4:].isdigit():
        import gram
        if await gram.bind_referral(uid, int(parts[1][4:])):
            await message.answer("🤝 Ты пришёл по приглашению друга. Удачной охоты, пилот!")
    try:
        await notify.set_flag(uid, blocked=False)      # снова написал боту — напоминания ему снова доходят
    except Exception:
        log.exception("bot_notify: не удалось снять отметку блокировки")
    async with SessionLocal() as s:
        nick = (await s.execute(select(GameSave.nick).where(GameSave.tg_id == uid))).scalar()
    hello = f"С возвращением, {nick}!" if nick else "Добро пожаловать в MetalWar — мир боевых роботов!"
    await message.answer(
        f"{hello}\n\nЖми «Играть» — робот ждёт в ангаре.\n"
        "За 30 минут до мирового босса и «Кровавой башни» пришлю напоминание.",
        reply_markup=play_keyboard(),
    )


@router.message(F.chat.type == "private", F.text)
async def any_text(message: Message):
    """Команд нет: на любое сообщение — подсказка с кнопкой (не чаще раза в 30 секунд)."""
    if too_fast("hint", message.from_user.id, 30):
        return
    await message.answer("Игра открывается кнопкой «Играть» 👇", reply_markup=play_keyboard())
