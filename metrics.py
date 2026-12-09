"""Лёгкие метрики сервера без внешних зависимостей.

Счётчики, выборки задержек (p50/p95/p99 по последним N замерам) и задержка event loop.
Отдаются в JSON через /metrics (см. webserver.py), доступ по METRICS_TOKEN.
"""
import asyncio
import time
from collections import defaultdict, deque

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


async def loop_lag_monitor(interval=0.1):
    """Каждые 100 мс проверяем, насколько позже запланированного проснулся цикл: это и есть лаг event loop."""
    loop = asyncio.get_running_loop()
    while True:
        t0 = loop.time()
        await asyncio.sleep(interval)
        lag = (loop.time() - t0 - interval) * 1000
        observe("loop_lag", max(0.0, lag))
