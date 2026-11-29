"""Бот: только кнопка «Играть» и напоминания за 30 минут до событий по расписанию.

Запуск: python -m unittest test_bot_notify
"""
import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

for m in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    sys.modules.setdefault(m, MagicMock())

import notify  # noqa: E402

ROOT = Path(__file__).resolve().parent
MSK = timezone(timedelta(hours=3))


def msk(y, mo, d, h, mi):
    return int(datetime(y, mo, d, h, mi, tzinfo=MSK).timestamp())


# 30.11.2026 — понедельник (день мирового босса), 01.12.2026 — вторник
MON, TUE = (2026, 11, 30), (2026, 12, 1)


class Due(unittest.TestCase):
    def keys(self, now, sent=None):
        return [k for k, _ in notify.due(now, sent or {})]

    def test_boss_30_min_before(self):
        self.assertIn("boss", self.keys(msk(*MON, 19, 30)))
        self.assertIn("boss", self.keys(msk(*MON, 19, 50)))       # сервер перезапускался — напомним позже, но до начала
        self.assertNotIn("boss", self.keys(msk(*MON, 19, 29)))
        self.assertNotIn("boss", self.keys(msk(*MON, 20, 1)))     # уже идёт — не напоминаем

    def test_boss_only_on_its_days(self):
        self.assertNotIn("boss", self.keys(msk(*TUE, 19, 40)))

    def test_tower_every_day(self):
        for day in (MON, TUE):
            self.assertIn("tower", self.keys(msk(*day, 20, 0)))
            self.assertNotIn("tower", self.keys(msk(*day, 19, 59)))
            self.assertNotIn("tower", self.keys(msk(*day, 20, 31)))   # запись уже открыта

    def test_once_per_start(self):
        now = msk(*MON, 19, 35)
        start = dict(notify.due(now, {}))["boss"]
        self.assertEqual(start, msk(*MON, 20, 0))
        self.assertNotIn("boss", self.keys(now, {"boss": start}))
        # следующий босс (среда) — снова напомним
        self.assertIn("boss", self.keys(msk(2026, 12, 2, 19, 31), {"boss": start}))

    def test_text_has_time_and_event(self):
        t = notify.text("boss", msk(*MON, 20, 0))
        self.assertIn("20:00", t)
        self.assertIn("30 минут", t)
        self.assertIn("босс", t.lower())
        t = notify.text("tower", msk(*MON, 20, 30))
        self.assertIn("20:30", t)
        self.assertIn("башн", t.lower())


class Forbidden(Exception):
    pass


Forbidden.__name__ = "TelegramForbiddenError"


class RetryAfter(Exception):
    def __init__(self, sec):
        super().__init__("flood")
        self.retry_after = sec


class Broadcast(unittest.TestCase):
    def test_blocked_and_flood(self):
        sent, slept = [], []

        class Bot:
            flood = True

            async def send_message(self, uid, text, reply_markup=None):
                if uid == 2:
                    raise Forbidden("bot was blocked by the user")
                if uid == 3 and Bot.flood:
                    Bot.flood = False
                    raise RetryAfter(1)
                sent.append(uid)

        async def fake_sleep(sec):
            slept.append(sec)

        res = asyncio.run(notify.broadcast(Bot(), [1, 2, 3, 4], "hi", None, sleep=fake_sleep))
        self.assertEqual(sent, [1, 3, 4])
        self.assertEqual(res["blocked"], [2])
        self.assertEqual(res["sent"], 3)
        self.assertIn(1, slept)                      # подождали, сколько просил Telegram, и отправили снова

    def test_other_errors_do_not_stop(self):
        class Bot:
            async def send_message(self, uid, text, reply_markup=None):
                if uid == 1:
                    raise RuntimeError("network")

        async def no_sleep(sec):
            pass

        res = asyncio.run(notify.broadcast(Bot(), [1, 2], "hi", None, sleep=no_sleep))
        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["blocked"], [])


class BotHasNoCommands(unittest.TestCase):
    def setUp(self):
        self.start = (ROOT / "start_handlers.py").read_text(encoding="utf-8")
        self.main = (ROOT / "main.py").read_text(encoding="utf-8")

    def test_only_start(self):
        for cmd in ('Command("play")', 'Command("profile")', 'Command("explore")', "/profile", "/explore", "/play"):
            self.assertNotIn(cmd, self.start)
        self.assertNotIn("profile_handlers", self.main)
        self.assertNotIn("explore_handlers", self.main)

    def test_menu_commands_removed_and_reminders_started(self):
        self.assertIn("delete_my_commands", self.main)
        self.assertIn("notify.loop(bot)", self.main)
        self.assertIn("notify.router", self.main)

    def test_reminders_survive_wipe(self):
        web = (ROOT / "webserver.py").read_text(encoding="utf-8")
        a = web.index("KEEP_ON_WIPE = {")
        self.assertIn('"bot_notify"', web[a:web.index("}", a)])
        self.assertIn('__tablename__ = "bot_notify"', (ROOT / "models.py").read_text(encoding="utf-8"))

    def test_reminder_can_be_turned_off(self):
        src = (ROOT / "notify.py").read_text(encoding="utf-8")
        self.assertIn('"ntf:off"', src)
        self.assertIn('"ntf:on"', src)


if __name__ == "__main__":
    unittest.main()
