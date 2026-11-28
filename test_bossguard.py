"""Урон по боссам событий (мировой босс, Кровавая башня): засчитывается не больше честного урона в секунду.

Раньше каждый удар срезался до (40 + 8·ур.)·6 и шёл не чаще раза в 0,25 с — сильные пилоты упирались в потолок
(в башне побеждает нанёсший больше урона), а изменённый телефон получал тот же потолок без снаряжения.

Запуск: python -m unittest test_bossguard
"""
import asyncio
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from unittest import mock

for name in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    try:
        __import__(name)
    except Exception:                         # в проверке без сервера — заглушки, как в test_quests
        sys.modules[name] = mock.MagicMock()
import bossguard   # noqa: E402
import pvpguard    # noqa: E402

import items      # noqa: E402


def P(uid=1, lvl=35, **kw):
    return {"id": uid, "lvl": lvl, "lvl_cap": lvl, **kw}


class Budget(unittest.TestCase):
    def setUp(self):
        bossguard._bud.clear(); bossguard._last.clear()
        pvpguard._pts.clear()
        items._gem_cx.clear()

    def test_strong_honest_player_not_cut(self):
        # 35 ур., лучший честный крит ~12 000 при ~2,5 удара в секунду — раньше каждый срезался до 1 920
        pvpguard.set_points(1, 0)
        got, t = 0, 1000.0
        for _ in range(100):                     # 40 секунд: 2,5 удара в секунду по 8 000 = 20 000 в секунду
            got += bossguard.take("tw", P(), 8000, now=t)
            t += 0.4
        self.assertEqual(got, 800_000)

    def test_forged_damage_limited_to_honest_rate(self):
        pvpguard.set_points(1, 0)
        rate = bossguard.dps(35, pvpguard.points(35, 0), 0)
        got, t = 0, 1000.0
        for _ in range(600):                     # 60 секунд по 10 миллионов
            got += bossguard.take("wb", P(), 10_000_000, now=t)
            t += 0.1
        self.assertLessEqual(got, rate * (bossguard.BURST + 60) + 1)
        self.assertGreater(got, rate * 60 * 0.9)

    def test_low_level_much_lower_than_top(self):
        self.assertLess(bossguard.dps(10, pvpguard.points(10, 0)), bossguard.dps(35, pvpguard.points(35, 0)) / 3)

    def test_flood_of_messages(self):
        a = bossguard.take("wb", P(), 100, now=10.0)
        b = bossguard.take("wb", P(), 100, now=10.01)       # чаще 20 сообщений в секунду — мимо
        self.assertEqual((a, b), (100, 0))

    def test_events_have_separate_budgets(self):
        t = 1000.0
        bossguard.take("wb", P(), 10**9, now=t)
        self.assertGreater(bossguard.take("tw", P(), 1000, now=t + 0.1), 0)

    def test_bad_input(self):
        for v in ("x", None, -5, 0, [1]):
            self.assertEqual(bossguard.take("wb", P(uid=9), v, now=5.0), 0)

    def test_bought_points_and_gems_raise_cap(self):
        self.assertGreater(bossguard.dps(20, 300), bossguard.dps(20, 57))
        self.assertGreater(bossguard.dps(20, 57, 500), bossguard.dps(20, 57, 0))

    def test_gem_atk_max_matches_items(self):
        full = {g: items.gem_cap(g) for g in items.GEMS}
        self.assertEqual(bossguard.GEM_ATK_MAX, items.gem_bonus(full)["atk"])

    def test_admin_not_limited(self):
        self.assertEqual(bossguard.take("wb", P(admin=True), 10**9, now=1.0), 10**9)


class WiredIn(unittest.TestCase):
    def test_worldboss_and_tower_use_budget(self):
        import tower
        import worldboss
        tower.st.update(phase="run", reg={5}, dead=set(), hp=10**9, max=10**9, dmg={}, nick={})
        info = {"id": 5, "loc": "tower", "lvl": 30, "lvl_cap": 30, "dead": False}
        asyncio.run(tower.on_hit(info, {"dmg": 9000}, None, None))
        self.assertEqual(tower.st["dmg"][5], 9000)            # раньше — не больше 1 680
        worldboss.start(manual=True)
        hp = worldboss.st["hp"]

        class Season:
            async def add(self, *a):
                pass
        near = {"id": 6, "loc": "wboss", "x": worldboss.X, "y": worldboss.Y + 100, "lvl": 30, "lvl_cap": 30, "dead": False}
        asyncio.run(worldboss.on_hit(near, {"dmg": 9000}, None, Season()))
        self.assertEqual(worldboss.st["hp"], hp - 9000)
        worldboss.st.update(active=False, loot={})


if __name__ == "__main__":
    unittest.main()
