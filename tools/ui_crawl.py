"""Обход интерфейса игры: все нижние вкладки, внутри — все видимые кнопки; ошибки JS и вылезание за экран.

Локальная копия game.html, /api/** отвечает 503, telegram.org отключён — на сервер ничего не пишется.
Кнопки оплаты, выхода и удаления не нажимаются (SKIP). Нужен Playwright с Chromium.

  python3 tools/ui_crawl.py game.html 1920x1080 1280x720 3840x2160 390x844 > ui-crawl.json

В отчёте по каждому размеру и вкладке: сколько кнопок нажато, какие не удалось найти по имени (обычно — иконки
с другой подписью для экранных чтецов, это не ошибка), что вылезло за экран и какие ошибки JS появились.
Снимки вкладок — crawl_<ширина>_<вкладка>.png в текущей папке.

С данными сервера — только staging (LOADTEST/ENV_NAME=staging), никогда не боевой:
  CRAWL_BOT_TOKEN=<BOT_TOKEN staging> CRAWL_UID=555000001 \
    python3 tools/ui_crawl.py https://<staging-домен>/ 1920x1080 390x844 > ui-crawl-live.json
Игра получает initData, подписанный токеном staging (как от Telegram), и ходит в настоящий API. В отчёте
дополнительно api_errors — ответы API с кодом 4xx/5xx (адрес, код, начало ответа) по каждой вкладке."""
import json
import os
import sys
from playwright.sync_api import sync_playwright

LIVE = sys.argv[1].startswith("http")
SRC = sys.argv[1] if LIVE else os.path.abspath(sys.argv[1])
if LIVE and "railway.app" in SRC and "staging" not in SRC:
    sys.exit("Обход с данными — только на staging (в адресе нет «staging»)")
SIZES = [tuple(int(v) for v in a.split("x")) for a in sys.argv[2:]] or [(1920, 1080)]
SKIP = ("Выход", "Выйти", "Удалить", "Сбросить", "Покинуть", "Распустить", "Вайп", "Купить", "Оплатить", "TON", "Telegram Stars", "Пополнить", "Вывести", "Подключить кошелёк")
OVERFLOW = """() => { const W = innerWidth, H = innerHeight, o = [];
  for (const e of document.querySelectorAll('body *')) { const s = getComputedStyle(e);
    if (s.display == 'none' || s.visibility == 'hidden' || s.opacity == '0' || e.closest('[hidden]')) continue;
    if (['CANVAS','svg','path','g','line','circle','rect'].includes(e.tagName)) continue;
    const r = e.getBoundingClientRect(); if (r.width < 6 || r.height < 6) continue;
    let p = e.parentElement, clipped = false;
    while (p && p !== document.body) { const ps = getComputedStyle(p); if (/(auto|scroll|hidden)/.test(ps.overflowX + ps.overflowY)) { clipped = true; break; } p = p.parentElement; }
    if (clipped) continue;
    if (r.right > W + 2 || r.left < -2) o.push((e.id || String(e.className).split(' ')[0] || e.tagName) + ':' + Math.round(r.left) + '..' + Math.round(r.right)); }
  return [...new Set(o)].slice(0, 6); }"""
VISIBLE_BTNS = """() => [...document.querySelectorAll('button, [role=button], .tab, [data-tab]')]
  .filter(e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 4 && r.height > 4 && r.bottom > 0 && r.top < innerHeight && s.visibility != 'hidden' && !e.disabled && !e.closest('[hidden]'); })
  .map(e => (e.innerText || e.getAttribute('aria-label') || e.title || '').trim().split('\\n')[0].slice(0, 40)).filter(Boolean)"""


API_ERRS = []


def tg_stub(uid):
    """Telegram.WebApp с initData, подписанным токеном staging, — как его отдаёт Telegram (см. loadtest.init_data)."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import importlib.util
    spec = importlib.util.spec_from_file_location("lt", os.path.join(sys.path[0], "loadtest.py"))
    src = open(spec.origin, encoding="utf-8").read()
    ns = {}
    exec(src[:src.index("class Stats")].replace("import aiohttp", ""), ns)
    data = ns["init_data"](os.environ["CRAWL_BOT_TOKEN"], uid, f"crawl{uid % 1000}")
    user = {"id": uid, "first_name": "LT", "username": f"crawl{uid % 1000}", "language_code": "ru"}
    return """(() => { const noop = () => {}; const bb = {show: noop, hide: noop, onClick: noop, offClick: noop, isVisible: false};
  window.Telegram = {WebApp: {initData: %s, initDataUnsafe: {user: %s}, platform: "tdesktop", version: "8.0",
    ready: noop, expand: noop, close: noop, onEvent: noop, offEvent: noop, setHeaderColor: noop, setBackgroundColor: noop,
    requestFullscreen: noop, exitFullscreen: noop, isFullscreen: false, disableVerticalSwipes: noop,
    isVersionAtLeast: () => true, showConfirm: (t, cb) => cb && cb(false), openLink: noop, openTelegramLink: noop,
    openInvoice: noop, BackButton: bb, HapticFeedback: {impactOccurred: noop, notificationOccurred: noop, selectionChanged: noop}}};
})();""" % (json.dumps(data), json.dumps(user))


def boot(b, W, H):
    mob = W < 600
    ctx = b.new_context(viewport={"width": W, "height": H}, locale="ru-RU", is_mobile=mob, has_touch=mob)
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    if LIVE:
        # пустой скрипт вместо SDK Telegram: заглушка tg_stub остаётся, а загрузчик (bootpage.py) не ждёт 4 повтора
        pg.route("**/telegram.org/**", lambda r: r.fulfill(status=200, content_type="application/javascript", body="/* tg stub */"))
        uid = int(os.environ.get("CRAWL_UID", "555000001")) + (1 if mob else 0)
        ctx.add_init_script(tg_stub(uid))

        def on_resp(r):
            if "/api/" in r.url and r.status >= 400:
                try:
                    body = r.text()[:120]
                except Exception:
                    body = ""
                API_ERRS.append({"url": r.url.split("/api/", 1)[1][:60], "status": r.status, "body": body})
        pg.on("response", on_resp)
        pg.goto(SRC)
    else:
        pg.route("**/telegram.org/**", lambda r: r.abort())
        pg.route("**/api/**", lambda r: r.fulfill(status=503, body="{}"))
        pg.goto("file://" + SRC)
    pg.wait_for_timeout(12000)
    for step in (lambda: pg.click("text=Готово", timeout=8000),
                 lambda: pg.evaluate("document.querySelector('.clsbtn[data-cls]:not([disabled])').click()"),
                 lambda: pg.get_by_role("button", name="Пропустить").first.click(timeout=5000)):
        try:                                     # у вернувшегося игрока (с сохранением на сервере) этих экранов нет
            step()
        except Exception:
            pass
        pg.wait_for_timeout(1000)
    return ctx, pg, errs


def close_all(pg):
    for _ in range(3):
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(150)
    for sel in (".sheet .close", ".modal .close", "[data-close]", "button.x", ".xbtn"):
        try:
            loc = pg.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=800)
        except Exception:
            pass


with sync_playwright() as pw:
    px = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    b = pw.chromium.launch(proxy={"server": px} if LIVE and px else None)   # в облачной среде сеть только через прокси
    report = {}
    for W, H in SIZES:
        ctx, pg, errs = boot(b, W, H)
        res = {"tabs": {}, "errors": None}
        tabs = [t for t in pg.evaluate("() => [...document.querySelectorAll('nav button, .tabbar button, #nav button')].filter(e => e.offsetParent).map(e => e.innerText.trim()).filter(Boolean)")]
        for t in tabs:
            n0, a0 = len(errs), len(API_ERRS)
            try:
                pg.get_by_role("button", name=t, exact=True).first.click(timeout=3000)
            except Exception as e:
                res["tabs"][t] = {"fail": str(e)[:80]}
                continue
            pg.wait_for_timeout(700)
            pg.screenshot(path=f"crawl_{W}_{t}.png")
            entry = {"overflow": pg.evaluate(OVERFLOW), "clicked": 0, "stuck": [], "click_errors": {}}
            names = pg.evaluate(VISIBLE_BTNS)
            seen = set()
            for nm in names:
                if nm in seen or nm in tabs or any(k in nm for k in SKIP):
                    continue
                seen.add(nm)
                m = len(errs)
                ok = False
                for loc in (pg.get_by_role("button", name=nm, exact=True), pg.get_by_text(nm, exact=True)):
                    try:
                        loc.first.click(timeout=1200)
                        ok = True
                        break
                    except Exception:
                        pass
                if not ok:
                    entry["stuck"].append(nm)
                    continue
                entry["clicked"] += 1
                pg.wait_for_timeout(350)
                ov = pg.evaluate(OVERFLOW)
                if ov:
                    entry.setdefault("overflow_after", {})[nm] = ov
                if len(errs) > m:
                    entry["click_errors"][nm] = errs[m:]
                close_all(pg)
                try:                                        # вернуться на ту же вкладку
                    pg.get_by_role("button", name=t, exact=True).first.click(timeout=1500)
                    pg.wait_for_timeout(250)
                except Exception:
                    pass
            entry["new_errors"] = errs[n0:]
            if LIVE:
                entry["api_errors"] = API_ERRS[a0:]
            res["tabs"][t] = entry
        res["errors"] = errs
        if LIVE:
            res["api_errors_total"] = len(API_ERRS)
        report[f"{W}x{H}"] = res
        ctx.close()
    b.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))
