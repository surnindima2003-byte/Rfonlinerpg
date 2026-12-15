"""Спавн (16.12.2026): база колонии вместо деревни, NPC открываются касанием, рывок на Shift убран,
клавиатура на компьютере работает сразу после входа.

- Планировка ангара прежняя: точка входа (800, 930) совпадает с сервером (pvpguard, loadtest), места NPC те же.
- Служащие (торговец, кладовщик, кузнец) — HD-модели MECH3D, как роботы игроков; портрет в шапке окна.
- Касание NPC: рядом — окно сразу; далеко — робот подъезжает (обходя энергоядро в центре) и открывает окно.
  Окно открывается по click, а не по pointerdown: иначе на телефоне click попадал на подложку и закрывал окно.
- Рывок на Shift удалён вместе с функцией dash (умения «Реактивный скачок» и «Телепорт» остались).
- Игра сама забирает фокус клавиатуры и подсказывает «Кликни по игре», если Telegram его не отдал.
Запуск: python -m unittest test_spawn
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")


class Static(unittest.TestCase):
    def test_spawn_point_matches_server(self):
        pv = (ROOT / "pvpguard.py").read_text(encoding="utf-8")
        self.assertIn('"lobby": [(800, 930)]', pv)
        self.assertIn("return {x:800, y:930};", GAME)
        self.assertIn('const TWN_NPC = [{kind:"storage", x:800, y:535}, {kind:"craft", x:1065, y:800}, {kind:"trader", x:535, y:800}, {kind:"portal", x:800, y:1075}];', GAME)

    def test_dash_removed(self):
        self.assertNotIn('"ShiftLeft") dash()', GAME)
        self.assertIsNone(re.search(r"\bfunction dash\(", GAME))
        self.assertIsNone(re.search(r"[^.\w]dash\(\)", GAME))
        self.assertNotIn("<kbd>Shift</kbd>", GAME)
        self.assertIn('type:"dash", dist:180', GAME)          # умение «Реактивный скачок» на месте

    def test_keyboard_focus(self):
        self.assertIn("const KBF = (() => {", GAME)
        self.assertIn('id = "kbTip"', GAME.replace("tip.id", "id"))
        self.assertIn("cv.tabIndex = -1", GAME)

    def test_npc_opens_on_click_not_pointerdown(self):
        self.assertIn('if(e.target === cv && typeof npcTap === "function" && npcTap(e)) return;', GAME)
        i = GAME.index("function npcTap(ev){")
        body = GAME[i:GAME.index("\n}\n", i)]
        self.assertNotIn("UI[", body)                         # на pointerdown окно не открывается
        self.assertIn('cv.addEventListener("click", e => {', GAME)

    def test_village_gone(self):
        self.assertNotIn("энергосветлячки над травой", GAME)
        self.assertNotIn("мох и трава", GAME)
        self.assertIn("СПАВН: БАЗА КОЛОНИИ", GAME)


@unittest.skipUnless(shutil.which("node"), "нет node")
class Walk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        head = (ROOT / "tools" / "stat_caps.js").read_text(encoding="utf-8")
        head = head[:head.index("\n", head.index("const run = "))]
        js = head + r'''
process.stdout.write(run(`(() => {
  const out = {};
  S.level = 10; S.cls = "guard"; paused = false; running = true; now = 100;
  const sp = buildLoc("lobby"); locKey = "lobby";
  out.spawn = [sp.x, sp.y];
  const opened = []; for(const k of ["storage", "trader", "craft"]){ const f = UI[k]; UI[k] = () => { opened.push(k); }; }
  const mk = () => ({x:0, y:0, r:20, ang:0, aim:0, fireCd:0, kitCd:0, dashT:0, dx:0, dy:0, inv:0, dead:false, deadT:0, flash:0, moving:false, target:null});
  for(const [k, x, y] of [["storage", 800, 935], ["trader", 800, 935], ["craft", 800, 935], ["storage", 800, 600]]){
    opened.length = 0; p = mk(); p.x = x; p.y = y; NPC_GO.n = null;
    const n = npcs.find(q => q.kind === k);
    npcAct(n);
    for(let i = 0; i < 200 && !opened.length; i++){ now += 0.05; update(0.05); }
    out[k + "@" + y] = {opened:opened.slice(), d:Math.round(Math.hypot(n.x - p.x, n.y - p.y)), go:!!NPC_GO.n};
  }
  // служащие HD: модели из MECH3D, кузнец попадает кувалдой в заготовку на наковальне
  out.hd = {};
  for(const k of ["trader", "storage", "craft"]){
    const m = MECH3D.npcModel(k, 0), F = MECH3D.project(m.parts, MECH3D.npcBones(k, 0.3), Math.PI/2);
    out.hd[k] = {parts:m.parts.length, faces:F.length};
  }
  { const m = MECH3D.npcModel("craft", 0), B = MECH3D.npcBones("craft", 0.62*0.55);
    const M = B.wR, h = [M[1]*15.5 + M[3], M[5]*15.5 + M[7], M[9]*15.5 + M[11]];
    out.hd.strike = Math.hypot(h[0] - m.hit[0], h[1] - m.hit[1], h[2] - m.hit[2]); }
  // ручное движение отменяет подъезд
  p = mk(); p.x = 800; p.y = 935; npcAct(npcs.find(q => q.kind === "storage"));
  keys.KeyS = true; now += 0.05; update(0.05); keys.KeyS = false;
  out.cancel = !NPC_GO.n;
  return JSON.stringify(out);
})()`));
'''
        res = subprocess.run(["node", "-", str(ROOT / "game.html")], input=js, capture_output=True, text=True, timeout=300)
        if res.returncode:
            raise AssertionError(res.stderr[-2000:])
        cls.r = json.loads(res.stdout)

    def test_spawn(self):
        self.assertEqual(self.r["spawn"], [800, 930])

    def test_walks_around_reactor_and_opens(self):
        for k in ("storage@935", "trader@935", "craft@935"):
            r = self.r[k]
            self.assertEqual(r["opened"], [k.split("@")[0]], (k, r))
            self.assertLess(r["d"], 110, k)
            self.assertFalse(r["go"], k)

    def test_near_opens_at_once(self):
        self.assertEqual(self.r["storage@600"]["opened"], ["storage"])

    def test_hd_npc_models(self):
        for k in ("trader", "storage", "craft"):
            self.assertGreater(self.r["hd"][k]["parts"], 30, k)
            self.assertGreater(self.r["hd"][k]["faces"], 150, k)
        self.assertLess(self.r["hd"]["strike"], 4)           # боёк кувалды в момент удара — у заготовки

    def test_manual_move_cancels(self):
        self.assertTrue(self.r["cancel"])


if __name__ == "__main__":
    unittest.main()
