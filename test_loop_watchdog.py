"""Сторож event loop (metrics.py): если цикл завис, в лог попадает стек того, что его держит.
Итог PvP-боя (pvp_dead) пишется в базу в фоне, а не в цикле сообщений игрока.
Запуск: python -m unittest test_loop_watchdog
"""
import asyncio
import logging
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import metrics  # noqa: E402

WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")


def tight_sync_work_blocking_loop():
    time.sleep(1.5)                     # синхронная работа прямо в цикле — так выглядит зависание


class Watchdog(unittest.TestCase):
    def test_stall_logged_with_culprit(self):
        old_ms, old_every = metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY
        metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY = 500, 0.0
        before = metrics.counters["loop.stall"]

        async def main():
            mon = asyncio.create_task(metrics.loop_lag_monitor())
            await asyncio.sleep(0.3)
            tight_sync_work_blocking_loop()
            await asyncio.sleep(0.3)
            mon.cancel()

        try:
            with self.assertLogs("metrics", level=logging.WARNING) as cm:
                asyncio.run(main())
        finally:
            metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY = old_ms, old_every
        text = "\n".join(cm.output)
        self.assertIn("event loop не отвечает", text)
        self.assertIn("tight_sync_work_blocking_loop", text)       # видно, кто держит цикл
        self.assertEqual(metrics.counters["loop.stall"], before + 1)  # одно зависание — один счёт


class GilAndThreads(unittest.TestCase):
    def test_switch_interval_set_before_loop(self):
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        tail = main[main.index('if __name__ == "__main__":'):]
        self.assertIn("sys.setswitchinterval(", tail)
        self.assertLess(tail.index("sys.setswitchinterval("), tail.index("asyncio.run(main())"))

    def test_db_threads_not_tied_to_pool(self):
        src = (ROOT / "db.py").read_text(encoding="utf-8")
        self.assertIn('DB_THREADS = max(2, env_int("DB_THREADS", 8))', src)
        self.assertIn("ThreadPoolExecutor(max_workers=DB_THREADS", src)


class PvpDeathInBackground(unittest.TestCase):
    def test_not_awaited_in_player_loop(self):
        fn = WEB[WEB.index("async def handle_pvp_dead"):WEB.index("async def record_pvp_death")]
        self.assertNotIn("await pvp.on_death", fn)
        self.assertIn("pvp.claim_death(", fn)                         # засчитывается один раз — до фона
        self.assertLess(fn.index("pvp.claim_death("), fn.index("create_task(record_pvp_death"))
        rec = WEB[WEB.index("async def record_pvp_death"):]
        rec = rec[:rec.index("\n\n\n")]
        self.assertIn("await pvp.on_death(info, killer)", rec)
        self.assertIn("except Exception", rec)                         # сбой базы не теряется молча
        self.assertIn('hub.to_uid(killer["id"], to_killer)', rec)


if __name__ == "__main__":
    unittest.main()
