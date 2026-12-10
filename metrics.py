"""Лёгкие метрики сервера без внешних зависимостей.

Счётчики, выборки задержек (p50/p95/p99 по последним N замерам) и задержка event loop.
Отдаются в JSON через /metrics (см. webserver.py), доступ по METRICS_TOKEN.
"""
import asyncio
import gc
import logging
import os
import sys
import threading
import time
import traceback
from collections import defaultdict, deque

log = logging.getLogger("metrics")

SAMPLES = 2048              # сколько последних замеров держим на каждую метрику

counters = defaultdict(int)             # имя -> число
gauges = {}                             # имя -> значение (последнее)
_samples = defaultdict(lambda: deque(maxlen=SAMPLES))   # имя -> deque миллисекунд
# за всё время работы, а не по последним SAMPLES замерам: редкие долгие обработки (хвост p99) иначе вытесняются
# из окна за минуту-две и в отчёте нагрузочного теста их уже не видно
SLOW_MS = 100
_total = defaultdict(int)               # имя -> сколько замеров всего
_peak = defaultdict(float)              # имя -> самый долгий
_slow = defaultdict(int)                # имя -> сколько замеров не короче SLOW_MS
started = time.time()


def inc(name, n=1):
    counters[name] += n


def gauge(name, value):
    gauges[name] = value


def observe(name, ms):
    _samples[name].append(ms)
    _total[name] += 1
    if ms > _peak[name]:
        _peak[name] = ms
    if ms >= SLOW_MS:
        _slow[name] += 1


class timer:
    """with metrics.timer("sql"): ...  — пишет длительность блока в миллисекундах."""
    __slots__ = ("name", "t0")

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc):
        observe(self.name, (time.perf_counter() - self.t0) * 1000)
        return False


def _pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    k = min(len(sorted_vals) - 1, int(round(p / 100 * (len(sorted_vals) - 1))))
    return round(sorted_vals[k], 2)


def summary():
    lat = {}
    for name, dq in list(_samples.items()):
        vals = sorted(dq)
        lat[name] = {"n": len(vals), "p50": _pct(vals, 50), "p95": _pct(vals, 95), "p99": _pct(vals, 99),
                     "max": round(vals[-1], 2) if vals else 0.0,
                     "n_all": _total[name], "max_all": round(_peak[name], 2), "slow_all": _slow[name]}
    return {"uptime_s": int(time.time() - started), "counters": dict(counters), "gauges": dict(gauges), "latency_ms": lat}


def brief(online=0):
    """Короткая сводка для панели отладки в игре (только админам и модераторам).

    Считает по последним 200 замерам, а не по всем 2048, чтобы ответ на пинг оставался дешёвым."""
    def p95(name):
        dq = _samples.get(name)
        if not dq:
            return 0.0
        tail = sorted(list(dq)[-200:])
        return _pct(tail, 95)

    def mx(name):
        dq = _samples.get(name)
        return round(max(list(dq)[-200:]), 2) if dq else 0.0

    out = {"lag": p95("loop_lag"), "lagx": mx("loop_lag"), "tick": p95("world.tick"), "on": int(online)}
    try:
        import resource
        out["mem"] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)   # пик памяти процесса, МБ (Linux)
    except Exception:
        pass
    return out


# Сторож event loop. Нагрузочный тест 09.12 (staging, 100 ботов): раз за прогон всё — удары, чат, мобы — замирало
# на 2–3 с разом, а по средним метрикам не видно, что держит цикл. Если цикл не просыпается дольше
# LOOP_WATCHDOG_MS, отдельный поток пишет в лог стек того, что сейчас выполняет поток цикла (и верхние строки
# других потоков: поток базы с тяжёлой работой держит GIL). Только имена файлов и строки кода — без данных.
WATCHDOG_MS = int(os.getenv("LOOP_WATCHDOG_MS", "1000") or 0)
WATCHDOG_LOG_EVERY = 10.0           # не чаще раза в 10 с — зависания подряд не забивают журнал
_beat = [time.monotonic(), time.process_time()]
_gc = {"start": 0.0, "gen": -1, "last": None}     # сборка мусора: идёт сейчас / последняя (поколение, мс, когда)


def _gc_cb(phase, info):
    """Каждая сборка мусора — в метрики gc.genN (мс): полная сборка (gen2) на большой куче останавливает всё."""
    if phase == "start":
        _gc["start"], _gc["gen"] = time.perf_counter(), info.get("generation", -1)
    elif _gc["start"]:
        ms = (time.perf_counter() - _gc["start"]) * 1000
        _gc["start"] = 0.0
        observe(f"gc.gen{_gc['gen']}", ms)
        _gc["last"] = (_gc["gen"], round(ms, 1), time.monotonic())


def gc_watch():
    if _gc_cb not in gc.callbacks:
        gc.callbacks.append(_gc_cb)


def gc_freeze():
    """После старта: всё, что создано при запуске (таблицы игры, страница, модели), — в «вечное» поколение.
    Сборщик мусора больше не обходит эти объекты при каждой полной сборке — она короче. Обычная мера для
    серверов на Python (gc.freeze, 3.7+); объекты при этом не теряются и память не растёт."""
    gc.collect()
    gc.freeze()
    gauge("gc.frozen", gc.get_freeze_count())


def _stall_report(loop_tid, gap):
    frames = sys._current_frames()
    main = frames.get(loop_tid)
    lines = traceback.format_stack(main)[-14:] if main else ["(стек цикла недоступен)\n"]
    others = []
    for tid, fr in frames.items():
        if tid in (loop_tid, threading.get_ident()):
            continue
        st = traceback.extract_stack(fr)
        top = st[-1:]
        if top and not top[0].filename.endswith(("threading.py", "thread.py", "queue.py", "selectors.py")):
            # верхняя строка и ближайший вызов из кода игры (не из библиотек): какой запрос грузит поток
            app = [f for f in st if "site-packages" not in f.filename and "/lib/python" not in f.filename
                   and not f.filename.endswith(("db.py", "metrics.py"))]
            where = f" ← {app[-1].filename.rsplit('/', 1)[-1]}:{app[-1].lineno} {app[-1].name}" if app else ""
            others.append(f"{top[0].filename.rsplit('/', 1)[-1]}:{top[0].lineno} {top[0].name}{where}")
    return (f"event loop не отвечает {gap:.1f} с. Цикл сейчас здесь:\n" + "".join(lines)
            + (f"Другие потоки заняты ({len(others)}): {others}" if others else "Другие потоки свободны"))


_wd = {"tid": None, "thread": None}     # один сторож на процесс; tid — поток текущего event loop


def _watchdog():
    last_log, in_stall = 0.0, False
    while True:
        time.sleep(0.1)
        loop_tid = _wd["tid"]
        beat, cpu0 = _beat[0], _beat[1]
        gap = time.monotonic() - beat
        if gap * 1000 < WATCHDOG_MS:
            in_stall = False
            continue
        if in_stall:
            continue
        in_stall = True
        inc("loop.stall")
        now = time.monotonic()
        # процессорное время процесса за зависание: росло почти как настенное — процесс работал (сборка мусора,
        # тяжёлый код); почти не росло — процессу не давали процессор (ВМ хостинга, лимит CPU)
        cpu = time.process_time() - cpu0
        last = _gc["last"]
        gc_now = f"идёт сборка мусора gen{_gc['gen']}" if _gc["start"] else (
            f"последняя сборка мусора gen{last[0]} {last[1]} мс, {now - last[2]:.1f} с назад" if last else "сборок мусора не было")
        inc("loop.stall_cpu" if cpu >= 0.5 * gap else "loop.stall_nocpu")
        if now - last_log >= WATCHDOG_LOG_EVERY:
            last_log = now
            try:
                log.warning(_stall_report(loop_tid, gap) + f"\nПроцессор за зависание: {cpu:.2f} с из {gap:.1f} с; {gc_now}")
            except Exception:
                pass


async def loop_lag_monitor(interval=0.1):
    """Каждые 100 мс проверяем, насколько позже запланированного проснулся цикл: это и есть лаг event loop."""
    loop = asyncio.get_running_loop()
    _wd["tid"] = threading.get_ident()
    if WATCHDOG_MS > 0 and not (_wd["thread"] and _wd["thread"].is_alive()):
        _wd["thread"] = threading.Thread(target=_watchdog, name="loop-watchdog", daemon=True)
        _wd["thread"].start()
    while True:
        t0 = loop.time()
        _beat[0], _beat[1] = time.monotonic(), time.process_time()
        await asyncio.sleep(interval)
        _beat[0], _beat[1] = time.monotonic(), time.process_time()
        lag = (loop.time() - t0 - interval) * 1000
        observe("loop_lag", max(0.0, lag))
