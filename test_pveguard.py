"""Подозрение на бессмертие в PvE (pveguard) и счёт замахов мобов в mobworld.on_pos.
Запуск: python -m unittest test_pveguard
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mobworld  # noqa: E402
import pveguard  # noqa: E402

ROOT = Path(__file__).resolve().parent


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


def player(uid=7, hp=500, cp=200):
    return {"id": uid, "lvl": 20, "loc": "iron_canyon", "hp": hp, "mhp": 500, "cp": cp}


class Guard(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.p = mock.patch("pveguard._now", self.clock)
        self.p.start()
        self.mode = pveguard.MODE
        pveguard.MODE = "shadow"
        pveguard._st.clear()
        self.inc = mock.patch("pveguard.metrics.inc").start()

    def tearDown(self):
        mock.patch.stopall()
        pveguard.MODE = self.mode
        pveguard._st.clear()

    def fight(self, info, swings, hurt_every=None):
        for k in range(swings):
            self.clock.t += 1.0
            pveguard.on_swings(info, 1)
            if hurt_every and k % hurt_every == 0:
                info["hp"] -= 3
            pveguard.on_report(info)

    def test_honest_player_takes_damage(self):
        self.fight(player(), 150, hurt_every=20)
        self.inc.assert_not_called()

    def test_immortal_flagged_once(self):
        i = player()
        pveguard.on_report(i)
        with self.assertLogs("pveguard", "WARNING"):
            self.fight(i, pveguard.SWINGS_MIN + 5)
        self.inc.assert_called_once_with("pveguard.no_damage")
        self.fight(i, 50)                                               # то же окно: в лог повторно не пишем
        self.assertEqual(self.inc.call_count, 1)

    def test_shield_absorbs_counts_as_damage(self):
        i = player()
        pveguard.on_report(i)
        for k in range(pveguard.SWINGS_MIN + 10):
            self.clock.t += 1.0
            pveguard.on_swings(i, 1)
            if k == 40:
                i["cp"] -= 25                                           # удар пришёлся в CP
            pveguard.on_report(i)
        self.inc.assert_not_called()

    def test_death_counts(self):
        i = player()
        pveguard.on_report(i)
        self.fight(i, 30)
        i["dead"] = True
        pveguard.on_report(i)
        i["dead"] = False
        self.fight(i, 60)
        self.inc.assert_not_called()

    def test_few_swings_no_flag(self):
        self.fight(player(), pveguard.SWINGS_MIN - 1)
        self.inc.assert_not_called()

    def test_window_resets(self):
        i = player()
        self.fight(i, 60)
        self.clock.t += pveguard.WINDOW_SEC + 1                          # новое окно — счёт заново
        self.fight(i, 60)
        self.inc.assert_not_called()

    def test_jumps_and_admins_ignored(self):
        i = player()
        pveguard.on_swings(i, pveguard.STEP_MAX + 1)                    # прыжок счётчика (новый моб, перезапуск)
        self.assertEqual(pveguard._st, {})
        a = player(uid=8)
        a["admin"] = True
        self.fight(a, 200)
        self.inc.assert_not_called()

    def test_off(self):
        pveguard.MODE = "off"
        self.fight(player(), 200)
        self.inc.assert_not_called()


class MobPosCountsSwings(unittest.TestCase):
    def setUp(self):
        mobworld._own.clear()
        mobworld._moved.clear()

    def tearDown(self):
        mobworld._own.clear()
        mobworld._moved.clear()

    def test_counts_only_growth_after_first_report(self):
        info = player()
        mobworld._own["iron_canyon"] = {3: {"uid": 7, "t": 0, "x": None, "y": None, "a": 0, "n": 0}}
        with mock.patch("pveguard.on_swings") as sw:
            mobworld.on_pos(info, {"loc": "iron_canyon", "m": [[3, 10, 10, 0, 41]]})   # первый отчёт: 41 — старый счётчик
            sw.assert_not_called()
            mobworld.on_pos(info, {"loc": "iron_canyon", "m": [[3, 12, 10, 0, 43]]})
            sw.assert_called_once_with(info, 2)

    def test_foreign_mob_ignored(self):
        info = player()
        mobworld._own["iron_canyon"] = {3: {"uid": 99, "t": 0, "x": None, "y": None, "a": 0, "n": 0, "seen": True}}
        with mock.patch("pveguard.on_swings") as sw:
            mobworld.on_pos(info, {"loc": "iron_canyon", "m": [[3, 10, 10, 0, 50]]})
            sw.assert_not_called()

    def test_wired_into_server(self):
        src = (ROOT / "webserver.py").read_text(encoding="utf-8")
        self.assertIn("pveguard.on_report(info)", src)
        self.assertIn('pveguard.forget(info["id"])', src)
        self.assertLess(src.index('info["cp"] = max(0'), src.index("pveguard.on_report(info)"))


if __name__ == "__main__":
    unittest.main()
