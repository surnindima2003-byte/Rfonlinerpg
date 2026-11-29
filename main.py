import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import MenuButtonWebApp, WebAppInfo

from config import BOT_TOKEN, WEBAPP_URL, PORT, ADMIN_USERNAMES, ADMIN_IDS
from db import init_db
from webserver import start_web, stop_web
import start_handlers as start
import stars_handlers as stars
import notify


async def main():
    logging.basicConfig(level=logging.INFO)
    await init_db()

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
    asyncio.run(main())
