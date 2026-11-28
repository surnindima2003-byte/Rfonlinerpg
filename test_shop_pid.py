"""Покупка в магазине GRAM с номером (pid): потерянный ответ не оставляет игрока без пака и не списывает дважды.

Запуск: python -m unittest test_shop_pid
База не нужна: запросы к ней подменяются.
"""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m


try:
    import aiohttp  # noqa: F401
except ImportError:
    _stub("aiohttp", web=None, ClientTimeout=lambda **k: None, ClientSession=None)
try:
    import sqlalchemy  # noqa: F401
    import sqlalchemy.orm.attributes  # noqa: F401
except ImportError:
    _stub("sqlalchemy", select=None, func=None, update=None)
    _stub("sqlalchemy.orm")
    _stub("sqlalchemy.orm.attributes", set_committed_value=lambda *a: None)
for _name, _attrs in (("db", {"SessionLocal": None}),
                      ("models", {k: None for k in ("GramWallet", "GramTx", "GramWithdrawal", "GameSave", "Meta",
                                                    "Referral", "RefEarn", "StarPayment")})):
    try:
        __import__(_name)
    except Exception:
        _stub(_name, **_attrs)
import gram  # noqa: E402

GAME = (ROOT / "game.html").read_text(encoding="utf-8")


class FakeSession:
    def __init__(self, ref):
        self.ref = ref

    async def execute(self, q):
        r = mock.MagicMock()
        r.scalar.return_value = self.ref
        return r


class Pid(unittest.TestCase):
    def setUp(self):
        gram._done.clear()
        self.w = types.SimpleNamespace(balance=5 * gram.NANO, spent=gram.NANO)
        q = mock.MagicMock()
        q.where.return_value = q
        self.p = [mock.patch.object(gram, "select", return_value=q), mock.patch.object(gram, "GramTx", mock.MagicMock())]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def run_(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def test_pid_format(self):
        self.assertTrue(gram.PID_RE.match("abc123XYZ9"))
        for bad in ("", "short", "a" * 25, "abc_123456", "abc:12345"):
            self.assertFalse(gram.PID_RE.match(bad), bad)

    def test_ref_holds_pack_and_pid(self):
        self.assertEqual(gram._shop_ref(7, "p_std", "abcdefgh12"), "shop:7:p_std:abcdefgh12")
        self.assertEqual(gram._shop_ref(7, "p_std", "").split(":")[:3], ["shop", "7", "p_std"])   # без номера — как раньше

    def test_not_done(self):
        self.assertIsNone(self.run_(gram._already(FakeSession(None), self.w, 7, "", "abcdefgh12")))
        self.assertIsNone(self.run_(gram._already(FakeSession("x"), self.w, 7, "", "")))     # без номера не ищем

    def test_done_remembered_with_items(self):
        gram._remember_done(7, "abcdefgh12", {"ok": True, "pack": "rn_war", "balance": 3.0, "spent": 2.0, "items": [{"id": "r_war", "n": 1, "reg": True}]})
        r = self.run_(gram._already(FakeSession(None), self.w, 7, "", "abcdefgh12"))
        self.assertTrue(r["dup"])
        self.assertEqual(r["items"][0]["id"], "r_war")

    def test_done_after_restart_by_journal(self):
        r = self.run_(gram._already(FakeSession("shop:7:p_std:abcdefgh12"), self.w, 7, "", "abcdefgh12"))
        self.assertEqual((r["ok"], r["dup"], r["pack"], r["items"]), (True, True, "p_std", []))

    def test_old_answers_forgotten(self):
        gram._done[(7, "old")] = (0, {"ok": True})
        gram._remember_done(8, "new1234567", {"ok": True})
        self.assertNotIn((7, "old"), gram._done)


class Client(unittest.TestCase):
    def test_purchase_has_number_and_check(self):
        a = GAME.index("async function gramBuyPack(pk){")
        body = GAME[a:GAME.index("\n}\n", a)]
        self.assertIn("S.shopPending = {pack:pk.id, pid, ts:Date.now()}; save();", body)   # до запроса
        self.assertIn('{pack:pk.id, expect:packPrice(pk), pid}', body)
        self.assertIn("if(shopLost(r)) r = await shopAsk(pid);", body)
        self.assertIn('"/api/gram/shopcheck"', GAME)
        self.assertIn("if(S.shopPending) setTimeout(shopPendingCheck, 0);", GAME)

    def test_http_status_kept(self):
        self.assertIn("return {ok:false, error:t, status:r.status};", GAME)


if __name__ == "__main__":
    unittest.main()
