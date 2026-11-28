"""Обучение новичка: у каждой фразы наставника есть перевод, награды склоняются правильно.

Раньше текст шага «Вернись в ангар» поменяли, а перевод остался у старой фразы — на всех языках, кроме русского,
шаг показывался по-русски. Запуск: python -m unittest test_tutorial
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


def tut_block():
    a = GAME.index("// Обучение можно пропустить")
    return GAME[a:GAME.index("// =====", a)]


def i18n_keys():
    keys = set()
    for m in re.finditer(r'"((?:[^"\\\n]|\\.)*)":\s*\[', GAME):
        keys.add(m.group(1))
    return keys


class Texts(unittest.TestCase):
    def test_every_step_text_translated(self):
        keys = i18n_keys()
        blk = tut_block()
        texts = re.findall(r'text:"([^"]+)"', blk) + re.findall(r'btn:"([^"]+)"', blk)
        self.assertGreater(len(texts), 20)
        missing = [t for t in texts if t not in keys]
        self.assertEqual(missing, [])

    def test_final_tip_matches_new_guilds(self):
        self.assertNotIn('T("Вступи в гильдию: общий чат, казна и бонус к опыту")', GAME)
        self.assertIn('T("Вступи в гильдию: общий чат, казна и бонусы уровня гильдии")', GAME)


@unittest.skipUnless(shutil.which("node"), "нужен node")
class Plural(unittest.TestCase):
    def test_kits(self):
        a = GAME.index("const tutKits"); b = GAME.index("\n", a)
        js = GAME[a:b] + "\nconsole.log(JSON.stringify([1, 2, 3, 5, 11, 12, 21, 22, 25].map(tutKits)));"
        out = json.loads(subprocess.run([shutil.which("node"), "-e", js], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out, ["ремкомплект", "ремкомплекта", "ремкомплекта", "ремкомплектов", "ремкомплектов",
                               "ремкомплектов", "ремкомплект", "ремкомплекта", "ремкомплектов"])


if __name__ == "__main__":
    unittest.main()
