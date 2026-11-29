"""Живой нагрузочный прогон — только на staging: сервер без бота включается лишь при ENV_NAME=staging,
а loadtest.py сначала спрашивает у сервера его окружение и против боевого отказывается работать.

Запуск: python -m unittest test_loadtest_guard
"""
import importlib
import importlib.abc
import importlib.machinery
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent
MOCK = ("aiohttp", "sqlalchemy", "db", "models", "db_atomic", "aiogram", "psycopg2")


class _Mocks(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in MOCK and name not in sys.modules:
            return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        m = MagicMock()
        m.__path__, m.__spec__ = [], spec
        return m

    def exec_module(self, module):
        pass


def disabled_on(env_name, disabled):
    os.environ["ENV_NAME"], os.environ["BOT_DISABLED"] = env_name, disabled
    finder = _Mocks()
    sys.meta_path.insert(0, finder)
    try:
        for m in ("config", "main"):
            sys.modules.pop(m, None)
        return importlib.import_module("main").bot_disabled()
    finally:
        sys.meta_path.remove(finder)
        os.environ.pop("ENV_NAME", None); os.environ.pop("BOT_DISABLED", None)
        sys.modules.pop("config", None)


class BotDisabled(unittest.TestCase):
    def test_only_on_staging(self):
        self.assertTrue(disabled_on("staging", "1"))
        self.assertFalse(disabled_on("production", "1"))     # на боевом — бот работает как обычно
        self.assertFalse(disabled_on("staging", ""))


class LoadtestRefusesProduction(unittest.TestCase):
    def test_checks_env_first(self):
        src = (ROOT / "loadtest.py").read_text(encoding="utf-8")
        main = src[src.index("async def main():"):src.index("async def only_staging(")]
        self.assertIn("if not await only_staging(base, args.bot_token):", main)
        self.assertLess(main.index("only_staging("), main.index("run_step("))     # проверка — до любой нагрузки
        guard = src[src.index("async def only_staging("):src.index("async def run_step(")]
        self.assertIn('if env != "staging":', guard)
        self.assertIn("return False", guard)


if __name__ == "__main__":
    unittest.main()
