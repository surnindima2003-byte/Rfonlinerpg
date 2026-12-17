"""GRAM с монстров (решения владельца 17.12.2026): капля 0,01 GRAM с шансом 1 на 5 000 засчитанных убийств,
у всех одинаково (VIP, билет сезона, «Бонус к дропу» не влияют), дневная усталость лута режет шанс, GRAM выводимые.

Запуск: python -m unittest test_gram_drop
"""
import asyncio
import json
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

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
ITEMS_SRC = (ROOT / "items.py").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")


def fn_src(src, start):
    a = src.index(start)
    b = src.index("\n}\n", a)
    return src[a:b + 3]


class Rate(unittest.TestCase):
    def test_owner_numbers(self):
        self.assertEqual(items.GRAM_DROP_RATE, 5000)                # 1 на 5 000
        self.assertEqual(items.GRAM_DROP_NANO, 10_000_000)          # 0,01 GRAM
        self.assertAlmostEqual(items.gram_drop_chance(1.0), 1 / 5000)

    def test_fatigue_cuts_it(self):
        self.assertAlmostEqual(items.gram_drop_chance(items.LOOT_FLOOR), items.LOOT_FLOOR / 5000)
        self.assertEqual(items.gram_drop_chance(0.0), 0.0)
        self.assertAlmostEqual(items.gram_drop_chance(7.0), 1 / 5000)          # больше полного шанса не бывает
        with mock.patch.object(items, "GRAM_DROP_RATE", 0):
            self.assertEqual(items.gram_drop_chance(1.0), 0.0)                # 0 — выключено

    def test_almost_impossible_to_farm(self):
        # живой игрок ~600 убийств в час; 5 ч в день — всё в «полной» зоне усталости
        day = sum(items.loot_factor(k) for k in range(3000))
        month = day * 30 / items.GRAM_DROP_RATE * items.GRAM_DROP_NANO / 1e9
        self.assertLess(month, 0.2)
        # бот 24/7: усталость обрезает всё, что после LOOT_ZERO
        bot = sum(items.loot_factor(k) for k in range(30000)) * 30 / items.GRAM_DROP_RATE * items.GRAM_DROP_NANO / 1e9
        self.assertLess(bot, 0.35)
        self.assertLess(bot, 1.0)                                    # минимум вывода (1 GRAM) — дольше трёх месяцев


class InKills(unittest.TestCase):
    """Капля проходит через серверный путь убийств: зачисление gram.move, без «игровой» блокировки."""

    def run_kills(self, n, rnd, vip_mult=1.0, dropup=1.0, before=0):
        async def a_none(*a, **k):
            return None

        async def a_val(v):
            return v

        async def count_loot_kill(s, uid, weight):
            return before

        async def dropup_mult(s, uid, cap):
            return dropup

        self.moves, self.locks = [], []

        async def move(s, uid, amount, kind, ref, note="", keep_locked=False):
            self.moves.append((uid, amount, kind, ref, note, keep_locked))
            return True

        async def adjust_locked(s, uid, delta):
            self.locks.append(delta)

        fake = {
            "progress": types.SimpleNamespace(cap_of=lambda s, u: a_val(50), add_kill=lambda *a, **k: a_val(50),
                                              mob_exp=lambda lv, boss=False: 1, cached_floor=lambda uid: 6),
            "pvp": types.SimpleNamespace(mob_killed=a_none),
            "funnel": types.SimpleNamespace(mark=lambda *a: None),
            "quests": types.SimpleNamespace(note_kill=lambda *a: None),
            "vip": types.SimpleNamespace(level=lambda *a: a_val(9), LEVELS=[(i, 0.05, 0.2, 0.3) for i in range(1, 16)],
                                         drop_mult=lambda lv: vip_mult),
            "seasonpts": types.SimpleNamespace(kill_counter=lambda loc: None, add=a_none, has_ticket=lambda uid: a_val(True),
                                           pass_add=a_none, PASS_KILL=1, PASS_BOSS=20),
            "ledger": types.SimpleNamespace(add=lambda *a: None, kill_income=lambda *a, **k: {}),
            "gram": types.SimpleNamespace(move=move, adjust_locked=adjust_locked),
        }
        items._bucket.clear()
        session = types.SimpleNamespace(commit=a_none)
        mob = next(iter(mobguard.BASE_MOBS))
        me = {"loc": "iron_canyon", "fac": None, "lvl": 6}
        got = []
        with mock.patch.dict(sys.modules, fake), mock.patch.object(items, "roll", lambda *a, **k: []), \
                mock.patch.object(mobguard, "allow_kill", lambda *a: True), \
                mock.patch.object(items, "count_loot_kill", count_loot_kill), mock.patch.object(items, "dropup_mult", dropup_mult), \
                mock.patch.object(items, "roll_soft", lambda *a, **k: []), mock.patch.object(items, "roll_pots", lambda *a, **k: []), \
                mock.patch.object(items.random, "random", lambda: rnd):
            drops, cap, lf = asyncio.run(items.process_kills(session, 77, me, [{"mob": mob, "loc": "iron_canyon"}] * n,
                                                            gram_out=got))
        return drops, got

    def test_lucky_kill_pays(self):
        drops, got = self.run_kills(3, 0.0)
        self.assertEqual(len(self.moves), 3)
        uid, amount, kind, ref, note, keep = self.moves[0]
        self.assertEqual((uid, amount, kind, keep), (77, 10_000_000, "mob", False))
        self.assertTrue(ref.startswith("mob:77:"))
        self.assertEqual(len({m[3] for m in self.moves}), 3)                   # ref уникален: UNIQUE в gram_tx
        self.assertIn("С монстра", note)
        self.assertEqual(self.locks, [])                                     # выводимые: не «игровые» звёздные GRAM
        self.assertEqual(got, [{"i": 0, "n": 0.01}, {"i": 1, "n": 0.01}, {"i": 2, "n": 0.01}])
        self.assertFalse(any(d.get("id") == "gram" for d in drops))           # не предмет: старый клиент не уронит его на пол

    def test_unlucky_kill_pays_nothing(self):
        drops, got = self.run_kills(5, 1 / 5000 + 1e-9)
        self.assertEqual(self.moves, [])
        self.assertEqual(got, [])

    def test_same_for_everyone(self):
        # VIP 9, билет сезона, «Бонус к дропу» ×3 — шанс тот же
        drops, got = self.run_kills(2, 1 / 5000 + 1e-9, vip_mult=10.0, dropup=3.0)
        self.assertEqual(got, [])
        drops, got = self.run_kills(2, 1 / 5000 - 1e-9, vip_mult=1.0, dropup=1.0)
        self.assertEqual(len(got), 2)

    def test_fatigue_applies(self):
        drops, got = self.run_kills(2, 0.0, before=items.LOOT_ZERO + 1)      # после LOOT_ZERO — ничего
        self.assertEqual(got, [])
        drops, got = self.run_kills(2, 0.15 / 5000, before=items.LOOT_ZERO - 1)   # почти у предела — шанс ниже
        self.assertEqual(got, [])

    def test_bosses_get_no_extra(self):
        a = ITEMS_SRC.index("lf = loot_factor(before)")
        b = ITEMS_SRC.index("if vip_lv is None:", a)
        part = ITEMS_SRC[a:b]
        self.assertIn("gram_drop_chance(lf)", part)
        for w in ("boss", "vip", "ticket", "dropup", "elite", "BOSS_LOOT"):
            self.assertNotIn(w, part)
        self.assertNotIn("adjust_locked", part)


class Wiring(unittest.TestCase):
    def test_ws_reply(self):
        hk = WEB[WEB.index("async def handle_kills"):]
        hk = hk[:hk.index("\nasync def ", 10)]
        self.assertIn('msg["gram"] = got', hk)
        self.assertIn("drops, cap, lf, exp, got = [], ", hk)                    # ошибка — откат, капли не было

    def test_http_reply(self):
        self.assertIn('"gram": got', ITEMS_SRC)

    def test_economy_and_report(self):
        import economy
        import playstat
        self.assertIn("mob", economy.KINDS)
        self.assertIn('costs = get("ref") + get("season_prize") + get("mob")', (ROOT / "economy.py").read_text(encoding="utf-8"))
        self.assertIn('"mob_in": await total("mob")', (ROOT / "playstat.py").read_text(encoding="utf-8"))
        self.assertIn('"mob_in"', (ROOT / "gram.py").read_text(encoding="utf-8"))
        self.assertTrue(callable(playstat.report))


class Client(unittest.TestCase):
    def test_wiring(self):
        mg = fn_src(GAME, "function mgResult(r){")
        self.assertLess(mg.index("gramDrops(r.gram, w)"), mg.index("if(!w || !r.drops) return;"))   # и без пачки в ожидании
        self.assertIn('mob:"С монстров"', GAME)
        self.assertIn("R.mob_in ?", GAME)
        self.assertIn('["С монстров", "mob"]', GAME)
        self.assertIn("− GRAM с монстров.", GAME)

    def test_i18n(self):
        for key in ("Выпало с монстра: +{n} GRAM", "С монстров"):
            m = re.search(r'"%s":\s*(\[[^\]]*\])' % re.escape(key), GAME)
            self.assertIsNotNone(m, key)
            tr = json.loads(m.group(1))
            self.assertEqual(len(tr), 5)
            if "{n}" in key:
                self.assertTrue(all("{n}" in t for t in tr))

    def test_no_odds_for_players(self):
        # шансы игрокам не показываем (как и золото) — только факт капли
        fn = fn_src(GAME, "function gramDrops(list, w){")
        self.assertNotIn("5000", fn)
        self.assertNotIn("5 000", fn)

    @unittest.skipUnless(shutil.which("node"), "нет node")
    def test_drop_shows_and_counts(self):
        fn = fn_src(GAME, "function gramDrops(list, w){")
        show = fn_src(GAME, "function gramShow(v, d = 2){")
        js = show + fn + """
let locKey = "iron_canyon", texts = [], toasts = [], sounds = [], loads = 0;
const G = {on:true, bal:1.5, wd:0.5};
function addText(x, y, t, c){ texts.push({x, y, t}); }
function toast(m){ toasts.push(m); }
const Sfx = {play: s => sounds.push(s)};
function gramLoad(){ loads++; }
globalThis.setTimeout = f => f();
const w = {batch:[{loc:"iron_canyon", x:100, y:200}, {loc:"lobby", x:5, y:5}]};
gramDrops([{i:0, n:0.01}, {i:1, n:0.01}], w);
gramDrops([{i:0, n:0.01}], null);                          // пачка уже забыта — только уведомление и баланс
gramDrops([{i:0, n:0}], w);                                // пустая капля — ничего
console.log(JSON.stringify({texts, toasts, sounds, loads, bal:G.bal, wd:G.wd}));
"""
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["texts"], [{"x": 100, "y": 166, "t": "+0,01 GRAM"}])     # только в текущей локации
        self.assertEqual(out["toasts"], ["Выпало с монстра: +0,02 GRAM", "Выпало с монстра: +0,01 GRAM"])
        self.assertEqual(out["sounds"], ["level", "level"])
        self.assertEqual(out["loads"], 2)
        self.assertAlmostEqual(out["bal"], 1.53)
        self.assertAlmostEqual(out["wd"], 0.53)                                    # выводимые


if __name__ == "__main__":
    unittest.main()
