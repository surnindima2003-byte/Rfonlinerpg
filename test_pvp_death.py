"""Гибель робота и реакция на удар в PvP (19.12.2026).

Робот не исчезает со взрывом: отлетает от убийцы и падает (вид — DEATH.STYLE), огни гаснут, луч эвакуации забирает
обломки — за те же 2,2 с, что робот ждёт возврата в ангар. Робот вздрагивает и отшатывается от удара пилота.
Окно гибели: кто добил, чей урон по корпусу, ремонт, полоса до возврата. Игровой баланс не меняется.

Запуск: python -m unittest test_pvp_death
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


def fn_src(start):
    a = GAME.index(start)
    return GAME[a:GAME.index("\n}\n", a) + 3]


def mech3d_src():
    a = GAME.index("const MECH3D = (() => {")
    return GAME[a:GAME.index("\n})();", a) + 6]


@unittest.skipUnless(shutil.which("node"), "нет node")
class Poses(unittest.TestCase):
    """Позы считаются тем же 3D-модулем, что рисует роботов: лежит на земле, а не под ней и не в воздухе."""

    @classmethod
    def setUpClass(cls):
        js = mech3d_src() + """
const P = new Proxy({}, {get:() => "#8899AA"}), out = {};
for(const cls of ["guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"]){
  const m = MECH3D.model(cls, P, "t-" + cls);
  { const B = MECH3D.bones(m.cls, MECH3D.pose(cls, "idle", 0.25)); let hi = -1e9;
    for(const pt of m.parts) for(const f of pt.faces) for(const v of f){ const M = B[pt.bone]; hi = Math.max(hi, M[4]*v[0] + M[5]*v[1] + M[6]*v[2] + M[7]); }
    out[cls + "|stand"] = {hi}; }
  for(const st of ["fall", "kneel", "pod"]) for(const ph of [0, 0.35, 0.7, 1]){
    const pose = MECH3D.pose(cls, "die_" + st, ph), B = MECH3D.bones(m.cls, pose);
    let lo = 1e9, hi = -1e9, bad = 0;
    for(const pt of m.parts){ const M = B[pt.bone]; if(!M) continue; if(M.some(v => !isFinite(v))) bad++;
      if(pt.bone === "orbit" || pt.bone === "scarf") continue;                  // парящая сфера и шарф проходят сквозь землю
      for(const f of pt.faces) for(const v of f){ const y = M[4]*v[0] + M[5]*v[1] + M[6]*v[2] + M[7]; if(y < lo) lo = y; if(y > hi) hi = y; } }
    out[cls + "|" + st + "|" + ph] = {lo, hi, bad, lie:pose.lie, anim:pose.anim};
  }
  const h = MECH3D.pose(cls, "hit", 1/3), i = MECH3D.pose(cls, "idle", 0.25);
  out[cls + "|hit"] = {lean:h.torsoZ - i.torsoZ};
}
const pm = MECH3D.podModel(P, "t"), open = MECH3D.project(pm.parts, MECH3D.podBones(1), 0), shut = MECH3D.project(pm.parts, MECH3D.podBones(0), 0);
out.pod = {open:open.length, shut:shut.length};
console.log(JSON.stringify(out));
"""
        cls.r = json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, check=True).stdout)

    def test_standing_at_start(self):
        for k, v in self.r.items():
            if k.endswith("|0"):
                self.assertGreater(v["hi"], 30, k)                         # в начале ещё стоит во весь рост

    def test_fall_lies_on_back(self):
        for cls in ("guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"):
            v = self.r[f"{cls}|fall|1"]
            self.assertAlmostEqual(v["lie"], 3.14159 / 2, places=2)          # на спине
            self.assertLess(v["hi"], 22.5, cls)                              # лежит, а не стоит
            self.assertGreater(v["lo"], -4.6, cls)                           # не проваливается под землю

    def test_kneel_and_pod_on_ground(self):
        for cls in ("guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"):
            for st in ("kneel", "pod"):
                v = self.r[f"{cls}|{st}|1"]
                self.assertGreater(v["lo"], -4.6, (cls, st))
                self.assertLess(v["hi"], self.r[f"{cls}|stand"]["hi"] - (7 if st == "kneel" else 25), (cls, st))   # осел; сжался в комок

    def test_bones_finite(self):
        for k, v in self.r.items():
            if "bad" in v:
                self.assertEqual(v["bad"], 0, k)

    def test_hit_leans_back(self):
        for cls in ("guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"):
            self.assertGreater(self.r[f"{cls}|hit"]["lean"], 0.2, cls)

    def test_pod_closes(self):
        self.assertGreater(self.r["pod"]["open"], 20)
        self.assertGreater(self.r["pod"]["shut"], 20)


class Wiring(unittest.TestCase):
    def test_frames_in_hd_cache(self):
        self.assertIn("hit:3, die_fall:22, die_kneel:18, die_pod:16", GAME)
        self.assertIn('anim.startsWith("die_") ? fi/(HD.FR[anim] - 1) : fi/HD.FR[anim]', GAME)      # последняя поза — включительно
        self.assertIn('(o.off ? "|off" : "")', GAME)                                               # погасшие огни — свой кадр

    def test_no_explosion_robots_fall(self):
        self.assertNotIn('fxExplode(p.x, p.y - 14, "#FFB45A", "bot")', GAME)
        self.assertNotIn('fxExplode(o.rx, o.ry - 14, "#FFB45A", "bot")', GAME)
        self.assertIn("deathStart({x:p.x, y:p.y, cls:S.cls", GAME)
        self.assertIn("deathStart({x:o.rx, y:o.ry, cls:o.cls", GAME)
        self.assertIn("if(typeof drawDeaths === \"function\") drawDeaths(t, drawDt);", GAME)
        self.assertLess(GAME.index("drawDeaths(t, drawDt)"), GAME.index("drawOthers(t, drawDt);"))     # обломки под живыми

    def test_same_time_as_respawn(self):
        self.assertIn("p.deadT = 2.2;", GAME)
        self.assertIn('const DEATH = {list:[], STYLE:', GAME)
        self.assertIn("END:2.2", GAME)
        self.assertIn("const DEATH_SCRAP_PCT = 0.03;", GAME)                                     # ремонт не менялся

    def test_style_is_known(self):
        st = re.search(r'const DEATH = \{list:\[\], STYLE:"(\w+)"', GAME).group(1)
        self.assertIn(st, ("fall", "kneel", "pod"))

    def test_knock_from_killer(self):
        dr = fn_src("function deathStart(u, from, self){")
        self.assertIn("dx = (u.x - from.x)/d", dr)                      # отлетает от убийцы
        self.assertIn("aim:Math.atan2(-dy, -dx)", dr)                     # лицом к нему — падает назад
        self.assertIn("hitFrom.x = ao.rx; hitFrom.y = ao.ry; hitFrom.t = now;", GAME)

    def test_cleared_on_travel(self):
        self.assertIn("travel = function(){ DEATH.list.length = 0;", GAME)


class HitReaction(unittest.TestCase):
    def test_react_on_melee_and_shot(self):
        sh = fn_src("function spawnPvpShot(fromId, toId, cls, crit, skill, dmg, showNum){")
        self.assertIn("pvpReact(toId, a ? a.x : b.x - 1, a ? a.y : b.y, crit, skill);", sh)
        self.assertIn("pvpReact(s.to, s.x0, s.y0 + 26, s.crit, s.skill);", GAME)               # снаряд долетел

    def test_visual_only(self):
        r = fn_src("function pvpReact(toId, fx, fy, crit, skill){")
        self.assertNotIn("p.x =", r)
        self.assertNotIn(".rx =", r)
        self.assertNotIn("S.hp", r)
        k = fn_src("function pvpKnock(u){")
        self.assertIn("return {x:u.hitK.dx*A, y:u.hitK.dy*A*0.8, k};", k)

    def test_drawn_with_offset_and_pose(self):
        self.assertIn("drawMech(ctx, o.rx + (kn ? kn.x : 0), o.ry + (kn ? kn.y : 0)", GAME)
        self.assertIn("hit:kn ? kn.k : 0", GAME)
        self.assertIn("drawBot(p.x + (p._kn ? p._kn.x : 0), p.y + (p._kn ? p._kn.y : 0)", GAME)
        self.assertIn('else if(o.hit > 0){ anim = "hit";', GAME)

    def test_attacker_swings_for_everyone(self):
        self.assertIn("const ao = NET.others.get(d.a); if(ao && !ao.dead) ao.atkT = 0.25;", GAME)


class DeathCard(unittest.TestCase):
    def test_status_line_first(self):
        # «.death-box small» — строка статуса: её меняют элитная зона и кооп («возрождение у входа…»)
        dp = fn_src("function deathPanel(lose){")
        self.assertEqual(dp.index("<small"), dp.index('<small class="dt-st">'))
        self.assertIn('querySelector(".death-box small")', GAME)

    def test_safe_text(self):
        dp = fn_src("function deathPanel(lose){")
        self.assertIn("esc(k.nick)", dp)
        self.assertIn("esc(nm)", dp)
        self.assertIn("esc(lastHitBy)", dp)
        self.assertIn("<b data-notr", dp)                                # ник не переводится
        self.assertIn('c.pvp ? " data-notr" : ""', dp)

    def test_damage_log(self):
        hp = fn_src("function hurtPlayer(dmg, by, src){")
        self.assertIn("DMGLOG.push({t:now,", hp)
        self.assertLess(hp.index("DMGLOG.push"), hp.index("if(S.hp <= 0){"))       # смертельный удар — тоже в журнале
        self.assertIn("deathPanel(lose)", hp)

    def test_card_does_not_cover_robot(self):
        self.assertIn('$("death").classList.toggle("top", p.y - (window.camY || 0) > vh*0.52);', GAME)
        self.assertIn(".death.top{", GAME)
        self.assertIn("pointer-events:none", GAME[GAME.index(".death{"):GAME.index(".death.top{")])

    def test_i18n(self):
        for key in ("Последний удар", "Урон по корпусу за {n} с", "Ремонт: −{a} лома ({b}%)"):
            m = re.search(r'"%s":\s*(\[[^\]]*\])' % re.escape(key), GAME)
            self.assertIsNotNone(m, key)
            tr = json.loads(m.group(1))
            self.assertEqual(len(tr), 5)
            for ph in re.findall(r"\{[a-z]\}", key):
                self.assertTrue(all(ph in t for t in tr), key)

    def test_fear_arena_line_kept(self):
        fd = fn_src("function fearDied(){")
        self.assertIn("Пройдено волн: ${passed} из ${FEAR.WAVES}", fd)


if __name__ == "__main__":
    unittest.main()
