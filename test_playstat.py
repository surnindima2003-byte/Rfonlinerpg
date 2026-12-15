"""Отчёт перед выводом GRAM (решение владельца 15.12.2026): убийства и часы в сети по суткам, маркет за 7 дней.

Запуск: python -m unittest test_playstat
"""
import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import playstat
from models import Base, GramTx

ROOT = Path(__file__).resolve().parent
NANO = 1_000_000_000
DAY = 20000                       # какие-то сутки от 1970 года
NOW = DAY * 86400 + 3600


class Report(unittest.TestCase):
    def setUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        self.tmp = tempfile.mkdtemp()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.tmp}/p.db")
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

        async def init():
            async with self.engine.begin() as c:
                await c.run_sync(Base.metadata.create_all)
        asyncio.run(init())
        playstat._kills.clear()

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_s(self, fn):
        async def go():
            async with self.Session() as s:
                r = await fn(s)
                await s.commit()
                return r
        return asyncio.run(go())

    def test_minutes_and_kills_add_up(self):
        for _ in range(3):
            self.run_s(lambda s: playstat.write(s, {1, 2}, {1: 40, 3: 7}, DAY))
        r = self.run_s(lambda s: playstat.report(s, 1, now=NOW))
        self.assertEqual(r["days"][-1], {"day": DAY, "kills": 120, "hours": 0.1})
        self.assertEqual(len(r["days"]), 7)
        self.assertEqual(r["days"][0]["day"], DAY - 6)
        self.assertEqual((r["kills_max"], r["active_days"]), (120, 1))
        r3 = self.run_s(lambda s: playstat.report(s, 3, now=NOW))
        self.assertEqual((r3["days"][-1]["kills"], r3["days"][-1]["hours"]), (21, 0))   # убивал, но не в сети по минутам

    def test_bot_like_account(self):
        async def seed(s):
            for d in range(7):
                await playstat.write(s, {5}, {5: 9000}, DAY - d, secs=19 * 3600)
            s.add(GramTx(tg_id=5, kind="market_sell", amount=12 * NANO, ref="a", ts=NOW - 100))
            s.add(GramTx(tg_id=5, kind="market_sell", amount=3 * NANO, ref="b", ts=NOW - 200))
            s.add(GramTx(tg_id=5, kind="market_sell", amount=50 * NANO, ref="old", ts=NOW - 30 * 86400))   # старше 7 дней
            s.add(GramTx(tg_id=6, kind="market_sell", amount=9 * NANO, ref="other", ts=NOW - 100))
        self.run_s(seed)
        r = self.run_s(lambda s: playstat.report(s, 5, now=NOW))
        self.assertEqual((r["market_in"], r["market_n"], r["market_out"], r["paid_in"]), (15 * NANO, 2, 0, 0))
        self.assertEqual((r["hours_avg"], r["hours_max"], r["kills_avg"]), (19.0, 19.0, 9000))
        self.assertEqual(len(r["flags"]), 3)

    def test_normal_player(self):
        async def seed(s):
            await playstat.write(s, {8}, {8: 2500}, DAY, secs=3 * 3600)
            s.add(GramTx(tg_id=8, kind="deposit", amount=20 * NANO, ref="d", ts=NOW - 50))
            s.add(GramTx(tg_id=8, kind="market_buy", amount=-4 * NANO, ref="m", ts=NOW - 40))
            s.add(GramTx(tg_id=8, kind="market_sell", amount=2 * NANO, ref="n", ts=NOW - 30))
        self.run_s(seed)
        r = self.run_s(lambda s: playstat.report(s, 8, now=NOW))
        self.assertEqual((r["paid_in"], r["market_out"], r["flags"]), (20 * NANO, 4 * NANO, []))

    def test_tick_keeps_kills_on_error(self):
        playstat.note_kills(4, 10)

        class Broken:
            async def __aenter__(self):
                raise RuntimeError("база недоступна")

            async def __aexit__(self, *a):
                return False
        with mock.patch.object(playstat, "SessionLocal", Broken):
            asyncio.run(playstat.tick({4}))
        self.assertEqual(playstat._kills, {4: 10})
        with mock.patch.object(playstat, "SessionLocal", self.Session):
            asyncio.run(playstat.tick({4}))
        self.assertEqual(playstat._kills, {})
        r = self.run_s(lambda s: playstat.report(s, 4))
        self.assertEqual(r["days"][-1]["kills"], 10)

    def test_wiring(self):
        items_src = (ROOT / "items.py").read_text(encoding="utf-8")
        web = (ROOT / "webserver.py").read_text(encoding="utf-8")
        gram = (ROOT / "gram.py").read_text(encoding="utf-8")
        game = (ROOT / "game.html").read_text(encoding="utf-8")
        self.assertIn("playstat.note_kills(uid)", items_src)
        self.assertIn("await playstat.tick(online_ids)", web)
        self.assertIn('"rep": reps.get(x.tg_id)', gram)
        self.assertIn("${wdReport(w.rep)}", game)
        self.assertIn("R.flags.map(esc)", game)


if __name__ == "__main__":
    unittest.main()
