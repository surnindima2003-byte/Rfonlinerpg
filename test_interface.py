"""Интерфейс: игра всегда в тёмной теме — как внутри Telegram, так и в браузере.

Раньше вне Telegram включалась светлая тема, а окна торговца, склада и Кузнеца оставались тёмными — вперемешку.
Встроенные страницы «Гайд» и «Обновления» тоже тёмные. Запуск: python -m unittest test_interface
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class Theme(unittest.TestCase):
    def test_game_is_dark_everywhere(self):
        game = (ROOT / "game.html").read_text(encoding="utf-8")
        self.assertIn('<html lang="ru" data-theme="dark">', game)
        self.assertIn('document.documentElement.dataset.theme = "dark";', game)      # внутри Telegram — тоже

    def test_embedded_pages_dark(self):
        self.assertIn("color-scheme:dark", (ROOT / "patches.html").read_text(encoding="utf-8"))
        self.assertIn("--bg:#080b10", (ROOT / "guide.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
