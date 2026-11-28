"""Кодекс на телефоне: сдача самоцветов при оборванной связи и вложение вещей в наборы.

Код из game.html выполняется в node с заглушками (без node тест пропускается).
Запуск: python -m unittest test_codex_client
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

GAME = (Path(__file__).resolve().parent / "game.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def block(start, end):
    a = GAME.index(start)
    return GAME[a:GAME.index(end, a)]


# константы и бонусы самоцветов, затем Кодекс → «Самоцветы» (до обработчика кнопок)
GEMS_JS = block("const GEM_MAX = 500", "// ===================== РЕДКОСТЬ")
GIVE_JS = block("const gemBonText", '$("shBody").addEventListener')
SLOT_JS = block("function codexSlot(", "// ---- Кодекс → «Самоцветы»")

PRELUDE = r"""
const ITEMS = {}, toasts = [], calls = [];
let S = {inv:[], store:[], gemCx:{}, codex:{}}, saves = 0;
const REG = {on:true, sph:{}};
const NET = {on:true, id:1};
const toast = t => toasts.push(t), save = () => { saves++; }, Sfx = {play(){}};
const count = (l, id) => l.filter(x => x.id === id).reduce((a, x) => a + x.n, 0);
const removeItem = (l, id, n) => { const x = l.find(y => y.id === id); if(!x || n <= 0) return; x.n -= n; if(x.n <= 0) l.splice(l.indexOf(x), 1); };
const STAT_SHORT = {atk:"АТК", def:"ЗАЩ", hp:"ПРОЧ", crit:"КРИТ%"}, STAT_RU = STAT_SHORT;
const gemIcon = () => "", sheetRender = null, renderCodex = () => {};
let regSync = () => calls.push("regSync");
let server = null;                                  // что «отвечает» сервер: функция (op, body) => ответ или throw
const regApi = async (op, body) => { calls.push(op); return server(op, body); };
global.setTimeout = (f) => f();                     // паузы gemAsk — сразу
"""


def run(script, pre=""):
    src = PRELUDE + pre + GEMS_JS + GIVE_JS + SLOT_JS + "\n(async () => {\n" + script + "\n})().catch(e => { console.log(JSON.stringify({err:String(e && e.stack || e)})); });"
    out = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    res = json.loads(out.stdout.strip().splitlines()[-1])
    if "err" in res:
        raise AssertionError(res["err"])
    return res


@unittest.skipUnless(NODE, "нужен node")
class GemGive(unittest.TestCase):
    def test_normal_give(self):
        r = run("""
          S.inv = [{id:"gm_emer", n:5}]; REG.sph.gm_emer = 5;
          server = (op, b) => ({ok:true, id:b.id, given:b.n, cx:b.n, sph:5 - b.n});
          await gemGive("gm_emer", true);
          console.log(JSON.stringify({inv:count(S.inv, "gm_emer"), cx:S.gemCx.gm_emer, pend:!!S.gemPend, sph:REG.sph.gm_emer}));""")
        self.assertEqual(r, {"inv": 0, "cx": 5, "pend": False, "sph": 0})

    def test_lost_reply_but_server_did_it(self):
        # ответ на сдачу не дошёл, сервер её выполнил: камни уходят из сумки, счётчик — серверный
        r = run("""
          S.inv = [{id:"gm_emer", n:3}]; S.store = [{id:"gm_emer", n:2}]; REG.sph.gm_emer = 5;
          server = (op, b) => { if(op === "gem") throw new Error("net"); return {ok:true, gemcx:{gm_emer:5}, sph:{gm_emer:0}}; };
          await gemGive("gm_emer", true);
          console.log(JSON.stringify({have:count(S.inv, "gm_emer") + count(S.store, "gm_emer"), cx:S.gemCx.gm_emer, pend:!!S.gemPend, t:toasts.at(-1)}));""")
        self.assertEqual(r["have"], 0)
        self.assertEqual(r["cx"], 5)
        self.assertFalse(r["pend"])
        self.assertIn("Сверено с сервером", r["t"])

    def test_lost_reply_server_did_not(self):
        r = run("""
          S.inv = [{id:"gm_ruby", n:4}]; REG.sph.gm_ruby = 4;
          server = (op, b) => op === "gem" ? {ok:false, status:502, error:"Bad gateway"} : {ok:true, gemcx:{gm_ruby:0}, sph:{gm_ruby:4}};
          await gemGive("gm_ruby", true);
          console.log(JSON.stringify({have:count(S.inv, "gm_ruby"), cx:S.gemCx.gm_ruby || 0, pend:!!S.gemPend, t:toasts.at(-1)}));""")
        self.assertEqual(r, {"have": 4, "cx": 0, "pend": False, "t": "Связь прервалась, самоцветы не сданы — попробуй ещё раз"})

    def test_no_answer_at_all_kept_for_next_login(self):
        # сервер молчит и на сверку: сдача запоминается и сверяется при следующем входе (regSync → gemPendFix)
        r = run("""
          S.inv = [{id:"gm_abys", n:2}]; REG.sph.gm_abys = 2;
          server = () => { throw new Error("net"); };
          await gemGive("gm_abys", true);
          const kept = JSON.stringify(S.gemPend), inv1 = count(S.inv, "gm_abys");
          gemPendFix({ok:true, gemcx:{gm_abys:2}, sph:{gm_abys:0}});
          console.log(JSON.stringify({kept, inv1, inv2:count(S.inv, "gm_abys"), cx:S.gemCx.gm_abys, pend:!!S.gemPend}));""")
        self.assertEqual(json.loads(r["kept"]), {"id": "gm_abys", "n0": 0, "k": 2})
        self.assertEqual((r["inv1"], r["inv2"], r["cx"], r["pend"]), (2, 0, 2, False))

    def test_pending_checked_before_next_give(self):
        # прошлая сдача без ответа сначала сверяется, иначе её камни остались бы в сумке «неучтёнными»
        r = run("""
          S.inv = [{id:"gm_jade", n:3}]; REG.sph.gm_jade = 3; S.gemPend = {id:"gm_jade", n0:0, k:1};
          server = (op, b) => op === "state" ? {ok:true, gemcx:{gm_jade:1}, sph:{gm_jade:2}}
                                             : {ok:true, id:b.id, given:b.n, cx:1 + b.n, sph:2 - b.n};
          await gemGive("gm_jade", false);
          console.log(JSON.stringify({inv:count(S.inv, "gm_jade"), cx:S.gemCx.gm_jade, calls}));""")
        self.assertEqual(r["calls"], ["state", "gem"])
        self.assertEqual((r["inv"], r["cx"]), (1, 2))

    def test_live_game_never_gives_locally(self):
        # учёт ещё не загружен: раньше телефон сдавал сам, и при сверке камни пропадали без бонуса
        r = run("""
          S.inv = [{id:"gm_emer", n:5}]; REG.on = false;
          server = () => ({ok:true});
          await gemGive("gm_emer", true);
          console.log(JSON.stringify({inv:count(S.inv, "gm_emer"), cx:S.gemCx.gm_emer || 0, calls}));""")
        self.assertEqual(r, {"inv": 5, "cx": 0, "calls": ["regSync"]})

    def test_server_refusal_keeps_gems(self):
        r = run("""
          S.inv = [{id:"gm_luck", n:2}]; REG.sph.gm_luck = 2;
          server = () => ({ok:false, cx:200, sph:2, error:"Собрано максимум: 200"});
          await gemGive("gm_luck", true);
          console.log(JSON.stringify({inv:count(S.inv, "gm_luck"), cx:S.gemCx.gm_luck, pend:!!S.gemPend, t:toasts.at(-1)}));""")
        self.assertEqual(r, {"inv": 2, "cx": 200, "pend": False, "t": "Собрано максимум: 200"})

    def test_regsync_settles_pending(self):
        self.assertIn("if(S.gemPend && !gemBusy) gemPendFix(r);", block("async function regSync(", "\n}\n"))


@unittest.skipUnless(NODE, "нужен node")
class CodexSlot(unittest.TestCase):
    def setUp(self):
        self.pre = """
          ITEMS.helm = {name:"Шлем"}; const GRADES = [{name:"Обычный"}];
          const CODEX = [{id:"c1", g:0, slots:[{id:"helm", e:3}], bon:{hp:10}}];
          const codexDone = c => (S.codex[c.id] || []).filter(Boolean).length === c.slots.length;
          let cxArm = null, cxBonusCache = null; const gone = [];
          const regGone = u => gone.push(...u);
          const INV_MAX = 2;
          const runesBack = x => { (x.r || []).forEach(id => { if(S.inv.length < INV_MAX) S.inv.push({id, n:1}); else toasts.push("потеряна " + id); }); delete x.r; };
        """

    def test_cheapest_item_goes_in(self):
        r = run(pre=self.pre, script="""
          S.inv = [{id:"helm", n:1, g:0, e:15, uid:"u1", r:["r_hp"]}, {id:"helm", n:1, g:0, e:5}, {id:"helm", n:1, g:0, e:3, r:["r_def"]}, {id:"helm", n:1, g:0, e:2}];
          codexSlot("c1", 0); codexSlot("c1", 0);
          console.log(JSON.stringify({left:S.inv.filter(x => x.id === "helm").map(x => x.e), gone}));""")
        self.assertEqual(r["left"], [15, 3, 2])          # ушла +5 без номера и рун (а не первая +15 с номером)
        self.assertEqual(r["gone"], [])

    def test_rune_not_lost_with_full_bag(self):
        r = run(pre=self.pre, script="""
          S.inv = [{id:"helm", n:1, g:0, e:3, r:["r_hp"]}, {id:"x", n:1}];
          codexSlot("c1", 0); codexSlot("c1", 0);
          console.log(JSON.stringify({inv:S.inv.map(x => x.id), t:toasts}));""")
        self.assertEqual(r["inv"], ["x", "r_hp"])
        self.assertFalse(any("потеряна" in t for t in r["t"]))


if __name__ == "__main__":
    unittest.main()
