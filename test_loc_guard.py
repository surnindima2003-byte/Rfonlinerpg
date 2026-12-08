"""Телепорт через смену локации и через переподключение (pvpguard: LOC_GUARD).
Запуск: python -m unittest test_loc_guard
"""
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pvpguard  # noqa: E402

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def walker(loc="iron_canyon", x=1100.0, y=1980.0, uid=7):
    return {"id": uid, "loc": loc, "x": x, "y": y}


def move(info, x, y, loc):
    """Как clean_pos в webserver.py: при отказе координаты не меняются (или их поставил сервер)."""
    ok = pvpguard.check_move(info, x, y, loc, False)
    if ok:
        info["x"], info["y"] = x, y
    info["loc"] = loc
    return ok


class Base(unittest.TestCase):
    mode = "on"

    def setUp(self):
        self.clock = Clock()
        self.p = mock.patch("pvpguard._now", self.clock)
        self.p.start()
        self.saved = (pvpguard.MOVE_MODE, pvpguard.LOC_MODE)
        pvpguard.MOVE_MODE, pvpguard.LOC_MODE = "on", self.mode
        pvpguard._last.clear()

    def tearDown(self):
        self.p.stop()
        pvpguard.MOVE_MODE, pvpguard.LOC_MODE = self.saved
        pvpguard._last.clear()


class EntryOn(Base):
    def test_honest_portal_trip(self):
        i = walker()
        self.assertTrue(move(i, 1100, 1980, "iron_canyon"))            # первое сообщение
        self.assertTrue(move(i, 812, 925, "lobby"))                     # портал в ангар — у точки входа
        self.assertTrue(move(i, 1090, 1975, "scrapfields"))             # и обратно в поле

    def test_teleport_via_other_loc_blocked(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        move(i, 800, 930, "lobby")
        self.assertFalse(move(i, 5000, 300, "iron_canyon"))             # «вернулся» сразу к цели
        self.assertEqual((i["x"], i["y"], i["loc"]), (1100.0, 1980.0, "iron_canyon"))   # поставлен к входу
        self.assertTrue(move(i, 1180, 1980, "iron_canyon"))             # дальше — обычная ходьба оттуда

    def test_instances_by_prefix(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        self.assertTrue(move(i, 470, 2125, "coop3"))                   # напарник стоит на 70 px правее
        self.assertFalse(move(i, 2000, 300, "elite2"))

    def test_unknown_loc_not_checked(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        self.assertTrue(move(i, 4000, 4000, "something_new"))

    def test_admin_free(self):
        i = walker()
        i["admin"] = True
        move(i, 1100, 1980, "iron_canyon")
        self.assertTrue(move(i, 5000, 300, "world"))


class ResumeOn(Base):
    def test_reconnect_continues_from_last_point(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        move(i, 1300, 1980, "iron_canyon")
        pvpguard.remember(i)
        self.clock.t += 5
        j = walker(loc="lobby", x=500, y=640)                          # новое соединение, как в ws_handler
        self.assertTrue(pvpguard.resume(j))
        self.assertEqual((j["loc"], j["x"], j["y"]), ("iron_canyon", 1300, 1980))
        self.assertTrue(move(j, 1250, 1980, "iron_canyon"))             # место выхода телефон помнит раз в 3 с
        self.assertFalse(move(j, 6000, 200, "iron_canyon"))             # переподключился — и на другой край

    def test_reconnect_into_hangar_ok(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        pvpguard.remember(i)
        j = walker(loc="lobby", x=500, y=640)
        pvpguard.resume(j)
        self.assertTrue(move(j, 800, 930, "lobby"))                     # погиб или был в событии — вход в ангар

    def test_old_disconnect_forgotten(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        pvpguard.remember(i)
        self.clock.t += pvpguard.RESUME_SEC + 1
        self.assertFalse(pvpguard.resume(walker()))

    def test_no_move_no_memory(self):
        pvpguard.remember(walker())                                     # не было ни одного pos — нечего помнить
        self.assertFalse(pvpguard.resume(walker()))


class Shadow(Base):
    mode = "shadow"

    def test_only_counted(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        move(i, 800, 930, "lobby")
        with mock.patch("pvpguard.metrics.inc") as inc, self.assertLogs("moveguard", "WARNING"):
            self.assertTrue(move(i, 5000, 300, "iron_canyon"))
        inc.assert_called_with("locguard.bad_entry")

    def test_resume_far_counted_not_blocked(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        pvpguard.remember(i)
        j = walker(loc="lobby", x=500, y=640)
        self.assertTrue(pvpguard.resume(j))
        self.assertEqual(j["loc"], "lobby")                             # в shadow сервер ничего не подменяет
        with mock.patch("pvpguard.metrics.inc") as inc, self.assertLogs("moveguard", "WARNING"):
            self.assertTrue(move(j, 6000, 200, "iron_canyon"))
        inc.assert_called_with("locguard.resume_far")


class Off(Base):
    mode = "off"

    def test_old_behaviour(self):
        i = walker()
        move(i, 1100, 1980, "iron_canyon")
        move(i, 800, 930, "lobby")
        self.assertTrue(move(i, 5000, 300, "iron_canyon"))
        pvpguard.remember(i)
        self.assertFalse(pvpguard.resume(walker()))


class SameAsGame(unittest.TestCase):
    """ENTRY — зеркало buildLoc в game.html: сдвинули точку входа в игре — тест напомнит поправить сервер."""

    def const(self, pattern):
        m = re.search(pattern, HTML)
        self.assertIsNotNone(m, pattern)
        return tuple(int(v) for v in m.groups())

    def test_points(self):
        E = pvpguard.ENTRY
        self.assertIn("return {x:800, y:930};", HTML)                                         # ангар
        self.assertEqual(E["lobby"], [(800, 930)])
        self.assertIn("const spawn = {x:1100, y:1980};", HTML)                                # поля
        for k in ("scrapfields", "reactor_ruins", "iron_canyon"):
            self.assertEqual(E[k], [(1100, 1980)])
        corr = self.const(r"const DG = \{[^}]*corrY:(\d+)")[0]
        self.assertIn("{x:210, y:DG.corrY}", HTML)
        self.assertEqual(E["sector1"], [(210, corr)])
        self.assertEqual(E["sector2"], [(210, corr)])
        c = self.const(r"const CROSS = \{C:(\d+)")[0]
        self.assertIn("{x:CROSS.C, y:CROSS.C + 60}", HTML)
        self.assertEqual(E["farm1"], [(c, c + 60)])
        self.assertEqual(E["season1"], [(c, c + 60)])
        self.assertEqual(E["arena_fear"], [self.const(r"const FEAR = \{[\s\S]*?spawn:\{x:(\d+), y:(\d+)\}")])
        self.assertIn("return {x:140, y:450};", HTML)                                         # башня
        self.assertEqual(E["tower"], [(140, 450)])
        self.assertEqual(E["wboss"], [self.const(r"const WBL = \{.*?spawn:\{x:(\d+), y:(\d+)\}")])
        self.assertEqual(E["world"], [self.const(r"const WORLD = \{KEY:\"world\"[\s\S]*?spawn:\{x:(\d+), y:(\d+)\}")])
        self.assertEqual(pvpguard.ENTRY_PREFIX["elite"], [self.const(r"const ELITE = \{[\s\S]*?spawn:\{x:(\d+), y:(\d+)\}")])
        self.assertEqual(pvpguard.ENTRY_PREFIX["coop"], [self.const(r"const CPL = \{[\s\S]*?spawn:\{x:(\d+), y:(\d+)\}")])

    def test_every_server_loc_has_entry(self):
        src = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")
        locs = set(re.findall(r'"(\w+)"', re.search(r"^LOCS = \{([^}]*)\}", src, re.M).group(1)))
        self.assertEqual(locs, set(pvpguard.ENTRY))


if __name__ == "__main__":
    unittest.main()
