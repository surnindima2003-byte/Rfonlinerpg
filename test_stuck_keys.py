"""Клавиши движения не «залипают»: при потере фокуса и при переходе между локациями нажатия сбрасываются.
Раньше на компьютере после телепорта робот мог сам ехать вверх или вниз: keyup не доходил, W/S оставались нажатыми.
Запуск: python -m unittest test_stuck_keys
"""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class StuckKeys(unittest.TestCase):
    def test_release_clears_all_keys(self):
        m = re.search(r"function releaseKeys\(\)\{([^}]*)\}", HTML)
        self.assertIsNotNone(m)
        self.assertIn("for(const k in keys) keys[k] = false", m.group(1))
        self.assertIn("firing = false", m.group(1))

    def test_focus_loss_releases(self):
        self.assertIn('window.addEventListener("blur", releaseKeys)', HTML)
        self.assertIn('window.addEventListener("pagehide", releaseKeys)', HTML)
        self.assertRegex(HTML, r'visibilitychange", \(\) => \{ if\(document\.hidden\) releaseKeys\(\); \}')

    def test_travel_releases_before_and_after_fade(self):
        body = HTML[HTML.index("function travel(key){"):HTML.index("const travelRaw = travel;")]
        self.assertEqual(body.count("releaseKeys()"), 2)
        self.assertLess(body.index("releaseKeys()"), body.index("setTimeout("))


if __name__ == "__main__":
    unittest.main()
