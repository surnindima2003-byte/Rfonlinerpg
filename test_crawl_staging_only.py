"""Обход интерфейса и «игра ботом в браузере» с данными сервера — только на staging, никогда на боевом.

tools/ui_crawl.py (режим с адресом) и tools/play_probe.py отказываются работать с адресом railway.app без «staging»,
а initData подписывают токеном из CRAWL_BOT_TOKEN (на боевом сервере его нет — там настоящий токен бота).
Запуск: python -m unittest test_crawl_staging_only
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CRAWL = (ROOT / "tools" / "ui_crawl.py").read_text(encoding="utf-8")
PLAY = (ROOT / "tools" / "play_probe.py").read_text(encoding="utf-8")


class StagingOnly(unittest.TestCase):
    def test_guards_present(self):
        self.assertIn('if LIVE and "railway.app" in SRC and "staging" not in SRC:', CRAWL)
        self.assertIn('if "railway.app" in URL and "staging" not in URL:', PLAY)
        self.assertIn('if "railway.app" in URL and "staging" not in URL:', (ROOT / "tools" / "duo_probe.py").read_text(encoding="utf-8"))
        self.assertIn('os.environ["CRAWL_BOT_TOKEN"]', CRAWL)

    def test_play_refuses_production(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "play_probe.py"), "https://rfonlinerpg-production.up.railway.app/"],
                           capture_output=True, text=True, timeout=60, env={**os.environ, "CRAWL_BOT_TOKEN": "x"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Только staging", r.stderr)

    def test_local_mode_unchanged(self):
        self.assertIn('pg.route("**/api/**", lambda r: r.fulfill(status=503, body="{}"))', CRAWL)


if __name__ == "__main__":
    unittest.main()
