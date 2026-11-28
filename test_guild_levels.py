"""Гильдии: 30 мест и 30 уровней, уровень даёт каждому участнику небольшие характеристики.

Дизайн — docs/superpowers/specs/2026-11-28-guild-levels-design.md.
Запуск: python -m unittest test_guild_levels
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
for name in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    try:
        __import__(name)
    except Exception:                         # проверка без сервера — заглушки, как в test_quests
        sys.modules[name] = mock.MagicMock()

import bossguard    # noqa: E402
import guildlevels  # noqa: E402
import pvpguard     # noqa: E402

WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
GAME = (ROOT / "game.html").read_text(encoding="utf-8")


def near(a, b):
    return all(abs(a[k] - b[k]) < 1e-9 for k in b) and set(a) == set(b)


class Table(unittest.TestCase):
    def tearDown(self):
        guildlevels.forget(7)

    def test_first_level_gives_nothing(self):
        self.assertTrue(near(guildlevels.bonus(1), {"atk": 0, "def": 0, "hp": 0, "crit": 0, "rate": 0, "xp": 0, "scrap": 0}))

    def test_step_grows_with_level(self):
        self.assertAlmostEqual(guildlevels.bonus(2)["atk"], 0.002)
        self.assertAlmostEqual(guildlevels.bonus(10)["atk"], 0.018)
        self.assertAlmostEqual(guildlevels.bonus(20)["atk"], 0.048)
        self.assertAlmostEqual(guildlevels.bonus(21)["atk"] - guildlevels.bonus(20)["atk"], 0.005)

    def test_level_30(self):
        self.assertTrue(near(guildlevels.bonus(30), {"atk": 0.098, "def": 0.098, "hp": 0.098, "crit": 2, "rate": 0.04, "xp": 0.06, "scrap": 0.05}))

    def test_milestones(self):
        self.assertEqual(guildlevels.bonus(4)["xp"], 0)
        self.assertAlmostEqual(guildlevels.bonus(5)["xp"], 0.03)
        self.assertEqual(guildlevels.bonus(9)["crit"], 0)
        self.assertEqual(guildlevels.bonus(10)["crit"], 1)
        self.assertAlmostEqual(guildlevels.bonus(15)["scrap"], 0.05)
        self.assertAlmostEqual(guildlevels.bonus(20)["rate"], 0.02)
        self.assertAlmostEqual(guildlevels.bonus(25)["xp"], 0.06)

    def test_above_30_and_garbage(self):
        self.assertTrue(near(guildlevels.bonus(40), guildlevels.bonus(30)))
        self.assertEqual(guildlevels.clamp(40), 30)
        for v in (None, "x", 0, -3, 2.5):
            self.assertIn(guildlevels.clamp(v), range(1, 31))
        self.assertEqual(guildlevels.clamp(None), 1)

    def test_cost(self):
        self.assertEqual(guildlevels.up_cost(1), 10_000)
        self.assertEqual(guildlevels.up_cost(5), 154_000)
        self.assertEqual(guildlevels.up_cost(10), 501_000)
        self.assertEqual(guildlevels.up_cost(29), 3_063_000)
        self.assertIsNone(guildlevels.up_cost(30))
        self.assertIsNone(guildlevels.up_cost(45))
        self.assertEqual(sum(guildlevels.up_cost(n) for n in range(1, 30)), 34_438_000)

    def test_slots(self):
        self.assertEqual((guildlevels.SLOTS, guildlevels.LEVEL_MAX), (30, 30))

    def test_player_level_memory(self):
        self.assertEqual(guildlevels.level_of(7), 0)
        self.assertTrue(near(guildlevels.bonus_of(7), guildlevels.bonus(1)))
        guildlevels.remember(7, 15)
        self.assertEqual(guildlevels.level_of(7), 15)
        self.assertTrue(near(guildlevels.bonus_of(7), guildlevels.bonus(15)))
        guildlevels.forget(7)
        self.assertEqual(guildlevels.level_of(7), 0)
        guildlevels.remember(8, 20)
        guildlevels.cleanup({9})
        self.assertEqual(guildlevels.level_of(8), 0)              # ушедший из сети забыт


class ServerCaps(unittest.TestCase):
    """Честный игрок гильдии 30 ур. не упирается в пределы сервера: они шире ровно на бонус его гильдии."""

    def setUp(self):
        guildlevels.forget(1); guildlevels.remember(2, 30)
        pvpguard._pts.clear(); pvpguard._gem.clear()

    def tearDown(self):
        guildlevels.forget(2)

    def test_pvp_hp_and_armor_caps(self):
        a = {"id": 1, "mhp": 10**9, "mcp": 10**10, "hp": 10**9, "cp": 10**10, "df": 10**9}
        b = dict(a, id=2)
        pvpguard.sanitize(a, 35); pvpguard.sanitize(b, 35)
        self.assertAlmostEqual(b["mhp"] / a["mhp"], 1.098, delta=2 / a["mhp"])
        self.assertAlmostEqual(b["df_eff"] / a["df_eff"], 1.098, delta=2 / a["df_eff"])
        self.assertGreater(b["mcp"], a["mcp"])

    def test_pvp_hit_rate(self):
        a, b = {"id": 1, "cls": "sniper"}, {"id": 2, "cls": "sniper"}
        got = {1: 0, 2: 0}
        for i in range(2000):                     # 20 с ударов каждые 0,01 с — считаем, сколько пропущено
            t = 1000 + i * 0.01
            got[1] += pvpguard.hit_rate_ok(a, t); got[2] += pvpguard.hit_rate_ok(b, t)
        self.assertAlmostEqual(got[2] / got[1], 1.04, delta=0.01)

    def test_boss_dps(self):
        k = bossguard.player_dps({"id": 2, "lvl": 35}) / bossguard.player_dps({"id": 1, "lvl": 35})
        self.assertAlmostEqual(k, guildlevels.dps_k(guildlevels.bonus(30)), places=6)
        self.assertAlmostEqual(guildlevels.dps_k(guildlevels.bonus(30)), 1.098 * 1.04 * 1.05, places=6)

    def test_bm_k(self):
        self.assertAlmostEqual(guildlevels.bm_k(guildlevels.bonus(30)), 1 + 0.098 + 0.04 + 0.02, places=6)
        self.assertEqual(guildlevels.bm_k(guildlevels.bonus(1)), 1)

    def test_pvp_hit_damage_and_bm_in_server(self):
        self.assertIn('guildlevels.bonus_of(info["id"])["atk"]', WEB)       # предел урона удара по пилоту
        self.assertIn("guildlevels.bm_k(guildlevels.bonus_of(user[\"id\"]))", WEB)   # предел БМ в рейтинге


@unittest.skipUnless(shutil.which("node"), "нужен node")
class MirrorGame(unittest.TestCase):
    """Таблица уровней и цены в игре — те же, что на сервере (guildlevels)."""

    def test_same_table_and_cost(self):
        a = GAME.index("const G_SLOTS"); b = GAME.index("// ---- конец таблицы уровней гильдии ----", a)
        js = GAME[a:b] + "\nconsole.log(JSON.stringify({slots:G_SLOTS, max:G_LEVEL_MAX, b:Array.from({length:31}, (_, i) => gLevelBonus(i)), c:Array.from({length:31}, (_, i) => upCost(i)), m:gMax({level:7})}));"
        out = json.loads(subprocess.run([shutil.which("node"), "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout)
        self.assertEqual((out["slots"], out["max"], out["m"]), (30, 30, 30))
        for lv in range(1, 31):
            for k, v in guildlevels.bonus(lv).items():
                self.assertAlmostEqual(out["b"][lv][k], v, places=9, msg=f"уровень {lv}, {k}")
            self.assertEqual(out["c"][lv], guildlevels.up_cost(lv), f"цена с уровня {lv}")

    def test_old_bonus_gone_and_applied_in_stat(self):
        self.assertNotIn("gBonus(", GAME)                    # старый «+3% опыта за уровень»
        self.assertNotIn("GUILD_BASE_MAX", GAME)             # старые «+5 мест за уровень»
        st = GAME[GAME.index("function stat(){"):GAME.index("// Боевая мощь (БМ)")]
        self.assertIn("myGuildBonus()", st)


if __name__ == "__main__":
    unittest.main()
