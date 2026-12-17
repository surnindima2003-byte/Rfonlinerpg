"""Патчи 10–17 декабря 2026 во вкладке «Обновления» говорят то же, что делает код.

Цифры Лута 2.0, маркета и нижних цен берутся из items.py и webserver.py: поменяли код — тест напомнит поправить
патч-ноут. И то, что владелец решил не показывать игрокам (возраст аккаунта для золота), в патч-ноут не попадает.
Запуск: python -m unittest test_patch_1217
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATCHES = (ROOT / "patches.html").read_text(encoding="utf-8")
ITEMS = (ROOT / "items.py").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
CLEAN = re.sub(r"<!--.*?-->", "", PATCHES, flags=re.S)
DEC = ["2026-12-17", "2026-12-16-3", "2026-12-16-2", "2026-12-16", "2026-12-15", "2026-12-14", "2026-12-10"]


def section(pid):
    m = re.search(r'<section class="patch wrap" id="%s"[^>]*>(.*?)</section>' % re.escape(pid), PATCHES, re.S)
    return m.group(1)


def num(v):
    return f"{v:g}".replace(".", ",")


class Order(unittest.TestCase):
    def test_december_on_top_newest_first(self):
        ids = re.findall(r'<section\b[^>]*\bdata-patch="([^"]+)"', CLEAN)
        self.assertEqual(ids[:len(DEC)], DEC)
        self.assertIn("<h1>Новый вид игры</h1>", PATCHES)
        for pid in ("p-1217", "p-1216-3", "p-1216-2", "p-1216", "p-1215", "p-1214", "p-1210"):
            self.assertIn(f'<li><a href="#{pid}">', PATCHES)      # в оглавлении
            self.assertTrue(section(pid))


class Loot(unittest.TestCase):
    def test_table_matches_loot_bands(self):
        bands = re.search(r"LOOT_BANDS = \((.*?)\n\)", ITEMS, re.S).group(1)
        rows = re.findall(r"\((\d[\d_*\s]*), (\d+), \((\d+), (\d+), (\d+), (\d+)\)\)", bands)
        self.assertEqual(len(rows), 5)
        lo, p = 1, section("p-1215")
        for top, n, g, gr, b, gold in rows:
            top = eval(top.replace("_", ""))
            label = f"{lo}–{top}" if top < 10 ** 6 else f"{lo}+"
            self.assertIn(f"<tr><td>{label}</td><td>1 на {n}</td><td>{g} / {gr} / {b}%</td></tr>", p)
            self.assertEqual(gold, "0")                              # золото — отдельный бросок, не в таблице
            lo = top + 1

    def test_weak_mob_penalty(self):
        self.assertIn("GAP_FROM, GAP_CURVE = 6, (0.8, 0.5, 0.2)", ITEMS)
        self.assertIn("на 6, 7 и 8 уровней ниже&nbsp;— 80, 50 и 20% обычного шанса, на 9 и больше&nbsp;— вещи не падают", section("p-1215"))

    def test_loot_v2_is_switch(self):
        # патч-ноут обещает Лут 2.0: он за переключателем, на боевом сервере LOOT_V2=1 с 16.12.2026
        self.assertIn('LOOT_V2 = env_int("LOOT_V2", 0) == 1', ITEMS)


class Market(unittest.TestCase):
    def test_lots_level_and_floor_prices(self):
        lots = int(re.search(r"MARKET_MAX_LOTS = (\d+)", WEB).group(1))
        lvl = int(re.search(r"MARKET_GEAR_LVL = (\d+)", WEB).group(1))
        mins = [float(x) for x in re.search(r"GEAR_MIN_PRICE = \(([^)]*)\)", WEB).group(1).split(",")]
        self.assertIn(f"до {lots} лотов", section("p-1215"))
        self.assertIn(f"Снаряжение за GRAM продаётся с {lvl} уровня", section("p-1215"))
        self.assertEqual(mins[2], mins[3])
        self.assertIn(f"серое&nbsp;— {num(mins[0])} GRAM, зелёное&nbsp;— {num(mins[1])}, синее и золотое&nbsp;— {num(mins[2])}", section("p-1216"))


class Hidden(unittest.TestCase):
    def test_gold_age_rule_not_announced(self):
        # решение владельца 16.12.2026 (PR #32): запрет золота для молодых аккаунтов в игре не виден
        text = "".join(section(f"p-{x}") for x in ("1217", "1216-3", "1216-2", "1216", "1215", "1214", "1210"))
        for word in ("60 дней", "старше", "возраст", "first_seen", "синтез", "Синтез", "отчёт", "LOOT_V2"):
            self.assertNotIn(word, text, word)


if __name__ == "__main__":
    unittest.main()
