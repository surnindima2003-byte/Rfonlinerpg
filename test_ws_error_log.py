"""Ошибка в обработчике сообщения WebSocket: трасса в журнал раз в минуту на (тип сообщения, тип исключения).

Кривое сообщение в цикле не должно забивать журнал. Запуск: python -m unittest test_ws_error_log
"""
import time
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")


def load():
    a = SRC.index("_ws_err_seen = {}")
    ns = {"time": time}
    exec(SRC[a:SRC.index("async def handle_ws_message", a)], ns)
    return ns


class WsErrorLog(unittest.TestCase):
    def test_once_per_minute(self):
        ns = load()
        once = ns["ws_error_once"]
        self.assertTrue(once("pos", KeyError(), now=100))
        self.assertFalse(any(once("pos", KeyError(), now=100 + i / 10) for i in range(500)))
        self.assertTrue(once("pos", TypeError(), now=101))          # другая ошибка — своя трасса
        self.assertTrue(once("chat", KeyError(), now=101))          # другое сообщение — тоже
        self.assertTrue(once("pos", KeyError(), now=161))

    def test_bounded(self):
        ns = load()
        for i in range(2000):
            ns["ws_error_once"](f"t{i}", KeyError(), now=1)
        self.assertLessEqual(len(ns["_ws_err_seen"]), 501)

    def test_wired(self):
        a = SRC.index("await handle_ws_message(d, t, info, conn)")
        part = SRC[a:a + 500]
        self.assertIn('metrics.inc("ws.msg_error")', part)
        self.assertIn("if ws_error_once(t, e):", part)


if __name__ == "__main__":
    unittest.main()
