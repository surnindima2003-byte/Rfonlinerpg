"""PvP-правила в духе Lineage: защита новичков, флаг агрессора, карма, рейтинг."""
import logging
import time

from aiohttp import web
from sqlalchemy import select, update, case

from db import SessionLocal
from models import PvpStat, GameSave

log = logging.getLogger("pvp")
NEWBIE_LVL = 10          # до этого уровня PvP недоступно в обе стороны
FLAG_SEC = 30            # напавший на «чистого» пилота 30 с ходит с фиолетовым флагом
KARMA_DECAY_KILLS = 20   # каждые 20 убитых мобов снимают 1 карму
_pair_t = {}             # (убийца, жертва) -> время: рейтинг за одного и того же не чаще раза в 10 мин
_mob_kills = {}
_hits = {}               # (нападающий, цель) -> [время последнего удара, урон за бой]
_deaths = {}             # жертва -> время последней засчитанной смерти (защита от повторов)
HIT_WINDOW = 15          # смерть засчитывается, если убийца бил именно эту цель последние 15 с
DEATH_DEDUP = 5          # повторный pvp_dead той же жертвы в течение 5 с — дубль, игнорируем
RATING_K = 24            # шаг Elo: за равный бой победитель получает 12
RATING_MIN_GAIN = 4      # даже фаворит получает небольшую награду
# Защита от фарма рейтинга на втором аккаунте: твинк бьёт тебя (получает флаг), ты его убиваешь — рейтинг.
PAIR_DAILY = 2           # за одного и того же соперника рейтинг начисляется не больше 2 раз в сутки (UTC)
WEAK_GAP = 400           # соперник слабее на 400+ рейтинга (уже «выфармленный» твинк) — рейтинга нет
_pair_day = {}           # (убийца, жертва) -> [номер суток, сколько раз дали рейтинг]

def record_hit(attacker_id, target_id, dmg):
    """Сервер запоминает подтверждённые удары: потом по ним проверяется заявка о смерти."""
    now = time.time()
    h = _hits.get((attacker_id, target_id))
    if not h or now - h[0] > HIT_WINDOW:
        h = [now, 0]
        _hits[(attacker_id, target_id)] = h
    h[0] = now
    h[1] += dmg


def claim_death(victim_id, killer_id):
    """True — смерть можно засчитать (один раз). Проверка синхронная, поэтому гонок в одном процессе нет."""
    now = time.time()
    h = _hits.get((killer_id, victim_id))
    if not h or now - h[0] > HIT_WINDOW:
        return False
    if now - _deaths.get(victim_id, 0) < DEATH_DEDUP:
        return False
    _deaths[victim_id] = now
    _hits.pop((killer_id, victim_id), None)
    return True


def cleanup(online_ids):
    """Раз в минуту: убираем старые пары, удары и отметки смертей, чтобы словари не росли."""
    now = time.time()
    for k in [k for k, t in _pair_t.items() if now - t > 600]:
        _pair_t.pop(k, None)
    for k in [k for k, h in _hits.items() if now - h[0] > HIT_WINDOW * 2]:
        _hits.pop(k, None)
    for k in [k for k, t in _deaths.items() if now - t > 60]:
        _deaths.pop(k, None)
    for k in [k for k in _mob_kills if k not in online_ids and not _mob_kills[k]]:
        _mob_kills.pop(k, None)
    today = int(now // 86400)
    for k in [k for k, v in _pair_day.items() if v[0] != today]:
        _pair_day.pop(k, None)


async def stat_of(s, uid):
    row = (await s.execute(select(PvpStat).where(PvpStat.tg_id == uid))).scalar_one_or_none()
    if not row:
        # «вставить, если нет»: две смерти одного новичка одновременно раньше давали ошибку
        from db_atomic import insert_ignore
        await s.execute(insert_ignore(PvpStat.__table__, tg_id=uid, kills=0, deaths=0, pk=0, karma=0, rating=1000))
        row = (await s.execute(select(PvpStat).where(PvpStat.tg_id == uid))).scalar_one()
    return row


async def load_karma(info):
    async with SessionLocal() as s:
        row = (await s.execute(select(PvpStat).where(PvpStat.tg_id == info["id"]))).scalar_one_or_none()
    info["kr"] = row.karma if row else 0


def flagged(info):
    return info.get("flag_t", 0) > time.time()


def can_fight(a, b):
    return a.get("lvl", 1) >= NEWBIE_LVL and b.get("lvl", 1) >= NEWBIE_LVL


def rating_change(winner_rating, loser_rating):
    """Elo-награда: андердог получает больше, фаворит — меньше.

    Рейтинги из клиента здесь не участвуют: вызывающий код передаёт только
    значения из PvpStat. Ограничение снизу не даёт победе остаться без награды.
    """
    expected = 1.0 / (1.0 + 10 ** ((loser_rating - winner_rating) / 400.0))
    return max(RATING_MIN_GAIN, min(RATING_K, round(RATING_K * (1.0 - expected))))



def rating_allowed(killer_id, victim_id, killer_rating, victim_rating, now=None):
    """Можно ли дать рейтинг за это убийство «виновного» (лимит на пару в сутки и слишком слабый соперник).
    Засчитывает попытку, если True."""
    if victim_rating < killer_rating - WEAK_GAP:
        return False
    day = int((now or time.time()) // 86400)
    rec = _pair_day.get((killer_id, victim_id))
    if rec and rec[0] == day:
        if rec[1] >= PAIR_DAILY:
            return False
        rec[1] += 1
    else:
        _pair_day[(killer_id, victim_id)] = [day, 1]
    return True


def on_hit(attacker, target):
    """Нападение на «чистого» пилота (без кармы и флага) делает нападающего фиолетовым."""
    if not flagged(target) and not target.get("kr"):
        attacker["flag_t"] = time.time() + FLAG_SEC


async def on_death(victim, killer):
    """Итог боя: справедливое убийство — рейтинг, убийство невиновного — карма. Возвращает сообщения обоим."""
    guilty = flagged(victim) or victim.get("kr", 0) > 0
    now = time.time()
    fresh = now - _pair_t.get((killer["id"], victim["id"]), 0) > 600
    _pair_t[(killer["id"], victim["id"])] = now
    gain = 0
    async with SessionLocal() as s:
        rows = {}
        for uid in sorted({killer["id"], victim["id"]}):        # и создание строк — в том же порядке (см. ниже)
            rows[uid] = await stat_of(s, uid)
        k, v = rows[killer["id"]], rows[victim["id"]]
        karma_add = 0
        if guilty:
            if fresh and rating_allowed(killer["id"], victim["id"], k.rating, v.rating, now):
                gain = rating_change(k.rating, v.rating)
        else:
            karma_add = 2 if victim.get("lvl", 1) <= killer.get("lvl", 1) - 10 else 1
        # счётчики меняются атомарно в базе: раньше «прочитал → прибавил → записал» терял обновления, когда
        # две смерти с участием одного игрока засчитывались одновременно (убийства, рейтинг, карма)
        upd_killer = (update(PvpStat).where(PvpStat.tg_id == killer["id"])
                      .values(kills=PvpStat.kills + 1, rating=PvpStat.rating + gain,
                              pk=PvpStat.pk + (0 if guilty else 1), karma=PvpStat.karma + karma_add)
                      .returning(PvpStat.karma).execution_options(synchronize_session=False))
        upd_victim = (update(PvpStat).where(PvpStat.tg_id == victim["id"])
                      .values(deaths=PvpStat.deaths + 1,
                              rating=case((PvpStat.rating > gain, PvpStat.rating - gain), else_=0))
                      .execution_options(synchronize_session=False))
        # строки — всегда по возрастанию tg_id: раньше «убийца, потом жертва», и если двое убили друг друга
        # одновременно, две транзакции брали те же строки в обратном порядке — PostgreSQL ловил взаимную
        # блокировку (deadlock) и отменял одну: смерть и рейтинг терялись (нагрузочный тест на staging, 08.12)
        row = None
        for uid in sorted({killer["id"], victim["id"]}):
            if uid == killer["id"]:
                row = (await s.execute(upd_killer)).first()
            if uid == victim["id"] and victim["id"] != killer["id"]:
                await s.execute(upd_victim)
        await s.commit()
        killer["kr"] = row[0] if row else (k.karma or 0) + karma_add
    return ({"t": "pvp_kill", "nick": victim["nick"], "pk": not guilty, "karma": killer["kr"], "rating": gain},
            {"t": "pvp_died", "red": victim.get("kr", 0) > 0})


async def mob_killed(uid, info):
    """Убийство мобов постепенно смывает карму."""
    if not info or not info.get("kr"):
        return
    _mob_kills[uid] = _mob_kills.get(uid, 0) + 1
    if _mob_kills[uid] >= KARMA_DECAY_KILLS:
        _mob_kills[uid] = 0
        async with SessionLocal() as s:
            await stat_of(s, uid)
            res = await s.execute(update(PvpStat).where(PvpStat.tg_id == uid)
                                  .values(karma=case((PvpStat.karma > 1, PvpStat.karma - 1), else_=0))
                                  .returning(PvpStat.karma).execution_options(synchronize_session=False))
            row = res.first()
            await s.commit()
            if row:
                info["kr"] = row[0]


async def api_pvp(request):
    from webserver import read_auth
    body, user = await read_auth(request)
    async with SessionLocal() as s:
        me = await stat_of(s, user["id"])
        await s.commit()
        rows = (await s.execute(select(PvpStat, GameSave.nick, GameSave.lvl, GameSave.cls).join(GameSave, GameSave.tg_id == PvpStat.tg_id)
                                .where(PvpStat.kills + PvpStat.deaths > 0).order_by(PvpStat.rating.desc()).limit(100))).all()
        top = [{"uid": str(r[0].tg_id), "nick": r[1] or "Пилот", "lvl": r[2] or 1, "cls": r[3] or "", "rating": r[0].rating,
                "kills": r[0].kills, "deaths": r[0].deaths, "karma": r[0].karma} for r in rows]
    return web.json_response({"ok": True, "top": top, "me": {"rating": me.rating, "kills": me.kills, "deaths": me.deaths, "pk": me.pk, "karma": me.karma}})


def setup(app):
    app.router.add_post("/api/pvp/top", api_pvp)
