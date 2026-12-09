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
        self.assertIn("Процессор за зависание", text)

    def run_stall(self, work):
        old_ms, old_every = metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY
        metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY = 500, 0.0
        c0, n0 = metrics.counters["loop.stall_cpu"], metrics.counters["loop.stall_nocpu"]

        async def main():
            mon = asyncio.create_task(metrics.loop_lag_monitor())
            await asyncio.sleep(0.3)
            work()
            await asyncio.sleep(0.3)
            mon.cancel()
        try:
            with self.assertLogs("metrics", level=logging.WARNING):
                asyncio.run(main())
        finally:
            metrics.WATCHDOG_MS, metrics.WATCHDOG_LOG_EVERY = old_ms, old_every
        return metrics.counters["loop.stall_cpu"] - c0, metrics.counters["loop.stall_nocpu"] - n0

    def test_cpu_vs_no_cpu(self):
        """Процесс работал (тяжёлый код, сборка мусора) — или ему не давали процессор (как sleep)."""
        def burn():
            t = time.perf_counter()
            while time.perf_counter() - t < 1.2:
                sum(range(1000))
        self.assertEqual(self.run_stall(burn), (1, 0))
        self.assertEqual(self.run_stall(lambda: time.sleep(1.2)), (0, 1))


class GcMetrics(unittest.TestCase):
    def test_collections_measured_and_freeze(self):
        import gc
        metrics.gc_watch()
        metrics.gc_watch()                                           # повторный вызов не дублирует
        self.assertEqual(gc.callbacks.count(metrics._gc_cb), 1)
        n0 = metrics._total["gc.gen2"]
        gc.collect(2)
        self.assertEqual(metrics._total["gc.gen2"], n0 + 1)
        metrics.gc_freeze()
        self.assertGreater(metrics.gauges["gc.frozen"], 0)
        gc.unfreeze()
        gc.callbacks.remove(metrics._gc_cb)

    def test_freeze_after_ready(self):
        web = WEB[WEB.index('    STATE["ready"] = True'):]
        self.assertLess(web.index("metrics.gc_watch()"), web.index("metrics.gc_freeze()"))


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
