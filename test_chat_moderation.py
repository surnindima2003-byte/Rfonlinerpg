"""Чат: жалобы модераторам и личные сообщения — на настоящем коде webserver.py, без aiohttp и базы.

Раньше текст и ник в жалобе присылал сам жалобщик, и сервер их не сверял: можно было «пожаловаться» на сообщение,
которого игрок не писал, и подставить его под мут. Теперь жалоба указывает номер сообщения мирового чата, и
модераторы видят текст из истории сервера. Запуск: python -m unittest test_chat_moderation
"""
import asyncio
import unittest
from pathlib import Path

from test_guild_chat import load, player


class Reports(unittest.TestCase):
    def setUp(self):
        mod = dict(player(9, ""), mod=True)
        self.ns, self.c, self.sent_uid, _ = load([player(1, ""), player(2, ""), player(3, ""), mod])
        self.ns["reports"].clear(); self.ns["report_t"].clear()

    def say(self, uid, text):
        asyncio.run(self.ns["handle_chat"]({"t": "chat", "ch": "world", "text": text}, self.c[uid].info))
        return self.ns["chat_history"][-1]

    def report(self, who, **d):
        asyncio.run(self.ns["handle_report"]({"t": "report", "reason": "insult", **d}, self.c[who].info))
        return self.ns["reports"][-1] if self.ns["reports"] else None

    def test_text_taken_from_server_history(self):
        m = self.say(2, "всем привет")
        r = self.report(3, uid=2, nick="p2", text="я взломаю ваши аккаунты", mid=m["id"])
        self.assertEqual((r["text"], r["nick"], r["uid"], r["ok"]), ("всем привет", "p2", 2, True))

    def test_target_comes_from_message(self):
        m = self.say(2, "реклама канала")
        r = self.report(3, uid=1, nick="p1", text="реклама канала", mid=m["id"])
        self.assertEqual(r["uid"], 2)                     # жалоба на автора сообщения, а не на того, кого указали

    def test_unknown_message_marked_unverified(self):
        r = self.report(3, uid=2, nick="p2", text="такого не было", mid="2-123")
        self.assertFalse(r["ok"])
        r2 = self.ns["report_view"](r)
        self.assertIn("ok", r2)                           # модератор видит, что текст сервер не подтвердил

    def test_cannot_report_own_message(self):
        m = self.say(3, "моё сообщение")
        self.assertIsNone(self.report(3, uid=2, nick="p2", text="x", mid=m["id"]))


class DirectMessages(unittest.TestCase):
    def setUp(self):
        self.ns, self.c, self.sent_uid, _ = load([player(1, ""), player(2, "")])

    def dm(self, uid, to_uid, to="", text="привет"):
        asyncio.run(self.ns["handle_chat"]({"t": "chat", "ch": "dm", "text": text, "to": to, "to_uid": to_uid}, self.c[uid].info))

    def test_recipient_nick_is_real(self):
        self.dm(1, 2, to="admin")
        got = [p["m"] for u, p in self.sent_uid if u == 2 and isinstance(p, dict) and p.get("t") == "chat"]
        self.assertEqual(got[-1]["to"], "p2")             # раньше в «кому» стоял ник, присланный отправителем

    def test_offline_recipient(self):
        self.dm(1, 77, to="p77")
        texts = [p.get("text") for u, p in self.sent_uid if u == 1 and isinstance(p, dict) and p.get("t") == "pinfo"]
        self.assertIn("Игрок не в сети: сообщение не доставлено", texts)
        self.assertFalse([1 for u, p in self.sent_uid if u == 77])


    def test_offline_recipient_by_nick(self):
        # нынешний телефон адресует личные сообщения по нику
        self.dm(1, 0, to="nobody")
        texts = [p.get("text") for u, p in self.sent_uid if u == 1 and isinstance(p, dict) and p.get("t") == "pinfo"]
        self.assertIn("Игрок не в сети: сообщение не доставлено", texts)
        self.dm(1, 0, to="p2", text="ты тут?")
        self.assertEqual(self.c[2].got[-1]["m"]["text"], "ты тут?")


class Client(unittest.TestCase):
    def test_report_sends_message_id_and_mods_see_unverified(self):
        game = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")
        self.assertTrue('rb.dataset.rid = String(m.id || "")' in game)
        self.assertTrue('mid:mid || ""' in game)
        self.assertTrue("r.ok === false ?" in game)


if __name__ == "__main__":
    unittest.main()
