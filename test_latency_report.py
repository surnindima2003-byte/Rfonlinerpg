"""Разбор хвостов задержек: тест печатает p99 без минуты массового обрыва и по минутам, сервер хранит
самый долгий замер и число долгих (≥100 мс) за всё время, а не только по последним 2048.
Запуск: python -m unittest test_latency_report
"""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
try:
    import aiohttp  # noqa: F401
except ImportError:
    sys.modules["aiohttp"] = MagicMock()

import loadtest as lt  # noqa: E402
import metrics  # noqa: E402


class Calm(unittest.TestCase):
    def test_window_excluded_and_minutes(self):
        st = lt.Stats()
        t0 = 1000.0
        st.lat["chat_world"] = [5, 6, 900, 7, 2000]
        st.at["chat_world"] = [t0 + 10, t0 + 20, t0 + 130, t0 + 140, t0 + 200]
        st.quiet.append((t0 + 120, t0 + 180))
        self.assertEqual(st.calm("chat_world"), [5, 6, 2000])
        m = st.minutes("chat_world", t0)
        self.assertEqual(sorted(m), [0, 2, 3])
        self.assertEqual(m[2], (2, 900, 900))
        self.assertEqual(m[3][2], 2000)

    def test_got_records_time(self):
        st = lt.Stats()
        st.mark(("chat", "x"))
        before = time.time()
        st.got("chat_world", ("chat", "x"))
        self.assertEqual(len(st.at["chat_world"]), 1)
        self.assertGreaterEqual(st.at["chat_world"][0], before)


class ServerTotals(unittest.TestCase):
    def test_peak_survives_window(self):
        name = "test.lat_tail"
        metrics.observe(name, 1500)
        for _ in range(metrics.SAMPLES + 10):
            metrics.observe(name, 1)
        r = metrics.summary()["latency_ms"][name]
        self.assertEqual(r["max"], 1)                    # окно последних замеров долгий уже вытеснило
        self.assertEqual(r["max_all"], 1500)             # а за всё время он виден
        self.assertEqual(r["slow_all"], 1)
        self.assertEqual(r["n_all"], metrics.SAMPLES + 11)


if __name__ == "__main__":
    unittest.main()
