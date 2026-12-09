"""Итог PvP-боя не ловит взаимную блокировку базы: строки двух игроков меняются всегда по возрастанию tg_id.

Нагрузочный тест на staging (08.12): двое убивали друг друга одновременно, транзакции «убийца → жертва» брали
те же строки pvp_stats в обратном порядке — PostgreSQL отменял одну (deadlock detected), смерть и рейтинг терялись.
Код pvp.on_death выполняется по-настоящему, база и SQLAlchemy заменены записью порядка обращений.
Запуск: python -m unittest test_pvp_deadlock
"""
import asyncio
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parent / "pvp.py").read_text(encoding="utf-8")


class Col:
    def __init__(self, name):
        self.name = name

    def __eq__(self, other):
        return (self.name, other)

    def __add__(self, other):
        return self

    def __sub__(self, other):
        return self

    def __gt__(self, other):
        return self

    __hash__ = object.__hash__


class Stmt:
    def __init__(self, log):
        self.log, self.uid = log, None

    def where(self, cond):
        self.uid = cond[1]
        return self

    def values(self, **kw):
        self.kind = "kills" if "kills" in kw else "deaths"
        return self

    def returning(self, *a):
        return self

    def execution_options(self, **kw):
        return self


class Result:
    def first(self):
        return (0,)


class Session:
    def __init__(self, log):
        self.log = log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        self.log.append((stmt.kind, stmt.uid))
        return Result()

    async def commit(self):
        self.log.append(("commit", None))


class Row:
    rating, karma = 1000, 0


def run_death(killer_id, victim_id, log):
    PvpStat = type("PvpStat", (), {k: Col(k) for k in ("tg_id", "kills", "deaths", "rating", "pk", "karma")})
    created = []

    async def stat_of(s, uid):
        created.append(uid)
        return Row()

    ns = {"PvpStat": PvpStat, "update": lambda m: Stmt(log), "case": lambda *a, **k: 0, "time": __import__("time"),
          "SessionLocal": lambda: Session(log), "stat_of": stat_of, "flagged": lambda v: True, "_pair_t": {},
          "rating_allowed": lambda *a: True, "rating_change": lambda a, b: 10}
    code = SRC[SRC.index("async def on_death"):SRC.index("async def mob_killed")]
    exec(code, ns)
    killer = {"id": killer_id, "nick": "k", "lvl": 20}
    victim = {"id": victim_id, "nick": "v", "lvl": 20, "kr": 0}
    out = asyncio.run(ns["on_death"](victim, killer))
    return out, created


class FixedOrder(unittest.TestCase):
    def test_killer_lower_id(self):
        log = []
        out, created = run_death(5, 9, log)
        self.assertEqual(log, [("kills", 5), ("deaths", 9), ("commit", None)])
        self.assertEqual(created, [5, 9])
        self.assertEqual(out[0]["t"], "pvp_kill")

    def test_killer_higher_id_same_order(self):
        log = []
        run_death(9, 5, log)
        self.assertEqual(log, [("deaths", 5), ("kills", 9), ("commit", None)])      # раньше: kills 9, потом deaths 5

    def test_mutual_kill_takes_rows_in_same_order(self):
        a, b = [], []
        _, ca = run_death(5, 9, a)
        _, cb = run_death(9, 5, b)
        self.assertEqual([u for _, u in a if u], [u for _, u in b if u])          # обе транзакции: 5, потом 9
        self.assertEqual(ca, cb)


if __name__ == "__main__":
    unittest.main()
