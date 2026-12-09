"""Нагрузочный тест живого мира MetalWar: N ботов по WebSocket + фоновая HTTP-нагрузка.

ТОЛЬКО для staging. На сервере должны быть ENV_NAME=staging и LOADTEST=1, а у теста — токен
ТЕСТОВОГО бота (тот же BOT_TOKEN, что у staging-сервера): им тест сам подписывает initData.
Боты получают выдуманные id от 9_100_000_000_000, настоящих игроков это не касается.

Пример:
  pip install aiohttp
  python loadtest.py --url https://metalwar-staging.up.railway.app --bot-token $STAGING_BOT_TOKEN \
      --players 100 --ramp 120 --duration 1500 --metrics-token $METRICS_TOKEN
Худший случай (все в одной локации):  добавить --one-loc
Короткая проверка:  --players 25 --ramp 10 --duration 60

Что меряется (от отправки одним ботом до получения другим, часы общие — всё в одном процессе):
  chat_world, chat_dm, pvp_hit — p50/p95/p99, плюс успешность подключений и неожиданные разрывы.

Роли ботов (как ведут себя настоящие игроки):
  pvp  — пары дерутся в PvP-локации: обычные удары и умения (skill, не чаще перезарядки) с эффектами sfx;
  pve  — фармят общих мобов в поле (--pve-share): удар mhit → моб гонится и бьёт в ответ (mctl/mpos),
         на смерть моба (mdie, победитель — бот) заявка на убийство mk → лут kres; прочность падает,
         бот пьёт зелье, а если погиб — лежит 5 с, возрождается в ангаре и идёт обратно;
  boss — бьют мирового босса (--wboss N; босса вызывает админ staging через /api/wboss),
         попадают под его удары по площади; --wboss-kill-at — админ добивает босса, боты бегут подбирать добычу;
  остальные — ходят, пишут в чат, открывают инвентарь и сдают квесты через HTTP.
Сценарии: --skill-burst N — все боты разом применяют умение раз в N с; --churn-min M — каждый бот в среднем
раз в M минут сам отключается и через 2–8 с возвращается; --mass-drop-at T — на T-й секунде все разом рвут
соединение и переподключаются (время до возвращения всех — mass_all_back).
"""
import argparse
import asyncio
import hashlib
import hmac
import json
import math
import random
import time
import urllib.parse
from collections import defaultdict

import os
import sys

import aiohttp

UID_BASE = 9_100_000_000_000
PVP_LOC = "sector1"
# локации, куда сервер пускает новичка 1 уровня (LOC_MIN_LVL в webserver.py). Раньше здесь были и reactor_ruins (3 ур.),
# iron_canyon (6) и sector2 (20): сервер таких ботов не пускал (loc.lvl_denied), и они стояли в ангаре
LOCS = ["lobby", "sector1", "scrapfields"]
FIELD_LOC = "scrapfields"                # поле 1 уровня: новые боты (на сервере 1 ур.) бьют мобов здесь
# точки входа локаций (pvpguard.ENTRY): смена локации не у входа — предупреждение LOC_GUARD
ENTRY = {"lobby": (800, 930), "scrapfields": (1100, 1980), "sector1": (210, 1510), "wboss": (900, 1440)}
WB_LOC, WB_XY, WB_REACH = "wboss", (900, 640), 420     # worldboss.LOC, X/Y; дальше 420 px удар не засчитывается
WB_MAX_HP = 5_000_000
BASE_MOBS = ("scrap_crawler", "rogue_drone", "sentry_bot", "war_walker")
GUARD_SKILLS = ("shock", "blades", "plating")          # умения Стража (CLASSES.guard в game.html)
MOBS_PER_BOT, MOB_GROUPS = 6, 40                       # у бота 6 своих мобов; групп 40 — дальше боты делят мобов
ADMIN_UID = int(os.getenv("LT_ADMIN_UID", "555000999") or 0)   # админ staging (ADMIN_IDS) — вызывает босса


def mob_type(loc, idx):
    """Тип общего моба под номером idx — одна раскладка у всех ботов: другой тип под тем же номером
    сервер отбрасывает (mobworld._mob), как у честных телефонов."""
    if loc == FIELD_LOC:
        return BASE_MOBS[idx % 4]
    return f"dg{1 + idx % 4}"              # подземелье sector1 (--one-loc): монстры 1–4 уровня (mobguard.DUNGEON_RANGE)


def init_data(bot_token, uid, username):
    """Подпись initData так же, как её делает Telegram (HMAC-SHA256 с ключом от токена бота)."""
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": f"LT{uid}",
        "user": json.dumps({"id": uid, "first_name": "LT", "username": username}, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


class Stats:
    def __init__(self):
        self.lat = defaultdict(list)
        self.sent = {}                    # ключ события -> время отправки
        self.counts = defaultdict(int)
        self.close_codes = defaultdict(int)
        self.at = defaultdict(list)       # когда получен каждый замер (time.time()) — разбивка хвостов по минутам
        self.quiet = []                   # окна сценариев, где всплеск ожидаем (массовый обрыв): [(начало, конец)]

    def mark(self, key):
        self.sent[key] = time.perf_counter()

    def got(self, kind, key, record=True):
        t = self.sent.pop(key, None)              # каждое событие — один раз: повтор ключа не даёт ложной «задержки»
        if t is not None and record:
            self.lat[kind].append((time.perf_counter() - t) * 1000)
            self.at[kind].append(time.time())

    def calm(self, kind):
        """Замеры вне окон сценариев (массовый обрыв + минута после него)."""
        return [v for v, t in zip(self.lat.get(kind, ()), self.at.get(kind, ())) if not any(a <= t <= b for a, b in self.quiet)]

    def minutes(self, kind, t0):
        """{минута от старта: (n, p99, max)} — где и когда хвост."""
        out = defaultdict(list)
        for v, t in zip(self.lat.get(kind, ()), self.at.get(kind, ())):
            out[int((t - t0) // 60)].append(v)
        return {m: (len(v), self.pct(v, 99), round(max(v), 1)) for m, v in sorted(out.items())}

    @staticmethod
    def pct(vals, p):
        if not vals:
            return None
        s = sorted(vals)
        return round(s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))], 1)

    def report(self):
        out = {}
        for k, v in self.lat.items():
            out[k] = {"n": len(v), "p50": self.pct(v, 50), "p95": self.pct(v, 95), "p99": self.pct(v, 99), "max": round(max(v), 1)}
        return out


class Bot:
    def __init__(self, n, args, stats, session, roster):
        self.n, self.args, self.stats, self.http, self.roster = n, args, stats, session, roster
        self.uid = UID_BASE + n
        self.nick = f"lt{n:03d}"
        self.slow = False
        self.stuck = False
        self.fighter_of = None           # uid соперника
        self.loc = PVP_LOC if args.one_loc else random.choice(LOCS)
        self.x, self.y = random.uniform(100, 2000), random.uniform(100, 2000)
        self.ws = None
        self.hits_taken = 0
        self.alive = False
        self.hellos = 0                  # сколько раз вошёл в мир (для массового переподключения)
        self.role = "idle"               # pvp / pve / boss / idle
        self.home = self.loc             # куда возвращается после возрождения
        self.anchor, self.span = None, 0  # pve/boss: держится в квадрате ±span вокруг anchor
        self.hp = self.mhp = 500
        self.pots = 3                    # зелья: пьёт, когда прочность мала (как игрок)
        self.dead, self.dead_at, self.back_at = False, 0.0, 0.0
        self.mobs, self.mob_i, self.mob_dead = [], 0, {}
        self.swings = 0                  # замахи «своих» мобов (mpos) — сервер сверяет их с падением прочности
        self.kills, self.kn = [], 0      # заявки на убийство, ждущие отправки в pos; номер пачки
        self.target = None               # куда идёт (к боссу, к добыче)
        self.pick = None                 # id кучки добычи босса, к которой идёт
        self.loot = {}                   # добыча босса на полу: id -> (x, y)
        self.wb_hp = None
        self.sid = 0
        self.entered = False             # первое pos этого соединения ушло — сервер знает локацию бота
        self.leaving = False             # бот сам закрыл соединение (ушёл из игры, сменил сеть) — не «неожиданный» разрыв
        self.pause = None                # пауза перед переподключением, если её задал сценарий
        self.lost_at = None              # когда соединение пропало — для времени возвращения в мир

    def setup_role(self, role, k=0):
        """Роль и стартовое место. k — порядковый номер бота в роли (раскладка мобов)."""
        self.role = role
        if role == "pve":
            self.home = PVP_LOC if self.args.one_loc else FIELD_LOC
            base = (k % MOB_GROUPS) * MOBS_PER_BOT
            self.mobs = [base + j for j in range(MOBS_PER_BOT)]
            self.anchor, self.span = ENTRY[self.home], 500
        elif role == "boss":
            self.home = WB_LOC
            self.anchor, self.span = (WB_XY[0], WB_XY[1] + 140), 180   # весь квадрат — ближе WB_REACH к боссу
        self.go(self.home)

    def go(self, loc):
        """Перейти в локацию — к её точке входа, как в игре."""
        self.loc = loc
        ex, ey = ENTRY.get(loc, (self.x, self.y))
        self.x, self.y = ex + random.uniform(-40, 40), ey + random.uniform(-40, 40)
        if loc == WB_LOC:                # из входа логова — к площадке босса
            ax, ay = self.anchor or (WB_XY[0], WB_XY[1] + 140)
            self.target = (ax + random.uniform(-150, 150), ay + random.uniform(-100, 100))

    async def run(self, stop_at):
        """Как настоящая игра: после обрыва — переподключение через 1–5 с («зависший» бот не возвращается).
        На staging 09.12 прокси Railway разом закрыл по ~30 соединений несколько раз за час; боты без
        переподключения «вымирали», и прогон на 100 игроков к концу шёл с одним ботом.
        Паузу может задать сценарий (сам ушёл из игры, массовый обрыв)."""
        first = True
        while time.time() < stop_at - 3:
            dropped = await self.session(stop_at, first)
            first = False
            if not dropped or self.stuck or not self.args.reconnect:
                return
            pause = getattr(self, "pause", None)
            self.pause = None
            await asyncio.sleep(pause if pause is not None else random.uniform(1, 5))

    async def session(self, stop_at, first=True):
        """Одно соединение. True — оборвалось раньше времени (или бот сам ушёл и вернётся)."""
        a = self.args
        t0 = time.perf_counter()
        try:
            self.ws = await self.http.ws_connect(a.ws_url, heartbeat=25, max_msg_size=0, timeout=10)
        except Exception as e:
            self.stats.counts["connect_fail" if first else "reconnect_fail"] += 1
            print(f"[{self.nick}] не подключился: {e}")
            return not first                      # повторное подключение не удалось — попробуем ещё
        # proto 2 — как у настоящей игры (дельты по полям); --proto 1 — старые полные списки, для сравнения
        try:
            await self.ws.send_str(json.dumps({"t": "auth", "initData": init_data(a.bot_token, self.uid, self.nick), "proto": a.proto}))
            msg = await self.ws.receive(timeout=10)
        except Exception as e:
            self.stats.counts["auth_fail"] += 1
            print(f"[{self.nick}] вход оборвался: {e}")
            await self.ws.close()
            return True
        if msg.type != aiohttp.WSMsgType.TEXT or json.loads(msg.data).get("t") != "hello":
            self.stats.counts["auth_fail"] += 1
            print(f"[{self.nick}] нет hello: {msg.type} {str(msg.data)[:80]}")
            await self.ws.close()
            return not first
        self.stats.lat["ws_connect"].append((time.perf_counter() - t0) * 1000)      # от подключения до hello
        if self.lost_at is not None:
            self.stats.lat["back_online"].append((time.perf_counter() - self.lost_at) * 1000)
            self.lost_at = None
        self.stats.counts["connected" if first else "reconnected"] += 1
        self.alive = True
        self.hellos += 1
        self.entered = False
        self.forget_marks()                       # удары прошлого соединения ответа уже не получат
        tasks = [asyncio.create_task(self.sender(stop_at))]
        if not self.stuck:
            tasks.append(asyncio.create_task(self.reader()))
        try:
            await asyncio.wait(tasks, timeout=max(0, stop_at - time.time()) + 2, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.alive = False
            for t in tasks:
                t.cancel()
            code = self.ws.close_code
            dropped = self.ws.closed and time.time() < stop_at - 1
            if dropped and self.leaving:
                self.stats.counts["left_on_purpose"] += 1     # сам ушёл — вернётся по сценарию
            elif dropped:
                self.stats.close_codes[code] += 1
                self.stats.counts["unexpected_close"] += 1
            if dropped:
                self.lost_at = time.perf_counter()
            self.leaving = False
            await self.ws.close()
        return dropped

    async def sender(self, stop_at):
        try:
            await self._sender(stop_at)
        except (ConnectionError, RuntimeError, aiohttp.ClientError):
            return                                            # соединение закрылось посреди отправки — разберётся session

    async def _sender(self, stop_at):
        a = self.args
        seq = 0
        now0 = time.time()
        next_pos = next_hit = now0
        next_skill = now0 + random.uniform(2, 8)
        next_act = now0 + random.uniform(1, 3)
        next_chat = time.time() + random.uniform(0, a.players / max(a.chat_rate, 0.01))
        next_dm = time.time() + random.uniform(0, a.players / max(a.dm_rate, 0.01))
        leave_at = now0 + random.expovariate(1 / (a.churn_min * 60)) if a.churn_min > 0 else float("inf")
        burst_at = getattr(a, "burst_at", 0) or float("inf")
        while burst_at < now0:
            burst_at += a.skill_burst
        while time.time() < stop_at and not self.ws.closed:
            now = time.time()
            if now >= leave_at and not self.stuck:                # сам вышел из игры (закрыл Telegram, сменил сеть)
                self.leaving, self.pause = True, random.uniform(2, 8)
                self.stats.counts["leave_on_purpose"] += 1
                await self.ws.close()
                return
            if now >= next_pos:                                   # позиция: pos_rate сообщений в секунду
                next_pos = now + 1 / a.pos_rate * random.uniform(0.8, 1.2)
                self.life(now)
                self.walk()
                await self.send_pos()
            if self.fighter_of and now >= next_hit:               # удар: ~1,5 в секунду
                next_hit = now + 0.66
                seq += 1
                dmg = 1 + seq % 150                     # не выше серверного предела урона для 20 ур.
                # удар узнаём по номеру hid (сервер пересылает его жертве). Раньше ключом был урон: значения повторяются,
                # а часть ударов сервер законно отбрасывает (жертва «мертва») — и полученный удар сопоставлялся с давним
                # отправленным с тем же уроном: p95 «7 секунд», которых не было
                hid = f"{self.uid}:{seq}"
                self.stats.mark(("pvp", hid))
                self.stats.counts["pvp_sent"] += 1
                await self.ws.send_str(json.dumps({"t": "pvp", "to": self.fighter_of, "dmg": dmg, "hid": hid}))
            if self.fighter_of and now >= next_skill:             # умение по сопернику — не чаще перезарядки (6–9 с)
                next_skill = now + random.uniform(6, 9)
                seq += 1
                hid = f"{self.uid}:{seq}"
                self.stats.mark(("pvp", hid))
                self.stats.counts["pvp_skill_sent"] += 1
                await self.ws.send_str(json.dumps({"t": "pvp", "to": self.fighter_of, "dmg": random.randint(100, 300), "hid": hid,
                                                   "skill": True, "crit": random.random() < 0.2}))
                await self.cast(self.x + 150, self.y)
            if self.entered and not self.dead and self.loc == self.home and now >= next_act:
                if self.role == "pve":
                    next_act = now + random.uniform(0.6, 1.0)
                    await self.pve_step(now)
                elif self.role == "boss":
                    next_act = now + random.uniform(0.8, 1.2)
                    await self.boss_step(now)
            if self.role in ("pve", "boss") and self.entered and not self.dead and self.loc == self.home and now >= next_skill:
                next_skill = now + random.uniform(5, 10)          # умение по мобу или боссу
                await self.cast(*(WB_XY if self.role == "boss" else (self.x + 60, self.y)))
            if now >= burst_at:                                   # все разом применяют умение (--skill-burst)
                burst_at += a.skill_burst
                if self.entered and not self.dead:
                    self.stats.counts["burst_casts"] += 1
                    await self.cast(self.x + 80, self.y)
            if now >= next_chat:                                  # мировой чат: суммарно chat_rate в секунду
                next_chat = now + a.players / a.chat_rate * random.uniform(0.7, 1.3)
                seq += 1
                token = f"lt:{self.uid}:{seq}"
                self.stats.mark(("chat", token))
                await self.ws.send_str(json.dumps({"t": "chat", "ch": "world", "text": token, "cid": token}))
            if now >= next_dm and self.roster:                    # личные: суммарно dm_rate в секунду
                next_dm = now + a.players / a.dm_rate * random.uniform(0.7, 1.3)
                other = random.choice(self.roster)
                if other is not self:
                    seq += 1
                    token = f"dm:{self.uid}:{seq}"
                    self.stats.mark(("dm", token))
                    await self.ws.send_str(json.dumps({"t": "chat", "ch": "dm", "text": token, "to": other.nick, "to_uid": other.uid}))
            await asyncio.sleep(0.02)

    async def send_pos(self):
        """pos как у игры; заявки на убийство едут в нём же (mk + номер пачки kn), ответ — kres с тем же номером."""
        msg = {"t": "pos", "loc": self.loc, "x": round(self.x, 1), "y": round(self.y, 1), "ang": 0.5, "aim": 0.5,
               "moving": True, "dead": self.dead, "nick": self.nick, "fac": "aegis", "lvl": 20, "hp": max(0, self.hp),
               "mhp": self.mhp, "cp": 100, "mcp": 100, "bm": 1000, "eq": {"weapon": 1}, "wpn": "gun", "cls": "guard"}
        if self.kills and self.entered:
            self.kn += 1
            msg["mk"], msg["kn"] = self.kills[:40], self.kn
            self.kills = self.kills[40:]
            self.stats.mark(("kres", self.uid, self.kn))
            self.stats.counts["kill_claims"] += len(msg["mk"])
        await self.ws.send_str(json.dumps(msg))
        self.entered = True

    def walk(self):
        """Шаг движения: к цели (не быстрее 120 px за сообщение) или блуждание рядом со своим местом."""
        if self.fighter_of or self.dead:
            return
        if self.target:
            tx, ty = self.target
            d = math.hypot(tx - self.x, ty - self.y)
            if d <= 120:
                self.x, self.y, self.target = tx, ty, None
            else:
                self.x += (tx - self.x) / d * 120
                self.y += (ty - self.y) / d * 120
            return
        self.x = min(7900, max(50, self.x + random.uniform(-40, 40)))
        self.y = min(7900, max(50, self.y + random.uniform(-40, 40)))
        if self.anchor and self.loc == self.home:
            ax, ay = self.anchor
            self.x = min(ax + self.span, max(ax - self.span, self.x))
            self.y = min(ay + self.span, max(ay - self.span, self.y))

    def life(self, now):
        """Смерть и возрождение, как в игре: погибший лежит ~5 с, возрождается в ангаре с полной прочностью
        и через 3–6 с идёт обратно в свою локацию."""
        if self.role == "pvp":
            # сервер не пустил в PvP-локацию (loc_fix: «в бою не покинуть» — вторая вкладка того же игрока
            # ещё в бою) — через 10 с снова к своей паре, как игрок, который заходит заново
            if self.loc != self.home and now >= self.back_at:
                self.go(self.home)
            return
        if self.role not in ("pve", "boss"):
            return
        if not self.dead and self.hp <= 0:
            self.dead, self.dead_at, self.hp, self.target = True, now, 0, None
            self.stats.counts["deaths"] += 1
            self.forget_marks()
        elif self.dead and now - self.dead_at >= 5:
            self.dead, self.hp, self.pots = False, self.mhp, 3
            self.go("lobby")
            self.back_at = now + random.uniform(3, 6)
            self.stats.counts["respawns"] += 1
        elif not self.dead and self.loc == "lobby" and self.home != "lobby" and now >= self.back_at:
            self.go(self.home)

    def hurt(self, dmg):
        """Получен урон; при малой прочности бот пьёт зелье (зелья считает телефон — сервер видит рост прочности)."""
        self.hp -= dmg
        if 0 < self.hp < self.mhp * 0.3 and self.pots and random.random() < 0.5:
            self.pots -= 1
            self.hp = self.mhp
            self.stats.counts["potions"] += 1

    def cur_mob(self, now):
        for _ in range(len(self.mobs)):
            i = self.mobs[self.mob_i % len(self.mobs)]
            if self.mob_dead.get(i, 0) <= now:
                return i
            self.mob_i += 1
        return None

    async def pve_step(self, now):
        """Бой с общим мобом: моб гонится за ботом (mctl) и бьёт его (mpos: число замахов растёт), бот бьёт моба (mhit)."""
        i = self.cur_mob(now)
        if i is None:
            return
        swing = random.random() < 0.6
        self.swings += swing
        await self.ws.send_str(json.dumps({"t": "mctl", "loc": self.loc, "i": [i]}))
        await self.ws.send_str(json.dumps({"t": "mpos", "loc": self.loc, "m": [[i, round(self.x + 60, 1), round(self.y, 1), 3.1, self.swings]]}))
        key = ("mh", self.uid, self.loc, i)
        if key not in self.stats.sent:
            self.stats.mark(key)                                  # от удара до новой прочности моба (mhp)
        self.stats.counts["mob_hits"] += 1
        await self.ws.send_str(json.dumps({"t": "mhit", "loc": self.loc, "h": [[i, mob_type(self.loc, i), random.randint(6, 14)]]}))
        if swing:
            self.hurt(random.randint(4, 10))

    async def boss_step(self, now):
        """Удар по мировому боссу или подбор его добычи."""
        if self.pick and not self.target:
            self.stats.counts["wb_pick_sent"] += 1
            await self.ws.send_str(json.dumps({"t": "wbpick", "id": self.pick}))
            self.loot.pop(self.pick, None)
            self.pick = None
            self.aim_loot()
            return
        if self.target or self.wb_hp == 0:
            return
        if math.hypot(self.x - WB_XY[0], self.y - WB_XY[1]) > WB_REACH:
            return
        key = ("wb", self.uid)
        if key not in self.stats.sent:
            self.stats.mark(key)                                  # от удара до новой прочности босса у бота (wb)
        self.stats.counts["wb_hits"] += 1
        await self.ws.send_str(json.dumps({"t": "wbhit", "dmg": random.randint(30, 90)}))

    def aim_loot(self):
        """К ближайшей кучке добычи босса."""
        if self.role != "boss" or self.dead or self.loc != WB_LOC or not self.loot:
            return
        lid, (lx, ly) = min(self.loot.items(), key=lambda kv: math.hypot(kv[1][0] - self.x, kv[1][1] - self.y))
        self.pick, self.target = lid, (lx, ly)

    async def cast(self, tx, ty, skill=None):
        """Эффект умения для соседей (sfx). Число в надписи — метка, по ней сосед узнаёт этот эффект."""
        self.sid += 1
        key = str((self.n % 999 + 1) * 10000 + self.sid % 10000)
        self.stats.mark(("sfx", key))
        self.stats.counts["sfx_sent"] += 1
        await self.ws.send_str(json.dumps({"t": "sfx", "s": skill or random.choice(GUARD_SKILLS),
                                           "f": [["r", round(tx), round(ty), 140, 0.5, "#5FD4E8"]],
                                           "x": [[round(tx), round(ty - 30), key, "#FFD24A"]]}))

    async def reader(self):
        record = not self.slow                   # задержки медленных клиентов в SLO не входят
        while True:
            if self.slow:
                await asyncio.sleep(random.uniform(0.5, 1.5))     # «плохая сеть»: читаем пачками
            msg = await self.ws.receive()
            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                return
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            self.stats.counts["msgs_in"] += 1
            self.stats.counts["bytes_in"] += len(msg.data)
            d = json.loads(msg.data)
            t = d.get("t")
            if t in ("players", "pd"):
                self.stats.counts["snapshots"] += 1
            elif t == "chat":
                m = d.get("m") or {}
                text = m.get("text", "")
                if m.get("ch") == "world" and m.get("uid") != str(self.uid):
                    self.stats.got("chat_world", ("chat", text), record)
                elif m.get("ch") == "dm" and m.get("uid") != str(self.uid):
                    self.stats.got("chat_dm", ("dm", text), record)
            elif t == "pvp_hit":
                if d.get("skill"):
                    self.stats.got("pvp_skill", ("pvp", d.get("hid")), record)
                    self.stats.counts["pvp_skill_got"] += 1
                else:
                    self.stats.got("pvp_hit", ("pvp", d.get("hid")), record)
                self.stats.counts["pvp_got"] += 1
                self.hits_taken += 1
                if self.hits_taken % 30 == 0:                     # иногда «умираем» — проверяем запись итога боя в базу
                    await self.ws.send_str(json.dumps({"t": "pvp_dead", "by": d.get("from")}))
            elif t in ("pvp_kill", "pvp_died"):
                self.stats.counts[t] += 1
            else:
                await self.on_world(t, d, record)

    async def on_world(self, t, d, record):
        """Мобы, босс, умения соседей, поправки сервера."""
        now = time.time()
        if t == "mhp" and d.get("loc") == self.loc:
            for row in d.get("u") or []:
                self.stats.got("mob_hit", ("mh", self.uid, self.loc, row[0]), record)
        elif t == "mdie" and d.get("loc") == self.loc:
            i = d.get("i")
            self.stats.got("mob_hit", ("mh", self.uid, self.loc, i), False)     # удар ушёл в смерть, не в mhp
            if i in self.mobs:
                self.mob_dead[i] = now + 10
                self.mob_i += 1
            if d.get("by") == self.uid:                           # лут и опыт — нам: заявка на убийство в следующем pos
                self.stats.counts["mob_kills"] += 1
                self.kills.append({"mob": mob_type(self.loc, i), "loc": self.loc, "iid": d.get("iid")})
        elif t == "mres" and d.get("loc") == self.loc:
            self.mob_dead.pop(d.get("i"), None)
        elif t == "mstate" and d.get("loc") == self.loc:
            for i, sec in d.get("dead") or []:
                self.mob_dead[i] = now + float(sec)
        elif t == "kres":
            self.stats.got("kill_loot", ("kres", self.uid, d.get("n")), record)
            self.stats.counts["kres"] += 1
            self.stats.counts["drops"] += len(d.get("drops") or [])
        elif t == "sfx":
            self.stats.counts["sfx_got"] += 1
            for x in d.get("x") or []:
                if isinstance(x, list) and len(x) > 2:
                    self.stats.got("skill_fx", ("sfx", x[2]), record)
        elif t == "wb":
            hp = d.get("hp")
            if self.role == "boss" and isinstance(hp, int):
                if self.wb_hp is not None and hp < self.wb_hp:
                    self.stats.got("wb_update", ("wb", self.uid), record)
                self.wb_hp = hp if d.get("active") else 0
        elif t == "wbaoe" and self.role == "boss" and self.loc == WB_LOC and not self.dead:
            self.stats.counts["wb_aoe"] += 1
            if math.hypot(d.get("x", 0) - self.x, d.get("y", 0) - self.y) <= d.get("r", 110):
                self.hurt(random.randint(60, 140))                 # не успел отойти из круга
        elif t == "wbloot" and self.role == "boss":
            self.loot = {str(it["id"]): (it["x"], it["y"]) for it in d.get("items") or [] if isinstance(it, dict)}
            if self.loot and not self.pick:
                self.stats.counts["wb_loot_seen"] += 1
                self.aim_loot()
        elif t == "wbrm":
            self.loot.pop(str(d.get("id")), None)
            if self.pick == str(d.get("id")):                     # кто-то подобрал раньше
                self.pick, self.target = None, None
                self.aim_loot()
        elif t == "wbgot":
            self.stats.counts["wb_got"] += 1
        elif t == "loc_fix":                                      # сервер не пустил в локацию / вернул
            self.stats.counts["loc_fix"] += 1
            self.loc, self.x, self.y = d.get("loc", self.loc), d.get("x", self.x), d.get("y", self.y)
            self.back_at, self.target = now + 10, None
            if self.counts_first("loc_fix"):
                print(f"[{self.nick}] loc_fix: {d.get('text')}")
        elif t == "pos_fix":                                      # скорость или точка входа не прошли проверку
            self.stats.counts["pos_fix"] += 1
            self.x, self.y = d.get("x", self.x), d.get("y", self.y)

    def counts_first(self, key):
        return self.stats.counts[key] <= 3

    def forget_marks(self):
        """Удары по мобу и боссу, ответ на которые уже не придёт (погиб, переподключился): иначе следующий ответ
        сопоставится с давним ударом и даст ложную «задержку»."""
        for k in [k for k in self.stats.sent if len(k) > 1 and k[0] in ("mh", "wb") and k[1] == self.uid]:
            self.stats.sent.pop(k, None)


async def http_load(args, session, stop_at, stats):
    """Фон: сохранения, рейтинг PvP, инвентарь (/api/items/state — что открывает окно инвентаря)
    и сдача сюжетных квестов квестодателю (/api/quests/claim) — их выполняют фармящие боты."""
    async def post(path, body, kind):
        t0 = time.perf_counter()
        out = None
        try:
            async with session.post(args.http_url + path, json=body, timeout=aiohttp.ClientTimeout(total=10)) as r:
                raw = await r.read()
                stats.counts[f"http_{r.status}"] += 1
                if r.status == 200:
                    try:
                        out = json.loads(raw)
                    except ValueError:
                        pass
        except Exception:
            stats.counts["http_error"] += 1
        stats.lat[kind].append((time.perf_counter() - t0) * 1000)
        return out

    story = {}                                       # uid -> номер следующего сюжетного квеста (сервер сообщает si)

    async def quest(n):
        uid = UID_BASE + n
        out = await post("/api/quests/claim", {"initData": init_data(args.bot_token, uid, f"lt{n:03d}"), "kind": "story",
                                               "idx": story.get(uid, 0)}, "http_quest")
        if out:
            stats.counts["quest_ok" if out.get("ok") else "quest_not_yet"] += 1
            if isinstance(out.get("si"), int):
                story[uid] = out["si"]

    # сервер принимает сохранение только с текущей эпохой данных (иначе 409 — нагрузки на запись не было бы)
    epoch = ""
    try:
        async with session.post(args.http_url + "/api/state/load", json={"initData": init_data(args.bot_token, UID_BASE, "lt000")},
                                timeout=aiohttp.ClientTimeout(total=10)) as r:
            epoch = (await r.json(content_type=None)).get("epoch", "")
    except Exception as e:
        print("не удалось узнать эпоху данных:", e)
    rates = [args.save_rate, args.top_rate, args.inv_rate, args.quest_rate if getattr(args, "pve_ns", None) else 0]
    total = sum(rates)
    if total <= 0:
        return
    while time.time() < stop_at:
        n = random.randrange(args.players)
        uid, nick = UID_BASE + n, f"lt{n:03d}"
        idata = init_data(args.bot_token, uid, nick)
        r = random.random() * total
        if r < rates[0]:
            asyncio.create_task(post("/api/state/save", {"initData": idata, "epoch": epoch, "data": {"S": {"level": 20, "name": nick}, "bm": 1000}}, "http_save"))
        elif r < rates[0] + rates[1]:
            asyncio.create_task(post("/api/pvp/top", {"initData": idata}, "http_pvp_top"))
        elif r < rates[0] + rates[1] + rates[2]:
            asyncio.create_task(post("/api/items/state", {"initData": idata}, "http_inventory"))
        else:
            asyncio.create_task(quest(random.choice(args.pve_ns)))
        await asyncio.sleep(1 / total)


async def start_boss(args, session):
    """Мировой босс вне расписания: его вызывает админ staging (ADMIN_IDS) — как кнопка в админке."""
    body = {"initData": init_data(args.bot_token, ADMIN_UID, "ltadmin"), "start": 1}
    try:
        async with session.post(args.http_url + "/api/wboss", json=body, timeout=aiohttp.ClientTimeout(total=15)) as r:
            st = await r.json(content_type=None)
    except Exception as e:
        print("Мировой босс: не удалось вызвать:", e)
        return False
    print(f"Мировой босс: активен={st.get('active')}, прочность {st.get('hp')}/{st.get('max')}")
    return bool(st.get("active"))


async def boss_killer(args, session, stats, at):
    """Админ staging добивает босса (админу bossguard урон не режет) — проверка раздачи добычи и её подбора ботами."""
    await asyncio.sleep(max(0, at - time.time()))
    try:
        ws = await session.ws_connect(args.ws_url, heartbeat=25, max_msg_size=0, timeout=10)
        await ws.send_str(json.dumps({"t": "auth", "initData": init_data(args.bot_token, ADMIN_UID, "ltadmin"), "proto": args.proto}))
        await ws.receive(timeout=10)
        await ws.send_str(json.dumps({"t": "pos", "loc": WB_LOC, "x": WB_XY[0], "y": WB_XY[1] + 80, "ang": 0, "aim": 0, "moving": False,
                                      "lvl": 1, "hp": 500, "mhp": 500, "cp": 100, "mcp": 100, "eq": {}, "wpn": "", "cls": "guard"}))
        await asyncio.sleep(1.5)
        await ws.send_str(json.dumps({"t": "wbhit", "dmg": WB_MAX_HP}))
        stats.counts["wb_kill_sent"] += 1
        await asyncio.sleep(3)
        await ws.close()
    except Exception as e:
        print("Добить босса не удалось:", e)


async def mass_drop(bots, stats, at):
    """Все боты разом теряют соединение и переподключаются (как после перезапуска прокси или сервера)."""
    await asyncio.sleep(max(0, at - time.time()))
    live = [b for b in bots if b.alive and not b.stuck]
    marks = {b: b.hellos for b in live}
    stats.counts["mass_dropped"] = len(live)
    stats.quiet.append((time.time(), time.time() + 60))
    print(f"Массовый обрыв: {len(live)} ботов разом рвут соединение")
    t0 = time.perf_counter()
    for b in live:
        b.leaving, b.pause = True, random.uniform(0, 2)
    await asyncio.gather(*(b.ws.close() for b in live), return_exceptions=True)
    back = 0
    while time.perf_counter() - t0 < 180:
        await asyncio.sleep(0.25)
        back = sum(1 for b in live if b.hellos > marks[b])
        if back == len(live):
            break
    stats.counts["mass_back"] = back
    stats.lat["mass_all_back"].append((time.perf_counter() - t0) * 1000)
    print(f"Массовый обрыв: вернулись {back}/{len(live)} за {time.perf_counter() - t0:.1f} с")


async def loop_lag(stats, stop_at):
    """Лаг самого теста: если он большой, замеры задержек завышены по вине генератора."""
    loop = asyncio.get_running_loop()
    while time.time() < stop_at:
        t0 = loop.time()
        await asyncio.sleep(0.1)
        stats.lat["tester_loop_lag"].append((loop.time() - t0 - 0.1) * 1000)


async def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--proto", type=int, default=2, choices=(1, 2), help="протокол мира: 2 — как в игре, 1 — старые полные списки")
    # в Railway тест запускается отдельным сервисом staging: адрес и подпись — из переменных (LT_URL, BOT_TOKEN)
    p.add_argument("--url", default=os.getenv("LT_URL", ""), help="адрес staging, например https://metalwar-staging.up.railway.app")
    p.add_argument("--bot-token", default=os.getenv("BOT_TOKEN", ""), help="BOT_TOKEN staging-сервера (им подписывается вход ботов)")
    p.add_argument("--steps", default=os.getenv("LT_STEPS", ""),
                   help="ступени через запятую, например 25,50,100 — прогоны по очереди (вместо --players)")
    p.add_argument("--worst", action="store_true", default=os.getenv("LT_WORST", "") == "1",
                   help="после ступеней — ещё худший случай: последняя ступень, все в одной локации")
    p.add_argument("--players", type=int, default=100)
    p.add_argument("--ramp", type=float, default=120, help="секунд на подключение всех ботов")
    p.add_argument("--duration", type=float, default=1500, help="секунд полной нагрузки после набора")
    p.add_argument("--pairs", type=int, default=20, help="сражающихся пар")
    p.add_argument("--pos-rate", type=float, default=1.0, help="pos в секунду на бота")
    p.add_argument("--chat-rate", type=float, default=10, help="сообщений мирового чата в секунду суммарно")
    p.add_argument("--dm-rate", type=float, default=10, help="личных сообщений в секунду суммарно")
    p.add_argument("--save-rate", type=float, default=5)
    p.add_argument("--top-rate", type=float, default=2)
    p.add_argument("--slow-share", type=float, default=0.1, help="доля ботов с плохой сетью")
    p.add_argument("--stuck", type=int, default=1, help="сколько ботов совсем перестают читать")
    p.add_argument("--one-loc", action="store_true", help="худший случай: все в одной локации")
    p.add_argument("--metrics-token", default=os.getenv("METRICS_TOKEN", ""), help="METRICS_TOKEN сервера, чтобы приложить его метрики")
    p.add_argument("--pve-share", type=float, default=float(os.getenv("LT_PVE_SHARE", "0.5")),
                   help="доля ботов вне PvP-пар, которые фармят мобов в поле (0 — никто)")
    p.add_argument("--wboss", type=int, default=int(os.getenv("LT_WBOSS", "0")),
                   help="сколько ботов бьют мирового босса (его вызывает админ staging LT_ADMIN_UID)")
    p.add_argument("--wboss-kill-at", type=float, default=float(os.getenv("LT_WBOSS_KILL_AT", "0")),
                   help="на какой секунде от старта админ добивает босса (0 — не добивать)")
    p.add_argument("--skill-burst", type=float, default=float(os.getenv("LT_SKILL_BURST", "0")),
                   help="раз в столько секунд все боты разом применяют умение (0 — выкл.)")
    p.add_argument("--churn-min", type=float, default=float(os.getenv("LT_CHURN_MIN", "0")),
                   help="каждый бот в среднем раз в столько минут сам выходит и через 2–8 с возвращается (0 — выкл.)")
    p.add_argument("--mass-drop-at", type=float, default=float(os.getenv("LT_MASS_DROP_AT", "0")),
                   help="на какой секунде от старта все боты разом рвут соединение и переподключаются (0 — выкл.)")
    p.add_argument("--inv-rate", type=float, default=1.0, help="открытий инвентаря (HTTP) в секунду суммарно")
    p.add_argument("--quest-rate", type=float, default=0.5, help="сдач квестов (HTTP) в секунду суммарно")
    p.add_argument("--no-reconnect", dest="reconnect", action="store_false",
                   help="не переподключаться после обрыва (по умолчанию боты переподключаются, как игра)")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out", default="loadtest-report.json")
    args = p.parse_args()
    if not args.url or not args.bot_token:
        sys.exit("нужны --url и --bot-token (или переменные LT_URL и BOT_TOKEN)")
    base = args.url.rstrip("/")
    if not await only_staging(base, args.bot_token):
        sys.exit(2)
    if not args.steps:
        await run_step(args)
        return
    import copy
    plan = [(int(n), False) for n in args.steps.split(",") if n.strip()]
    if args.worst and plan:
        plan.append((plan[-1][0], True))
    rows = []
    for n, one in plan:
        a = copy.copy(args)
        a.players, a.one_loc, a.out = n, one or args.one_loc, f"loadtest-{n}{'-one' if one else ''}.json"
        rows.append(await run_step(a))
        await asyncio.sleep(20)                       # сервер «остывает» между ступенями
    print("\n=== СВОДКА ===")
    for r in rows:
        print(r)


async def only_staging(base, bot_token):
    """Тест — только против staging: сервер сам говорит, какое он окружение (ENV_NAME). Против боевого — отказ."""
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(base + "/api/state/load", json={"initData": init_data(bot_token, UID_BASE, "lt000")},
                              timeout=aiohttp.ClientTimeout(total=15)) as r:
                env = (await r.json(content_type=None)).get("env")
    except Exception as e:
        print("Сервер недоступен:", e)
        return False
    if env != "staging":
        print(f"ОТКАЗ: сервер {base} — окружение «{env}», а не staging. Нагрузочный тест только для staging.")
        return False
    return True


async def run_step(args):
    random.seed(args.seed)
    base = args.url.rstrip("/")
    args.http_url = base
    args.ws_url = base.replace("https://", "wss://").replace("http://", "ws://") + "/ws"

    stats = Stats()
    conn = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=conn) as session:
        bots = []
        for n in range(args.players):
            bots.append(Bot(n, args, stats, session, None))
        for b in bots:
            b.roster = bots
        for i in range(min(args.pairs, args.players // 2)):              # пары бойцов стоят рядом в PvP-локации
            a, b = bots[2 * i], bots[2 * i + 1]
            a.loc = b.loc = a.home = b.home = PVP_LOC
            a.role = b.role = "pvp"
            a.x, a.y = 300 + (i % 10) * 600, 300 + (i // 10) * 600
            b.x, b.y = a.x + 150, a.y
            a.fighter_of, b.fighter_of = b.uid, a.uid
        others = bots[2 * min(args.pairs, args.players // 2):]
        boss_ok = args.wboss > 0 and await start_boss(args, session)
        nb = min(args.wboss, len(others)) if boss_ok else 0
        for b in others[:nb]:
            b.setup_role("boss")
        rest = others[nb:]
        npve = int(len(rest) * args.pve_share)
        for k, b in enumerate(rest[:npve]):
            b.setup_role("pve", k)
        args.pve_ns = [b.n for b in rest[:npve]]
        idle = rest[npve:]
        # «плохая сеть» и «зависшие» — сначала среди гуляющих: задержки фармящих и бойцов нужны в замерах
        pool = idle + [b for b in others if b not in idle]
        for b in pool[:int(len(bots) * args.slow_share)]:
            b.slow = True
        for b in (idle or others)[-args.stuck:] if args.stuck else []:
            b.stuck = True
        roles = defaultdict(int)
        for b in bots:
            roles[b.role] += 1
        print("Роли:", dict(roles))

        t_start = time.time()
        stop_at = t_start + args.ramp + args.duration
        args.burst_at = t_start + args.ramp + args.skill_burst if args.skill_burst > 0 else 0
        print(f"Старт: {args.players} ботов, набор {args.ramp:.0f} с, нагрузка {args.duration:.0f} с, "
              f"{'одна локация' if args.one_loc else 'разные локации'}")
        tasks = [asyncio.create_task(loop_lag(stats, stop_at)), asyncio.create_task(http_load(args, session, stop_at, stats))]
        if boss_ok and args.wboss_kill_at > 0:
            tasks.append(asyncio.create_task(boss_killer(args, session, stats, t_start + args.wboss_kill_at)))
        if args.mass_drop_at > 0:
            tasks.append(asyncio.create_task(mass_drop(bots, stats, t_start + args.mass_drop_at)))
        for i, b in enumerate(bots):
            tasks.append(asyncio.create_task(b.run(stop_at)))
            await asyncio.sleep(args.ramp / max(1, args.players))

        async def progress():
            while time.time() < stop_at:
                await asyncio.sleep(15)
                r = stats.report()
                online = sum(1 for b in bots if b.alive)
                print(f"[{int(time.time() - t_start):>5} с] в сети {online}, "
                      + ", ".join(f"{k} p95={v['p95']}" for k, v in r.items() if k in ("chat_world", "pvp_hit", "chat_dm")))
        tasks.append(asyncio.create_task(progress()))
        await asyncio.gather(*tasks, return_exceptions=True)

        server = None
        if args.metrics_token:
            try:
                async with session.get(base + "/metrics", headers={"X-Metrics-Token": args.metrics_token}) as r:
                    server = await r.json()
            except Exception as e:
                print("Метрики сервера недоступны:", e)

    report = {"args": {k: v for k, v in vars(args).items() if k != "bot_token"}, "latency_ms": stats.report(),
              "counts": dict(stats.counts), "close_codes": {str(k): v for k, v in stats.close_codes.items()}, "server": server,
              "minutes": {k: stats.minutes(k, t_start) for k in ("chat_world", "chat_dm", "pvp_hit", "kill_loot", "skill_fx")}}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    slo = {"chat_world": (200, 400), "chat_dm": (200, 400), "pvp_hit": (120, 250)}
    print("\n=== Итог ===")
    for k, (p95, p99) in slo.items():
        r = report["latency_ms"].get(k)
        if not r:
            print(f"{k}: нет данных")
            continue
        ok = r["p95"] <= p95 and r["p99"] <= p99
        print(f"{k}: n={r['n']} p50={r['p50']} p95={r['p95']} p99={r['p99']} мс  {'OK' if ok else 'НЕ ВЫПОЛНЕНО'} (цель p95≤{p95}, p99≤{p99})")
        if stats.quiet:
            v = stats.calm(k)
            print(f"   без минуты массового обрыва: n={len(v)} p95={stats.pct(v, 95)} p99={stats.pct(v, 99)} мс")
        bad = {m: x for m, x in stats.minutes(k, t_start).items() if x[1] is not None and x[1] > p99}
        if bad:
            print(f"   минуты с p99 выше цели (минута: n, p99, max): {bad}")
    c = stats.counts
    total = args.players
    print(f"подключились {c['connected']}/{total}, неожиданных разрывов {c['unexpected_close']} "
          f"(ожидаемо: {args.stuck} «зависших»), коды: {dict(stats.close_codes)}; "
          f"переподключились {c['reconnected']}, не смогли {c['reconnect_fail']}")
    extra = ("pvp_skill", "skill_fx", "mob_hit", "kill_loot", "wb_update", "ws_connect", "back_online", "mass_all_back",
             "http_inventory", "http_quest")
    for k in extra:
        r = report["latency_ms"].get(k)
        if r:
            print(f"{k}: n={r['n']} p50={r['p50']} p95={r['p95']} p99={r['p99']} max={r['max']} мс")
    if c["mob_hits"]:
        print(f"мобы: ударов {c['mob_hits']}, убито ботами {c['mob_kills']}, заявок {c['kill_claims']}, ответов kres {c['kres']}, "
              f"предметов в луте {c['drops']}; смертей {c['deaths']}, возрождений {c['respawns']}, зелий {c['potions']}; "
              f"квесты сданы {c['quest_ok']}, ещё не выполнены {c['quest_not_yet']}")
    if c["wb_hits"]:
        print(f"мировой босс: ударов {c['wb_hits']}, ударов по площади {c['wb_aoe']}, добито {c['wb_kill_sent']}, "
              f"кучек подобрано {c['wb_got']} (попыток {c['wb_pick_sent']})")
    print(f"умения: эффектов отправлено {c['sfx_sent']} (разом {c['burst_casts']}), получено соседями {c['sfx_got']}; "
          f"PvP-умений {c['pvp_skill_sent']} → дошло {c['pvp_skill_got']}")
    print(f"поправки сервера: loc_fix {c['loc_fix']}, pos_fix {c['pos_fix']}; сами вышли {c['leave_on_purpose']}, "
          f"вернулись после ухода/обрыва {c['reconnected']}"
          + (f"; массовый обрыв: вернулись {c['mass_back']}/{c['mass_dropped']}" if c["mass_dropped"] else ""))
    if server:
        sl_all = server.get("latency_ms", {})
        hs = sorted(((k, v) for k, v in sl_all.items() if k.startswith("ws.h.") and v.get("slow_all")),
                    key=lambda kv: -kv[1]["slow_all"])
        print("сервер, обработка сообщений ≥100 мс (тип: сколько из всех, max):",
              {k[5:]: f"{v['slow_all']}/{v['n_all']}, max {v['max_all']}" for k, v in hs[:10]} or "нет")
        print("сервер, база (p99 / max за всё время, мс):",
              {k: f"{v['p99']}/{v.get('max_all', v['max'])}" for k, v in sl_all.items() if k.startswith("sql")})
        cnt = server.get("counters", {})
        keys = [k for k in cnt if k.startswith(("mobguard.reject", "pveguard", "moveguard", "locguard", "boss.dmg_cut", "mobs.budget_cut",
                                                 "mobs.bad_type", "kill.", "pvp.skill", "sfx.drop", "ws.overflow", "ws.send_timeout", "http.limit"))]
        print("счётчики защиты и сбоев сервера:", {k: cnt[k] for k in sorted(keys)} or "нет")
    lag = report["latency_ms"].get("tester_loop_lag", {})
    print(f"генератор (сам тест): лаг цикла p99={lag.get('p99')} max={lag.get('max')} мс; принято сообщений {c['msgs_in']}, "
          f"{c['bytes_in'] / 1e6:.1f} МБ — если лаг большой, хвосты задержек может давать сам тест")
    if server:
        qw = server.get("latency_ms", {}).get("ws.queue_wait", {})
        print(f"сервер, ожидание в очереди отправки: p99={qw.get('p99')} max за всё время={qw.get('max_all')} мс")
    if lag.get("p99", 0) > 50:
        print(f"ВНИМАНИЕ: сам генератор лагает (p99 {lag['p99']} мс) — запусти его на машине помощнее или уменьши число ботов")
    if server:
        sl = server.get("latency_ms", {}).get("loop_lag", {})
        wt = server.get('latency_ms', {}).get('world.tick', {})
        print(f"сервер: event loop lag p99={sl.get('p99')} max за всё время={sl.get('max_all')} мс, "
              f"тик мира p99={wt.get('p99')} max={wt.get('max_all')} мс, зависаний цикла ≥1 с: "
              f"{server.get('counters', {}).get('loop.stall', 0)} (с работой процессора {server.get('counters', {}).get('loop.stall_cpu', 0)}, "
              f"без {server.get('counters', {}).get('loop.stall_nocpu', 0)}; стек — в логе сервера)")
        gcs = {k: f"n={v.get('n_all')} p99={v.get('p99')} max={v.get('max_all')}" for k, v in server.get("latency_ms", {}).items()
               if k.startswith("gc.gen")}
        print("сервер, сборка мусора (мс):", gcs or "нет данных", "; заморожено объектов:", server.get("gauges", {}).get("gc.frozen"))
    print(f"Полный отчёт: {args.out}")
    lat = report["latency_ms"]
    sl = (server or {}).get("latency_ms", {})
    return (f"{args.players:>4} ботов{' одна локация' if args.one_loc else ''}: подключились {c['connected']}/{total}, "
            f"разрывов {c['unexpected_close']}; " +
            ", ".join(f"{k} p95/p99 {lat[k]['p95']}/{lat[k]['p99']} мс" for k in ("chat_world", "chat_dm", "pvp_hit", "mob_hit", "kill_loot",
                                                                                     "skill_fx", "wb_update", "http_save") if k in lat) +
            (f"; сервер: lag p99 {sl.get('loop_lag', {}).get('p99')} мс, тик мира p99 {sl.get('world.tick', {}).get('p99')} мс" if server else ""))


if __name__ == "__main__":
    asyncio.run(main())
