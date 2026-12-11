"""HD-модели роботов, монстров и боссов (MECH3D в game.html): строятся, позы конечны, ракурсы различаются,
упрощённая модель (LOD) легче полной. Проверка через node без браузера."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def lib():
    a = GAME.index("// ===================== РОБОТЫ HD: 3D-КАРКАС =====================")
    b = GAME.index("\n// ---- HD-роботы в игре ----", a)
    return GAME[a:b]


@unittest.skipUnless(NODE, "нужен node")
class HDModels(unittest.TestCase):
    def run_js(self, body):
        js = lib() + "\n" + body
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout)

    def test_all_models_build_and_pose(self):
        r = self.run_js("""
          const P = {lt:"#A3AEBA", dk:"#56616D", pM:"#C07A4E", pD:"#80502E", pL:"#D89A6E", trim:"#F2A93B", glow:"#E08A4E",
            eye:"#E08A4E", core:"#E08A4E", wpn:"#E08A4E", arm:"#E8C0A0", legs:"#444E58"};
          const res = {};
          const finite = F => F.every(f => f.pts.every(q => isFinite(q[0]) && isFinite(q[1])) && isFinite(f.depth));
          for(const cls of ["guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic", "viceroy", "warden"]){
            const m = MECH3D.model(cls, P, "t"), lo = MECH3D.model(cls, P, "t", 1);
            const row = {};
            for(const an of ["idle", "walk", "attack"]) for(const ph of [0, .3, .6, .9]){
              const F = MECH3D.project(m.parts, MECH3D.bones(m.cls, MECH3D.pose(m.cls, an, ph)), ph*6);
              row.min = Math.min(row.min ?? 1e9, F.length); row.ok = (row.ok ?? true) && finite(F); }
            const n = q => MECH3D.project(q.parts, MECH3D.bones(q.cls, MECH3D.pose(q.cls, "idle", 0)), 1).length;
            row.full = n(m); row.lod = n(lo);
            const a = MECH3D.project(m.parts, MECH3D.bones(m.cls, MECH3D.pose(m.cls, "idle", 0)), 0), b = MECH3D.project(m.parts, MECH3D.bones(m.cls, MECH3D.pose(m.cls, "idle", 0)), Math.PI/2);
            row.turns = JSON.stringify(a[0].pts) !== JSON.stringify(b[0].pts);
            res[cls] = row; }
          for(const kind of ["scrap_crawler", "rogue_drone", "sentry_bot", "war_walker", "rust_lord", "twin_colossus"]){
            const m = MECH3D.mobModel(kind, "#E0694A"), row = {};
            for(const an of ["idle", "walk", "attack"]) for(const ph of [0, .5]){
              const F = MECH3D.project(m.parts, MECH3D.mobBones(m.kind, an, ph), ph*4);
              row.min = Math.min(row.min ?? 1e9, F.length); row.ok = (row.ok ?? true) && finite(F); }
            res[kind] = row; }
          console.log(JSON.stringify(res));""")
        for name, row in r.items():
            with self.subTest(model=name):
                self.assertTrue(row["ok"], name)
                self.assertGreater(row["min"], 40, name)
                if "lod" in row:
                    self.assertLess(row["lod"], row["full"], name)       # упрощённая модель легче
                    self.assertTrue(row["turns"], name)                  # ракурс меняет картинку

    def test_tiny_faces_are_culled(self):
        r = self.run_js("""
          const P = {lt:"#A3AEBA", dk:"#56616D", pM:"#C07A4E", pD:"#80502E", pL:"#D89A6E", trim:"#F2A93B", glow:"#E08A4E", eye:"#E08A4E", core:"#E08A4E", wpn:"#E08A4E", arm:"#E8C0A0", legs:"#444E58"};
          const m = MECH3D.model("guard", P, "t"), B = MECH3D.bones("guard", MECH3D.pose("guard", "idle", 0));
          console.log(JSON.stringify({all: MECH3D.project(m.parts, B, 1).length, culled: MECH3D.project(m.parts, B, 1, 0.25).length}));""")
        self.assertLess(r["culled"], r["all"])


class Integration(unittest.TestCase):
    def has(self, text):
        self.assertTrue(text in GAME, text)                                    # без вывода всего game.html при ошибке

    def test_hd_draw_paths(self):
        self.has("function drawMech(g, x, y, o){\n  const cls = o.cls && CLASSES[o.cls]")
        self.has("function drawMechPx(g, x, y, o){")                           # запасной прежний спрайт
        self.has("now0 > HD.until + HD.ms*0.6")                                # окно времени: сначала первые кадры новых пилотов
        self.has("MECH3D.mobModel(kind, acc, hdLod(dev))")
        for fn in ("drawRustLord", "drawCrimsonWarden", "drawTwinColossus", "drawIronViceroy"):
            self.assertEqual(GAME.count("function " + fn + "("), 1, fn)
            self.assertFalse(("function " + fn + "Flat(") in GAME, fn)

    def test_name_above_taller_robot(self):
        self.has("MECH_LIFT = Math.round((1.5 - MECH_PS)*34) - 18")


if __name__ == "__main__":
    unittest.main()
