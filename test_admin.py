"""Админ-панель: игрока можно найти по @нику или по id (у многих игроков нет ника в Telegram — раньше им нельзя
было ничего выдать или сменить позывной); решение по выводу GRAM пишется в журнал сервера с ником админа.

Запуск: python -m unittest test_admin
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
GRAM = (ROOT / "gram.py").read_text(encoding="utf-8")
GAME = (ROOT / "game.html").read_text(encoding="utf-8")


def load():
    a = WEB.index("def admin_target(")
    ns = {"re": re}
    exec(WEB[a:WEB.index("\n\n\n", a)], ns)
    return ns["admin_target"]


class Target(unittest.TestCase):
    def test_parse(self):
        t = load()
        self.assertEqual(t(""), ("me", None))
        self.assertEqual(t(" me "), ("me", None))
        self.assertEqual(t("@Some_User"), ("user", "some_user"))
        self.assertEqual(t("123456789"), ("id", 123456789))
        self.assertEqual(t("id:987654321"), ("id", 987654321))
        self.assertEqual(t("id 55554444"), ("id", 55554444))
        self.assertEqual(t("12"), ("user", "12"))                     # слишком короткое для id Telegram

    def test_used_everywhere(self):
        self.assertEqual(WEB.count("await admin_find(s, "), 2)       # выдача и смена позывного
        self.assertIn("admin_find(s, ", GRAM)                         # тестовое начисление GRAM
        self.assertNotIn("func.lower(GameSave.username) == target", WEB + GRAM)

    def test_ui_hint(self):
        self.assertIn("Кому: @ник, id игрока или «me» для себя", GAME)
        self.assertIn('(window.NET_ADMIN || window.NET_MOD ? " · id " + o.id : "")', GAME)   # id видно в рамке цели


class Confirm(unittest.TestCase):
    def test_no_plain_confirm_in_telegram(self):
        self.assertNotIn('if(!confirm("Удалить все записи об ошибках', GAME)
        self.assertIn("TG.showConfirm(T(text)", GAME)


class Audit(unittest.TestCase):
    def test_withdraw_decision_logged(self):
        d = GRAM[GRAM.index('if op == "decide":'):GRAM.index('if op == "credit":')]
        self.assertIn('log.warning("Вывод GRAM: заявка %s', d)
        self.assertIn('user["username"]', d)


if __name__ == "__main__":
    unittest.main()
