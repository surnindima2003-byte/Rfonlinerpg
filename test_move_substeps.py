"""Медленный кадр: логика игры догоняет настоящее время шагами по 0,05 с (до 0,2 с за кадр).

Раньше шаг одного кадра обрезался до 0,05 с, и при FPS ниже 20 робот, перезарядки и регенерация шли медленнее
настоящего времени (замер tools/fps_probe.py: при 9 FPS — 44 px/с вместо 105). Здесь настоящая функция loop()
из game.html исполняется в Node с заглушками. Запуск: python -m unittest test_move_substeps
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = (ROOT / "game.html").read_text(encoding="utf-8")


def loop_src():
    a = SRC.index("function loop(ts){")
    return SRC[a:SRC.index("\n}\n", a) + 2]


JS = r"""
let S = {settings:{}}, p = {}, running = true, vw = 100, last = 0, saveTimer = 0, drawDt = 0, DBG = {on:false};
const steps = [], CB = {fx:[]};
function update(dt){ steps.push(dt); }
function gfxWatch(){} function draw(){} function hud(){} function save(){}
function requestAnimationFrame(){}
%LOOP%
const out = {};
for (const ms of [16.7, 50, 80, 150, 400, -30]) {
  steps.length = 0; last = 1000; loop(1000 + ms);
  out[ms] = {n: steps.length, sum: +steps.reduce((a, b) => a + b, 0).toFixed(4), max: Math.max(0, ...steps)};
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "нет node")
class Substeps(unittest.TestCase):
    def run_js(self):
        r = subprocess.run(["node", "-e", JS.replace("%LOOP%", loop_src())], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_real_time_kept(self):
        out = self.run_js()
        self.assertEqual(out["16.7"]["n"], 1)
        self.assertAlmostEqual(out["16.7"]["sum"], 0.0167, places=4)
        self.assertEqual(out["50"]["n"], 1)
        self.assertAlmostEqual(out["80"]["sum"], 0.08, places=4)
        self.assertEqual(out["80"]["n"], 2)
        self.assertAlmostEqual(out["150"]["sum"], 0.15, places=4)
        for k in ("80", "150", "400"):
            self.assertLessEqual(out[k]["max"], 0.05 + 1e-9)          # шаг столкновений не растёт

    def test_catch_up_capped(self):
        out = self.run_js()
        self.assertAlmostEqual(out["400"]["sum"], 0.2, places=4)       # подвисание/фон — не больше 0,2 с
        self.assertEqual(out["400"]["n"], 4)
        self.assertEqual(out["-30"]["n"], 0)                           # метка кадра назад — без шагов


class DrawOnce(unittest.TestCase):
    def test_draw_called_once(self):
        self.assertEqual(len(re.findall(r"\bdraw\(ts/1000\)", loop_src())), 1)


if __name__ == "__main__":
    unittest.main()
