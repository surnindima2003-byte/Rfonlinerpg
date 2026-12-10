import asyncio
import logging
import os
import signal
import sys

import logsetup

from aiogram import Bot, Dispatcher
from aiogram.types import MenuButtonWebApp, WebAppInfo

from config import BOT_TOKEN, WEBAPP_URL, PORT, ADMIN_USERNAMES, ADMIN_IDS, ENV_NAME
from db import init_db_wait
from webserver import start_web, stop_web
import start_handlers as start
import stars_handlers as stars
import notify


def bot_disabled():
    """Сервер без Telegram-бота: только staging (нагрузочный тест). BOT_TOKEN там — просто ключ подписи входа
    (Railway генерирует его сам), с боевым ботом ничего не пересекается. На боевом сервере переменная не действует."""
    if os.getenv("BOT_DISABLED", "") != "1":
        return False
    if ENV_NAME != "staging":
        logging.error("BOT_DISABLED=1 действует только при ENV_NAME=staging — бот запускается как обычно")
        return False
    return True


async def web_only():
    """Игра и API без бота: ждём сигнала остановки от Railway и плавно гасим мир."""
    logging.warning("Бот отключён (BOT_DISABLED=1, staging): работает только игра и API")
    await start_web(PORT)
    import backup
    asyncio.create_task(backup.backup_loop())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await stop.wait()
    finally:
        await stop_web()


async def main():
    logsetup.setup()                       # INFO — в stdout, предупреждения и ошибки — в stderr (см. logsetup.py)
    await init_db_wait()                   # база могла ещё не подняться (общий перезапуск) — ждём, а не падаем
    if bot_disabled():
        import gram
        await gram.migrate_locked_column()
        await web_only()
        return

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    # порядок важен: оплата звёздами и кнопки напоминаний — раньше подсказки «жми Играть» на любой текст
    dp.include_router(stars.router)
    dp.include_router(notify.router)
    dp.include_router(start.router)

    # страница игры, API и живой мир на том же сервере
    import gram
    await gram.migrate_locked_column()
    gram.BOT["bot"] = bot
    await start_web(PORT)
    import backup
    asyncio.create_task(backup.backup_loop())
    try:
        import gram
        gram.BOT_USERNAME["name"] = (await bot.get_me()).username or ""
    except Exception as e:
        logging.warning("Не удалось узнать имя бота: %s", e)
    logging.info("Администраторы игры: %s; по id: %s", ", ".join("@" + a for a in ADMIN_USERNAMES) or "—",
                 ", ".join(map(str, sorted(ADMIN_IDS))) or "не заданы (username закрепится за id при первом входе)")

    if WEBAPP_URL:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Играть", web_app=WebAppInfo(url=WEBAPP_URL))
        )
    else:
        logging.warning("WEBAPP_URL не задан: кнопка «Играть» не появится")
    # команд у бота нет: убираем меню «/» (в том числе заданное раньше через BotFather)
    try:
        await bot.delete_my_commands()
    except Exception as e:
        logging.warning("Не удалось убрать команды бота: %s", e)
    asyncio.create_task(notify.loop(bot))              # напоминания за 30 минут до событий

    # Накопившиеся обновления НЕ выбрасываем: среди них могут быть successful_payment — игрок заплатил звёздами,
    # пока бот перезапускался. Раньше такие платежи терялись: звёзды списаны, GRAM не зачислен.
    # Повторно платёж не зачислится — gram.credit_stars проверяет charge_id.
    await bot.delete_webhook(drop_pending_updates=False)
    try:
        # start_polling сам ловит SIGTERM от Railway и возвращает управление — тогда плавно гасим мир
        await dp.start_polling(bot)
    finally:
        await stop_web()
        await bot.session.close()


if __name__ == "__main__":
    # интервал переключения GIL: по умолчанию 5 мс, и проснувшийся event loop ждёт, пока потоки базы по очереди
    # отработают свои 5 мс. 2 мс — цикл получает GIL быстрее (сторож event loop, staging 09.12). 0 — не трогать
    _gil_ms = float(os.getenv("GIL_SWITCH_MS", "2") or 0)
    if _gil_ms > 0:
        sys.setswitchinterval(_gil_ms / 1000)
    asyncio.run(main())
