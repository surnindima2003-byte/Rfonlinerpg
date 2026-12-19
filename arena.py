"""Арена PvP (решения владельца 19.12.2026): бои пилот на пилота 1×1 и команд 2×2 … 7×7.

Правила (их же показывает окно «Арена» в игре):
  1. Форматы 1×1 … 7×7 (n — пилотов в команде), с MIN_LVL уровня.
  2. Команда арены — до MAX_TEAM пилотов, отдельно от обычной пати: делёж опыта и лута не меняется.
     Лидер создаёт команду и зовёт пилотов; в очередь формата n команда встаёт ровно из n пилотов.
  3. Очередь подбирает соперников с близким рейтингом этого формата (окно растёт с ожиданием).
     Можно вызвать конкретного пилота (1×1) или команду того же размера: вызванный принимает за CH_TTL секунд.
  4. Бой — раунды до WIN побед (не больше MAX_ROUNDS раундов). Перед раундом — отсчёт COUNT секунд на своей
     базе. Павший выбывает до конца раунда. Раунд выигрывает команда, у которой остались живые. На раунд —
     ROUND_TIME секунд: время вышло — побеждает команда, у которой живых больше, при равенстве — у которой больше
     суммарная доля прочности; совсем поровну — ничья раунда (очко никому).
  5. Награда — только рейтинг, свой для каждого формата (Elo по средним рейтингам команд). Ремонт после боя
     бесплатный: гибель на арене не стоит лома и не даёт кармы.
  6. Против фарма рейтинга: одни и те же две команды (по составу) дают рейтинг не больше PAIR_DAILY раз в сутки;
     команда, слабее соперника на WEAK_GAP рейтинга и больше, рейтинга ему не приносит.
  7. Вышел с арены или пропала связь — выбыл до конца раунда; к следующему раунду не вернулся — команда играет
     без него. Команда без единого пилота на арене к началу раунда проигрывает бой.

Модуль без базы и сети, как coop.py: состояние в памяти (перезапуск сервера заканчивает бои без рейтинга).
Сообщения игрокам модуль складывает в очередь — webserver забирает её (drain) и рассылает; рейтинг в базу
пишет webserver по действию ("rate", fmt, changes).
"""
import os
import time

PREFIX = "pvp"
SLOTS = 12
LOCS = tuple(f"{PREFIX}{i}" for i in range(1, SLOTS + 1))
FORMATS = tuple(range(1, 8))          # 1×1 … 7×7
MAX_TEAM = 7
MIN_LVL = 10
WIN = 2                               # до 2 побед в раундах
MAX_ROUNDS = 5                        # ничьи раундов не бесконечны
COUNT = 5                             # отсчёт перед раундом
ROUND_TIME = int(os.getenv("ARENA_ROUND_SEC", "120") or 120)   # 2 минуты (решение владельца); переменная — для проверок на staging
BREAK = 4                             # итог раунда на экране — потом следующий отсчёт
GATHER = 20                           # столько ждём, пока все доберутся до арены
RESULT_STAY = 8                       # после боя — итог на экране, потом всех возвращает в ангар
CH_TTL = 30                           # вызов ждёт ответа
INV_TTL = 60                          # приглашение в команду ждёт ответа
ASSIST_SEC = 10                       # помощь в сбитии: попал по нему за 10 с до гибели
RATING0 = 1000
RATING_K = 24
RATING_MIN_GAIN = 4
WEAK_GAP = 400
PAIR_DAILY = 3
# место на арене: база команды A слева, B справа (game.html → PVPA); у каждого пилота — своя точка базы
W, H = 1800, 1100
BASE = ((260, 550), (1540, 550))
ENTRY = [BASE[0], BASE[1]]            # точки входа для проверки локации (pvpguard.ENTRY_PREFIX)

teams = {}                            # tid -> {"id", "leader", "members": [uid], "inv": {uid: t}}
member_team = {}                      # uid -> tid
queues = {n: [] for n in FORMATS}     # n -> [{"key", "members", "rating", "t"}]
challenges = {}                       # cid -> {"id", "from", "to", "fmt", "t", "fm", "tm"}
matches = {}                          # loc -> бой
match_of = {}                         # uid -> loc
_pair_day = {}                        # (ключ пары составов) -> [сутки, раз]
_out = []                             # сообщения и действия для webserver
_seq = [0]


def _now(now):
    return time.time() if now is None else now


def _id(pre):
    _seq[0] += 1
    return f"{pre}{_seq[0]}"


def is_loc(loc):
    return isinstance(loc, str) and loc in LOCS


def spawn_of(team, i, n):
    """Точка пилота i (из n) на базе своей команды: столбиком, чтобы роботы не стояли друг в друге."""
    bx, by = BASE[team]
    dy = (i - (n - 1) / 2) * 70
    dx = (i % 2) * (30 if team == 0 else -30)
    return [bx + dx, by + dy]


# ---------- команда арены ----------
def team_of(uid):
    tid = member_team.get(uid)
    return teams.get(tid) if tid else None


def team_create(uid):
    if member_team.get(uid):
        return team_of(uid)
    tid = _id("at")
    teams[tid] = {"id": tid, "leader": uid, "members": [uid], "inv": {}}
    member_team[uid] = tid
    return teams[tid]


def team_invite(leader, uid, now=None):
    """Пригласить пилота в свою команду. Возвращает текст ошибки или None."""
    t = team_of(leader)
    if not t:
        t = team_create(leader)
    if t["leader"] != leader:
        return "Звать в команду может только её лидер"
    if uid == leader or uid in t["members"]:
        return "Этот пилот уже в команде"
    if member_team.get(uid):
        return "Пилот уже в другой команде арены"
    if len(t["members"]) >= MAX_TEAM:
        return f"В команде уже {MAX_TEAM} пилотов"
    if busy(leader):
        return "Команда в очереди или в бою — сначала выйди из очереди"
    t["inv"][uid] = _now(now)
    return None


def team_accept(uid, tid, now=None):
    t = teams.get(tid)
    now = _now(now)
    if not t or now - t["inv"].get(uid, -1e9) > INV_TTL:
        return "Приглашение устарело"
    if member_team.get(uid):
        return "Сначала выйди из своей команды арены"
    if len(t["members"]) >= MAX_TEAM:
        return f"В команде уже {MAX_TEAM} пилотов"
    if busy(t["leader"]) or match_of.get(uid):
        return "Команда уже в очереди или в бою"
    t["inv"].pop(uid, None)
    t["members"].append(uid)
    member_team[uid] = tid
    return None


def team_leave(uid):
    """Выйти из команды (лидер уходит — лидером становится следующий; последний — команда распускается)."""
    t = team_of(uid)
    if not t:
        return
    queue_leave(uid)
    t["members"].remove(uid)
    member_team.pop(uid, None)
    if not t["members"]:
        teams.pop(t["id"], None)
        return
    if t["leader"] == uid:
        t["leader"] = t["members"][0]


def team_kick(leader, uid):
    t = team_of(leader)
    if not t or t["leader"] != leader or uid not in t["members"] or uid == leader:
        return "Исключать из команды может только лидер"
    team_leave(uid)
    return None


# ---------- очередь ----------
def busy(uid):
    """Пилот (или его команда) уже в очереди, ждёт ответа на вызов или в бою."""
    if match_of.get(uid):
        return True
    for q in queues.values():
        if any(uid in e["members"] for e in q):
            return True
    return False


def entry_for(uid, fmt):
    """Кто встаёт в очередь: 1×1 — сам пилот; команды — его команда ровно из fmt пилотов (встаёт лидер)."""
    if fmt not in FORMATS:
        return None, "Нет такого формата"
    if fmt == 1:
        return {"key": ("u", uid), "members": [uid]}, None
    t = team_of(uid)
    if not t:
        return None, f"Для {fmt}×{fmt} собери команду арены из {fmt} пилотов"
    if t["leader"] != uid:
        return None, "Встать в очередь может только лидер команды"
    if len(t["members"]) != fmt:
        return None, f"Для {fmt}×{fmt} в команде нужно ровно {fmt} пилотов (сейчас {len(t['members'])})"
    return {"key": ("t", t["id"]), "members": list(t["members"])}, None


def check_members(members, infos, admin=False):
    """Все на связи, живы, с нужного уровня и не заняты другим событием. Текст ошибки или None."""
    for m in members:
        i = infos.get(m)
        if not i:
            return "Не все пилоты команды в игре"
        if not admin and int(i.get("lvl") or 1) < MIN_LVL:
            return f"{i.get('nick', 'Пилот')}: арена открывается с {MIN_LVL} уровня"
        if i.get("dead"):
            return f"{i.get('nick', 'Пилот')} ещё не вернулся в ангар после гибели"
    return None


def queue_join(uid, fmt, infos, ratings, now=None, admin=False):
    """Встать в очередь. ratings — {uid: рейтинг этого формата} из базы. Текст ошибки или None."""
    e, why = entry_for(uid, fmt)
    if why:
        return why
    if any(busy(m) for m in e["members"]):
        return "Уже в очереди или в бою"
    why = check_members(e["members"], infos, admin)
    if why:
        return why
    e["rating"] = sum(ratings.get(m, RATING0) for m in e["members"]) / len(e["members"])
    e["pr"] = {m: ratings.get(m, RATING0) for m in e["members"]}
    e["t"] = _now(now)
    e["fmt"] = fmt
    queues[fmt].append(e)
    for m in e["members"]:
        _msg(m, {"t": "arena", "ev": "queued", "fmt": fmt})
    return None


def queue_leave(uid):
    """Выйти из очереди (за себя и всю свою команду). True — кто-то вышел."""
    left = False
    for fmt, q in queues.items():
        for e in [e for e in q if uid in e["members"]]:
            q.remove(e)
            left = True
            for m in e["members"]:
                _msg(m, {"t": "arena", "ev": "unqueued", "fmt": fmt})
    return left


def queue_size(fmt):
    return len(queues.get(fmt, ()))


def _window(wait):
    """Окно подбора по рейтингу: сначала ±100, за каждые 10 с ожидания — ещё +50, через 2 мин — любое."""
    return 100 + 50 * int(wait // 10) if wait < 120 else 1e9


def matchmake(online_ok, now=None):
    """Пары из очереди: ближайший рейтинг в пределах окна более терпеливого из двоих. Возвращает созданные бои."""
    now = _now(now)
    made = []
    for fmt, q in queues.items():
        q[:] = [e for e in q if all(online_ok(m) for m in e["members"])]   # пропал из игры — вышел из очереди
        q.sort(key=lambda e: e["t"])
        used = set()
        for i, a in enumerate(q):
            if id(a) in used:
                continue
            best, bd = None, None
            for b in q[i + 1:]:
                if id(b) in used or set(a["members"]) & set(b["members"]):
                    continue
                d = abs(a["rating"] - b["rating"])
                if d <= max(_window(now - a["t"]), _window(now - b["t"])) and (bd is None or d < bd):
                    best, bd = b, d
            if best is not None:
                m = start(fmt, a, best, now)
                if m:
                    used.add(id(a))
                    used.add(id(best))
                    made.append(m)
        q[:] = [e for e in q if id(e) not in used]
    return made


# ---------- вызов ----------
def challenge(from_uid, to_uid, fmt, infos, now=None):
    """Вызов: 1×1 — пилоту; команды — лидеру другой команды того же размера. Возвращает (вызов, ошибка)."""
    now = _now(now)
    if from_uid == to_uid:
        return None, "Нельзя вызвать самого себя"
    a, why = entry_for(from_uid, fmt)
    if why:
        return None, why
    if fmt == 1:
        b = {"key": ("u", to_uid), "members": [to_uid]}
    else:
        t = team_of(to_uid)
        if not t or len(t["members"]) != fmt:
            return None, f"У этого пилота нет команды арены из {fmt} пилотов"
        b = {"key": ("t", t["id"]), "members": list(t["members"]), "leader": t["leader"]}
    if set(a["members"]) & set(b["members"]):
        return None, "Это твоя же команда"
    if any(busy(m) for m in a["members"]):
        return None, "Сначала выйди из очереди"
    if any(busy(m) for m in b["members"]):
        return None, "Соперник уже в очереди или в бою"
    why = check_members(a["members"] + b["members"], infos)
    if why:
        return None, why
    for c in challenges.values():
        if c["from"] == a["key"] and now - c["t"] < CH_TTL:
            return None, "Ты уже ждёшь ответа на вызов"
    cid = _id("ch")
    c = {"id": cid, "from": a["key"], "to": b["key"], "fmt": fmt, "t": now, "fm": a["members"], "tm": b["members"],
         "by": from_uid, "ans": b.get("leader", to_uid)}
    challenges[cid] = c
    return c, None


def challenge_answer(uid, cid, yes, infos, ratings, now=None):
    """Ответ на вызов (отвечает вызванный пилот или лидер вызванной команды). Возвращает (бой, ошибка)."""
    now = _now(now)
    c = challenges.get(cid)
    if not c or now - c["t"] > CH_TTL:
        challenges.pop(cid, None)
        return None, "Вызов устарел"
    if uid != c["ans"]:
        return None, "Ответить на вызов может только вызванный пилот или лидер команды"
    challenges.pop(cid, None)
    if not yes:
        _msg(c["by"], {"t": "arena", "ev": "info", "text": "Вызов отклонён"})
        return None, None
    # составы могли поменяться, пока ждали ответа
    a, why = entry_for(c["by"], c["fmt"])
    if why or a["key"] != c["from"]:
        return None, why or "Команда соперника изменилась"
    b, why = entry_for(uid, c["fmt"]) if c["fmt"] > 1 else ({"key": ("u", uid), "members": [uid]}, None)
    if why or b["key"] != c["to"]:
        return None, why or "Состав команды изменился"
    if any(busy(m) for m in a["members"] + b["members"]):
        return None, "Кто-то уже в очереди или в бою"
    why = check_members(a["members"] + b["members"], infos)
    if why:
        return None, why
    for e in (a, b):
        e["rating"] = sum(ratings.get(m, RATING0) for m in e["members"]) / len(e["members"])
        e["pr"] = {m: ratings.get(m, RATING0) for m in e["members"]}
    m = start(c["fmt"], a, b, now, challenge=True)
    if not m:
        return None, "Все арены заняты — попробуйте через минуту"
    return m, None


def expire(now=None):
    now = _now(now)
    for cid, c in list(challenges.items()):
        if now - c["t"] > CH_TTL:
            challenges.pop(cid, None)
            _msg(c["by"], {"t": "arena", "ev": "info", "text": "Вызов не принят"})
    for t in teams.values():
        for u, ti in list(t["inv"].items()):
            if now - ti > INV_TTL:
                t["inv"].pop(u, None)


# ---------- бой ----------
def free_loc():
    for loc in LOCS:
        if loc not in matches:
            return loc
    return None


def start(fmt, a, b, now=None, challenge=False):
    loc = free_loc()
    if not loc:
        return None
    now = _now(now)
    m = {"loc": loc, "fmt": fmt, "teams": [list(a["members"]), list(b["members"])], "keys": [a["key"], b["key"]],
         "rating": [a.get("rating", RATING0), b.get("rating", RATING0)], "score": [0, 0], "round": 0,
         "phase": "gather", "t_end": now + GATHER, "alive": set(), "inside": set(), "challenge": challenge,
         "draws": 0, "result": None, "t0": now, "log": [],
         "pr": {**a.get("pr", {}), **b.get("pr", {})}, "hist": [], "hits": {}, "fight": 0.0,
         "st": {u: {"k": 0, "a": 0, "d": 0, "dmg": 0} for u in list(a["members"]) + list(b["members"])}}
    matches[loc] = m
    for ti, members in enumerate(m["teams"]):
        for i, u in enumerate(members):
            match_of[u] = loc
            _msg(u, {"t": "arena", "ev": "go", "loc": loc, "team": ti, "spawn": spawn_of(ti, i, len(members)), "fmt": fmt})
    return m


def team_idx(m, uid):
    if uid in m["teams"][0]:
        return 0
    if uid in m["teams"][1]:
        return 1
    return -1


def can_hit(loc, a, b):
    """Удар засчитывается: идёт раунд, оба живы и в разных командах."""
    m = matches.get(loc)
    if not m or m["phase"] != "fight":
        return False
    ta, tb = team_idx(m, a), team_idx(m, b)
    return ta >= 0 and tb >= 0 and ta != tb and a in m["alive"] and b in m["alive"]


def on_hit(loc, a, b, dmg, now=None):
    """Засчитанный сервером удар a по b на арене: урон — в итог боя, a — в помощники, если b скоро падёт."""
    m = matches.get(loc)
    if not m or m["phase"] != "fight" or a not in m["st"] or b not in m["st"]:
        return
    m["st"][a]["dmg"] += max(0, int(dmg))
    m["hits"].setdefault(b, {})[a] = _now(now)


def allies(loc, a, b):
    m = matches.get(loc)
    return bool(m) and team_idx(m, a) >= 0 and team_idx(m, a) == team_idx(m, b)


def on_dead(loc, uid, killer=None, now=None, left=False):
    """Пилот пал (или вышел с арены, left) — выбыл до конца раунда. True — смерть засчитана сейчас.
    Убийце — сбитый, тем из его команды, кто попадал по павшему за ASSIST_SEC, — помощь; всем — строка в ленту."""
    m = matches.get(loc)
    if not m or uid not in m["alive"]:
        return False
    now = _now(now)
    m["alive"].discard(uid)
    m["log"].append((uid, killer))
    st, ti = m.get("st", {}), team_idx(m, uid)
    kill = killer if killer is not None and team_idx(m, killer) == 1 - ti and ti >= 0 else None
    helpers = []
    if not left and uid in st:
        st[uid]["d"] += 1
        hits = m.get("hits", {}).pop(uid, {})
        if kill is None and hits:                                  # удар не дошёл, а смерть засчитана — сбил последний попавший
            last = max(hits, key=hits.get)
            kill = last if now - hits[last] <= ASSIST_SEC else None
        if kill in st:
            st[kill]["k"] += 1
        for a, t in hits.items():
            if a != kill and a in st and team_idx(m, a) == 1 - ti and now - t <= ASSIST_SEC:
                st[a]["a"] += 1
                helpers.append(a)
    _send_view(m, now, ev="down", extra={"kf": {"v": uid, "k": kill, "as": helpers, "left": bool(left)}})
    if m["phase"] == "fight" and (not _alive(m, 0) or not _alive(m, 1)):
        _round_end(m, now)
    return True


def _alive(m, ti):
    return [u for u in m["teams"][ti] if u in m["alive"]]


def _round_start(m, now):
    m["round"] += 1
    m["phase"] = "count"
    m["t_end"] = now + COUNT
    m["alive"] = set(u for u in m["teams"][0] + m["teams"][1] if u in m["inside"])
    for ti, members in enumerate(m["teams"]):
        for i, u in enumerate(members):
            if u in m["inside"]:
                _out.append(("reset", u, m["loc"], spawn_of(ti, i, len(members))))
    _send_view(m, now, ev="round")


def _round_end(m, now, hp_of=None):
    now = _now(now)
    if m["phase"] not in ("fight", "count"):
        return
    a, b = len(_alive(m, 0)), len(_alive(m, 1))
    win, why = None, "draw"
    if a and not b:
        win, why = 0, "wipe"
    elif b and not a:
        win, why = 1, "wipe"
    elif a != b:
        win, why = (0 if a > b else 1), "alive"
    elif hp_of and a:
        ha = sum(hp_of(u) for u in _alive(m, 0))
        hb = sum(hp_of(u) for u in _alive(m, 1))
        if abs(ha - hb) > 1e-6:
            win, why = (0 if ha > hb else 1), "hp"
    if m["phase"] == "fight":
        m["fight"] += max(0.0, now - (m["t_end"] - ROUND_TIME))   # сколько шёл раунд — в итог
    m.setdefault("hist", []).append([win, why])
    m["why"] = why
    if win is None:
        m["draws"] += 1
    else:
        m["score"][win] += 1
    m["phase"] = "break"
    m["t_end"] = now + BREAK
    m["last"] = win
    _send_view(m, now, ev="score")


def _finish(m, win, now, reason=""):
    now = _now(now)
    m["phase"] = "done"
    m["t_end"] = now + RESULT_STAY
    m["result"] = win
    changes = {}
    gain = 0
    if win is not None:
        lose = 1 - win
        if rating_allowed(m, win, now):
            gain = rating_change(m["rating"][win], m["rating"][lose])
        for u in m["teams"][win]:
            changes[u] = (gain, "w")
        for u in m["teams"][lose]:
            changes[u] = (-gain, "l")
    else:
        for u in m["teams"][0] + m["teams"][1]:
            changes[u] = (0, "d")
    m["gain"] = gain
    m["reason"] = reason
    m["chg"] = changes
    _out.append(("rate", m["fmt"], changes))
    _send_view(m, now, ev="end")


def rating_change(w, l):
    expected = 1.0 / (1.0 + 10 ** ((l - w) / 400.0))
    return max(RATING_MIN_GAIN, min(RATING_K, round(RATING_K * (1.0 - expected))))


def rating_allowed(m, win, now):
    """Слишком слабый проигравший — без рейтинга; одна и та же пара составов — не чаще PAIR_DAILY раз в сутки."""
    lose = 1 - win
    if m["rating"][lose] < m["rating"][win] - WEAK_GAP:
        m["norate"] = "weak"
        return False
    key = (m["fmt"],) + tuple(sorted((tuple(sorted(m["teams"][0])), tuple(sorted(m["teams"][1])))))
    day = int(now // 86400)
    rec = _pair_day.get(key)
    if rec and rec[0] == day:
        if rec[1] >= PAIR_DAILY:
            m["norate"] = "pair"
            return False
        rec[1] += 1
    else:
        _pair_day[key] = [day, 1]
        if len(_pair_day) > 50000:
            for k in [k for k, v in _pair_day.items() if v[0] < day]:
                _pair_day.pop(k, None)
    return True


def go_home(uid):
    """Бой окончен, итог прочитан — пилот уходит в ангар сам, не дожидаясь RESULT_STAY. True — ушёл."""
    loc = match_of.get(uid)
    m = matches.get(loc) if loc else None
    if not m or m["phase"] != "done":
        return False
    match_of.pop(uid, None)
    m.setdefault("gone", set()).add(uid)
    _out.append(("home", uid, loc))
    return True


def leave(uid, now=None):
    """Пилот сам вышел из боя (портал, выход из игры): выбыл до конца раунда и больше не возвращается."""
    loc = match_of.get(uid)
    m = matches.get(loc) if loc else None
    if not m:
        return
    m["inside"].discard(uid)
    m.setdefault("gone", set()).add(uid)
    on_dead(loc, uid, None, now, left=True)


def tick(where, hp_of=lambda uid: 1.0, online_ok=lambda uid: True, now=None):
    """Раз в секунду: сбор на арене, отсчёт, время раунда, ушедшие с арены, итоги; подбор пар; старые вызовы."""
    now = _now(now)
    expire(now)
    for loc, m in list(matches.items()):
        members = m["teams"][0] + m["teams"][1]
        here = {u for u in members if where(u) == loc and u not in m.get("gone", ())}
        if m["phase"] == "gather":
            m["inside"] |= here
            if all(u in m["inside"] for u in members) or now >= m["t_end"]:
                if not any(u in m["inside"] for u in m["teams"][0]) or not any(u in m["inside"] for u in m["teams"][1]):
                    side = 0 if any(u in m["inside"] for u in m["teams"][0]) else 1 if any(u in m["inside"] for u in m["teams"][1]) else None
                    _finish(m, side, now, "no_show")
                else:
                    _round_start(m, now)
            continue
        # ушёл с арены (портал, обрыв связи) — выбыл до конца раунда
        for u in list(m["alive"]):
            if u not in here:
                m["inside"].discard(u)
                on_dead(loc, u, None, now, left=True)
        m["inside"] = (m["inside"] | here) - m.get("gone", set())
        if m["phase"] == "count" and now >= m["t_end"]:
            m["phase"] = "fight"
            m["t_end"] = now + ROUND_TIME
            if not _alive(m, 0) or not _alive(m, 1):
                _round_end(m, now, hp_of)
            else:
                _send_view(m, now, ev="fight")
        elif m["phase"] == "fight" and now >= m["t_end"]:
            _round_end(m, now, hp_of)
        elif m["phase"] == "break" and now >= m["t_end"]:
            sa, sb = m["score"]
            rounds = m["round"]
            if sa >= WIN or sb >= WIN or rounds >= MAX_ROUNDS:
                _finish(m, 0 if sa > sb else 1 if sb > sa else None, now, "score")
            elif not any(u in m["inside"] for u in m["teams"][0]) or not any(u in m["inside"] for u in m["teams"][1]):
                side = 0 if any(u in m["inside"] for u in m["teams"][0]) else 1 if any(u in m["inside"] for u in m["teams"][1]) else None
                _finish(m, side, now, "left")
            else:
                _round_start(m, now)
        elif m["phase"] == "done" and now >= m["t_end"]:
            for u in members:
                if match_of.get(u) == loc:
                    match_of.pop(u, None)
                    if where(u) == loc:
                        _out.append(("home", u, loc))
            matches.pop(loc, None)
    return matchmake(online_ok, now)


def view(m, uid=None, now=None, ev="state"):
    now = _now(now)
    done = m["phase"] == "done"
    st, chg, pr = m.get("st", {}), m.get("chg", {}), m.get("pr", {})

    def card(u):
        c = {"id": u, "alive": u in m["alive"], "in": u in m["inside"]}
        if done:                                        # итог боя: сбил / помог / выбыл / урон, рейтинг было → изменение
            s = st.get(u, {})
            c.update(k=s.get("k", 0), a=s.get("a", 0), d=s.get("d", 0), dmg=s.get("dmg", 0),
                     r0=round(pr.get(u, RATING0)), dr=chg.get(u, (0, ""))[0], gone=u in m.get("gone", ()))
        return c
    out = {"t": "arena", "ev": ev, "loc": m["loc"], "fmt": m["fmt"], "team": team_idx(m, uid) if uid else -1,
           "teams": [[card(u) for u in ms] for ms in m["teams"]],
           "score": list(m["score"]), "round": m["round"], "phase": m["phase"], "left": max(0, round(m["t_end"] - now, 1)),
           "hist": [list(h) for h in m.get("hist", [])], "ch": bool(m.get("challenge")),
           "win": m.get("last") if ev == "score" else m.get("result") if done else None,
           "why": m.get("why") if ev == "score" else None,
           "gain": m.get("gain", 0) if done else None, "reason": m.get("reason") if done else None}
    if done:
        out["dur"] = round(m.get("fight", 0.0))
        out["norate"] = m.get("norate")                 # без рейтинга: weak — соперник слабее на WEAK_GAP, pair — лимит пары за сутки
    return out


def _send_view(m, now=None, ev="state", extra=None):
    for u in m["teams"][0] + m["teams"][1]:
        if u in m.get("gone", ()):
            continue
        v = view(m, u, now, ev)
        if extra:
            v.update(extra)
        _msg(u, v)


def _msg(uid, payload):
    _out.append(("msg", uid, payload))


def drain():
    out = list(_out)
    _out.clear()
    return out


def state_for(uid, now=None):
    """Для окна «Арена»: команда, очередь, текущий бой, входящие вызовы и приглашения."""
    now = _now(now)
    t = team_of(uid)
    q = None
    for fmt, lst in queues.items():
        for e in lst:
            if uid in e["members"]:
                q = {"fmt": fmt, "wait": round(now - e["t"])}
    inc = [{"id": c["id"], "fmt": c["fmt"], "by": c["by"], "left": round(CH_TTL - (now - c["t"]))}
           for c in challenges.values() if c["ans"] == uid and now - c["t"] <= CH_TTL]
    inv = [{"tid": tid, "leader": tm["leader"], "n": len(tm["members"])} for tid, tm in teams.items()
           if now - tm["inv"].get(uid, -1e9) <= INV_TTL]
    return {"t": "arena", "ev": "state", "team": {"id": t["id"], "leader": t["leader"], "members": list(t["members"])} if t else None,
            "queue": q, "sizes": {str(n): len(queues[n]) for n in FORMATS}, "match": match_of.get(uid),
            "challenges": inc, "invites": inv}
