"""Общие мобы: урон складывается от разных игроков, лут получает нанёсший больше урона, моб возрождается."""
import json
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if "metrics" not in sys.modules:
    m = types.ModuleType("metrics"); m.inc = m.gauge = m.observe = lambda *a, **k: None
    sys.modules["metrics"] = m

import mobguard  # noqa: E402
import mobworld  # noqa: E402


class Conn:
    def __init__(self, uid, x=500, y=600):
        self.uid, self.closing = uid, False
        self.info = {"id": uid, "x": x, "y": y}
        self.got = []                                    # что пришло лично этому игроку (перемещения мобов)

    def push(self, text):
        self.got.append(json.loads(text))
        return True


class Hub:
    def __init__(self):
        self.a, self.b = Conn(1), Conn(2)
        self.sent, self.by_loc = [], {"iron_canyon": {self.a, self.b}}

    def to_loc(self, loc, p, skip_uid=None):
        self.sent.append(p)


class MobWorldTest(unittest.TestCase):
    def setUp(self):
        mobworld._mobs.clear(); mobworld._dirty.clear(); mobworld._own.clear(); mobworld._moved.clear(); mobworld._far.clear()
        self.hub = Hub()
        self.a, self.b = {"id": 1, "loc": "iron_canyon"}, {"id": 2, "loc": "iron_canyon"}

    def hit(self, who, i, dmg, typ="sentry_bot", loc="iron_canyon"):
        mobworld.on_hits(who, {"loc": loc, "h": [[i, typ, dmg]]}, self.hub)

    def test_top_damage_wins_and_passes_mobguard(self):
        self.hit(self.b, 5, 40); self.hit(self.a, 5, 30)          # добил A, но больше урона у B
        die = [p for p in self.hub.sent if p["t"] == "mdie"][0]
        self.assertEqual(die["by"], 2)
        self.assertIsNone(mobguard.check_kill(2, die["iid"], "sentry_bot"))

    def test_hp_broadcast_and_state(self):
        self.hit(self.a, 5, 20); mobworld.tick(self.hub)
        self.assertEqual(self.hub.sent[-1], {"t": "mhp", "loc": "iron_canyon", "u": [[5, 35, 55]]})
        self.assertEqual(mobworld.state("iron_canyon")["hp"], [[5, 35, 55]])

    def test_dead_mob_ignores_hits_then_respawns(self):
        self.hit(self.a, 5, 100)
        self.hit(self.b, 5, 100)
        self.assertEqual(sum(p["t"] == "mdie" for p in self.hub.sent), 1)
        mobworld._mobs["iron_canyon"][5]["dead_until"] = time.time() - 1
        mobworld.tick(self.hub)
        self.assertEqual(self.hub.sent[-1]["t"], "mres")

    def test_other_location_ignored(self):
        self.hit(self.a, 5, 20, loc="sector1")
        self.assertNotIn("sector1", mobworld._mobs)

    def test_unknown_mob_ignored(self):
        self.hit(self.a, 5, 20, typ="dragon")
        self.assertEqual(self.hub.sent, [])


class AbuseTest(MobWorldTest):
    """Подделанные удары: главарь в поле, убийство за одно сообщение, отнять чужого моба сменой типа."""
    def setUp(self):
        super().setUp()
        mobworld._budget.clear()

    def test_dungeon_boss_in_field_ignored(self):
        self.hit(self.a, 7, 10_000, typ="db40")
        self.assertEqual(self.hub.sent, [])
        self.assertNotIn(7, mobworld._mobs.get("iron_canyon", {}))

    def test_damage_limited_by_budget(self):
        # 60 главарей одним сообщением, каждому «полная прочность»: засчитывается не больше бюджета урона
        a = {"id": 1, "loc": "sector2", "lvl_cap": 40}
        hp = mobguard.mob_hp("db40")
        mobworld.on_hits(a, {"loc": "sector2", "h": [[i, "db40", hp] for i in range(60)]}, self.hub)
        kills = [p for p in self.hub.sent if p["t"] == "mdie"]
        budget = mobguard.dps_cap(40) * mobguard.BUDGET_SECONDS
        self.assertLessEqual(len(kills), budget // hp)
        self.assertLess(len(kills), 60)

    def test_type_swap_does_not_reset_mob(self):
        self.hit(self.b, 5, 40)                                   # B почти убил стража
        self.hit(self.a, 5, 1, typ="war_walker")                  # A шлёт другой тип под тем же номером
        self.assertEqual(mobworld._mobs["iron_canyon"][5]["hp"], 15)
        self.assertEqual(mobworld._mobs["iron_canyon"][5]["type"], "sentry_bot")


class OwnershipTest(MobWorldTest):
    def test_first_claim_wins_and_positions_relay(self):
        mobworld.on_claim(self.a, {"loc": "iron_canyon", "i": [3]}, self.hub)
        mobworld.on_claim(self.b, {"loc": "iron_canyon", "i": [3]}, self.hub)      # уже ведёт A
        owns = [p for p in self.hub.sent if p["t"] == "mown"]
        self.assertEqual([(p["i"], p["uid"]) for p in owns], [(3, 1)])
        mobworld.on_pos(self.b, {"loc": "iron_canyon", "m": [[3, 900, 900, 0, 0]]})  # чужого двигать нельзя
        mobworld.on_pos(self.a, {"loc": "iron_canyon", "m": [[3, 500, 600, 1.5, 2]]})
        mobworld.tick(self.hub)
        self.assertEqual(self.hub.b.got[-1], {"t": "mmv", "loc": "iron_canyon", "m": [[3, 500.0, 600.0, 1.5, 2, 1]]})

    def test_stale_owner_released(self):
        mobworld.on_claim(self.a, {"loc": "iron_canyon", "i": [3]}, self.hub)
        mobworld._own["iron_canyon"][3]["t"] -= mobworld.OWNER_STALE + 1
        mobworld.tick(self.hub)
        self.assertIn({"t": "mown", "loc": "iron_canyon", "i": 3, "uid": 0}, self.hub.sent)
        mobworld.on_claim(self.b, {"loc": "iron_canyon", "i": [3]}, self.hub)
        self.assertEqual(self.hub.sent[-1]["uid"], 2)

    def test_death_clears_owner(self):
        mobworld.on_claim(self.a, {"loc": "iron_canyon", "i": [5]}, self.hub)
        self.hit(self.a, 5, 100)
        self.assertNotIn(5, mobworld._own.get("iron_canyon", {}))


class MoveTraffic(unittest.TestCase):
    """Перемещения мобов: раньше каждый шаг мира (10 раз в секунду) все движения всех ведомых мобов уходили всем
    в локации — при 100 игроках в Мире ~185 КБ/с на игрока (tools/bench_server.py). Теперь как с игроками:
    рядом (всё ближе NEAR — гарантированно) — каждый шаг, дальним — раз в секунду последние позиции."""

    setUp_base = MobWorldTest.setUp
    hit = MobWorldTest.hit

    def setUp(self):
        self.setUp_base()
        self.far = Conn(3, 500 + mobworld.NEAR + 2000, 600)
        self.hub.by_loc["iron_canyon"].add(self.far)
        mobworld.on_claim(self.a, {"loc": "iron_canyon", "i": [3, 4]}, self.hub)

    def move(self, i, x, y=600):
        mobworld.on_pos(self.a, {"loc": "iron_canyon", "m": [[i, x, y, 0, 0]]})

    def ids(self, conn):
        return [r[0] for p in conn.got if p["t"] == "mmv" for r in p["m"]]

    def test_near_every_tick_far_once_a_second(self):
        self.move(3, 510)
        mobworld.tick(self.hub, slow=False)
        self.assertEqual(self.ids(self.hub.b), [3])
        self.assertEqual(self.ids(self.far), [])
        self.move(3, 520)
        mobworld.tick(self.hub, slow=False)
        self.assertEqual(self.ids(self.far), [])
        mobworld.tick(self.hub, slow=True)                  # раз в секунду — дальним последняя позиция
        far = [p for p in self.far.got if p["t"] == "mmv"]
        self.assertEqual(len(far), 1)
        self.assertEqual(far[0]["m"], [[3, 520.0, 600.0, 0, 0, 1]])
        mobworld.tick(self.hub, slow=True)                  # новых движений нет — ничего
        self.assertEqual(len([p for p in self.far.got if p["t"] == "mmv"]), 1)

    def test_mob_near_far_player_reaches_him_every_tick(self):
        self.move(4, 500 + mobworld.NEAR + 1900)            # моб убежал к дальнему игроку
        mobworld.tick(self.hub, slow=False)
        self.assertEqual(self.ids(self.far), [4])
        self.assertEqual(self.ids(self.hub.b), [])

    def test_freed_or_killed_mob_not_sent_later(self):
        self.move(3, 520); self.move(4, 530)
        mobworld.tick(self.hub, slow=False)
        mobworld._free("iron_canyon", 3, self.hub)          # владелец отпустил
        self.hit(self.a, 4, 1000)                           # убит
        mobworld.tick(self.hub, slow=True)
        self.assertEqual(self.ids(self.far), [])            # иначе у дальнего моб снова получил бы владельца

    def test_everything_within_near_every_tick(self):
        # на границе ближней зоны в любую сторону и по диагонали — каждый шаг
        import math
        for ang in range(0, 360, 15):
            mobworld._far.clear()
            self.hub.b.got.clear()
            d = mobworld.NEAR - 1
            self.move(3, 500 + d * math.cos(math.radians(ang)), 600 + d * math.sin(math.radians(ang)))
            mobworld.tick(self.hub, slow=False)
            self.assertEqual(self.ids(self.hub.b), [3], ang)

    def test_owner_check_is_not_quadratic(self):
        import inspect
        self.assertNotIn("any(c.uid ==", inspect.getsource(mobworld.tick))


if __name__ == "__main__":
    unittest.main()
