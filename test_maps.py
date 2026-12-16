"""Дизайн карт (16.12.2026): поля, подземелья, Кровавая башня, Страх, Логово Владыки и Мир рисуются заново —
кусками 400×400, в одном живописном стиле. Меняется только картинка: камни, стены, мобы, порталы и столкновения
стоят там же, где стояли (их раскладка общая с сервером и у всех игроков одинаковая).

Снимки по живой странице — scratch-скрипты Playwright; здесь — то, что можно проверить без браузера.
Запуск: python -m unittest test_maps
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")


def body(name):
    """Текст функции name(...) { ... } до следующего объявления верхнего уровня."""
    i = GAME.index(f"function {name}(")
    j = GAME.find("\nfunction ", i + 10)
    k = GAME.find("\n// ", i + 10)
    ends = [x for x in (j, k) if x > 0]
    return GAME[i:min(ends) if ends else len(GAME)]


class Layout(unittest.TestCase):
    """Раскладка, которую знает сервер и видят все игроки, не тронута."""

    def test_fields_rocks_and_mobs(self):
        b = body("buildLoc")
        self.assertIn("rng = seeded(Object.keys(LOCS).indexOf(key)*977 + 13)", b)
        self.assertIn("while(rocks.length < 70){", b)
        self.assertIn("const x = 80 + rng()*(W-160), y = 80 + rng()*(H-160), r = 18 + rng()*32;", b)
        self.assertIn("enemies.push(makeEnemy(L.npcs[i % L.npcs.length], spawn, rng))", b)

    def test_lair_and_tower_layout(self):
        self.assertIn("const B = WBL.boss, S0 = WBL.spawn, rng = seeded(4242);", GAME)
        self.assertIn("for(let tries = 0; rocks.length < 28 && tries < 2000; tries++){", GAME)
        self.assertIn("rocks.push({rx:0, ry:0, rw:W, rh:330, deco:true}, {rx:0, ry:570, rw:2620, rh:330, deco:true});", GAME)
        self.assertIn("const TW = {st:null, run:false, seg:[[300, 1300], [1500, 2500]], bar:[1400, 2600], boss:{x:3020, y:450}", GAME)

    def test_world_layout(self):
        self.assertIn("const R = seeded(91117), trees = [], decor = []", GAME)
        self.assertIn("river:{w:150, bridges:[560, 1400, 2240], bw:116}", GAME)
        self.assertIn("ridge:{w:230, passes:[650, 1400, 2150], pw:210}", GAME)
        # дорога через северный и южный перевалы — только картинка: в W_ROADS (деревья, подписи) её нет
        self.assertIn("W_ROADS.concat(WORLD.ridge.passes.filter(q => q !== 1400)", body("wRoads"))


class Renderers(unittest.TestCase):
    def test_fields_and_lair_use_painter(self):
        for k in ("scrapfields:{seed:31", "reactor_ruins:{seed:57", "iron_canyon:{seed:83"):
            self.assertIn(k, GAME)
        self.assertIn("FLD_T[WB_LOC] = {seed:113", GAME)
        self.assertIn("if(T.arena) fldArena(g, ox, oy, S0, T);", GAME)
        # логово рисует поля-художник — кольцо, удары и добычу по-прежнему рисует wbDrawGround
        self.assertIn("const r = fldDraw(cx, cy); if(locKey === WB_LOC) wbDrawGround(performance.now()/1000); return r;", GAME)

    def test_dungeons(self):
        self.assertIn("dgnDraw(cx, cy, t);", body("drawDungeon"))
        self.assertIn("dgnDraw(cx, cy, t);", body("coopDrawDungeon"))
        self.assertIn("// барьеры уровня на входе в проходы", GAME)        # барьеры уровней остались
        for theme in ("base:{", "hot:{", "olive:{", "gold:{", "coop:{"):
            self.assertIn(theme, GAME[GAME.index("const DGN_T = {"):GAME.index("function dgnTheme(")])

    def test_tower(self):
        self.assertNotIn("ctx.fillRect(0, 0, 3400, 330); ctx.fillRect(0, 570, 2620, 330);", GAME)   # стены теперь — в twrDraw
        self.assertIn('drawField = function(cx, cy){ return locKey === "tower" ? twrDraw(cx, cy) : _dfTw(cx, cy); };', GAME)
        self.assertIn("drawCrimsonWarden(B.x, B.y, t", GAME)                                          # босс и барьеры — как были

    def test_fear_floor_not_a_lava_grid(self):
        b = body("fearFloor")
        self.assertIn("const hot = cracks.filter(", b)
        self.assertIn('stroke(g, "#D8461A", 1.9, hot)', b)

    def test_world_no_pixel_tiles(self):
        for fn in ("wChunk", "wRoads", "wRiver", "wRidgeDraw", "wTree"):
            self.assertNotIn("wTile(", body(fn), fn)
            self.assertNotIn("rockSprite(", body(fn), fn)
        dec = GAME[GAME.index("const W_DECOR = {"):GAME.index("function wDrawThrone(")]
        self.assertNotIn("wTile(", dec)
        self.assertNotIn("rockSprite(", dec)
        self.assertIn('wPlaza(g, "ring", T.x, T.y, T.R + 34);', body("wDrawThrone"))

    def test_chunk_caches_fit_big_screens(self):
        # на большом экране видимых кусков больше лимита — лимит растёт, иначе куски вытесняли бы друг друга каждый кадр
        for name in ("FLD", "DGN", "TWR", "WORLD"):
            self.assertIn(f"{name}.cap = (x1 - x0 + 1)*(y1 - y0 + 1) + 6;", GAME, name)
        for name in ("FLD", "DGN", "TWR"):
            self.assertIn(f"while({name}.chunks.size > Math.max({name}.max, {name}.cap || 0))", GAME, name)

    def test_entry_prewarm(self):
        for marker in ("{ const _blFld = buildLoc;", "{ const _blDgn = buildLoc;", "{ const _blTw = buildLoc;", "{ const _blW2 = buildLoc;"):
            self.assertIn(marker, GAME)


@unittest.skipUnless(shutil.which("node"), "нет node")
class Pure(unittest.TestCase):
    def run_js(self, js):
        return json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60, check=True).stdout)

    def test_dungeon_doorways(self):
        js = body("dgnOpen") + r'''
var dgRects = [];
const room = {x:100, y:100, w:400, h:300};
dgRects.push(room,
  {x:250, y:0, w:100, h:120, corr:true},        // сверху
  {x:480, y:200, w:200, h:80, corr:true},       // справа
  {x:0, y:500, w:50, h:50, corr:true});         // мимо
const o = dgnOpen(room);
process.stdout.write(JSON.stringify(o));
'''
        o = self.run_js(js)
        self.assertEqual(o["t"], [[250, 350]])
        self.assertEqual(o["r"], [[200, 280]])
        self.assertEqual(o["b"], [])
        self.assertEqual(o["l"], [])
        self.assertEqual(o["seg"], [[100, 250], [350, 500]])        # верхняя стена — без проёма
        self.assertTrue(all(not (250 < x < 350) for x in o["lamps"]))   # лампы не висят над проёмом

    def test_rut_offset(self):
        js = body("wOffset") + r'''
process.stdout.write(JSON.stringify(wOffset([[0, 0], [100, 0], [100, 100]], 15)));
'''
        pts = self.run_js(js)
        self.assertEqual(len(pts), 3)
        self.assertAlmostEqual(pts[0][1], 15)          # горизонтальный участок — сдвиг поперёк
        self.assertAlmostEqual(pts[2][0], 85)          # вертикальный — тоже поперёк


if __name__ == "__main__":
    unittest.main()
