"""Автоматическое упрощение графики на слабых телефонах (game.html → GFX, gfxWatch).

Раньше: в режиме «30 FPS» каждый кадр (~33 мс) считался «медленным» (порог 24 мс), и игра без нужды понижала
разрешение; проверка ждала 180 кадров — при 11 FPS это 16 с на ступень, почти минута до 1×, и так после каждого
запуска (выученное не запоминалось). Код игры выполняется в node с заглушками. Запуск: python -m unittest test_perf
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def block():
    a = GAME.index("const GFX_KEY")
    gfx = GAME[a:GAME.index("})();\n", a) + 6]
    c = GAME.index("function gfxWatch(")
    return gfx + GAME[c:GAME.index("\n}\n", c) + 3]


PRE = """
const navigator = globalThis.__nav || {};
let running = true, paused = false, dpr = 2, resized = 0;
const S = {settings:{}}; const document = {hidden:false};
const store = {}; const localStorage = {getItem:k => k in store ? store[k] : null, setItem:(k, v) => { store[k] = String(v); }};
function resize(){ resized++; dpr = Math.min(2, GFX.cap); }
"""


def run(script, store=None, nav=None):
    pre = (f"globalThis.__nav = {json.dumps(nav)};\n" if nav else "") + PRE + (f"Object.assign(store, {json.dumps(store)});\n" if store else "")
    js = pre + block() + "\n" + script
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


def frames(ms, seconds):
    return f"for(let t = 0; t < {seconds * 1000}; t += {ms}) gfxWatch({ms});"


@unittest.skipUnless(NODE, "нужен node")
class GfxWatch(unittest.TestCase):
    def test_30fps_mode_is_not_slow(self):
        r = run("S.settings.fps60 = false;" + frames(33, 20) + "console.log(JSON.stringify({fx:GFX.fx, cap:GFX.cap}));")
        self.assertEqual(r, {"fx": True, "cap": 2})

    def test_fast_phone_untouched(self):
        r = run(frames(16, 20) + "console.log(JSON.stringify({fx:GFX.fx, cap:GFX.cap}));")
        self.assertEqual(r, {"fx": True, "cap": 2})

    def test_slow_phone_steps_down_in_seconds(self):
        # 11 FPS: каждые ~3 с — ступень: пятна света, 1,5×, 1×
        r = run(frames(90, 3.2) + "const a = [GFX.fx, GFX.cap];" + frames(90, 3.2) + "const b = GFX.cap;" + frames(90, 3.2)
                + "console.log(JSON.stringify({a, b, c:GFX.cap, dpr}));")
        self.assertEqual(r, {"a": [False, 2], "b": 1.5, "c": 1, "dpr": 1})

    def test_hiccup_does_not_reset(self):
        # редкий длинный кадр (сборка мусора) не обнуляет накопленное
        r = run("for(let t = 0; t < 3200; t += 90){ gfxWatch(90); if(t % 900 === 0) gfxWatch(400); }"
                "console.log(JSON.stringify({fx:GFX.fx}));")
        self.assertEqual(r, {"fx": False})

    def test_learned_level_remembered(self):
        r = run(frames(90, 10) + "console.log(JSON.stringify(JSON.parse(store.mw_gfx)));")
        self.assertEqual((r["cap"], r["fx"]), (1, False))
        st = {"mw_gfx": json.dumps({"cap": 1, "fx": False, "t": r["t"]})}
        r2 = run("console.log(JSON.stringify({cap:GFX.cap, fx:GFX.fx}));", store=st)
        self.assertEqual(r2, {"cap": 1, "fx": False})                   # следующий запуск — сразу на выученном уровне

    def test_old_memory_expires(self):
        st = {"mw_gfx": json.dumps({"cap": 1, "fx": False, "t": 0})}
        r = run("console.log(JSON.stringify({cap:GFX.cap, fx:GFX.fx}));", store=st)
        self.assertEqual(r, {"cap": 2, "fx": True})                     # через неделю — снова пробуем лучшее качество


    def test_low_memory_phone_starts_simpler(self):
        r = run("console.log(JSON.stringify({cap:GFX.cap, fx:GFX.fx}));", nav={"deviceMemory": 2})
        self.assertEqual(r, {"cap": 1.5, "fx": False})                 # 2 ГБ памяти и меньше — сразу проще
        r = run("console.log(JSON.stringify({cap:GFX.cap, fx:GFX.fx}));", nav={"deviceMemory": 4})
        self.assertEqual(r, {"cap": 2, "fx": True})
        st = {"mw_gfx": json.dumps({"cap": 1, "fx": False, "t": 10**15})}
        r = run("console.log(JSON.stringify({cap:GFX.cap}));", store=st, nav={"deviceMemory": 1})
        self.assertEqual(r, {"cap": 1})                                  # выученное важнее догадки


if __name__ == "__main__":
    unittest.main()
