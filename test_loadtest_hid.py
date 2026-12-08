"""Нагрузочный тест узнаёт удар PvP по номеру hid, а не по урону (урон повторяется — ложные «секунды» задержки).
Запуск: python -m unittest test_loadtest_hid
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LT = (ROOT / "loadtest.py").read_text(encoding="utf-8")
WS = (ROOT / "webserver.py").read_text(encoding="utf-8")


class Hid(unittest.TestCase):
    def test_hit_marked_and_matched_by_hid(self):
        self.assertIn('self.stats.mark(("pvp", hid))', LT)
        self.assertIn('"hid": hid}', LT)
        self.assertIn('self.stats.got("pvp_hit", ("pvp", d.get("hid")), record)', LT)
        self.assertNotRegex(LT, r'got\("pvp_hit", \("pvp", d\.get\("from"\)')

    def test_each_event_counted_once(self):
        self.assertIn("t = self.sent.pop(key, None)", LT)

    def test_server_forwards_hid(self):
        self.assertIn('hit["hid"] = str(d.get("hid"))[:24]', WS)
        uid_base = int(re.search(r"UID_BASE = ([\d_]+)", LT).group(1).replace("_", ""))
        self.assertLessEqual(len(f"{uid_base + 999}:{10**9}"), 24)       # номер влезает в 24 символа


if __name__ == "__main__":
    unittest.main()
