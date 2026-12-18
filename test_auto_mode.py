"""АВТО (19.12.2026, просьба владельца «доработай до совершенства») и рамка цели при гибели.

АВТО выходит из кругов ударов боссов и не заходит в них, собирает добычу, применяет баффы, двойника, рывок и
невидимость, отвечает напавшему пилоту и бьёт его умениями. При гибели цель снимается — рамка цели не
перекрывает окно гибели.

Запуск: python -m unittest test_auto_mode
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")


def fn_src(start, end="\n}\n"):
    a = GAME.index(start)
    return GAME[a:GAME.index(end, a) + len(end)]


def update_src():
    a = GAME.index("  // бой: дальность, частота и вид атаки зависят от класса")
    return GAME[a:GAME.index("  updateEnemies(dt, st);", a)]


@unittest.skipUnless(shutil.which("node"), "нет node")
class Dangers(unittest.TestCase):
    """Круги считаются так же, как удар: эллипс, только те, что вот-вот сработают."""

    def run_js(self, body):
        js = "let now = 10, locKey = 'wboss';\nconst WB_LOC = 'wboss', CP_WAVE = {R:210};\n" + body + "\n" + \
             fn_src("function autoDangers(){") + \
             "const autoInDanger = " + GAME.split("const autoInDanger = ", 1)[1].split("\n", 1)[0] + "\n" + \
             "const L = autoDangers(); console.log(JSON.stringify({n:L.length, inC:!!autoInDanger(L, 100, 100), edge:!!autoInDanger(L, 100 + 150*1.05, 100), out:!!autoInDanger(L, 100 + 150*1.2, 100), deep:!!autoInDanger(L, 100, 100 + 150*0.55*1.2)}));"
        return json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, check=True).stdout)

    def test_world_boss_circle(self):
        r = self.run_js("const WB = {aoe:[{x:100, y:100, r:150, at:11}, {x:900, y:900, r:150, at:20}, {x:900, y:900, r:150, at:9, done:true}]};")
        self.assertEqual(r["n"], 1)                       # далёкий по времени и уже ударивший — не опасны
        self.assertTrue(r["inC"]); self.assertTrue(r["edge"])
        self.assertFalse(r["out"]); self.assertFalse(r["deep"])   # эллипс сжат по высоте (0,55)

    def test_throne_and_coop_waves(self):
        r = self.run_js("const WT = {wave:{on:true, k:0.3, x:100, y:100, R:150}, doom:{R:80, list:[{x:500, y:500, at:10.5}]}};\n"
                        "const CPZ = {wave:{on:true, k:0, x:0, y:0}};")
        self.assertEqual(r["n"], 2)                       # волна скипетра с кругом и «Кара трона»; волна Колосса ещё без круга
        self.assertTrue(r["inC"])


class Wiring(unittest.TestCase):
    def test_dodge_before_approach(self):
        u = update_src()
        self.assertLess(u.index("autoDodge(dt, speed)"), u.index("// подход к цели"))
        self.assertIn("!(dz.length && autoInDanger(dz,", u)                        # в круг не заходит — ждёт у края
        d = fn_src("function autoDodge(dt, speed){")
        self.assertIn("z.rx*1.25", d)                                               # выходит за край с запасом

    def test_loot_before_new_target(self):
        u = update_src()
        self.assertIn("const chaser = enemies.some(e => !e.dead && e.chase", u)      # на робота бросились — сначала бой
        self.assertLess(u.index("autoS.loot = autoLoot()"), u.index("if(!lockedNow && !autoS.loot)"))
        self.assertIn("d0._auSkip = now + 15", u)                                    # недоступная добыча — пропускается
        lt = fn_src("function autoLoot(){")
        self.assertIn("locKey === WORLD.KEY", lt)                                    # в Мире — свой сбор в круге спота
        self.assertIn("waCanTake(d)", lt)                                            # полная сумка — вещи не тянет
        self.assertIn("!los(p.x, p.y, d.x, d.y)", lt)

    def test_skills_buffs_and_mobility(self):
        a = GAME.index("  const AUTO_OFF = [\"atk\", \"rate\"], AUTO_DEF = [\"def\", \"reflect\"];")
        sk = GAME[a:GAME.index("}, 250);", a)]
        for s in ('s.type === "buff" && s.buff !== "steal" && !(buffV(s.buff) > 0)', 's.type === "echo"', 's.type === "dash"',
                  's.type === "stealth"', "hurt || chasers >= 2 || boss", "PVP_SKILLS.includes(s.type)"):
            self.assertIn(s, sk)
        self.assertIn("const foe = !p.target && typeof pvpFoe === \"function\" ? pvpFoe() : null;", sk)   # и в бою с пилотом

    def test_retaliation(self):
        a = GAME.index('    if(d.t === "pvp_hit"){')
        h = GAME[a:GAME.index("      return;\n    }", a)]
        self.assertIn("if(auto && !p.dead && ao && !ao.dead && (!tgt || tgt.kind === \"enemy\") && !pvpBlockReason(ao))", h)
        self.assertIn('tgt = {kind:"player", id:ao.id}', h)

    def test_balance_untouched(self):
        self.assertIn("const AUTO_VIP = 2;", GAME)                                   # доступ к АВТО — как был
        self.assertIn("const AUTO_ROAM = 540;", GAME)


class DeathFrame(unittest.TestCase):
    def test_target_cleared_on_death(self):
        hp = fn_src("function hurtPlayer(dmg, by, src){")
        self.assertIn("clearTarget();", hp[hp.index("if(S.hp <= 0){"):])
        rf = fn_src("function renderTargetFrame(){")
        self.assertIn("if(!tgt || (p && p.dead)){ f.hidden = true; return; }", rf)

    def test_death_above_frames(self):
        self.assertIn(".death.show{display:grid;z-index:4;", GAME)
        self.assertIn("z-index:2}", GAME[GAME.index(".tframe{position:absolute"):GAME.index(".tframe[hidden]")])


if __name__ == "__main__":
    unittest.main()
