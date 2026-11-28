"""Задания и очки сезона: начисление, сброс дня, постоянное задание, границы сезона по МСК."""
import asyncio
import os
import sys
import types
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for name in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "gram", "config"):
    try:
        __import__(name)
    except Exception:
        m = types.ModuleType(name); sys.modules[name] = m
        m.web = None; m.select = None; m.SessionLocal = None; m.SeasonPts = m.GameSave = m.Meta = m.GramTx = None; m.GRAM_USD = 1.55
        m.inc = m.gauge = m.observe = lambda *a, **k: None

import seasonpts as sp  # noqa: E402


class SeasonPtsTest(unittest.TestCase):
    def setUp(self):
        sp._st.clear(); sp._dirty.clear()
        self.sent = []

        async def push(uid, msg):
            self.sent.append(msg)
        sp._push = push

        async def fake_load(uid):
            st = sp._st.get(uid)
            if not st:
                st = sp._st[uid] = {"season": sp.season_key(), "pts": 0, "data": {}}
            return st
        self._orig = sp._load
        sp._load = fake_load

    def tearDown(self):
        sp._load = self._orig

    def run_(self, coro):
        return asyncio.run(coro)

    def test_chat_task(self):
        for _ in range(9):
            self.run_(sp.add(1, "chat"))
        self.assertEqual(sp._st[1]["pts"], 0)
        self.run_(sp.add(1, "chat"))
        self.assertEqual(sp._st[1]["pts"], 30)
        self.run_(sp.add(1, "chat"))                    # повторно за день — не начисляется
        self.assertEqual(sp._st[1]["pts"], 30)
        self.assertIn("сообщений", self.sent[-1]["text"])

    def test_market_buy_daily_and_permanent(self):
        self.run_(sp.add(1, "mbuy", 1.5))
        self.assertEqual(sp._st[1]["pts"], 10)          # +10 за целый GRAM
        self.run_(sp.add(1, "mbuy", 1.6))               # всего 3,1 GRAM: ещё +20 постоянных и +100 дневных
        self.assertEqual(sp._st[1]["pts"], 130)

    def test_market_pair_cap(self):
        self.run_(sp.add_trade(1, 2, 50))                # «стирка» 50 GRAM между двумя аккаунтами
        self.assertEqual(sp._st[1]["pts"], 130)          # в задания пошло только 3 GRAM: +30 постоянных и +100 дневных
        self.assertEqual(sp._st[2]["pts"], 100)          # продавцу — только дневное задание
        self.run_(sp.add_trade(1, 2, 50))                # повторно с тем же контрагентом в тот же день — ничего
        self.assertEqual(sp._st[1]["pts"], 130)
        self.run_(sp.add_trade(1, 3, 1))                 # другой продавец — считается
        self.assertEqual(sp._st[1]["pts"], 140)
        self.run_(sp.add_trade(1, 1, 5))                 # сам у себя — никогда
        self.assertEqual(sp._st[1]["pts"], 140)

    def test_day_reset(self):
        for _ in range(10):
            self.run_(sp.add(1, "chat"))
        sp._st[1]["data"]["day"]["key"] = "2000-01-01"  # наступил новый день
        for _ in range(10):
            self.run_(sp.add(1, "chat"))
        self.assertEqual(sp._st[1]["pts"], 60)

    def test_kills_counters(self):
        self.assertEqual(sp.kill_counter("sector1"), "kill_f1")
        self.assertEqual(sp.kill_counter("iron_canyon"), "kill_farm")
        self.assertIsNone(sp.kill_counter("arena_fear"))
        self.run_(sp.add(1, "kill_f1", 24999))          # недельное задание — 25 000 убийств (было 100 000)
        self.assertEqual(sp._st[1]["pts"], 0)
        self.run_(sp.add(1, "kill_f1", 1))
        self.assertEqual(sp._st[1]["pts"], 300)

    def test_tower_and_boss_tasks_pay(self):
        self.run_(sp.add(1, "tower", 3))                # события открыты: башня 3 раза — +200
        self.assertEqual(sp._st[1]["pts"], 200)
        self.run_(sp.add(1, "wboss", 3))                # мировой босс 3 удара — ещё +200
        self.assertEqual(sp._st[1]["pts"], 400)

    def test_season_bounds_msk(self):
        self.assertEqual(sp.season_key(datetime(2026, 11, 1, 17, 59, tzinfo=sp.MSK)), "2026-10")
        self.assertEqual(sp.season_key(datetime(2026, 11, 1, 18, 0, tzinfo=sp.MSK)), "2026-11")
        self.assertEqual(sp.season_end("2026-10"), int(datetime(2026, 11, 1, 18, tzinfo=sp.MSK).timestamp()))
        self.assertEqual(sp.season_end("2026-12"), int(datetime(2027, 1, 1, 18, tzinfo=sp.MSK).timestamp()))


class PrizeTest(unittest.TestCase):
    def test_prizes(self):
        self.assertEqual([sp.PRIZES_USDT.get(r, 0) for r in (1, 2, 3, 4, 10, 11, 20, 21)], [100, 50, 50, 10, 10, 5, 5, 0])
        self.assertEqual(sum(sp.PRIZES_USDT.values()), 320)

    def test_prev_season(self):
        self.assertEqual(sp.prev_season("2026-10"), "2026-09")
        self.assertEqual(sp.prev_season("2027-01"), "2026-12")


if __name__ == "__main__":
    unittest.main()


class FlushTest(unittest.TestCase):
    """Параллельные flush идут по очереди; при ошибке базы очки не теряются (игрок остаётся в списке на запись)."""
    def setUp(self):
        sp._st.clear(); sp._dirty.clear()
        self.saved, self.fail = [], False
        test = self

        class Sess:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def execute(self, q):
                await asyncio.sleep(0.01)
                if test.fail:
                    raise RuntimeError("db down")
                test.saved.append(q)
            async def commit(self): pass

        class Upd:
            def where(self, *a): return self
            def values(self, **k): self.k = k; return self
            def execution_options(self, **k): return self

        sa = types.ModuleType("sqlalchemy"); sa.update = lambda *a: Upd(); sa.select = None
        dba = types.ModuleType("db_atomic"); dba.insert_ignore = lambda *a, **k: ("ins", k)
        self._mods = {k: sys.modules.get(k) for k in ("sqlalchemy", "db_atomic")}
        sys.modules["sqlalchemy"], sys.modules["db_atomic"] = sa, dba
        self._sess, self._model = sp.SessionLocal, sp.SeasonPts
        sp.SessionLocal = Sess
        sp.SeasonPts = types.SimpleNamespace(__table__=None, tg_id=0, season=0)
        sp._st[1] = {"season": "2026-10", "pts": 5, "data": {}}

    def tearDown(self):
        for k, v in self._mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        sp.SessionLocal, sp.SeasonPts = self._sess, self._model

    def test_failed_flush_keeps_dirty(self):
        sp._dirty.add(1); self.fail = True
        with self.assertRaises(RuntimeError):
            asyncio.run(sp.flush())
        self.assertIn(1, sp._dirty)

    def test_parallel_flushes_serialized(self):
        sp._dirty.add(1)

        async def two():
            sp._flush_lock = asyncio.Lock()               # новый цикл событий — новый замок
            await asyncio.gather(sp.flush(), sp.flush())
        asyncio.run(two())
        self.assertEqual(len(self.saved), 2)              # одна пачка: вставка + обновление, второй flush пустой
        self.assertEqual(sp._dirty, set())

    def test_season_change_writes_old_points_first(self):
        """Сезон сменился, а очки прошлого ещё не записаны: _load сначала записывает их, потом грузит новый сезон."""
        sp._st[1] = {"season": "2000-01", "pts": 777, "data": {}}
        sp._dirty.add(1)
        written = []

        async def fake_flush():
            written.append((sp._st[1]["season"], sp._st[1]["pts"]))
            sp._dirty.discard(1)

        class Res:
            def scalar_one_or_none(self): return None

        class Sess2:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def execute(self, q): return Res()

        q = types.SimpleNamespace(where=lambda *a: q)
        orig = (sp.flush, sp.select, sp.SessionLocal)
        sp.flush, sp.select, sp.SessionLocal = fake_flush, (lambda *a: q), Sess2
        sp.SeasonPts = types.SimpleNamespace(__table__=None, tg_id=0, season=0)
        try:
            st = asyncio.run(sp._load(1))
        finally:
            sp.flush, sp.select, sp.SessionLocal = orig
        self.assertEqual(written, [("2000-01", 777)])        # старый сезон записан до замены
        self.assertEqual((st["season"], st["pts"]), (sp.season_key(), 0))
