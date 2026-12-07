"""Логи: INFO — в stdout, WARNING и выше — в stderr (Railway считает stderr ошибками).
Запуск: python -m unittest test_logsetup
"""
import io
import logging
import unittest
from pathlib import Path

import logsetup

ROOT = Path(__file__).resolve().parent


class LogSplit(unittest.TestCase):
    def setUp(self):
        self.root = logging.getLogger()
        self.saved = (list(self.root.handlers), self.root.level)
        self.out, self.err = io.StringIO(), io.StringIO()
        logsetup.setup(out=self.out, err=self.err)

    def tearDown(self):
        for h in list(self.root.handlers):
            self.root.removeHandler(h)
        for h in self.saved[0]:
            self.root.addHandler(h)
        self.root.setLevel(self.saved[1])

    def test_info_goes_to_stdout(self):
        logging.getLogger("web").info("Игра доступна")
        self.assertEqual(self.out.getvalue(), "INFO:web:Игра доступна\n")
        self.assertEqual(self.err.getvalue(), "")

    def test_warning_and_error_go_to_stderr(self):
        logging.getLogger("db").warning("медленно")
        logging.getLogger("web").error("упало")
        self.assertEqual(self.out.getvalue(), "")
        self.assertEqual(self.err.getvalue(), "WARNING:db:медленно\nERROR:web:упало\n")

    def test_debug_hidden_at_info(self):
        logging.getLogger("x").debug("шум")
        self.assertEqual(self.out.getvalue() + self.err.getvalue(), "")

    def test_main_uses_it(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("logsetup.setup()", src)
        self.assertNotIn("logging.basicConfig", src)


if __name__ == "__main__":
    unittest.main()
