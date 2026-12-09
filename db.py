import asyncio
import contextvars
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import Boolean, create_engine, event, inspect, literal, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy import exc as sa_exc

import metrics
from config import DB_URL

from models import Base
from config import env_int, env_float      # пустая переменная в Railway не роняет сервер

log = logging.getLogger("db")

# Если в Railway подключена PostgreSQL, она сама передаёт DATABASE_URL — тогда работаем с ней.
# Иначе — SQLite-файл на томе /data, как раньше.
PG_URL = os.getenv("DATABASE_URL", "").strip()
if not PG_URL and os.getenv("PGHOST") and os.getenv("PGPASSWORD"):
    # новые шаблоны PostgreSQL в Railway не создают DATABASE_URL — собираем адрес из PGHOST/PGUSER/…
    from urllib.parse import quote
    PG_URL = "postgresql://{}:{}@{}:{}/{}".format(quote(os.getenv("PGUSER", "postgres"), safe=""), quote(os.getenv("PGPASSWORD"), safe=""),
                                                   os.getenv("PGHOST"), os.getenv("PGPORT", "5432"), os.getenv("PGDATABASE", "railway"))
SQLITE_URL = DB_URL.replace("+aiosqlite", "")
IS_PG = PG_URL.startswith(("postgres://", "postgresql://"))

# Пул соединений. Значения стартовые — подбираются по метрикам /metrics (sql.*), а не «на всякий случай больше».
POOL_SIZE = env_int("DB_POOL_SIZE", 10)
MAX_OVERFLOW = env_int("DB_MAX_OVERFLOW", 10)
POOL_TIMEOUT = env_float("DB_POOL_TIMEOUT", 3)
STATEMENT_TIMEOUT_MS = env_int("DB_STATEMENT_TIMEOUT_MS", 5000)

if IS_PG:
    URL = PG_URL.replace("postgres://", "postgresql+psycopg2://", 1).replace("postgresql://", "postgresql+psycopg2://", 1)
    engine = create_engine(
        URL, pool_pre_ping=True, pool_size=POOL_SIZE, max_overflow=MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT, pool_recycle=1800,
        # зависший запрос не держит соединение вечно
        connect_args={"connect_timeout": 5, "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c lock_timeout=3000"},
    )
else:
    engine = create_engine(SQLITE_URL, connect_args={"check_same_thread": False, "timeout": 5},
                           pool_size=POOL_SIZE, max_overflow=MAX_OVERFLOW, pool_timeout=POOL_TIMEOUT)

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        # WAL: чтение не ждёт запись. Для разработки; под нагрузкой — только PostgreSQL.
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

_Session = sessionmaker(engine, expire_on_commit=False)

# Отдельные потоки для базы: запрос ждёт ответа PostgreSQL в потоке, а event loop
# в это время продолжает обслуживать чат, удары и heartbeat всех игроков.
#
# Очередь сессий (нагрузочный тест 09.12, 100 ботов на staging: через 10 минут сервер «умер» навсегда).
# Раньше потоков было ровно столько, сколько соединений, а соединение сессия брала прямо в потоке. При убийстве
# моба process_kills держит сессию и открывает вложенную (очки сезона, билет): 20 фармящих игроков — 40 соединений
# на пул в 20. Пул кончался, все потоки стояли по 3 с в ожидании соединения, а сессии, которые держали соединения,
# не могли даже закоммитить и закрыться — их шаги стояли в той же очереди потоков за новыми запросами. Очередь
# росла быстрее, чем рассасывалась (локально: 1570 запросов, ~40 минут без нагрузки), 20 соединений висели
# «idle in transaction», новые игроки не входили.
# Теперь сессия верхнего уровня до первого запроса занимает место в asyncio (не в потоке): мест — половина пула,
# вложенные сессии той же задачи идут без очереди и берут вторую половину. Потоки больше не ждут соединений,
# держатель соединения всегда может закоммитить и закрыться. Не дождалась места за DB_SLOT_WAIT — ошибка базы
# (как при недоступной базе), а не вечное ожидание.
TOTAL_CONN = POOL_SIZE + MAX_OVERFLOW
SESSION_SLOTS = max(1, TOTAL_CONN // 2 - 1)       # и ещё пара соединений — проверке /ready, бэкапам, ролям
SLOT_WAIT = env_float("DB_SLOT_WAIT", 10)
# Потоков меньше, чем соединений (staging 09.12, сторож event loop): 24 потока разом разбирали ответы удалённого
# PostgreSQL — компилятор SQLAlchemy, декодирование строк — и держали GIL; event loop, уже проснувшийся в poll,
# ждал своей очереди к GIL до 2,3 с, и всё — удары, чат, мобы — замирало. Ждать соединения поток больше не может
# (сессий не больше, чем соединений: SESSION_SLOTS + вложенные), поэтому 8 потоков хватает: запросы, ждущие
# поток, стоят в очереди исполнителя, а не держат GIL.
DB_THREADS = max(2, env_int("DB_THREADS", 8))
_db_pool = ThreadPoolExecutor(max_workers=DB_THREADS, thread_name_prefix="db")
_inflight = 0
_slots = None
_slot_owner = contextvars.ContextVar("db_slot_owner", default=None)     # задача, чья сессия держит место


def _sem():
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(SESSION_SLOTS)
    return _slots


def _done(fut):
    if not fut.cancelled():
        fut.exception()                       # ошибку закрытия уже записал run_db (sql.errors); не «потерянная»


async def run_db(fn, *args, label="sql"):
    """Выполнить синхронную функцию базы в потоке, с метриками."""
    global _inflight
    _inflight += 1
    metrics.gauge("sql.inflight", _inflight)
    t0 = asyncio.get_running_loop().time()
    try:
        return await asyncio.get_running_loop().run_in_executor(_db_pool, lambda: fn(*args))
    except Exception:
        metrics.inc("sql.errors")
        raise
    finally:
        _inflight -= 1
        metrics.observe(label, (asyncio.get_running_loop().time() - t0) * 1000)


def _buffered(result):
    """Забираем строки прямо в потоке базы, чтобы чтение результата не ходило в сеть из event loop."""
    try:
        if result.returns_rows:
            return result.freeze()()
    except Exception:
        pass
    return result


class AsyncLikeSession:
    """Прежний интерфейс (async with / await s.execute / s.add / await s.commit), но запросы
    выполняются в потоках базы и больше не блокируют event loop."""

    def __init__(self):
        self._s = _Session()
        self._used = False            # уже ходила в базу (есть соединение)
        self._slot = None             # место в очереди сессий (только у сессии верхнего уровня)

    async def __aenter__(self):
        return self

    async def _ready(self):
        """Перед первым запросом: место в очереди сессий (см. SESSION_SLOTS). Вложенная сессия той же задачи —
        без очереди: её внешняя уже держит место, и ждать его она не должна (иначе ждала бы саму себя)."""
        if self._used:
            return
        task = asyncio.current_task()
        if task is None or _slot_owner.get() is task:
            self._used = True
            return
        t0 = time.perf_counter()
        try:
            await asyncio.wait_for(_sem().acquire(), SLOT_WAIT)
            metrics.observe("sql.slot_wait", (time.perf_counter() - t0) * 1000)
        except asyncio.TimeoutError:
            metrics.inc("sql.slot_timeout")
            raise sa_exc.TimeoutError(f"очередь сессий базы: нет места за {SLOT_WAIT:g} с") from None
        self._used = True
        self._slot = _slot_owner.set(task)

    async def __aexit__(self, exc_type, *exc):
        s = self._s
        if not self._used:
            s.close()                 # в базу не ходила — соединения нет, закрывать в потоке нечего
            return

        def finish():
            if exc_type:
                s.rollback()          # при ошибке ничего не записываем наполовину
            s.close()
        # закрытие доводим до конца, даже если задачу отменили (игрок отключился посреди запроса): иначе
        # соединение так и осталось бы «idle in transaction», а место в очереди — занятым
        fut = asyncio.ensure_future(run_db(finish, label="sql.close"))
        fut.add_done_callback(_done)
        if self._slot is not None:
            try:
                _slot_owner.reset(self._slot)
            except ValueError:
                _slot_owner.set(None)  # сессии закрылись не в порядке открытия — место всё равно отдаём ниже
            self._slot = None
            fut.add_done_callback(lambda _f: _sem().release())
        await asyncio.shield(fut)

    async def execute(self, stmt, *args, **kw):
        await self._ready()
        s = self._s
        return await run_db(lambda: _buffered(s.execute(stmt, *args, **kw)), label="sql")

    async def scalar(self, stmt, *args, **kw):
        await self._ready()
        s = self._s
        return await run_db(lambda: s.scalar(stmt, *args, **kw), label="sql")

    async def get(self, entity, ident):
        await self._ready()
        s = self._s
        return await run_db(lambda: s.get(entity, ident), label="sql")

    def add(self, obj):
        self._s.add(obj)

    def add_all(self, objs):
        self._s.add_all(objs)

    async def delete(self, obj):
        await self._ready()
        s = self._s
        await run_db(lambda: s.delete(obj), label="sql")

    async def flush(self):
        await self._ready()
        await run_db(self._s.flush, label="sql")

    async def commit(self):
        await self._ready()
        await run_db(self._s.commit, label="sql.commit")

    async def rollback(self):
        if not self._used:
            self._s.rollback()        # соединения нет — откатывать в базе нечего
            return
        await run_db(self._s.rollback, label="sql")


def SessionLocal():
    return AsyncLikeSession()


def migrate_sqlite_to_pg():
    """Один раз переносит все таблицы из старого SQLite-файла в PostgreSQL."""
    path = SQLITE_URL.replace("sqlite:///", "", 1)
    if not IS_PG or not os.path.exists(path):
        return
    with engine.begin() as pg:
        done = pg.execute(text("SELECT value FROM meta WHERE key = 'migrated_from_sqlite'")).first()
        if done:
            return
    old = create_engine(SQLITE_URL)
    old_tables = set(inspect(old).get_table_names())
    moved = 0
    with old.connect() as src, engine.begin() as dst:
        for table in Base.metadata.sorted_tables:
            if table.name not in old_tables:
                continue
            if dst.execute(select(table).limit(1)).first():
                continue                                   # в новой базе уже есть данные — не трогаем
            cols = {c["name"] for c in inspect(old).get_columns(table.name)}
            rows = [dict(r._mapping) for r in src.execute(text(f'SELECT * FROM "{table.name}"'))]
            rows = [{k: v for k, v in r.items() if k in cols and k in table.c} for r in rows]
            bools = [c.name for c in table.c if isinstance(c.type, Boolean)]
            for r in rows:                                 # SQLite хранит 0/1, PostgreSQL ждёт true/false
                for b in bools:
                    if b in r and r[b] is not None:
                        r[b] = bool(r[b])
            if rows:
                dst.execute(table.insert(), rows)
                moved += len(rows)
            # счётчики автонумерации продолжают с последнего номера
            if "id" in table.c and table.c.id.autoincrement and rows:
                dst.execute(text(f"SELECT setval(pg_get_serial_sequence('\"{table.name}\"', 'id'), (SELECT COALESCE(MAX(id), 1) FROM \"{table.name}\"))"))
        dst.execute(text("INSERT INTO meta (key, value) VALUES ('migrated_from_sqlite', '1')"))
    log.warning("Перенос SQLite → PostgreSQL завершён: %s строк", moved)


def _sql_literal(value):
    return str(literal(value).compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True}))


def add_missing_columns():
    """Добавляет в существующие таблицы колонки, которые появились в models.py после их создания.

    create_all создаёт только новые таблицы, а в старые колонки не дописывает — отсюда
    ошибки вида «no such column: game_saves.epoch». Данные не удаляются.
    """
    from config import DATA_EPOCH
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    added = 0
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in tables:
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                if col.primary_key:
                    # колонку первичного ключа так не добавить — нужна пересборка таблицы
                    log.error("Миграция: %s.%s входит в первичный ключ, автоматически не добавлена", table.name, col.name)
                    continue
                if col.name == "epoch":
                    # старые сохранения продолжают жить в текущей эпохе; для вайпа задай LEGACY_EPOCH=<старая эпоха>
                    value = os.getenv("LEGACY_EPOCH", DATA_EPOCH)
                elif col.default is not None and getattr(col.default, "is_scalar", False):
                    value = col.default.arg
                else:
                    value = None
                ddl = col.type.compile(dialect=engine.dialect)
                default = f" DEFAULT {_sql_literal(value)}" if value is not None else ""
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl}{default}'))
                if value is not None:
                    conn.execute(text(f'UPDATE "{table.name}" SET "{col.name}" = :v WHERE "{col.name}" IS NULL'), {"v": value})
                log.warning("Миграция: добавлена колонка %s.%s (значение для старых строк: %r)", table.name, col.name, value)
                added += 1
        for table in Base.metadata.sorted_tables:
            if table.name in tables:
                for idx in table.indexes:
                    idx.create(conn, checkfirst=True)
    return added


async def init_db():
    await run_db(Base.metadata.create_all, engine, label="sql.migrate")
    await run_db(add_missing_columns, label="sql.migrate")
    await run_db(migrate_sqlite_to_pg, label="sql.migrate")
    log.info("База данных: %s (пул %s+%s)", "PostgreSQL" if IS_PG else "SQLite", POOL_SIZE, MAX_OVERFLOW)
    # подсказка, почему не подключилась PostgreSQL (пароль из адреса в лог не пишем)
    if IS_PG:
        log.info("PostgreSQL: хост %s", PG_URL.split("@")[-1].split("/")[0])
    elif PG_URL:
        log.warning("DATABASE_URL задан, но это не адрес PostgreSQL (начинается с «%s…»). Нужно ${{Postgres.DATABASE_URL}}", PG_URL[:10])
    else:
        log.warning("DATABASE_URL пустой — сервер на SQLite. В Railway: Variables → DATABASE_URL = ${{Postgres.DATABASE_URL}} → Deploy")
    if not IS_PG and os.getenv("ENV_NAME", "production") == "production":
        log.warning("Боевой сервер на SQLite: при 100 игроках нужна PostgreSQL (подключи её в Railway)")


DB_START_WAIT = env_int("DB_START_WAIT", 300)       # сколько секунд ждать базу при старте


async def init_db_wait(max_wait=None, sleep=asyncio.sleep):
    """init_db, но если база ещё не поднялась — ждать её, а не падать сразу.

    Раньше сервер, стартовавший раньше Postgres (общий перезапуск Railway, обновление базы), падал на первом
    подключении; Railway перезапускает упавший сервис ограниченное число раз — и игра оставалась лежать.
    Теперь повтор с паузой 2, 4, 8… до 30 с, всего не дольше DB_START_WAIT; потом — ошибка, как раньше."""
    max_wait = DB_START_WAIT if max_wait is None else max_wait
    waited, pause = 0.0, 2.0
    while True:
        try:
            return await init_db()
        except (sa_exc.OperationalError, sa_exc.InterfaceError, OSError) as e:
            if waited + pause > max_wait:
                raise
            first = (str(e).strip().splitlines() or [""])[0][:200]       # первая строка — без адреса с паролем
            log.warning("База пока недоступна (%s: %s) — жду %.0f с (всего %.0f из %d)",
                        type(e).__name__, first, pause, waited, max_wait)
            await sleep(pause)
            waited += pause
            pause = min(pause * 2, 30.0)


async def db_ping(timeout=2.0):
    """Для /ready: база отвечает."""
    def ping():
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
    try:
        await asyncio.wait_for(run_db(ping, label="sql.ping"), timeout)
        return True
    except Exception:
        return False


def dispose():
    engine.dispose()
    _db_pool.shutdown(wait=False, cancel_futures=True)
