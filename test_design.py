"""Дизайн без наложений (16.12.2026): прозрачное окно обучения, подписи над головой не налезают друг на друга,
уведомления не висят поверх чужой вкладки, вкладки на широком экране — колонкой по центру.

Проверка по живой странице — tools/ui_overlap.py (Playwright); здесь — то, что можно проверить без браузера.
Запуск: python -m unittest test_design
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
CSS = GAME[:GAME.index("</style>")]


class Static(unittest.TestCase):
    def test_tutorial_glass(self):
        block = CSS[CSS.index("16.12.2026: прозрачное окно обучения"):]
        self.assertRegex(block, r"\.tutcard\{[^}]*backdrop-filter:blur")
        self.assertRegex(block, r"\.tm-card\{[^}]*backdrop-filter:blur")
        m = re.search(r"\.tutcard\{background:linear-gradient\(180deg,rgba\([\d,]+,(\.\d+)\),rgba\([\d,]+,(\.\d+)\)", block)
        self.assertTrue(m and float(m.group(1)) <= 0.7 and float(m.group(2)) <= 0.7, "карточка обучения непрозрачна")
        self.assertIn(".tutcard.g .tc-tx p{display:block;-webkit-line-clamp:unset", block)   # текст шага целиком
        self.assertIn("top:var(--tutBanner,26%)", block)                                       # баннер главы под карточкой
        self.assertIn('document.body.style.setProperty("--tutBanner"', GAME)

    def test_toast_not_over_other_tab(self):
        i = GAME.index("function showTab(name){")
        self.assertIn('t.classList.remove("show")', GAME[i:i + 600])
        self.assertIn("t._at = performance.now()", GAME)
        self.assertIn("body.tm-open .toast{z-index:67;top:14px", CSS)

    def test_wide_tabs_centered(self):
        self.assertRegex(CSS, r"@media \(min-width:900px\)\{\s*\.prof,\.qs\{padding-left:max\(12px,calc\(\(100% - 980px\)/2\)\)")

    def test_labels_deferred_and_npc_depth(self):
        self.assertIn("LBL.defer = true; try{ for(const n of npcs) drawNpc(n, t); } finally { LBL.defer = false; }", GAME)
        self.assertIn("LBL.flush();", GAME)
        self.assertIn("LBL.front.push(body)", GAME)
        self.assertIn("const onIt = p && Math.abs(p.x - n.x) < 70", GAME)                  # подпись портала под кольцом


@unittest.skipUnless(shutil.which("node"), "нет node")
class Labels(unittest.TestCase):
    def test_fit_lifts_over_taken(self):
        i = GAME.index("const LBL = {b:[]")
        j = GAME.index("function label(text, x, y, color){", i)
        js = GAME[i:j] + r'''
LBL.add(80, 80, 40, 20);                       // занято: x 80..120, y 80..100
const out = {free:LBL.fit(30, 60, 20, 10), lifted:LBL.fit(100, 95, 30, 12), stack:null};
LBL.add(100 - 15, out.lifted - 12, 30, 12);
out.stack = LBL.fit(100, 95, 30, 12);
process.stdout.write(JSON.stringify(out));
'''
        r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60, check=True).stdout)
        self.assertEqual(r["free"], 60)                # ничего не мешает — на месте
        self.assertEqual(r["lifted"], 78)              # над занятым (верх 80 − 2)
        self.assertLess(r["stack"], r["lifted"] - 11)  # третья — ещё выше


if __name__ == "__main__":
    unittest.main()
