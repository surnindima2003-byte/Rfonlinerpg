"""HD-вещи (образцы одобрены владельцем 15.12.2026): у каждой вещи — объёмная модель, поколения и грейды различаются,
оружие из сумки в руке робота, вещи на земле и рамки грейда в ячейках. Проверка через node без браузера."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
NODE = shutil.which("node")

FAMS = ["hammer", "blades", "rifle", "staff", "phaseblades", "glaive", "emitter", "sensor", "armor", "module", "core", "legs"]
OTHER = {"use": ["kit_s", "kit_l"], "mat": ["wire", "plate", "chip"], "pot": ["pot_hp", "pot_atk", "pot_xp"], "ench": ["sph_cu", "sph_ti"],
         "shard": ["sh_plasma", "sh_ion", "sh_solar", "sh_void", "sh_magma", "sh_cryo", "sh_toxin", "sh_blood"],
         "gem": ["gm_emer", "gm_ruby", "gm_abys", "gm_jade", "gm_luck"],
         "rune": ["r_atk", "r_def", "r_hp", "r_crit", "r_spd", "r_aspd", "r_cpow", "r_regen", "r_war", "r_bastion", "r_storm", "r_fortune"],
         "bp": ["bp_guard", "bp_medic"], "book": ["bk_shock", "bk_aegis", "bp_swift", "bp_looter"],
         "artifact": ["a_reactor", "a_lens", "a_servo", "a_plate", "a_crown", "a_eye", "a_heart", "a_relic"], "tp": ["tp_stone"]}


def lib():
    a = GAME.index("// ===================== РОБОТЫ HD: 3D-КАРКАС =====================")
    b = GAME.index("\n// ---- HD-роботы в игре ----", a)
    return GAME[a:b]


def spec_fn():
    a = GAME.index("const HD_BOOK = [")
    b = GAME.index("\nconst HDI_PX = ", a)
    return GAME[a:b]


@unittest.skipUnless(NODE, "нужен node")
class ItemsHD(unittest.TestCase):
    def run_js(self, body):
        js = lib() + "\n" + body
        out = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout)

    def test_every_item_has_a_model(self):
        ids = {f"g_{f}_{t}": "gear" for f in FAMS for t in range(1, 11)}
        ids.update({f"u_{c}_{s}": "gear" for c in ("guard", "medic") for s in ("head", "armor", "module", "core", "legs")})
        for typ, lst in OTHER.items():
            ids.update({i: typ for i in lst})
        r = self.run_js(f"""
          const ITEMS = {{}}; for(const [id, type] of Object.entries({json.dumps(ids)})) ITEMS[id] = {{type}};
          const CLASSES = {{guard:{{color:"#5FD4E8"}}, medic:{{color:"#6CDB5A"}}}}, ARTS = {{a_crown:{{col:"#F2C14B"}}}};
          {spec_fn()}
          const bad = [], finite = F => F.length > 0 && F.every(f => f.pts.every(q => isFinite(q[0]) && isFinite(q[1])));
          for(const id of Object.keys(ITEMS)) for(const g of (ITEMS[id].type === "gear" ? [0, 1, 2, 3] : [0])){{
            const sp = itemSpec(id, g); if(!sp){{ bad.push(id + ":нет описания"); continue; }}
            const B = MECH3D.itemBones(sp), F = MECH3D.project(MECH3D.itemParts(sp), B.B, B.yaw || 0);
            if(!finite(F)) bad.push(id + ":" + g);
          }}
          console.log(JSON.stringify({{bad, n:Object.keys(ITEMS).length}}));""")
        self.assertEqual(r["bad"], [])
        self.assertGreater(r["n"], 170)

    def test_tiers_and_grades_differ(self):
        r = self.run_js("""
          const sig = sp => { const ps = MECH3D.itemParts(sp); return ps.length + ":" + ps.map(p => p.col + p.mat).join(","); };
          const out = {};
          for(const fam of ["hammer", "rifle", "armor", "legs"]){
            const t = new Set([1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(tier => sig({fam, tier, grade:0})));
            const g = new Set([0, 1, 2, 3].map(grade => sig({fam, tier:6, grade})));
            out[fam] = [t.size, g.size];
          }
          console.log(JSON.stringify(out));""")
        for fam, (tiers, grades) in r.items():
            self.assertEqual(tiers, 10, fam)
            self.assertEqual(grades, 4, fam)

    def test_weapon_in_hand(self):
        r = self.run_js("""
          const P = {lt:"#A3AEBA", dk:"#56616D", pM:"#C07A4E", pD:"#80502E", pL:"#D89A6E", trim:"#F2A93B", glow:"#E08A4E",
            eye:"#E08A4E", core:"#E08A4E", wpn:"#E08A4E", arm:"#E8C0A0", legs:"#444E58"};
          const out = {};
          const W = {guard:"hammer", reaper:"blades", sniper:"rifle", techno:"staff", ghost:"phaseblades", glyph:"glaive", medic:"emitter"};
          for(const [cls, fam] of Object.entries(W)){
            const base = MECH3D.model(cls, P, "b"), held = MECH3D.model(cls, P, "h" + fam, 0, {wpn:{fam, tier:7, grade:2}});
            const n = (m, b) => m.parts.filter(p => p.bone === b).length;
            const F = MECH3D.project(held.parts, MECH3D.bones(held.cls, MECH3D.pose(held.cls, "attack", .5)), 1);
            out[cls] = {wR:[n(base, "wR"), n(held, "wR")], wL:[n(base, "wL"), n(held, "wL")],
              ok:F.every(f => f.pts.every(q => isFinite(q[0]) && isFinite(q[1]))),
              same:JSON.stringify(base.parts.filter(p => p.bone === "wR").map(p => p.col)) === JSON.stringify(held.parts.filter(p => p.bone === "wR").map(p => p.col))};
          }
          console.log(JSON.stringify(out));""")
        for cls, v in r.items():
            self.assertTrue(v["ok"], cls)
            self.assertGreater(v["wR"][1], 0, cls)
            self.assertFalse(v["same"], cls)                  # в руке — модель вещи, а не встроенное оружие
        self.assertEqual(r["guard"]["wL"][0], r["guard"]["wL"][1])          # щит Стража остаётся
        self.assertGreater(r["ghost"]["wL"][1], 0)                         # парные клинки — в обе руки

    def test_wiring(self):
        self.assertIn("const hd = itemIconHD(id, g);", GAME)
        self.assertIn("if(ic){ drawDropHD(d, ic); continue; }", GAME)
        self.assertIn('+ "|" + (o.wid || "") + (o.off ? "|off" : ""); }', GAME)   # оружие — в ключе кэша кадров; погасшие огни (гибель) — свой кадр
        self.assertIn("wpn:hdWpn({...o, cls})", GAME)
        self.assertEqual(len(re.findall(r'wid:S\.eq\.weapon \? S\.eq\.weapon\.id : ""', GAME)), 3)   # + падение своего робота (19.12.2026)
        self.assertIn('wid:o.wpn || ""', GAME)
        self.assertIn('data-g="${x.g || 0}" style="--gc:', GAME)
        self.assertIn('.cell[data-g="3"]::after', GAME)
        self.assertIn("@media (prefers-reduced-motion:reduce){.cell[data-g=\"3\"]::after", GAME)
        self.assertIn("if(!hd && T === \"rune\") return runeIcon(id);", GAME)          # пиксельный значок — запасной путь


if __name__ == "__main__":
    unittest.main()
