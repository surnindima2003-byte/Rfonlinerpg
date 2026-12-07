"""Замер горячих участков сервера на 25/50/100 игроках — настоящий код, без сети и базы.

Это не замена нагрузочному тесту на staging (loadtest.py + load-runbook.md): он меряет сеть, базу и Telegram.
Здесь — сколько процессорного времени сервер тратит на сами игроков, без всего остального:
  * рассылка мира (webserver.world_tick + очереди realtime.Conn) — все бегут, 10 раз в секунду;
  * общие мобы (mobworld.tick) — у каждого игрока по 5 «ведомых» мобов;
  * проверка сохранения (saveguard.check, ledger.check, json) — сохранение каждого игрока раз в 10 с;
  * разбор входящих сообщений позиций (realtime.loads) — 10 в секунду от каждого.
Два расклада: игроки разбросаны по 6 локациям и худший случай — все в Мире (7200×2800, там фармят толпой).
Мобы бегают за своим владельцем (рядом с ним).

Запуск: python tools/bench_server.py   (aiohttp, SQLAlchemy и база не нужны — подменяются заглушками)
Итог: доля одного ядра процессора, которую съедают эти участки, и трафик мира на игрока.
"""
import asyncio
import importlib.abc
import importlib.machinery
import json
import os
import random
import sys
import time
from unittest.mock import MagicMock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("BACKUP_DIR", "/tmp/mw-bench-backup")

MOCK = ("aiohttp", "sqlalchemy", "db", "models", "db_atomic", "aiogram", "psycopg2")


class _Mocks(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Внешние библиотеки и база — заглушки: замеряем только код игры."""
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in MOCK:
            return importlib.machinery.ModuleSpec(name, self, is_package=True)

    def create_module(self, spec):
        m = MagicMock()
        m.__path__, m.__spec__ = [], spec
        return m

    def exec_module(self, module):
        pass


sys.meta_path.insert(0, _Mocks())
import ledger      # noqa: E402
import mobworld    # noqa: E402
import realtime    # noqa: E402
import saveguard   # noqa: E402
import webserver   # noqa: E402

LOCS = ["sector1", "sector2", "scrapfields", "reactor_ruins", "iron_canyon", "world"]
SIZE = {"world": (7200, 2800)}          # размеры карт как в игре: поля 2200×2200, Мир 7200×2800
FIELD = (2200, 2200)
HZ = webserver.WORLD_HZ
SECONDS = 10
BY_TYPE = {}                    # байты по типу сообщения ("pd" — мир, "mmv" — мобы, …) — для разбора трафика


class FakeWS:
    """Сокет, который мгновенно «отправляет» и считает байты."""
    def __init__(self):
        self.bytes = 0
        self.closed = False

    async def send_str(self, text):
        self.bytes += len(text)
        k = text[6:12].split('"')[0] if text.startswith('{"t":"') else "?"
        BY_TYPE[k] = BY_TYPE.get(k, 0) + len(text)

    async def close(self, code=1000, message=b""):
        pass


def player(n, loc):
    eq = {s: {"id": f"g_{s}_7", "g": 2, "e": 9} for s in ("head", "weapon", "module", "armor", "core", "legs")}
    return {"id": 9_100_000_000_000 + n, "nick": f"Пилот{n:03d}", "lvl": 30 + n % 20, "loc": loc, "proto": 2,
            "x": random.uniform(100, SIZE.get(loc, FIELD)[0] - 100), "y": random.uniform(100, SIZE.get(loc, FIELD)[1] - 100), "ang": 0.0, "aim": 0.0, "moving": 1, "dead": 0,
            "eq": eq, "wpn": "g_weapon_7", "cls": "sniper", "gt": "AGP", "gn": "Гильдия", "gi": "g1", "gc": "#F2A93B",
            "hp": 900, "mhp": 1000, "cp": 900, "mcp": 1000, "bm": 15000, "admin": 0, "sth": 0, "dr": "", "wg": "", "ck": "",
            "kr": 0, "seen": time.time()}


def realistic_save(n):
    """Сохранение «прокачанного» игрока: полные сумка и склад, журнал, настройки — ~как у живых игроков."""
    item = lambda i: {"id": f"g_armor_{i % 10}", "g": i % 4, "e": i % 15, "n": 1, "uid": f"u{n}_{i}", "sock": ["r_atk"] if i % 5 == 0 else []}
    S = {"name": f"Пилот{n:03d}", "nameChosen": True, "level": 40, "exp": 123456, "scrap": 2_500_000, "cores": 450, "cls": "sniper",
         "inv": [item(i) for i in range(60)], "store": [item(i) for i in range(100, 220)],
         "eq": {s: {"id": f"g_{s}_7", "g": 2, "e": 9} for s in ("head", "weapon", "module", "armor", "core", "legs")},
         "log": [{"type": "kill", "name": "Шагоход", "loc": "iron_canyon", "ts": 1795959722045 + i} for i in range(40)],
         "settings": {"sound": True, "vol": 0.6, "lang": "ru"}, "up": {"atk": 10, "def": 10}, "skl": {}, "pas": {}, "craftN": 12,
         "quests": {f"q{i}": {"st": "done"} for i in range(45)}, "_ts": 1795959722045}
    return {"S": S, "W": {}, "ts": 1795959722045, "bm": 15000}


def pct(vals, p):
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


async def world(n, one_loc):
    random.seed(n)
    hub = webserver.hub = realtime.Hub()
    socks = []
    for i in range(n):
        ws = FakeWS()
        socks.append(ws)
        hub.add(ws, player(i, "world" if one_loc else LOCS[i % len(LOCS)]))
    conns = list(hub.conns.values())
    # общие мобы: у каждого игрока по 5 «ведомых» (позиции присылает владелец)
    mobworld._own.clear(); mobworld._moved.clear(); mobworld._mobs.clear(); mobworld._dirty.clear()
    for k, c in enumerate(conns):
        own = mobworld._own.setdefault(c.info["loc"], {})
        for j in range(5):
            own[k * 5 + j] = {"uid": c.uid, "t": time.time(), "x": c.info["x"], "y": c.info["y"], "a": 0.0, "n": 1}
    await asyncio.sleep(0)
    t_world, t_mobs, t_send = [], [], []
    for tick in range(1, SECONDS * HZ + 1):
        for c in conns:                                      # все бегут
            i = c.info
            i["x"] += random.uniform(-12, 12); i["y"] += random.uniform(-12, 12)
            i["ang"] = round(random.uniform(-3.14, 3.14), 2); i["aim"] = i["ang"]; i["seen"] = time.time()
        by_uid = {c.uid: c.info for c in conns}
        for loc, own in mobworld._own.items():
            for o in own.values():                           # моб гонится за владельцем
                me = by_uid[o["uid"]]
                o["t"] = time.time(); o["x"] = me["x"] + random.uniform(-60, 60); o["y"] = me["y"] + random.uniform(-60, 60)
            mobworld._moved[loc] = set(own)
        t0 = time.perf_counter()
        webserver.world_tick(keepalive=tick % HZ == 0, full_tick=tick % (HZ * 10) == 0)
        t1 = time.perf_counter()
        mobworld.tick(hub, slow=tick % HZ == 0)
        t2 = time.perf_counter()
        for _ in range(10_000):                              # отправители выгружают очереди и снимки
            if not any(c.q or c.snap is not None for c in conns):   # (на сервере между шагами 100 мс)
                break
            await asyncio.sleep(0)
        t3 = time.perf_counter()
        t_world.append((t1 - t0) * 1000); t_mobs.append((t2 - t1) * 1000); t_send.append((t3 - t2) * 1000)
    for ws in list(hub.conns):
        hub.remove(ws)
    kb = sum(w.bytes for w in socks) / n / SECONDS / 1024
    split = {k: round(v / n / SECONDS / 1024, 1) for k, v in sorted(BY_TYPE.items(), key=lambda kv: -kv[1])}
    BY_TYPE.clear()
    return {"split": split, "world_ms": t_world, "mobs_ms": t_mobs, "send_ms": t_send, "kb_s": kb}


def saves(n):
    """Сохранения: каждый игрок раз в 10 с → n/10 сохранений в секунду. Время одного — json + проверки."""
    saveguard.MODE = saveguard.MODE if saveguard.MODE != "off" else "shadow"
    olds = [realistic_save(i) for i in range(n)]
    raws = [json.dumps(o, ensure_ascii=False) for o in olds]
    times = []
    for i in range(n):
        t0 = time.perf_counter()
        old = json.loads(raws[i])
        new = json.loads(raws[i]); new["S"]["scrap"] += 500; new["S"]["exp"] += 900
        saveguard.downgrade(old, new)
        ledger.check(i, "p", old["S"], new["S"], {})
        saveguard.check(i, "p", old, new, 10, {})
        json.dumps(new, ensure_ascii=False)
        times.append((time.perf_counter() - t0) * 1000)
    return {"save_ms": times, "save_kb": sum(len(r.encode()) for r in raws) / n / 1024}


def pos_parse():
    msg = json.dumps({"t": "pos", "x": 1234.5, "y": 2345.6, "ang": 1.23, "aim": 1.2, "moving": 1, "hp": 900, "cp": 900})
    t0 = time.perf_counter()
    for _ in range(10000):
        realtime.loads(msg)
    return (time.perf_counter() - t0) * 1000 / 10000


async def main(counts=(25, 50, 100)):
    per_pos = pos_parse()
    print(f"Разбор одного сообщения позиции: {per_pos * 1000:.1f} мкс")
    print()
    head = f"{'игроков':>8} {'расклад':>14} {'мир, мс/шаг p50/p99':>22} {'мобы p99':>9} {'очереди p99':>12} {'сохр. мс p50':>13}" \
           f" {'трафик КБ/с':>12} {'CPU ядра':>9}"
    print(head)
    for n in counts:
        sv = saves(n)
        for one in (False, True):
            r = await world(n, one)
            per_sec = (sum(r["world_ms"]) + sum(r["mobs_ms"]) + sum(r["send_ms"])) / SECONDS
            per_sec += n / 10 * (sum(sv["save_ms"]) / n)                     # сохранения: n/10 в секунду
            per_sec += n * HZ * per_pos                                      # позиции: HZ в секунду от каждого
            print(f"{n:>8} {('все в Мире' if one else '6 локаций'):>14} {pct(r['world_ms'], 50):>10.2f} / {pct(r['world_ms'], 99):<9.2f}"
                  f" {pct(r['mobs_ms'], 99):>9.2f} {pct(r['send_ms'], 99):>12.2f} {pct(sv['save_ms'], 50):>13.2f}"
                  f" {r['kb_s']:>12.1f} {per_sec / 10:>8.1f}%   {r['split']}  мобы p50 {pct(r['mobs_ms'], 50):.2f}")
    print()
    print(f"Сохранение «прокачанного» игрока: {sv['save_kb']:.0f} КБ JSON")
    print("CPU ядра — сколько процентов одного ядра уходит на мир, мобов, очереди, сохранения и разбор позиций.")
    print("Сеть, база и Telegram сюда не входят — их меряет loadtest.py на staging.")


if __name__ == "__main__":
    import sys
    # python tools/bench_server.py 25 50 100 150 200 — свои ступени (по умолчанию 25/50/100)
    asyncio.run(main(tuple(int(a) for a in sys.argv[1:]) or (25, 50, 100)))
