"""Лут 2.0 (решение владельца 15.12.2026): зоны уровней, два броска, штраф за слабых мобов, зеркало в игре.

Запуск: python -m unittest test_loot_bands
"""
import asyncio
import json
import random
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import items
import mobguard

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class Bands(unittest.TestCase):
    def test_table_is_the_approved_one(self):
        self.assertEqual([(n, w) for _, n, w in items.LOOT_BANDS],
                         [(80, (82, 16, 2, 0)), (182, (25, 65, 9, 1)), (333, (20, 40, 37, 3)), (385, (18, 36, 42, 4)),
                          (400, (15, 30, 46, 9))])
        self.assertEqual([top for top, _, _ in items.LOOT_BANDS[:-1]], [9, 19, 34, 49])
        for _, _, w in items.LOOT_BANDS:
            self.assertEqual(sum(w), 100)

    def test_off_by_default(self):
        self.assertFalse(items.LOOT_V2)                     # включает владелец: LOOT_V2=1 в Railway
        self.assertEqual(items.gear_per(5), [1 / 2500, 1 / 25000, 0, 0])
        self.assertEqual(items.gear_per(45), [0, 0, 1 / 30000, 1 / 250000])

    def test_signature_grade(self):
        # фирменный грейд зоны — старший из частых (не меньше трети выпадений): серый 1–9, зелёный 10–19, синий 20+;
        # золото — только с 10 ур. и чаще всего на 50+
        for lv, top in ((1, 0), (9, 0), (10, 1), (19, 1), (20, 2), (34, 2), (35, 2), (50, 2), (59, 2)):
            per = items.gear_per(lv, True)
            self.assertEqual(max(g for g in range(4) if per[g] >= sum(per) / 3), top, lv)
        gold = [items.gear_per(lv, True)[3] / sum(items.gear_per(lv, True)) for lv in (15, 25, 40, 55)]
        self.assertEqual(gold, sorted(gold))
        self.assertEqual(items.gear_per(9, True)[3], 0)
        self.assertGreater(items.gear_per(10, True)[3], 0)
        self.assertAlmostEqual(sum(items.gear_per(1, True)), 1 / 80)
        self.assertAlmostEqual(sum(items.gear_per(55, True)), 1 / 400)
        self.assertAlmostEqual(items.gear_per(55, True)[3], 0.09 / 400)

    def test_gap(self):
        self.assertEqual(items.gap_mult(30, 35), 1.0)
        self.assertEqual(items.gap_mult(30, 30), 1.0)
        self.assertEqual(items.gap_mult(30, 20), 1.0)        # моб сильнее — без штрафа
        self.assertEqual(items.gap_mult(30, 36), 0.5)
        self.assertEqual(items.gap_mult(30, 38), 0.5)
        self.assertEqual(items.gap_mult(30, 39), 0.0)
        self.assertEqual(items.gap_mult(1, None), 1.0)


class Roll(unittest.TestCase):
    def kills(self, lv, n, **kw):
        random.seed(7)
        got = []
        with mock.patch.object(items, "LOOT_V2", True):
            for _ in range(n):
                got += [d for d in items.roll(lv, **kw) if d["kind"] == "gear"]
        return got

    def test_rate_and_grades(self):
        got = self.kills(5, 80000)
        self.assertAlmostEqual(len(got) / 80000, 1 / 80, delta=0.0015)
        grades = [d["g"] for d in got]
        self.assertAlmostEqual(grades.count(0) / len(got), 0.82, delta=0.04)
        self.assertEqual(grades.count(3), 0)
        self.assertTrue(all(d["id"] in items.GEAR_IDS for d in got))

    def test_one_item_per_kill(self):
        with mock.patch.object(items, "LOOT_V2", True):
            random.seed(3)
            for _ in range(3000):
                self.assertLessEqual(sum(d["kind"] == "gear" for d in items.roll(55, mult=items.BOSS_LOOT)), 1)

    def test_boss_cap(self):
        got = self.kills(5, 4000, mult=items.BOSS_LOOT)     # 150/80 — больше 1, но потолок 50%
        self.assertAlmostEqual(len(got) / 4000, 0.5, delta=0.03)

    def test_gap_mult_in_roll(self):
        self.assertEqual(self.kills(30, 20000, gear_mult=0.0), [])
        half = len(self.kills(30, 60000, gear_mult=0.5))
        self.assertAlmostEqual(half / 60000, 0.5 / 333, delta=0.0006)

    def test_old_roll_unchanged(self):
        random.seed(11)
        with mock.patch.object(items, "LOOT_V2", False):
            got = [d for _ in range(50000) for d in items.roll(5) if d["kind"] == "gear"]
        self.assertLess(len(got), 60)                        # старые шансы: 1/2500 + 1/25000


class GapInKills(unittest.TestCase):
    """Штраф считается от уровня игрока, который подтвердил сервер: телефон не «прикинется» новичком."""

    def run_kill(self, mob, floor, said):
        async def a_none(*a, **k):
            return None

        async def a_val(v):
            return v

        async def count_loot_kill(s, uid, weight):
            return 0

        async def dropup_mult(s, uid, cap):
            return 1.0

        seen = []

        def roll(lv, mult=1, shard_mult=None, gear_lv=None, gear_mult=1.0):
            seen.append(gear_mult)
            return []

        fake = {
            "progress": types.SimpleNamespace(cap_of=lambda s, u: a_val(55), add_kill=lambda *a, **k: a_val(55),
                                              mob_exp=lambda lv, boss=False: 1, cached_floor=lambda uid: floor),
            "pvp": types.SimpleNamespace(mob_killed=a_none),
            "funnel": types.SimpleNamespace(mark=lambda *a: None),
            "quests": types.SimpleNamespace(note_kill=lambda *a: None),
            "vip": types.SimpleNamespace(level=lambda *a: a_val(0), LEVELS=[], drop_mult=lambda lv: 1),
            "seasonpts": types.SimpleNamespace(kill_counter=lambda loc: None, add=a_none, has_ticket=lambda uid: a_val(False),
                                           pass_add=a_none, PASS_KILL=1, PASS_BOSS=20),
            "ledger": types.SimpleNamespace(add=lambda *a: None, kill_income=lambda *a, **k: {}),
        }
        items._bucket.clear()
        session = types.SimpleNamespace(commit=a_none)
        me = {"loc": "iron_canyon", "fac": None, "lvl": said}
        with mock.patch.dict(sys.modules, fake), mock.patch.object(items, "LOOT_V2", True), \
                mock.patch.object(items, "roll", roll), mock.patch.object(mobguard, "allow_kill", lambda *a: True), \
                mock.patch.object(items, "count_loot_kill", count_loot_kill), mock.patch.object(items, "dropup_mult", dropup_mult), \
                mock.patch.object(items, "roll_soft", lambda *a, **k: []), mock.patch.object(items, "roll_pots", lambda *a, **k: []):
            asyncio.run(items.process_kills(session, 77, me, [{"mob": mob, "loc": "iron_canyon"}]))
        return seen

    def test_levels(self):
        mob = next(iter(mobguard.BASE_MOBS))                 # мобы Железного каньона — 6 ур.
        self.assertEqual(self.run_kill(mob, 10, 10), [1.0])
        self.assertEqual(self.run_kill(mob, 13, 13), [0.5])
        self.assertEqual(self.run_kill(mob, 20, 20), [0.0])
        self.assertEqual(self.run_kill(mob, 20, 3), [0.0])  # «я новичок» — ниже подтверждённого уровня не опустить
        self.assertEqual(self.run_kill(mob, 5, 14), [0.5])  # свой уровень выше подтверждённого — берём его
        self.assertEqual(self.run_kill(mob, 5, "x"), [1.0])
        self.assertEqual(self.run_kill(mob, 5, 99), [0.0])  # выше допустимого (55) не бывает, но штраф — по нему


@unittest.skipUnless(shutil.which("node"), "нет node")
class Mirror(unittest.TestCase):
    """Таблица и штраф в игре — те же, что на сервере (экран карты показывает шансы, офлайн-бросок их берёт)."""

    def test_client_mirror(self):
        a = GAME.index("let LOOT_V2 = false;")
        b = GAME.index("\nfunction mobDrops(", a)
        js = "let S = {level:1};\n" + GAME[a:b] + """
const out = {bands:LOOT_BANDS, gap:LOOT_GAP, off:gearPer(5)};
LOOT_V2 = true; out.on = [1, 9, 10, 19, 20, 34, 35, 49, 50, 59].map(gearPer);
S.level = 36; out.gaps = [lootGap(30), lootGap(28), lootGap(27), lootGap(40)];
console.log(JSON.stringify(out));"""
        r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual([[top, n, list(w)] for top, n, w in items.LOOT_BANDS[:-1]], r["bands"][:-1])
        self.assertEqual([r["bands"][-1][1], r["bands"][-1][2]], [items.LOOT_BANDS[-1][1], list(items.LOOT_BANDS[-1][2])])
        self.assertEqual(r["gap"], [items.GAP_HALF, items.GAP_ZERO])
        self.assertEqual(r["off"], items.gear_per(5, False))
        for lv, per in zip([1, 9, 10, 19, 20, 34, 35, 49, 50, 59], r["on"]):
            self.assertEqual([round(v * 1e9) for v in per], [round(v * 1e9) for v in items.gear_per(lv, True)], lv)
        self.assertEqual(r["gaps"], [0.5, 0.5, 0, 1])

    def test_flag_comes_from_server(self):
        self.assertIn('LOOT_V2 = r.loot === 2;', GAME)
        src = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")
        self.assertIn('"loot": 2 if items.LOOT_V2 else 1', src)
        self.assertTrue(re.search(r"if\(out\.gear\.gap < 1\) out\.gear\.per = out\.gear\.per\.map", GAME))


if __name__ == "__main__":
    unittest.main()
