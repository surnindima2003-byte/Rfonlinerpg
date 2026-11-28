# Гильдии: 30 мест и 30 уровней с характеристиками — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** гильдия — максимум 30 мест и 30 уровней; уровень даёт каждому участнику небольшие характеристики, сервер учитывает их в своих пределах.

**Architecture:** таблица уровней и цен живёт в новом серверном модуле `guildlevels.py` и зеркально в game.html (сверяет тест через node). Сервер помнит уровень гильдии каждого игрока в сети (`guildlevels.remember`) и расширяет пределы PvP, урона по боссам и БМ ровно на его бонус. Телефон применяет бонус последним множителем в `stat()`.

**Tech Stack:** Python 3 (aiohttp-сервер, unittest), один game.html (JS), node для тестов-зеркал.

**Spec:** `docs/superpowers/specs/2026-11-28-guild-levels-design.md`

## Global Constraints

- Места: всегда 30 (`SLOTS = 30`), уровни 1…30 (`LEVEL_MAX = 30`); уровень старой гильдии выше 30 считается 30.
- Прибавка атаки/брони/прочности: уровни 2–10 по +0,2%, 11–20 по +0,3%, 21–30 по +0,5% (на 30-м +9,8%).
- Вехи: 5 — +3% опыта; 10 — +1% крита; 15 — +5% лома с врагов; 20 — +2% скорости атаки; 25 — ещё +3% опыта; 30 — ещё +1% крита и +2% скорости.
- Цена n→n+1: `round(10000 * n**1.7 / 1000) * 1000` лома из казны (1→2 = 10 000; 29→30 = 3 063 000).
- Старый бонус «+3% опыта за уровень» и «+5 мест за уровень» убираются.
- Все новые тексты игры — на 6 языках (строка `Object.assign(I18N, {...})` после последней такой строки).
- Пользователь сам делает Commit + Push: шаги «Commit» в этом плане = прогнать тесты и сообщить список файлов.

## Review Focus

1. Гильдия, где уже больше 30 человек: никого не выгоняют, новых не принимают (сервер «в гильдии нет мест»).
2. Старая гильдия с уровнем 40 (дешёвые старые цены): бонус и показ как у 30, кнопка улучшения скрыта, сервер улучшение не даёт.
3. Игрок ушёл/исключён/гильдию распустили: бонус пропадает и на телефоне, и в пределах сервера (`remember(uid, 0)`).
4. Лидер повысил уровень: участники в сети сразу получают новый бонус в пределах сервера (refresh_guild → apply_guild).
5. Честный сильный игрок гильдии 30 ур. не упирается в пределы PvP (прочность/броня/частота/урон удара), боссов и БМ.

---

### Task 1: Таблица уровней на сервере — `guildlevels.py`

**Files:**
- Create: `guildlevels.py`
- Test: `test_guild_levels.py`

**Interfaces:**
- Produces:
  - `SLOTS = 30`, `LEVEL_MAX = 30`
  - `clamp(level) -> int` — 1…30 (мусор → 1)
  - `bonus(level) -> dict` с ключами `atk, def, hp` (доли, 0.098 на 30), `crit` (проценты), `rate, xp, scrap` (доли)
  - `up_cost(level) -> int` — цена перехода level→level+1; для level ≥ 30 — `None`
  - `remember(uid, level)`, `forget(uid)`, `level_of(uid) -> int` (0 — не в гильдии), `bonus_of(uid) -> dict` (нули без гильдии)
  - `cleanup(online_ids)`

- [ ] **Step 1: Тесты значений из спецификации** (`test_guild_levels.py`, класс `Table`):
  `bonus(1)` — все нули; `bonus(10)["atk"] == 0.018`; `bonus(20)["atk"] == 0.048`; `bonus(30)` == `{"atk":0.098,"def":0.098,"hp":0.098,"crit":2,"rate":0.04,"xp":0.06,"scrap":0.05}` (сравнение с округлением до 1e-9); `bonus(4)["xp"] == 0` и `bonus(5)["xp"] == 0.03`; `bonus(40) == bonus(30)`; `up_cost(1) == 10000`, `up_cost(5) == 154000`, `up_cost(10) == 501000`, `up_cost(29) == 3063000`, `up_cost(30) is None`; `sum(up_cost(n) for n in range(1, 30)) == 34438000`; `bonus_of(7)` без remember — нули, после `remember(7, 15)` — `bonus(15)`, после `forget(7)` — нули.
- [ ] **Step 2:** `python3 -m unittest test_guild_levels` → FAIL (нет модуля).
- [ ] **Step 3:** Реализовать `guildlevels.py` (таблица строится один раз списком `_TABLE[0..30]`, накопительно).
- [ ] **Step 4:** тест → PASS.

### Task 2: Правила гильдии и уровень игрока на сервере — `webserver.py`

**Files:**
- Modify: `webserver.py` (GUILD_BASE_MAX/guild_max/guild_up_cost ~стр. 793–805; check_write «улучшение»; guild_of ~1666; apply_guild ~1682; загрузка при входе ~2974; cleanup_loop)
- Test: `test_guild_rules.py`, `test_guild_chat.py`

**Interfaces:**
- Consumes: `guildlevels.SLOTS, clamp, up_cost, remember, forget, cleanup`
- Produces: `guild_of(s, uid)` → кортеж из 6: `(gid, tag, name, icon, color, level)`; `apply_guild(uid, g)` принимает кортеж из 5 или 6 и вызывает `guildlevels.remember(uid, level)` (или `forget` при `g is None`).

- [ ] **Step 1: Обновить тесты** `test_guild_rules.py`: `ns["guildlevels"] = guildlevels`; улучшение 1→2 стоит 10 000 (вклад участника 2 сделать 30 000; «upgrade valid» `{"level": 2, "spent": 10000}`; неверная цена/пропуск уровня — DENY; без казны — DENY); новый случай «upgrade above 30» — гильдия с `level: 30` и большой казной, `{"level": 31, "spent": …}` → DENY; «capacity respected» → `count == 30` при попытке вступления 35 игроков; новый случай «old guild over 30 keeps members, no new» — 32 записи участников, вступление 33-го → DENY, никто не удалён. `test_guild_chat.py`: `ns["guildlevels"] = guildlevels`, новый случай: `apply_guild(4, ("g1","T","N","gear","#F2A93B",12))` → `guildlevels.level_of(4) == 12`; `apply_guild(4, None)` → `level_of(4) == 0`.
- [ ] **Step 2:** тесты → FAIL.
- [ ] **Step 3:** `guild_max(g)` → `guildlevels.SLOTS`; `guild_up_cost(level)` → `guildlevels.up_cost(level)`; в check_write улучшение запрещено, если `cost is None` (уровень ≥ 30); `guild_of` добавляет `guildlevels.clamp(g.get("level"))`; `apply_guild` и загрузка при входе (`info[...] = g` → через `apply_guild`-логику, первые 5 полей в info, уровень в guildlevels); `guildlevels.cleanup(online_ids)` в cleanup_loop.
- [ ] **Step 4:** `test_guild_rules`, `test_guild_chat`, `test_guild_sync` → PASS.

### Task 3: Пределы сервера с бонусом гильдии

**Files:**
- Modify: `pvpguard.py` (sanitize, hit_rate_ok), `webserver.py` (предел урона удара PvP ~2773, предел БМ при сохранении ~561), `bossguard.py` (player_dps)
- Test: `test_guild_levels.py` (класс `ServerCaps`)

**Interfaces:**
- Consumes: `guildlevels.bonus_of(uid)`
- Produces: `guildlevels.dps_k(b) -> float` = `(1+b["atk"])*(1+b["rate"])*(1+b["crit"]*0.025)`; `guildlevels.bm_k(b) -> float` = `1 + b["atk"] + b["rate"] + b["crit"]/100`.

- [ ] **Step 1: Тесты** (`ServerCaps`): игрок uid=1 без гильдии и uid=2 с `remember(2, 30)`, одинаковые уровень и очки: после `pvpguard.sanitize` предел `mhp` у 2 больше в `1.098` раза (±1), `df_eff` при `df` выше предела — тоже ×1.098; `hit_rate_ok` у 2 пропускает за 10 с больше ударов (частота ×1.04); `bossguard.player_dps({"id":2,…}) / player_dps({"id":1,…}) == dps_k(bonus(30))` (±1e-6); в webserver.py строка предела удара PvP содержит `guildlevels.bonus_of(info["id"])["atk"]`, а предел БМ — `guildlevels.bm_k(`.
- [ ] **Step 2:** тесты → FAIL.
- [ ] **Step 3:** sanitize: `max_hp` и `max_def` ×(1+hp)/(1+def), CP — от нового max_hp; hit_rate_ok: rate ×(1+rate); предел удара PvP ×(1+atk); bossguard: результат ×`dps_k`; БМ: `bm_max` ×`bm_k`.
- [ ] **Step 4:** тесты + `test_pvpguard`, `test_bossguard`, `test_pvp_caps`, `test_class_balance` → PASS.

### Task 4: Игра — бонус, цены, окно гильдии

**Files:**
- Modify: `game.html` (константы гильдии ~4850; `stat()` ~2516; guildExpMult ~4980; лом с врагов `st.loot` ~8867 через `stat().loot`; вкладка «Казна» и шапка в guildView ~5150–5175; кнопка улучшения ~5309; строка I18N)
- Test: `test_guild_levels.py` (класс `MirrorGame`, node; без node — skip)

**Interfaces:**
- Produces (JS): `G_SLOTS = 30`, `G_LEVEL_MAX = 30`, `gLv(g) -> 1..30`, `gLevelBonus(level) -> {atk, def, hp, crit, rate, xp, scrap}`, `upCost(level) -> number|null`, `gMax(g) -> 30`, `myGuildBonus() -> бонус gCur или нули`.

- [ ] **Step 1: Тест-зеркало** `MirrorGame`: node выполняет блок констант гильдии из game.html и печатает `gLevelBonus(1..30)` и `upCost(1..30)`; сравнение с `guildlevels.bonus` / `up_cost` для каждого уровня (`null` ↔ `None`); в game.html нет `gBonus(` и нет `GUILD_BASE_MAX`; `stat()` содержит `myGuildBonus()`.
- [ ] **Step 2:** тест → FAIL.
- [ ] **Step 3:** Константы и функции; в `stat()` после множителей класса: atk/def/maxhp ×(1+бонус), `crit +=`, `rate +=`, `loot +=` scrap; `guildExpMult()` → `1 + myGuildBonus().xp`; окно: шапка «Пилоты N/30» и «Бонус +X%» (atk в %), вкладка «Казна» — текущие бонусы, «Следующий уровень» (что прибавит), цена, кнопка лидера (на 30 — «Максимальный уровень»), список 30 уровней (пройденные отмечены, вехи выделены); переводы новых строк на 6 языков.
- [ ] **Step 4:** тест → PASS; `node --check` скрипта game.html; полный прогон всех тестов.
- [ ] **Step 5: Проверка в браузере** (Playwright, заглушки GDB/gCur): окно гильдии на уровнях 1, 15, 30 и 40 — скриншоты; `stat().atk` у пилота в гильдии 30 ур. больше в 1.098 раза (±1); кнопка улучшения скрыта на 30 и 40.

### Task 5: План доработки и отчёт

**Files:**
- Modify: проектный документ «MetalWar — план доработки» (п. 25: решения владельца по гильдиям, что сделано)

- [ ] **Step 1:** Полный прогон тестов (кроме test_pvp_dedupe — без aiohttp).
- [ ] **Step 2:** Обновить проектный документ; отчёт владельцу и список файлов для Commit + Push. Гильдии — первая часть п. 25; пати, друзья, чат и модерация — следующим шагом.
