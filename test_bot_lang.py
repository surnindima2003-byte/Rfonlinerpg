"""Бот говорит на языке игрока: все тексты бота — на 6 языках игры.

Язык — тот, что выбран в игре (приходит с сохранением), а пока игрок не играл — из Telegram, как в самой игре.
Запуск: python -m unittest test_bot_lang
"""
import asyncio
import re
import string
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

for m in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    sys.modules.setdefault(m, MagicMock())

import botlang  # noqa: E402
import notify  # noqa: E402

ROOT = Path(__file__).resolve().parent
MSK = timezone(timedelta(hours=3))


def fields(s):
    return {f for _, f, _, _ in string.Formatter().parse(s) if f}


class Texts(unittest.TestCase):
    def test_every_text_in_six_languages(self):
        self.assertEqual(botlang.LANGS, ("ru", "en", "uk", "es", "tr", "pt"))
        for key, tr in botlang.TEXTS.items():
            self.assertEqual(set(tr), set(botlang.LANGS), key)
            for lang, s in tr.items():
                self.assertTrue(s.strip(), (key, lang))
                self.assertEqual(fields(s), fields(tr["ru"]), (key, lang))       # одинаковые подстановки
                if lang != "ru" and lang != "uk":
                    self.assertFalse(re.search("[а-яё]", s, re.I), (key, lang))   # нет забытого русского

    def test_language_choice_like_the_game(self):
        n = botlang.norm
        self.assertEqual(n("ru"), "ru")
        self.assertEqual(n("be"), "ru")
        self.assertEqual(n("kk"), "ru")
        self.assertEqual(n("uk"), "uk")
        self.assertEqual(n("pt-br"), "pt")
        self.assertEqual(n("TR"), "tr")
        self.assertEqual(n("de"), "en")
        self.assertEqual(n(""), "ru")
        self.assertEqual(n(None), "ru")

    def test_unknown_language_falls_back(self):
        self.assertEqual(botlang.t("hint", "xx"), botlang.TEXTS["hint"]["en"])

    def test_reminders_use_game_names(self):
        start = int(datetime(2026, 11, 30, 20, 0, tzinfo=MSK).timestamp())
        self.assertIn("Rust Overlord", notify.text("boss", start, "en"))
        self.assertIn("20:00", notify.text("boss", start, "en"))
        self.assertIn("Pas Efendisi", notify.text("boss", start, "tr"))
        self.assertIn("Torre de Sangre", notify.text("tower", start + 1800, "es"))
        self.assertIn("20:30", notify.text("tower", start + 1800, "es"))
        self.assertIn("Владыка Ржавчины", notify.text("boss", start, "ru"))


class Remember(unittest.TestCase):
    def test_writes_only_on_change(self):
        calls = []

        async def store(uid, lang):
            calls.append((uid, lang))

        botlang._cache.clear()
        old = botlang._store
        botlang._store = store
        try:
            async def go():
                await botlang.remember(1, "en")
                await botlang.remember(1, "en")
                await botlang.remember(1, "tr")
                await botlang.remember(2, "zz")          # не язык игры — не пишем
                return await botlang.lang_of(1, "ru")
            self.assertEqual(asyncio.run(go()), "tr")    # язык игры важнее языка Telegram
        finally:
            botlang._store = old
        self.assertEqual(calls, [(1, "en"), (1, "tr")])


class NoRussianLeftInBot(unittest.TestCase):
    PHRASES = ("Игра открывается кнопкой", "Оплата получена", "Счёт устарел", "Напоминания выключены", "Через 30 минут",
               "завершён! Ты занял", "Пополнение игрового баланса", "Ты пришёл по приглашению", "С возвращением", "Не присылать")

    def test_texts_only_in_botlang(self):
        for f in ("start_handlers.py", "stars_handlers.py", "notify.py", "seasonpts.py", "gram.py"):
            src = (ROOT / f).read_text(encoding="utf-8")
            for p in self.PHRASES:
                self.assertNotIn(p, src, (f, p))

    def test_game_language_reaches_bot(self):
        web = (ROOT / "webserver.py").read_text(encoding="utf-8")
        a = web.index("async def api_save(")
        self.assertIn("botlang.remember(", web[a:web.index("async def api_ack(", a)])
        self.assertIn('lang: Mapped[str]', (ROOT / "models.py").read_text(encoding="utf-8").split('__tablename__ = "bot_notify"')[1].split("class ")[0])


if __name__ == "__main__":
    unittest.main()
