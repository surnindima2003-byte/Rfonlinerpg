# MetalWar — правила для ИИ-ассистентов (Claude, Codex и др.)

Telegram WebApp MMORPG: Python-сервер (aiohttp + aiogram + SQLAlchemy, PostgreSQL на Railway, SQLite локально)
и один большой клиент `game.html` (~18,7 тыс. строк, без сборки). Сервер работает на Railway.

## Где что лежит

| Файл | Что внутри |
| --- | --- |
| `main.py` | запуск бота и веб-сервера |
| `webserver.py` | HTTP API (`/api/...`), авторизация по Telegram initData, сохранения, админка |
| `realtime.py`, `mobworld.py` | WebSocket-мир: позиции игроков, общие мобы, рассылка снимков |
| `saveguard.py`, `mobguard.py`, `pvpguard.py`, `bossguard.py`, `ledger.py`, `pveguard.py` | серверные проверки от читов (режимы `off` / `shadow` / `on`) |
| `gram.py`, `items.py`, `db_atomic.py` | валюта GRAM, предметы (лут, Лут 2.0 за `LOOT_V2`, золото — аккаунтам старше 60 дней), атомарные операции с базой |
| `marketq.py`, `playstat.py`, `economy.py` | поиск и фильтры маркета, средняя цена за 7 дней; убийства и часы в сети для отчёта перед выводом; сводка экономики для админа |
| `backup.py`, `tools/restore.py` | резервные копии и восстановление |
| `game.html`, `bootpage.py` | клиент и загрузчик, который отдаёт его частями |
| `loadtest.py`, `tools/bench_server.py`, `load-runbook.md`, `docs/server-load-plan.md` | нагрузка |

## Команды

```bash
pip install -r requirements.txt
python -m pytest -q                       # все тесты (корень + tests/); должны проходить и при TZ=UTC
python tools/bench_server.py 25 50 100    # замер мира без сети и базы (aiohttp не нужен)
python tools/ui_crawl.py game.html 1920x1080 390x844 > ui-crawl.json   # обход всех вкладок и кнопок (Playwright)
python tools/vfx_bench.py game.html 25 50 100 > vfx.json   # FPS картинки с 25/50/100 виртуальными пилотами (VB_GQ=0,2,3 — качество)
```

Нагрузочный прогон с ботами — только на staging, по `load-runbook.md`. Никогда не на боевом сервере.

## Правила

1. Работа — в отдельной ветке. В `main` попадает только проверенная ветка: все тесты зелёные, затем слияние (владелец разрешил Claude сливать самому). С `main` работает боевой сервер на Railway.
2. Перед коммитом — `python -m pytest -q`, всё зелёное (в цепочке команд — с `set -o pipefail`, иначе `pytest | tail` не остановит слияние). Не писать «тесты прошли», если они не запускались.
3. Клиенту не доверять: валюта, урон, опыт, предметы и характеристики проверяются на сервере.
4. Не менять игровой баланс (цены, шансы дропа, урон, опыт) без явной просьбы владельца.
5. Не переключать режимы проверок (`MOB_GUARD`, `SAVE_GUARD`, `RES_LEDGER`) по умолчанию — это решение владельца.
6. Ничего необратимого с рабочей базой: миграции только добавляют, вайп — только через `WIPE_TOKEN`/`WIPE_CONFIRM`.
7. Токены и ключи — только в переменных Railway, не в коде, не в `game.html`, не в логах.
8. Время — aware (`datetime.now(timezone.utc)` или `time.time()`), не `utcnow()`.
9. Текст игроков в клиенте выводить через `textContent` или `esc()`, не голым `innerHTML`.
10. Комментарии и сообщения коммитов — по-русски, как во всём проекте. Новый тест — `test_<тема>.py` в корне.
