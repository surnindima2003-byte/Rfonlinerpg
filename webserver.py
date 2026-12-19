"""Веб-сервер игры: страница мини-приложения, API сохранений и админки, WebSocket живого мира."""
import asyncio
import json
import logging
import math
import os
import time
from collections import deque
from html import unescape as html_unescape
from pathlib import Path

from aiohttp import web, WSMsgType
from aiogram.utils.web_app import safe_parse_webapp_init_data
from sqlalchemy import select, func, update, case
from sqlalchemy import exc as sa_exc

import re
import secrets

from config import BOT_TOKEN, ADMIN_USERNAMES, MOD_USERNAMES, ADMIN_IDS, MOD_IDS, INITDATA_MAX_AGE, DATA_EPOCH, ENV_NAME
from config import (WORLD_HZ, VIEW_RADIUS, VIEW_HYST, NEAR_RADIUS, WS_MAX_PER_UID, WS_IN_RATE, WS_IN_BURST, WS_AUTH_TIMEOUT,
                    METRICS_TOKEN, LOADTEST, LOADTEST_UID_BASE, HTTP_RATE, HTTP_BURST)
from db import SessionLocal, engine, db_ping, dispose as db_dispose
import metrics
import realtime
from models import Base, GameSave, Grant, Doc, Meta, MarketLot, MarketHist, FirstSeen, ArenaStat
import funnel
import mobguard
from db_atomic import insert_ignore
import gram
import items
import marketq
import playstat
import pvp
import pvpguard
import pveguard
import progress
import stats
import special_quests
import botlang
import saveguard
import mobworld
import seasonpts
import skillfx
import quests
import worldboss
import worldthrone            # босс трона в Мире: правило общего моба, таймер возвращения, запись в базу
import tower
import fear
import elite
import eventdays
import guildlevels
import coop
import arena
import vip
import ledger
from config import WEBAPP_URL

GAME_FILE = Path(__file__).parent / "game.html"
GUIDE_FILE = Path(__file__).parent / "guide.html"
MAX_SAVE_BYTES = 300_000
LOCS = {"lobby", "sector1", "sector2", "scrapfields", "reactor_ruins", "iron_canyon", "arena_fear", "tower", "farm1", "season1", "wboss", "world"}
SEASON_LOC = "season1"                                   # сезонная зона: вход только с билетом сезона
# С какого уровня пускать в локацию (min в LOCS игры; Страх, элитная зона и «Сотрудничество» проверяют своё сами).
# Раньше сервер принимал любую локацию: подделанный телефон 1-го уровня заходил в Мир (PvP-зона 35+) и т. п.
# Сравниваем с допустимым сервером уровнем (progress: с запасом) — честного игрока это не задевает.
LOC_MIN_LVL = {"reactor_ruins": 3, "iron_canyon": 6, "sector2": 20, "tower": 10, "farm1": 20, "season1": 20, "world": 35}
LOC_TITLE = {"reactor_ruins": "Руины реактора", "iron_canyon": "Железный каньон", "sector2": "Глубинные цеха", "tower": "Кровавая башня",
             "farm1": "Фарм зона", "season1": "Сезонная зона", "world": "Мир"}
SAFE_LOCS = {"lobby", "arena_fear", "tower"}          # здесь PvP нет никогда (в логове мирового босса wboss — есть)
LOCS |= set(elite.LOCS)                                # экземпляры элитной фарм-зоны (по одному на группу)
SAFE_LOCS |= set(elite.LOCS)                           # в зоне только своя группа — PvP нет
LOCS |= set(coop.LOCS)                                 # залы «Сотрудничества» (по одному на пару)
SAFE_LOCS |= set(coop.LOCS)                            # в зале только напарники — PvP нет
LOCS |= set(arena.LOCS)                                # арены PvP (по одной на бой): PvP только между командами боя
mobworld.set_rules(coop.PREFIX, coop.allow_hit, coop.on_kill)   # общие мобы зала: только текущий этап, без возрождения
CLASSES = {"", "guard", "reaper", "sniper", "techno", "ghost", "glyph", "medic"}
GRANT_KINDS = {"scrap", "cores", "exp", "level", "item"}
GEAR_IDS = items.GEAR_IDS | {"kit_s", "kit_l", "wire", "plate", "chip", "sph_cu", "sph_ti"}
# всё, что админ может выдать: снаряжение, книги (по шаблону ниже), расходники, зелья и учтённые сервером вещи —
# сферы, руны, дроны, артефакты, крылья, плащи (их сервер ещё и записывает на счёт игрока, чтобы их можно было продать)
ADMIN_ITEMS = GEAR_IDS | {"pot_hp", "pot_atk", "pot_xp"} | set(items.REG_IDS)
LIMITS = {"scrap": 1_000_000, "cores": 100_000, "exp": 1_000_000, "level": 50, "item": 50}

log = logging.getLogger("web")


# ---------- сброс базы ----------
# Эти таблицы вайп НЕ трогает: деньги игроков (GRAM, звёзды, выводы, рефералы) и служебная статистика.
# Всё остальное — игровой прогресс (сохранения, вещи, рейтинг, маркет) — обнуляется.
KEEP_ON_WIPE = {"meta", "gram_wallets", "gram_tx", "gram_withdrawals", "referrals", "ref_earn", "star_payments", "season_prizes",
                "client_errors", "funnel_events", "first_seen", "bot_notify",
                "play_day"}           # убийства и часы в сети по суткам — для отчёта перед выводом GRAM, как и сами выводы


def wipe_allowed(current, wanted, wipe_token, confirm):
    """Можно ли обнулить прогресс при смене эпохи current → wanted.

    Раньше вайп запускался одной переменной: стоило сменить или удалить WIPE_TOKEN (тогда он становится «wipe-1»),
    и сервер молча сносил весь прогресс, включая купленные за GRAM вещи и лоты маркета. Теперь нужно и
    подтверждение: WIPE_CONFIRM в Railway должен совпасть с новым WIPE_TOKEN. Новая база (эпохи ещё нет) — без вайпа."""
    if current is None or current == wanted:
        return False
    return bool(confirm) and confirm == wipe_token


def ensure_epoch():
    """Если метка сброса изменилась И вайп подтверждён (WIPE_CONFIRM), один раз обнуляем игровой прогресс.
    Перед этим — полная выгрузка всех таблиц. Деньги и статистика сохраняются.
    Без подтверждения сервер продолжает работать на прежней эпохе и пишет в лог, что вайп не выполнен."""
    global DATA_EPOCH
    import os
    from config import WIPE_TOKEN
    Meta.__table__.create(engine, checkfirst=True)
    with engine.begin() as conn:
        row = conn.execute(Meta.__table__.select().where(Meta.key == "epoch")).first()
        current = row.value if row else None
    if current == DATA_EPOCH:
        return
    if current is not None and not wipe_allowed(current, DATA_EPOCH, WIPE_TOKEN, os.getenv("WIPE_CONFIRM", "").strip()):
        log.error("ВАЙП НЕ ВЫПОЛНЕН: эпоха в базе %s, по настройкам %s. Прогресс игроков сохранён, сервер работает на %s. "
                  "Если вайп нужен, задай в Railway WIPE_CONFIRM=%s. Если нет — верни прежний WIPE_TOKEN.",
                  current, DATA_EPOCH, current, WIPE_TOKEN)
        DATA_EPOCH = current
        return
    game_tables = [t for t in Base.metadata.sorted_tables if t.name not in KEEP_ON_WIPE]
    if current is not None:
        import backup
        try:
            path = backup.dump_all("wipe")
        except Exception:
            log.exception("ВАЙП ОТМЕНЁН: не удалось сделать полную копию перед вайпом. Сервер работает на эпохе %s", current)
            DATA_EPOCH = current
            return
        log.warning("Копия перед вайпом: %s", path)
    log.warning("СБРОС ПРОГРЕССА: эпоха %s -> %s. Обнуляются: %s. Сохраняются: %s",
                current, DATA_EPOCH, ", ".join(t.name for t in game_tables), ", ".join(sorted(KEEP_ON_WIPE)))
    Base.metadata.drop_all(engine, tables=game_tables)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        if row:
            conn.execute(Meta.__table__.update().where(Meta.key == "epoch").values(value=DATA_EPOCH))
        else:
            conn.execute(Meta.__table__.insert().values(key="epoch", value=DATA_EPOCH))


# ---------- проверка игрока по подписи Telegram ----------
# username → tg_id, за которым закреплена роль (в meta, переживает вайп). Раньше админом был любой, у кого
# сейчас этот username: если админ сменит ник в Telegram, занявший старый получил бы админку и бэкапы кошельков.
ROLE_PINS_KEY = "role_pins"
_role_pins = {}
_pins_ready = {"ok": False}      # пока закрепления не загружены из базы, username новую роль не получает
_role_warned = {}


def role_ok(username, uid, names, ids):
    """Роль по id (ADMIN_IDS/MOD_IDS) или по username, закреплённому за первым вошедшим с ним id."""
    if uid in ids:
        return True
    if not username or username not in names:
        return False
    if not _pins_ready["ok"]:
        return False                       # закрепления ещё не прочитаны — не раздаём роль первому вошедшему
    pinned = _role_pins.get(username)
    if pinned is None:
        _role_pins[username] = uid
        log.warning("Роль по username @%s закреплена за id %s", username, uid)
        try:
            asyncio.get_running_loop().create_task(save_role_pins())
        except RuntimeError:
            pass
        return True
    if pinned == uid:
        return True
    if time.time() - _role_warned.get(uid, 0) > 3600:
        _role_warned[uid] = time.time()
        log.error("Вход с username @%s, но роль закреплена за другим id (%s ≠ %s) — прав не даём", username, uid, pinned)
    return False


async def load_role_pins():
    async with SessionLocal() as s:
        row = (await s.execute(select(Meta).where(Meta.key == ROLE_PINS_KEY))).scalar_one_or_none()
    try:
        pins = json.loads(row.value) if row and row.value else {}
        _role_pins.update({str(k): int(v) for k, v in pins.items()})
    except (ValueError, TypeError, AttributeError):
        log.error("meta.%s испорчен — закрепления ролей начнутся заново", ROLE_PINS_KEY)
    _pins_ready["ok"] = True


async def save_role_pins():
    from db_atomic import insert_ignore
    try:
        async with SessionLocal() as s:
            val = json.dumps(_role_pins)
            await s.execute(insert_ignore(Meta.__table__, key=ROLE_PINS_KEY, value=val))
            await s.execute(update(Meta).where(Meta.key == ROLE_PINS_KEY).values(value=val).execution_options(synchronize_session=False))
            await s.commit()
    except Exception:
        log.exception("не удалось сохранить закрепления ролей")


def admin_ids():
    """Все id администраторов: из ADMIN_IDS и закреплённые username (для рассылки бэкапов и т.п.)."""
    return set(ADMIN_IDS) | {uid for name, uid in _role_pins.items() if name in ADMIN_USERNAMES}


def mod_ids():
    """Все id модераторов: из MOD_IDS и закреплённые username модераторов."""
    return set(MOD_IDS) | {uid for name, uid in _role_pins.items() if name in MOD_USERNAMES}


def _parse_init(init_data):
    if not init_data or len(init_data) > 4096:
        return None
    try:
        data = safe_parse_webapp_init_data(token=BOT_TOKEN, init_data=init_data)
    except ValueError:
        return None
    return data if data.user else None


def auth(init_data: str):
    """Возвращает игрока, если initData подписан нашим ботом и свежий, иначе None."""
    data = _parse_init(init_data)
    if not data or time.time() - data.auth_date.timestamp() > INITDATA_MAX_AGE:
        return None
    u = data.user
    username = (u.username or "").lower()
    admin = role_ok(username, u.id, ADMIN_USERNAMES, ADMIN_IDS)
    mod = admin or role_ok(username, u.id, MOD_USERNAMES, MOD_IDS)
    return {"id": u.id, "username": username, "name": u.first_name or "Пилот", "start": str(data.start_param or "")[:64],
            "admin": admin, "mod": mod}


def auth_expired(init_data):
    """Подпись настоящая, но устарела: игроку нужно открыть игру заново (а не «ошибка входа»)."""
    data = _parse_init(init_data)
    return bool(data) and time.time() - data.auth_date.timestamp() > INITDATA_MAX_AGE


async def read_auth(request):
    try:
        body = await request.json(loads=realtime.loads)      # без NaN/Infinity, как и в WebSocket
    except Exception:
        raise web.HTTPBadRequest(text="bad json")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="bad json")
    user = auth(body.get("initData", ""))
    if not user:
        raise web.HTTPUnauthorized(text="session expired" if auth_expired(body.get("initData", "")) else "bad initData")
    if not http_allowed(user["id"]):
        # раньше у HTTP API лимита не было (только у WebSocket): скрипт мог крутить /api/db list или маркет в цикле
        metrics.inc("http.rate_limited")
        raise web.HTTPTooManyRequests(text="too many requests")
    return body, user


def grant_dict(g: Grant):
    return {"id": g.id, "kind": g.kind, "payload": json.loads(g.payload or "{}"), "by": g.by_admin}


# ---------- страницы и API ----------
# Страница игры весит ~2 МБ (~630 КБ в gzip). Раньше она сжималась заново на каждый запрос (блокируя сервер) и
# каждый вход качалась целиком: на медленном мобильном интернете Telegram обрывал загрузку (ERR_CONNECTION_ABORTED),
# а после синхронизации сохранения (location.reload) — качал всё ещё раз. Теперь сжатая копия готовится один раз,
# а у страницы есть ETag: телефон, у которого игра уже есть в кэше, получает ответ 304 без тела.
try:
    import brotli                      # необязательно: если пакет Brotli установлен, страница ещё на ~28% меньше
except ImportError:
    brotli = None
# Первым приходит маленькая оболочка с экраном загрузки, код игры — частями /g/<хэш>.js (см. bootpage.py).
# /?full=1 — страница целиком, как раньше (для очень старых браузеров и на случай проверки).
_game_cache = {"mtime": None, "shell": None, "full": None, "parts": {}}
_game_lock = asyncio.Lock()


def _variants(raw, compress_br=True):
    """Тело ответа в трёх видах (как есть, gzip, brotli — если пакет есть) и ETag."""
    import gzip
    import hashlib
    br = b""
    if brotli is not None and compress_br:
        try:
            br = brotli.compress(raw, quality=11)
        except Exception:
            log.exception("brotli: не удалось сжать, отдаю gzip")
    return {"raw": raw, "gz": gzip.compress(raw, 9), "br": br, "etag": 'W/"' + hashlib.sha1(raw).hexdigest()[:24] + '"'}


def _build_game(mtime):
    import bootpage
    raw = GAME_FILE.read_bytes()
    full = _variants(raw, compress_br=False)
    try:
        built = bootpage.build(raw.decode("utf-8"))
    except Exception:
        log.exception("загрузчик: не удалось разобрать game.html — отдаю страницу целиком")
        built = None
    if not built:
        return {"mtime": mtime, "shell": full, "full": full, "parts": {}}
    shell, parts = built
    return {"mtime": mtime, "shell": _variants(shell.encode("utf-8")), "full": full,
            "parts": {name: _variants(text.encode("utf-8")) for name, text in parts.items()}}


async def game_bodies():
    """Оболочка, части кода и полная страница. Пересобираются, только когда game.html изменился."""
    mtime = GAME_FILE.stat().st_mtime
    if mtime != _game_cache["mtime"]:
        async with _game_lock:
            if mtime != _game_cache["mtime"]:
                built = await asyncio.get_running_loop().run_in_executor(None, _build_game, mtime)
                _game_cache.update(built)
                kb = lambda v, k: len(v[k]) // 1024
                pg = sum(len(v["gz"]) for v in built["parts"].values()) // 1024
                log.info("Страница игры: целиком gzip %d КБ; первая страница gzip %d КБ%s; код — %d частей, gzip %d КБ",
                         kb(built["full"], "gz"), kb(built["shell"], "gz"),
                         f" (brotli {kb(built['shell'], 'br')} КБ)" if built["shell"]["br"] else "", len(built["parts"]), pg)
    return _game_cache


def _send_variant(request, v, content_type, cache_control):
    headers = {"Cache-Control": cache_control, "ETag": v["etag"], "Vary": "Accept-Encoding"}
    inm = request.headers.get("If-None-Match", "")
    if inm and _etag_match(inm, v["etag"]):
        return web.Response(status=304, headers=headers)
    accept = request.headers.get("Accept-Encoding", "").lower()
    if v["br"] and "br" in accept:
        body, headers["Content-Encoding"] = v["br"], "br"
    elif "gzip" in accept:
        body, headers["Content-Encoding"] = v["gz"], "gzip"
    else:
        body = v["raw"]
    return web.Response(body=body, content_type=content_type, charset="utf-8", headers=headers)


async def game_part(request):
    """Часть кода или стилей игры. Имя — хэш содержимого, поэтому кэшируется навсегда: изменится код — изменится имя."""
    import bootpage
    name = request.match_info["name"]
    v = (await game_bodies())["parts"].get(name) if bootpage.PART_RE.match(name) else None
    if not v:
        metrics.inc("page.part_404")
        raise web.HTTPNotFound()
    metrics.inc("page.part")
    return _send_variant(request, v, "text/css" if name.endswith(".css") else "application/javascript",
                         "public, max-age=31536000, immutable")


def _etag_match(header, etag):
    tag = etag[2:] if etag.startswith("W/") else etag
    return any((t.strip()[2:] if t.strip().startswith("W/") else t.strip()) in (tag, "*") for t in header.split(","))


async def game_page(request):
    """Игра: оболочка с загрузчиком (или /?full=1 — страница целиком). Есть в кэше телефона — 304 без тела."""
    c = await game_bodies()
    full = request.query.get("full") == "1"
    metrics.inc("page.full" if full else "page.shell")
    return _send_variant(request, c["full"] if full else c["shell"], "text/html", "no-cache")


async def guide_page(request):
    """Public game guide. Unlike the WebApp, it does not require Telegram auth."""
    return web.FileResponse(
        GUIDE_FILE,
        headers={"Cache-Control": "public, max-age=300"},
    )


# ---------- страница обновлений ----------
# Игра открывает её в окне «Обновления» (Меню → Обновления). Новый патч — первым блоком data-patch на странице:
# по нему /api/patches говорит игре, что вышло новое (у кнопки красная точка, пока игрок не откроет окно).
PATCHES_FILE = Path(__file__).parent / "patches.html"
_patches = {"mtime": None, "latest": "", "title": ""}
def parse_latest_patch(text):
    """(id, заголовок) первого тега <section data-patch="…">. Комментарии пропускаются (в них бывают примеры),
    id — только латиница, цифры, точка, дефис и подчёркивание."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    tag = re.search(r'<section\b[^>]*\bdata-patch="[0-9A-Za-z._-]{1,32}"[^>]*>', text)
    if not tag:
        return "", ""
    pid = re.search(r'\bdata-patch="([0-9A-Za-z._-]{1,32})"', tag.group(0)).group(1)
    title = re.search(r'\bdata-title="([^"<>]{0,200})"', tag.group(0))
    return pid, html_unescape(title.group(1)) if title else ""


def patches_latest():
    """Свежий патч для красной точки в игре (файл перечитывается, только когда он изменился)."""
    try:
        mtime = PATCHES_FILE.stat().st_mtime
    except OSError:
        return {"latest": "", "title": ""}
    if mtime != _patches["mtime"]:
        pid, title = parse_latest_patch(PATCHES_FILE.read_text(encoding="utf-8"))
        _patches.update(mtime=mtime, latest=pid, title=title)
    return {"latest": _patches["latest"], "title": _patches["title"]}


async def patches_page(request):
    """Обновления игры — публичная страница, как гайд. Без кэша: новый патч виден сразу после выкладки."""
    return web.FileResponse(PATCHES_FILE, headers={"Cache-Control": "no-cache"})


async def api_patches(request):
    return web.json_response({"ok": True, **patches_latest()}, headers={"Cache-Control": "no-cache"})


async def health(request):
    return web.Response(text="ok")


async def live(request):
    """Процесс жив и event loop отвечает."""
    return web.Response(text="ok")


async def ready(request):
    """Готов принимать игроков: старт завершён, база отвечает, фоновые задачи живы."""
    problems = []
    if not STATE["ready"] or STATE["stopping"]:
        problems.append("starting" if not STATE["stopping"] else "stopping")
    for name in ("world", "cleanup"):
        t = STATE["tasks"].get(name)
        if not t or t.done():
            problems.append(f"task {name} down")
    if not await db_ping():
        problems.append("db")
    if problems:
        return web.json_response({"ok": False, "problems": problems}, status=503)
    return web.json_response({"ok": True, "players": len(hub.conns)})


async def metrics_page(request):
    """Метрики в JSON. Доступ: заголовок X-Metrics-Token. Без METRICS_TOKEN эндпоинта нет.
    Раньше токен принимался и в адресе (?token=), а журнал доступа aiohttp и HTTP-логи Railway пишут адрес целиком —
    токен оседал бы в логах. Теперь только заголовок (loadtest.py его и шлёт)."""
    token = request.headers.get("X-Metrics-Token", "")
    if not METRICS_TOKEN or not secrets.compare_digest(token, METRICS_TOKEN):
        raise web.HTTPNotFound()
    hub.gauges()
    data = metrics.summary()
    data["env"] = ENV_NAME
    data["world_hz"] = WORLD_HZ
    data["view_radius"] = VIEW_RADIUS
    data["near_radius"] = NEAR_RADIUS
    return web.json_response(data)


async def api_load(request):
    _, user = await read_auth(request)
    await stats.mark_seen(user["id"])
    funnel.mark(user["id"], "app_open")
    m = re.fullmatch(r"ref_(\d{3,15})", user.get("start", ""))
    if m:
        await gram.bind_referral(user["id"], int(m.group(1)))
    async with SessionLocal() as s:
        row = (await s.execute(select(GameSave).where(
            GameSave.tg_id == user["id"], GameSave.epoch == DATA_EPOCH
        ))).scalar_one_or_none()
        grants = (await s.execute(select(Grant).where(Grant.tg_id == user["id"], Grant.applied == False))).scalars().all()  # noqa: E712
        if row and (row.username != user["username"] or row.name != user["name"]):
            row.username, row.name = user["username"], user["name"]
            await s.commit()
    save = json.loads(row.data) if row and row.data else None
    return web.json_response({"ok": True, "epoch": DATA_EPOCH, "env": ENV_NAME, "admin": user["admin"], "tg": {"id": user["id"], "username": user["username"]},
                              "save": save, "grants": [grant_dict(g) for g in grants], "loot": 2 if items.LOOT_V2 else 1})


async def api_save(request):
    body, user = await read_auth(request)
    # Открытая до сброса вкладка продолжает посылать старый локальный инвентарь.
    # Не принимаем его ни от обычного игрока, ни от администратора.
    if body.get("epoch") != DATA_EPOCH:
        raise web.HTTPConflict(text="stale epoch")
    data = body.get("data")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="bad save")
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw.encode()) > MAX_SAVE_BYTES:
        raise web.HTTPBadRequest(text="bad save")
    s_ = data.get("S") if isinstance(data.get("S"), dict) else {}
    fix = {}                                             # что сервер поправил в сохранении (телефон применит)
    # сохранение и серверный крафт этого игрока — строго по очереди (см. saveguard.player_lock)
    async with saveguard.player_lock(user["id"]):
        async with SessionLocal() as s:
            row = (await s.execute(select(GameSave).where(GameSave.tg_id == user["id"]))).scalar_one_or_none()
            if not row:
                row = GameSave(tg_id=user["id"])
                s.add(row)
            old = None
            if row.data and row.epoch == DATA_EPOCH:
                try:
                    old = json.loads(row.data)
                except ValueError:
                    old = None
            # пустой или устаревший персонаж с телефона поверх прокачанного (см. saveguard.downgrade) — не принимаем
            if saveguard.downgrade(old, data):
                metrics.inc("save.downgrade")
                log.warning("Сохранение uid=%s: уровень %s → %s или пропал позывной — не принято, телефон возьмёт версию сервера",
                            user["id"], (old.get("S") or {}).get("level"), s_.get("level"))
                return web.json_response({"ok": False, "error": "stale save"}, status=409)
            # Счётчик крафтов: сервер увеличивает его при каждом крафте и пишет в сохранение.
            # Сохранение со счётчиком меньше серверного собрано на телефоне ДО ответа на крафт —
            # в нём ещё нет списанных ресурсов. Принять его значит отдать вещь бесплатно.
            old_craft = 0
            if isinstance(old, dict) and isinstance(old.get("S"), dict):
                try:
                    old_craft = int(old["S"].get("craftN", 0) or 0)
                except (TypeError, ValueError):
                    old_craft = 0
            if old_craft:
                if "craftN" in s_:
                    try:
                        new_craft = int(s_.get("craftN") or 0)
                    except (TypeError, ValueError):
                        new_craft = 0
                    if new_craft < old_craft:
                        metrics.inc("save.stale_craft")
                        return web.json_response({"ok": False, "error": "stale save"}, status=409)
                else:
                    s_["craftN"] = old_craft                 # старая версия страницы счётчик не знает — не теряем его
            if not user["admin"] and (saveguard.MODE != "off" or ledger.MODE == "on"):
                since = int(row.updated or 0) if old is not None else 0
                if old is None:
                    # первое сохранение (или первое после вайпа) раньше не проверялось вовсе: сравниваем с пустым,
                    # время — с первого входа в игру, но не больше FIRST_SAVE_SEC (раньше до часа)
                    first = (await s.execute(select(FirstSeen.ts).where(FirstSeen.tg_id == user["id"]))).scalar()
                    dt = min(time.time() - first, saveguard.FIRST_SAVE_SEC) if first else 60
                    metrics.inc("saveguard.first_save")
                    base = {"S": {}}
                else:
                    dt = time.time() - since
                    base = old
                # проверка сохранения: структура и скачки лома/ядер/заточки относительно прошлого сохранения
                granted = {}
                for g in (await s.execute(select(Grant).where(Grant.tg_id == user["id"], Grant.created >= since))).scalars().all():
                    try:
                        pl = json.loads(g.payload or "{}")
                        key = "sph" if g.kind == "item" and pl.get("item") in saveguard.SPHERES else g.kind
                        if g.kind == "item" and pl.get("item") in ledger.POTS:
                            key = pl["item"]                                  # зелья от админа — по видам (учёт зелий)
                        granted[key] = granted.get(key, 0) + int(pl.get("amount", 0))
                    except (ValueError, TypeError, AttributeError):
                        pass
                # учёт ресурсов по подтверждённым событиям (ledger.py): shadow — только наблюдение,
                # on — лишние лом и ядра срезаются, скачок материалов не принимается
                if old is not None:
                    lg = dict(granted)
                    bought = saveguard._purchases.get(user["id"])
                    if bought and time.time() - bought["t"] <= saveguard.PURCHASE_TTL:
                        for k in ("scrap", "cores") + ledger.POTS:   # паки магазина и награды VIP — тоже приход
                            lg[k] = lg.get(k, 0) + bought.get(k, 0)
                    lnotes = ledger.check(user["id"], user["username"] or user["name"], base.get("S"), s_, lg)
                    if lnotes:
                        log.warning("Учёт ресурсов uid=%s (%s): %s", user["id"], ledger.MODE, "; ".join(f"{k} +{g} при приходе {a}" for k, g, a in lnotes))
                        bad = ledger.enforce(base.get("S"), s_, lnotes, fix)
                        if bad:
                            names = {"chip": "микросхемы", "wire": "провода", "plate": "бронепластины"}
                            return web.json_response({"ok": False, "error": "save rejected", "what": sorted(names[k] for k in bad)},
                                                     status=409)
                data, notes = saveguard.check(user["id"], user["username"] or user["name"], base, data, dt, granted, fix_out=fix)
                if notes:
                    log.warning("Сохранение uid=%s (%s): %s", user["id"], saveguard.MODE, "; ".join(f"{a}: {b}" for a, b in notes)[:500])
                if data is None:
                    # причина — телефону, чтобы игрок понимал, что происходит (раньше отказ проходил молча)
                    names = {"сферы": "сферы", "заточка": "заточка", "chip": "микросхемы", "wire": "провода", "plate": "бронепластины"}
                    what = sorted({v for k, v in names.items() if any(b.startswith(k) for a, b in notes if a == "скачок")})
                    return web.json_response({"ok": False, "error": "save rejected", "what": what}, status=409)
                s_ = data.get("S") if isinstance(data.get("S"), dict) else {}
            raw = json.dumps(data, ensure_ascii=False)
            row.epoch = DATA_EPOCH
            row.username, row.name, row.data, row.updated = user["username"], user["name"], raw, int(time.time())
            ledger.reset(user["id"])                         # приход учтён в принятом сохранении
            try:
                # уровень и боевая мощь для рейтинга — не выше того, что подтвердил сервер (админам без ограничений)
                cap = 999 if user["admin"] else await progress.cap_of(s, user["id"])
                row.lvl = max(1, min(cap, int(s_.get("level", 1))))
                # сданные в Кодекс самоцветы честно поднимают БМ — их сервер знает сам (items._gem_cx)
                bm_max = progress.bm_cap(row.lvl) + items.gem_bm(items._gem_cx.get(user["id"]))
                bm_max = int(bm_max * guildlevels.bm_k(guildlevels.bonus_of(user["id"])))     # и бонус уровня гильдии
                row.bm = max(0, min(10_000_000 if user["admin"] else bm_max, int(data.get("bm", 0))))
            except (TypeError, ValueError, OverflowError):
                pass
            new_nick = str(s_.get("name", "")).strip()[:16]
            # раньше ник из сохранения не проверялся вовсе: через него проходили «admin», пробелы и любые символы
            nick_changed = False
            cls = s_.get("cls")
            row.cls = cls if isinstance(cls, str) and cls in CLASSES else ""      # список вместо строки раньше давал 500
            row.guild_id = str(s_.get("guildId", ""))[:64]
            if new_nick and new_nick != row.nick and valid_nick(new_nick) and not reserved_nick(new_nick):
                # проверка занятости и запись — под общим замком позывных (см. NICK_LOCK)
                async with NICK_LOCK:
                    clash = (await s.execute(select(GameSave.tg_id).where(func.lower(GameSave.nick) == new_nick.lower(),
                                                                          GameSave.tg_id != user["id"]).limit(1))).first()
                    if not clash:
                        row.nick, nick_changed = new_nick, True
                    await s.commit()
            else:
                await s.commit()
    if nick_changed:
        set_online_nick(user["id"], row.nick)
    st_ = s_.get("settings")
    if isinstance(st_, dict):
        await botlang.remember(user["id"], st_.get("lang"))     # бот пишет игроку на языке игры (только при смене)
    return web.json_response({"ok": True, "fix": fix} if fix else {"ok": True})


async def api_ack(request):
    body, user = await read_auth(request)
    raw_ids = body.get("ids")
    ids = [int(i) for i in (raw_ids if isinstance(raw_ids, list) else []) if str(i).isdigit()][:100]   # не список — раньше 500
    async with SessionLocal() as s:
        rows = (await s.execute(select(Grant).where(Grant.tg_id == user["id"], Grant.id.in_(ids)))).scalars().all()
        for g in rows:
            g.applied = True
        await s.commit()
    return web.json_response({"ok": True})


def set_saved_nick(row, name, now_ms=None):
    """Новый позывной в строке сохранения: и в индексе (nick), и внутри сохранения (S.name).

    Метка времени сохранения тоже обновляется: иначе телефон игрока при входе оставит свою копию (она
    «новее»), пришлёт её со старым позывным — и сервер вернёт старый. Пустое сохранение не трогаем."""
    row.nick = name
    if not row.data:
        return
    try:
        data = json.loads(row.data)
    except ValueError:
        return
    if not isinstance(data, dict) or not isinstance(data.get("S"), dict):
        return
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    data["S"]["name"] = name
    data["S"]["_ts"] = now_ms
    data["ts"] = now_ms
    row.data = json.dumps(data, ensure_ascii=False)
    row.updated = now_ms // 1000


def admin_target(raw):
    """Поле «Кому» в админ-панели: «me»/пусто — сам админ; число от 4 цифр (или «id:…») — id игрока в Telegram;
    иначе — @ник. Ники в Telegram не бывают из одних цифр, так что путаницы нет. Раньше искали только по нику —
    игроку без ника нельзя было ничего выдать или сменить позывной."""
    t = str(raw or "").strip().lstrip("@").lower()
    if t in ("", "me"):
        return "me", None
    m = re.fullmatch(r"(?:id[:\s]*)?(\d{4,15})", t)
    if m:
        return "id", int(m.group(1))
    return "user", t


async def admin_find(s, raw):
    """Строка сохранения игрока по полю «Кому» (не «me»): по id или по @нику; None — не заходил в игру."""
    kind, v = admin_target(raw)
    if kind == "id":
        return (await s.execute(select(GameSave).where(GameSave.tg_id == v))).scalar_one_or_none()
    return (await s.execute(select(GameSave).where(func.lower(GameSave.username) == v).order_by(GameSave.updated.desc()).limit(1))).scalars().first()


async def admin_set_name(user, body):
    """Админ меняет позывной игроку: проверка формата и занятости, запись в сохранение, обновление в игре."""
    name = str(body.get("name", "")).strip()
    if not valid_nick(name):
        return web.json_response({"ok": False, "error": "Позывной: 3–16 символов — буквы, цифры, пробел, _ или -"})
    if reserved_nick(name):
        return web.json_response({"ok": False, "error": "Этот позывной нельзя использовать"})
    target = str(body.get("target", "")).strip().lstrip("@").lower()
    async with NICK_LOCK, SessionLocal() as s:
        if target in ("", "me"):
            row = (await s.execute(select(GameSave).where(GameSave.tg_id == user["id"]))).scalar_one_or_none()
        else:
            row = await admin_find(s, target)
        if not row:
            return web.json_response({"ok": False, "error": ("Игрок " + target if target not in ("", "me") else "Ты") + " ещё не заходил в игру"})
        taken = (await s.execute(select(GameSave).where(func.lower(GameSave.nick) == name.lower(), GameSave.tg_id != row.tg_id).limit(1))).scalars().first()
        if taken:
            return web.json_response({"ok": False, "error": "Этот позывной уже занят"})
        old = row.nick or ""
        set_saved_nick(row, name)                               # и при следующем входе в сохранении будет новый позывной
        tg_id, uname = row.tg_id, row.username or ""
        await s.commit()
    for c in list(hub.by_uid.get(tg_id, [])):                   # игрок в сети — меняем сразу
        c.info["nick"] = name
    delivered = await push_to_player(tg_id, {"t": "rename", "name": name, "by": user["username"]})
    log.warning("Админ @%s сменил позывной игрока %s: «%s» → «%s»", user["username"], tg_id, old, name)
    return web.json_response({"ok": True, "online": delivered, "target": uname or str(tg_id), "name": name, "old": old})


async def api_admin_name(request):
    """Старый адрес смены позывного — для клиентов, которые загрузили прошлую версию страницы."""
    body, user = await read_auth(request)
    if not user["admin"]:
        raise web.HTTPForbidden(text="not admin")
    return await admin_set_name(user, body)


async def api_admin_grant(request):
    body, user = await read_auth(request)
    if not user["admin"]:
        raise web.HTTPForbidden(text="not admin")
    kind = body.get("kind")
    if kind == "name":                                           # смена позывного идёт через тот же маршрут
        return await admin_set_name(user, body)
    if kind not in GRANT_KINDS:
        raise web.HTTPBadRequest(text="bad kind")
    try:
        amount = int(body.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    if amount < 1 or amount > LIMITS[kind]:
        return web.json_response({"ok": False, "error": f"Количество: от 1 до {LIMITS[kind]}"})
    payload = {"amount": amount}
    if kind == "item":
        item, grade = body.get("item"), body.get("grade", 0)
        is_book = isinstance(item, str) and re.fullmatch(r"b[kp]_[a-z]{2,20}", item)
        if (item not in ADMIN_ITEMS and not is_book) or grade not in (0, 1, 2, 3):
            return web.json_response({"ok": False, "error": "Неизвестный предмет или грейд"})
        if item not in items.GEAR_IDS:
            grade = 0                                            # грейд бывает только у снаряжения
        payload.update(item=item, grade=grade)
        if item in items.REG_IDS:
            payload["reg"] = True                                # учтённая вещь: телефон добавит её в учёт, сервер — на счёт ниже

    target = str(body.get("target", "")).strip().lstrip("@").lower()
    async with SessionLocal() as s:
        if target in ("", "me"):
            tg_id, target_name = user["id"], user["username"] or user["name"]
        else:
            row = await admin_find(s, target)
            if not row:
                return web.json_response({"ok": False, "error": "Игрок " + target + " ещё не заходил в игру"})
            tg_id, target_name = row.tg_id, row.username or row.nick or str(row.tg_id)
        g = Grant(tg_id=tg_id, kind=kind, payload=json.dumps(payload), by_admin=user["username"], created=int(time.time()))
        s.add(g)
        if kind == "item" and payload.get("reg"):
            await items.add_spheres(s, tg_id, payload["item"], amount)   # учтённые вещи от админа можно продать на маркете
        if kind == "level":
            await progress.add_levels(s, tg_id, amount)          # выданные уровни сервер тоже засчитывает
        elif kind == "exp":
            await progress.add_exp(s, tg_id, amount)
        await s.commit()
        gd = grant_dict(g)
    log.info("Админ @%s выдал %s %s игроку %s", user["username"], kind, payload, target_name)
    delivered = await push_to_player(tg_id, {"t": "grant", "grant": gd})
    return web.json_response({"ok": True, "online": delivered, "target": target_name})


# ---------- гильдии: хранилище документов с проверкой прав ----------
SEG = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
MAX_DOC = 8_000


def parse_path(path):
    """guilds/{g} | guilds/{g}/{members|requests|log}/{id}. Возвращает (gid, sub, id) или None."""
    parts = str(path).split("/")
    if len(parts) == 2 and parts[0] == "guilds" and SEG.match(parts[1]):
        return parts[1], None, None
    if len(parts) == 4 and parts[0] == "guilds" and SEG.match(parts[1]) and parts[2] in ("members", "requests", "log") and SEG.match(parts[3]):
        return parts[1], parts[2], parts[3]
    return None


def parse_col(col):
    parts = str(col).split("/")
    if col == "guilds":
        return True
    return len(parts) == 3 and parts[0] == "guilds" and SEG.match(parts[1]) and parts[2] in ("members", "requests", "log")


async def doc_get(s, path):
    row = (await s.execute(select(Doc).where(Doc.path == path))).scalar_one_or_none()
    return (row, json.loads(row.data)) if row else (None, None)


async def doc_put(s, path, data):
    row, _ = await doc_get(s, path)
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw.encode()) > MAX_DOC:
        raise web.HTTPBadRequest(text="doc too big")
    if not row:
        row = Doc(path=path, col=path.rsplit("/", 1)[0])
        s.add(row)
    row.data, row.updated = raw, int(time.time() * 1000)


GUILD_ICONS = {"gear", "shield", "bolt", "crown", "claw", "star"}      # как G_ICONS в game.html
HEX_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


def valid_emblem(e):
    """Эмблема гильдии: только известный значок и цвет вида #RRGGBB.
    Цвет вставляется в SVG у всех, кто смотрит список гильдий, поэтому произвольная строка здесь — XSS."""
    return (isinstance(e, dict) and set(e) <= {"icon", "color"} and isinstance(e.get("icon"), str) and e.get("icon") in GUILD_ICONS
            and isinstance(e.get("color"), str) and HEX_COLOR.fullmatch(e["color"]) is not None)


async def clean_guilds():
    """При запуске: приводим старые данные гильдий в порядок.
    * эмблемы, записанные до проверки, — к допустимым (иначе XSS остаётся в базе);
    * участники, заявки и журнал удалённых гильдий — удаляем (раньше они оставались навсегда);
    * число участников — пересчитываем (раньше его мог записать кто угодно)."""
    fixed = orphans = 0
    async with SessionLocal() as s:
        guilds = {}
        for row in (await s.execute(select(Doc).where(Doc.col == "guilds"))).scalars().all():
            try:
                data = json.loads(row.data)
            except ValueError:
                continue
            gid = row.path.split("/", 1)[1]
            guilds[gid] = row
            if isinstance(data, dict) and "emblem" in data and not valid_emblem(data["emblem"]):
                data["emblem"] = {"icon": "gear", "color": "#F2A93B"}
                row.data = json.dumps(data, ensure_ascii=False)
                fixed += 1
        for row in (await s.execute(select(Doc).where(Doc.col.like("guilds/%/%")))).scalars().all():
            parts = row.col.split("/")
            if len(parts) == 3 and parts[1] not in guilds:
                await s.execute(Doc.__table__.delete().where(Doc.path == row.path))
                orphans += 1
        for gid in guilds:
            await guild_recount(s, gid)
        await s.commit()
    if fixed or orphans:
        log.warning("Гильдии: исправлено эмблем %s, удалено записей удалённых гильдий %s", fixed, orphans)


def deny(msg="нет прав"):
    raise web.HTTPForbidden(text=msg)


# ---- правила гильдий: зеркало game.html (G_SLOTS, gMax, upCost, VALID_NAME, VALID_TAG) ----
# 28.11.2026 (решение владельца): мест всегда 30, уровней 30, уровень даёт характеристики (guildlevels.py).
# Раньше: 10 мест +5 за уровень без предела, улучшение за 500 × уровень лома.
ROLES = {"member", "officer", "leader"}


def guild_max(g):
    """Мест в гильдии — всегда guildlevels.SLOTS (30), уровень мест не добавляет. В старой гильдии, где уже
    больше 30, никого не выгоняем: новых не принимаем, пока не станет меньше."""
    return guildlevels.SLOTS


def guild_up_cost(level):
    """Цена улучшения с level на level+1 из казны; None — уровень 30, выше не улучшить."""
    return guildlevels.up_cost(level)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int_in(v, lo, hi):
    return _num(v) and float(v).is_integer() and lo <= v <= hi


def valid_guild_name(v):
    return isinstance(v, str) and 3 <= len(v) <= 20 and v == v.strip() and all(ch.isalnum() or ch in " _-" for ch in v)


def valid_guild_tag(v):
    return isinstance(v, str) and 2 <= len(v) <= 4 and all(ch.isalnum() for ch in v)


def _clean_fields(data, rules):
    """Оставить только известные поля и проверить их. Неверное значение — 400 (честный клиент такого не шлёт)."""
    out = {}
    for k, v in data.items():
        check = rules.get(k)
        if check is None:
            continue                                    # лишние поля молча отбрасываем
        if not check(v):
            raise web.HTTPBadRequest(text=f"bad field {k}")
        out[k] = v
    return out


_short = lambda n: (lambda v: isinstance(v, str) and len(v) <= n)
_nonneg = lambda v: _num(v) and 0 <= v <= 1e12
# Время в миллисекундах (Date.now() в игре ≈ 1,7·10¹²) больше 1e12 уже с 2001 года: раньше поля created, joined и ts
# не проходили проверку _nonneg — создание гильдии, вступление, заявки и журнал отклонялись с «bad field».
_ts_ms = lambda v: _num(v) and 0 <= v <= 1e14
GUILD_FIELDS = {"name": valid_guild_name, "tag": valid_guild_tag, "emblem": valid_emblem, "desc": _short(120),
                "open": lambda v: isinstance(v, bool), "minLvl": lambda v: _int_in(v, 1, 30), "level": lambda v: _int_in(v, 1, 10_000),
                # spent бывает меньше нуля: вклад ушедших остаётся в казне (казна = сумма вкладов − spent)
                "spent": lambda v: _num(v) and abs(v) <= 1e12, "count": _nonneg,
                "leader": _short(20), "leaderNick": _short(16), "created": _ts_ms}
MEMBER_FIELDS = {"uid": _short(20), "nick": _short(16), "lvl": lambda v: _int_in(v, 1, 999), "fac": _short(8),
                 "role": lambda v: isinstance(v, str) and v in ROLES, "joined": _ts_ms, "donated": _nonneg, "xp": _nonneg, "bm": _nonneg}
REQUEST_FIELDS = {"uid": _short(20), "nick": _short(16), "lvl": lambda v: _int_in(v, 1, 999), "fac": _short(8),
                  "ts": _ts_ms, "bm": _nonneg}
LOG_FIELDS = {"text": _short(200), "ts": _ts_ms}


async def guild_members(s, gid):
    rows = (await s.execute(select(Doc).where(Doc.col == f"guilds/{gid}/members"))).scalars().all()
    out = {}
    for r in rows:
        try:
            out[r.path.rsplit("/", 1)[1]] = json.loads(r.data)
        except ValueError:
            continue
    return out


async def other_guild(s, uid, gid):
    """Id другой существующей гильдии, где игрок уже состоит, или None. Состоять можно только в одной."""
    rows = (await s.execute(select(Doc.path).where(Doc.col.like("guilds/%/members"), Doc.path.like(f"guilds/%/members/{uid}")))).all()
    for (path,) in rows:
        parts = path.split("/")
        if len(parts) == 4 and parts[3] == str(uid) and parts[1] != gid:
            row, _ = await doc_get(s, f"guilds/{parts[1]}")
            if row:
                return parts[1]
    return None


async def guild_name_taken(s, gid, name=None, tag=None):
    """Занято ли название или тег другой гильдией (без учёта регистра). Своя гильдия gid не считается."""
    name = name.lower() if isinstance(name, str) else None
    tag = tag.upper() if isinstance(tag, str) else None
    if not name and not tag:
        return False
    for o in (await s.execute(select(Doc).where(Doc.col == "guilds"))).scalars().all():
        if o.path == f"guilds/{gid}":
            continue
        try:
            od = json.loads(o.data)
        except ValueError:
            continue
        if not isinstance(od, dict):
            continue
        if (name and str(od.get("name", "")).lower() == name) or (tag and str(od.get("tag", "")).upper() == tag):
            return True
    return False


async def player_lvl(s, uid):
    """Уровень для порога гильдии — из сохранения (сервер ограничивает его подтверждённым уровнем)."""
    try:
        return int((await s.execute(select(GameSave.lvl).where(GameSave.tg_id == int(uid)))).scalar() or 1)
    except (TypeError, ValueError):
        return 1


async def check_write(s, op, path, data, uid):
    """Права ролей и правила гильдии проверяет сервер: подделать их со страницы нельзя.
    Возвращает очищенные данные для записи (лишние поля отброшены, серверные — подставлены)."""
    p = parse_path(path)
    if not p:
        raise web.HTTPBadRequest(text="bad path")
    gid, sub, did = p
    _, guild = await doc_get(s, f"guilds/{gid}")
    _, me = await doc_get(s, f"guilds/{gid}/members/{uid}")
    my_role = me.get("role") if me else None
    is_leader = bool(guild) and guild.get("leader") == uid

    if sub is None:  # сама гильдия
        if op == "set":
            if guild:
                deny()
            data = _clean_fields(data, GUILD_FIELDS)
            if data.get("leader") != uid or not valid_guild_name(data.get("name")) or not valid_guild_tag(data.get("tag")):
                deny()
            if await other_guild(s, uid, gid):
                deny("ты уже в гильдии")
            if await guild_name_taken(s, gid, data["name"], data["tag"]):
                deny("название или тег заняты")
            data.update(level=1, spent=0, count=1)       # новая гильдия всегда с нуля, что бы ни прислал телефон
            return data
        if not guild:
            deny()
        if op == "delete":
            if not is_leader:
                deny()
            return data
        if op == "update":
            data = _clean_fields(data, GUILD_FIELDS)
            data.pop("count", None)                      # число участников считает сервер сам
            if "level" in data or "spent" in data:
                # казну меняет только улучшение гильдии лидером: уровень +1 и ровно его цена из казны.
                # Остальные правки spent (выход, исключение) сервер делает сам при удалении участника.
                if "level" not in data:
                    data.pop("spent", None)
                else:
                    lvl, spent = int(guild.get("level") or 1), guild.get("spent") or 0
                    cost = guild_up_cost(lvl)
                    if cost is None:
                        deny("гильдия уже 30 уровня")
                    bank = sum((m.get("donated") or 0) for m in (await guild_members(s, gid)).values() if _num(m.get("donated"))) - spent
                    if not is_leader or data["level"] != lvl + 1 or data.get("spent") != spent + cost or bank < cost:
                        deny("улучшение не по правилам")
            if ("name" in data or "tag" in data) and is_leader:
                # раньше при переименовании занятость не проверялась: можно было взять название или тег чужой гильдии
                if await guild_name_taken(s, gid, data.get("name"), data.get("tag")):
                    deny("название или тег заняты")
            if "leader" in data:
                if not is_leader:
                    deny()
                _, new_l = await doc_get(s, f"guilds/{gid}/members/{data['leader']}")
                if not new_l:
                    deny("новый лидер не состоит в гильдии")
            if not data:
                return data                              # например, старый «пересчёт» count — ничего не меняет
            if not is_leader:
                deny()
            return data
        deny()

    if not guild:
        deny("гильдии нет")
    if sub == "members":
        if op == "set":
            data = _clean_fields(data, MEMBER_FIELDS)
            role = data.get("role")
            _, existing = await doc_get(s, path)
            # вклад и опыт участника сервер переносит сам: новый участник начинает с нуля,
            # а перезапись своей записи не может «нарисовать» вклад в казну
            data["donated"] = (existing or {}).get("donated", 0)
            data["xp"] = (existing or {}).get("xp", 0)
            data["uid"] = did
            if not existing:
                if await other_guild(s, did, gid):
                    deny("пилот уже в другой гильдии")
                if len(await guild_members(s, gid)) >= guild_max(guild):
                    deny("в гильдии нет мест")
            if did == uid:
                if role == "leader" and is_leader:
                    return data
                if role == "member" and (existing or guild.get("open") or is_leader):
                    if not existing and not is_leader and await player_lvl(s, uid) < int(guild.get("minLvl") or 1):
                        deny("уровень ниже порога гильдии")
                    if existing and existing.get("role") != "member" and not is_leader:
                        deny()                           # офицер не «понижает» себя перезаписью — для этого есть update
                    return data
                deny("гильдия по заявкам")
            if my_role in ("leader", "officer") and role == "member" and not existing:
                _, req = await doc_get(s, f"guilds/{gid}/requests/{did}")
                if req:
                    return data
            deny()
        if op == "update":
            data = _clean_fields(data, MEMBER_FIELDS)
            data.pop("uid", None)
            keys = set(data)
            _, target = await doc_get(s, path)
            if not target:
                raise web.HTTPNotFound(text="no doc")
            if did == uid and keys <= {"xp", "lvl", "nick", "bm", "role"}:
                # вклад (donated) со страницы не меняется: его пишет только сервер (/api/guild/donate),
                # списав лом из сохранения. Раньше телефон сам прибавлял себе вклад — казну можно было «нарисовать».
                if "role" in keys and not (is_leader or data.get("role") == my_role):
                    deny()
                return data
            if is_leader and keys <= {"role"}:
                return data
            deny()
        if op == "delete":
            if did == uid or is_leader:
                return data
            _, target = await doc_get(s, path)
            if my_role == "officer" and target and target.get("role") == "member":
                return data
            deny()
    if sub == "requests":
        if op == "set" and did == uid:
            if await player_lvl(s, uid) < int(guild.get("minLvl") or 1):
                deny("уровень ниже порога гильдии")
            data = _clean_fields(data, REQUEST_FIELDS)
            data["uid"] = did
            return data
        if op == "delete" and (did == uid or my_role in ("leader", "officer")):
            return data
        deny()
    if sub == "log":
        # записи журнала только добавляются (id выдаёт сервер). Раньше «set» по id существующей записи позволял
        # любому участнику переписать чужую запись — например, «X пожертвовал 1 000 000 лома».
        if op == "add" and me:
            data = _clean_fields(data, LOG_FIELDS)
            data["ts"] = int(time.time() * 1000)             # время ставит сервер
            return data
        if op == "delete" and is_leader:
            return data
        deny()
    deny()


def donate_in_save(S, amount):
    """Списать лом на вклад в казну. Возвращает (сколько списано, ошибка). amount — число или "all"."""
    try:
        have = max(0, int(S.get("scrap") or 0))
    except (TypeError, ValueError, OverflowError):
        have = 0
    if amount == "all":
        amt = have
    else:
        try:
            amt = int(amount)
        except (TypeError, ValueError, OverflowError):
            return 0, "Неверная сумма"
        if amt <= 0 or amt > 1_000_000_000:
            return 0, "Неверная сумма"
        amt = min(amt, have)
    if amt <= 0:
        return 0, "Нет лома для пожертвования"
    S["scrap"] = have - amt
    try:
        S["craftN"] = int(S.get("craftN", 0) or 0) + 1   # сохранение, собранное до вклада, сервер не примет
    except (TypeError, ValueError, OverflowError):
        S["craftN"] = 1
    return amt, None


async def api_guild_donate(request):
    """Вклад в казну гильдии: лом списывается из сохранения на сервере (как крафт), вклад и запись в журнал —
    тоже сервер. Строго по очереди с сохранениями игрока (saveguard.player_lock)."""
    body, user = await read_auth(request)
    uid = user["id"]
    async with saveguard.player_lock(uid):
        async with SessionLocal() as s:
            g = await guild_of(s, uid)
            if not g:
                return web.json_response({"ok": False, "error": "Ты не в гильдии"})
            gid = g[0]
            row = (await s.execute(select(GameSave).where(GameSave.tg_id == uid, GameSave.epoch == DATA_EPOCH))).scalar_one_or_none()
            try:
                data = json.loads(row.data) if row and row.data else None
            except ValueError:
                data = None
            S = data.get("S") if isinstance(data, dict) else None
            if not isinstance(S, dict):
                return web.json_response({"ok": False, "error": "Сохранение не найдено, попробуй через минуту"})
            amt, err = donate_in_save(S, body.get("amount"))
            if err:
                return web.json_response({"ok": False, "error": err})
            row.data = json.dumps(data, ensure_ascii=False)
            row.updated = int(time.time())
            mpath = f"guilds/{gid}/members/{uid}"
            _, m = await doc_get(s, mpath)
            if not isinstance(m, dict):
                return web.json_response({"ok": False, "error": "Ты не в гильдии"})
            m["donated"] = (m.get("donated") or 0) + amt
            await doc_put(s, mpath, m)
            nick = public_name(row.nick, user["name"])
            await doc_put(s, f"guilds/{gid}/log/a{int(time.time()*1000):x}{secrets.token_hex(3)}",
                          {"text": f"{nick} пожертвовал {amt} лома", "ts": int(time.time() * 1000), "srv": 1})   # запись сервера
            await s.commit()
    metrics.inc("guild.donate")
    return web.json_response({"ok": True, "amount": amt, "scrap": S["scrap"], "craftN": S["craftN"], "donated": m["donated"]})


async def guild_delete_all(s, gid):
    """Гильдия удалена — удаляем и её участников, заявки, журнал. Раньше они оставались, и при повторном
    создании гильдии с тем же id старые участники снова получали свои роли (вплоть до офицера)."""
    guild_history.pop(gid, None)                        # и переписку её чата
    t = Doc.__table__
    for sub in ("members", "requests", "log"):
        await s.execute(t.delete().where(t.c.col == f"guilds/{gid}/{sub}"))
    await s.execute(t.delete().where(t.c.path == f"guilds/{gid}"))


async def guild_recount(s, gid):
    """Число участников гильдии считает сервер (раньше его мог записать кто угодно)."""
    row, g = await doc_get(s, f"guilds/{gid}")
    if not row:
        return
    n = len(await guild_members(s, gid))
    if g.get("count") != n:
        g["count"] = n
        row.data = json.dumps(g, ensure_ascii=False)


# Чужие гильдии (решение владельца, 09.12): игрок, который не состоит в гильдии, видит только то, что нужно, чтобы
# найти её и вступить: название, тег, эмблему, описание, приём (открыт / по заявке), мин. уровень, уровень гильдии
# и число участников. Участники, заявки, журнал, лидер, казна — только своим. Свою заявку и свою запись участника
# игрок видит всегда (по ним телефон узнаёт, что заявку приняли).
GUILD_PUBLIC = ("name", "tag", "emblem", "desc", "open", "minLvl", "level", "count")


def guild_public(data):
    return {k: data[k] for k in GUILD_PUBLIC if k in data}


async def is_member(s, gid, uid):
    row, _ = await doc_get(s, f"guilds/{gid}/members/{uid}")
    return row is not None


def doc_view(path, data):
    return {"id": path.rsplit("/", 1)[1], "data": data}


async def api_db(request):
    body, user = await read_auth(request)
    uid = str(user["id"])
    op = body.get("op")
    async with SessionLocal() as s:
        if op == "get":
            path = str(body.get("path", ""))
            if not parse_path(path):
                raise web.HTTPBadRequest(text="bad path")
            gid, sub, did = parse_path(path)
            _, data = await doc_get(s, path)
            if data is not None and not (sub in ("members", "requests") and did == uid) and not await is_member(s, gid, uid):
                if sub is not None:                              # участники, заявки, журнал чужой гильдии
                    metrics.inc("guild.private_read")
                    return web.json_response({"ok": True, "exists": False, "data": None})
                data = guild_public(data)
            return web.json_response({"ok": True, "exists": data is not None, "data": data})
        if op == "list":
            col = str(body.get("col", ""))
            if not parse_col(col):
                raise web.HTTPBadRequest(text="bad col")
            q = body.get("q") if isinstance(body.get("q"), dict) else {}
            if col != "guilds" and not await is_member(s, col.split("/")[1], uid):
                metrics.inc("guild.private_read")
                return web.json_response({"ok": True, "docs": []})   # участники, заявки, журнал — только своим
            rows = (await s.execute(select(Doc).where(Doc.col == col))).scalars().all()
            mine = set()
            if col == "guilds":                                  # в своей гильдии — всё, в остальных — открытые поля
                mine = {r.path.split("/")[1] for r in (await s.execute(
                    select(Doc).where(Doc.path.like(f"guilds/%/members/{uid}")))).scalars().all()}
            docs = []
            for r in rows:
                try:
                    d_ = json.loads(r.data)
                except ValueError:
                    continue
                if isinstance(d_, dict):
                    if col == "guilds" and r.path.split("/")[1] not in mine:
                        d_ = guild_public(d_)
                    docs.append(doc_view(r.path, d_))
            # кривой запрос (не тройки, не число, разные типы при сортировке) раньше давал ошибку 500
            where = q.get("where") if isinstance(q.get("where"), list) else []
            for w in where[:5]:
                if isinstance(w, list) and len(w) == 3 and isinstance(w[0], str) and w[1] == "==":
                    docs = [d for d in docs if d["data"].get(w[0]) == w[2]]
            order = q.get("order")
            if isinstance(order, list) and order and isinstance(order[0], str):
                f = order[0]
                desc = len(order) > 1 and order[1] == "desc"

                def key(d, f=f):
                    v = d["data"].get(f)
                    if v is None:
                        return (1, 0, 0, "")                   # без поля — в конце
                    if _num(v):
                        return (0, 0, -v if desc else v, "")
                    return (0, 1, 0, str(v))
                docs.sort(key=key)
                if desc:                                       # строки тоже по убыванию, пустые — всё равно в конце
                    nums = [d for d in docs if key(d)[:2] == (0, 0)]
                    strs = sorted((d for d in docs if key(d)[:2] == (0, 1)), key=lambda d: str(d["data"].get(f)), reverse=True)
                    docs = nums + strs + [d for d in docs if key(d)[0] == 1]
            try:
                limit = max(1, min(200, int(q.get("limit") or 200)))
            except (TypeError, ValueError, OverflowError):
                limit = 200
            return web.json_response({"ok": True, "docs": docs[:limit]})
        if op in ("set", "update", "delete", "add"):
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            if op == "add":
                col = str(body.get("col", ""))
                if not parse_col(col) or col == "guilds":
                    raise web.HTTPBadRequest(text="bad col")
                path = f"{col}/a{int(time.time()*1000):x}{secrets.token_hex(3)}"
            else:
                path = str(body.get("path", ""))
            data = await check_write(s, "add" if op == "add" else op, path, data, uid)
            gid, sub, did = parse_path(path)
            if op == "add" and sub == "log":
                # автора записи подписывает сервер (позывной из сохранения): участник может написать любой текст,
                # но не от чужого имени — в журнале видно, кто на самом деле добавил запись
                nick = (await s.execute(select(GameSave.nick).where(GameSave.tg_id == user["id"]))).scalar()
                data["by"] = public_name(nick, user["name"])
            if op == "delete":
                row, cur = await doc_get(s, path)
                if row:
                    if sub is None:
                        await guild_delete_all(s, gid)
                    else:
                        await s.execute(Doc.__table__.delete().where(Doc.path == path))
                    if sub == "members":
                        _, g = await doc_get(s, f"guilds/{gid}")
                        if g and g.get("leader") == did:
                            # лидер удалил свою запись (старый клиент так распускает гильдию): без лидера
                            # гильдия не остаётся — распускаем её целиком
                            await guild_delete_all(s, gid)
                        elif g:
                            # вклад ушедшего остаётся в казне: казна = сумма вкладов участников − spent
                            donated = (cur or {}).get("donated") or 0
                            if _num(donated) and donated:
                                g["spent"] = (g.get("spent") or 0) - donated
                                await doc_put(s, f"guilds/{gid}", g)
            elif op == "update":
                row, cur = await doc_get(s, path)
                if cur is None:
                    raise web.HTTPNotFound(text="no doc")
                if data:
                    await doc_put(s, path, {**cur, **data})
            else:
                if sub is None:
                    await guild_delete_all(s, gid)       # на случай старых записей с тем же id
                await doc_put(s, path, data)
            if sub == "members":
                await guild_recount(s, gid)
            await s.commit()
            # кому сообщить об изменении: участникам гильдии в сети (считаем до обновления — при роспуске
            # и исключении они гильдию уже потеряют) и самому затронутому игроку (принятому, исключённому)
            notify = [c.uid for c in list(hub.conns.values()) if c.info.get("gid") == gid]
            if did and did.isdigit():
                notify.append(int(did))
            if sub in (None, "members"):
                affected = [int(did)] if sub == "members" and did.isdigit() else \
                    [c.uid for c in list(hub.conns.values()) if c.info.get("gid") == gid]
                if sub == "members" or op == "delete":
                    affected += [c.uid for c in list(hub.conns.values()) if c.info.get("gid") == gid]
                await refresh_guild(affected)              # тег над головой и «союзник или нет» — сразу
            if guild_change_notifies(op, sub, did, uid, data):
                notify_guild(gid, notify)
            return web.json_response({"ok": True, "id": path.rsplit("/", 1)[1]})
    raise web.HTTPBadRequest(text="bad op")


# ---------- позывной: проверка, что имя свободно ----------
RESERVED_NICKS = {"пилот", "pilot", "admin", "админ", "administrator", "администратор", "moderator", "модератор", "system", "система"}
# кириллица, похожая на латиницу (и цифры, похожие на буквы): «Аdmin» с русской А — тот же «admin»
_LOOKALIKE = str.maketrans({"а": "a", "е": "e", "ё": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "к": "k",
                            "м": "m", "т": "t", "в": "b", "н": "h", "і": "i", "ї": "i", "ј": "j", "ѕ": "s", "ԁ": "d",
                            "0": "o", "1": "i", "l": "i", "3": "e", "4": "a", "5": "s", "_": "", "-": "", " ": ""})


def nick_skeleton(name):
    return str(name).lower().translate(_LOOKALIKE)


_RESERVED_SKELETONS = {nick_skeleton(n) for n in RESERVED_NICKS}


def reserved_nick(name):
    return nick_skeleton(name) in _RESERVED_SKELETONS


def valid_nick(name):
    return 3 <= len(name) <= 16 and name == name.strip() and "  " not in name and all(ch.isalnum() or ch in "_- " for ch in name)


def public_name(nick, tg_name=""):
    """Имя, которое видят другие игроки (чат, мир, маркет, рейтинг).

    Позывной из сохранения сервер уже проверил. Если его нет, раньше показывалось имя из Telegram как есть —
    без проверки: можно было писать в чат как «Админ» или «Система». Теперь имя из Telegram очищается так же,
    как позывной (буквы, цифры, пробел, _ и -), а запрещённое или слишком короткое заменяется на «Пилот»."""
    if nick:
        return str(nick)[:16]
    name = "".join(ch for ch in str(tg_name or "") if ch.isalnum() or ch in "_- ")
    name = " ".join(name.split())[:16].strip()
    return name if valid_nick(name) and not reserved_nick(name) else "Пилот"


async def api_name(request):
    body, user = await read_auth(request)
    name = str(body.get("name", "")).strip()
    if not valid_nick(name):
        return web.json_response({"ok": False, "error": "3–16 символов: буквы, цифры, пробел, _ или -"})
    if reserved_nick(name):
        return web.json_response({"ok": False, "error": "Этот позывной нельзя использовать"})
    async with saveguard.player_lock(user["id"]), NICK_LOCK, SessionLocal() as s:     # по очереди с сохранением; ник — под общим замком
        taken = (await s.execute(select(GameSave).where(func.lower(GameSave.nick) == name.lower(), GameSave.tg_id != user["id"]).limit(1))).scalars().first()
        if taken:
            return web.json_response({"ok": False, "error": "Этот позывной уже занят"})
        row = (await s.execute(select(GameSave).where(GameSave.tg_id == user["id"]))).scalar_one_or_none()
        if not row:
            row = GameSave(tg_id=user["id"], username=user["username"], name=user["name"], data="", updated=int(time.time()))
            s.add(row)
        row.nick = name
        await s.commit()
    set_online_nick(user["id"], name)
    return web.json_response({"ok": True})


# ---------- маркет: торговля между игроками за лом ----------
MARKET_FEE = 0.05
MARKET_MAX_LOTS = 20         # лотов одного продавца одновременно (было 10; решение владельца 15.12.2026)
# Снаряжение (вещь с номером из реестра) за GRAM — с 15 ур. по подтверждённому сервером опыту: отсекает однодневные
# аккаунты, а настоящий новичок доходит до 15-го за первые 1–2 дня (решение владельца 15.12.2026)
MARKET_GEAR_LVL = 15
# Нижняя цена снаряжения на маркете по грейду, GRAM за вещь (решение владельца 16.12.2026). Зеркало MK_GEAR_MIN в игре
GEAR_MIN_PRICE = (0.1, 0.5, 3.0, 3.0)


def gear_min_error(g):
    g = max(0, min(3, int(g or 0)))
    return f"{('Серое', 'Зелёное', 'Синее', 'Золотое')[g]} снаряжение — не дешевле {GEAR_MIN_PRICE[g]:g} GRAM".replace(".", ",")
def lot_view_d(r):
    return {"id": r["id"], "seller_id": r["seller_id"], "seller": r["seller"], "item": r["item"], "price": gram.g(r["price"]), "ts": r["created"] * 1000}
# Позывные проверяются на занятость и записываются под одним замком (сервер — один процесс): раньше два игрока,
# нажавшие «сохранить» с одним и тем же ником одновременно, оба проходили проверку и получали одинаковый позывной.
NICK_LOCK = asyncio.Lock()
ITEM_ID = re.compile(r"^[a-z0-9_]{2,24}$")


def clean_item(it):
    if not isinstance(it, dict) or not ITEM_ID.match(str(it.get("id", ""))):
        return None
    try:
        return {"id": it["id"], "g": max(0, min(3, int(it.get("g", 0)))), "e": max(0, min(15, int(it.get("e", 0)))), "n": max(1, min(999, int(it.get("n", 1))))}
    except (TypeError, ValueError, OverflowError):
        return None


def lot_view(r):
    return {"id": r.id, "seller_id": str(r.seller_id), "seller": r.seller_nick, "item": json.loads(r.item), "price": gram.g(r.price), "ts": r.created * 1000}


async def api_market(request):
    body, user = await read_auth(request)
    op = request.match_info["op"]
    uid = user["id"]
    async with SessionLocal() as s:
        if op == "list":
            rows = await marketq.market_rows(s)
            page, total = marketq.market_filter(rows, body)
            avg = await marketq.market_avg(s)
            counts = {}
            for r in rows:                                     # сколько лотов каждого предмета — для счётчиков разделов
                counts[r["item"].get("id")] = counts.get(r["item"].get("id"), 0) + 1
            keys = {f'{r["item"].get("id")}:{int(r["item"].get("g", 0) or 0)}' for r in page}
            return web.json_response({"ok": True, "lots": [lot_view_d(r) for r in page], "total": total, "all": len(rows),
                                      "counts": counts, "avg": {k: [gram.g(avg[k][0]), avg[k][1]] for k in keys if k in avg}})
        if op == "mine":
            rows = (await s.execute(select(MarketLot).where(MarketLot.seller_id == uid).order_by(MarketLot.created.desc()))).scalars().all()
            hist = (await s.execute(select(MarketHist).where(MarketHist.tg_id == uid).order_by(MarketHist.ts.desc()).limit(60))).scalars().all()
            bought = gram.g(sum(x.price for x in hist if x.kind == "buy"))
            sold = gram.g(sum(x.price for x in hist if x.kind == "sell"))
            return web.json_response({"ok": True, "lots": [lot_view(r) for r in rows], "bought": bought, "sold": sold,
                                      "hist": [{"kind": x.kind, "item": json.loads(x.item), "price": gram.g(x.price), "other": x.other, "ts": x.ts * 1000} for x in hist]})
        if op == "create":
            item = clean_item(body.get("item"))
            # цена в GRAM → нано-GRAM. Строки "inf"/"nan" раньше давали OverflowError и ошибку 500
            price = int(round(finite(body.get("price"), 0) * gram.NANO))
            if not item or price < gram.NANO // 100 or price > 100_000 * gram.NANO:
                return web.json_response({"ok": False, "error": "Неверный лот"})
            # самоцветы — не дешевле GEM_MIN_PRICE за штуку (как в LIBERTY): цена лота — за всю стопку
            if item["id"] in items.GEMS and price < round(items.GEM_MIN_PRICE * gram.NANO) * item["n"]:
                gmin = f"{items.GEM_MIN_PRICE:g}".replace(".", ",")
                return web.json_response({"ok": False, "error": f"Самоцветы — не дешевле {gmin} GRAM за штуку"})
            if isinstance(body.get("item"), dict) and body["item"].get("uid"):
                item["uid"] = str(body["item"]["uid"])[:24]
            if item.get("uid") and price < round(GEAR_MIN_PRICE[item["g"]] * gram.NANO):
                return web.json_response({"ok": False, "error": gear_min_error(item["g"])})
            if item.get("uid") and not user.get("admin"):
                # снаряжение за GRAM — с 15 ур.: уровень по опыту, который подтвердил сервер, без запаса
                import progress
                if progress.floor_lvl(await progress.prog_of(s, uid)) < MARKET_GEAR_LVL:
                    return web.json_response({"ok": False, "error": f"Снаряжение на маркете продаётся с {MARKET_GEAR_LVL} уровня"})
            # выставление лотов одного продавца — по очереди: раньше одновременные запросы все видели «меньше лимита»
            async with saveguard.player_lock(("market", uid)):
                count = (await s.execute(select(func.count()).select_from(MarketLot).where(MarketLot.seller_id == uid))).scalar()
                if count >= MARKET_MAX_LOTS:
                    return web.json_response({"ok": False, "error": f"Не больше {MARKET_MAX_LOTS} лотов одновременно"})
                real, err = await items.escrow_for_market(s, uid, item)     # только вещи из реестра сервера
                if err:
                    return web.json_response({"ok": False, "error": err})
                if real.get("uid") and price < round(GEAR_MIN_PRICE[max(0, min(3, int(real.get("g", 0) or 0)))] * gram.NANO):
                    await s.rollback()                                       # грейд — по реестру, а не по словам телефона
                    return web.json_response({"ok": False, "error": gear_min_error(real.get("g", 0))})
                save_row = (await s.execute(select(GameSave).where(GameSave.tg_id == uid))).scalar_one_or_none()
                nick = public_name(save_row.nick if save_row else "", user["name"])
                s.add(MarketLot(seller_id=uid, seller_nick=nick, item=json.dumps(real), price=price, created=int(time.time())))
                await s.commit()
            marketq.lots_dirty()
            return web.json_response({"ok": True})
        if op in ("buy", "cancel"):
            try:
                lot_id = int(body.get("id"))
            except (TypeError, ValueError):
                return web.json_response({"ok": False, "error": "Нет такого лота"})
            lot = (await s.execute(select(MarketLot).where(MarketLot.id == lot_id))).scalar_one_or_none()
            if not lot:
                return web.json_response({"ok": False, "error": "Лот уже продан или снят"})
            item = json.loads(lot.item)
            if op == "cancel":
                if lot.seller_id != uid:
                    return web.json_response({"ok": False, "error": "Это не твой лот"})
                if not await _take_lot(s, lot_id, seller=uid):
                    return web.json_response({"ok": False, "error": "Лот уже продан или снят"})
                await items.market_transfer(s, item, uid)                 # вещь возвращается продавцу
                await s.commit()
                marketq.lots_dirty()
                return web.json_response({"ok": True, "item": item})
            if lot.seller_id == uid:
                return web.json_response({"ok": False, "error": "Нельзя купить свой лот"})
            buyer = (await s.execute(select(GameSave).where(GameSave.tg_id == uid))).scalar_one_or_none()
            buyer_nick = public_name(buyer.nick if buyer else "", user["name"])
            # кошельки создаём заранее: создание кошелька — отдельная транзакция, и она не должна
            # оказаться между «забрали лот» и «списали GRAM»
            bw = await gram.wallet_of(s, uid)
            await gram.wallet_of(s, lot.seller_id)
            # 1) забираем лот: DELETE … RETURNING. Из двух одновременных покупателей строку получит один,
            #    второй увидит 0 строк и ничего не заплатит
            if not await _take_lot(s, lot_id):
                return web.json_response({"ok": False, "error": "Лот уже продан или снят"})
            # 2) списываем GRAM атомарно; не хватило — откатываем всю операцию, лот остаётся на маркете
            from_locked = min(bw.locked or 0, lot.price)          # игровые GRAM из звёзд тратятся первыми
            if not await gram.move(s, uid, -lot.price, "market_buy", f"mkb:{lot_id}", "Маркет: покупка"):
                await s.rollback()
                return web.json_response({"ok": False, "error": "Не хватает GRAM"})
            if from_locked:
                await gram.adjust_locked(s, uid, -from_locked)
            payout = max(1, int(lot.price * (1 - MARKET_FEE)))
            await gram.move(s, lot.seller_id, payout, "market_sell", f"mks:{lot_id}", "Маркет: продажа")
            # игровые GRAM покупателя остаются игровыми и у продавца: через маркет звёзды не превратить в выводимые GRAM
            if from_locked:
                await gram.adjust_locked(s, lot.seller_id, int(from_locked * (1 - MARKET_FEE)))
            await items.market_transfer(s, item, uid)                     # вещь переходит покупателю
            now_ = int(time.time())
            s.add(MarketHist(tg_id=uid, kind="buy", item=lot.item, price=lot.price, other="@" + lot.seller_nick, ts=now_))
            s.add(MarketHist(tg_id=lot.seller_id, kind="sell", item=lot.item, price=lot.price, other="@" + buyer_nick, ts=now_))
            await s.commit()
            marketq.lots_dirty()
            funnel.mark(uid, "market")
            funnel.mark(lot.seller_id, "market")
            gram_amt = lot.price / gram.NANO                              # задания сезона: покупки и продажи на маркете
            await seasonpts.add_trade(uid, lot.seller_id, gram_amt)    # с лимитом на пару: без «стирки» между своими аккаунтами
    if op == "buy":
        await push_to_player(lot.seller_id, {"t": "gram", "text": f"Маркет: лот продан, +{gram.g(payout)} GRAM", "refresh": True})
        return web.json_response({"ok": True, "item": item})
    raise web.HTTPBadRequest(text="bad op")


async def _take_lot(s, lot_id, seller=None):
    """Атомарно снять лот с маркета. True — именно этот запрос его забрал."""
    t = MarketLot.__table__
    q = t.delete().where(t.c.id == lot_id)
    if seller is not None:
        q = q.where(t.c.seller_id == seller)
    return (await s.execute(q.returning(t.c.id))).first() is not None


# ---------- TON Connect: манифест и иконка игры ----------
async def tonconnect_manifest(request):
    base = (WEBAPP_URL or f"{request.scheme}://{request.host}/").rstrip("/")
    return web.json_response({"url": base, "name": "MetalWar", "iconUrl": base + "/icon.png"}, headers={"Access-Control-Allow-Origin": "*"})


async def icon_png(request):
    return web.FileResponse(Path(__file__).parent / "icon.png", headers={"Access-Control-Allow-Origin": "*"})


# ---------- рейтинг по боевой мощи ----------
# Рейтинг одинаков для всех: список строится раз в TOP_TTL секунд, а не на каждое открытие. Раньше одно открытие
# читало 100 сохранений целиком (колонка data, до ~30 МБ) ради ника, уровня и боевой мощи.
TOP_TTL = 15
_top_cache = {}                       # kind -> (время, данные)
_top_locks = {"players": asyncio.Lock(), "guilds": asyncio.Lock()}


async def _top_players(s):
    guild_rows = (await s.execute(select(Doc.path, Doc.data).where(Doc.col == "guilds"))).all()
    guilds = {path.split("/")[1]: json.loads(data) for path, data in guild_rows}
    rows = (await s.execute(select(GameSave.tg_id, GameSave.nick, GameSave.name, GameSave.lvl, GameSave.cls, GameSave.bm)
                            .where(GameSave.bm > 0).order_by(GameSave.bm.desc()).limit(100))).all()
    # гильдия — по записям участников на сервере (guild_id в сохранении присылает телефон, его можно подделать)
    gid_of = {}
    ids = {str(r.tg_id) for r in rows}
    for (path,) in (await s.execute(select(Doc.path).where(Doc.col.like("guilds/%/members")))).all():
        parts = path.split("/")
        if len(parts) == 4 and parts[3] in ids and parts[1] in guilds:
            gid_of.setdefault(parts[3], parts[1])
    return [{"id": str(r.tg_id), "nick": public_name(r.nick, r.name), "lvl": r.lvl, "cls": r.cls, "bm": r.bm,
             "tag": (guilds.get(gid_of.get(str(r.tg_id))) or {}).get("tag", "")} for r in rows]


async def _top_guilds(s):
    guild_rows = (await s.execute(select(Doc.path, Doc.data).where(Doc.col == "guilds"))).all()
    guilds = {path.split("/")[1]: json.loads(data) for path, data in guild_rows}
    uids = {}
    for (path,) in (await s.execute(select(Doc.path).where(Doc.col.like("guilds/%/members")))).all():
        gid = path.split("/")[1]
        uid = path.rsplit("/", 1)[1]
        if uid.isdigit():
            uids.setdefault(gid, []).append(int(uid))
    all_ids = [i for lst in uids.values() for i in lst]
    bms = {}
    if all_ids:
        for tg_id, bm in (await s.execute(select(GameSave.tg_id, GameSave.bm).where(GameSave.tg_id.in_(all_ids)))).all():
            bms[tg_id] = bm or 0
    items = []
    for gid, g in guilds.items():
        members = uids.get(gid, [])
        items.append({"id": gid, "name": g.get("name", ""), "tag": g.get("tag", ""), "emblem": g.get("emblem"),
                      "level": g.get("level", 1), "count": len(members), "bm": sum(bms.get(m, 0) for m in members)})
    items.sort(key=lambda x: x["bm"], reverse=True)
    member_of = {m: gid for gid, lst in uids.items() for m in lst}
    return items, member_of


async def _top_cached(kind, build):
    hit = _top_cache.get(kind)
    if hit and time.time() - hit[0] < TOP_TTL:
        return hit[1]
    async with _top_locks[kind]:                     # одновременные открытия ждут один запрос, а не делают свой
        hit = _top_cache.get(kind)
        if hit and time.time() - hit[0] < TOP_TTL:
            return hit[1]
        async with SessionLocal() as s:
            data = await build(s)
        _top_cache[kind] = (time.time(), data)
        metrics.inc(f"top.build.{kind}")
        return data


async def api_top(request):
    body, user = await read_auth(request)
    kind = body.get("kind")
    if kind == "players":
        items = await _top_cached("players", _top_players)
        async with SessionLocal() as s:
            my_bm = (await s.execute(select(GameSave.bm).where(GameSave.tg_id == user["id"]))).scalar() or 0
            my_rank = None
            if my_bm > 0:
                my_rank = (await s.execute(select(func.count()).select_from(GameSave).where(GameSave.bm > my_bm))).scalar() + 1
        return web.json_response({"ok": True, "items": items, "me": {"rank": my_rank, "bm": my_bm}})
    if kind == "guilds":
        items, member_of = await _top_cached("guilds", _top_guilds)
        my_gid = member_of.get(user["id"])
        my_rank = next((i + 1 for i, it in enumerate(items) if it["id"] == my_gid), None)
        return web.json_response({"ok": True, "items": items[:50], "me": {"rank": my_rank, "id": my_gid}})
    raise web.HTTPBadRequest(text="bad kind")


# ---------- живой мир: WebSocket ----------
hub = realtime.Hub(max_per_uid=WS_MAX_PER_UID)
clients = {}                 # ws -> данные игрока (совместимость со старым кодом; ведётся вместе с hub)
last_seen = {}               # tg_id -> время выхода из игры (для «заходил в …»)
STATE = {"ready": False, "stopping": False, "tasks": {}, "runner": None}


async def api_presence(request):
    """Кто из списка сейчас в игре и когда каждый заходил последний раз."""
    body, user = await read_auth(request)
    ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()][:200]
    out = {}
    if ids:
        async with SessionLocal() as s:
            rows = (await s.execute(select(GameSave.tg_id, GameSave.updated).where(GameSave.tg_id.in_(ids)))).all()
        db = {a: (b or 0) for a, b in rows}
        now_ = int(time.time())
        for i in ids:
            on = hub.is_online(i)
            out[str(i)] = {"online": on, "last": (now_ if on else max(db.get(i, 0), int(last_seen.get(i, 0)))) * 1000}
    return web.json_response({"ok": True, "p": out})
chat_history = deque(maxlen=60)
chat_seq = [0]               # монотонный номер сообщения чата
GUILD_HISTORY = 50           # последние сообщения чата гильдии: вошедший в игру видит, о чём говорили без него
guild_history = {}           # id гильдии -> deque сообщений (в памяти, как и мировой чат)

# ---------- пати (до 4 игроков, живёт в памяти сервера) ----------
PARTY_MAX = 4


def party_cap(pid):
    """Сколько человек помещается в пати: в группе элитной фарм-зоны — ровно elite.SIZE, в «Сотрудничестве» — coop.SIZE."""
    pt = parties.get(pid, {})
    return elite.SIZE if pt.get("elite") else coop.SIZE if pt.get("coop") else PARTY_MAX
parties = {}                 # id пати -> {"id", "leader", "members": [tg_id, ...]}
member_party = {}            # tg_id -> id пати
invites = {}                 # tg_id приглашённого -> {tg_id пригласившего: время}
invite_log = {}              # tg_id пригласившего -> времена приглашений за последнюю минуту
INVITE_AGAIN = 30            # того же игрока — не чаще раза в 30 с (приглашение живёт 60 с)
INVITES_PER_MIN = 4
last_heal = {}               # tg_id -> время последнего лечения
med_bucket = {}              # tg_id Ремонтника -> [запас лечения, время] (сколько он может вылечить в секунду)
med_shield = {}              # tg_id Ремонтника -> время последнего щита
MED_RANGE = 460              # с запасом к дальности умений на телефоне (380) и задержке позиций
MED_PVP = 0.6                # лечение по цели в PvP-бою слабее на 40%
MED_PVP_SELF = 0.45          # самолечение Ремонтника в PvP-бою — зеркало game.html (телефон присылает число до урезания)
# ---------- баланс классов в PvP (зеркало game.html → CLASSES, сверяет test_class_balance.py) ----------
# Множитель класса в бою с пилотами: предел урона удара (и обычного, и умения) умножается на него, сам удар телефон
# умножает на √множителя. Раньше предел был один на всех: с хорошим снаряжением удар упирался в него у любого класса,
# урон выравнивался, а прочность и броня — нет, и «танки» выигрывали почти все дуэли. Подобрано моделью дуэлей.
PVP_HIT_K = {"guard": 0.6, "reaper": 1.04, "sniper": 1.3, "techno": 1.12, "ghost": 1.5, "glyph": 0.88, "medic": 0.94}
# Наибольшее оглушение пилота умением (сек) и замедление умением (доля) у класса; у остальных классов не пропускаем.
PVP_SKILL_STUN = {"guard": 0.9, "techno": 0.7}
PVP_SKILL_SLOW = {"guard": 0.3, "reaper": 0.4, "ghost": 0.3, "glyph": 0.4}
# Щит на себя от умений (Броневой контур, Печать отражения, Силовое поле): (наибольшее снижение урона, длительность, не чаще раза в N сек).
# Снижение применяет сервер, как у Щит-контура Ремонтника, — иначе он считал бы урон без щита и «добивал» живого.
# N — чуть меньше самой короткой честной перезарядки (10 уровень умения, «Холодный расчёт», «Циклотрон», сет): чаще — только подделка.
SELF_SHIELD = {"guard": (0.18, 10.0, 11.0), "glyph": (0.25, 7.0, 10.5), "techno": (0.2, 7.0, 6.0)}
self_shield = {}             # tg_id -> время последнего щита на себя


def put_shield(tgt, v, dur):
    """Щит на пилота: сильный щит не перебивается слабым, пока действует."""
    now = time.time()
    if tgt.get("shield_until", 0) > now and tgt.get("shield_v", 0) > v:
        return
    tgt["shield_v"], tgt["shield_until"] = v, now + dur
# Командный опыт — только тем, кто в пределах экрана от убившего. Мир рисуется 1:1 в CSS-пикселях, робот стоит
# по центру: половина экрана телефона ≈ 195 × 420 px. Небольшой запас — на задержку позиций по сети.
PXP_HALF_W = 220
PXP_HALF_H = 440


# Разница уровней в пати: до 10 — опыт полностью, от 10 до 30 — плавно урезается, больше 30 — не даётся.
# Так высокий уровень не может «таскать» твинка. Уровни — серверные (info["lvl"] ограничен пределом сервера).
PXP_FULL_GAP = 10
PXP_MAX_GAP = 30


def pxp_gap_mult(lvl_a, lvl_b):
    """Доля командного опыта по разнице уровней убившего и получателя: 1.0 … 0.0."""
    gap = abs(int(lvl_a or 1) - int(lvl_b or 1))
    if gap <= PXP_FULL_GAP:
        return 1.0
    if gap > PXP_MAX_GAP:
        return 0.0
    return round(1 - (gap - PXP_FULL_GAP) / (PXP_MAX_GAP - PXP_FULL_GAP + 1), 3)


PXP_SHARE = 0.4             # союзникам рядом — 40% базового опыта за убийство


async def share_party_xp(info, base_exp):
    """Опыт пати за убийства, которые сервер засчитал (items.process_kills): союзникам на экране, живым,
    с поправкой на разницу уровней. Базовый опыт моба — без бонусов VIP и событий убившего."""
    pid = member_party.get(info["id"])
    if not pid or pid not in parties:
        return
    share = int(base_exp * PXP_SHARE)
    if share <= 0:
        return
    for m in list(parties[pid]["members"]):
        i = online(m)
        if m != info["id"] and i and not i.get("dead") and in_party_view(info, i):     # далеко или мёртв — опыта нет
            got = int(share * pxp_gap_mult(info.get("lvl"), i.get("lvl")))              # большая разница уровней — меньше или ноль
            if got > 0:
                await push_to_player(m, {"t": "pxp", "amount": got, "from": info["nick"]})


def in_party_view(a, b):
    """Союзник b виден на экране у a (одна локация, по прямоугольнику экрана, не по кругу)."""
    if a.get("loc") != b.get("loc"):
        return False
    try:
        return abs(b["x"] - a["x"]) <= PXP_HALF_W and abs(b["y"] - a["y"]) <= PXP_HALF_H
    except (KeyError, TypeError):
        return False


def med_budget(uid, lvl):
    """Запас лечения Ремонтника: копится 20 + 6·уровень в секунду, не больше 8 секунд накопления."""
    rate = 20 + 6 * max(1, int(lvl or 1))
    now = time.time()
    b = med_bucket.get(uid)
    if not b:
        b = med_bucket[uid] = [rate * 8.0, now]
    b[0] = min(rate * 8.0, b[0] + (now - b[1]) * rate)
    b[1] = now
    return b


def online(uid):
    """Данные игрока в сети или None. Теперь через индекс, без перебора всех соединений."""
    return hub.info_of(uid)


def set_online_nick(uid, nick):
    """Ник над головой и в чате задаёт сервер (из сохранения), а не каждое сообщение телефона."""
    for c in list(hub.by_uid.get(uid, [])):
        c.info["nick"] = public_name(nick, c.info["name"])


async def guild_of(s, uid):
    """Гильдия игрока по документам гильдий на сервере: (id, тег, название, значок, цвет, уровень 1…30) или None."""
    rows = (await s.execute(select(Doc.path).where(Doc.col.like("guilds/%/members"), Doc.path.like(f"guilds/%/members/{uid}"))
                            .order_by(Doc.updated.desc()))).all()
    for (path,) in rows:
        parts = path.split("/")
        if len(parts) != 4 or parts[3] != str(uid):
            continue
        _, g = await doc_get(s, f"guilds/{parts[1]}")
        if not isinstance(g, dict):
            continue                                        # гильдию удалили, а запись участника осталась
        e = g.get("emblem") if valid_emblem(g.get("emblem")) else {}
        return (parts[1], str(g.get("tag", ""))[:4], str(g.get("name", ""))[:20], e.get("icon", ""), e.get("color", ""),
                guildlevels.clamp(g.get("level")))
    return None


def apply_guild(uid, g):
    """Гильдия игрока в сети: id, тег, название и эмблема — в info; уровень — в guildlevels (бонус участникам
    расширяет пределы сервера: PvP, урон по боссам, БМ). g — кортеж из guild_of (5 или 6 полей) или None."""
    new_gid = g[0] if g else ""
    if g:
        guildlevels.remember(uid, g[5] if len(g) > 5 else 1)
    else:
        guildlevels.forget(uid)
    for c in list(hub.by_uid.get(uid, [])):
        i = c.info
        old_gid = i.get("gid") or ""
        i["gid"], i["gt"], i["gn"], i["gi"], i["gc"] = tuple(g[:5]) if g else ("", "", "", "", "")
        hist = guild_history.get(new_gid) if new_gid and new_gid != old_gid else None
        if hist:                                         # только что вступил — недавняя переписка гильдии
            c.push(realtime.encode({"t": "chat_hist", "g": new_gid, "list": list(hist)}))


# Раньше телефон опрашивал данные гильдии раз в 3 секунды всегда (~1,7 запроса в секунду на игрока в гильдии).
# Теперь, пока вкладка «Гильдия» закрыта, он опрашивает только саму гильдию и состав, раз в минуту, а о важных
# изменениях сервер сообщает сам — сообщением gdb, по нему телефон перечитывает данные сразу.
GUILD_STAT_KEYS = {"xp", "lvl", "nick", "bm"}    # участник раз в минуту обновляет свои цифры — гильдию не будим


def guild_change_notifies(op, sub, did, uid, data):
    """Сообщать ли участникам об изменении документа гильдии: да — о самой гильдии и составе (вступил, ушёл,
    исключён, сменилась роль). Заявки и журнал видны только во вкладке «Гильдия»: пока она открыта,
    телефон опрашивает их сам."""
    if sub is None:
        return True
    if sub != "members":
        return False
    return not (op == "update" and did == uid and set(data or {}) <= GUILD_STAT_KEYS)


def notify_guild(gid, uids=()):
    """Участникам гильдии в сети и затронутым игрокам — сигнал перечитать данные гильдии."""
    note = realtime.encode({"t": "gdb", "g": gid})
    uids = set(uids)
    for c in list(hub.conns.values()):
        if c.uid in uids or (gid and c.info.get("gid") == gid):
            c.push(note)


async def refresh_guild(uids):
    """Перечитать гильдию игроков в сети (после вступления, выхода, исключения, правки гильдии)."""
    uids = [u for u in set(uids) if hub.is_online(u)]
    if not uids:
        return
    try:
        async with SessionLocal() as s:
            for uid in uids:
                apply_guild(uid, await guild_of(s, uid))
    except Exception:
        log.exception("гильдия: не удалось обновить %s", uids)


PVP_COMBAT_SEC = 10          # столько секунд после своего удара или удара по тебе нельзя сменить локацию
# Погибший в бою возвращается в ангар через 2,2 с (game.html). Уйти из боя «смертью» можно, только если сервер
# сам засчитал смерть или телефон сообщает о ней не меньше этого времени, стоя на месте (и всё это время
# его можно добить). Раньше хватало одного сообщения pos с dead:true — так уходили из PvP в безопасную зону.
DEAD_MIN_SEC = 1.5


def pvp_combat_left(info):
    left = max(info.get("pvp_last", 0) + PVP_COMBAT_SEC - time.time(), pvpguard.combat_left(info["id"]))
    return max(0, int(left + 0.999))


def in_pvp_combat(info):
    """Игрок недавно бил другого игрока или его били (админов не держим)."""
    return not info.get("admin") and pvp_combat_left(info) > 0


def death_confirmed(info, now=None):
    """Смерть, с которой можно покинуть локацию в бою: засчитана сервером или длится не меньше DEAD_MIN_SEC."""
    now = now or time.time()
    if info.get("srv_dead_until", 0) > now:
        return True
    return bool(info.get("dead")) and now - info.get("dead_since", now) >= DEAD_MIN_SEC


def same_guild(a, b):
    """Союзники по гильдии — по id гильдии, который знает сервер (тег присылал телефон, его можно было подделать)."""
    return bool(a.get("gid")) and a.get("gid") == b.get("gid")


def party_payload(pid):
    pt = parties.get(pid)
    if not pt:
        return None
    members = []
    for uid in pt["members"]:
        i = online(uid) or {}
        members.append({"id": uid, "nick": i.get("nick", "?"), "lvl": i.get("lvl", 1), "cls": i.get("cls", ""),
                        "hp": i.get("hp", 0), "mhp": i.get("mhp", 1), "loc": i.get("loc", ""), "online": bool(i)})
    return {"id": pid, "leader": pt["leader"], "members": members, "elite": bool(pt.get("elite")), "coop": bool(pt.get("coop")),
            "open": elite.is_open(pid) or coop.is_open(pid)}


async def send_party(pid, extra_uids=()):
    members = set(parties.get(pid, {}).get("members", []))
    text = realtime.encode({"t": "party", "party": party_payload(pid)})
    for uid in members | set(extra_uids):
        hub.to_uid(uid, text if uid in members else {"t": "party", "party": None})


async def party_leave(uid, kicked=False):
    pid = member_party.pop(uid, None)
    if not pid or pid not in parties:
        return
    pt = parties[pid]
    if uid in pt["members"]:
        pt["members"].remove(uid)
    await push_to_player(uid, {"t": "party", "party": None})
    if kicked:
        await push_to_player(uid, {"t": "pinfo", "text": "Тебя исключили из пати"})
    if pt.get("elite") and pt["members"] and not elite.run_of_pid(pid):
        # группа элитной зоны не распадается, пока в ней есть лидер: место освободилось — снова в «Открытых группах»
        if pt["leader"] == uid:
            pt["leader"] = pt["members"][0]
        elite.set_open(pid, True)
        await send_party(pid)
        return
    if pt.get("coop") and pt["members"]:
        # группа «Сотрудничества» тоже не распадается: до забега место снова в «Открытых группах», а в забеге
        # оставшийся ждёт напарника (обрыв связи) — вернувшийся снова попадает в эту же группу (coop_rejoin)
        if pt["leader"] == uid:
            pt["leader"] = pt["members"][0]
        coop.set_open(pid, not coop.run_of_pid(pid))
        await send_party(pid)
        return
    if len(pt["members"]) <= 1:
        elite.set_open(pid, False)
        coop.set_open(pid, False)
        for rest in pt["members"]:
            member_party.pop(rest, None)
            await push_to_player(rest, {"t": "party", "party": None})
            await push_to_player(rest, {"t": "pinfo", "text": "Пати распущена"})
        parties.pop(pid, None)
        return
    if pt["leader"] == uid:
        pt["leader"] = pt["members"][0]
    await send_party(pid)


async def elite_state(info):
    """Состояние элитной фарм-зоны для окна события: минуты на сегодня, открытые группы, своя группа."""
    uid = info["id"]
    pid = member_party.get(uid)
    groups = []
    for gp, _t in sorted(elite._open.items(), key=lambda kv: kv[1]):
        pt = parties.get(gp)
        if not pt or len(pt["members"]) >= elite.SIZE or elite.run_of_pid(gp):
            continue
        li = online(pt["leader"])
        if not li:
            continue
        groups.append({"pid": gp, "leader": li.get("nick", "?"), "lvl": int(li.get("lvl") or 1), "n": len(pt["members"]),
                       "members": [{"cls": (online(m) or {}).get("cls", "")} for m in pt["members"]]})
        if len(groups) >= 20:
            break
    my = None
    if pid and pid in parties:
        my = {"pid": pid, "open": elite.is_open(pid), "leader": parties[pid]["leader"] == uid, "run": elite.run_of_pid(pid)}
    return {"t": "elite", "left": int(elite.left(uid)), "limit": elite.LIMIT, "open": groups, "my": my}


async def handle_elite(d, info, conn):
    """Элитная фарм-зона: create — открыть набор (создать группу), join — вступить в открытую группу,
    leave — выйти из группы, enter — лидер заводит полную группу в зону, state — только состояние."""
    op, uid = d.get("op"), info["id"]
    admin = bool(info.get("admin"))
    pid = member_party.get(uid)
    if pid and pid not in parties:
        member_party.pop(uid, None)
        pid = None

    def say(text):
        conn.push(realtime.encode({"t": "pinfo", "text": text}))
    lvl_ok = admin or int(info.get("lvl") or 1) >= elite.MIN_LVL
    limit_txt = f"Лимит {elite.LIMIT // 60} минут в элитной зоне на сегодня исчерпан"
    if op == "create":
        if not lvl_ok:
            say(f"Элитная зона открывается с {elite.MIN_LVL} уровня")
        elif elite.left(uid) < 60:
            say(limit_txt)
        elif pid and parties[pid].get("coop"):
            say("Сначала выйди из группы «Сотрудничества»")
        elif pid and parties[pid]["leader"] != uid:
            say("Открыть набор может только лидер группы")
        elif pid and len(parties[pid]["members"]) >= elite.SIZE:
            say("Группа уже в сборе")
        else:
            if not pid:
                pid = f"e{uid}-{int(time.time())}"
                parties[pid] = {"id": pid, "leader": uid, "members": [uid]}
                member_party[uid] = pid
            parties[pid]["elite"] = True
            elite.set_open(pid, True)
            await send_party(pid)
            say("Группа создана — она видна в «Открытых группах»")
    elif op == "join":
        target = str(d.get("pid") or "")[:48]
        pt = parties.get(target)
        if pid:
            say("Сначала выйди из своей группы")
        elif not pt or not elite.is_open(target) or elite.run_of_pid(target):
            say("Эта группа уже закрыла набор")
        elif len(pt["members"]) >= elite.SIZE:
            say(f"В группе уже {elite.SIZE} человека")
        elif not lvl_ok:
            say(f"Элитная зона открывается с {elite.MIN_LVL} уровня")
        elif elite.left(uid) < 60:
            say(limit_txt)
        else:
            pt["members"].append(uid)
            member_party[uid] = target
            if len(pt["members"]) >= elite.SIZE:
                elite.set_open(target, False)
            await send_party(target)
            for m in pt["members"]:
                if m != uid:
                    await push_to_player(m, {"t": "pinfo", "text": f"{info['nick']} вступил в группу"})
    elif op == "leave":
        if pid:
            await party_leave(uid)
    elif op == "enter":
        if not pid:
            say("Сначала создай группу")
        elif parties[pid]["leader"] != uid:
            say("Войти в зону может только лидер группы")
        else:
            members = list(parties[pid]["members"])
            infos = {m: online(m) for m in members}
            why = elite.check_enter(uid, members, infos, admin=admin)
            busy = [i.get("nick", "?") for i in infos.values() if i and in_pvp_combat(i)]
            if not why and busy:
                why = f"{busy[0]} в бою с игроком — подождите"
            if why:
                say(why)
            else:
                loc = elite.start(pid, members, need=len(members) if admin else elite.SIZE)
                if not loc:
                    say("Все элитные зоны заняты — попробуйте через минуту")
                else:
                    for m in members:
                        await push_to_player(m, {"t": "elite_go", "loc": loc})
                    metrics.inc("elite.start")
    conn.push(realtime.encode(await elite_state(info)))


def elite_where(uid):
    i = online(uid)
    return i.get("loc") if i else None


def elite_tick():
    """Раз в секунду: лимит минут и правило «меньше 3 человек группы в зоне — всех выводит»."""
    now = time.time()
    for loc, uids, why in elite.tick(elite_where, now):
        for u in uids:
            i = online(u)
            if i and i.get("loc") == loc and now - i.get("el_kick", 0) > 3:
                i["el_kick"] = now
                hub.to_uid(u, {"t": "loc_fix", "loc": "lobby", "x": 500, "y": 640, "text": why})
        metrics.inc("elite.kick")


# ---------- Арена PvP (arena.py): 1×1 и команды 2×2…7×7, раунды до 2 побед, только рейтинг ----------
async def arena_ratings(uids, fmt):
    """Рейтинг формата fmt у пилотов — из базы (у кого записи нет — стартовый)."""
    r = {u: arena.RATING0 for u in uids}
    if not uids:
        return r
    async with SessionLocal() as s:
        rows = (await s.execute(select(ArenaStat).where(ArenaStat.tg_id.in_(list(uids)), ArenaStat.fmt == fmt))).scalars().all()
    for row in rows:
        r[row.tg_id] = row.rating
    return r


async def arena_apply(fmt, changes):
    """Итог боя в базу: рейтинг не ниже 0, победы, поражения, ничьи. Строки — по возрастанию tg_id (без взаимных блокировок)."""
    try:
        async with SessionLocal() as s:
            for uid in sorted(changes):
                delta, res = changes[uid]
                await s.execute(insert_ignore(ArenaStat.__table__, tg_id=uid, fmt=fmt, rating=arena.RATING0, wins=0, losses=0, draws=0))
                vals = {"rating": case((ArenaStat.rating + delta > 0, ArenaStat.rating + delta), else_=0)}
                col = {"w": "wins", "l": "losses", "d": "draws"}[res]
                vals[col] = getattr(ArenaStat, col) + 1
                await s.execute(update(ArenaStat).where(ArenaStat.tg_id == uid, ArenaStat.fmt == fmt).values(**vals)
                                .execution_options(synchronize_session=False))
            await s.commit()
        metrics.inc("arena.rated")
    except Exception:
        log.exception("арена: не удалось записать итог боя (формат %s)", fmt)
        metrics.inc("arena.rate_error")


def arena_where(uid):
    i = online(uid)
    return i.get("loc") if i else None


def arena_hp(uid):
    """Доля прочности (с CP) по расчёту сервера — для ничьей по времени."""
    i = online(uid)
    if not i:
        return 0.0
    mhp, mcp = max(1, int(i.get("mhp") or 1)), max(0, int(i.get("mcp") or 0))
    return (max(0, int(i.get("hp") or 0)) + max(0, int(i.get("cp") or 0))) / (mhp + mcp)


def arena_card(uid):
    i = online(uid) or {}
    return {"nick": i.get("nick", "Пилот"), "cls": i.get("cls", ""), "lvl": int(i.get("lvl") or 1)}


def arena_enrich(payload):
    """В сообщения арены — ник, класс и уровень пилотов (модуль arena.py знает только id)."""
    if payload.get("teams"):
        for team in payload["teams"]:
            for m in team:
                m.update(arena_card(m["id"]))
    if payload.get("team") and isinstance(payload["team"], dict):
        payload["team"]["cards"] = [{"id": u, **arena_card(u)} for u in payload["team"]["members"]]
    for c in payload.get("challenges") or ():
        c["nick"] = arena_card(c["by"])["nick"]
    for v in payload.get("invites") or ():
        v["nick"] = arena_card(v["leader"])["nick"]
    return payload


def arena_death(victim, killer):
    """Пилот пал на арене: выбыл до конца раунда. Убийце — строка в ленту, лома и кармы нет."""
    if arena.on_dead(victim["loc"], victim["id"], killer["id"] if killer else None):
        metrics.inc("arena.death")
        if killer:
            hub.to_uid(killer["id"], {"t": "arena", "ev": "kill", "nick": victim.get("nick", "Пилот")})


def arena_pos_guard(d, info, conn, old_loc):
    """На арену — только пилоты её боя (телефон получает loc_fix и возвращается)."""
    nl = d.get("loc")
    if nl in arena.LOCS and nl != old_loc and arena.match_of.get(info["id"]) != nl and not info.get("admin"):
        d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
        if time.time() - info.get("ar_warn", 0) > 2:
            info["ar_warn"] = time.time()
            back = old_loc if old_loc not in arena.LOCS else "lobby"
            conn.push(realtime.encode({"t": "loc_fix", "loc": back, "x": info["x"], "y": info["y"], "text": "На арену попадают только участники боя"}))
    return d


def arena_after_pos(info, old_loc, conn):
    loc = info["loc"]
    m = arena.matches.get(loc)
    if not m:
        return
    # телефон погиб, а сервер о смерти не узнал (удар не дошёл до сервера) — выбыл; сразу после возрождения не считаем
    if info.get("dead") and death_confirmed(info) and time.time() - info.get("ar_rev", 0) > 3:
        arena.on_dead(loc, info["id"])
    if loc != old_loc:
        conn.push(realtime.encode(arena_enrich(arena.view(m, info["id"]))))


async def arena_pump():
    """Разослать то, что накопил arena.py: состояние боя, начало раунда (на базу и полная прочность), итог, рейтинг, возврат."""
    for a in arena.drain():
        kind = a[0]
        if kind == "msg":
            hub.to_uid(a[1], arena_enrich(a[2]))
        elif kind == "reset":
            uid, loc, (x, y) = a[1], a[2], a[3]
            i = online(uid)
            if i and i.get("loc") == loc:
                now = time.time()
                i["x"], i["y"] = float(x), float(y)
                i["mv"] = {"tok": pvpguard.MOVE_BURST, "t": now}     # сервер сам ставит на базу — это не телепорт
                pvpguard.clear(uid)
                i["dead"] = False
                i.pop("srv_dead_until", None)
                i["ar_rev"] = now
                if i.get("mhp"):
                    i["hp"] = i["mhp"]
                if i.get("mcp"):
                    i["cp"] = i["mcp"]
            hub.to_uid(uid, {"t": "arena", "ev": "spawn", "x": x, "y": y})
        elif kind == "rate":
            t = asyncio.create_task(arena_apply(a[1], a[2]))
            _bg_tasks.add(t)
            t.add_done_callback(_bg_tasks.discard)
        elif kind == "home":
            uid, loc = a[1], a[2]
            i = online(uid)
            if i and i.get("loc") == loc:
                pvpguard.clear(uid)
                i["pvp_last"] = 0                                     # бой окончен: из арены выпускаем сразу
                hub.to_uid(uid, {"t": "loc_fix", "loc": "lobby", "x": 500, "y": 640, "text": "Бой на арене окончен"})


def arena_busy(i):
    """Почему пилот сейчас не может на арену (или None)."""
    if not i:
        return "Не все пилоты в игре"
    if coop.run_of_uid(i["id"]):
        return f"{i.get('nick', 'Пилот')} в забеге «Сотрудничества»"
    if i.get("loc") in elite.LOCS:
        return f"{i.get('nick', 'Пилот')} в элитной зоне"
    if i.get("loc") in arena.LOCS:
        return f"{i.get('nick', 'Пилот')} уже на арене"
    if in_pvp_combat(i):
        return f"{i.get('nick', 'Пилот')} в бою с пилотами"
    return None


async def arena_state(info):
    st = arena.state_for(info["id"])
    rows = []
    async with SessionLocal() as s:
        rows = (await s.execute(select(ArenaStat).where(ArenaStat.tg_id == info["id"]))).scalars().all()
    st["me"] = {str(r.fmt): {"rating": r.rating, "w": r.wins, "l": r.losses, "d": r.draws} for r in rows}
    st["min_lvl"] = arena.MIN_LVL
    return arena_enrich(st)


async def handle_arena(d, info, conn):
    """Окно «Арена»: команда (t_invite, t_accept, t_decline, t_leave, t_kick, t_party), очередь (queue, unqueue),
    вызов (challenge, answer), выход из боя (quit), state — только обновить окно."""
    op, uid = str(d.get("op") or ""), info["id"]
    admin = bool(info.get("admin"))

    def say(text):
        conn.push(realtime.encode({"t": "pinfo", "text": text}))

    def to_int(k):
        try:
            return int(d.get(k))
        except (TypeError, ValueError):
            return None
    if time.time() - info.get("ar_op", 0) < 0.25 and op != "state":
        return                                                    # не чаще 4 действий в секунду
    info["ar_op"] = time.time()
    if op == "t_invite":
        to = to_int("to")
        ti = online(to) if to else None
        if not ti:
            say("Пилот не в игре")
        elif int(ti.get("lvl") or 1) < arena.MIN_LVL and not admin:
            say(f"Арена открывается с {arena.MIN_LVL} уровня")
        else:
            why = arena.team_invite(uid, to)
            if why:
                say(why)
            else:
                t = arena.team_of(uid)
                hub.to_uid(to, {"t": "arena", "ev": "tinv", "tid": t["id"], "nick": info["nick"], "n": len(t["members"])})
                say(f"Приглашение отправлено: {ti.get('nick', 'пилот')}")
    elif op == "t_party":                                         # позвать в команду всю свою пати
        pid = member_party.get(uid)
        pt = parties.get(pid) if pid else None
        n = 0
        for m in (pt["members"] if pt else []):
            if m != uid and online(m) and not arena.team_invite(uid, m):
                t = arena.team_of(uid)
                hub.to_uid(m, {"t": "arena", "ev": "tinv", "tid": t["id"], "nick": info["nick"], "n": len(t["members"])})
                n += 1
        say(f"Приглашения отправлены: {n}" if n else "В пати некого позвать")
    elif op == "t_accept":
        why = arena.team_accept(uid, str(d.get("tid") or "")[:24])
        if why:
            say(why)
        else:
            t = arena.team_of(uid)
            for m in t["members"]:
                if m != uid:
                    hub.to_uid(m, {"t": "pinfo", "text": f"{info['nick']} в команде арены"})
                    p_i = online(m)
                    if p_i:
                        hub.to_uid(m, await arena_state(p_i))
    elif op == "t_decline":
        t = arena.teams.get(str(d.get("tid") or "")[:24])
        if t and t["inv"].pop(uid, None) is not None:
            hub.to_uid(t["leader"], {"t": "pinfo", "text": f"{info['nick']} не принял приглашение в команду"})
    elif op == "t_create":
        if not arena.team_of(uid):
            arena.team_create(uid)
    elif op == "t_leave":
        t = arena.team_of(uid)
        if arena.match_of.get(uid):
            say("Посреди боя команду не покинуть")
        elif t:
            mates = [m for m in t["members"] if m != uid]
            arena.team_leave(uid)
            for m in mates:
                p_i = online(m)
                if p_i:
                    hub.to_uid(m, {"t": "pinfo", "text": f"{info['nick']} вышел из команды арены"})
                    hub.to_uid(m, await arena_state(p_i))
    elif op == "t_kick":
        to = to_int("to")
        why = arena.team_kick(uid, to) if to and not arena.match_of.get(uid) else "Посреди боя состав не меняется"
        if why:
            say(why)
        else:
            hub.to_uid(to, {"t": "pinfo", "text": "Тебя исключили из команды арены"})
            p_i = online(to)
            if p_i:
                hub.to_uid(to, await arena_state(p_i))
    elif op == "queue":
        fmt = to_int("fmt")
        e, why = arena.entry_for(uid, fmt) if fmt else (None, "Нет такого формата")
        why = why or next((w for w in (arena_busy(online(m)) for m in (e["members"] if e else [])) if w), None)
        if not why:
            infos = {m: online(m) for m in e["members"]}
            why = arena.queue_join(uid, fmt, infos, await arena_ratings(e["members"], fmt), admin=admin)
        if why:
            say(why)
        else:
            metrics.inc("arena.queue")
            for m in e["members"]:
                if m != uid:
                    hub.to_uid(m, {"t": "pinfo", "text": f"Команда в очереди арены {fmt}×{fmt}"})
    elif op == "unqueue":
        arena.queue_leave(uid)
    elif op == "challenge":
        to, fmt = to_int("to"), to_int("fmt") or 1
        ti = online(to) if to else None
        if not ti:
            say("Пилот не в игре")
        else:
            a, why = arena.entry_for(uid, fmt)
            mem = (a["members"] if a else []) + ([to] if fmt == 1 else list((arena.team_of(to) or {}).get("members", [])))
            why = why or next((w for w in (arena_busy(online(m)) for m in mem) if w), None)
            c = None
            if not why:
                c, why = arena.challenge(uid, to, fmt, {m: online(m) for m in mem})
            if why:
                say(why)
            else:
                hub.to_uid(c["ans"], {"t": "arena", "ev": "chal", "id": c["id"], "fmt": fmt, "nick": info["nick"],
                                      "lvl": int(info.get("lvl") or 1), "cls": info.get("cls", ""), "left": arena.CH_TTL})
                say(f"Вызов отправлен: {ti.get('nick', 'пилот')} — ждём ответа {arena.CH_TTL} с")
                metrics.inc("arena.challenge")
    elif op == "answer":
        cid = str(d.get("id") or "")[:24]
        c = arena.challenges.get(cid)
        mem = (c["fm"] + c["tm"]) if c else []
        why = next((w for w in (arena_busy(online(m)) for m in mem) if w), None) if d.get("yes") else None
        if why:
            say(why)
            arena.challenges.pop(cid, None)
        else:
            ratings = await arena_ratings(mem, c["fmt"]) if c else {}
            m, why = arena.challenge_answer(uid, cid, bool(d.get("yes")), {u: online(u) for u in mem}, ratings)
            if why:
                say(why)
                if c:
                    hub.to_uid(c["by"], {"t": "pinfo", "text": why})
    elif op == "quit":
        loc = arena.match_of.get(uid)
        if loc and arena.go_home(uid):                            # бой окончен — итог прочитан, в ангар сразу
            pvpguard.clear(uid)
            info["pvp_last"] = 0
        elif loc:
            arena.leave(uid)
            arena.match_of.pop(uid, None)
            pvpguard.clear(uid)
            info["pvp_last"] = 0
            conn.push(realtime.encode({"t": "loc_fix", "loc": "lobby", "x": 500, "y": 640, "text": "Ты покинул бой на арене"}))
    await arena_pump()
    conn.push(realtime.encode(await arena_state(info)))


async def api_arena_top(request):
    """Таблица лучших формата fmt (1…7) и свои рейтинги."""
    body, user = await read_auth(request)
    try:
        fmt = int((body or {}).get("fmt") or 1)
    except (TypeError, ValueError):
        fmt = 1
    fmt = fmt if fmt in arena.FORMATS else 1
    async with SessionLocal() as s:
        rows = (await s.execute(select(ArenaStat, GameSave.nick, GameSave.lvl, GameSave.cls).join(GameSave, GameSave.tg_id == ArenaStat.tg_id)
                                .where(ArenaStat.fmt == fmt, ArenaStat.wins + ArenaStat.losses + ArenaStat.draws > 0)
                                .order_by(ArenaStat.rating.desc()).limit(50))).all()
        mine = (await s.execute(select(ArenaStat).where(ArenaStat.tg_id == user["id"]))).scalars().all()
    top = [{"uid": str(r[0].tg_id), "nick": r[1] or "Пилот", "lvl": r[2] or 1, "cls": r[3] or "", "rating": r[0].rating,
            "w": r[0].wins, "l": r[0].losses, "d": r[0].draws} for r in rows]
    me = {str(r.fmt): {"rating": r.rating, "w": r.wins, "l": r.losses, "d": r.draws} for r in mine}
    return web.json_response({"ok": True, "fmt": fmt, "top": top, "me": me})


# ---------- «Сотрудничество» (coop.py): группа из 2, забег по 8 этапам и общий босс ----------
async def coop_state(info):
    """Состояние для окна события: попытки, открытые группы, своя группа (и попытки напарника)."""
    uid = info["id"]
    pid = member_party.get(uid)
    groups = []
    for gp, _t in coop.open_groups():
        pt = parties.get(gp)
        if not pt or not pt.get("coop") or len(pt["members"]) >= coop.SIZE or coop.run_of_pid(gp) or gp == pid:
            continue
        li = online(pt["leader"])
        if not li:
            continue
        groups.append({"pid": gp, "leader": li.get("nick", "?"), "lvl": int(li.get("lvl") or 1), "n": len(pt["members"]),
                       "members": [{"cls": (online(m) or {}).get("cls", "")} for m in pt["members"]]})
        if len(groups) >= 20:
            break
    my = None
    if pid and pid in parties:
        pt = parties[pid]
        my = {"pid": pid, "coop": bool(pt.get("coop")), "open": coop.is_open(pid), "leader": pt["leader"] == uid,
              "run": coop.run_of_pid(pid), "left": {str(m): coop.left(m) for m in pt["members"]}}
    r = coop.run_of_uid(uid)
    return {"t": "coop", "left": coop.left(uid), "tries": coop.TRIES, "open": groups, "my": my, "run": r["loc"] if r else None}


async def handle_coop(d, info, conn):
    """Окно «Сотрудничества»: create — создать группу (открыть набор), join — вступить в открытую группу,
    leave — выйти из группы, enter — лидер начинает забег, quit — выйти из забега (портал выхода), state — только состояние."""
    op, uid = d.get("op"), info["id"]
    admin = bool(info.get("admin"))
    pid = member_party.get(uid)
    if pid and pid not in parties:
        member_party.pop(uid, None)
        pid = None

    def say(text):
        conn.push(realtime.encode({"t": "pinfo", "text": text}))
    lvl_ok = admin or int(info.get("lvl") or 1) >= coop.MIN_LVL
    tries_ok = admin or coop.left(uid) > 0
    in_run = coop.run_of_uid(uid)
    if op == "create":
        pt = parties.get(pid) if pid else None
        if in_run:
            say("Ты уже в забеге")
        elif not lvl_ok:
            say(f"«Сотрудничество» открывается с {coop.MIN_LVL} уровня")
        elif not tries_ok:
            say("Попытка на сегодня уже использована")
        elif info.get("dead"):
            say("Сначала дождись возрождения")
        elif pt and pt.get("elite"):
            say("Сначала выйди из группы элитной зоны")
        elif pt and pt["leader"] != uid:
            say("Открыть набор может только лидер группы")
        elif pt and len(pt["members"]) > coop.SIZE:
            say(f"В «Сотрудничество» идут вдвоём: в твоей пати больше {coop.SIZE} пилотов")
        elif pt and pt.get("coop") and len(pt["members"]) >= coop.SIZE:
            say("Группа уже в сборе")
        else:
            if not pt:
                pid = f"c{uid}-{int(time.time())}"
                parties[pid] = pt = {"id": pid, "leader": uid, "members": [uid]}
                member_party[uid] = pid
            pt["coop"] = True
            coop.set_open(pid, len(pt["members"]) < coop.SIZE)
            await send_party(pid)
            say("Группа создана — она видна в «Открытых группах»" if len(pt["members"]) < coop.SIZE else "Группа в сборе — начинайте забег")
    elif op == "join":
        target = str(d.get("pid") or "")[:48]
        pt = parties.get(target)
        if pid:
            say("Сначала выйди из своей группы")
        elif not pt or not pt.get("coop") or not coop.is_open(target) or coop.run_of_pid(target):
            say("Эта группа уже закрыла набор")
        elif len(pt["members"]) >= coop.SIZE:
            say("В группе уже двое")
        elif not lvl_ok:
            say(f"«Сотрудничество» открывается с {coop.MIN_LVL} уровня")
        elif not tries_ok:
            say("Попытка на сегодня уже использована")
        elif info.get("dead"):
            say("Сначала дождись возрождения")
        else:
            pt["members"].append(uid)
            member_party[uid] = target
            if len(pt["members"]) >= coop.SIZE:
                coop.set_open(target, False)
            await send_party(target)
            for m in pt["members"]:
                if m != uid:
                    await push_to_player(m, {"t": "pinfo", "text": f"{info['nick']} вступил в группу"})
    elif op == "leave":
        if in_run:
            coop.leave(uid)                                    # выход из группы посреди забега — выход из забега
        if pid:
            await party_leave(uid)
    elif op == "quit":
        if in_run:
            coop.leave(uid)
    elif op == "enter":
        pt = parties.get(pid) if pid else None
        if not pt or not pt.get("coop"):
            say("Сначала создай группу")
        elif pt["leader"] != uid:
            say("Начать забег может только лидер группы")
        else:
            members = list(pt["members"])
            infos = {m: online(m) for m in members}
            why = coop.check_enter(uid, members, infos, admin=admin, busy=lambda m: bool(infos.get(m)) and in_pvp_combat(infos[m]))
            if why:
                say(why)
            else:
                loc = coop.start(pid, members, infos, need=len(members) if admin else coop.SIZE, admin=admin)
                if not loc:
                    say("Все залы «Сотрудничества» заняты — попробуйте через минуту")
                else:
                    metrics.inc("coop.start")
                    await coop_pump()                          # cp_go — сразу, не дожидаясь тика мира
    conn.push(realtime.encode(await coop_state(info)))


def coop_pos_guard(d, info, conn, old_loc):
    """В зал «Сотрудничества» — только участники его забега (телефон получает loc_fix и возвращается)."""
    nl = d.get("loc")
    if nl in coop.LOCS and nl != old_loc and not coop.member_of(nl, info["id"]):
        d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
        if time.time() - info.get("cp_warn", 0) > 2:
            info["cp_warn"] = time.time()
            back = old_loc if old_loc not in coop.LOCS else "lobby"
            conn.push(realtime.encode({"t": "loc_fix", "loc": back, "x": info["x"], "y": info["y"],
                                       "text": "В зал «Сотрудничества» группу заводит лидер"}))
    return d


async def coop_after_pos(info, old_loc, conn):
    """После позиции: смерть в зале заканчивает забег; вошедшему — состояние забега и место в своей группе."""
    loc = info.get("loc")
    if loc not in coop.LOCS:
        return
    if info.get("dead"):
        coop.on_dead(loc, info["id"])
    if loc != old_loc:
        r = coop.run_of_loc(loc)
        if r and info["id"] in r["members"]:
            conn.push(realtime.encode(coop.view(r)))
            await coop_rejoin(info["id"], r)


async def coop_rejoin(uid, r):
    """Связь оборвалась посреди забега: сервер вывел пилота из пати. Вернулся — снова в группе с напарником."""
    others = [m for m in r["members"] if m != uid]
    pid = member_party.get(uid)
    if not others or (pid and pid == member_party.get(others[0])):
        return
    if pid:
        return                                                 # успел вступить в другую пати — не трогаем
    mate_pid = member_party.get(others[0])
    pt = parties.get(mate_pid) if mate_pid else None
    if pt is None:
        if member_party.get(others[0]) or not online(others[0]):
            return
        mate_pid = f"c{others[0]}-{int(time.time())}"
        parties[mate_pid] = pt = {"id": mate_pid, "leader": others[0], "members": [others[0]], "coop": True}
        member_party[others[0]] = mate_pid
    if len(pt["members"]) >= party_cap(mate_pid):
        return
    pt["members"].append(uid)
    member_party[uid] = mate_pid
    coop.set_open(mate_pid, False)
    await send_party(mate_pid)


def coop_where(uid):
    i = online(uid)
    return i.get("loc") if i else None


def coop_dead(uid):
    i = online(uid)
    return bool(i and i.get("dead"))


async def coop_pump():
    """Разослать то, что накопил coop.py: состояние забега, итоги, возврат в ангар, сброс мобов зала, награду."""
    for a in coop.drain():
        kind = a[0]
        if kind == "msg":
            hub.to_uid(a[1], a[2])
        elif kind == "home":
            uid, loc, text = a[1], a[2], a[3]
            i = online(uid)
            if i and i.get("loc") == loc and not i.get("dead"):     # погибший уйдёт сам (экран гибели)
                hub.to_uid(uid, {"t": "loc_fix", "loc": "lobby", "x": 500, "y": 640, "text": text})
        elif kind == "reset":
            mobworld.reset(a[1])
        elif kind == "end":
            res = a[1]["result"] or {}
            metrics.inc("coop.win" if res.get("win") else "coop.end." + str(res.get("reason")))
            if res.get("win") and res.get("prize"):
                asyncio.create_task(coop_reward(a[1]))


async def wb_give(uid, it):
    """Добыча мирового босса подобрана. Сферы заточки ставятся на учёт, как выпавшие с врагов: их можно продать
    на маркете (раньше эти сферы оставались неучтёнными). Сохранения ждут их прирост (saveguard)."""
    reg = False
    if it.get("kind") in worldboss.SPH:
        n = int(it.get("n", 1) or 1)
        saveguard.note_grant(uid, {"sph": n})
        try:
            async with SessionLocal() as s:
                await items.add_spheres(s, uid, it["kind"], n)
                await s.commit()
            reg = True
        except Exception:
            log.exception("мировой босс: не удалось поставить сферу на учёт uid=%s", uid)
    hub.to_uid(uid, {"t": "wbgot", **it, "reg": reg})


async def coop_reward(r):
    """Награда за босса — одному случайному из двоих (жребий тянет coop.py): титановая сфера и энергоядра.
    Выдача — как у админа и башни: запись Grant (придёт и офлайн, при входе) и учтённая сфера на счёт игрока."""
    pz = r["result"]["prize"]
    uid, now = pz["uid"], int(time.time())
    try:
        async with SessionLocal() as s:
            g1 = Grant(tg_id=uid, kind="item", payload=json.dumps({"amount": pz["n"], "item": pz["item"], "grade": 0, "reg": True}),
                       by_admin="coop", created=now)
            g2 = Grant(tg_id=uid, kind="cores", payload=json.dumps({"amount": pz["cores"]}), by_admin="coop", created=now)
            s.add(g1)
            s.add(g2)
            await items.add_spheres(s, uid, pz["item"], pz["n"])
            await s.commit()
            gs = [grant_dict(g1), grant_dict(g2)]
        for g in gs:
            await push_to_player(uid, {"t": "grant", "grant": g})
        log.info("Сотрудничество: награда за босса — игрок %s (%s), %s", uid, pz["nick"], r["loc"])
    except Exception:
        log.exception("coop reward uid=%s", uid)
        metrics.inc("coop.reward_error")


async def handle_party(d, info):
    t, uid = d.get("t"), info["id"]
    try:
        other = int(d.get("to") or d.get("from") or d.get("id") or 0)
    except (TypeError, ValueError):
        other = 0
    if t == "pinv":
        tgt = online(other)
        if not tgt or other == uid:
            return await push_to_player(uid, {"t": "pinfo", "text": "Игрок не в сети"})
        if other in member_party:
            return await push_to_player(uid, {"t": "pinfo", "text": "Игрок уже в пати"})
        pid = member_party.get(uid)
        if pid and pid not in parties:
            member_party.pop(uid, None)
            pid = None
        if pid and (parties[pid]["leader"] != uid):
            return await push_to_player(uid, {"t": "pinfo", "text": "Приглашать может только лидер пати"})
        if pid and len(parties[pid]["members"]) >= party_cap(pid):
            return await push_to_player(uid, {"t": "pinfo", "text": f"В пати уже {party_cap(pid)} игрока"})
        now = time.time()
        if now - invites.get(other, {}).get(uid, 0) < INVITE_AGAIN:
            return await push_to_player(uid, {"t": "pinfo", "text": "Приглашение уже отправлено — подожди ответа"})
        sent = [t for t in invite_log.get(uid, ()) if now - t < 60]
        if len(sent) >= INVITES_PER_MIN:
            return await push_to_player(uid, {"t": "pinfo", "text": "Слишком много приглашений — подожди минуту"})
        invite_log[uid] = sent + [now]                    # раньше приглашения слались без ограничений (спам)
        invites.setdefault(other, {})[uid] = now
        await push_to_player(other, {"t": "pinv", "from": {"id": uid, "nick": info["nick"], "lvl": info["lvl"], "cls": info.get("cls", "")}})
        await push_to_player(uid, {"t": "pinfo", "text": "Приглашение отправлено"})
    elif t == "pacc":
        ts = invites.get(uid, {}).pop(other, None)
        if not ts or time.time() - ts > 60 or not online(other):
            return await push_to_player(uid, {"t": "pinfo", "text": "Приглашение устарело"})
        if member_party.get(uid) and member_party.get(uid) == member_party.get(other):
            return                                     # уже в одной пати (встречные приглашения)
        opid = member_party.get(other)
        if opid and opid in parties and parties[opid]["leader"] != other:
            # пригласивший с тех пор вступил в чужую пати и больше не лидер — так приглашать нельзя
            return await push_to_player(uid, {"t": "pinfo", "text": "Приглашение устарело"})
        if opid and opid in parties and len(parties[opid]["members"]) >= party_cap(opid):
            return await push_to_player(uid, {"t": "pinfo", "text": f"В пати уже {party_cap(opid)} игрока"})
        if uid in member_party:
            # Выход из своей пати может её распустить — в том числе ту, куда нас зовут (встречные приглашения).
            # Раньше после этого шёл parties[pid] по уже удалённой пати: KeyError и обрыв соединения.
            await party_leave(uid)
        pid = member_party.get(other)
        if not pid or pid not in parties:
            pid = f"p{other}-{int(time.time())}"
            parties[pid] = {"id": pid, "leader": other, "members": [other]}
            member_party[other] = pid
        if len(parties[pid]["members"]) >= party_cap(pid):
            return await push_to_player(uid, {"t": "pinfo", "text": f"В пати уже {party_cap(pid)} игрока"})
        parties[pid]["members"].append(uid)
        member_party[uid] = pid
        if len(parties[pid]["members"]) >= elite.SIZE:
            elite.set_open(pid, False)                 # группа в сборе — из «Открытых групп» убираем
        if len(parties[pid]["members"]) >= coop.SIZE:
            coop.set_open(pid, False)
        await send_party(pid)
    elif t == "pdec":
        if invites.get(uid, {}).pop(other, None):
            await push_to_player(other, {"t": "pinfo", "text": info["nick"] + " отклонил приглашение"})
    elif t == "pleave":
        await party_leave(uid)
    elif t == "pkick":
        pid = member_party.get(uid)
        if pid in parties and parties[pid]["leader"] == uid and other in parties[pid]["members"] and other != uid:
            await party_leave(other, kicked=True)
    elif t == "heal":
        # общий «Подхил» в пати отключён: лечить союзников может только Ремонтник (cheal)
        return
    elif t in ("cheal", "cbuff"):
        if info.get("dead"):
            return
        if info.get("cls") != "medic":
            # Страж, Глифоносец и Техномант: щит умения только на себя и в пределах умения класса (SELF_SHIELD)
            lim = SELF_SHIELD.get(info.get("cls"))
            if t != "cbuff" or not lim or other not in (0, uid) or d.get("k") != "shield":
                return
            v_max, dur_max, every = lim
            if time.time() - self_shield.get(uid, 0) < every:
                return
            try:
                v = max(0.0, min(float(d.get("v", 0)), v_max))
                dur = max(0.0, min(float(d.get("dur", 0)), dur_max))
            except (TypeError, ValueError):
                return
            if v <= 0 or dur <= 0:
                return
            self_shield[uid] = time.time()
            put_shield(info, v, dur)
            return
        # умения Ремонтника: лечение и щит. Себя — всегда, других — только пати/гильдию рядом в той же локации
        tgt = info if other in (0, uid) else online(other)
        if not tgt or tgt.get("dead"):
            return
        if tgt is not info:
            pid = member_party.get(uid)
            friend = (pid and member_party.get(other) == pid) or same_guild(info, tgt) or coop.partners(uid, other)
            if not friend or tgt["loc"] != info["loc"]:
                return
            if ((tgt["x"] - info["x"]) ** 2 + (tgt["y"] - info["y"]) ** 2) ** 0.5 > MED_RANGE:
                return
        if t == "cheal":
            try:
                amount = int(d.get("amount", 0))
            except (TypeError, ValueError):
                return
            b = med_budget(uid, info.get("lvl"))
            mhp = tgt.get("mhp", 1)
            amount = min(amount, int(0.35 * mhp), int(b[0]))
            if amount < 1:
                return
            b[0] -= amount
            selfh = tgt is info
            if pvpguard.in_combat(tgt["id"]):
                amount = max(1, int(amount * (MED_PVP_SELF if selfh else MED_PVP)))
            # CP: лечение от союзника ×10 (healCP), себе в бою с пилотами ×1 (CP_HEAL_PVP_SELF) — как на телефоне
            pvpguard.heal(tgt["id"], amount, mhp, tgt.get("mcp", 0), 1 if selfh else 10)
            if tgt is not info:
                await push_to_player(tgt["id"], {"t": "healed", "from": info["nick"], "amount": amount, "q": 1})
        else:
            if time.time() - med_shield.get(uid, 0) < 12:
                return
            med_shield[uid] = time.time()
            try:
                v = max(0.0, min(float(d.get("v", 0)), 0.45))
                dur = max(0.0, min(float(d.get("dur", 0)), 9.0))
            except (TypeError, ValueError):
                return
            put_shield(tgt, v, dur)
            if tgt is not info:
                await push_to_player(tgt["id"], {"t": "cbuff", "k": "shield", "v": v, "dur": dur, "from": info["nick"]})
    elif t == "pxp":
        # раньше сумму опыта присылал телефон (до 500, без ограничения частоты) — это был бесконечный опыт
        # для пати. Теперь опыт пати начисляет сервер сам за подтверждённые убийства (share_party_xp).
        metrics.inc("party.pxp_ignored")
        return


CARD_NUM = {"atk": 1e6, "def": 1e6, "mhp": 1e7, "rate": 50, "crit": 100, "cpow": 50, "regen": 1e5, "bm": 1e8}
CARD_SLOTS = ("head", "weapon", "module", "armor", "core", "legs")
CARD_ID = re.compile(r"[a-z0-9_]{1,24}")


def clean_card(c):
    """Карточка пилота от телефона: только известные поля, числа в разумных пределах."""
    out = {}
    if not isinstance(c, dict):
        return out
    for k, hi in CARD_NUM.items():
        v = c.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v:
            out[k] = round(max(0.0, min(float(v), hi)), 2)
    eq = c.get("eq")
    if isinstance(eq, dict):
        out["eq"] = {}
        for sl in CARD_SLOTS:
            it = eq.get(sl)
            if isinstance(it, list) and len(it) == 3 and isinstance(it[0], str) and CARD_ID.fullmatch(it[0]):
                try:
                    out["eq"][sl] = [it[0], max(0, min(int(it[1]), 3)), max(0, min(int(it[2]), 15))]
                except (TypeError, ValueError):
                    pass
    for k in ("dr", "art", "wg", "ck"):
        v = c.get(k)
        if isinstance(v, str) and CARD_ID.fullmatch(v):
            out[k] = v
    return out


def finite(v, default):
    """Число из сообщения или default. Строки "nan"/"inf" проходят через float(), а JSON-разбор их не ловит:
    NaN в данных игрока делал его «изменившимся» каждый тик (NaN != NaN) — полная рассылка соседям и
    предупреждение в лог 10 раз в секунду; координата NaN превращалась в 8000 (прыжок на край карты)."""
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def fear_lvl(d, info):
    """Уровень для входа в «Страх»: как в clean_pos — присланный телефоном, но не выше серверного предела."""
    try:
        sent = int(d.get("lvl", 1))
    except (TypeError, ValueError):
        sent = 1
    cap = progress.cached_cap(info["id"]) or info.get("lvl_cap") or 1
    return max(info.get("lvl") or 1, min(cap, sent))


def clean_pos(d, info):
    """Берём из сообщения только допустимые поля, чтобы нельзя было прислать мусор другим игрокам."""
    try:
        loc = d.get("loc")
        new_loc = loc if loc in LOCS else info.get("loc")
        nx = round(max(0.0, min(8000.0, finite(d.get("x"), info.get("x", 0)))), 1)     # 0,1 px хватает, а снимок короче
        ny = round(max(0.0, min(8000.0, finite(d.get("y"), info.get("y", 0)))), 1)
        # скорость: прыжок дальше возможного не принимаем, телефону отправим поправку
        if pvpguard.check_move(info, nx, ny, new_loc, d.get("dead")):
            info["x"], info["y"] = nx, ny
        else:
            info["pos_fix"] = True
        info["loc"] = new_loc
        for k in ("ang", "aim"):
            info[k] = round(max(-1000.0, min(1000.0, finite(d.get(k), info.get(k, 0)))), 2)
        info["moving"] = bool(d.get("moving"))
        dead = bool(d.get("dead"))
        if dead and not info.get("dead"):
            info["dead_since"] = time.time()               # с какого момента телефон сообщает о смерти
        info["dead"] = dead
        # ник задаёт сервер (set_online_nick): раньше его брали из каждого pos — можно было писать в чат как «Админ»
        cap = progress.cached_cap(info["id"]) or info.get("lvl_cap") or 1            # свежий предел: растёт по мере убийств
        if info.get("loadtest"):
            cap = 60
        # не выше серверного предела и не ниже подтверждённого сервером уровня:
        # иначе телефон присылал lvl 1 и уходил от PvP как «новичок»
        floor = 1 if info.get("admin") or info.get("loadtest") else min(progress.cached_floor(info["id"]) or 1, cap)
        info["lvl"] = max(floor, min(999 if info.get("admin") else cap, int(d.get("lvl", 1))))
        eq = d.get("eq") or {}
        info["eq"] = {k: int(v) for k, v in eq.items() if k in {"head", "weapon", "module", "armor", "core", "legs"} and v in (0, 1, 2, 3)}
        info["wpn"] = str(d.get("wpn", ""))[:12]
        new_cls = d.get("cls") if isinstance(d.get("cls"), str) and d.get("cls") in CLASSES else ""
        # класс меняют в ангаре; посреди PvP-боя сервер его не меняет — от класса зависят пределы удара, оглушения
        # и перезарядки умений (pvpguard.SKILLS), и подменой класса нельзя было бы обойти их
        if new_cls != info.get("cls") and info.get("cls") and in_pvp_combat(info):
            metrics.inc("pvp.class_swap_drop")
        else:
            info["cls"] = new_cls
        # гильдия над головой: тег, название, эмблема
        info["hp"] = max(0, min(100000, int(d.get("hp", 0))))
        info["mhp"] = max(1, min(100000, int(d.get("mhp", 1))))
        info["cp"] = max(0, min(1000000, int(d.get("cp", 0))))
        info["mcp"] = max(1, min(1000000, int(d.get("mcp", 1))))
        pveguard.on_report(info)                       # прочность или CP уменьшились — урон от мобов доходит
        info["bm"] = max(0, min(10_000_000, int(d.get("bm", 0))))
        info["df"] = int(d["df"]) if isinstance(d.get("df"), (int, float)) else None
        info["sth"] = 1 if d.get("sth") and info.get("cls") == "ghost" else 0          # Призрак в тени (видят и другие)
        info["dr"] = d.get("dr") if isinstance(d.get("dr"), str) and d.get("dr") in DRONE_IDS else ""                  # дрон-компаньон рядом с роботом
        info["wg"] = d.get("wg") if isinstance(d.get("wg"), str) and d.get("wg") in WING_IDS else ""                   # крылья за спиной
        info["ck"] = d.get("ck") if isinstance(d.get("ck"), str) and d.get("ck") in CLOAK_IDS else ""                  # плащ
        # гильдия над головой (gt/gn/gi/gc) — от сервера (apply_guild), а не из сообщения
        info["seen"] = time.time()
    except (TypeError, ValueError, OverflowError, AttributeError):
        pass
    # пределы прочности/CP/брони по уровню, в бою — серверный учёт CP и прочности
    pvpguard.sanitize(info, info.get("lvl", 1))
    pvpguard.on_report(info)


PUBLIC_KEYS = ("id", "nick", "lvl", "x", "y", "ang", "aim", "moving", "dead", "eq", "wpn", "cls", "gt", "gn", "gi", "gc",
               "hp", "mhp", "cp", "mcp", "bm", "admin", "sth", "dr", "wg", "ck")
# дроны-компаньоны (как в game.html → DRONES): другим игрокам показываем только известные виды
DRONE_IDS = {"d_spark", "d_bolt", "d_hawk", "d_titan", "d_nova", "d_aegis", "d_phantom", "d_sol"}
# крылья (как в game.html → WINGS): другим игрокам показываем только известные виды
WING_IDS = {"wg_scrap", "wg_servo", "wg_ion", "wg_titan", "wg_seraph", "wg_void", "wg_phoenix", "wg_storm"}
# плащи (как в game.html → CLOAKS)
CLOAK_IDS = {"ck_canvas", "ck_mesh", "ck_scout", "ck_bastion", "ck_royal", "ck_night", "ck_ember", "ck_aurora"}


def public(info):
    return {k: info.get(k) for k in PUBLIC_KEYS} | {"kr": info.get("kr", 0), "fl": 1 if pvp.flagged(info) else 0}


async def push_to_player(tg_id, payload):
    """Поставить сообщение игроку в очередь. True — игрок в сети. Сеть не ждём."""
    return hub.to_uid(tg_id, payload)


# ---- ограничители частоты ----
class Bucket:
    """Токен-бакет: rate событий в секунду в среднем, burst — сколько можно подряд."""
    __slots__ = ("rate", "burst", "tokens", "t")

    def __init__(self, rate, burst):
        self.rate, self.burst, self.tokens, self.t = rate, burst, burst, time.monotonic()

    def take(self, n=1.0):
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


http_limits = {}             # tg_id -> Bucket для HTTP API (read_auth)


def http_allowed(uid):
    """Лимит запросов HTTP API на игрока. Ведро на игрока, а не на соединение: новые вкладки его не сбрасывают."""
    if HTTP_RATE <= 0:
        return True
    b = http_limits.get(uid)
    if b is None:
        if len(http_limits) > 20000:
            # полные (давно простаивающие) вёдра ничего не помнят — их можно выбросить, словарь не растёт без конца
            idle = HTTP_BURST / HTTP_RATE
            now = time.monotonic()
            for k in [k for k, v in http_limits.items() if now - v.t > idle]:
                del http_limits[k]
        b = http_limits[uid] = Bucket(HTTP_RATE, HTTP_BURST)
    return b.take()


chat_limits = {}             # (uid, канал) -> Bucket; живёт по uid, а не по вкладке: новая вкладка лимит не сбрасывает
chat_cids = {}               # uid -> deque последних клиентских id сообщений (защита от дублей при повторе)
CHAT_RATES = {"world": (0.5, 3), "dm": (1.0, 4), "guild": (1.0, 4)}


def chat_allowed(uid, ch):
    b = chat_limits.get((uid, ch))
    if not b:
        b = chat_limits[(uid, ch)] = Bucket(*CHAT_RATES[ch])
    return b.take()


# ---------- модерация чата: мут ----------
chat_mutes = {}              # tg_id -> {"until": unix, "by": ник модератора}; хранится в таблице meta
MUTE_CHOICES = {5, 15, 60, 180, 1440}


# ---------- босс трона «Железный Наместник» (worldthrone.py): время возвращения хранится в meta ----------
async def save_throne(value):
    from db_atomic import insert_ignore
    try:
        async with SessionLocal() as s_:
            await s_.execute(insert_ignore(Meta.__table__, key=worldthrone.META_KEY, value=value))
            await s_.execute(update(Meta).where(Meta.key == worldthrone.META_KEY).values(value=value).execution_options(synchronize_session=False))
            await s_.commit()
    except Exception:
        log.exception("босс трона: не удалось сохранить время возвращения")


async def load_throne():
    """После перезапуска босс, убитый до него, остаётся мёртвым до своего срока."""
    try:
        async with SessionLocal() as s_:
            row = (await s_.execute(select(Meta).where(Meta.key == worldthrone.META_KEY))).scalar_one_or_none()
        worldthrone.restore(row.value if row else None)
    except Exception:
        log.exception("босс трона: не удалось загрузить время возвращения — босс доступен сразу")


# ---------- дневные счётчики событий (eventdays.py): попытки «Страха», «Сотрудничества», башни, минуты Элитной зоны ----------
async def save_event_days():
    from db_atomic import insert_ignore
    value = eventdays.dump()
    try:
        async with SessionLocal() as s_:
            await s_.execute(insert_ignore(Meta.__table__, key=eventdays.META_KEY, value=value))
            await s_.execute(update(Meta).where(Meta.key == eventdays.META_KEY).values(value=value).execution_options(synchronize_session=False))
            await s_.commit()
    except Exception:
        log.exception("события: не удалось сохранить дневные счётчики")


async def load_event_days():
    try:
        async with SessionLocal() as s_:
            row = (await s_.execute(select(Meta).where(Meta.key == eventdays.META_KEY))).scalar_one_or_none()
        if row and eventdays.restore(row.value):
            log.info("События: дневные счётчики восстановлены после перезапуска")
    except Exception:
        log.exception("события: не удалось загрузить дневные счётчики — попытки на сегодня начнутся заново")


async def load_mutes():
    try:
        async with SessionLocal() as s_:
            row = (await s_.execute(select(Meta).where(Meta.key == "chat_mutes"))).scalar_one_or_none()
        data = json.loads(row.value) if row and row.value else {}
        now = time.time()
        chat_mutes.update({int(k): v for k, v in data.items() if v.get("until", 0) > now})
    except Exception:
        log.exception("не удалось загрузить муты чата")


async def save_mutes():
    now = time.time()
    for k in [k for k, v in chat_mutes.items() if v.get("until", 0) <= now]:
        chat_mutes.pop(k, None)
    value = json.dumps({str(k): v for k, v in chat_mutes.items()})
    async with SessionLocal() as s_:
        row = (await s_.execute(select(Meta).where(Meta.key == "chat_mutes"))).scalar_one_or_none()
        if row:
            row.value = value
        else:
            s_.add(Meta(key="chat_mutes", value=value))
        await s_.commit()


def muted_until(uid):
    m = chat_mutes.get(uid)
    return m["until"] if m and m["until"] > time.time() else 0


def chat_sys(text):
    """Системная строка в мировом чате (видна всем и попадает в историю)."""
    m = {"id": f"sys-{int(time.time() * 1000)}", "ch": "world", "sys": 1, "text": text, "ts": int(time.time() * 1000)}
    chat_history.append(m)
    hub.to_all({"t": "chat", "m": m})


async def handle_mute(d, info):
    """Мут выдают модераторы и админы. Модератор не может мутить админов и других модераторов."""
    if not info.get("mod"):
        return
    try:
        target, minutes = int(d.get("uid")), int(d.get("min", 0))
    except (TypeError, ValueError):
        return
    if target == info["id"] or (minutes and minutes not in MUTE_CHOICES):
        return
    tgt = online(target)
    # роль цели — по id, а не только у тех, кто сейчас в сети: раньше офлайн-админа или модератора мог замутить кто угодно из модераторов
    t_admin = bool(tgt and tgt.get("admin")) or target in admin_ids()
    t_mod = bool(tgt and tgt.get("mod")) or target in mod_ids()
    if t_admin or (t_mod and not info.get("admin")):
        hub.to_uid(info["id"], {"t": "pinfo", "text": "Этого пилота замутить нельзя"})
        return
    nick = (tgt or {}).get("nick") or str(d.get("nick", ""))[:16] or "Пилот"
    if minutes:
        chat_mutes[target] = {"until": time.time() + minutes * 60, "by": info["nick"]}
        dur = f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч"
        chat_sys(f"🔇 {nick}: мут в чате на {dur} (модератор {info['nick']})")
    else:
        if not chat_mutes.pop(target, None):
            return
        chat_sys(f"🔈 {nick}: мут снят (модератор {info['nick']})")
    hub.to_uid(target, {"t": "muted", "until": int(muted_until(target) * 1000)})
    log.warning("Мут: %s (%s) -> uid=%s на %s мин", info["nick"], info["id"], target, minutes)
    try:
        await save_mutes()
    except Exception:
        log.exception("не удалось сохранить муты")


# ---------- жалобы на сообщения чата ----------
reports = deque(maxlen=100)          # последние жалобы (в памяти): видят модераторы и админы
report_t = {}                        # tg_id -> время последней жалобы (не чаще раза в 20 с)
report_seq = [0]
REPORT_REASONS = {"spam": "Спам", "insult": "Оскорбления", "ads": "Реклама", "other": "Другое"}


def report_view(r):
    return {k: r.get(k) for k in ("id", "ts", "uid", "nick", "text", "reason", "by", "n", "ok")}


async def handle_report(d, info):
    now = time.time()
    if now - report_t.get(info["id"], 0) < 20:
        hub.to_uid(info["id"], {"t": "pinfo", "text": "Жалобу можно отправлять не чаще раза в 20 секунд"})
        return
    try:
        target = int(d.get("uid"))
    except (TypeError, ValueError):
        return
    reason = d.get("reason") if d.get("reason") in REPORT_REASONS else "other"
    # Текст и автора берём из истории мирового чата на сервере по номеру сообщения (mid). Раньше их присылал сам
    # жалобщик: можно было «пожаловаться» на сообщение, которого игрок не писал, и подставить его под мут.
    # Не нашлось (старый телефон, сообщение ушло из истории) — жалоба приходит с пометкой «не подтверждено».
    mid = str(d.get("mid", ""))[:40]
    src = next((m for m in reversed(chat_history) if mid and m.get("id") == mid and not m.get("sys")), None)
    if src:
        try:
            target = int(src["uid"])
        except (TypeError, ValueError, KeyError):
            return
    if target == info["id"]:
        return
    report_t[info["id"]] = now
    text = str(src["text"] if src else d.get("text", ""))[:200]
    nick = str(src.get("nick") if src else d.get("nick", ""))[:16] or "Пилот"
    # повторная жалоба на то же сообщение — увеличиваем счётчик, а не плодим записи
    for r in reports:
        if r["uid"] == target and r["text"] == text and not r.get("closed"):
            if info["nick"] not in r["by_all"]:
                r["by_all"].append(info["nick"])
                r["n"] = len(r["by_all"])
                r["by"] = ", ".join(r["by_all"][:3]) + (" и др." if r["n"] > 3 else "")
            break
    else:
        report_seq[0] += 1
        r = {"id": report_seq[0], "ts": int(now * 1000), "uid": target, "nick": nick, "ok": bool(src),
             "text": text, "reason": REPORT_REASONS[reason], "by": info["nick"], "by_all": [info["nick"]], "n": 1}
        reports.append(r)
    hub.to_uid(info["id"], {"t": "pinfo", "text": "Жалоба отправлена модераторам. Спасибо!"})
    note = realtime.encode({"t": "report_new", "r": report_view(r), "open": sum(1 for x in reports if not x.get("closed"))})
    for c in list(hub.conns.values()):
        if c.info.get("mod"):
            c.push(note)
    metrics.inc("chat.report")


def handle_reports(d, info):
    """Модератор: список открытых жалоб или закрыть жалобу."""
    if not info.get("mod"):
        return
    if d.get("t") == "report_close":
        for r in reports:
            if r["id"] == d.get("id"):
                r["closed"] = True
    open_ = [report_view(r) for r in reversed(reports) if not r.get("closed")]
    hub.to_uid(info["id"], {"t": "reports", "list": open_[:50]})


async def handle_chat(d, info):
    text = str(d.get("text", "")).strip()[:200]
    ch = d.get("ch")
    if not text or ch not in ("world", "dm", "guild"):
        return
    uid = info["id"]
    until = muted_until(uid)
    if until:
        hub.to_uid(uid, {"t": "muted", "until": int(until * 1000)})
        metrics.inc("chat.muted_drop")
        return
    # гильдию берём из записей участников на сервере (info["gid"], см. guild_of), а не из сообщения телефона
    gid = info.get("gid") or ""
    if ch == "guild" and not gid:
        hub.to_uid(uid, {"t": "pinfo", "text": "Ты не в гильдии: сообщение не отправлено"})
        return
    cid = str(d.get("cid", ""))[:40]
    if cid:
        seen = chat_cids.setdefault(uid, deque(maxlen=50))
        if cid in seen:                                # повтор после переподключения — уже доставлено
            hub.to_uid(uid, {"t": "chat_ack", "cid": cid, "dup": True})
            return
    if not chat_allowed(uid, ch):
        metrics.inc("chat.rate_limited")
        return
    if cid:
        chat_cids[uid].append(cid)
    now = time.time()
    chat_seq[0] += 1
    m = {"id": f"{uid}-{int(now * 1000)}", "seq": chat_seq[0], "ch": ch, "text": text, "nick": info["nick"],
         "lvl": info["lvl"], "uid": str(uid), "admin": info["admin"], "mod": bool(info.get("mod")) and not info["admin"], "ts": int(now * 1000)}
    await seasonpts.add(uid, "chat", 1)                        # задание сезона: сообщения в чат
    if ch == "world":
        chat_history.append(m)
        hub.to_all({"t": "chat", "m": m})
    elif ch == "guild":
        # раньше чата гильдии на сервере не было: сообщение оставалось на телефоне отправителя
        m["g"] = gid
        guild_history.setdefault(gid, deque(maxlen=GUILD_HISTORY)).append(m)
        payload = realtime.encode({"t": "chat", "m": m})
        for c in list(hub.conns.values()):
            if c.info.get("gid") == gid:
                c.push(payload)
    else:
        to = str(d.get("to", ""))[:16]
        m["to"] = to
        payload = realtime.encode({"t": "chat", "m": m})
        try:
            to_uid = int(d.get("to_uid") or 0)                     # новый клиент адресует по uid — однозначно
        except (TypeError, ValueError):
            to_uid = 0
        if to_uid:
            tgt = online(to_uid)
            if not tgt:
                # раньше сообщение уходило «в никуда», а у отправителя выглядело доставленным
                hub.to_uid(uid, {"t": "pinfo", "text": "Игрок не в сети: сообщение не доставлено"})
                if cid:
                    hub.to_uid(uid, {"t": "chat_ack", "cid": cid, "off": True})
                return
            m["to"] = tgt.get("nick") or to                       # «кому» — настоящий ник адресата, а не присланный
            payload = realtime.encode({"t": "chat", "m": m})
            hub.to_uid(to_uid, payload)
        else:                                                      # по нику (так шлёт нынешний телефон)
            got = [c for c in list(hub.conns.values()) if c.info.get("nick") == to and c.uid != uid]
            if not got:
                hub.to_uid(uid, {"t": "pinfo", "text": "Игрок не в сети: сообщение не доставлено"})
                if cid:
                    hub.to_uid(uid, {"t": "chat_ack", "cid": cid, "off": True})
                return
            for c in got:
                c.push(payload)
        hub.to_uid(uid, payload)
    if cid:
        hub.to_uid(uid, {"t": "chat_ack", "cid": cid, "id": m["id"], "seq": m["seq"]})
    metrics.inc(f"chat.{ch}")


async def handle_pvp(d, info):
    # удар по игроку: та же PvP-локация, рядом, не чаще честной скорости атаки класса, умения — не чаще их перезарядок,
    # урон не выше предела по уровню
    try:
        to, dmg = int(d.get("to")), int(d.get("dmg", 0))
    except (TypeError, ValueError):
        return
    tgt = online(to)
    if not tgt or to == info["id"] or info["loc"] in SAFE_LOCS or tgt["loc"] != info["loc"]:
        return
    if info.get("dead"):
        metrics.inc("pvp.dead_attacker_drop")
        return                                   # погибший не стреляет (раньше удар проходил и с dead:true)
    if ((tgt["x"] - info["x"]) ** 2 + (tgt["y"] - info["y"]) ** 2) ** 0.5 > 460:
        return
    skill = bool(d.get("skill"))
    if info.get("srv_dead_until", 0) > time.time() or tgt.get("srv_dead_until", 0) > time.time():
        return                                   # сервер уже засчитал смерть одного из них
    in_arena = info["loc"] in arena.LOCS
    pid = member_party.get(info["id"])
    if in_arena:
        if not arena.can_hit(info["loc"], info["id"], to):
            return                               # арена: только соперника, только в раунде, только живого
    elif (pid and member_party.get(to) == pid) or same_guild(info, tgt):
        return                                   # союзников не бьём
    if not pvp.can_fight(info, tgt):
        return                                   # защита новичков: до 10-го уровня PvP нет
    if skill and time.time() - info.get("pvp_sk", 0) < 0.8:
        metrics.inc("pvp.skill_cooldown_drop")
        return                                   # умения по игрокам — не чаще раза в 0,8 с
    # у обычного удара и умения раздельные пределы: умение сразу после удара не теряется;
    # обычные удары — не чаще честной скорости атаки класса (pvpguard.hit_rate_ok)
    if not skill and not pvpguard.hit_rate_ok(info):
        metrics.inc("pvp.cooldown_drop")
        return
    cls = info.get("cls")
    stn = sls = sld = 0.0
    if skill:
        try:
            stn, sls, sld = float(d.get("stn") or 0), float(d.get("sls") or 0), float(d.get("sld") or 0)
        except (TypeError, ValueError):
            stn = sls = sld = 0.0
        # не больше ударов умениями (и оглушений, замедлений), чем честно позволяют перезарядки умений класса
        ok, stun_ok, slow_ok = pvpguard.skill_check(info, stn > 0 and bool(PVP_SKILL_STUN.get(cls)), sls > 0 and bool(PVP_SKILL_SLOW.get(cls)))
        if not ok:
            metrics.inc("pvp.skill_budget_drop")
            return
        stn = stn if stun_ok else 0.0
        sls = sls if slow_ok else 0.0
    if skill:
        info["pvp_sk"] = time.time()
    else:
        info["pvp_t"] = time.time()
    info["pvp_last"] = time.time()
    # предел урона: по уровню, ×множитель класса, у умения — ещё ×4
    cap = (40 + info["lvl"] * 8) * PVP_HIT_K.get(cls, 1.0) * (4 if skill else 1) * (1 + guildlevels.bonus_of(info["id"])["atk"])   # и бонус гильдии
    dmg = max(1, min(dmg, int(cap)))
    if tgt.get("shield_until", 0) > time.time():
        dmg = max(1, int(dmg * (1 - tgt.get("shield_v", 0))))     # щиты: Щит-контур, Броневой контур, Печать, Силовое поле
    if not in_arena:
        pvp.on_hit(info, tgt)                    # флаг агрессора и карма — только в открытом мире
    pvp.record_hit(info["id"], to, dmg)
    if in_arena:
        arena.on_hit(info["loc"], info["id"], to, dmg)     # урон и помощь — в итог боя
    dead = pvpguard.on_hit(tgt, dmg)                # сервер сам ведёт CP и прочность жертвы
    crit = bool(d.get("crit"))
    hit = {"t": "pvp_hit", "from": info["id"], "nick": info["nick"], "dmg": dmg, "crit": crit, "skill": skill}
    if d.get("hid"):
        hit["hid"] = str(d.get("hid"))[:24]
    # баланс 4 сезона: замедление (Страж/Жнец), «заминка» (Жнец), снятие защиты (ЭМИ, Залп, Сирена)
    if d.get("sl") and cls in ("guard", "reaper") and not skill:
        hit["sl"] = 1
    if d.get("st") and cls == "reaper" and not skill:
        hit["st"] = 1
    if d.get("br") and skill and cls in ("techno", "sniper", "ghost"):
        hit["br"] = 1
    # оглушение и замедление умением — только у классов, у которых такие умения есть, и не сильнее, чем в игре
    if skill:
        if stn > 0 and PVP_SKILL_STUN.get(cls):
            hit["stn"] = round(min(stn, PVP_SKILL_STUN[cls]), 2)
        if sls > 0 and PVP_SKILL_SLOW.get(cls):
            hit["sls"] = round(min(sls, PVP_SKILL_SLOW[cls]), 2)
            hit["sld"] = round(max(0.5, min(sld, 3.5)), 1)
    hub.to_uid(to, hit)
    broadcast_pvp_fx(info, tgt, dmg, crit, skill)
    metrics.inc("pvp.hit")
    if dead:
        await server_kill(tgt, info)


PVP_FX_RADIUS2 = 1100 ** 2


def broadcast_pvp_fx(att, vic, dmg, crit, skill):
    """Удар видят все рядом: снаряд, цифра урона, полоски прочности обновляются сразу."""
    fx = realtime.encode({"t": "pfx", "a": att["id"], "v": vic["id"], "d": dmg, "c": 1 if crit else 0, "s": 1 if skill else 0,
                          "k": att.get("cls", ""), "hp": vic.get("hp", 0), "cp": vic.get("cp", 0)})
    ax, ay, vx, vy = att.get("x", 0), att.get("y", 0), vic.get("x", 0), vic.get("y", 0)
    for c in list(hub.by_loc.get(att["loc"], ())):
        i = c.info
        x, y = i.get("x", 0), i.get("y", 0)
        if (x - ax) ** 2 + (y - ay) ** 2 <= PVP_FX_RADIUS2 or (x - vx) ** 2 + (y - vy) ** 2 <= PVP_FX_RADIUS2:
            c.push(fx)


def broadcast_skill_fx(info, payload):
    """Эффекты умения (skillfx) видят игроки рядом с заклинателем — как удары PvP; самому себе не шлём."""
    text = realtime.encode(payload)
    ax, ay = info.get("x", 0), info.get("y", 0)
    for c in list(hub.by_loc.get(info["loc"], ())):
        if c.uid == info["id"]:
            continue
        i = c.info
        if (i.get("x", 0) - ax) ** 2 + (i.get("y", 0) - ay) ** 2 <= skillfx.RADIUS2:
            c.push(text)


async def server_kill(victim, killer):
    """По расчёту сервера прочность жертвы кончилась, а её телефон о смерти не сообщил."""
    if not pvp.claim_death(victim["id"], killer["id"]):
        return
    pvpguard.clear(victim["id"])
    victim["srv_dead_until"] = time.time() + 6
    victim["dead"] = True
    if victim.get("loc") in arena.LOCS:          # арена: выбыл до конца раунда, без кармы и мирового рейтинга
        arena_death(victim, killer)
        hub.to_uid(victim["id"], {"t": "pvp_force_dead", "by": killer["id"], "nick": killer["nick"]})
        return
    to_killer, to_victim = await pvp.on_death(victim, killer)
    hub.to_uid(killer["id"], to_killer)
    hub.to_uid(victim["id"], {"t": "pvp_force_dead", "by": killer["id"], "nick": killer["nick"]})
    hub.to_uid(victim["id"], to_victim)
    metrics.inc("pvp.death_by_server")
    log.warning("PvP: смерть засчитана сервером, uid=%s (телефон не сообщил)", victim["id"])


async def handle_pvp_dead(d, info):
    try:
        killer = online(int(d.get("by")))
    except (TypeError, ValueError):
        killer = None
    if not killer or killer["loc"] != info["loc"] or info["loc"] in SAFE_LOCS:
        return
    # засчитываем, только если сервер сам видел удары убийцы по этой цели, и только один раз
    if not pvp.claim_death(info["id"], killer["id"]):
        metrics.inc("pvp.death_rejected")
        return
    pvpguard.clear(info["id"])
    if info["loc"] in arena.LOCS:
        arena_death(info, killer)
        return
    metrics.inc("pvp.death")
    # итог боя (рейтинг, карма) пишется в базу в фоне. Раньше цикл сообщений погибшего ждал эту запись
    # (на staging под нагрузкой — до 0,8 с): все его следующие сообщения стояли, удары и чат приходили с опозданием.
    # Смерть уже засчитана выше (claim_death) — повтор итога не запишет.
    t = asyncio.create_task(record_pvp_death(info, killer))
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


_bg_tasks = set()                   # фоновые записи держим по ссылке: иначе сборщик мусора может снять задачу


async def record_pvp_death(info, killer):
    try:
        to_killer, to_victim = await pvp.on_death(info, killer)
    except Exception:
        log.exception("итог PvP: не удалось записать смерть uid=%s от uid=%s", info.get("id"), killer.get("id"))
        metrics.inc("pvp.death_error")
        return
    hub.to_uid(killer["id"], to_killer)
    hub.to_uid(info["id"], to_victim)


KILLS_BACKLOG = 30          # пачек убийств в очереди одного игрока — больше уже не нормальная игра


def queue_kills(d, info, conn):
    """Убийства — в фоне, по очереди для каждого игрока.

    Раньше цикл сообщений игрока ждал, пока засчитаются до 40 убийств (несколько запросов к базе на каждое).
    Всё это время его позиции не обрабатывались: для остальных он замирал, а потом «прыгал».
    Удары (mh) по-прежнему учитываются сразу, до постановки в очередь, — сервер видит их раньше убийства.
    Порядок пачек сохраняется: asyncio.Lock отдаёт очередь ждущим по порядку."""
    lock = info.get("_klock")
    if lock is None:
        lock = info["_klock"] = asyncio.Lock()
    if info.get("_kq", 0) >= KILLS_BACKLOG:
        metrics.inc("kill.backlog_drop")
        conn.push(realtime.encode({"t": "kres", "n": d.get("kn"), "drops": [], "lvlCap": info.get("lvl_cap")}))
        return
    info["_kq"] = info.get("_kq", 0) + 1

    async def run():
        try:
            async with lock:
                await handle_kills(d, info, conn)
        except Exception:
            log.exception("убийства в фоне uid=%s", info.get("id"))
        finally:
            info["_kq"] -= 1
    asyncio.create_task(run())


async def handle_kills(d, info, conn):
    """Убийства мобов из сообщения pos. Ответ (выпавший лут) — сообщением kres с тем же номером пачки."""
    exp, got = [], []
    try:
        async with SessionLocal() as s:
            drops, cap, lf = await items.process_kills(s, info["id"], info, d.get("mk"), exp, got)
    except Exception:
        log.exception("убийства uid=%s", info["id"])
        metrics.inc("kill.error")
        drops, cap, lf, exp, got = [], info.get("lvl_cap"), 1.0, [], []
    msg = {"t": "kres", "n": d.get("kn"), "drops": drops, "lvlCap": cap}
    if got:
        msg["gram"] = got                                  # GRAM с монстров (items.GRAM_DROP_RATE): уже на счету
    conn.push(realtime.encode(msg))
    if exp:
        await share_party_xp(info, sum(exp))


WS_TYPES = {"arena", "pos", "pinv", "pacc", "pdec", "pleave", "pkick", "heal", "cheal", "cbuff", "pxp", "card", "card_get", "pvp", "pvp_dead", "emote", "sfx", "chat", "ping", "mute", "report", "reports", "report_close", "mhit", "mpos", "mctl", "wbhit", "wbpick", "twhit", "twdead"}


async def ws_handler(request):
    if STATE["stopping"]:
        raise web.HTTPServiceUnavailable(text="restarting")
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=32 * 1024)
    await ws.prepare(request)
    metrics.inc("ws.opened")
    info = None
    conn = None
    in_limit = Bucket(WS_IN_RATE, WS_IN_BURST)
    dropped = 0
    loop = asyncio.get_running_loop()
    # не авторизовался за WS_AUTH_TIMEOUT секунд — закрываем
    auth_timer = loop.call_later(WS_AUTH_TIMEOUT, lambda: None if info else asyncio.ensure_future(ws.close(code=4001, message=b"auth timeout")))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            metrics.inc("ws.msgs_in")
            if not in_limit.take():
                dropped += 1
                metrics.inc("ws.in_rate_drop")
                if dropped > WS_IN_BURST * 5:                         # поток мусора — отключаем
                    metrics.inc("ws.flood_close")
                    await ws.close(code=4009, message=b"flood")
                    break
                continue
            try:
                d = realtime.loads(msg.data)                   # NaN/Infinity/гигантские числа — отбрасываем
            except (ValueError, RecursionError):
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("t")
            t0 = time.perf_counter()
            if info is None:
                if t != "auth":
                    continue
                user = auth(d.get("initData", ""))
                if not user:
                    metrics.inc("ws.auth_fail")
                    if auth_expired(d.get("initData", "")):
                        await ws.close(code=4003, message=b"session expired")      # телефон не будет переподключаться
                    else:
                        await ws.close(code=4001, message=b"bad auth")
                    break
                auth_timer.cancel()
                try:
                    proto = int(d.get("proto", 1))
                except (TypeError, ValueError):
                    proto = 1
                info = {**user, "loc": "lobby", "x": 500, "y": 640, "ang": 0, "aim": 0, "moving": False, "dead": False,
                        "nick": public_name("", user["name"]), "lvl": 1, "eq": {}, "wpn": "", "seen": time.time(), "kr": 0,
                        "proto": proto, "gid": "", "gt": "", "gn": "", "gi": "", "gc": ""}
                if LOADTEST and user["id"] >= LOADTEST_UID_BASE:
                    info["loadtest"] = True
                try:
                    await pvp.load_karma(info)
                    async with SessionLocal() as s_:
                        info["lvl_cap"] = await progress.cap_of(s_, user["id"])
                        pvpguard.set_points(user["id"], await gram.bought_points(s_, user["id"]))   # для пределов PvP
                        nick = (await s_.execute(select(GameSave.nick).where(GameSave.tg_id == user["id"]))).scalar()
                        g = await guild_of(s_, user["id"])
                        await s_.commit()
                    if nick:
                        info["nick"] = public_name(nick)
                    if g:
                        info["gid"], info["gt"], info["gn"], info["gi"], info["gc"] = g[:5]
                        guildlevels.remember(user["id"], g[5])          # бонус уровня гильдии — в пределах сервера
                    # самоцветы Кодекса: пределы PvP и предел БМ в рейтинге. Отдельной сессией: их сбой не мешает остальному
                    try:
                        async with SessionLocal() as s_g:
                            await items.load_gem_cx(s_g, user["id"])
                    except Exception:
                        log.exception("самоцветы: не удалось загрузить Кодекс uid=%s", user["id"])     # без них пределы прежние
                except Exception:
                    # база медленная или недоступна — игрок всё равно входит, чат и мир работают
                    log.exception("не удалось загрузить карму/предел уровня uid=%s", user["id"])
                    metrics.inc("ws.auth_db_error")
                if ws.closed:
                    break
                pvpguard.resume(info)                           # переподключился недавно — проверка скорости с последней точки
                conn = hub.add(ws, info)
                clients[ws] = info
                conn.push(realtime.encode({"t": "hello", "id": user["id"], "admin": user["admin"], "mod": user.get("mod", False), "mw": 2,
                                           "muted": int(muted_until(user["id"]) * 1000), "kr": info["kr"],
                                           # мировой чат и чат своей гильдии (гильдию сервер узнал выше, из базы)
                                           "history": list(chat_history) + list(guild_history.get(info["gid"], ()))}))
                conn.push(realtime.encode(worldthrone.view()))      # таймер босса трона: карта и портал Мира
                funnel.mark(user["id"], "world")
                metrics.observe("ws.h.auth", (time.perf_counter() - t0) * 1000)
                continue
            try:
                await handle_ws_message(d, t, info, conn)
            except Exception as e:
                # раньше любая ошибка в обработчике одного сообщения закрывала всё соединение игрока
                metrics.inc("ws.msg_error")
                if ws_error_once(t, e):
                    log.exception("ws: ошибка обработки t=%s uid=%s", t, info["id"])
            if t in WS_TYPES:
                metrics.observe("ws.h." + t, (time.perf_counter() - t0) * 1000)
    except Exception:
        log.exception("ошибка обработчика WebSocket")
        metrics.inc("ws.handler_error")
    finally:
        auth_timer.cancel()
        hub.remove(ws)
        clients.pop(ws, None)
        metrics.inc("ws.closed")
        if info:
            last_seen[info["id"]] = time.time()
            pvpguard.remember(info)
            pveguard.forget(info["id"])
        if info and not online(info["id"]):
            progress.forget(info["id"])
            arena.queue_leave(info["id"])                       # ушёл из игры — из очереди арены (бой досчитает tick)
            if not arena.match_of.get(info["id"]):
                arena.team_leave(info["id"])
            try:
                await party_leave(info["id"])
            except Exception:
                log.exception("party_leave")
    return ws


# Одинаковая ошибка (тип сообщения + тип исключения) пишется с трассой раз в минуту: кривое сообщение, которое
# скрипт шлёт в цикле, иначе забивало бы журнал трассами со скоростью лимита WebSocket. Счётчик — в метриках.
_ws_err_seen = {}


def ws_error_once(t, e, now=None):
    now = time.monotonic() if now is None else now
    key = (str(t)[:16], type(e).__name__)
    if now - _ws_err_seen.get(key, -1e9) < 60:
        return False
    if len(_ws_err_seen) > 500:
        _ws_err_seen.clear()
    _ws_err_seen[key] = now
    return True


async def handle_ws_message(d, t, info, conn):
    """Одно сообщение живого мира от вошедшего игрока. Ошибка здесь не рвёт соединение (см. ws_handler)."""
    if t == "pos":
        old_loc = info["loc"]
        new_loc = d.get("loc")
        # переподключился посреди боя и вернулся в локацию, где отключился, — это не бегство. Раньше сервер начинал
        # новое соединение с ангара и считал возвращение «уходом из боя»: игрока с мигнувшей сетью выкидывало в ангар
        # (нагрузочный тест 09.12, массовое переподключение). В LOC_GUARD=on локацию восстанавливает pvpguard.resume.
        back_in = (info.get("resume_chk") or (None,))[0] == new_loc
        to_arena = arena.match_of.get(info["id"]) == new_loc        # бой на арене нашёлся — туда можно и после драки
        if new_loc in LOCS and new_loc != old_loc and in_pvp_combat(info) and not death_confirmed(info) and not back_in and not to_arena:
            # раньше в бою можно было просто прислать loc «lobby» и оказаться в безопасной зоне
            d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
            metrics.inc("pvp.flee_blocked")
            if time.time() - info.get("lf_t", 0) > 1:
                info["lf_t"] = time.time()
                conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"],
                                           "text": f"В бою локацию не покинуть ещё {pvp_combat_left(info)} с"}))
        nl = d.get("loc")
        if nl in LOC_MIN_LVL and nl != old_loc and not info.get("admin"):
            cap = progress.cached_cap(info["id"]) or info.get("lvl_cap") or 1
            if cap < LOC_MIN_LVL[nl]:
                d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
                metrics.inc("loc.lvl_denied")
                if time.time() - info.get("lvl_warn", 0) > 2:
                    info["lvl_warn"] = time.time()
                    conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"],
                                               "text": f"«{LOC_TITLE[nl]}»: нужен {LOC_MIN_LVL[nl]} уровень"}))
        if d.get("loc") == SEASON_LOC and old_loc != SEASON_LOC and not info.get("admin"):
            if not await seasonpts.has_ticket(info["id"]):           # без билета в сезонную зону не пускаем
                # раньше телефон об отказе не узнавал: он «стоял» в сезонной зоне, а сервер считал его в старой
                # локации — убийства там молча не засчитывались. Теперь возвращаем его, как в других отказах.
                d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
                if time.time() - info.get("sz_warn", 0) > 2:
                    info["sz_warn"] = time.time()
                    conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"],
                                               "text": "Сезонная зона: нужен билет сезона"}))
        if d.get("loc") in elite.LOCS and d.get("loc") != old_loc and not info.get("admin") and not elite.member_of(d.get("loc"), info["id"]):
            d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}         # в экземпляр зоны — только его группа
            if time.time() - info.get("el_warn", 0) > 2:
                info["el_warn"] = time.time()
                conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"], "text": "В элитную зону группу заводит лидер"}))
        d = coop_pos_guard(d, info, conn, old_loc)                # в зал «Сотрудничества» — только его пара
        d = arena_pos_guard(d, info, conn, old_loc)               # на арену — только пилоты её боя
        if d.get("loc") == worldboss.LOC and old_loc != worldboss.LOC and not info.get("admin") and not worldboss.open_now():
            d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}         # босса нет и добычи нет — логово закрыто
            if time.time() - info.get("wb_warn", 0) > 2:
                info["wb_warn"] = time.time()
                conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"], "text": "Мировой босс сейчас не в логове"}))
        if d.get("loc") == fear.LOC and old_loc != fear.LOC:
            # «Страх»: с 10 уровня и 2 попытки в сутки (fear.py) — без попытки в подземелье не пускаем
            ok, why = fear.enter(info["id"], fear_lvl(d, info), bool(info.get("admin")))
            if ok:
                conn.push(realtime.encode({"t": "fear", "used": fear.used(info["id"]), "tries": fear.TRIES}))
            else:
                d = {**d, "loc": old_loc, "x": info["x"], "y": info["y"]}
                metrics.inc("fear.denied")
                if time.time() - info.get("fear_warn", 0) > 2:
                    info["fear_warn"] = time.time()
                    conn.push(realtime.encode({"t": "fear", "used": fear.used(info["id"]), "tries": fear.TRIES}))
                    conn.push(realtime.encode({"t": "loc_fix", "loc": old_loc, "x": info["x"], "y": info["y"], "text": why}))
        clean_pos(d, info)
        if info["loc"] in elite.LOCS:
            elite.account(info["id"])                       # минуты в элитной зоне (120 в день)
        elif old_loc in elite.LOCS:
            elite.out_of_zone(info["id"])
        if info["loc"] == fear.LOC:
            fear.seen_inside(info["id"])
        elif old_loc == fear.LOC:
            fear.left(info["id"])                            # вышел из подземелья — следующий вход будет новой попыткой
        if info["loc"] in coop.LOCS or old_loc in coop.LOCS:
            await coop_after_pos(info, old_loc, conn)        # смерть в зале — конец забега для обоих
        if info["loc"] in arena.LOCS:
            arena_after_pos(info, old_loc, conn)             # погиб и сервер об этом не знал — выбыл; вошёл — состояние боя
        if info["loc"] != old_loc:
            hub.moved(conn, old_loc)
            conn.push(realtime.encode(mobworld.state(info["loc"])))   # общие мобы: кто убит, кто ранен
            if info["loc"] == worldboss.LOC:
                conn.push(realtime.encode(worldboss.view()))
                if worldboss.st["loot"]:
                    conn.push(realtime.encode({"t": "wbloot", "items": list(worldboss.st["loot"].values())}))
        if info.pop("pos_fix", False) and time.time() - info.get("fix_t", 0) > 1:
            info["fix_t"] = time.time()                      # вернуть телефон на последнюю честную точку
            conn.push(realtime.encode({"t": "pos_fix", "x": info["x"], "y": info["y"]}))
        # удары по мобам и убийства едут в том же сообщении: сервер гарантированно видит удары раньше убийства
        if d.get("mh"):
            mobguard.on_hits(info["id"], info.get("lvl_cap") or info.get("lvl") or 1, d["mh"])
        if d.get("mk"):
            queue_kills(d, info, conn)
    elif t == "elite":
        await handle_elite(d, info, conn)
    elif t == "coop":
        await handle_coop(d, info, conn)
    elif t == "arena":
        await handle_arena(d, info, conn)
    elif t in ("pinv", "pacc", "pdec", "pleave", "pkick", "heal", "cheal", "cbuff", "pxp"):
        await handle_party(d, info)
    elif t == "pvp":
        await handle_pvp(d, info)
    elif t == "pvp_dead":
        await handle_pvp_dead(d, info)
    elif t == "card":
        # карточка пилота для окна «Инфо»: характеристики и снаряжение (только показ, на бой не влияет)
        if time.time() - info.get("card_t", 0) >= 4:
            info["card_t"] = time.time()
            info["card"] = clean_card(d.get("c"))
    elif t == "card_get":
        try:
            tid = int(d.get("id", 0))
        except (TypeError, ValueError):
            tid = 0
        ti = online(tid)
        if ti and time.time() - info.get("cardq_t", 0) >= 0.5:
            info["cardq_t"] = time.time()
            conn.push(realtime.encode({"t": "card", "id": tid, "nick": ti.get("nick", ""), "lvl": ti.get("lvl", 1), "cls": ti.get("cls", ""),
                                       "hp": ti.get("hp", 0), "mhp": ti.get("mhp", 1), "gt": ti.get("gt", ""), "gn": ti.get("gn", ""),
                                       "c": ti.get("card") or {}}))
    elif t == "emote":
        eid = str(d.get("id", ""))[:10]
        if re.fullmatch(r"[a-z]{2,10}", eid) and time.time() - info.get("emo_t", 0) > 2:
            info["emo_t"] = time.time()
            hub.to_loc(info["loc"], {"t": "emote", "from": info["id"], "id": eid}, skip_uid=info["id"])
    elif t == "sfx":
        fx = skillfx.clean(d, info, time.time())
        if fx:
            broadcast_skill_fx(info, fx)
        else:
            metrics.inc("sfx.drop")
    elif t == "mhit":
        mobworld.on_hits(info, d, hub)
    elif t == "wbhit":
        await worldboss.on_hit(info, d, hub, seasonpts)
    elif t == "twhit":
        await tower.on_hit(info, d, hub, push_to_player)
    elif t == "twdead":
        tower.on_dead(info)
    elif t == "wbpick":
        it = worldboss.on_pick(info, d, hub)
        if it:
            await wb_give(info["id"], it)
    elif t == "mpos":
        mobworld.on_pos(info, d)
    elif t == "mctl":
        mobworld.on_claim(info, d, hub)
    elif t == "mute":
        await handle_mute(d, info)
    elif t == "report":
        await handle_report(d, info)
    elif t in ("reports", "report_close"):
        handle_reports(d, info)
    elif t == "chat":
        await handle_chat(d, info)
    elif t == "ping":                                       # клиент может мерить задержку
        pong = {"t": "pong", "c": d.get("c"), "s": int(time.time() * 1000)}
        if info.get("admin") or info.get("mod"):           # панель отладки: состояние сервера видят только админы и модераторы
            pong["srv"] = metrics.brief(len(clients))
        conn.push(realtime.encode(pong))


# ---------- рассылка мира ----------
def _near(a, b, r2):
    return (a.get("x", 0) - b.get("x", 0)) ** 2 + (a.get("y", 0) - b.get("y", 0)) ** 2 <= r2


def _diff(old, new):
    if old is None or old.keys() != new.keys():
        return None
    ch = {k: v for k, v in new.items() if old.get(k) != v}
    ch["id"] = new["id"]
    return realtime.encode(ch)


def _pub_state(c, slow_tick):
    """Публичное состояние игрока на этом шаге (хранится в info, считается только при изменениях):
    _pv/_pf/_pd — версия, строка целиком, данные; _pp — изменения за этот шаг (от версии _pv-1);
    _kv/_kp — версия на прошлом «медленном» шаге и изменения от неё (для дальних соседей, раз в секунду)."""
    i = c.info
    d = public(i)
    if d != i.get("_pd"):
        i["_pp"] = _diff(i.get("_pd"), d)
        i["_pv"] = i.get("_pv", 0) + 1
        i["_pf"] = realtime.encode(d)
        i["_pd"] = d
    if slow_tick:
        if i.get("_kd_v") != i["_pv"]:
            i["_kp"] = _diff(i.get("_kd"), d)
            i["_kv"] = i.get("_kd_v")                    # от какой версии считаны изменения
            i["_kd"], i["_kd_v"] = d, i["_pv"]
    return i


def world_tick(keepalive, full_tick=False):
    """Один шаг рассылки. Каждый игрок сериализуется ОДИН раз за шаг (и только если изменился).

    Протокол 2 (все текущие клиенты) — два уровня интереса:
      * соседи ближе NEAR_RADIUS — каждый шаг; если телефон знает предыдущую версию, уходят только изменившиеся
        поля (обычно x, y, ang, aim — около 60 байт вместо ~350), телефон сливает их (Object.assign);
      * дальние — раз в секунду (для миникарты), тоже только изменения с прошлой секунды.
    Новые соседи, пропущенные версии и раз в 10 с — целиком. VIEW_RADIUS (если задан) — жёсткая отсечка.
    Замер на 100 бегущих игроках в одной локации: было ~394 КБ/с на игрока, стало ~10–15 КБ/с."""
    r2 = VIEW_RADIUS ** 2 if VIEW_RADIUS > 0 else 0
    r2_out = (VIEW_RADIUS * VIEW_HYST) ** 2 if VIEW_RADIUS > 0 else 0
    n2 = NEAR_RADIUS ** 2 if NEAR_RADIUS > 0 else 0
    for loc, members in list(hub.by_loc.items()):
        conns = [c for c in members if not c.closing]
        if not conns:
            continue
        # одна запись на игрока: если у него открыто несколько вкладок в этой локации, другим показываем только
        # активную (позже всех присылала позицию). Раньше уходили обе с одним id — робот прыгал между двумя точками.
        best = {}
        for o in conns:
            st = _pub_state(o, keepalive)
            cur = best.get(o.uid)
            if cur is None or o.info.get("seen", 0) >= cur[0].info.get("seen", 0):
                best[o.uid] = (o, st)
        states = list(best.values())
        loc_js = json.dumps(loc)
        head = '{"t":"players","loc":' + loc_js + ',"list":['
        for c in conns:
            me, uid = c.info, c.uid
            base = c.sent_view if c.delta else None
            if r2:
                # кто уже на экране, пропадает чуть дальше, чем появляется: без мигания на границе видимости
                vis = [(o, st) for o, st in states if o.uid != uid and
                       _near(me, o.info, r2_out if base is not None and o.uid in base else r2)]
            else:
                vis = [(o, st) for o, st in states if o.uid != uid]
            if not c.delta:
                c.push_snapshot(head + ",".join(st["_pf"] for _, st in vis) + "]}", keepalive)
                continue
            full = base is None or full_tick
            view, up = {}, []
            for o, st in vis:
                i, ver = o.uid, st["_pv"]
                if full:
                    view[i] = ver
                    up.append(st["_pf"])
                    continue
                have = base.get(i)
                if have == ver:
                    view[i] = ver
                    continue
                if have is not None and n2 and not keepalive and not _near(me, o.info, n2):
                    view[i] = have                       # дальний сосед: обновим на «медленном» шаге
                    continue
                view[i] = ver
                if have == ver - 1 and st.get("_pp") is not None:
                    up.append(st["_pp"])
                elif keepalive and have is not None and have == st.get("_kv") and st.get("_kp") is not None:
                    up.append(st["_kp"])
                else:
                    up.append(st["_pf"])
            gone = [] if full else [i for i in base if i not in view]
            if not full and not up and not gone:
                metrics.inc("world.delta_empty")
                continue
            text = ('{"t":"pd","loc":' + loc_js + ',"full":' + ("1" if full else "0") + ',"up":[' + ",".join(up) +
                    '],"gone":' + json.dumps(gone) + '}')
            c.push_snapshot(text, True, view)
            metrics.inc("world.delta_full" if full else "world.delta")
        metrics.inc("world.snapshots", len(conns))


async def world_loop():
    """WORLD_HZ раз в секунду рассылаем игрокам соседей по локации, раз в секунду — состав пати."""
    period = 1.0 / WORLD_HZ
    loop = asyncio.get_running_loop()
    next_t = loop.time()
    tick = 0
    while True:
        next_t += period
        await asyncio.sleep(max(0.0, next_t - loop.time()))
        if loop.time() - next_t > 1.0:                      # сильно отстали — не догоняем пачкой
            next_t = loop.time()
        tick += 1
        t0 = time.perf_counter()
        try:
            if tick % WORLD_HZ == 0:
                for pid in list(parties):
                    await send_party(pid)
                elite_tick()                                # элитная зона: лимит минут и неполная группа
                try:
                    coop.tick(coop_where, coop_dead)        # «Сотрудничество»: сбор, этапы, напарник пропал, время
                except Exception:
                    log.exception("coop tick")              # ошибка события не должна останавливать общих мобов
                    metrics.inc("coop.tick_error")
            mobworld.tick(hub, slow=tick % WORLD_HZ == 0)   # общие мобы: прочность, смерть, возрождение; дальним — раз в секунду
            try:
                await coop_pump()                           # этап зачищен, итоги забега — без ожидания секунды
            except Exception:
                log.exception("coop pump")
                metrics.inc("coop.pump_error")
            try:
                if tick % WORLD_HZ == 0:
                    arena.tick(arena_where, arena_hp, lambda u: bool(online(u)))   # арена: сбор, раунды, итоги, подбор пар
                await arena_pump()
            except Exception:
                log.exception("arena")
                metrics.inc("arena.error")
            worldboss.tick(hub)                             # мировой босс: расписание, удары по площади
            worldthrone.tick(hub)                           # босс трона в Мире: вернулся — сказать всем
            if tick % 5 == 0:
                await tower.tick(hub, seasonpts, push_to_player)   # Кровавая башня: запись, старт, итоги
            world_tick(keepalive=tick % WORLD_HZ == 0,      # раз в секунду шлём даже без изменений
                       full_tick=tick % (WORLD_HZ * 10) == 0)   # дельта-клиентам — полный снимок раз в 10 с
        except Exception:
            log.exception("world tick")
            metrics.inc("world.error")
        metrics.observe("world.tick", (time.perf_counter() - t0) * 1000)


# ---------- уборка временных данных ----------
async def cleanup_loop():
    while True:
        await asyncio.sleep(60)
        try:
            now = time.time()
            online_ids = set(hub.by_uid)
            for uid in [u for u, ts in invite_log.items() if not ts or now - ts[-1] > 60]:
                invite_log.pop(uid, None)
            for uid in list(invites):
                inv = {k: v for k, v in invites[uid].items() if now - v < 60}
                if inv:
                    invites[uid] = inv
                else:
                    invites.pop(uid, None)
            for uid in [u for u, t in last_heal.items() if now - t > 60]:
                last_heal.pop(uid, None)
            for uid in [u for u in med_bucket if u not in online_ids]:
                med_bucket.pop(uid, None)
            for uid in [u for u, t in med_shield.items() if now - t > 60]:
                med_shield.pop(uid, None)
            for uid in [u for u, t in self_shield.items() if now - t > 60]:
                self_shield.pop(uid, None)
            for uid in [u for u, t in last_seen.items() if now - t > 3 * 86400]:
                last_seen.pop(uid, None)                       # дальше «заходил в …» берётся из базы
            for key in [k for k in chat_limits if k[0] not in online_ids]:
                chat_limits.pop(key, None)
            for uid in [u for u in chat_cids if u not in online_ids]:
                chat_cids.pop(uid, None)
            for uid in [u for u in member_party if u not in online_ids]:
                await party_leave(uid)                         # пати без живых участников не висят вечно
            pvp.cleanup(online_ids)
            pvpguard.cleanup()
            for uid in [u for u, t in report_t.items() if now - t > 60]:
                report_t.pop(uid, None)
            mobguard.cleanup(online_ids)
            mobworld.cleanup(online_ids)
            ledger.cleanup(online_ids)
            saveguard.cleanup(online_ids)
            # временные словари модулей: без этого они росли с каждым новым игроком до перезапуска
            items.cleanup(online_ids)
            progress.cleanup(online_ids)
            seasonpts.cleanup(online_ids)
            stats.cleanup()
            vip.cleanup()
            worldboss.cleanup()
            tower.cleanup()
            elite.cleanup(online_ids, set(parties))
            coop.cleanup(online_ids, set(parties))
            fear.cleanup()
            guildlevels.cleanup(online_ids)
            special_quests.cleanup()
            await save_event_days()                            # попытки и минуты событий — на случай перезапуска
            await playstat.tick(online_ids)                    # минута в сети и убийства — для отчёта перед выводом
            metrics.gauge("mem.dicts", {"invites": len(invites), "last_seen": len(last_seen), "chat_limits": len(chat_limits),
                                        "parties": len(parties), "pvp_pairs": len(pvp._pair_t), "pvp_hits": len(pvp._hits)})
        except Exception:
            log.exception("cleanup")


# ---------- база недоступна ----------
# Раньше при недоступной базе каждый запрос падал с 500 и полным traceback в журнал: за минуту простоя Postgres —
# тысячи одинаковых трасс, за которыми не видно остального. Теперь ответ 503 «попробуй позже» (телефон считает
# 5xx потерянным ответом и повторяет: сохранения и покупки — по номеру pid, без двойного списания),
# в журнал — одна строка в минуту со счётчиком, в метрики — http.db_down.
DB_DOWN = (sa_exc.OperationalError, sa_exc.InterfaceError, sa_exc.TimeoutError, ConnectionError)
DB_DOWN_TEXT = "Сервер базы временно недоступен, попробуй через минуту"
_db_down = {"t": -1e9, "n": 0}


def db_down_note(e):
    """Счётчик и редкая строка в журнал. Текст ошибки — только первая строка: адреса базы с паролем в нём нет."""
    metrics.inc("http.db_down")
    _db_down["n"] += 1
    now = time.monotonic()
    if now - _db_down["t"] >= 60:
        first = (str(e).strip().splitlines() or [""])[0][:200]
        log.error("База недоступна: %s: %s (запросов с этой ошибкой за минуту: %d)", type(e).__name__, first, _db_down["n"])
        _db_down["t"], _db_down["n"] = now, 0


@web.middleware
async def db_down_mw(request, handler):
    try:
        return await handler(request)
    except DB_DOWN as e:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            raise                                     # у WebSocket ответ уже начат — его закрывает ws_handler
        db_down_note(e)
        return web.Response(text=DB_DOWN_TEXT, status=503, headers={"Retry-After": "5"})


async def start_web(port: int):
    ensure_epoch()
    await game_bodies()                  # сжимаем страницу до старта: первый игрок не ждёт
    app = web.Application(client_max_size=512 * 1024, middlewares=[db_down_mw])
    app.router.add_get("/", game_page)
    app.router.add_get("/g/{name}", game_part)
    app.router.add_get("/guide.html", guide_page)
    app.router.add_get("/guide", guide_page)
    app.router.add_get("/patches.html", patches_page)
    app.router.add_get("/patches", patches_page)
    app.router.add_get("/api/patches", api_patches)
    app.router.add_get("/health", health)
    app.router.add_get("/live", live)
    app.router.add_get("/ready", ready)
    app.router.add_get("/metrics", metrics_page)
    app.router.add_post("/api/state/load", api_load)
    app.router.add_post("/api/state/save", api_save)
    app.router.add_post("/api/grants/ack", api_ack)
    app.router.add_post("/api/admin/grant", api_admin_grant)
    app.router.add_post("/api/admin/name", api_admin_name)
    app.router.add_post("/api/db", api_db)
    app.router.add_post("/api/guild/donate", api_guild_donate)
    app.router.add_post("/api/top", api_top)
    app.router.add_post("/api/name", api_name)
    app.router.add_post("/api/presence", api_presence)
    app.router.add_post("/api/market/{op}", api_market)
    app.router.add_get("/tonconnect-manifest.json", tonconnect_manifest)
    app.router.add_get("/icon.png", icon_png)
    gram.setup(app)
    items.setup(app)
    vip.setup(app, read_auth)                              # награды уровней VIP — через сервер
    quests.setup(app, read_auth)                           # награды сюжетных и ежедневных квестов — через сервер
    pvp.setup(app)
    app.router.add_post("/api/arena/top", api_arena_top)      # арена PvP: таблица лучших формата и свои рейтинги
    stats.setup(app)
    special_quests.setup(app, read_auth, push_to_player, grant_dict)
    seasonpts.setup(app, read_auth, push_to_player)
    async def api_wboss(request):
        """Состояние мирового босса; админ может вызвать его вне расписания (?start=1) для проверки."""
        body, user = await read_auth(request)
        if body.get("start") and user["admin"] and not worldboss.st["active"]:
            worldboss.start(manual=True)
            hub.to_all({"t": "pinfo", "text": worldboss.ANNOUNCE})
        return web.json_response({"ok": True, **worldboss.view()})
    app.router.add_post("/api/wboss", api_wboss)
    async def api_wthrone(request):
        """Таймер босса трона; админ может вернуть босса сразу (?respawn=1) для проверки."""
        body, user = await read_auth(request)
        if body.get("respawn") and user["admin"]:
            worldthrone.respawn_now(hub)
        return web.json_response({"ok": True, **worldthrone.view()})
    app.router.add_post("/api/wthrone", api_wthrone)
    tower.setup(app, read_auth, online)
    seasonpts.setup_rating(app, read_auth, push_to_player)
    app.router.add_get("/ws", ws_handler)
    # закрепления ролей — ДО приёма запросов: раньше сервер сначала открывал порт, и в это окно ник админа
    # мог закрепиться за чужим id (пустой словарь закреплений = «первый вошедший получает роль»)
    await load_role_pins()
    worldthrone.persist = save_throne                     # время возвращения босса трона — в базу
    await load_throne()                                    # до тиков мира: убитый босс не воскреснет после перезапуска
    await load_event_days()                                # попытки и минуты событий на сегодня — как до перезапуска
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    STATE["runner"] = runner
    STATE["tasks"]["world"] = asyncio.create_task(world_loop())
    STATE["tasks"]["cleanup"] = asyncio.create_task(cleanup_loop())
    STATE["tasks"]["season"] = asyncio.create_task(seasonpts.flush_loop())
    STATE["tasks"]["quests"] = asyncio.create_task(quests.flush_loop())
    STATE["tasks"]["lag"] = asyncio.create_task(metrics.loop_lag_monitor())
    await load_mutes()
    await clean_guilds()
    await gram.migrate_market_to_gram()
    await items.migrate_gear_v2()                          # сначала номера поколений, потом самые старые вещи
    await items.migrate_gear()
    await items.migrate_market_registry()
    STATE["tasks"]["deposit"] = asyncio.create_task(gram.deposit_watcher())
    STATE["ready"] = True
    metrics.gc_watch()
    if os.getenv("GC_FREEZE", "1") != "0":
        metrics.gc_freeze()                                 # запуск окончен — его объекты сборщик больше не обходит
    if LOADTEST:
        log.warning("РЕЖИМ НАГРУЗОЧНОГО ТЕСТА включён (staging, LOADTEST=1)")
    log.info("Игра доступна на порту %s (мир %s Гц, радиус видимости %s, ближняя зона %s)", port, WORLD_HZ,
             VIEW_RADIUS or "вся локация", NEAR_RADIUS or "вся локация")


async def stop_web(drain_s=2.0):
    """Плавная остановка: новых не пускаем, просим клиентов переподключиться, даём очередям уйти, закрываем."""
    if STATE["stopping"]:
        return
    STATE["stopping"] = True
    log.warning("Остановка сервера: %s игроков в сети", len(hub.conns))
    hub.to_all({"t": "reconnect", "text": "Сервер обновляется, переподключаемся…"})
    conns = list(hub.conns.values())
    try:
        await asyncio.wait_for(asyncio.gather(*(c.drain(drain_s) for c in conns), return_exceptions=True), drain_s + 1)
    except asyncio.TimeoutError:
        pass
    for c in conns:
        c.close(realtime.CLOSE_RESTART, "restart")
    await asyncio.sleep(0.3)
    for name, t in list(STATE["tasks"].items()):
        t.cancel()
    await asyncio.gather(*STATE["tasks"].values(), return_exceptions=True)
    if STATE["runner"]:
        await STATE["runner"].cleanup()
    try:
        await seasonpts.flush()                                      # очки сезона не теряются при перезапуске
        await quests.flush_kills()                                   # и счёт убийств для сюжетных квестов
        await save_event_days()                                      # и попытки событий на сегодня
    except Exception:
        log.exception("сезон: сохранение при остановке")
    db_dispose()
    log.warning("Сервер остановлен")
