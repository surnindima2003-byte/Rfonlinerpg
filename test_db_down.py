"""База недоступна: HTTP API отвечает 503 «попробуй позже», а не 500 с traceback на каждый запрос.

Код middleware берётся из webserver.py и исполняется с заглушками aiohttp/SQLAlchemy (их в тестовом окружении нет).
Запуск: python -m unittest test_db_down
"""
import asyncio
import time
import types
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = (ROOT / "webserver.py").read_text(encoding="utf-8")


class OperationalError(Exception):
    pass


class InterfaceError(Exception):
    pass


class PoolTimeout(Exception):
    pass


class Resp:
    def __init__(self, text="", status=200, headers=None):
        self.text, self.status, self.headers = text, status, headers or {}


class Log:
    def __init__(self):
        self.lines = []

    def error(self, msg, *a):
        self.lines.append(msg % a)


def load():
    a = SRC.index("DB_DOWN = (")
    code = SRC[a:SRC.index("async def start_web", a)]
    web = types.SimpleNamespace(middleware=lambda f: f, Response=Resp)
    counters = Counter()
    sa_exc = types.SimpleNamespace(OperationalError=OperationalError, InterfaceError=InterfaceError, TimeoutError=PoolTimeout)
    ns = {"sa_exc": sa_exc, "web": web, "time": time, "log": Log(), "metrics": types.SimpleNamespace(inc=lambda k, n=1: counters.update({k: n}))}
    exec(code, ns)
    ns["counters"] = counters
    return ns


def req(ws=False):
    return types.SimpleNamespace(headers={"Upgrade": "websocket"} if ws else {})


def call(ns, exc, ws=False):
    async def handler(_):
        raise exc
    return asyncio.run(ns["db_down_mw"](req(ws), handler))


class DbDown(unittest.TestCase):
    def test_503_instead_of_500(self):
        ns = load()
        for e in (OperationalError("could not connect to server"), InterfaceError("connection already closed"),
                  PoolTimeout("QueuePool limit"), ConnectionRefusedError()):
            r = call(ns, e)
            self.assertEqual(r.status, 503)
            self.assertIn("попробуй", r.text)
            self.assertEqual(r.headers.get("Retry-After"), "5")
        self.assertEqual(ns["counters"]["http.db_down"], 4)

    def test_log_once_per_minute(self):
        ns = load()
        for _ in range(500):
            call(ns, OperationalError("could not connect\nsecond line"))
        self.assertEqual(len(ns["log"].lines), 1)
        self.assertNotIn("second line", ns["log"].lines[0])
        ns["_db_down"]["t"] -= 61
        call(ns, OperationalError("again"))
        self.assertEqual(len(ns["log"].lines), 2)
        self.assertIn("за минуту: 500", ns["log"].lines[1])

    def test_other_errors_untouched(self):
        ns = load()
        with self.assertRaises(KeyError):
            call(ns, KeyError("bug"))
        self.assertEqual(ns["counters"]["http.db_down"], 0)

    def test_websocket_reraised(self):
        ns = load()
        with self.assertRaises(OperationalError):
            call(ns, OperationalError("x"), ws=True)

    def test_ok_passthrough(self):
        ns = load()

        async def handler(_):
            return "fine"
        self.assertEqual(asyncio.run(ns["db_down_mw"](req(), handler)), "fine")

    def test_wired(self):
        self.assertIn("middlewares=[db_down_mw]", SRC)
        self.assertIn("from sqlalchemy import exc as sa_exc", SRC)

    def test_client_retries_5xx(self):
        g = (ROOT / "game.html").read_text(encoding="utf-8")
        self.assertIn("r.status >= 500", g)              # покупки/камни считают 5xx потерянным ответом и переспрашивают


if __name__ == "__main__":
    unittest.main()
