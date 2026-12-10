"""Боты нагрузочного теста ведут себя как игроки (ТЗ, п. 5): фармят общих мобов, получают урон, пьют зелья,
умирают и возрождаются, бьют мирового босса и подбирают его добычу, применяют умения, массово переподключаются.
Настоящий класс Bot из loadtest.py, соединение заменено записью отправленного.
Запуск: python -m unittest test_loadtest_roles
"""
import asyncio
import json
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
try:
    import aiohttp  # noqa: F401
except ImportError:                                   # тест логики ботов сеть не трогает
    sys.modules["aiohttp"] = MagicMock()

import loadtest as lt  # noqa: E402
import mobguard  # noqa: E402
import pvpguard  # noqa: E402

WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")


class FakeWS:
    def __init__(self):
        self.out = []
        self.closed = False

    async def send_str(self, text):
        self.out.append(json.loads(text))

    async def close(self):
        self.closed = True


def args(**kw):
    a = dict(one_loc=False, players=10, chat_rate=1, dm_rate=1, pos_rate=1, churn_min=0, skill_burst=0, reconnect=True)
    a.update(kw)
    return types.SimpleNamespace(**a)


def bot(role="pve", k=0, n=5, **kw):
    b = lt.Bot(n, args(**kw), lt.Stats(), None, [])
    b.setup_role(role, k)
    b.ws = FakeWS()
    b.entered = True
    return b


def run(coro):
    return asyncio.run(coro)


class Layout(unittest.TestCase):
    def test_mob_types_exist_where_bots_fight(self):
        """Тип моба под номером принимает сервер (иначе mobs.bad_type и пустой прогон)."""
        for loc in (lt.FIELD_LOC, lt.PVP_LOC):
            for i in range(lt.MOB_GROUPS * lt.MOBS_PER_BOT):
                typ = lt.mob_type(loc, i)
                self.assertIsNotNone(mobguard.mob_level(typ, loc), (loc, i, typ))
                self.assertLessEqual(mobguard.mob_level(typ, loc), 1 + 12)      # засчитывается игроку 1 уровня
                self.assertIsNotNone(mobguard.mob_hp(typ))

    def test_entries_match_server(self):
        for loc, pt in lt.ENTRY.items():
            self.assertIn(pt, pvpguard.ENTRY[loc], loc)

    def test_idle_locs_open_for_level_1(self):
        """Гуляющих ботов сервер пускает в их локации (раньше часть ботов стояла в ангаре — loc.lvl_denied)."""
        mins = dict(re.findall(r'"(\w+)": (\d+)', WEB[WEB.index("LOC_MIN_LVL = {"):].split("\n")[0]))
        for loc in lt.LOCS:
            self.assertNotIn(loc, mins, loc)

    def test_boss_spot_in_reach(self):
        """Где бы бот ни бродил у босса (квадрат ±span) и куда бы ни шёл от входа — удар засчитывается (WB_REACH)."""
        b = bot("boss")
        ax, ay = b.anchor
        for dx in (-b.span, b.span):
            for dy in (-b.span, b.span):
                self.assertLess(((ax + dx - lt.WB_XY[0]) ** 2 + (ay + dy - lt.WB_XY[1]) ** 2) ** 0.5, lt.WB_REACH)
        for _ in range(50):
            tx, ty = bot("boss").target
            self.assertLessEqual(abs(tx - ax), b.span)
            self.assertLessEqual(abs(ty - ay), b.span)


class Pve(unittest.TestCase):
    def test_role_setup(self):
        b = bot("pve", k=3)
        self.assertEqual((b.home, b.loc), (lt.FIELD_LOC, lt.FIELD_LOC))
        self.assertEqual(b.mobs, list(range(18, 24)))
        ex, ey = lt.ENTRY[lt.FIELD_LOC]
        self.assertLessEqual(abs(b.x - ex), 40)
        self.assertLessEqual(abs(b.y - ey), 40)
        self.assertEqual(bot("pve", one_loc=True).home, lt.PVP_LOC)

    def test_fight_messages(self):
        b = bot("pve")
        run(b.pve_step(1000.0))
        t = [m["t"] for m in b.ws.out]
        self.assertEqual(t, ["mctl", "mpos", "mhit"])
        hit = b.ws.out[2]
        i, typ, dmg = hit["h"][0]
        self.assertEqual((hit["loc"], i, typ), (lt.FIELD_LOC, b.mobs[0], lt.mob_type(lt.FIELD_LOC, b.mobs[0])))
        self.assertTrue(6 <= dmg <= 14)
        self.assertIn(("mh", b.uid, lt.FIELD_LOC, i), b.stats.sent)

    def test_kill_claim_and_loot(self):
        b = bot("pve")
        i = b.mobs[0]
        b.stats.mark(("mh", b.uid, b.loc, i))
        run(b.on_world("mdie", {"t": "mdie", "loc": b.loc, "i": i, "by": b.uid, "iid": 7000000123}, True))
        self.assertNotIn(("mh", b.uid, b.loc, i), b.stats.sent)          # удар ушёл в смерть — без ложной задержки
        now = __import__("time").time()
        self.assertNotEqual(b.cur_mob(now), i)                               # убитого моба пропускает
        run(b.on_world("mres", {"t": "mres", "loc": b.loc, "i": i}, True))
        self.assertNotIn(i, b.mob_dead)                                      # возродился — снова в списке
        run(b.send_pos())
        pos = b.ws.out[-1]
        self.assertEqual(pos["mk"], [{"mob": lt.mob_type(b.loc, i), "loc": b.loc, "iid": 7000000123}])
        self.assertEqual(pos["kn"], 1)
        run(b.on_world("kres", {"t": "kres", "n": 1, "drops": [{"id": "wire"}]}, True))
        self.assertEqual(len(b.stats.lat["kill_loot"]), 1)
        self.assertEqual((b.stats.counts["kres"], b.stats.counts["drops"]), (1, 1))

    def test_foreign_kill_no_claim(self):
        b = bot("pve")
        run(b.on_world("mdie", {"t": "mdie", "loc": b.loc, "i": b.mobs[0], "by": 1, "iid": 5}, True))
        self.assertEqual(b.kills, [])

    def test_mob_hp_latency(self):
        b = bot("pve")
        run(b.pve_step(1000.0))
        i = b.ws.out[2]["h"][0][0]
        run(b.on_world("mhp", {"t": "mhp", "loc": b.loc, "u": [[i, 10, 20]]}, True))
        self.assertEqual(len(b.stats.lat["mob_hit"]), 1)


class Life(unittest.TestCase):
    def test_death_respawn_return(self):
        b = bot("pve")
        b.pots = 0
        b.stats.mark(("mh", b.uid, b.loc, 1))
        b.hurt(10_000)
        b.life(100.0)
        self.assertTrue(b.dead)
        self.assertNotIn(("mh", b.uid, b.loc, 1), b.stats.sent)
        b.life(103.0)
        self.assertTrue(b.dead)                                               # лежит 5 секунд
        b.life(105.5)
        self.assertFalse(b.dead)
        self.assertEqual((b.loc, b.hp), ("lobby", b.mhp))                     # возрождение — в ангаре
        b.life(b.back_at + 0.1)
        self.assertEqual(b.loc, lt.FIELD_LOC)
        self.assertEqual(b.stats.counts["deaths"], 1)
        self.assertEqual(b.stats.counts["respawns"], 1)

    def test_dead_flag_in_pos(self):
        b = bot("pve")
        b.pots = 0
        b.hurt(10_000)
        b.life(100.0)
        run(b.send_pos())
        self.assertTrue(b.ws.out[-1]["dead"])
        self.assertEqual(b.ws.out[-1]["hp"], 0)

    def test_potion(self):
        b = bot("pve")
        lt.random.seed(1)
        for _ in range(200):
            b.hurt(30)
            if b.stats.counts["potions"]:
                break
        self.assertEqual(b.stats.counts["potions"], 1)
        self.assertEqual(b.hp, b.mhp)

    def test_pvp_bot_returns_after_loc_fix(self):
        b = lt.Bot(1, args(), lt.Stats(), None, [])
        b.role, b.loc, b.home, b.fighter_of = "pvp", lt.PVP_LOC, lt.PVP_LOC, 2
        b.ws = FakeWS()
        run(b.on_world("loc_fix", {"t": "loc_fix", "loc": "lobby", "x": 500, "y": 640, "text": "В бою"}, True))
        self.assertEqual(b.loc, "lobby")
        b.life(__import__("time").time() + 1)
        self.assertEqual(b.loc, "lobby")                                      # не сразу — через 10 с
        b.life(b.back_at + 0.1)
        self.assertEqual(b.loc, lt.PVP_LOC)

    def test_pvp_bots_do_not_die_by_mobs(self):
        b = bot("idle")
        b.hp = 0
        b.life(100.0)
        self.assertFalse(b.dead)


class Boss(unittest.TestCase):
    def test_walk_in_then_hit(self):
        b = bot("boss")
        self.assertEqual(b.loc, lt.WB_LOC)
        self.assertIsNotNone(b.target)                                        # от входа в логово — к боссу
        for _ in range(20):
            b.walk()
        self.assertIsNone(b.target)
        run(b.boss_step(1.0))
        self.assertEqual(b.ws.out[-1]["t"], "wbhit")
        run(b.on_world("wb", {"t": "wb", "hp": 5_000_000, "active": True}, True))
        run(b.on_world("wb", {"t": "wb", "hp": 4_999_000, "active": True}, True))
        self.assertEqual(len(b.stats.lat["wb_update"]), 1)

    def test_loot_pickup(self):
        b = bot("boss")
        b.target = None
        b.x, b.y = 900, 700
        run(b.on_world("wbloot", {"t": "wbloot", "items": [{"id": "1", "x": 1000, "y": 700}, {"id": "2", "x": 910, "y": 690}]}, True))
        self.assertEqual(b.pick, "2")                                         # ближайшая кучка
        for _ in range(3):
            b.walk()
        run(b.boss_step(1.0))
        self.assertEqual(b.ws.out[-1], {"t": "wbpick", "id": "2"})
        self.assertEqual(b.pick, "1")                                         # дальше — следующая
        run(b.on_world("wbrm", {"t": "wbrm", "id": "1"}, True))
        self.assertIsNone(b.pick)

    def test_aoe_hurts_inside_circle(self):
        b = bot("boss")
        b.pots = 0
        hp = b.hp
        run(b.on_world("wbaoe", {"t": "wbaoe", "x": b.x + 500, "y": b.y, "r": 110}, True))
        self.assertEqual(b.hp, hp)
        run(b.on_world("wbaoe", {"t": "wbaoe", "x": b.x, "y": b.y, "r": 110}, True))
        self.assertLess(b.hp, hp)


class Skills(unittest.TestCase):
    def test_sfx_matched_by_label(self):
        a, b = bot("idle", n=1), bot("idle", n=2)
        run(a.cast(a.x, a.y))
        fx = a.ws.out[-1]
        self.assertEqual(fx["t"], "sfx")
        self.assertIn(fx["s"], lt.GUARD_SKILLS)
        label = fx["x"][0][2]
        self.assertRegex(label, r"^\d{1,7}$")                                 # skillfx.NUM: иначе сервер выбросит надпись
        b.stats = a.stats
        run(b.on_world("sfx", {"t": "sfx", "x": [[0, 0, label, "#FFFFFF"]]}, True))
        self.assertEqual(len(a.stats.lat["skill_fx"]), 1)

    def test_labels_unique_across_bots(self):
        """Метки эффектов разных ботов не совпадают (до 999 ботов в прогоне — с запасом над 200)."""
        seen = set()
        for n in range(999):
            b = bot("idle", n=n)
            run(b.cast(0, 0))
            seen.add(b.ws.out[-1]["x"][0][2])
        self.assertEqual(len(seen), 999)

    def test_skill_hits_counted_apart(self):
        src = Path(lt.__file__).read_text(encoding="utf-8")
        self.assertIn('self.stats.got("pvp_skill", ("pvp", d.get("hid")), record)', src)
        self.assertIn('"skill": True', src)


class Churn(unittest.TestCase):
    def test_mass_drop_waits_all_back(self):
        class B:
            def __init__(self):
                self.alive, self.stuck, self.hellos, self.leaving, self.pause = True, False, 1, False, None
                self.ws = self

            async def close(self):
                self.hellos += 1                                                # «вернулся» сразу

        bots = [B() for _ in range(5)]
        stats = lt.Stats()
        orig = lt.time.time
        run(lt.mass_drop(bots, stats, orig()))
        self.assertEqual((stats.counts["mass_dropped"], stats.counts["mass_back"]), (5, 5))
        self.assertTrue(all(b.leaving for b in bots))
        self.assertTrue(all(0 <= b.pause <= 2 for b in bots))

    def test_left_on_purpose_not_unexpected(self):
        src = Path(lt.__file__).read_text(encoding="utf-8")
        sess = src[src.index("    async def session(self, stop_at, first=True):"):src.index("    async def sender(self, stop_at):")]
        self.assertIn('if dropped and self.leaving:', sess)
        self.assertLess(sess.index('if dropped and self.leaving:'), sess.index('self.stats.counts["unexpected_close"] += 1'))


class ServerReconnectInCombat(unittest.TestCase):
    def test_return_to_same_loc_is_not_flee(self):
        """Переподключение посреди боя в ту же локацию — не бегство (раньше игрока выкидывало в ангар)."""
        ws = WEB[WEB.index("async def handle_ws_message"):]
        head = ws[:ws.index("clean_pos(d, info)")]
        self.assertIn('back_in = (info.get("resume_chk") or (None,))[0] == new_loc', head)
        cond = [l for l in head.split("\n") if "in_pvp_combat(info)" in l][0]
        self.assertIn("not back_in", cond)
        # resume_chk снимает только первая проверка точки (pvpguard._entry_check в clean_pos) — после блока бегства
        self.assertLess(head.index("back_in ="), len(head))


if __name__ == "__main__":
    unittest.main()
