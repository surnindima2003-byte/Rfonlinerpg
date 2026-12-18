"""Боссы (решение владельца 19.12.2026): у главарей подземелий своя броня, гибель босса — как «на колени» у робота.

Главарь — не просто крупный монстр: у каждого вида свой облик (BOSS_KIT). Босс при гибели оседает: ноги подламываются,
корпус ложится на землю, огни гаснут, корпус дымит, луч уносит обломки (раньше — взрыв и исчезновение).
Игрокам — падение на спину (DEATH.STYLE = "fall").

Запуск: python -m unittest test_boss_death
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")
KINDS = ["scrap_crawler", "rogue_drone", "sentry_bot", "war_walker", "rust_lord", "twin_colossus"]


def fn_src(start):
    a = GAME.index(start)
    return GAME[a:GAME.index("\n}\n", a) + 3]


def mech3d_src():
    a = GAME.index("const MECH3D = (() => {")
    return GAME[a:GAME.index("\n})();", a) + 6]


@unittest.skipUnless(shutil.which("node"), "нет node")
class Models(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        js = mech3d_src() + """
const out = {}, ext = (m, B) => { let lo = 1e9, hi = -1e9;
  for(const pt of m.parts){ const M = B[pt.bone]; if(!M) continue; for(const f of pt.faces) for(const v of f){ const y = M[4]*v[0] + M[5]*v[1] + M[6]*v[2] + M[7]; lo = Math.min(lo, y); hi = Math.max(hi, y); } }
  return {lo, hi}; };
for(const k of %s){
  const plain = MECH3D.mobModel(k, "#E0694A"), boss = MECH3D.mobModel(k, "#E0694A", 0, {boss:true}), off = MECH3D.mobModel(k, "#E0694A", 0, {boss:true, off:true});
  out[k] = {plain:plain.parts.length, boss:boss.parts.length, offRim:off.rim, idle:ext(boss, MECH3D.mobBones(boss.kind, "idle", .2)),
    mid:ext(boss, MECH3D.mobBones(boss.kind, "die", .5)), end:ext(boss, MECH3D.mobBones(boss.kind, "die", 1))};
}
const P = new Proxy({}, {get:() => "#8899AA"});
for(const k of ["viceroy", "warden"]){ const m = MECH3D.model(k, P, "t-" + k);
  out[k] = {s:MECH3D.K[k].s, idle:ext(m, MECH3D.bones(k, MECH3D.pose(k, "idle", .2))), end:ext(m, MECH3D.bones(k, MECH3D.pose(k, "die_kneel", 1)))}; }
console.log(JSON.stringify(out));
""" % json.dumps(KINDS)
        cls.r = json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, check=True).stdout)

    def test_dungeon_bosses_have_armor(self):
        for k in ("scrap_crawler", "rogue_drone", "sentry_bot", "war_walker"):
            self.assertGreater(self.r[k]["boss"], self.r[k]["plain"] + 5, k)          # своя броня, а не просто крупнее
        for k in ("rust_lord", "twin_colossus"):
            self.assertEqual(self.r[k]["boss"], self.r[k]["plain"])                   # у особых боссов набора нет — своя модель

    def test_lights_go_out(self):
        for k in KINDS:
            self.assertEqual(self.r[k]["offRim"], "#2B3036", k)

    def test_collapse_onto_ground(self):
        for k in KINDS:
            v = self.r[k]
            self.assertLess(v["end"]["hi"], v["idle"]["hi"] - (1.5 if k == "scrap_crawler" else 8), k)   # осел (краулер и так низкий)
            self.assertGreater(v["end"]["lo"], min(v["idle"]["lo"], 0) - 4.5, k)       # лежит на земле, а не под ней
            self.assertLess(v["end"]["lo"], 6, k)                                      # и не висит в воздухе (дрон, Ржавый Лорд)

    def test_humanoid_bosses_kneel(self):
        for k in ("viceroy", "warden"):
            v = self.r[k]
            self.assertLess(v["end"]["hi"], v["idle"]["hi"] - 6*v["s"], k)
            self.assertGreater(v["end"]["lo"], -4.6*v["s"], k)


class Wiring(unittest.TestCase):
    def test_players_fall_on_back(self):
        self.assertIn('const DEATH = {list:[], STYLE:"fall"', GAME)                   # решение владельца: вариант 1

    def test_mob_bosses_collapse_no_explosion(self):
        fd = fn_src("function fxMobDeath(e){")
        a, b = fd.index("if(k.boss && typeof bossDieStart"), fd.index("    return;\n  }")
        self.assertLess(a, b)
        self.assertLess(b, fd.index("fxExplode("))                                   # у босса — без взрыва и без «трупа»
        self.assertIn('bossDieStart({kind:"viceroy"', fd)
        self.assertIn('mob:"twin_colossus"', fd)
        self.assertIn("mob:k.base || e.type, acc:k.color || \"#E0694A\", boss:true", fd)

    def test_world_and_tower_bosses(self):
        self.assertIn('bossDieStart({kind:"mob", mob:"rust_lord"', GAME)
        self.assertIn("(+d.loot > 0 || +d.hp <= 0)", GAME)                             # убит, а не закончилось время
        self.assertIn('bossDieStart({kind:"warden"', GAME)
        self.assertIn("TW._live = !!live;", GAME)
        self.assertIn("TW._live = false;", GAME)                                       # уход из башни не «убивает» босса

    def test_drawn_and_cleared(self):
        self.assertIn('if(typeof drawBossDeaths === "function") drawBossDeaths(t, drawDt);', GAME)
        self.assertLess(GAME.index("drawBossDeaths(t, drawDt)"), GAME.index("drawOthers(t, drawDt);"))
        self.assertIn("travel = function(){ BOSSDIE.list.length = 0;", GAME)

    def test_timeline(self):
        self.assertIn("const BOSSDIE = {list:[], MOTION:1.5, IMPACT:0.95, OFF:1.15, BEAM:2.3, END:3.1};", GAME)

    def test_boss_sprites_keyed(self):
        self.assertIn('const bk = k.boss ? "|B" : "";', GAME)                          # главарь и рядовой — разные кадры
        self.assertIn("{boss:!!k.boss}", GAME)


if __name__ == "__main__":
    unittest.main()
