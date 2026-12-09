"""Сервер стартовал раньше базы: ждёт её (2, 4, 8… до 30 с, не дольше DB_START_WAIT), а не падает сразу.

Код init_db_wait берётся из db.py и исполняется с заглушками. Запуск: python -m unittest test_db_start_wait
"""
import asyncio
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = (ROOT / "db.py").read_text(encoding="utf-8")


class OperationalError(Exception):
    pass


class Log:
    def __init__(self):
        self.lines = []

    def warning(self, msg, *a):
        self.lines.append(msg % a)


def load(fail_times, err=OperationalError):
    a = SRC.index("async def init_db_wait")
    code = SRC[a:SRC.index("async def db_ping", a)]
    calls = {"n": 0}

    async def init_db():
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise err("could not connect to server: Connection refused\n\tIs the server running")
        return "ok"
    sa_exc = types.SimpleNamespace(OperationalError=OperationalError, InterfaceError=OperationalError)
    ns = {"asyncio": asyncio, "init_db": init_db, "sa_exc": sa_exc, "log": Log(), "DB_START_WAIT": 300}
    exec(code, ns)
    slept = []

    async def sleep(s):
        slept.append(s)
    return ns, calls, slept, sleep


class StartWait(unittest.TestCase):
    def test_waits_then_starts(self):
        ns, calls, slept, sleep = load(4)
        self.assertEqual(asyncio.run(ns["init_db_wait"](sleep=sleep)), "ok")
        self.assertEqual(calls["n"], 5)
        self.assertEqual(slept, [2, 4, 8, 16])
        self.assertEqual(len(ns["log"].lines), 4)
        self.assertNotIn("Is the server", ns["log"].lines[0])          # только первая строка ошибки

    def test_pause_capped(self):
        ns, _, slept, sleep = load(8)
        asyncio.run(ns["init_db_wait"](sleep=sleep))
        self.assertEqual(max(slept), 30)

    def test_gives_up_after_limit(self):
        ns, _, slept, sleep = load(10 ** 6)
        with self.assertRaises(OperationalError):
            asyncio.run(ns["init_db_wait"](max_wait=60, sleep=sleep))
        self.assertLessEqual(sum(slept), 60)

    def test_other_errors_not_retried(self):
        ns, calls, slept, sleep = load(5, err=KeyError)
        with self.assertRaises(KeyError):
            asyncio.run(ns["init_db_wait"](sleep=sleep))
        self.assertEqual((calls["n"], slept), (1, []))

    def test_main_uses_it(self):
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("await init_db_wait()", main)
        self.assertNotIn("await init_db()", main)


if __name__ == "__main__":
    unittest.main()
