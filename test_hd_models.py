"""HD-модели роботов, монстров и боссов (MECH3D в game.html): строятся, позы конечны, ракурсы различаются,
упрощённая модель (LOD) легче полной. Экипировка в HD: все крылья, плащи и дроны строятся на всех классах.
Проверка через node без браузера."""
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


def data(name):
    """Литерал const NAME = {...}; из game.html (крылья, плащи, дроны)."""
    a = GAME.index("const " + name + " = {")
    b = GAME.index("\n};", a) + 3
    return GAME[a:b]


@unittest.skipUnless(NODE, "нужен node")
class HDModels(unittest.TestCase):
    def run_js(self, body):
        js = lib() + "\n" + body
        out = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, timeout=60)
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


@unittest.skipUnless(NODE, "нужен node")
class HDGear(unittest.TestCase):
    def run_js(self, body):
        js = lib() + "\n" + data("WINGS") + "\n" + data("CLOAKS") + "\n" + data("DRONES") + "\n" + body
        out = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout)

    def test_wings_cloaks_on_every_class(self):
        r = self.run_js("""
          const P = {lt:"#A3AEBA", dk:"#56616D", pM:"#C07A4E", pD:"#80502E", pL:"#D89A6E", trim:"#F2A93B", glow:"#E08A4E", eye:"#E08A4E", core:"#E08A4E", wpn:"#E08A4E", arm:"#E8C0A0", legs:"#444E58"};
          const finite = F => F.every(f => f.pts.every(q => isFinite(q[0]) && isFinite(q[1])) && isFinite(f.depth));
          const WI = Object.keys(WINGS), CI = Object.keys(CLOAKS), res = {ok:true, more:true, both:true, moves:true, n:0};
          for(const cls of ["guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"]){
            const bare = MECH3D.model(cls, P, "bare");
            for(let i = 0; i < 8; i++){
              const wid = WI[i], cid = CI[i], acc = {wing:WINGS[wid], cloak:CLOAKS[cid]};
              const m = MECH3D.model(cls, P, "g|" + wid + "|" + cid, i % 2, acc);
              if(m.parts.length <= bare.parts.length) res.more = false;
              for(const an of ["idle", "walk", "attack"]){
                const cl = MECH3D.cloth(acc.cloak, cid, cls, an, .3, i % 2);
                const F = MECH3D.project(m.parts.concat(cl), MECH3D.bones(cls, MECH3D.pose(cls, an, .3)), i*0.8);
                res.ok = res.ok && finite(F) && F.length > 60; res.n++;
                // ткань двусторонняя: лицо и подкладка — разные цвета
                if(new Set(cl.filter(q => q.mat === "cloth").map(q => q.col)).size < 2) res.both = false;
              }
              const a = JSON.stringify(MECH3D.cloth(acc.cloak, cid, cls, "walk", 0)[0].faces), b = JSON.stringify(MECH3D.cloth(acc.cloak, cid, cls, "walk", .5)[0].faces);
              if(a === b) res.moves = false;                                    // плащ развевается по кадрам
            }
          }
          console.log(JSON.stringify(res));""")
        self.assertTrue(r["ok"])
        self.assertTrue(r["more"])                                             # крылья и застёжка добавлены в модель
        self.assertTrue(r["both"])
        self.assertTrue(r["moves"])
        self.assertEqual(r["n"], 7*8*3)

    def test_wings_flap_and_drones_spin(self):
        r = self.run_js("""
          const res = {};
          const W = WINGS.wg_phoenix, m = MECH3D.wingModel(W, "wg_phoenix");
          const a = MECH3D.project(m.parts, MECH3D.wingBonesAlone(0), 1.5), b = MECH3D.project(m.parts, MECH3D.wingBonesAlone(0.3), 1.5);
          res.flap = JSON.stringify(a.map(f => f.pts)) !== JSON.stringify(b.map(f => f.pts));
          const B1 = MECH3D.bones("guard", MECH3D.pose("guard", "walk", 0.25)), B2 = MECH3D.bones("guard", MECH3D.pose("guard", "walk", 0.75));
          res.walkFlap = JSON.stringify(B1.wingR) !== JSON.stringify(B2.wingR);
          res.drones = {};
          for(const id of Object.keys(DRONES)){
            const d = MECH3D.droneModel(DRONES[id], id), F0 = MECH3D.project(d.parts, MECH3D.droneBones(0), .5), F1 = MECH3D.project(d.parts, MECH3D.droneBones(.5), .5);
            res.drones[id] = {n:F0.length, spin:JSON.stringify(F0.map(f => f.pts)) !== JSON.stringify(F1.map(f => f.pts)),
              ok:F0.every(f => f.pts.every(q => isFinite(q[0]) && isFinite(q[1])))};
          }
          console.log(JSON.stringify(res));""")
        self.assertTrue(r["flap"])
        self.assertTrue(r["walkFlap"])                                         # на ходу крылья машут
        self.assertEqual(len(r["drones"]), 8)
        for id_, d in r["drones"].items():
            with self.subTest(drone=id_):
                self.assertTrue(d["ok"])
                self.assertTrue(d["spin"])                                     # винты крутятся
                self.assertGreater(d["n"], 30)


class Integration(unittest.TestCase):
    def has(self, text):
        self.assertTrue(text in GAME, text)                                    # без вывода всего game.html при ошибке

    def test_hd_draw_paths(self):
        self.has("function drawMech(g, x, y, o){\n  const cls = o.cls && CLASSES[o.cls]")
        self.has("function drawMechPx(g, x, y, o){")                           # запасной прежний спрайт
        self.has("now0 > HD.until + HD.ms*0.6")                                # окно времени: сначала первые кадры новых пилотов
        self.has("MECH3D.mobModel(kind, acc, hdLod(dev), {boss:!!k.boss})")                 # главарь — со своей бронёй (19.12.2026)
        for fn in ("drawRustLord", "drawCrimsonWarden", "drawTwinColossus", "drawIronViceroy"):
            self.assertEqual(GAME.count("function " + fn + "("), 1, fn)
            self.assertFalse(("function " + fn + "Flat(") in GAME, fn)

    def test_gear_is_hd(self):
        # крылья и плащ — в ключе кадра и в модели; прежняя обёртка drawMech убрана, пиксельные — только запасной путь
        self.has('(hdWing(o) ? o.wing : "") + "|" + (hdCloak(o) ? o.cloak : "")')
        self.has('MECH3D.cloth(Ck, o.cloak, m.cls, anim.startsWith("die_") ? "idle" : anim, ph, lod)')       # гибель: плащ — как в покое (19.12.2026)
        self.assertFalse("_drawWingsHD" in GAME)
        self.has("if(!away){ if(w) drawWings(g, x, y, big); if(c) drawCloak(g, x, y, big); }")
        # дрон и значки — HD
        self.has("function hdDroneSprite(id, f, dir, dev){")
        self.assertFalse("function droneSprite(" in GAME)
        for fn in ("hdWingIconURL(id)", "hdCloakIconURL(id)", "hdDroneIconURL(id)"):
            self.assertGreaterEqual(GAME.count(fn), 2, fn)                     # значок и заливка ячейки

    def test_name_above_taller_robot(self):
        self.has("MECH_LIFT = Math.round((1.5 - MECH_PS)*34) - 18")


if __name__ == "__main__":
    unittest.main()
