"""События до идеала (20.12.2026): рамка итога у каждого события, АВТО идёт к цели в залах и к боссу,
плашки не наезжают на рамку цели и «Меню», урон каждого по мировому боссу, место и урон в Башне, переводы.

Запуск: python -m unittest test_events_polish
"""
import asyncio
import json
import re
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
if "metrics" not in sys.modules:
    m = types.ModuleType("metrics"); m.inc = m.gauge = m.observe = lambda *a, **k: None
    sys.modules["metrics"] = m

import tower        # noqa: E402
import worldboss    # noqa: E402

GAME = (ROOT / "game.html").read_text(encoding="utf-8")

# тексты рамок итога и плашек — как их собирает игра (числа подставлены)
EV_SCREENS = [
    "Забег прерван", "Робот уничтожен", "Новый рекорд", "Пройдено волн: 2 из 59", "Страх · соло · 0:27 в подземелье", "Волны", "Рекорд: 2 из 59",
    "Прошлый рекорд: 2", "Убито монстров", "Время", "Попыток осталось", "Добыча за забег", "Опыт", "Лом", "Энергоядра", "Добычи нет",
    "Испытание пройдено", "Все 59 волн зачищены", "В ангар", "Собрать добычу", "Ещё раз · 1/2", "Закрыть", "Возврат в ангар через 18 с",
    "Волна 3 из 59", "Осталось монстров: 19",
    "Выбыл из Башни", "Робот уничтожен в коридоре", "Кровавая башня · 1:23 в забеге", "Понятно", "Итог забега и награда придут, когда он закончится",
    "Страж повержен", "Победитель: Bravo", "Кровавая башня · 5 в забеге · ты выбыл в коридоре", "Урон по Стражу", "850 000 из 850 000", "Мой урон",
    "Место", "2 из 4", "Лучшие по урону", "№", "Урон", "вы", "Энергоядра · награда Башни", "Победа в Башне",
    "Ты нанёс Багровому Стражу больше всех урона", "Страж устоял", "Время вышло — босс башни остался жив", "Награду дают тем, кто ударил босса",
    "🩸 Башня · старт ", "Ты выписан из Кровавой башни",
    "Владыка повержен", "Добыча лежит в логове ещё 10 минут", "Добыча лежит в логове — кто первый, того и предмет",
    "Мировой босс · 14 пилотов в бою · 21:00", "Твой вклад", "8,0% от прочности босса · ударов: 212", "Урон всех", "Владыка ушёл",
    "Время вышло — босс ушёл непобеждённым", "В логово",
    "Босс повержен", "Забег окончен", "Сотрудничество · вдвоём · 4:10", "Этапы", "Попытка возвращена — можно попробовать ещё раз сегодня",
    "🎲 Награда по жребию", "Досталась:", " — это ты!", "Твоя добыча", "Alpha погиб — забег окончен",
    "Итоги захода", "Элитная фарм-зона", "5:00 в зоне · на сегодня осталось 120 мин", "Время в зоне", "Минут на сегодня",
]


class Hub:
    def __init__(self):
        self.all, self.loc, self.uid, self.by_loc = [], [], [], {}

    def to_all(self, p, only=None):
        self.all.append(p)

    def to_loc(self, loc, p, skip_uid=None):
        self.loc.append((loc, p))

    def to_uid(self, uid, p):
        self.uid.append((uid, p))


class Season:
    async def add(self, uid, key, n):
        pass


class BossReport(unittest.TestCase):
    """Итог мирового босса: свой урон, место, лучшие 10 — каждому, кто бил. Награды не меняются."""
    def setUp(self):
        worldboss.st.update(active=False, hp=0, until=0, hits={}, dmg={}, nick={}, loot={}, loot_until=0, slot=None, done_slot=None, dirty=False)

    def hit(self, hub, uid, dmg):
        info = {"id": uid, "loc": worldboss.LOC, "x": worldboss.X, "y": worldboss.Y, "nick": f"P{uid}", "lvl": 30}
        with mock.patch("bossguard.take", lambda kind, i, d, now: d):
            asyncio.run(worldboss.on_hit(info, {"dmg": dmg}, hub, Season()))

    def test_kill_reports_place_and_damage(self):
        hub = Hub()
        worldboss.start(manual=True)
        worldboss.st["hp"] = 1000
        self.hit(hub, 1, 300)
        self.hit(hub, 2, 500)
        self.hit(hub, 1, 900)                                      # добивание: в зачёт только остаток (200)
        ends = {u: p for u, p in hub.uid if p.get("t") == "wbend"}
        self.assertEqual(set(ends), {1, 2})
        self.assertTrue(ends[1]["killed"])
        self.assertEqual(ends[1]["me"], {"dmg": 500, "place": 1, "hits": 2})
        self.assertEqual(ends[2]["me"]["place"], 2)
        self.assertEqual(ends[1]["total"], 1000)
        self.assertEqual([t["dmg"] for t in ends[2]["top"]], [500, 500])
        self.assertEqual(ends[1]["top"][0]["nick"], "P1")

    def test_timeout_reports_too(self):
        hub = Hub()
        worldboss.start(manual=True)
        self.hit(hub, 5, 100)
        worldboss.st["until"] = 0
        worldboss.tick(hub)
        ends = [p for u, p in hub.uid if p.get("t") == "wbend"]
        self.assertEqual(len(ends), 1)
        self.assertFalse(ends[0]["killed"])

    def test_no_reward_change(self):
        src = (ROOT / "worldboss.py").read_text(encoding="utf-8")
        body = src[src.index("def _report"):src.index("def tick")]
        self.assertNotIn("Grant", body)
        self.assertNotIn("ledger", body)


class TowerReport(unittest.TestCase):
    """Итог Башни каждому записавшемуся: свой урон, место, выбыл ли, сколько ядер."""
    def test_finish_payload(self):
        class S:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            def add(self, g): pass
            async def commit(self): pass
        tower.st.update(phase="run", reg={1, 2, 3}, dmg={1: 900, 2: 400}, nick={1: "A", 2: "B"}, dead={3}, hp=0, max=1300)
        hub = Hub()
        with mock.patch.object(tower, "SessionLocal", lambda: S()), mock.patch.object(tower, "Grant", lambda **k: types.SimpleNamespace(id=1, **k)):
            asyncio.run(tower._finish(hub, None, 1))
        ends = {u: p for u, p in hub.uid if p.get("t") == "twend"}
        self.assertEqual(ends[1]["me"], {"dmg": 900, "place": 1, "dead": False, "cores": 40})
        self.assertEqual(ends[2]["me"]["cores"], 10)
        self.assertEqual(ends[3]["me"], {"dmg": 0, "place": 0, "dead": True, "cores": 0})
        self.assertEqual((ends[1]["n"], ends[1]["hitters"], ends[1]["max"]), (3, 2, 1300))


def node(src):
    r = subprocess.run(["node", "-"], input=src, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise AssertionError(r.stderr[-1500:])
    return json.loads(r.stdout.strip().splitlines()[-1])


def fn(name):
    i = GAME.index(f"function {name}(")
    depth, j = 0, GAME.index("{", i)
    for k in range(j, len(GAME)):
        depth += {"{": 1, "}": -1}.get(GAME[k], 0)
        if not depth:
            return GAME[i:k + 1]


class AutoInEvents(unittest.TestCase):
    """АВТО в залах событий идёт к монстрам через коридоры, в логове и у Стража Башни — к боссу."""
    def test_route_goes_through_the_door(self):
        out = node(fn("autoRoute") + """
const LOCS = {coop1:{dungeon:true}}; const locKey = "coop1";
const dgRects = [{x:0, y:0, w:400, h:400, hall:true}, {x:390, y:150, w:220, h:100, corr:true}, {x:600, y:0, w:400, h:400, room:true}];
let p = {x:100, y:200};
const a = autoRoute(800, 200); p = {x:395, y:200}; const b = autoRoute(800, 200); p = {x:700, y:200}; const c = autoRoute(800, 210);
console.log(JSON.stringify({a, b, c}));""")
        self.assertEqual(out["a"], {"x": 395, "y": 200})          # из холла — в проём коридора
        self.assertEqual(out["b"], {"x": 605, "y": 200})          # из коридора — в проём зала
        self.assertIsNone(out["c"])                                 # уже в зале — напрямую

    def test_wired(self):
        for f in ("const autoSeek =", "function autoFar", "function autoRoute", "function autoBossGoal"):
            self.assertIn(f, GAME)
        upd = GAME[GAME.index("function update(dt){"):GAME.index("function update(dt){") + 20000]
        self.assertIn("autoRoute(t.x, t.y)", upd)
        self.assertIn("autoBossGoal()", upd)
        self.assertIn("(autoSeek() ? 4000 : 560)", upd)            # далёкая цель в зале события не бросается


class ResultFrames(unittest.TestCase):
    def test_every_event_has_a_frame(self):
        self.assertIn('id="evEnd"', GAME)
        for f in ("function fearResult", "function twResult", "function wbResult", "function coopResultSheet", "function elResult"):
            body = fn(f.split()[1])
            self.assertIn("evEndShow(", body, f)
        self.assertNotIn('toast("👑 Испытание «Страх» пройдено', GAME)       # вместо тоста — рамка
        self.assertIn('if(d.t === "wbend")', GAME)
        self.assertIn("twResult(d)", GAME)

    def test_run_counters(self):
        kill = fn("killEnemy")
        self.assertIn("EVRUN.kills++", kill)
        self.assertIn("if(EVRUN.on) EVRUN[d.kind] += d.amt", GAME)
        self.assertIn("EVRUN.items[d.kind]", GAME)

    def test_frame_above_bars_and_nicks_escaped(self):
        z = int(re.search(r"\.arn-end\{[^}]*z-index:(\d+)", GAME).group(1))
        bar = int(re.search(r"\.wb-bar\{[^}]*z-index:(\d+)", GAME).group(1))
        self.assertGreater(z, bar)                                  # полоса босса не поверх итога
        for name in ("twResult", "wbResult", "coopResultSheet"):
            for m in re.finditer(r"\$\{([^}]*nick[^}]*)\}", fn(name)):
                self.assertIn("esc(", m.group(1), m.group(0))

    def test_plaques_push_target_frame(self):
        self.assertIn("body.ev-pl .tframe,body.ev-bar .tframe{top:calc(var(--hb, 120px) + 46px)}", GAME)
        self.assertIn('B.classList.toggle("ev-pl", vis($("fearWave")))', GAME)

    def test_fear_labels_only_for_target(self):
        cond = re.search(r"if\(k\.dungeon && !k\.boss && \(\((.*?)\)\)\{", GAME).group(0)
        self.assertNotIn("k.fear", cond)

    def test_open_event_routes_all(self):
        self.assertIn("OPEN = {boss:() => openWorldBoss(), tower:() => openTower(), elite:() => openElite(), coop:() => openCoop()}", GAME)

    def test_elite_warning_not_spammed(self):
        self.assertIn("EL.warn = now + 60", GAME)


class Translated(unittest.TestCase):
    def test_every_language(self):
        import test_i18n_content as ti
        res = ti.run_node(EV_SCREENS)
        for lang in ti.LANGS:
            russian = re.compile("[ыэъёЫЭЪЁ]" if lang == "uk" else "[А-Яа-яЁё]")
            with self.subTest(lang=lang):
                self.assertEqual([f"{s!r} → {t!r}" for s, t in zip(EV_SCREENS, res[lang]) if russian.search(t)], [])
        self.assertEqual(res["bad"], [])


if __name__ == "__main__":
    unittest.main()
