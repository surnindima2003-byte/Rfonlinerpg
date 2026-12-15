"""Экономика (решения владельца 16.12.2026): призовой фонд сезона от выручки магазина, сводка экономики для
админа, нижняя цена снаряжения на маркете по грейду, торговец без сфер.

Запуск: python -m unittest test_economy
"""
import asyncio
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import economy
import seasonpts
from models import Base, GameSave, GramTx, GramWallet, GramWithdrawal, MarketHist

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
N = 10 ** 9


class Db(unittest.TestCase):
    def setUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        self.tmp = tempfile.mkdtemp()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.tmp}/e.db")
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)

        async def init():
            async with self.engine.begin() as c:
                await c.run_sync(Base.metadata.create_all)
        asyncio.run(init())
        self.key = seasonpts.season_key()
        self.t0 = seasonpts.season_start(self.key)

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

    def add(self, *rows):
        async def go(s):
            for r in rows:
                s.add(r)
        self.run_s(go)

    def test_prize_pool_is_share_of_shop(self):
        self.assertEqual(self.run_s(lambda s: seasonpts.prize_pool(s, self.key)), 0)
        # 100 GRAM в магазине за сезон (+ покупка до сезона — не в счёт): 100 × 1,55 × 20% = 31 USDT
        self.add(GramTx(tg_id=1, kind="shop", amount=-100 * N, ref="a", ts=self.t0 + 60),
                 GramTx(tg_id=1, kind="shop", amount=-500 * N, ref="b", ts=self.t0 - 60),
                 GramTx(tg_id=1, kind="deposit", amount=900 * N, ref="c", ts=self.t0 + 60))
        from config import GRAM_USD
        pool = self.run_s(lambda s: seasonpts.prize_pool(s, self.key))
        self.assertAlmostEqual(pool, round(100 * GRAM_USD * 0.2, 2))
        self.assertAlmostEqual(seasonpts.place_usdt(1, pool), round(100 * pool / 320, 2))
        # большой сезон — не больше прежних 320 USDT, и места получают ровно прежнюю таблицу
        self.add(GramTx(tg_id=2, kind="shop", amount=-100_000 * N, ref="d", ts=self.t0 + 120))
        pool = self.run_s(lambda s: seasonpts.prize_pool(s, self.key))
        self.assertEqual(pool, 320)
        self.assertEqual([seasonpts.place_usdt(p, pool) for p in (1, 2, 3, 4, 11, 21)], [100, 50, 50, 10, 5, 0])

    def test_summary(self):
        now = self.t0 + 3 * 86400
        self.add(GramWallet(tg_id=1, memo="m1", balance=50 * N, spent=0, locked=10 * N, created=1),
                 GramWallet(tg_id=2, memo="m2", balance=30 * N, spent=0, locked=0, created=1),
                 GramTx(tg_id=1, kind="deposit", amount=40 * N, ref="d", ts=now - 100),
                 GramTx(tg_id=1, kind="stars", amount=10 * N, ref="s", ts=now - 100),
                 GramTx(tg_id=1, kind="shop", amount=-20 * N, ref="sh", ts=now - 100),
                 GramTx(tg_id=1, kind="market_buy", amount=-10 * N, ref="mb", ts=now - 100),
                 GramTx(tg_id=2, kind="market_sell", amount=int(9.5 * N), ref="ms", ts=now - 100),
                 GramTx(tg_id=1, kind="ref", amount=1 * N, ref="r", ts=now - 100),
                 GramTx(tg_id=2, kind="withdraw", amount=-5 * N, ref="w", ts=now - 100),
                 GramTx(tg_id=1, kind="deposit", amount=7 * N, ref="old", ts=now - 5 * 86400),
                 GramWithdrawal(tg_id=2, nick="x", address="a", amount=5 * N, payout=int(4.5 * N), status="paid", created=now - 90, updated=now - 80),
                 GramWithdrawal(tg_id=2, nick="x", address="a", amount=2 * N, payout=int(1.8 * N), status="pending", created=now - 50, updated=now - 50),
                 MarketHist(tg_id=2, kind="sell", item=json.dumps({"id": "g_hammer_3", "g": 2}), price=4 * N, other="", ts=now - 100),
                 MarketHist(tg_id=2, kind="sell", item=json.dumps({"id": "g_rifle_3", "g": 2}), price=6 * N, other="", ts=now - 100),
                 MarketHist(tg_id=2, kind="sell", item=json.dumps({"id": "sph_cu", "n": 3}), price=1 * N, other="", ts=now - 100),
                 GameSave(tg_id=1, data=json.dumps({"S": {"scrap": 1200, "cores": 30}}), updated=now - 100),
                 GameSave(tg_id=2, data=json.dumps({"S": {"scrap": 800, "cores": 10}}), updated=now - 10 * 86400))
        r = self.run_s(lambda s: economy.summary(s, now=now))
        d = r["flows"]["day"]
        self.assertEqual((d["deposit"], d["stars"], d["shop"], d["market"]), (40, 10, 20, 10))
        self.assertAlmostEqual(d["market_fee"], 0.5)
        self.assertEqual((d["withdraw_req"], d["withdraw_paid"], d["withdraw_n"], d["ref"]), (5, 4.5, 1, 1))
        self.assertAlmostEqual(d["house"], 20 + 0.5 + 0.5 - 1)          # магазин + комиссии − рефералка
        self.assertEqual(r["flows"]["week"]["deposit"], 47)
        self.assertEqual(r["balances"], {"total": 80, "stars": 10, "withdrawable": 70, "pending_n": 1, "pending": 2})
        self.assertEqual(r["prices"][2], {"grade": "синий", "avg": 5, "deals": 2})
        self.assertIsNone(r["prices"][3]["avg"])
        self.assertEqual(r["scrap"], {"players": 1, "scrap": 1200, "cores": 30, "scrap_avg": 1200})
        self.assertEqual(r["season"]["pool_max"], 320)
        json.dumps(r)                                                     # уходит в ответ как есть


class Rules(unittest.TestCase):
    def test_gear_floor_server_and_client(self):
        server = re.search(r"GEAR_MIN_PRICE = \(([^)]*)\)", WEB).group(1)
        client = re.search(r"const MK_GEAR_MIN = \[([^\]]*)\]", GAME).group(1)
        self.assertEqual([float(x) for x in server.split(",")], [0.1, 0.5, 3.0, 3.0])
        self.assertEqual([float(x) for x in client.split(",")], [0.1, 0.5, 3.0, 3.0])
        # грейд для проверки — по реестру после escrow, а не по словам телефона
        self.assertIn('price < round(GEAR_MIN_PRICE[max(0, min(3, int(real.get("g", 0) or 0)))] * gram.NANO)', WEB)
        self.assertIn("await s.rollback()                                       # грейд — по реестру", WEB)

    def test_trader_sells_only_repair_kits(self):
        a = GAME.index("const TR_SECT = [")
        sect = GAME[a:GAME.index("];", a)]
        self.assertIn('["kit_s", "kit_l"]', sect)
        for x in ("sph_cu", "sph_ti", "g_sensor_1", "weaponId"):
            self.assertNotIn(x, sect)

    def test_admin_wiring(self):
        stats = (ROOT / "stats.py").read_text(encoding="utf-8")
        self.assertIn("eco = await economy.summary(s)", stats)
        self.assertIn('"economy": eco,', stats)
        self.assertIn("${adEconomy(adStats.economy)}", GAME)
        self.assertIn('"pool": pool, "pool_max": PRIZE_MAX', (ROOT / "seasonpts.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
