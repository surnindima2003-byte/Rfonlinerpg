"""Вкладка «События» (17.12.2026): список по разделам со строкой статуса и окна всех событий в одном стиле.

Раньше плашка «Можно начать» лежала поверх названия, «Скоро» стояли посреди списка, у Башни и Босса были
старые окна без кнопки «← Все события», а дроп «Элитки» растягивал окно на 5000 px. Здесь — то, что можно
проверить без браузера; вид окон снимали Playwright-скриптами.
Запуск: python -m unittest test_events_ui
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
    i = GAME.index(f"function {name}(")
    ends = [x for x in (GAME.find("\nfunction ", i + 10), GAME.find("\n// ", i + 10), GAME.find("\nconst ", i + 10)) if x > 0]
    return GAME[i:min(ends)]


def i18n():
    out = {}
    for m in re.finditer(r"^Object\.assign\(I18N, (\{.*\})\);$", GAME, re.M):
        out.update(json.loads(m.group(1)))
    return out


class List(unittest.TestCase):
    def test_sections_in_order(self):
        self.assertIn('const EV_GROUPS = [["live", "Идёт сейчас"], ["always", "Всегда открыты"], ["sched", "По расписанию"], ["soon", "Скоро"]];', GAME)

    def test_status_line_not_over_title(self):
        # плашка — в строке статуса под описанием, а не поверх названия
        self.assertIn('<div class="ev-st" data-evst="${ev.id}">${st.chip}<span class="ev-meta">${st.meta}</span></div>', body("evCard"))
        self.assertNotIn(".evcard:has(.ev-live) .ev-tx b{padding-right:100px}", GAME)

    def test_live_banners_moved_into_list(self):
        # «Идёт запись» и «Босс в логове» — раздел «Идёт сейчас», а не отдельные полоски над списком
        self.assertNotIn('data-twopen="1"><b>🩸 Кровавая башня: идёт запись!', GAME)
        self.assertNotIn('data-wbopen="1"><b>👑 Мировой босс сейчас в логове', GAME)
        st = body("evStatus")
        self.assertIn('if(ph === "reg") return {grp:"live", live:true', st)
        self.assertIn('if(on) return {grp:"live", live:true', st)
        self.assertIn("setInterval(evListTick, 1000);", GAME)

    def test_menu_still_calls_openEvents(self):
        self.assertIn("events:() => openEvents()", GAME)


class Windows(unittest.TestCase):
    def test_every_window_has_back_links_and_same_title(self):
        for fn in ("renderFear", "renderTW", "renderWB", "renderElite", "renderCoop", "renderSoonEv"):
            b = body(fn)
            self.assertIn("evTop()", b, fn)
        for fn in ("renderFear", "renderTW", "renderWB", "renderSoonEv"):
            self.assertIn("evBottom()", body(fn), fn)
        for opener in ("function openFear(){ evSheet(renderFear); }", "function openTower(){ evSheet(renderTW);",
                       "function openWorldBoss(){ evSheet(renderWB);", "function openElite(){ evSheet(renderElite);",
                       "function openCoop(){ evSheet(renderCoop);", "evSheet(() => renderSoonEv(ev));", "evSheet(renderEvents);"):
            self.assertIn(opener, GAME)
        # окно одно на все экраны: каждое событие открывается с начала, а не с прокрутки прошлого окна
        self.assertIn('function evSheet(fn){ openSheet("События", "Регулярные активности", fn); body().scrollTop = 0; }', GAME)

    def test_tower_and_boss_update_only_top(self):
        self.assertIn("TW.tm = setInterval(() => { if(sheetRender !== renderTW){ clearInterval(TW.tm); return; } twRefresh(); }, 1000);", GAME)
        self.assertIn("WB.tm = setInterval(() => { if(sheetRender !== renderWB){ clearInterval(WB.tm); return; } wbRefresh(); }, 1000);", GAME)
        self.assertIn('<div id="twDyn">${twDyn()}</div>', body("renderTW"))
        self.assertIn('<div id="wbDyn">${wbDyn()}</div>', body("renderWB"))

    def test_tower_buttons_and_server_rules(self):
        d = body("twDyn")
        for s in ('data-twjoin="join"', 'data-twjoin="leave"', 'data-twjoin="enter"', 'data-twjoin="admin"'):
            self.assertIn(s, d)
        self.assertIn("const TW_MIN = 10;", GAME)
        self.assertIn('if int(info.get("lvl", 1)) < 10', (ROOT / "tower.py").read_text(encoding="utf-8"))

    def test_soon_events_use_only_known_rules(self):
        # у «Битвы» и «3×3» нет выдуманного расписания и механик: шаги — это правила из EVENTS
        self.assertIn('const steps = (ev.rules || "").split(/\\.\\s+/)', body("renderSoonEv"))
        self.assertNotIn("(?<=", GAME[GAME.index("// ===================== ВКЛАДКА «СОБЫТИЯ»"):GAME.index("// ===================== «СТРАХ»")])

    def test_elite_drop_tail_is_folded(self):
        d = body("elDropRows")
        self.assertIn('<details class="el-more">', d)
        self.assertIn('"Книги навыков"', d)
        self.assertIn('"Снаряжение"', d)

    def test_boss_rule_is_current(self):
        self.assertNotIn("Босс появляется в Центральном ангаре", GAME)


class Texts(unittest.TestCase):
    def test_new_strings_translated(self):
        tr = i18n()
        must = ["Идёт сейчас", "Всегда открыты", "По расписанию", "Через", "Рекорд", "Идёт запись", "Что даёт",
                "Запись откроется в 20:30 МСК", "Сегодня в 20:30 МСК", "Завтра в 20:30 МСК", "Прочность Багрового Стража",
                "Прочность Владыки Ржавчины", "Вход откроется с появлением босса", "Полный дроп с одного убийства",
                "Как будет устроено", "Все против всех на закрывающейся арене", "Команда, уничтожившая соперников, получает очки рейтинга",
                "Добыча падает на пол для всех: кто успел, тот забрал", "редко"]
        for k in must:
            self.assertIn(k, tr, k)
            self.assertEqual(len(tr[k]), 5, k)
            self.assertTrue(all(isinstance(v, str) and v for v in tr[k]), k)


class Emblems(unittest.TestCase):
    """Эмблемы событий (17.12.2026): оправа, поле в цвете события, объёмный знак — в шапке окна и в карточке списка."""

    def test_used_in_list_and_windows(self):
        self.assertIn('<div class="ev-art"><span class="ev-emb">${evEmblem(ev.id)}</span></div>', body("evCard"))
        self.assertIn('<div class="fr-ic">${evEmblem(ev.id)}</div>', GAME)
        for ev in ("fear", "elite", "coop"):
            self.assertIn(f'<div class="fr-ic">${{evEmblem("{ev}")}}</div>', GAME)
        for old in ("FEAR_ICON", "ELITE_ICON", "COOP_ICON", "TOWER_ICON", "BOSS_ICON", "evHex("):
            self.assertNotIn(old, GAME)

    @unittest.skipUnless(shutil.which("node"), "нет node")
    def test_every_event_has_wellformed_svg(self):
        import xml.etree.ElementTree as ET
        a = GAME.index("// ---- эмблемы событий"); b = GAME.index("const EV_ICON = id => evEmblem(id);")
        ids = re.findall(r'\{id:"([^"]+)"', GAME[GAME.index("const EVENTS = ["):GAME.index("];", GAME.index("const EVENTS = ["))])
        self.assertEqual(len(ids), 7)
        js = GAME[a:b] + f"\nprocess.stdout.write(JSON.stringify({json.dumps(ids)}.map(i => [evEmblem(i), evEmblem(i)])));"
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout)
        for ev, (one, two) in zip(ids, out):
            root = ET.fromstring(one)                                  # SVG собран без ошибок
            self.assertTrue(root.tag.endswith("svg"), ev)
            self.assertGreater(len(one), 2500, ev)                     # у каждого события свой знак, а не пустая оправа
            u1 = re.search(r'id="(e\d+)rim"', one).group(1); u2 = re.search(r'id="(e\d+)rim"', two).group(1)
            self.assertNotEqual(u1, u2, ev)                            # две иконки рядом не делят градиенты


@unittest.skipUnless(shutil.which("node"), "нет node")
class Durations(unittest.TestCase):
    def test_evdur(self):
        src = GAME[GAME.index("const evDur = "):GAME.index("\n// следующее открытие Башни")]
        js = src + "\nprocess.stdout.write(JSON.stringify([evDur(0), evDur(65e3), evDur(12*6e4), evDur(3*36e5 + 12*6e4), evDur(864e5 + 21*36e5 + 5e3), evDur(-5)]));"
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout)
        self.assertEqual(out, ["0:00", "1:05", "12 мин", "3 ч 12 мин", "1 д 21 ч", "0:00"])


if __name__ == "__main__":
    unittest.main()
