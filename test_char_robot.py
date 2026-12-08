"""Робот на экране «Персонаж» не растягивается вширь на компьютере.
Раньше .crobot{width:100%; max-height:260px}: на широком экране холст 360×440 рисовался 1726×250.
Запуск: python -m unittest test_char_robot
"""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class CharRobot(unittest.TestCase):
    def test_keeps_aspect(self):
        rule = re.search(r"\n\.crobot\{([^}]*)\}", HTML).group(1)
        self.assertIn("width:auto", rule)
        self.assertIn("height:auto", rule)
        self.assertIn("aspect-ratio:360/440", rule)
        self.assertNotRegex(rule, r"(^|;)width:100%")                    # max-width:100% — можно

    def test_canvas_size_matches_aspect(self):
        for m in re.finditer(r'id="charCv" width="(\d+)" height="(\d+)"', HTML):
            self.assertEqual((m.group(1), m.group(2)), ("360", "440"))

    def test_platform_sized_to_robot(self):
        self.assertIn("width:min(44%,96px)", re.search(r"\.cplat\{([^}]*)\}", HTML).group(1))


if __name__ == "__main__":
    unittest.main()
