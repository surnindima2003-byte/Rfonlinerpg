"""Патч-ноут 29.11.2026 и раздел гайда «Вместе» говорят то же, что делает код.

Запуск: python -m unittest test_patch_notes
"""
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

for m in ("aiohttp", "sqlalchemy", "db", "models", "metrics", "db_atomic"):
    sys.modules.setdefault(m, MagicMock())

import guildlevels  # noqa: E402

ROOT = Path(__file__).resolve().parent
PATCHES = (ROOT / "patches.html").read_text(encoding="utf-8")
GUIDE = (ROOT / "guide.html").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
RU = {"guard": "Страж", "reaper": "Жнец", "sniper": "Снайпер", "techno": "Техномант", "ghost": "Призрак", "glyph": "Глифоносец", "medic": "Ремонтник"}


def num(v):
    return f"{v:g}".replace(".", ",")


def section(pid):
    a = PATCHES.index(f'id="{pid}"')
    return PATCHES[a:PATCHES.index("</section>", a)]


class Patch1129(unittest.TestCase):
    def setUp(self):
        self.p = section("p-1129")

    def test_is_listed(self):
        # 17.12.2026 сверху встали декабрьские патчи (test_patch_1217.py); этот остаётся в списке и в оглавлении
        ids = re.findall(r'<section\b[^>]*\bdata-patch="([^"]+)"', re.sub(r"<!--.*?-->", "", PATCHES, flags=re.S))
        self.assertIn("2026-11-29", ids)
        self.assertLess(ids.index("2026-12-10"), ids.index("2026-11-29"))
        self.assertIn('<li><a href="#p-1129"><time datetime="2026-11-29">29 ноября 2026</time><span>Гильдии, баланс PvP и бот</span></a></li>', PATCHES)

    def test_guild_numbers(self):
        self.assertIn(f"до {guildlevels.SLOTS} пилотов", self.p)
        self.assertIn(f"на {guildlevels.LEVEL_MAX} уровне +{num(round(guildlevels.bonus(30)['atk'] * 100, 1))}%", self.p)
        for lo, hi, step in guildlevels.STEPS:
            self.assertIn(f"<tr><td>{lo}–{hi}</td><td>+{num(step * 100)}%</td>", self.p)
        self.assertIn(f"{guildlevels.up_cost(1):,}".replace(",", "&nbsp;"), self.p)
        self.assertIn(f"{guildlevels.up_cost(29):,}".replace(",", "&nbsp;"), self.p)

    def test_pvp_multipliers(self):
        k = {c: float(v) for c, v in re.findall(r'"(\w+)": ([\d.]+)', re.search(r"PVP_HIT_K = \{([^}]*)\}", WEB).group(1))}
        for cls, name in RU.items():
            self.assertRegex(self.p, rf"<tr><td>{name}</td><td>×[\d,]+ → ×{num(k[cls])}</td>")

    def test_schedule(self):
        self.assertIn("пн, ср, пт, вс в 20:00 МСК", self.p)
        self.assertIn("каждый день в 20:30 МСК", self.p)

    def test_auto_scheme_kept_in_its_patch(self):
        self.assertIn('class="wmap wa-plan"', section("p-1018-6"))


class GuideTogether(unittest.TestCase):
    def test_section(self):
        a = GUIDE.index('id="together"')
        sec = GUIDE[a:GUIDE.index("</section>", a)]
        self.assertIn('<a href="#together">Вместе</a>', GUIDE)
        self.assertIn("пн, ср, пт, вс в 20:00 МСК", sec)
        self.assertIn("каждый день в 20:30 МСК", sec)
        self.assertIn(f"До {guildlevels.SLOTS} пилотов", sec)
        self.assertIn(f"на {guildlevels.LEVEL_MAX} уровне +{num(round(guildlevels.bonus(30)['atk'] * 100, 1))}%", sec)
        self.assertIn("за 30 минут", sec)


if __name__ == "__main__":
    unittest.main()
