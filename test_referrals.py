"""Рефералы: к пригласившему привязывается только новичок (раньше — любой активный игрок через ссылку второго аккаунта).

Запуск: python -m unittest test_referrals
База не нужна: запросы подменяются по порядку.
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


class Res:
    def __init__(self, v):
        self.v = v

    def scalar_one_or_none(self):
        return self.v


class Sess:
    """Ответы по порядку запросов bind_referral: своя привязка, сохранение, кошелёк, привязка пригласившего, его сохранение."""
    def __init__(self, answers):
        self.answers, self.added = list(answers), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, q):
        return Res(self.answers.pop(0))

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        pass


def bind(save, wallet_spent=None, inviter_save=True, uid=10, inviter=20):
    sess = Sess([None, save, wallet_spent, None, object() if inviter_save else None])
    q = mock.MagicMock()
    q.where.return_value = q
    with mock.patch.object(gram, "SessionLocal", lambda: sess), mock.patch.object(gram, "select", return_value=q), \
            mock.patch.object(gram, "GameSave", mock.MagicMock()), mock.patch.object(gram, "GramWallet", mock.MagicMock()), \
            mock.patch.object(gram, "Referral", mock.MagicMock(side_effect=lambda **kw: kw)):
        return asyncio.run(gram.bind_referral(uid, inviter)), sess.added


class Bind(unittest.TestCase):
    def test_new_player_without_save(self):
        ok, added = bind(None)
        self.assertTrue(ok)
        self.assertEqual(added[0]["inviter_id"], 20)

    def test_low_level_new_player(self):
        self.assertTrue(bind(types.SimpleNamespace(data="{}", lvl=3, updated=gram.time.time()))[0])

    def test_active_old_player_refused(self):
        """Раньше: заходил меньше часа назад — привязывался на любом уровне."""
        self.assertFalse(bind(types.SimpleNamespace(data="{}", lvl=25, updated=gram.time.time() - 60))[0])

    def test_buyer_refused(self):
        self.assertFalse(bind(None, wallet_spent=5 * gram.NANO)[0])     # уже покупал в магазине
        self.assertTrue(bind(None, wallet_spent=0)[0])                  # кошелёк есть, покупок нет — новичок

    def test_self_refused(self):
        self.assertFalse(asyncio.run(gram.bind_referral(10, 10)))


if __name__ == "__main__":
    unittest.main()
