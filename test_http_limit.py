"""Лимит запросов HTTP API на игрока (read_auth → http_allowed), на настоящем коде webserver.py без aiohttp.

Раньше лимит был только у WebSocket: скрипт с настоящим initData мог крутить /api/db list (полный проход по
гильдиям) или маркет в цикле. Запуск: python -m unittest test_http_limit
"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = (ROOT / "webserver.py").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT))


def load(rate, burst):
    a = SRC.index("class Bucket:")
    code = SRC[a:SRC.index("chat_limits = {}", a)]
    ns = {"time": time, "HTTP_RATE": rate, "HTTP_BURST": burst}
    exec(code, ns)
    return ns


class HttpLimit(unittest.TestCase):
    def test_burst_then_refused(self):
        ns = load(10, 60)
        self.assertTrue(all(ns["http_allowed"](1) for _ in range(60)))
        self.assertFalse(ns["http_allowed"](1))

    def test_players_have_own_buckets(self):
        ns = load(10, 5)
        for _ in range(5):
            ns["http_allowed"](1)
        self.assertFalse(ns["http_allowed"](1))
        self.assertTrue(ns["http_allowed"](2))

    def test_refills_over_time(self):
        ns = load(10, 2)
        ns["http_allowed"](1), ns["http_allowed"](1)
        self.assertFalse(ns["http_allowed"](1))
        ns["http_limits"][1].t -= 0.5                         # прошло полсекунды: +5 запросов, но не больше всплеска
        self.assertTrue(ns["http_allowed"](1))

    def test_zero_rate_disables(self):
        ns = load(0, 0)
        self.assertTrue(all(ns["http_allowed"](1) for _ in range(1000)))
        self.assertEqual(ns["http_limits"], {})

    def test_idle_buckets_pruned(self):
        ns = load(10, 60)
        old = time.monotonic() - 3600
        for uid in range(20001):
            b = ns["Bucket"](10, 60)
            b.t = old
            ns["http_limits"][uid] = b
        ns["http_allowed"](-1)
        self.assertEqual(list(ns["http_limits"]), [-1])

    def test_wired_into_read_auth(self):
        fn = SRC[SRC.index("async def read_auth"):SRC.index("def grant_dict")]
        self.assertIn('http_allowed(user["id"])', fn)
        self.assertIn("HTTPTooManyRequests", fn)
        self.assertLess(fn.index("auth(body.get"), fn.index("http_allowed("))   # чужой initData лимит не тратит


if __name__ == "__main__":
    unittest.main()
