"""Масштаб страницы на телефоне: щипок и двойное касание не должны увеличивать игру.
Запуск: python -m unittest test_mobile_zoom
"""
import re
import unittest
from pathlib import Path

import bootpage

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class MobileZoom(unittest.TestCase):
    def test_viewport_forbids_zoom(self):
        vp = re.search(r'<meta name="viewport" content="([^"]+)"', HTML).group(1)
        for part in ("maximum-scale=1", "user-scalable=no", "viewport-fit=cover"):
            self.assertIn(part, vp)

    def test_root_blocks_pinch_and_double_tap(self):
        self.assertRegex(HTML, r"html\{[^}]*touch-action:pan-x pan-y")

    def test_ios_gestures_and_reset(self):
        for s in ('addEventListener("gesturestart"', 'addEventListener("gesturechange"',
                  "visualViewport", 'vv.addEventListener("resize", unzoom)'):
            self.assertIn(s, HTML)

    def test_same_meta_in_reset_and_page(self):
        vp = re.search(r'<meta name="viewport" content="([^"]+)"', HTML).group(1)
        self.assertIn(f'const VP = "{vp}"', HTML)

    def test_loader_keeps_first_page(self):
        shell, parts = bootpage.build(HTML)
        self.assertIn("user-scalable=no", shell)
        self.assertTrue(any("gesturestart" in p for p in parts.values()))


if __name__ == "__main__":
    unittest.main()
