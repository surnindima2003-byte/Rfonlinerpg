"""Вход в игру: прогресс с сервера не должен затираться пустым персонажем.

Ошибка (ноябрь 2026): на iPhone Telegram при запуске отдавал игре пустое хранилище. Игра брала прогресс с
сервера, записывала его на телефон и перезапускалась — а при перезапуске срабатывали обработчики закрытия
страницы: save() записывал поверх только что принятого прогресса пустого персонажа, push() отправлял его на
сервер. После перезапуска игра просила придумать позывной: персонаж создавался заново.

Код входа берётся из game.html и выполняется в node с заглушками (без node тест пропускается).
Запуск: python -m unittest test_login_sync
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


def line(start):
    a = GAME.index(start)
    return GAME[a:GAME.index("\n", a)]


SAVE_JS = block('let MW_LEAVING = false;', 'const save = () => {') + line('const save = () => {')
HIDE_JS = line('window.addEventListener("pagehide", () => { rememberSpot(); save(); });')
NET_JS = block("const NET = {on:false", "  // ---- живой мир ----") + "\n})();\n"

# одна «страница» игры: хранилища и сервер общие для всех перезапусков
PAGE = r"""
const ev = {};
const window = global; window.addEventListener = (k, f) => (ev[k] = ev[k] || []).push(f);
const document = {hidden:false, addEventListener:(k, f) => (ev[k] = ev[k] || []).push(f), querySelector:() => null};
window.Telegram = {WebApp:{initData:"sig"}};
const location = {reload(){ W.reloads++; (ev.pagehide || []).forEach(f => f()); W.reloaded = true; }};
const localStorage = W.ls, sessionStorage = W.ss;
global.setInterval = () => 0;
const $ = () => ({hidden:true}), toast = () => {}, openSheet = () => {}, dbgAllow = () => {}, showEnvBadge = () => {};
const combatPower = () => (S.level || 1) * 100, rememberSpot = () => {}, connect = () => {};
let Wl = {}; const ITEMS = {};
const fetch = async (path, o) => { const b = JSON.parse(o.body); W.calls.push(path); return {ok:true, json:async () => W.server(path, b)}; };
let S = {name:"Пилот", level:1, inv:[], store:[]};
try{ const sv = localStorage.getItem("mw-save-v2"); if(sv) S = {...S, ...JSON.parse(sv)}; }catch(e){}
""" + SAVE_JS + "\n" + HIDE_JS + "\n" + NET_JS + r"""
W.page = () => S;
"""

HARNESS = r"""
const store = () => { const m = new Map(); return {getItem:k => m.has(k) ? m.get(k) : null, setItem:(k, v) => m.set(k, String(v)),
  removeItem:k => m.delete(k), dump:() => Object.fromEntries(m)}; };
const W = {ls:store(), ss:store(), reloads:0, calls:[]};
const EPOCH = "5:wipe-1";
W.db = {save:null};
W.server = (path, b) => {
  if(path === "/api/state/load") return {ok:true, epoch:EPOCH, env:"prod", admin:false, tg:{id:7, username:"p"}, save:W.db.save, grants:[]};
  if(path === "/api/state/save"){ W.db.save = b.data; return {ok:true}; }
  return {ok:true};
};
const PAGE_SRC = %s;
async function openGame(){
  for(let i = 0; i < 6; i++){
    W.reloaded = false;
    new Function("W", "global", PAGE_SRC)(W, global);
    for(let k = 0; k < 20; k++) await new Promise(r => setImmediate(r));
    if(!W.reloaded) return W.page();
  }
  throw new Error("игра перезапускается без конца");
}
(async () => {
  const setup = %s;
  setup(W, EPOCH);
  const S = await openGame();
  console.log(JSON.stringify({S, server:W.db.save, reloads:W.reloads}));
})().catch(e => console.log(JSON.stringify({err:String(e && e.stack || e)})));
"""

HERO = {"name": "Дима", "nameChosen": True, "level": 12, "cls": "tank", "scrap": 5000, "inv": [], "store": [], "_ts": 1000}


def run(setup):
    src = HARNESS % (json.dumps(PAGE), setup)
    out = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    res = json.loads(out.stdout.strip().splitlines()[-1])
    if "err" in res:
        raise AssertionError(res["err"])
    return res


@unittest.skipUnless(NODE, "нужен node")
class LoginSync(unittest.TestCase):
    def assertHero(self, r):
        self.assertEqual(r["S"].get("name"), "Дима", "на телефоне должен оказаться персонаж с сервера")
        self.assertTrue(r["S"].get("nameChosen"))
        self.assertEqual(r["S"].get("level"), 12)
        self.assertEqual(r["server"]["S"]["level"], 12, "сервер не должен получить пустого персонажа")
        self.assertEqual(r["server"]["S"]["name"], "Дима")

    def test_empty_phone_storage_restores_from_server(self):
        # хранилище телефона очищено (iPhone), эпоха на телефоне та же
        r = run("(W, E) => { W.ls.setItem('mw-epoch', E); W.db.save = {S:%s, W:{}, ts:1000}; }" % json.dumps(HERO))
        self.assertHero(r)

    def test_storage_wiped_completely(self):
        # очищено всё, включая метку эпохи: сначала сброс по эпохе, потом загрузка с сервера
        r = run("(W, E) => { W.db.save = {S:%s, W:{}, ts:1000}; }" % json.dumps(HERO))
        self.assertHero(r)

    def test_phone_newer_than_server_pushes_phone(self):
        hero = dict(HERO, level=13, _ts=2000)
        r = run("(W, E) => { W.ls.setItem('mw-epoch', E); W.ls.setItem('mw-save-v2', JSON.stringify(%s)); W.db.save = {S:%s, W:{}, ts:1000}; }"
                % (json.dumps(hero), json.dumps(HERO)))
        self.assertEqual(r["S"]["level"], 13)
        self.assertEqual(r["reloads"], 0)

    def test_blank_phone_newer_than_hero_on_server(self):
        # на телефоне остался пустой персонаж с более свежей меткой времени: уровень на сервере выше — берём сервер
        blank = {"name": "Пилот", "level": 1, "inv": [], "store": [], "_ts": 5000}
        r = run("(W, E) => { W.ls.setItem('mw-epoch', E); W.ls.setItem('mw-save-v2', JSON.stringify(%s)); W.db.save = {S:%s, W:{}, ts:1000}; }"
                % (json.dumps(blank), json.dumps(HERO)))
        self.assertHero(r)

    def test_refused_save_takes_server_version(self):
        # сервер уже знает позывной, телефон прислал безымянного персонажа того же уровня: сервер отказывает,
        # телефон берёт версию сервера и не перезапускается по кругу
        blank = {"name": "Пилот", "level": 1, "inv": [], "store": [], "_ts": 5000}
        hero = dict(HERO, level=1)
        r = run("(W, E) => { W.ls.setItem('mw-epoch', E); W.ls.setItem('mw-save-v2', JSON.stringify(%s)); W.db.save = {S:%s, W:{}, ts:1000}; }"
                % (json.dumps(blank), json.dumps(hero)))
        self.assertEqual(r["S"]["name"], "Дима")
        self.assertTrue(r["S"]["nameChosen"])

    def test_new_player_starts_fresh(self):
        r = run("(W, E) => { W.ls.setItem('mw-epoch', E); }")
        self.assertFalse(r["S"].get("nameChosen"))
        self.assertEqual(r["server"]["S"]["level"], 1, "новичок сразу получает сохранение на сервере")


class ServerRefusesDowngrade(unittest.TestCase):
    """Сервер не принимает сохранение, которое заменило бы прокачанного персонажа новым (защита от любых
    ошибок телефона). Телефон в ответ берёт версию сервера."""

    def setUp(self):
        import saveguard
        self.sg = saveguard

    def test_lower_level_refused(self):
        self.assertTrue(self.sg.downgrade({"S": {"level": 12, "nameChosen": True}}, {"S": {"level": 1}}))

    def test_lost_nickname_refused(self):
        self.assertTrue(self.sg.downgrade({"S": {"level": 1, "nameChosen": True}}, {"S": {"level": 1}}))

    def test_normal_progress_accepted(self):
        self.assertFalse(self.sg.downgrade({"S": {"level": 12, "nameChosen": True}}, {"S": {"level": 13, "nameChosen": True}}))
        self.assertFalse(self.sg.downgrade({"S": {"level": 12, "nameChosen": True}}, {"S": {"level": 12, "nameChosen": True}}))

    def test_first_save_and_junk_accepted(self):
        self.assertFalse(self.sg.downgrade(None, {"S": {"level": 1}}))
        self.assertFalse(self.sg.downgrade({"S": "x"}, {"S": {"level": 1}}))
        self.assertFalse(self.sg.downgrade({"S": {"level": "abc"}}, {"S": {"level": 1}}))

    def test_server_uses_it_before_writing(self):
        src = (Path(__file__).resolve().parent / "webserver.py").read_text(encoding="utf-8")
        a = src.index("async def api_save(")
        body = src[a:src.index("async def api_ack(", a)]
        self.assertIn("saveguard.downgrade(old, data)", body)
        self.assertLess(body.index("saveguard.downgrade(old, data)"), body.index("row.data, row.updated ="))


if __name__ == "__main__":
    unittest.main()
