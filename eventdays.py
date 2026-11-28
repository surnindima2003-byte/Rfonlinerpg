"""Дневные счётчики событий переживают перезапуск сервера.

Попытки «Страха» (fear), «Сотрудничества» (coop) и Кровавой башни (tower) и минуты Элитной фарм-зоны (elite)
считаются в памяти. Раньше каждый перезапуск (а на Railway это каждое обновление игры) их обнулял: можно было
войти ещё раз сверх дневного предела. Теперь webserver раз в минуту и при остановке пишет их в таблицу meta
(META_KEY), а при запуске читает обратно — только сегодняшние (сутки по Москве, как в самих модулях).

Забеги, прерванные перезапуском, попытку не съедают: «Сотрудничество» и башня, которые шли в момент остановки,
возвращают попытку своим участникам (их забег всё равно пропал вместе с памятью сервера). «Страх» ведёт телефон:
вернувшийся в подземелье в течение fear.RETURN_SEC после обрыва связи продолжает забег без новой попытки —
отметки «внутри» тоже сохраняются.
"""
import json
import time

import coop
import elite
import fear
import tower

META_KEY = "event_days"


def dump(now=None):
    now = time.time() if now is None else now
    day = fear._today()
    refund = set()                                          # забеги, которые пропадут вместе с перезапуском
    for r in coop._runs.values():
        if r["phase"] != "done":
            refund.update(r.get("spent") or ())
    tower_used = set(tower.st["used"]) if tower.st.get("day") == day else set()
    if tower.st.get("phase") == "run":
        tower_used -= set(tower.st["reg"])
    return json.dumps({
        "day": day,
        "fear": {str(u): d[1] for u, d in fear._used.items() if d[0] == day},
        "fear_in": {str(u): round(t, 1) for u, t in fear._inside.items() if now - t < fear.RETURN_SEC},
        "elite": {str(u): round(d[1], 1) for u, d in elite._used.items() if d[0] == day},
        "coop": [u for u, d in coop._used.items() if d == day and u not in refund],
        "tower": sorted(tower_used),
    })


def restore(value, now=None):
    """Вернуть сегодняшние счётчики после перезапуска. Вчерашние и испорченные данные пропускаются."""
    now = time.time() if now is None else now
    try:
        d = json.loads(value or "{}")
    except (TypeError, ValueError):
        return False
    if not isinstance(d, dict) or d.get("day") != fear._today():
        return False
    day = d["day"]
    try:
        for u, n in (d.get("fear") or {}).items():
            fear._used[int(u)] = [day, max(fear.used(int(u)), int(n))]
        for u, t in (d.get("fear_in") or {}).items():
            if now - float(t) < fear.RETURN_SEC:
                fear._inside[int(u)] = float(t)
        for u, sec in (d.get("elite") or {}).items():
            elite._used[int(u)] = [day, max(elite.used(int(u)), float(sec))]
        for u in d.get("coop") or ():
            coop._used[int(u)] = day
        tower._day_reset()
        tower.st["used"].update(int(u) for u in d.get("tower") or ())
    except (TypeError, ValueError, AttributeError):
        return False
    return True
