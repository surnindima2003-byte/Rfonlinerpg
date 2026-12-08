"""Крупный интерфейс на больших мониторах (UIZ в game.html).
Раньше на 2K/4K кнопки, окна и мир оставались размером как на 1080p. Запуск: python -m unittest test_big_screen
"""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")
HEAD = HTML[:HTML.index("<body>")]


class BigScreen(unittest.TestCase):
    def test_css_scale(self):
        self.assertIn(":root{--uiz:1}", HEAD)
        self.assertRegex(HEAD, r"html\.uiz body\{transform:scale\(var\(--uiz\)\);transform-origin:0 0;"
                               r"width:calc\(100% / var\(--uiz\)\);height:calc\(100% / var\(--uiz\)\)\}")

    def test_no_raw_viewport_units(self):
        # 70vw внутри растянутой страницы стал бы 70% × масштаб — шире экрана
        raw = re.findall(r"(?<![\w.(-])\d+(?:\.\d+)?v[wh]\b(?! / var\(--uiz\))", HEAD)
        self.assertEqual(raw, [])

    def test_js_sees_logical_pixels(self):
        for s in ("Element.prototype.getBoundingClientRect = function()", '"clientX", "clientY", "pageX", "pageY"',
                  'Object.defineProperty(window, "innerWidth"', 'Object.defineProperty(window, "innerHeight"',
                  'Object.defineProperty(window, "devicePixelRatio"'):
            self.assertIn(s, HTML)

    def test_only_desktop_and_big(self):
        fn = HTML[HTML.index("st.calc = () => {"):HTML.index("return st;\n})();")]
        self.assertIn('root.classList.contains("wide")', fn)              # только компьютер
        self.assertIn("z < 1.2 ? 1", fn)                                     # 1080p и чуть больше — как раньше
        self.assertIn("S.settings.bigUi === false", fn)                      # можно выключить настройкой
        self.assertIn("UIZ.calc();", HTML[HTML.index('classList.add("wide")'):][:200])

    def test_defined_before_use(self):
        self.assertLess(HTML.index("const UIZ = (function(){"), HTML.index("function resize(){"))


if __name__ == "__main__":
    unittest.main()
