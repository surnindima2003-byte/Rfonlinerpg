"""Попытки «Страха», «Сотрудничества», Кровавой башни и минуты Элитной зоны переживают перезапуск сервера.

Раньше они жили только в памяти: каждое обновление игры на Railway давало всем новые попытки на сегодня.

Запуск: python -m unittest test_eventdays
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
for name in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    try:
        __import__(name)
    except Exception:
        sys.modules[name] = mock.MagicMock()

import coop        # noqa: E402
import elite       # noqa: E402
import eventdays   # noqa: E402
import fear        # noqa: E402
import tower       # noqa: E402

WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")


def wipe():
    fear._used.clear(); fear._inside.clear(); elite._used.clear(); coop._used.clear(); coop._runs.clear(); coop._out.clear()
    tower.st.update(phase="idle", reg=set(), used=set(), day=tower._today(), dead=set())


class Restart(unittest.TestCase):
    def setUp(self):
        wipe()

    def tearDown(self):
        wipe()

    def test_counters_survive(self):
        now = time.time()
        fear.enter(1, 20, now=now); fear.left(1); fear.enter(1, 20, now=now + 200)        # обе попытки «Страха»
        elite._used[2] = [elite._today(), 3000.0]
        coop._used[3] = coop._today()
        tower.st["used"].add(4)
        saved = eventdays.dump(now=now + 200)
        wipe()                                                                             # перезапуск
        self.assertTrue(eventdays.restore(saved, now=now + 260))
        self.assertEqual(fear.enter(1, 20, now=now + 400), (False, "«Страх»: попытки на сегодня закончились"))
        self.assertEqual(elite.used(2), 3000.0)
        self.assertEqual(coop.left(3), 0)
        self.assertIn(4, tower.st["used"])

    def test_fear_run_continues_after_restart(self):
        now = time.time()
        fear.enter(5, 20, now=now)                         # первая попытка, игрок в подземелье
        saved = eventdays.dump(now=now + 10)
        wipe()
        eventdays.restore(saved, now=now + 40)
        self.assertEqual(fear.enter(5, 20, now=now + 45), (True, ""))   # вернулся в свой забег
        self.assertEqual(fear.used(5), 1)                                 # новая попытка не потрачена

    def test_runs_cut_by_restart_give_attempt_back(self):
        loc = coop.start(9, [10, 11], now=time.time())
        self.assertEqual(coop.left(10), 0)
        coop._runs[loc]["phase"] = "fight"
        tower.st.update(phase="run", reg={12}); tower.st["used"].add(12)
        saved = eventdays.dump()
        wipe()
        eventdays.restore(saved)
        self.assertEqual((coop.left(10), coop.left(11)), (1, 1))         # забег пропал вместе с перезапуском
        self.assertNotIn(12, tower.st["used"])

    def test_old_or_broken_data_ignored(self):
        old = json.dumps({"day": "2000-01-01", "fear": {"1": 2}})
        self.assertFalse(eventdays.restore(old))
        self.assertFalse(eventdays.restore("{не json"))
        self.assertFalse(eventdays.restore(json.dumps({"day": fear._today(), "fear": {"x": "y"}})))
        self.assertEqual(fear.used(1), 0)

    def test_wired_into_server(self):
        self.assertIn("await load_event_days()", WEB)
        self.assertEqual(WEB.count("await save_event_days()"), 2)      # раз в минуту и при остановке


if __name__ == "__main__":
    unittest.main()
