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

# тексты арены в том виде, в каком их собирает игра и присылает сервер (с числами и ником)
ARENA_SCREENS = [
    # табло, баннеры, отсчёт
    "Синие", "Красные", "вы", "3×3 · Раунд 2 · ", "3×3 · Раунд 2 · старт через 3", "3×3 · Раунд 2 окончен", "3×3 · Бой окончен", "3×3 · Ждём пилотов",
    "Покинуть бой", "Раунд 3", "Решающий раунд", "Матч-пойнт", "Бой через 5 с", "В бой!", "Раунд за вами", "Раунд за соперником", "Ничья раунда",
    "Все соперники выбыли", "Твоя команда выбыла", "Время вышло: живых больше у синих", "Время вышло: живых больше у красных",
    "Время вышло: у синих больше прочности", "Время вышло: у красных больше прочности", "Время вышло: поровну", "Арена 3×3", "Вы — синие", "Вы — красные",
    # лента и выбывший
    "покинул арену", "выбыл", "Выбыл", "до конца раунда", "Наблюдение:", "Команда ещё в бою", "Твоя команда выбыла — ждём итог раунда", "Ждём следующий раунд",
    "Синие: ", "Красные: ", "Последний удар", "Сбит: Bravo",
    # итог
    "Победа", "Поражение", "Ничья", "Соперники не пришли на арену — победа без боя", "Твоя команда не пришла на арену", "Соперники покинули бой",
    "Твоя команда покинула бой", "Раунды разделены поровну", "Победа в решающем раунде", "Сухая победа — 2 : 0", "Решающий раунд за соперниками",
    "Соперники взяли 2 раунда", "Арена 3×3 · вызов · 2:43 боя", "Арена 1×1 · рейтинговый бой · 0:58 боя", "ваша команда", "соперники",
    "Раунд 2 · по живым", "Раунд 3 · по прочности", "Раунд 4 · ничья", "Рейтинг 3×3", "Ничья — рейтинг не меняется",
    "Без рейтинга: соперники слабее вас на 400 и больше", "Рейтинг не снят: соперники сильнее вас на 400 и больше",
    "Без рейтинга: эти соперники сегодня уже давали его 3 раза", "Рейтинг не снят: вы сегодня уже встречались 3 раза", "Рейтинг не изменился",
    "Вы", "Соперник", "Ваша команда", "Соперники", "Сбил", "Пом.", "Выб.", "Урон", "вышел", "не пришёл", "29 ур.", "лучший",
    "В ангар", "Смотреть арену", "Возврат в ангар через 6 с", "Возвращаемся в ангар…", "Ещё бой 3×3", "Реванш", "Закрыть", "Вызов отправлен",
    "Встать в очередь снова может лидер команды",
    "Покинуть бой? Это поражение: рейтинг снимут, как за проигранный бой.",
    "Покинуть бой? Ты выбудешь до конца боя, команда продолжит без тебя. Если она проиграет, рейтинг снимут и с тебя.",
    # окно «Арена»
    "Арена PvP", "Бои 1×1 и команд до 7×7", "Победы", "Поражения", "Ничьи", "Команда арены · 1/3",
    "Для 3×3 нужна команда ровно из 3 пилотов. Позови пилотов ниже — команда создастся сама.", "Позвать пати", "Выйти из команды", "В очередь 3×3",
    "Нужно ровно 3 пилотов в команде", "Встать в очередь может только лидер команды", "Пилоты рядом",
    "Рядом никого. Вызвать можно и через рамку цели: коснись пилота → «Вызов».", "Вызов 3×3", "В команду", "Исключить", "лидер", "Как это работает",
    "Форматы 1×1 и команд 2×2 … 7×7, с 10 уровня",
    "Команда арены — до 7 пилотов, отдельно от обычной пати: делёж опыта и добычи не меняется",
    "Очередь подбирает соперников с близким рейтингом; можно вызвать пилота или команду того же размера",
    "Бой — раунды до 2 побед. Перед раундом — отсчёт 5 с на своей базе",
    "Павший выбывает до конца раунда; раунд выигрывает команда, у которой остались живые",
    "На раунд 2 минуты: время вышло — побеждает команда, у которой больше живых, при равенстве — у кого больше прочности",
    "Награда — рейтинг своего формата. Ремонт после боя бесплатный, кармы на арене нет",
    "Одни и те же соперники дают рейтинг не больше 3 раз в сутки",
    "Лучшие пилоты · 3×3", "В формате 3×3 ещё никто не сражался — стань первым", "Очередь", "Ищем соперников с близким рейтингом · 12 с",
    "Выйти из очереди", "Бой", "Идёт бой", "Ты на арене", "Сервер ведёт тебя на арену", "⚔ ", " вызывает на 2×2", "Принять", "Отклонить",
    "👥 ", " зовёт в команду (2/7)", "Вступить", "Арена открывается с 10 уровня", "3 в очереди", "Можно начать", "С 10 ур.", "В очереди 3×3",
    "Ищем соперников", "1×1 · 2×2 … 7×7 · рейтинг", "Рейтинг 1×1", "№ 3 в таблице", "Арена 3×3 · поиск ", "⚔ Вызов на арену", "👥 Команда арены",
    # уведомления
    "⚔ Бой найден: арена 3×3", "В очереди арены 3×3 — ищем соперников", "Nova зовёт в команду арены (2/7)", "Nova (ур. 30) вызывает на арену 2×2",
    "Арена работает в игре через бота", "Нет связи с сервером", "⚔ Вызов",
    "Это твоя команда", "Бой ещё не начался", "Раунд ещё не начался", "Раунд окончен", "Пилот выбыл до конца раунда",
    # ответы сервера
    "Бой на арене окончен", "Ты покинул бой на арене", "На арену попадают только участники боя", "В пати некого позвать",
    "Nova в бою с пилотами", "Nova в забеге «Сотрудничества»", "Nova в элитной зоне", "Nova уже на арене", "Nova в команде арены",
    "Nova вышел из команды арены", "Nova не принял приглашение в команду", "Вызов отправлен: Nova — ждём ответа 30 с", "Команда в очереди арены 3×3",
    "Не все пилоты в игре", "Нет такого формата", "Пилот не в игре", "Посреди боя команду не покинуть", "Посреди боя состав не меняется",
    "Приглашение отправлено: Nova", "Приглашения отправлены: 3", "Тебя исключили из команды арены",
    "Nova ещё не вернулся в ангар после гибели", "Nova: арена открывается с 10 уровня", "В команде уже 7 пилотов",
    "Все арены заняты — попробуйте через минуту", "Вызов не принят", "Вызов отклонён", "Вызов устарел",
    "Для 3×3 в команде нужно ровно 3 пилотов (сейчас 2)", "Для 3×3 собери команду арены из 3 пилотов", "Звать в команду может только её лидер",
    "Исключать из команды может только лидер", "Команда в очереди или в бою — сначала выйди из очереди", "Команда соперника изменилась",
    "Команда уже в очереди или в бою", "Кто-то уже в очереди или в бою", "Не все пилоты команды в игре", "Нельзя вызвать самого себя",
    "Ответить на вызов может только вызванный пилот или лидер команды", "Пилот уже в другой команде арены", "Приглашение устарело",
    "Сначала выйди из очереди", "Сначала выйди из своей команды арены", "Соперник уже в очереди или в бою", "Состав команды изменился",
    "Ты уже ждёшь ответа на вызов", "У этого пилота нет команды арены из 3 пилотов", "Уже в очереди или в бою", "Это твоя же команда",
    "Этот пилот уже в команде",
]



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


class MatchStats(Base):
    """Итог боя (рамка «Победа / Поражение»): кто сколько сбил, помог, выбыл, урон, рейтинг было → стало, раунды."""
    def duel3(self):
        a, b = [1, 2, 3], [11, 12, 13]
        self.team(a)
        self.team(b)
        ins = self.infos(a + b)
        arena.queue_join(1, 3, ins, {1: 1100, 2: 1000, 3: 900}, T0)
        arena.queue_join(11, 3, ins, {11: 1000, 12: 1000, 13: 1000}, T0)
        return arena.matchmake(lambda u: True, T0)[0]

    def test_kills_assists_damage(self):
        m = self.duel3()
        now = self.to_fight(m, T0)
        loc = m["loc"]
        arena.on_hit(loc, 2, 11, 300, now)
        arena.on_hit(loc, 1, 11, 500, now + 1)
        arena.on_hit(loc, 3, 11, 50, now - 30)                  # давно — не помощь
        arena.on_dead(loc, 11, 1, now + 2)
        st = m["st"]
        self.assertEqual((st[1]["k"], st[1]["dmg"]), (1, 500))
        self.assertEqual((st[2]["a"], st[2]["dmg"]), (1, 300))
        self.assertEqual(st[3]["a"], 0)
        self.assertEqual(st[11]["d"], 1)
        down = [a[2] for a in arena.drain() if a[0] == "msg" and a[2].get("ev") == "down"]
        self.assertTrue(down)
        self.assertEqual(down[0]["kf"], {"v": 11, "k": 1, "as": [2], "left": False})

    def test_no_damage_outside_fight_or_to_allies_counts(self):
        m = self.duel3()
        self.enter_all(m)
        arena.tick(self.where, now=T0)                           # отсчёт
        arena.on_hit(m["loc"], 1, 11, 999, T0)
        self.assertEqual(m["st"][1]["dmg"], 0)
        arena.on_hit(m["loc"], 1, 99, 999, T0)                    # чужой пилот — не в бою
        self.assertNotIn(99, m["st"])

    def test_last_hitter_gets_kill_when_server_did_not_see_the_blow(self):
        m = self.duel3()
        now = self.to_fight(m, T0)
        arena.on_hit(m["loc"], 3, 12, 200, now)
        arena.on_dead(m["loc"], 12, None, now + 1)               # смерть по позиции телефона
        self.assertEqual(m["st"][3]["k"], 1)

    def test_leaving_is_not_a_death_and_is_marked(self):
        m = self.duel3()
        now = self.to_fight(m, T0)
        arena.leave(13, now)
        self.assertEqual(m["st"][13]["d"], 0)
        kf = [a[2]["kf"] for a in arena.drain() if a[0] == "msg" and a[2].get("ev") == "down"][0]
        self.assertTrue(kf["left"])

    def test_end_view_has_everything_for_the_result_card(self):
        m = self.duel3()
        now = self.to_fight(m, T0)
        arena.on_hit(m["loc"], 1, 11, 120, now)
        self.kill_team(m, 1, now)                                # раунд 1 — синие всех сбили
        now += arena.BREAK
        arena.tick(self.where, now=now)
        now += arena.COUNT
        arena.tick(self.where, now=now)
        now += arena.ROUND_TIME
        arena.tick(self.where, hp_of=lambda u: 1.0 if u < 10 else 0.5, now=now)   # раунд 2 — по прочности
        self.assertEqual(m["hist"], [[0, "wipe"], [0, "hp"]])
        now += arena.BREAK
        arena.tick(self.where, now=now)
        end = [a[2] for a in arena.drain() if a[0] == "msg" and a[2].get("ev") == "end" and a[1] == 1][0]
        self.assertEqual((end["win"], end["team"], end["reason"]), (0, 0, "score"))
        me = next(c for c in end["teams"][0] if c["id"] == 1)
        self.assertEqual(me["r0"], 1100)
        self.assertGreater(me["dr"], 0)
        self.assertEqual(me["dmg"], 120)
        foe = next(c for c in end["teams"][1] if c["id"] == 11)
        self.assertEqual(foe["dr"], -me["dr"])
        self.assertGreaterEqual(end["dur"], arena.ROUND_TIME)
        self.assertIsNone(end["norate"])

    def test_no_rating_reason(self):
        m = {"fmt": 1, "teams": [[1], [2]], "rating": [1500, 1000]}
        arena.rating_allowed(m, 0, T0)
        self.assertEqual(m["norate"], "weak")
        m = {"fmt": 1, "teams": [[1], [2]], "rating": [1000, 1000]}
        for _ in range(arena.PAIR_DAILY + 1):
            arena.rating_allowed(m, 0, T0)
        self.assertEqual(m["norate"], "pair")

    def test_go_home_only_after_the_end(self):
        m = self.duel3()
        self.to_fight(m, T0)
        self.assertFalse(arena.go_home(1))
        m["phase"] = "done"
        self.assertTrue(arena.go_home(1))
        self.assertNotIn(1, arena.match_of)
        self.assertIn(("home", 1, m["loc"]), arena.drain())


class Translated(unittest.TestCase):
    def test_every_language(self):
        import test_i18n_content as ti
        res = ti.run_node(ARENA_SCREENS)
        for lang in ti.LANGS:
            russian = re.compile("[ыэъёЫЭЪЁ]" if lang == "uk" else "[А-Яа-яЁё]")
            with self.subTest(lang=lang):
                self.assertEqual([f"{s!r} → {t!r}" for s, t in zip(ARENA_SCREENS, res[lang]) if russian.search(t)], [])
        self.assertEqual(res["bad"], [])
        en = dict(zip(ARENA_SCREENS, res["en"]))
        self.assertEqual(en["Возврат в ангар через 6 с"], "Back to the hangar in 6 s")
        self.assertEqual(en["Вызов отправлен: Nova — ждём ответа 30 с"], "Challenge sent: Nova — waiting 30 s for an answer")

    def test_server_texts_are_listed(self):
        """Каждая фраза, которую игрок может получить от arena.py, есть в проверке перевода выше."""
        src = (ROOT / "arena.py").read_text(encoding="utf-8")
        body = "\n".join(l for l in src.split("\n") if not l.lstrip().startswith(('"""', "#")))
        for t in re.findall(r'(?:return|_msg\([^,]+,\s*\{[^}]*"text":)\s*f?"([^"{]*[А-Яа-яЁё][^"]*)"', body):
            probe = re.sub(r"\{[^}]*nick[^}]*\}", "Nova", t)
            probe = re.sub(r"\{[^}]+\}", "3", probe)
            self.assertTrue(any(probe == s or probe.replace("3×3", "2×2") == s for s in ARENA_SCREENS) or
                            re.sub(r"\d", "", probe) in {re.sub(r"\d", "", s) for s in ARENA_SCREENS}, probe)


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

    def test_result_card(self):
        """Рамка итога: герб, счёт, раунды, рейтинг было → стало, пилоты обеих команд, кнопки; поверх карточки гибели."""
        for f in ("function arnEndShow", "function arnCrest", "function arnEndTick", 'id="arnEnd"', "data-ae=\"home\"", "data-ae=\"again\"",
                  "data-ae=\"rematch\"", "ae-rounds", "ae-rate", "ae-bot"):
            self.assertIn(f, GAME)
        self.assertIn("arnEndShow(d)", GAME[GAME.find("function arnMsg"):GAME.find("function arnWhy")])
        z = re.search(r"\.arn-end\{[^}]*z-index:(\d+)", GAME)
        self.assertGreater(int(z.group(1)), 4)                     # выше карточки гибели (.death.show — 4)
        # ники — только через esc()
        block = GAME[GAME.find("function arnEndRender"):GAME.find("function arnEndTick")]
        for m in re.finditer(r"\$\{([^}]*nick[^}]*)\}", block):
            self.assertIn("esc(", m.group(1), m.group(0))

    def test_hidden_really_hides(self):
        """У табло и баннеров свой display: без правила [hidden] табло оставалось в ангаре после боя."""
        rule = re.search(r"([^}]*)\{display:none\}\s*/\* у них свой display", GAME)
        self.assertTrue(rule)
        for c in (".arn-hud[hidden]", ".arn-ban[hidden]", ".arn-cnt[hidden]"):
            self.assertIn(c, rule.group(1))

    def test_leaving_arena_repairs(self):
        body = GAME[GAME.find("function arnExit"):GAME.find("function arnExit") + 600]
        self.assertIn("S.hp = st.maxhp", body)
        self.assertIn('"arn", "mini"', body)

    def test_gold_not_mentioned(self):
        """Решение владельца: про запрет золота молодым аккаунтам в игре не говорим."""
        block = GAME[GAME.find("// ===== АРЕНА"):] if "// ===== АРЕНА" in GAME else GAME
        self.assertNotIn("60 дней", block)


if __name__ == "__main__":
    unittest.main()
