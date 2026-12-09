"""Боты нагрузочного теста переподключаются после обрыва, как игра (ТЗ: «отключаться и повторно подключаться»).
На staging прокси Railway разом закрывал по ~30 соединений: без переподключения прогон на 100 к концу шёл с одним ботом.
Настоящий Bot.run из loadtest.py, соединения заменены сценарием. Запуск: python -m unittest test_loadtest_reconnect
"""
import asyncio
import random
import textwrap
import time
import types
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parent / "loadtest.py").read_text(encoding="utf-8")
a = SRC.index("    async def run(self, stop_at):")
RUN_SRC = textwrap.dedent(SRC[a:SRC.index("    async def session(self, stop_at, first=True):")])
ns = {"time": time, "random": random, "asyncio": asyncio}
exec(RUN_SRC, ns)


class FakeBot:
    run = ns["run"]

    def __init__(self, script, stuck=False, reconnect=True):
        self.script, self.calls = list(script), []
        self.stuck = stuck
        self.args = types.SimpleNamespace(reconnect=reconnect)

    async def session(self, stop_at, first=True):
        self.calls.append(first)
        return self.script.pop(0) if self.script else False


async def no_sleep(_):
    return None


class Reconnect(unittest.TestCase):
    def go(self, bot):
        orig = asyncio.sleep
        asyncio.sleep = no_sleep
        try:
            asyncio.run(bot.run(time.time() + 60))
        finally:
            asyncio.sleep = orig
        return bot.calls

    def test_reconnects_after_drops(self):
        self.assertEqual(self.go(FakeBot([True, True, False])), [True, False, False])   # первый вход, два повтора

    def test_clean_end_no_reconnect(self):
        self.assertEqual(self.go(FakeBot([False])), [True])

    def test_stuck_bot_stays_out(self):
        self.assertEqual(self.go(FakeBot([True, False], stuck=True)), [True])

    def test_can_be_disabled(self):
        self.assertEqual(self.go(FakeBot([True, False], reconnect=False)), [True])

    def test_session_reports_drop(self):
        sess = SRC[SRC.index("    async def session(self, stop_at, first=True):"):SRC.index("    async def sender(self, stop_at):")]
        self.assertIn("dropped = self.ws.closed and time.time() < stop_at - 1", sess)
        self.assertIn("return dropped", sess)
        self.assertIn('"connected" if first else "reconnected"', sess)


if __name__ == "__main__":
    unittest.main()
