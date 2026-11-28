"""Маркет на телефоне: вещь не теряется (полные сумка и склад, оборванный ответ) и не удваивается (двойное нажатие).

Запуск: python -m unittest test_market_client
"""
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


def fn(name):
    a = GAME.index(f"async function {name}(")
    return GAME[a:GAME.index("\n}\n", a)]


class MarketClient(unittest.TestCase):
    def test_room_checked_before_buy_and_cancel(self):
        self.assertIn('if(!mkRoom(lot.item)){ toast("Освободи место в сумке или на складе"); return; }', fn("mkBuy"))
        self.assertIn('if(mine && !mkRoom(mine.item)){ toast("Освободи место в сумке или на складе"); return; }', fn("mkCancel"))

    def test_lost_reply_checked_on_server(self):
        self.assertIn("e.srv = !!r;", GAME)                                   # отказ сервера отличается от обрыва связи
        self.assertIn('h.kind === "buy"', fn("mkBuy"))
        self.assertIn('h.kind === "sell"', fn("mkCancel"))
        self.assertIn("(m.lots || []).some(l => mkSame(l.item, item)", fn("mkCreate"))

    def test_one_action_at_a_time(self):
        self.assertIn("mkCreate = once(mkCreate); mkBuy = once(mkBuy); mkCancel = once(mkCancel);", GAME)


if __name__ == "__main__":
    unittest.main()
