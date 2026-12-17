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
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import items
import mobguard

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class Bands(unittest.TestCase):
    def test_table_is_the_approved_one(self):
        # «как в Lineage 2M» (просьба владельца 15.12.2026)
        self.assertEqual([(n, w) for _, n, w in items.LOOT_BANDS],
                         [(70, (88, 12, 0, 0)), (150, (40, 55, 5, 0)), (260, (30, 50, 20, 0)), (300, (25, 45, 30, 0)),
                          (330, (22, 43, 35, 0))])
        # золото — отдельный сверхредкий бросок (одна золотая вещь — не раньше чем за 2 месяца игры)
        self.assertEqual(items.GOLD_RATE, ((19, 0), (34, 1_500_000), (49, 625_000), (10 ** 6, 250_000)))
        self.assertEqual(items.GOLD_BOSS, 25)
        self.assertEqual([top for top, _, _ in items.LOOT_BANDS[:-1]], [9, 19, 34, 49])
        for _, _, w in items.LOOT_BANDS:
            self.assertEqual(sum(w), 100)

    def test_off_by_default(self):
        self.assertFalse(items.LOOT_V2)                     # включает владелец: LOOT_V2=1 в Railway
        self.assertEqual(items.gear_per(5), [1 / 2500, 1 / 25000, 0, 0])
        self.assertEqual(items.gear_per(45), [0, 0, 1 / 30000, 1 / 250000])

    def test_l2m_shape(self):
        # младшие грейды — часто, старшие — редко: синего до 9 ур. и золота до 19 ур. с мобов нет совсем,
        # доля синего и золота растёт с уровнем, вещь вообще падает реже на старших мобах
        self.assertEqual(items.gear_per(9, True)[2:], [0, 0])
        self.assertEqual(items.gear_per(19, True)[3], 0)
        self.assertGreater(items.gear_per(10, True)[2], 0)
        self.assertGreater(items.gear_per(20, True)[3], 0)
        for g in (2, 3):
            share = [items.gear_per(lv, True)[g] / sum(items.gear_per(lv, True)) for lv in (5, 15, 25, 40, 55)]
            self.assertEqual(share, sorted(share), g)
        total = [sum(items.gear_per(lv, True)) for lv in (5, 15, 25, 40, 55)]
        self.assertEqual(total, sorted(total, reverse=True))
        self.assertAlmostEqual(sum(items.gear_per(1, True)), 1 / 70)
        self.assertEqual(items.gear_per(55, True)[3], 1 / 250_000)
        self.assertEqual(items.gear_per(40, True)[3], 1 / 625_000)
        for _, _, w in items.LOOT_BANDS:
            self.assertEqual(w[3], 0)                       # в весах зон золота нет — только свой бросок
        # с главаря серое не падает, остальные веса — те же
        self.assertEqual(items.boss_weights((22, 43, 30, 5)), (0, 65, 30, 5))

    def test_gap(self):
        self.assertEqual(items.gap_mult(30, 35), 1.0)
        self.assertEqual(items.gap_mult(30, 30), 1.0)
        self.assertEqual(items.gap_mult(30, 20), 1.0)        # моб сильнее — без штрафа
        self.assertEqual(items.gap_mult(30, 36), 0.8)        # как в Lineage 2: чем слабее моб, тем быстрее падает шанс
        self.assertEqual(items.gap_mult(30, 37), 0.5)
        self.assertEqual(items.gap_mult(30, 38), 0.2)
        self.assertEqual(items.gap_mult(30, 39), 0.0)
        self.assertEqual(items.gap_mult(30, 60), 0.0)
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
        self.assertAlmostEqual(len(got) / 80000, 1 / 70, delta=0.0015)
        grades = [d["g"] for d in got]
        self.assertAlmostEqual(grades.count(0) / len(got), 0.88, delta=0.04)
        self.assertEqual(grades.count(3), 0)
        self.assertTrue(all(d["id"] in items.GEAR_IDS for d in got))

    def test_one_item_per_kill(self):
        with mock.patch.object(items, "LOOT_V2", True):
            random.seed(3)
            for _ in range(3000):
                self.assertLessEqual(sum(d["kind"] == "gear" for d in items.roll(55, mult=items.BOSS_LOOT)), 1)

    def test_boss_cap(self):
        got = self.kills(5, 4000, mult=items.BOSS_LOOT, boss=True)     # 150/70 — больше 1, но потолок 50%
        self.assertAlmostEqual(len(got) / 4000, 0.5, delta=0.03)
        self.assertNotIn(0, {d["g"] for d in got})                     # с главаря серое не падает
        self.assertIn(0, {d["g"] for d in self.kills(5, 4000, mult=items.BOSS_LOOT)})

    def test_gold_is_a_separate_jackpot(self):
        # обычные мобы 50+: золото только своим броском, 1 на 250 000 — на 200 000 убийств его почти никогда нет
        with mock.patch.object(items, "gold_rate", lambda lv: 0.01):
            got = self.kills(55, 20000)
            gold = [d for d in got if d["g"] == 3]
            self.assertAlmostEqual(len(gold) / 20000, 0.01, delta=0.003)
            # главарь: ×GOLD_BOSS (25), а не ×150
            boss = [d for d in self.kills(55, 4000, mult=items.BOSS_LOOT, boss=True) if d["g"] == 3]
            self.assertAlmostEqual(len(boss) / 4000, 0.25, delta=0.03)
            # штраф за слабых мобов действует и на золото
            self.assertEqual([d for d in self.kills(55, 5000, gear_mult=0.0) if d["g"] == 3], [])
        with mock.patch.object(items, "gold_rate", lambda lv: 0.0):
            self.assertEqual([d for d in self.kills(55, 30000, mult=items.BOSS_LOOT, boss=True) if d["g"] == 3], [])

    def test_gold_gate_in_roll(self):
        with mock.patch.object(items, "gold_rate", lambda lv: 0.05):
            self.assertTrue([d for d in self.kills(55, 3000) if d["g"] == 3])
            self.assertEqual([d for d in self.kills(55, 3000, gold=False) if d["g"] == 3], [])
            self.assertEqual([d for d in self.kills(55, 3000, mult=items.BOSS_LOOT, boss=True, gold=False) if d["g"] == 3], [])
        # старая таблица (LOOT_V2 выключен) — тоже без золота для молодых аккаунтов
        random.seed(5)
        with mock.patch.object(items, "LOOT_V2", False), mock.patch.object(items, "gear_per", lambda lv, v2=None: [0, 0, 0, 0.3]):
            self.assertEqual([d for _ in range(500) for d in items.roll(45, gold=False) if d.get("g") == 3], [])
            self.assertTrue([d for _ in range(500) for d in items.roll(45) if d.get("g") == 3])

    def test_account_age(self):
        self.assertFalse(items.gold_allowed(None))
        self.assertFalse(items.gold_allowed(0))
        self.assertFalse(items.gold_allowed(1000, now=1000 + 60 * 86400 - 1))
        self.assertTrue(items.gold_allowed(1000, now=1000 + 60 * 86400))
        self.assertEqual(items.GOLD_MIN_AGE_DAYS, 60)

        class Broken:
            async def execute(self, *a, **k):
                raise RuntimeError("база недоступна")
        items._born.pop(4242, None)
        self.assertIsNone(asyncio.run(items.account_born(Broken(), 4242)))   # ошибка базы — без золота

    def test_gap_mult_in_roll(self):
        self.assertEqual(self.kills(30, 20000, gear_mult=0.0), [])
        half = len(self.kills(30, 60000, gear_mult=0.5))
        self.assertAlmostEqual(half / 60000, 0.5 / 260, delta=0.0007)

    def test_old_roll_unchanged(self):
        random.seed(11)
        with mock.patch.object(items, "LOOT_V2", False):
            got = [d for _ in range(50000) for d in items.roll(5) if d["kind"] == "gear"]
        self.assertLess(len(got), 60)                        # старые шансы: 1/2500 + 1/25000


class GapInKills(unittest.TestCase):
    """Штраф считается от уровня игрока, который подтвердил сервер: телефон не «прикинется» новичком."""

    def run_kill(self, mob, floor, said, born=None):
        async def a_none(*a, **k):
            return None

        async def a_val(v):
            return v

        async def count_loot_kill(s, uid, weight):
            return 0

        async def dropup_mult(s, uid, cap):
            return 1.0

        seen = []

        self.gold_seen = []

        def roll(lv, mult=1, shard_mult=None, gear_lv=None, gear_mult=1.0, boss=False, gold=True):
            seen.append(gear_mult)
            self.gold_seen.append(gold)
            return []

        async def account_born(s, uid):
            return born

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
                mock.patch.object(items, "roll_soft", lambda *a, **k: []), mock.patch.object(items, "roll_pots", lambda *a, **k: []), \
                mock.patch.object(items, "account_born", account_born), mock.patch.object(items, "GRAM_DROP_RATE", 0):
            asyncio.run(items.process_kills(session, 77, me, [{"mob": mob, "loc": "iron_canyon"}]))
        return seen

    def test_gold_only_for_old_accounts(self):
        mob = next(iter(mobguard.BASE_MOBS))
        now = time.time()
        self.run_kill(mob, 6, 6, born=None)                  # первого входа нет — золота нет
        self.assertEqual(self.gold_seen, [False])
        self.run_kill(mob, 6, 6, born=now - 59 * 86400)
        self.assertEqual(self.gold_seen, [False])
        self.run_kill(mob, 6, 6, born=now - 60 * 86400 - 5)
        self.assertEqual(self.gold_seen, [True])

    def test_levels(self):
        mob = next(iter(mobguard.BASE_MOBS))                 # мобы Железного каньона — 6 ур.
        self.assertEqual(self.run_kill(mob, 10, 10), [1.0])
        self.assertEqual(self.run_kill(mob, 12, 12), [0.8])
        self.assertEqual(self.run_kill(mob, 13, 13), [0.5])
        self.assertEqual(self.run_kill(mob, 20, 20), [0.0])
        self.assertEqual(self.run_kill(mob, 20, 3), [0.0])  # «я новичок» — ниже подтверждённого уровня не опустить
        self.assertEqual(self.run_kill(mob, 5, 14), [0.2])  # свой уровень выше подтверждённого — берём его
        self.assertEqual(self.run_kill(mob, 5, "x"), [1.0])
        self.assertEqual(self.run_kill(mob, 5, 99), [0.0])  # выше допустимого (55) не бывает, но штраф — по нему


@unittest.skipUnless(shutil.which("node"), "нет node")
class Mirror(unittest.TestCase):
    """Таблица и штраф в игре — те же, что на сервере (экран карты показывает шансы, офлайн-бросок их берёт)."""

    def test_client_mirror(self):
        a = GAME.index("let LOOT_V2 = false;")
        b = GAME.index("\nfunction mobDrops(", a)
        js = "let S = {level:1}; const BOSS_LOOT = 150;\n" + GAME[a:b] + """
const out = {bands:LOOT_BANDS, gap:LOOT_GAP, off:gearPer(5), gold:GOLD_RATE, goldBoss:GOLD_BOSS};
LOOT_V2 = true; out.on = [1, 9, 10, 19, 20, 34, 35, 49, 50, 59].map(gearPer);
S.level = 36; out.gaps = [lootGap(30), lootGap(29), lootGap(28), lootGap(27), lootGap(40)];
out.boss = gearPer2(55, 150, true).map(v => +v.toFixed(9)); out.elite = gearPer2(5, 2, false).map(v => +v.toFixed(9));
console.log(JSON.stringify(out));"""
        r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual([[top, n, list(w)] for top, n, w in items.LOOT_BANDS[:-1]], r["bands"][:-1])
        self.assertEqual([r["bands"][-1][1], r["bands"][-1][2]], [items.LOOT_BANDS[-1][1], list(items.LOOT_BANDS[-1][2])])
        self.assertEqual(r["gap"], {"from": items.GAP_FROM, "curve": list(items.GAP_CURVE)})
        self.assertEqual([list(x) for x in items.GOLD_RATE[:-1]], r["gold"][:-1])
        self.assertEqual(r["gold"][-1][1], items.GOLD_RATE[-1][1])
        self.assertEqual(r["goldBoss"], items.GOLD_BOSS)
        self.assertEqual(r["off"], items.gear_per(5, False))
        for lv, per in zip([1, 9, 10, 19, 20, 34, 35, 49, 50, 59], r["on"]):
            self.assertEqual([round(v * 1e9) for v in per], [round(v * 1e9) for v in items.gear_per(lv, True)], lv)
        self.assertEqual(r["gaps"], [0.8, 0.5, 0.2, 0, 1])
        p = min(0.5, 150 / 330)                              # главарь: потолок 50% — на вещь, серого нет
        self.assertEqual(r["boss"], [round(x / 100 * p, 9) for x in items.boss_weights(items.LOOT_BANDS[-1][2])[:3]]
                         + [round(items.GOLD_BOSS / 250_000, 9)])
        self.assertEqual(r["elite"], [round(x / 100 * 2 / 70, 9) for x in items.LOOT_BANDS[0][2][:3]] + [0])

    def test_flag_comes_from_server(self):
        self.assertIn('LOOT_V2 = r.loot === 2;', GAME)
        src = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")
        self.assertIn('"loot": 2 if items.LOOT_V2 else 1', src)
        # запрет на золото для молодых аккаунтов игра не видит и не показывает (решение владельца 16.12.2026):
        # возраст аккаунта в игру не уходит, точный шанс золота не показан никому
        self.assertNotIn('"born"', src)
        self.assertNotIn("gold_age", src)
        for t in ("ACC_BORN", "goldLock", "goldHidden", "старше 60", "GOLD_MIN_AGE"):
            self.assertNotIn(t, GAME, t)
        self.assertIn('gold ? "редкая находка" : pctF(per) + " за моба"', GAME)
        self.assertNotIn('"synth"', GAME)                          # синтеза больше нет (решение владельца 16.12.2026)
        self.assertTrue(re.search(r"if\(out\.gear\.gap < 1\) out\.gear\.per = out\.gear\.per\.map", GAME))


if __name__ == "__main__":
    unittest.main()
