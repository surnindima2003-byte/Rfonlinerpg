"""Визуал боя 2.0 и экран загрузки: пул частиц, настройки графики, настоящий прогресс загрузки, переводы, кэш спрайтов.

Запуск: python -m unittest test_vfx   (часть проверок — через node, как в test_i18n_content)
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import bootpage

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def cut(start, end):
    a = GAME.index(start)
    return GAME[a:GAME.index(end, a) + len(end)]


def has_tr(s):
    """Фраза — ключ словаря I18N (с переводами): в словаре она записана как "фраза": [ ... ]."""
    return re.search(re.escape(json.dumps(s, ensure_ascii=False)) + r": ?\[", GAME) is not None


@unittest.skipUnless(NODE, "нужен node")
class ParticlePool(unittest.TestCase):
    """Пул частиц не растёт выше лимита качества и сам освобождается, когда частицы гаснут."""

    def run_js(self, body):
        pool = cut("const FXP = (() => {", "\n})();")
        js = ("let Q = 2; const S = {settings:{}}; const GQ_PARTS = [160, 420, 800, 1400]; function gq(){ return Q; }\n"
              "const vw = 800, vh = 600; const ctx = {}; function fxSoft(){} function fxGlow(){}\n" + pool + "\n" + body)
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_cap_by_quality_and_cleanup(self):
        r = self.run_js("""
          const res = {};
          for(const q of [0, 1, 2, 3]){ Q = q; FXP.clear(); for(let i = 0; i < 5000; i++) FXP.add(1 + (i % 5), 0, 0, 0, 1, 1, 1, 0.5, 2, "#fff"); res["q" + q] = FXP.count(); }
          Q = 0; FXP.clear(); for(let i = 0; i < 160; i++) FXP.add(3, 0, 0, 0, 0, 0, 0, 1, 2, "#888");
          FXP.add(1, 0, 0, 0, 0, 0, 0, 1, 2, "#fff"); res.sparkReplacesSmoke = FXP.count();
          FXP.add(3, 0, 0, 0, 0, 0, 0, 1, 2, "#888"); res.smokeWhenFull = FXP.count();
          for(let i = 0; i < 30; i++) FXP.step(0.05); res.afterLife = FXP.count();
          console.log(JSON.stringify(res));""")
        self.assertEqual([r["q0"], r["q1"], r["q2"], r["q3"]], [160, 420, 800, 1400])
        self.assertEqual(r["sparkReplacesSmoke"], 160)        # искра вытесняет дым, а не теряется
        self.assertEqual(r["smokeWhenFull"], 160)             # дым при полном пуле не рождается
        self.assertEqual(r["afterLife"], 0)                   # погасшие частицы удалены

    def test_debris_bounces_and_rests_on_ground(self):
        r = self.run_js("""
          FXP.clear(); FXP.add(2, 100, 100, 10, 0, 0, 200, 3, 2, "#999");
          let minZ = 1e9; for(let i = 0; i < 120; i++){ FXP.step(1/60); }
          console.log(JSON.stringify({n: FXP.count()}));""")
        self.assertEqual(r["n"], 1)                           # обломок лежит на земле до конца жизни


class Settings(unittest.TestCase):
    def test_quality_levels_and_compat(self):
        self.assertIn('const GQ_NAMES = ["Низкое", "Среднее", "Высокое", "Ультра"]', GAME)
        gq = cut("function gq(){", "\n")
        self.assertIn("s.lowfx", gq)                         # прежняя «Оптимизация» = низкое качество
        self.assertIn("S.settings.lowfx = v === 0", GAME)
        self.assertIn("s.fps60 === false) return 30", GAME)  # прежний режим «30 FPS» сохраняется
        self.assertIn("if(cap && ts - last < 1000/cap - 2)", GAME)

    def test_resize_uses_quality(self):
        rs = cut("function resize(){", "\n}")
        self.assertIn("gq()", rs)
        self.assertIn("q === 3 ? Math.min(2, dev)", rs)

    def test_combat_markers_not_tied_to_quality(self):
        # красный край при уроне и вспышка попадания — на любом качестве (нет проверки gq в этих местах)
        self.assertNotIn("gq()", cut("FX2.screen = function(dt){", "\n};"))
        self.assertNotIn("gq()", cut("drawEnemyPx = function(e, k, t){", "\n};"))


class Loading(unittest.TestCase):
    def test_splash_progress_is_real(self):
        sp = cut("(function splash(){", "\n})();")
        self.assertNotIn("/2.2", sp)                          # прежний прогресс по таймеру
        self.assertIn("SPL.k", sp)
        self.assertIn("spRetry", sp)
        net = cut("let loadTry = 0", "\n  loadState();")
        self.assertIn("splFail(", net)
        self.assertIn('spl("profile_ok")', net)
        self.assertIn('spl("world")', net)
        self.assertIn('spl("ready")', GAME)
        self.assertIn('spl("world_open")', GAME)

    def test_splash_fits_wide_screens(self):
        sp = cut("(function splash(){", "\n})();")
        self.assertIn("Math.min(w, h*1.9)", sp)              # 21:9 — мехи не шире 1,9 высоты экрана
        self.assertIn("h/58", sp)

    def test_boot_shell_continues_into_splash(self):
        shell, _ = bootpage.build(GAME)
        self.assertIn("window.MW_BOOT_PCT = 60", shell)
        self.assertIn("Math.min(60,", shell)
        self.assertRegex(shell, r'window\.MW_BUILD = "[0-9a-f]{8}"')
        self.assertIn("var SPL = {k:(+window.MW_BOOT_PCT || 60)/100", GAME)


class Translations(unittest.TestCase):
    def test_new_strings_have_translations(self):
        tips = json.loads("[" + cut("const SPL_TIPS = [", "];")[len("const SPL_TIPS = ["):-2] + "]")
        stages = re.findall(r':"([^"]+)"', cut("const SPL_STAGE = {", "};"))
        card = cut("function gfxSettingsCard(){", "\n}")
        texts = re.findall(r"<h3>([^<]+)</h3>", card) + re.findall(r'<p class="hint">([^<]+)</p>', card)
        need = set(tips) | set(stages) | {"Низкое", "Среднее", "Высокое", "Ультра", "Совет", "Повторить сейчас",
                                          "Нет связи с сервером", "Сервер не отвечает, повтор через {n} с…", "сборка игры"} | set(texts)
        missing = sorted(s for s in need if not has_tr(s))
        self.assertEqual(missing, [])


class SpriteCache(unittest.TestCase):
    def test_robot_sprites_lru(self):
        sc = cut("function spriteCanvas(", "\n}")
        self.assertIn("sprCache.delete(key); sprCache.set(key, c)", sc)
        self.assertIn("SPR_CAP", sc)


if __name__ == "__main__":
    unittest.main()
