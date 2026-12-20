"""Мировой босс «Владыка Ржавчины» (как мировой босс в Liberty, в нашем стиле).

Расписание: понедельник, среда, пятница, воскресенье — в 20:00 по Москве, держится до 30 минут.
Живёт в своей локации — «Логове Владыки» (wboss): там все пилоты видят друг друга и действует PvP.
Войти можно, пока босс жив или лежит его добыча (open_now); погибший возвращается к боссу сразу.
Прочность общая для всех и считается только на сервере. Босс бьёт по площади: место удара заранее
подсвечивается красным кругом. Когда босс повержен, добыча падает на пол для всех: кто первый подобрал, того и предмет.

  телефон → сервер: {"t":"wbhit","dmg"}, {"t":"wbpick","id"}
  сервер → все:     {"t":"wb", ...состояние}, {"t":"wbaoe","x","y","r","in"}, {"t":"wbloot","items"}, {"t":"wbrm","id"}
  сервер → игроку:  {"t":"wbgot","id","kind","n","g","reg"} — reg: сфера поставлена на учёт (продаётся на маркете)
"""
import random
import time
from datetime import datetime, timedelta, timezone

import bossguard
import metrics

MSK = timezone(timedelta(hours=3))
DAYS = (0, 2, 4, 6)                # пн, ср, пт, вс
HOUR = 20
DURATION = 30 * 60
MAX_HP = 5_000_000
NAME = "Владыка Ржавчины"
X, Y = 900, 640                    # центр площадки логова (WBL.boss в игре); вход и портал в ангар — внизу
LOC = "wboss"
# полный дроп с одного убийства (кучки по одной штуке — «кто успел, тот забрал»)
ANNOUNCE = f"⚠ Мировой босс «{NAME}» появился в своём логове! Вход — портал в ангаре или События"
DROP = [("cores", 1, 0, 10), ("pot_hp", 1, 0, 5), ("pot_xp", 1, 0, 5), ("pot_atk", 1, 0, 5), ("kit_l", 1, 0, 5),
        ("garmor", 1, 1, 1), ("gweapon", 1, 1, 1), ("gany", 1, 0, 5), ("sph_ti", 1, 0, 2), ("sph_cu", 1, 0, 5)]

st = {"active": False, "hp": 0, "until": 0, "hits": {}, "dmg": {}, "nick": {}, "t0": 0, "aoe_t": 0, "sent": 0, "dirty": False, "loot": {}, "loot_until": 0, "manual": False}


def next_start(now=None):
    dt = datetime.fromtimestamp(now or time.time(), MSK)
    for add in range(0, 8):
        d = (dt + timedelta(days=add)).replace(hour=HOUR, minute=0, second=0, microsecond=0)
        if d.weekday() in DAYS and d.timestamp() + DURATION > dt.timestamp():
            return int(d.timestamp())
    return int(dt.timestamp()) + 86400


def view():
    return {"t": "wb", "active": st["active"], "hp": max(0, int(st["hp"])), "max": MAX_HP, "until": int(st["until"] * 1000),
            "next": next_start() * 1000, "name": NAME, "x": X, "y": Y, "loc": LOC, "loot": len(st["loot"])}


def open_now():
    """В логово пускаем, пока босс жив или на полу ещё лежит его добыча."""
    return bool(st["active"] or st["loot"])


def start(manual=False, slot=None):
    st.update(active=True, hp=MAX_HP, until=time.time() + DURATION, hits={}, dmg={}, nick={}, t0=time.time(), aoe_t=time.time() + 8, dirty=True,
              manual=manual, slot=slot)
    metrics.inc("wboss.start")


def _ended(now):
    """Босс ушёл или повержен. Плановое окно отмечаем «отыгранным» — повторно в нём босс не появится.
    Раньше блокировка шла по времени конца (30 минут после любого босса): если админ вызвал и убил босса
    перед 20:00, плановый босс в этот вечер не появлялся."""
    st["active"] = False
    st["ended"] = now
    st["dirty"] = True
    if st.get("slot"):
        st["done_slot"] = st["slot"]


def _report(hub, killed, now):
    """Итог для каждого, кто бил босса (20.12.2026): свой урон, место, лучшие 10, сколько билось, сколько шёл бой.
    Награды не меняются — это только рамка итога в игре."""
    top = sorted(st["dmg"].items(), key=lambda kv: -kv[1])
    best = [{"nick": st["nick"].get(u, "Пилот"), "dmg": int(d)} for u, d in top[:10]]
    total = int(sum(st["dmg"].values()))
    for place, (uid, d) in enumerate(top, 1):
        hub.to_uid(uid, {"t": "wbend", "killed": bool(killed), "top": best, "n": len(top), "total": total, "max": MAX_HP,
                         "dur": int(now - (st.get("t0") or now)), "me": {"dmg": int(d), "place": place, "hits": st["hits"].get(uid, 0)}})


def tick(hub):
    now = time.time()
    if not st["active"]:
        s = next_start(now)
        if s <= now < s + DURATION and st.get("done_slot") != s:
            start(slot=s)
            hub.to_all({"t": "pinfo", "text": ANNOUNCE})
    if st["active"]:
        if now > st["until"]:
            _ended(now)
            hub.to_all({"t": "pinfo", "text": f"Мировой босс «{NAME}» ушёл непобеждённым"})
            _report(hub, False, now)
        elif now >= st["aoe_t"]:
            st["aoe_t"] = now + random.uniform(4, 7)
            cands = [c.info for c in hub.by_loc.get(LOC, ()) if (c.info.get("x", 0) - X) ** 2 + (c.info.get("y", 0) - Y) ** 2 < 520 ** 2]
            for i in random.sample(cands, min(3, len(cands))):        # по 3 игрокам — круг удара появляется под ногами
                hub.to_loc(LOC, {"t": "wbaoe", "x": round(i["x"]), "y": round(i["y"]), "r": 110, "in": 1.6})
    if st["dirty"] and now - st["sent"] > 0.5:
        st["dirty"] = False; st["sent"] = now
        hub.to_all(view())
    if st["loot"] and now > st["loot_until"]:
        st["loot"] = {}
        st["dirty"] = True                                         # в view() — сколько добычи осталось (вход в логово)
        hub.to_loc(LOC, {"t": "wbloot", "items": []})              # кучки исчезают и у игроков (раньше висели до перезахода)


async def on_hit(info, d, hub, seasonpts):
    if not st["active"] or info.get("loc") != LOC or info.get("dead"):
        return                                                     # погибший босса не бьёт
    uid, now = info["id"], time.time()
    if (info.get("x", 0) - X) ** 2 + (info.get("y", 0) - Y) ** 2 > 420 ** 2:
        return                                                     # слишком далеко от босса
    dmg = bossguard.take("wb", info, d.get("dmg", 0), now)         # не больше честного урона в секунду (bossguard)
    if dmg <= 0:
        return
    st["hp"] -= dmg; st["dirty"] = True
    st["hits"][uid] = st["hits"].get(uid, 0) + 1
    st["dmg"][uid] = st["dmg"].get(uid, 0) + dmg - max(0, -st["hp"])   # добивание: в зачёт не больше остатка прочности
    st["nick"][uid] = str(info.get("nick", "Пилот"))[:16]
    await seasonpts.add(uid, "wboss", 1)                           # задание сезона: «Ударить мирового босса 3 раза»
    if st["hp"] <= 0:
        _ended(now)
        st["hp"] = 0
        items, n = {}, 0
        for kind, cnt, g, piles in DROP:
            for _ in range(piles):
                n += 1
                a, r = random.uniform(0, 6.283), random.uniform(30, 190)
                import math
                items[str(n)] = {"id": str(n), "kind": kind, "n": cnt, "g": g, "x": round(X + math.cos(a) * r), "y": round(Y + math.sin(a) * r * 0.7)}
        st["loot"], st["loot_until"] = items, now + 600
        hub.to_all({"t": "pinfo", "text": f"🏆 {NAME} повержен! Добыча лежит в логове"})
        hub.to_all(view())
        hub.to_loc(LOC, {"t": "wbloot", "items": list(items.values())})
        _report(hub, True, now)
        metrics.inc("wboss.kill")


SPH = ("sph_ti", "sph_cu")


def on_pick(info, d, hub):
    """Пилот подобрал кучку добычи. Возвращает её (webserver ставит сферы на учёт и шлёт игроку wbgot) или None."""
    it = st["loot"].get(str(d.get("id", "")))
    if not it or info.get("loc") != LOC or (info.get("x", 0) - it["x"]) ** 2 + (info.get("y", 0) - it["y"]) ** 2 > 90 ** 2:
        return None
    st["loot"].pop(it["id"], None)                                 # кто первый — того и предмет
    if not st["loot"]:
        st["dirty"] = True                                         # добычу разобрали — логово закрывается
    if it.get("kind") in ("cores", "pot_hp", "pot_atk", "pot_xp"):
        import ledger
        ledger.add(info["id"], {it["kind"]: it.get("n", 1)})       # учёт ресурсов: ядра и зелья с мирового босса
    hub.to_loc(LOC, {"t": "wbrm", "id": it["id"]})
    return it


def cleanup():
    bossguard.cleanup()
