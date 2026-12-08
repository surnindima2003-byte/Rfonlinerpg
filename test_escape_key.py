"""Esc на компьютере закрывает самое верхнее окно (как кнопка «Назад» Telegram). Раньше закрывал только новости.
Запуск: python -m unittest test_escape_key
"""
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


class EscapeKey(unittest.TestCase):
    def handler(self):
        a = HTML.index('if(e.key !== "Escape" || e.defaultPrevented) return;')
        return HTML[a:HTML.index("});", a)]

    def test_order(self):
        h = self.handler()
        steps = ["t.blur()", "closeLayoutEditor(false)", "closeSheet()", '$("gmList").hidden = true',
                 '$("emoPanel").hidden = true', "closeChat()", "clearTarget()", 'showTab("game")']
        pos = [h.index(s) for s in steps]
        self.assertEqual(pos, sorted(pos))

    def test_respects_locked_sheet_and_typing(self):
        h = self.handler()
        self.assertIn("if(!window.sheetLock) closeSheet()", h)
        self.assertIn('t.closest("#chatPanel")', h)          # Esc в поле чата закрывает чат

    def test_news_still_first(self):
        # окно новостей ловит Esc раньше (capture) и не пускает дальше
        self.assertIn('window.addEventListener("keydown", e => { if($("newsOv").hidden) return; if(e.key === "Escape") closeNews(); e.stopPropagation(); }, true);', HTML)


if __name__ == "__main__":
    unittest.main()
