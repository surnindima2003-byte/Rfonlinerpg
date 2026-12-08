"""Подозрение на бессмертие в бою с мобами (PvE). Только наблюдение: никого не блокирует.

Мобов и их удары по игроку считает телефон (mobworld.py), поэтому изменённый клиент может просто не отнимать урон.
Сервер этого не видит напрямую, но видит две вещи:
  * счётчик ударов каждого моба по своему игроку — пятое число в {"t":"mpos"} (e.atkN в game.html растёт
    при каждом замахе моба на владельца, урон удара не меньше 1);
  * прочность и CP игрока в каждом {"t":"pos"}.
Если за окно WINDOW_SEC мобы замахнулись на игрока не меньше SWINGS_MIN раз, а прочность и CP ни разу не уменьшились
и игрок ни разу не погиб, — это подозрение. Порог высокий: часть ударов — снаряды, от них честно уворачиваются,
часть гасят щиты и умения. Поэтому только метрика pveguard.no_damage и предупреждение в логе (не чаще раза в
LOG_EVERY_SEC на игрока); решение принимает человек по логу.

Переменная PVE_GUARD: shadow (по умолчанию) | off.
"""
import logging
import os
import time

import metrics
from config import env_float

MODE = os.getenv("PVE_GUARD", "shadow").strip().lower()
WINDOW_SEC = env_float("PVE_WINDOW_SEC", 180)
SWINGS_MIN = int(env_float("PVE_SWINGS_MIN", 80))
STEP_MAX = 20                  # больше замахов между двумя mpos (~0,15 с) честно не бывает: прыжок счётчика не считаем
LOG_EVERY_SEC = 600
log = logging.getLogger("pveguard")
_st = {}                       # tg_id -> {"t0", "swings", "hurt", "hp", "cp", "logged"}


def _now():
    return time.time()


def _state(uid, now):
    st = _st.get(uid)
    if st is None or now - st["t0"] > WINDOW_SEC:
        logged = st["logged"] if st else 0
        st = _st[uid] = {"t0": now, "swings": 0, "hurt": False, "hp": None, "cp": None, "logged": logged}
    return st


def on_swings(info, n):
    """Мобы игрока замахнулись на него n раз с прошлого mpos."""
    if MODE == "off" or info.get("admin") or info.get("loadtest") or not 0 < n <= STEP_MAX:
        return
    now = _now()
    st = _state(info["id"], now)
    st["swings"] += n
    _check(info, st, now)


def on_report(info):
    """Новые прочность и CP из pos: уменьшились — значит урон доходит."""
    if MODE == "off":
        return
    st = _st.get(info["id"])
    if st is None:
        return
    hp, cp = info.get("hp", 0), info.get("cp", 0)
    if info.get("dead") or (st["hp"] is not None and hp < st["hp"]) or (st["cp"] is not None and cp < st["cp"]):
        st["hurt"] = True
    st["hp"], st["cp"] = hp, cp


def _check(info, st, now):
    if st["hurt"] or st["swings"] < SWINGS_MIN or now - st["logged"] < LOG_EVERY_SEC:
        return
    st["logged"] = now
    metrics.inc("pveguard.no_damage")
    log.warning("Мобы ударили %d раз за %.0f с, а прочность и CP не уменьшились: uid=%s ур.%s %s (прочность %s/%s, CP %s)",
                st["swings"], now - st["t0"], info.get("id"), info.get("lvl"), info.get("loc"),
                info.get("hp"), info.get("mhp"), info.get("cp"))


def forget(uid):
    _st.pop(uid, None)
