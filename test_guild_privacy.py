"""Чужие гильдии: не участник видит только открытые поля, без участников, заявок, журнала и казны.
Решение владельца от 09.12. Запуск: python -m unittest test_guild_privacy
"""
import asyncio
import re
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")
ns = {}
exec(SRC[SRC.index("GUILD_PUBLIC = ("):SRC.index("def doc_view(path, data):")], ns)

DOCS = {"guilds/g1": {"name": "Волки", "tag": "RW", "emblem": {"icon": "claw"}, "desc": "Активные", "open": False,
                      "minLvl": 5, "level": 3, "count": 2, "leader": "100", "leaderNick": "Вожак", "spent": 900, "created": 1},
        "guilds/g1/members/100": {"uid": "100", "role": "leader"},
        "guilds/g1/members/101": {"uid": "101", "role": "member"}}


async def fake_doc_get(s, path):
    d = DOCS.get(path)
    return (object() if d is not None else None), d


ns["doc_get"] = fake_doc_get


class Privacy(unittest.TestCase):
    def test_public_fields_only(self):
        v = ns["guild_public"](DOCS["guilds/g1"])
        self.assertEqual(set(v), {"name", "tag", "emblem", "desc", "open", "minLvl", "level", "count"})
        for hidden in ("leader", "leaderNick", "spent", "created"):
            self.assertNotIn(hidden, v)

    def test_membership(self):
        run = lambda uid: asyncio.run(ns["is_member"](None, "g1", uid))
        self.assertTrue(run("101"))
        self.assertFalse(run("555"))

    def api_db(self):
        return SRC[SRC.index("async def api_db"):SRC.index('if op in ("set", "update", "delete", "add"):')]

    def test_get_hides_sub_and_private_fields(self):
        fn = self.api_db()
        get = fn[fn.index('if op == "get":'):fn.index('if op == "list":')]
        self.assertIn('not (sub in ("members", "requests") and did == uid)', get)   # своя заявка и своя запись — видны
        self.assertIn("not await is_member(s, gid, uid)", get)
        self.assertIn('"exists": False, "data": None', get)
        self.assertIn("data = guild_public(data)", get)

    def test_list_hides_sub_and_private_fields(self):
        fn = self.api_db()
        lst = fn[fn.index('if op == "list":'):]
        self.assertIn('if col != "guilds" and not await is_member(s, col.split("/")[1], uid):', lst)
        self.assertIn('"docs": []', lst)
        self.assertIn("d_ = guild_public(d_)", lst)
        self.assertLess(lst.index("not await is_member"), lst.index("rows = (await s.execute"))   # чужое даже не читаем

    def test_writes_unchanged(self):
        self.assertIn("data = await check_write(s,", SRC)


if __name__ == "__main__":
    unittest.main()
