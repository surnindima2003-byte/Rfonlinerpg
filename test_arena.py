"""Арена PvP 1×1 … 7×7 (решения владельца 19.12.2026): очередь и вызов, раунды до 2 побед (2 минуты, павший
выбывает до конца раунда), только рейтинг по формату и таблица лидеров, отдельная команда арены до 7 пилотов.

Запуск: python -m unittest test_arena
"""
import asyncio
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import arena

ROOT = Path(__file__).resolve().parent
GAME = (ROOT / "game.html").read_text(encoding="utf-8")
WEB = (ROOT / "webserver.py").read_text(encoding="utf-8")
T0 = 1_800_000_000.0


def info(lvl=30, dead=False):
    return {"lvl": lvl, "nick": "P", "dead": dead}


class Base(unittest.TestCase):
    def setUp(self):
        arena.teams.clear()
        arena.member_team.clear()
        for q in arena.queues.values():
            q.clear()
        arena.challenges.clear()
        arena.matches.clear()
        arena.match_of.clear()
        arena._pair_day.clear()
        arena._out.clear()
        self.loc = {}

    def where(self, uid):
        return self.loc.get(uid)

    def team(self, uids):
        lead = uids[0]
        for u in uids[1:]:
            self.assertIsNone(arena.team_invite(lead, u, T0))
            self.assertIsNone(arena.team_accept(u, arena.member_team[lead], T0))
        return arena.team_of(lead)

    def infos(self, uids, **kw):
        return {u: info(**kw) for u in uids}

    def enter_all(self, m):
        for u in m["teams"][0] + m["teams"][1]:
            self.loc[u] = m["loc"]

    def to_fight(self, m, now):
        """Все на арене → отсчёт → бой. Возвращает время начала боя."""
        self.enter_all(m)
        arena.tick(self.where, now=now)
        self.assertEqual(m["phase"], "count")
        now += arena.COUNT
        arena.tick(self.where, now=now)
        self.assertEqual(m["phase"], "fight")
        return now

    def kill_team(self, m, ti, now):
        for u in list(m["teams"][ti]):
            arena.on_dead(m["loc"], u, m["teams"][1 - ti][0], now)


class Teams(Base):
    def test_team_up_to_seven(self):
        t = self.team(list(range(1, 8)))
        self.assertEqual(len(t["members"]), 7)
        self.assertIn("7", arena.team_invite(1, 8, T0))

    def test_only_leader_invites_and_kicks(self):
        self.team([1, 2])
        self.assertIsNotNone(arena.team_invite(2, 3, T0))
        self.assertIsNotNone(arena.team_kick(2, 1))

    def test_invite_expires(self):
        arena.team_invite(1, 2, T0)
        tid = arena.member_team[1]
        self.assertEqual(arena.team_accept(2, tid, T0 + arena.INV_TTL + 1), "Приглашение устарело")

    def test_normal_party_is_separate(self):
        """Команда арены — отдельная от обычной пати (там по-прежнему до 4)."""
        self.assertIn("MAX_TEAM = 7", (ROOT / "arena.py").read_text(encoding="utf-8"))
        self.assertNotIn("import party", (ROOT / "arena.py").read_text(encoding="utf-8"))


class Queue(Base):
    def test_duel_match_and_rounds(self):
        ins = self.infos([1, 2])
        self.assertIsNone(arena.queue_join(1, 1, ins, {}, T0))
        self.assertIsNone(arena.queue_join(2, 1, ins, {}, T0))
        made = arena.matchmake(lambda u: True, T0)
        self.assertEqual(len(made), 1)
        m = made[0]
        self.assertTrue(arena.is_loc(m["loc"]))
        go = [p for k, u, p in arena.drain() if k == "msg" and p.get("ev") == "go"]
        self.assertEqual(len(go), 2)
        now = self.to_fight(m, T0 + 1)
        self.assertTrue(arena.can_hit(m["loc"], 1, 2))
        # раунд 1: синие побеждают
        arena.on_dead(m["loc"], 2, 1, now)
        self.assertEqual(m["score"], [1, 0])
        self.assertEqual(m["phase"], "break")
        self.assertFalse(arena.can_hit(m["loc"], 1, 2))      # между раундами не бьём
        now += arena.BREAK
        arena.tick(self.where, now=now)
        self.assertEqual(m["phase"], "count")
        self.assertEqual(m["alive"], {1, 2})                 # павший вернулся в следующем раунде
        resets = [a for a in arena.drain() if a[0] == "reset"]
        self.assertEqual({a[1] for a in resets}, {1, 2})
        now += arena.COUNT
        arena.tick(self.where, now=now)
        arena.on_dead(m["loc"], 2, 1, now)
        now += arena.BREAK
        arena.tick(self.where, now=now)
        self.assertEqual(m["phase"], "done")
        self.assertEqual(m["result"], 0)
        rate = [a for a in arena.drain() if a[0] == "rate"][0]
        self.assertEqual(rate[1], 1)
        self.assertGreater(rate[2][1][0], 0)
        self.assertEqual(rate[2][1][0], -rate[2][2][0])
        self.assertEqual((rate[2][1][1], rate[2][2][1]), ("w", "l"))
        now += arena.RESULT_STAY
        arena.tick(self.where, now=now)
        self.assertNotIn(m["loc"], arena.matches)
        self.assertEqual({a[1] for a in arena.drain() if a[0] == "home"}, {1, 2})

    def test_team_formats_need_exact_size(self):
        self.team([1, 2, 3])
        why = arena.queue_join(1, 2, self.infos([1, 2, 3]), {}, T0)
        self.assertIn("ровно 2", why)
        self.assertIsNone(arena.queue_join(1, 3, self.infos([1, 2, 3]), {}, T0))
        self.assertIsNotNone(arena.queue_join(2, 3, self.infos([1, 2, 3]), {}, T0))   # не лидер

    def test_level_gate_and_dead(self):
        self.assertIn(str(arena.MIN_LVL), arena.queue_join(1, 1, {1: info(lvl=5)}, {}, T0))
        self.assertIsNotNone(arena.queue_join(1, 1, {1: info(dead=True)}, {}, T0))

    def test_rating_window_widens(self):
        ins = self.infos([1, 2])
        arena.queue_join(1, 1, ins, {1: 1000}, T0)
        arena.queue_join(2, 1, ins, {2: 1400}, T0)
        self.assertEqual(arena.matchmake(lambda u: True, T0), [])
        self.assertEqual(len(arena.matchmake(lambda u: True, T0 + 121)), 1)

    def test_offline_drops_from_queue(self):
        arena.queue_join(1, 1, self.infos([1]), {}, T0)
        arena.matchmake(lambda u: False, T0)
        self.assertEqual(arena.queue_size(1), 0)

    def test_7x7(self):
        a, b = list(range(1, 8)), list(range(11, 18))
        self.team(a)
        self.team(b)
        ins = self.infos(a + b)
        self.assertIsNone(arena.queue_join(1, 7, ins, {}, T0))
        self.assertIsNone(arena.queue_join(11, 7, ins, {}, T0))
        m = arena.matchmake(lambda u: True, T0)[0]
        spawns = [p["spawn"] for k, u, p in arena.drain() if k == "msg" and p.get("ev") == "go"]
        self.assertEqual(len(spawns), 14)
        self.assertEqual(len({tuple(s) for s in spawns}), 14)      # никто не стоит в другом
        for x, y in spawns:
            self.assertTrue(0 < x < arena.W and 0 < y < arena.H)
        now = self.to_fight(m, T0 + 1)
        self.assertTrue(arena.allies(m["loc"], 1, 7))
        self.assertFalse(arena.can_hit(m["loc"], 1, 7))            # своих не бьём
        self.assertTrue(arena.can_hit(m["loc"], 1, 11))
        arena.on_dead(m["loc"], 11, 1, now)
        self.assertFalse(arena.can_hit(m["loc"], 1, 11))           # павший выбыл до конца раунда
        self.assertEqual(m["phase"], "fight")
        self.kill_team(m, 1, now)
        self.assertEqual(m["score"], [1, 0])


class Rounds(Base):
    def duel(self):
        ins = self.infos([1, 2])
        arena.queue_join(1, 1, ins, {}, T0)
        arena.queue_join(2, 1, ins, {}, T0)
        return arena.matchmake(lambda u: True, T0)[0]

    def test_timeout_by_hp(self):
        m = self.duel()
        now = self.to_fight(m, T0)
        now += arena.ROUND_TIME
        arena.tick(self.where, hp_of=lambda u: 0.9 if u == 2 else 0.4, now=now)
        self.assertEqual(m["score"], [0, 1])

    def test_timeout_equal_is_draw_and_rounds_are_capped(self):
        m = self.duel()
        now = T0
        self.enter_all(m)
        for _ in range(arena.MAX_ROUNDS):
            arena.tick(self.where, now=now)
            now += arena.COUNT
            arena.tick(self.where, now=now)
            now += arena.ROUND_TIME
            arena.tick(self.where, now=now)
            now += arena.BREAK
        arena.tick(self.where, now=now)
        self.assertEqual(m["phase"], "done")
        self.assertIsNone(m["result"])
        rate = [a for a in arena.drain() if a[0] == "rate"][0]
        self.assertEqual(rate[2], {1: (0, "d"), 2: (0, "d")})

    def test_no_show(self):
        m = self.duel()
        self.loc[1] = m["loc"]
        arena.tick(self.where, now=T0 + arena.GATHER)
        self.assertEqual(m["phase"], "done")
        self.assertEqual(m["result"], 0)

    def test_leaver_loses(self):
        m = self.duel()
        now = self.to_fight(m, T0)
        self.loc[2] = "lobby"
        arena.tick(self.where, now=now + 1)
        self.assertEqual(m["score"], [1, 0])
        arena.tick(self.where, now=now + 1 + arena.BREAK)
        self.assertEqual(m["phase"], "done")
        self.assertEqual(m["result"], 0)

    def test_count_phase_no_hits(self):
        m = self.duel()
        self.enter_all(m)
        arena.tick(self.where, now=T0)
        self.assertEqual(m["phase"], "count")
        self.assertFalse(arena.can_hit(m["loc"], 1, 2))


class Challenge(Base):
    def test_duel_challenge(self):
        c, why = arena.challenge(1, 2, 1, self.infos([1, 2]), T0)
        self.assertIsNone(why)
        self.assertEqual(arena.state_for(2, T0)["challenges"][0]["id"], c["id"])
        m, why = arena.challenge_answer(1, c["id"], True, self.infos([1, 2]), {}, T0)
        self.assertIsNotNone(why)                                # отвечает вызванный, не вызвавший
        m, why = arena.challenge_answer(2, c["id"], True, self.infos([1, 2]), {}, T0 + 1)
        self.assertIsNone(why)
        self.assertTrue(m["challenge"])

    def test_team_challenge_goes_to_leader(self):
        self.team([1, 2])
        self.team([3, 4])
        ins = self.infos([1, 2, 3, 4])
        c, why = arena.challenge(1, 4, 2, ins, T0)                 # вызов любому из команды — отвечает лидер
        self.assertIsNone(why)
        self.assertEqual(c["ans"], 3)
        _, why = arena.challenge(1, 4, 3, ins, T0)
        self.assertIsNotNone(why)

    def test_challenge_expires_and_decline(self):
        c, _ = arena.challenge(1, 2, 1, self.infos([1, 2]), T0)
        m, why = arena.challenge_answer(2, c["id"], True, self.infos([1, 2]), {}, T0 + arena.CH_TTL + 1)
        self.assertIsNone(m)
        self.assertEqual(why, "Вызов устарел")
        c, _ = arena.challenge(1, 2, 1, self.infos([1, 2]), T0)
        m, why = arena.challenge_answer(2, c["id"], False, self.infos([1, 2]), {}, T0)
        self.assertEqual((m, why), (None, None))

    def test_self_and_busy(self):
        self.assertIsNotNone(arena.challenge(1, 1, 1, self.infos([1]), T0)[1])
        arena.queue_join(2, 1, self.infos([2]), {}, T0)
        self.assertIsNotNone(arena.challenge(1, 2, 1, self.infos([1, 2]), T0)[1])


class Rating(Base):
    def test_elo_bounds(self):
        self.assertEqual(arena.rating_change(1000, 1000), 12)
        self.assertEqual(arena.rating_change(1000, 2000), arena.RATING_K)
        self.assertEqual(arena.rating_change(2000, 1000), arena.RATING_MIN_GAIN)

    def test_farm_protection(self):
        m = {"fmt": 1, "teams": [[1], [2]], "rating": [1500, 1000]}
        self.assertFalse(arena.rating_allowed(m, 0, T0))           # слишком слабый соперник
        m["rating"] = [1000, 1000]
        got = [arena.rating_allowed(m, 0, T0) for _ in range(arena.PAIR_DAILY + 1)]
        self.assertEqual(got, [True] * arena.PAIR_DAILY + [False])
        self.assertTrue(arena.rating_allowed(m, 0, T0 + 86400))    # на следующие сутки — снова

    def test_store(self):
        """Итог боя в базе: рейтинг не ниже 0, победы/поражения/ничьи по формату."""
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        import webserver
        from models import ArenaStat, Base as DbBase
        tmp = tempfile.mkdtemp()
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp}/a.db")
        Session = async_sessionmaker(engine, expire_on_commit=False)
        old = webserver.SessionLocal
        webserver.SessionLocal = Session
        try:
            async def go():
                async with engine.begin() as c:
                    await c.run_sync(DbBase.metadata.create_all)
                await webserver.arena_apply(2, {7: (12, "w"), 8: (-12, "l")})
                await webserver.arena_apply(2, {8: (-2000, "l"), 7: (0, "d")})
                await webserver.arena_apply(3, {7: (5, "w")})
                async with Session() as s:
                    rows = (await s.execute(select(ArenaStat))).scalars().all()
                return {(r.tg_id, r.fmt): (r.rating, r.wins, r.losses, r.draws) for r in rows}
            got = asyncio.run(go())
        finally:
            webserver.SessionLocal = old
            asyncio.run(engine.dispose())
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(got[(7, 2)], (1012, 1, 0, 1))
        self.assertEqual(got[(8, 2)], (0, 0, 2, 0))
        self.assertEqual(got[(7, 3)], (1005, 1, 0, 0))


class Wiring(unittest.TestCase):
    def test_server(self):
        self.assertIn("LOCS |= set(arena.LOCS)", WEB)
        self.assertIn('"arena"', WEB[WEB.find("WS_TYPES"):WEB.find("WS_TYPES") + 2000])
        self.assertIn("arena.can_hit", WEB)                       # урон на арене — только по сопернику в раунде
        self.assertIn("arena.tick(", WEB)
        self.assertIn("/api/arena/top", WEB)
        self.assertNotIn("arena.SAFE", WEB)

    def test_no_economy(self):
        """Только рейтинг: арена не трогает GRAM, золото, опыт и предметы."""
        src = (ROOT / "arena.py").read_text(encoding="utf-8")
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", src, re.M))
        self.assertEqual(imports - {"os", "time", "math", "random", "__future__"}, set())
        for w in ("gram", "gold", "credit", "exp", "loot"):
            self.assertIsNone(re.search(rf"\b{w}\b", src, re.I), w)
        body = WEB[WEB.find("async def arena_apply"):WEB.find("def arena_where")]
        self.assertNotIn("GameSave", body)

    def test_guard_entry(self):
        import pvpguard
        self.assertEqual(pvpguard.ENTRY_PREFIX.get("pvp"), [(260, 550), (1540, 550)])

    def test_client(self):
        self.assertIn('id:"arena"', GAME)
        self.assertIn("pvparena", GAME)
        self.assertIn("function pvpArenaBuild", GAME)
        self.assertIn("function openArena", GAME)
        self.assertIn('id="arnHud"', GAME)
        self.assertNotIn('id:"3x3"', GAME)
        self.assertIn("function autoDir", GAME)                    # АВТО обходит колонны, а не упирается
        # ники и тексты игроков — только через esc()/textContent
        block = GAME[GAME.find("function renderArena"):GAME.find("function openArena")]
        for m in re.finditer(r"\$\{([^}]*nick[^}]*)\}", block):
            self.assertIn("esc(", m.group(1), m.group(0))

    def test_gold_not_mentioned(self):
        """Решение владельца: про запрет золота молодым аккаунтам в игре не говорим."""
        block = GAME[GAME.find("// ===== АРЕНА"):] if "// ===== АРЕНА" in GAME else GAME
        self.assertNotIn("60 дней", block)


if __name__ == "__main__":
    unittest.main()
