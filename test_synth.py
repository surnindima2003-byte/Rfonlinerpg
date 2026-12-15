"""Синтез грейда у Кузнеца (решение владельца 15.12.2026): N учтённых вещей одного поколения и грейда → одна
вещь следующего грейда. Проверки, списание в сохранении, реестр, зеркало в игре.

Запуск: python -m unittest test_synth
"""
import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import items
import ledger
from models import Base, GameSave, ItemInst

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


def row(uid, item, g=0, e=0):
    return (uid, item, g, e)


class Check(unittest.TestCase):
    def test_recipes(self):
        # синие в золото не синтезируются: золото — только с врагов (не раньше чем за 2 месяца игры)
        self.assertEqual(items.SYNTH, {0: (3, 100), 1: (3, 80)})

    def test_ok(self):
        rows = [row("a", "g_hammer_3"), row("b", "g_armor_3"), row("c", "g_legs_3")]
        self.assertEqual(items.synth_check(rows, "armor"), (3, 0, None))
        rows = [row(str(i), "g_rifle_9", 1) for i in range(3)]
        self.assertEqual(items.synth_check(rows, "rifle"), (9, 1, None))
        blue = [row(str(i), "g_rifle_9", 2) for i in range(4)]
        self.assertIn("только с врагов", items.synth_check(blue, "rifle")[2])

    def test_errors(self):
        three = lambda ids, g=0: [row(str(i), x, g) for i, x in enumerate(ids)]
        self.assertTrue(items.synth_check([], "hammer")[2])
        self.assertIn("одного поколения", items.synth_check(three(["g_hammer_3", "g_hammer_4", "g_hammer_3"]), "hammer")[2])
        mixed = [row("a", "g_hammer_3", 0), row("b", "g_hammer_3", 1), row("c", "g_hammer_3", 0)]
        self.assertIn("одного поколения", items.synth_check(mixed, "hammer")[2])
        self.assertIn("высший", items.synth_check(three(["g_hammer_3"] * 3, 3), "hammer")[2])
        self.assertIn("Нужно 3", items.synth_check(three(["g_hammer_3"] * 2), "hammer")[2])
        self.assertIn("Нужно 3", items.synth_check(three(["g_hammer_3"] * 2, 1), "hammer")[2])
        self.assertIn("из вложенных", items.synth_check(three(["g_hammer_3"] * 3), "rifle")[2])
        self.assertIn("обычное", items.synth_check(three(["u_guard_head", "g_hammer_3", "g_hammer_3"]), "hammer")[2])
        self.assertIn("обычное", items.synth_check(three(["g_hammer_11", "g_hammer_11", "g_hammer_11"]), "hammer")[2])

    def test_cost(self):
        self.assertEqual(items.synth_cost(5, 0), {"scrap": ledger.gear_sell("g_armor_5", 1), "cores": 5})
        self.assertEqual(items.synth_cost(10, 1), {"scrap": ledger.gear_sell("g_armor_10", 2), "cores": 20})


class InSave(unittest.TestCase):
    def S(self):
        return {"scrap": 1000, "cores": 50, "inv": [{"id": "g_hammer_3", "n": 1, "g": 0, "uid": "a"}, {"id": "kit_s", "n": 3},
                                                    {"id": "g_hammer_3", "n": 1, "g": 0, "uid": "b"},
                                                    {"id": "g_legs_3", "n": 1, "g": 0, "uid": "c", "r": [None, None]}]}

    def test_spend(self):
        S = self.S()
        self.assertIsNone(items.synth_in_save(S, ["a", "b", "c"], {"scrap": 168, "cores": 5}))
        self.assertEqual((S["scrap"], S["cores"]), (832, 45))
        self.assertEqual(S["inv"], [{"id": "kit_s", "n": 3}])

    def test_not_in_bag(self):
        S = self.S()
        self.assertIn("в сумке", items.synth_in_save(S, ["a", "b", "zz"], {"scrap": 1, "cores": 1}))
        self.assertEqual(S, self.S())

    def test_runes(self):
        S = self.S()
        S["inv"][3]["r"] = ["r_atk", None]
        self.assertIn("руны", items.synth_in_save(S, ["a", "b", "c"], {"scrap": 1, "cores": 1}))
        self.assertEqual(len(S["inv"]), 4)

    def test_resources(self):
        S = self.S()
        self.assertIn("лома", items.synth_in_save(S, ["a", "b", "c"], {"scrap": 1001, "cores": 1}))
        self.assertIn("ядер", items.synth_in_save(S, ["a", "b", "c"], {"scrap": 1, "cores": 51}))
        self.assertEqual(S, self.S())


class Op(unittest.TestCase):
    """Операция целиком — на настоящей базе SQLite."""

    def setUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        self.tmp = tempfile.mkdtemp()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.tmp}/s.db")
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

        async def init():
            async with self.engine.begin() as c:
                await c.run_sync(Base.metadata.create_all)
        asyncio.run(init())

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def seed(self, things, scrap=100000, cores=500, owner=7):
        async def go():
            async with self.Session() as s:
                inv = []
                for uid, item, g, who in things:
                    s.add(ItemInst(uid=uid, owner=who, item=item, g=g, e=0, status="inv", source="drop", created=1))
                    if who == owner:
                        inv.append({"id": item, "n": 1, "g": g, "e": 0, "uid": uid})
                s.add(GameSave(tg_id=owner, data=json.dumps({"S": {"scrap": scrap, "cores": cores, "inv": inv, "craftN": 4}}), updated=1))
                await s.commit()
        asyncio.run(go())

    def call(self, body, rnd=0.0, owner=7):
        async def go():
            async with self.Session() as s:
                with mock.patch.object(items.random, "random", lambda: rnd):
                    r = await items.synth_gear(s, owner, body)
                return json.loads(r.body)
        return asyncio.run(go())

    def state(self, owner=7):
        async def go():
            async with self.Session() as s:
                from sqlalchemy import select
                its = {x.uid: (x.item, x.g, x.status, x.source) for x in (await s.execute(select(ItemInst))).scalars().all()}
                sv = json.loads((await s.execute(select(GameSave.data).where(GameSave.tg_id == owner))).scalar())["S"]
                return its, sv
        return asyncio.run(go())

    def test_success(self):
        self.seed([("a", "g_hammer_3", 0, 7), ("b", "g_armor_3", 0, 7), ("c", "g_hammer_3", 0, 7)])
        r = self.call({"uids": ["a", "b", "c"], "fam": "armor"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"], "ok")
        its, sv = self.state()
        self.assertEqual([its[u][2] for u in "abc"], ["gone"] * 3)
        new = r["item"]["uid"]
        self.assertEqual(its[new], ("g_armor_3", 1, "inv", "synth"))
        self.assertEqual(sv["inv"], [{"id": "g_armor_3", "n": 1, "g": 1, "e": 0, "uid": new}])
        cost = items.synth_cost(3, 0)
        self.assertEqual((sv["scrap"], sv["cores"], sv["craftN"]), (100000 - cost["scrap"], 500 - cost["cores"], 5))

    def test_fail_eats_items(self):
        self.seed([(u, "g_rifle_6", 1, 7) for u in "abc"])
        r = self.call({"uids": ["a", "b", "c"], "fam": "rifle"}, rnd=0.85)     # 85 ≥ 80% — неудача
        self.assertEqual((r["ok"], r["result"], r["item"]), (True, "fail", None))
        its, sv = self.state()
        self.assertEqual(sorted(its), ["a", "b", "c"])
        self.assertTrue(all(v[2] == "gone" for v in its.values()))
        self.assertEqual(sv["inv"], [])

    def test_someone_elses_item(self):
        self.seed([("a", "g_hammer_3", 0, 7), ("b", "g_hammer_3", 0, 7), ("c", "g_hammer_3", 0, 8)])
        r = self.call({"uids": ["a", "b", "c"], "fam": "hammer"})
        self.assertFalse(r["ok"])
        its, sv = self.state()
        self.assertTrue(all(v[2] == "inv" for v in its.values()))
        self.assertEqual(sv["scrap"], 100000)

    def test_duplicates_do_not_count(self):
        self.seed([("a", "g_hammer_3", 0, 7), ("b", "g_hammer_3", 0, 7)])
        r = self.call({"uids": ["a", "a", "b"], "fam": "hammer"})
        self.assertFalse(r["ok"])
        self.assertIn("Нужно 3", r["error"])

    def test_no_money(self):
        self.seed([(u, "g_hammer_3", 0, 7) for u in "abc"], scrap=10)
        r = self.call({"uids": ["a", "b", "c"], "fam": "hammer"})
        self.assertFalse(r["ok"])
        its, _ = self.state()
        self.assertTrue(all(v[2] == "inv" for v in its.values()))

    def test_on_market(self):
        self.seed([(u, "g_hammer_3", 0, 7) for u in "abc"])

        async def to_market():
            async with self.Session() as s:
                from sqlalchemy import update
                await s.execute(update(ItemInst).where(ItemInst.uid == "c").values(status="market"))
                await s.commit()
        asyncio.run(to_market())
        r = self.call({"uids": ["a", "b", "c"], "fam": "hammer"})
        self.assertFalse(r["ok"])
        self.assertIn("не видит", r["error"])

    def test_route(self):
        src = (Path(__file__).resolve().parent / "items.py").read_text(encoding="utf-8")
        self.assertIn('if op == "synth":\n            return await synth_gear(s, uid, body)', src)


@unittest.skipUnless(shutil.which("node"), "нет node")
class Mirror(unittest.TestCase):
    def test_client_tables(self):
        m = re.search(r"const SYNTH = (\{.*?\}), SYNTH_CORES = (\[.*?\]);", GAME)
        js = f"console.log(JSON.stringify({{s:{m.group(1)}, c:{m.group(2)}}}))"
        r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual({int(k): tuple(v) for k, v in r["s"].items()}, items.SYNTH)
        self.assertEqual(tuple(r["c"]), items.SYNTH_CORES)
        k = re.search(r"const GRADE_SELL_K = (\[.*?\]);", GAME).group(1)
        self.assertEqual(tuple(json.loads(k)), ledger.GRADE_SELL)

    def test_client_calls_server(self):
        self.assertIn('regApi("synth", {uids:SY.uids, fam:SY.fam})', GAME)
        self.assertIn('["synth", "Синтез"]', GAME)
        a = GAME.index("async function synthGo(){")
        body = GAME[a:GAME.index("\nfunction smBody(){", a)]
        self.assertIn("if(NET.push) await NET.push(true);", body)          # сервер видит те же вещи и ресурсы


if __name__ == "__main__":
    unittest.main()
