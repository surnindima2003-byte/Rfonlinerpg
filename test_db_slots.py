"""Очередь сессий базы (db.py): при нехватке соединений сервер не «умирает».

Нагрузочный тест 09.12 (100 ботов на staging): пул в 20 соединений кончился, все потоки базы стояли в ожидании
соединения, а сессии, которые их держали, не могли закоммитить и закрыться — 20 соединений «idle in transaction»,
очередь запросов росла, новые игроки не входили. Здесь — настоящий db.py на SQLite с пулом в 2 соединения:
вложенные сессии (как в process_kills), отмена задач посреди запроса (игрок отключился), сотни сессий разом.
Запуск: python -m unittest test_db_slots
"""
import asyncio
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    import sqlalchemy  # noqa: F401
    HAVE_SA = True
except ImportError:
    HAVE_SA = False


def fresh_db(tmp):
    """db.py заново, с пулом 2 + 0 и своим файлом SQLite (другие тесты могли подменить модули заглушками)."""
    env = {"DB_URL": f"sqlite+aiosqlite:///{tmp}/t.db", "DB_POOL_SIZE": "2", "DB_MAX_OVERFLOW": "0",
           "DB_POOL_TIMEOUT": "1", "DB_SLOT_WAIT": "5", "DATABASE_URL": "", "PGHOST": ""}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    mods = {m: sys.modules.pop(m, None) for m in ("db", "config", "models", "metrics")}
    try:
        db = importlib.import_module("db")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return db, mods


@unittest.skipUnless(HAVE_SA, "нужен SQLAlchemy (pip install -r requirements.txt)")
class Slots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db, self._mods = fresh_db(self.tmp)
        from sqlalchemy import text
        self.text = text

    def tearDown(self):
        self.db.engine.dispose()
        for m, mod in self._mods.items():
            sys.modules.pop(m, None)
            if mod is not None:
                sys.modules[m] = mod

    def checked_out(self):
        return self.db.engine.pool.checkedout()

    def test_sizes(self):
        self.assertEqual(self.db.TOTAL_CONN, 2)
        self.assertEqual(self.db.SESSION_SLOTS, 1)
        self.assertEqual(self.db._db_pool._max_workers, self.db.DB_THREADS)    # потоков — DB_THREADS (8), не по числу соединений

    def test_few_threads_many_connections(self):
        """Потоков меньше, чем сессий в работе: очередь исполнителя, а не ожидание соединения в потоке."""
        db, text = self.db, self.text
        db._db_pool._max_workers = 2

        async def one(i):
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                async with db.SessionLocal() as inner:
                    await inner.execute(text("SELECT 2"))
                await s.commit()
            return i

        async def main():
            return await asyncio.wait_for(asyncio.gather(*(one(i) for i in range(100))), 30)

        self.assertEqual(len(asyncio.run(main())), 100)
        self.assertEqual(self.checked_out(), 0)

    def test_many_sessions_with_nested_finish(self):
        """300 «убийств» разом, у каждого вложенная сессия — как process_kills → seasonpts/has_ticket."""
        db, text = self.db, self.text

        async def kill(i):
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                async with db.SessionLocal() as inner:              # вложенная — без очереди
                    await inner.execute(text("SELECT 2"))
                await asyncio.sleep(0)
                await s.commit()
            return i

        async def main():
            return await asyncio.wait_for(asyncio.gather(*(kill(i) for i in range(300))), 30)

        self.assertEqual(sorted(asyncio.run(main())), list(range(300)))
        self.assertEqual(self.checked_out(), 0)

    def test_cancel_mid_query_returns_connection(self):
        """Игрок отключился посреди запроса — задачу отменили; соединение и место всё равно возвращаются."""
        db, text = self.db, self.text

        async def slow():
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                await asyncio.sleep(10)                              # «ждёт» — тут её и отменят

        async def main():
            tasks = [asyncio.create_task(slow()) for _ in range(20)]
            await asyncio.sleep(0.5)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0.3)                                 # закрытие доводится в фоне
            async with db.SessionLocal() as s:                       # место свободно — новая сессия проходит
                return (await s.execute(text("SELECT 7"))).scalar()

        self.assertEqual(asyncio.run(main()), 7)
        self.assertEqual(self.checked_out(), 0)

    def test_slot_wait_gives_db_error_not_hang(self):
        """Место не освободилось за DB_SLOT_WAIT — ошибка базы (как при недоступной базе), а не вечное ожидание."""
        db, text = self.db, self.text
        db.SLOT_WAIT = 0.3
        from sqlalchemy import exc

        async def hold():
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                await asyncio.sleep(1.0)

        async def late():
            await asyncio.sleep(0.1)
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))

        async def main():
            return await asyncio.gather(hold(), late(), return_exceptions=True)

        res = asyncio.run(main())
        self.assertIsNone(res[0])
        self.assertIsInstance(res[1], exc.TimeoutError)
        self.assertEqual(self.checked_out(), 0)

    def test_child_task_takes_own_slot(self):
        """Задача, созданная внутри сессии, не считается вложенной: у неё своё место (контекст копируется)."""
        db, text = self.db, self.text
        order = []

        async def child():
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                order.append("child")

        async def main():
            async with db.SessionLocal() as s:
                await s.execute(text("SELECT 1"))
                t = asyncio.create_task(child())
                await asyncio.sleep(0.2)
                order.append("parent")                               # ребёнок ждёт места, пока родитель держит своё
            await t

        asyncio.run(main())
        self.assertEqual(order, ["parent", "child"])

    def test_unused_session_needs_no_slot(self):
        db = self.db

        async def main():
            async with db.SessionLocal() as s:
                s.add_all([])
            return db._sem()._value

        self.assertEqual(asyncio.run(main()), db.SESSION_SLOTS)


if __name__ == "__main__":
    unittest.main()
