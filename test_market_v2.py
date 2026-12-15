"""Маркет к Луту 2.0 (решение владельца 15.12.2026): поиск и фильтры на сервере, средняя цена за 7 дней,
20 лотов на продавца, снаряжение за GRAM с 15 ур., «продать всё серое» у торговца.

Запуск: python -m unittest test_market_v2
"""
import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")

try:
    import marketq                # без webserver: его импорт тянет realtime и ломает настройки других тестов
    HAVE_WEB = True
except Exception:                 # нет SQLAlchemy — проверим только тексты
    HAVE_WEB = False


def lot(i, id_, price, g=0, n=1, created=None):
    return {"id": i, "seller_id": "1", "seller": "x", "item": {"id": id_, "g": g, "e": 0, "n": n}, "price": price,
            "created": created if created is not None else 1000 + i}


@unittest.skipUnless(HAVE_WEB, "нет зависимостей сервера")
class Filter(unittest.TestCase):
    rows = [lot(1, "g_hammer_3", 50), lot(2, "g_hammer_3", 20, g=1), lot(3, "sph_cu", 30, n=10), lot(4, "g_armor_5", 90, g=2),
            lot(5, "sph_cu", 5, n=1)]

    def ids(self, body):
        page, total = marketq.market_filter(self.rows, body)
        return [r["id"] for r in page], total

    def test_default_newest(self):
        self.assertEqual(self.ids({}), ([5, 4, 3, 2, 1], 5))

    def test_ids_and_grade(self):
        self.assertEqual(self.ids({"ids": ["g_hammer_3"]}), ([2, 1], 2))
        self.assertEqual(self.ids({"ids": ["g_hammer_3"], "g": 1}), ([2], 1))
        self.assertEqual(self.ids({"g": "2"}), ([4], 1))
        self.assertEqual(self.ids({"g": "all"}), ([5, 4, 3, 2, 1], 5))
        self.assertEqual(self.ids({"ids": []}), ([], 0))
        self.assertEqual(self.ids({"g": "x"})[1], 5)

    def test_sort_per_unit(self):
        self.assertEqual(self.ids({"sort": "cheap"})[0], [3, 5, 2, 1, 4])     # 30 за 10 шт. — 3 за штуку
        self.assertEqual(self.ids({"sort": "dear"})[0], [4, 1, 2, 5, 3])

    def test_pages(self):
        rows = [lot(i, "sph_cu", 1) for i in range(450)]
        page, total = marketq.market_filter(rows, {"offset": 400})
        self.assertEqual((len(page), total), (50, 450))
        self.assertEqual(len(marketq.market_filter(rows, {})[0]), marketq.MARKET_PAGE)
        self.assertEqual(len(marketq.market_filter(rows, {"offset": "bad"})[0]), marketq.MARKET_PAGE)

    def test_limits(self):
        self.assertIn("MARKET_MAX_LOTS = 20 ", WEB)
        self.assertIn("MARKET_GEAR_LVL = 15\n", WEB)


@unittest.skipUnless(HAVE_WEB, "нет зависимостей сервера")
class Avg(unittest.TestCase):
    def test_seven_days_per_unit(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from models import Base, MarketHist
        tmp = tempfile.mkdtemp()
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp}/m.db")
        Session = async_sessionmaker(engine, expire_on_commit=False)
        now = int(time.time())
        N = 1_000_000_000

        async def go():
            async with engine.begin() as c:
                await c.run_sync(Base.metadata.create_all)
            async with Session() as s:
                for kind, item, price, ts in (("sell", {"id": "g_hammer_3", "g": 1}, 2 * N, now - 100),
                                              ("buy", {"id": "g_hammer_3", "g": 1}, 2 * N, now - 100),       # запись покупателя — не считаем
                                              ("sell", {"id": "g_hammer_3", "g": 1}, 4 * N, now - 86400),
                                              ("sell", {"id": "g_hammer_3", "g": 1}, 40 * N, now - 9 * 86400),  # старше недели
                                              ("sell", {"id": "sph_cu", "n": 10}, 1 * N, now - 50)):
                    s.add(MarketHist(tg_id=1, kind=kind, item=json.dumps(item), price=price, other="", ts=ts))
                await s.commit()
                with mock.patch.dict(marketq._avg, {"t": 0.0, "v": {}}):
                    return await marketq.market_avg(s)
        try:
            v = asyncio.run(go())
        finally:
            asyncio.run(engine.dispose())
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(v["g_hammer_3:1"], (3 * N, 2))
        self.assertEqual(v["sph_cu:0"], (N // 10, 1))


class Wiring(unittest.TestCase):
    def test_server(self):
        self.assertIn("progress.floor_lvl(await progress.prog_of(s, uid)) < MARKET_GEAR_LVL", WEB)
        self.assertIn('if item.get("uid") and not user.get("admin"):', WEB)
        self.assertEqual(WEB.count("marketq.lots_dirty()"), 3)    # выставил, снял, купил
        self.assertIn('"counts": counts, "avg":', WEB)

    def test_client(self):
        self.assertIn('mkApi("list", mkQuery())', GAME)
        self.assertIn("d.mkgrade || d.mkmore", GAME)
        self.assertIn("else if(d.sellgrey) sellGrey();", GAME)
        self.assertIn("const MK_GEAR_LVL = 15, MK_MAX_LOTS = 20;", GAME)

    @unittest.skipUnless(shutil.which("node"), "нет node")
    def test_sell_grey_keeps_codex_and_enchanted(self):
        a = GAME.index("function cxNeedMap(g){")
        b = GAME.index("\nfunction sellGrey(){", a)
        js = """
const ITEMS = {g_a_1:{type:"gear"}, g_b_1:{type:"gear"}, u_x:{type:"gear", uniq:true}, kit:{type:"mat"}};
const CODEX = [{id:"c1", g:0, slots:[{id:"g_b_1", e:0}, {id:"g_a_1", e:3}]}, {id:"c2", g:0, slots:[{id:"g_b_1", e:0}]},
               {id:"c3", g:1, slots:[{id:"g_a_1", e:0}]}];
const S = {codex:{}, inv:[{id:"g_a_1", g:0}, {id:"g_a_1", g:1}, {id:"g_a_1", g:0, e:2}, {id:"g_b_1", g:0, uid:"r1"},
                          {id:"u_x", g:0}, {id:"kit", n:3}, {id:"g_b_1", g:0}, {id:"g_b_1", g:0}]};
""" + GAME[a:b] + """
const idx = () => greyToSell().map(([, i]) => i).sort((p, q) => p - q);
const out = [idx(), greyKept()];
S.codex.c1 = [true];
out.push(idx(), greyKept());
console.log(JSON.stringify(out));"""
        r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
        # g_b_1 ждут две ячейки Кодекса: остаются две копии без номера, продаётся учтённая; +2 и уникальные не трогаем
        self.assertEqual(r, [[0, 3], 2, [0, 3, 7], 1])

    def test_query_ids_from_category(self):
        a = GAME.index("function mkQuery(offset){")
        body = GAME[a:GAME.index("\nasync function mkReload", a)]
        self.assertIn("mkCatOf(id) === mkCat", body)
        self.assertTrue(re.search(r"ids = all \? null", body))


if __name__ == "__main__":
    unittest.main()
