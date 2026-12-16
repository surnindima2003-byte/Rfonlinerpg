"""Наложения в интерфейсе: какие кнопки, подписи и панели частично закрыты другими элементами.

Для каждого размера экрана проходит состояния игры (обучение, ангар, бой с целью, меню, чат, нижние вкладки, окна NPC)
и для каждого видимого элемента с текстом или кнопки проверяет сеткой точек, кто сверху (elementFromPoint).
Если часть элемента (5–95%) закрыта другим элементом интерфейса — это наложение. Полностью закрытое окном
(подложка на весь экран) не считается: так окно и задумано. Снимки — ov_<ширина>_<состояние>.png в текущей папке.

  python3 tools/ui_overlap.py game.html 1920x1080 1366x768 390x844 360x640 > overlap.json

Локальная копия game.html, /api/** отвечает 503 — на сервер ничего не пишется. Нужен Playwright с Chromium
(в облачной среде: UO_CHROME=/usr/bin/google-chrome).
Шрифты игры (Russo One, Rubik) берутся с Google Fonts; если он недоступен, укажите папку с файлами woff2 из npm
@fontsource/russo-one и @fontsource/rubik: UO_FONTS=<папка> — иначе ширина надписей будет по запасному шрифту.
"""
import base64
import glob
import json
import os
import sys
from playwright.sync_api import sync_playwright

SRC = os.path.abspath(sys.argv[1])
SIZES = [tuple(int(v) for v in a.split("x")) for a in sys.argv[2:]] or [(1920, 1080)]
SHOTS = os.environ.get("UO_SHOTS", "1") != "0"

FIND = r"""() => {
  const W = innerWidth, H = innerHeight, out = [];
  const vis = e => { for(let p = e; p && p !== document.body; p = p.parentElement){ const s = getComputedStyle(p);
    if(s.display === 'none' || s.visibility === 'hidden' || +s.opacity < 0.05 || p.hidden) return false; } return true; };
  const nm = e => (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '') || e.tagName;
  const label = e => ((e.innerText || e.getAttribute('aria-label') || e.title || '').trim().split('\n')[0] || '').slice(0, 30);
  // кандидаты: кнопки, поля, и элементы с собственным текстом
  const cand = [];
  for(const e of document.querySelectorAll('body *')){
    if(['CANVAS', 'svg', 'path', 'SCRIPT', 'STYLE', 'BR', 'g', 'line', 'circle', 'rect', 'polyline', 'polygon', 'use'].includes(e.tagName)) continue;
    const r = e.getBoundingClientRect(); if(r.width < 8 || r.height < 8 || r.right < 0 || r.bottom < 0 || r.left > W || r.top > H) continue;
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim().length > 1);
    const inter = e.matches('button, input, select, textarea, a[href], [role=button]');
    if(!own && !inter) continue;
    if(inter === false && e.closest('button, [role=button]')) continue;     // текст внутри кнопки — проверяем саму кнопку
    if(!vis(e)) continue;
    cand.push(e);
  }
  for(const e of cand){
    const r = e.getBoundingClientRect();
    // видимая часть внутри прокручиваемых предков
    let x0 = Math.max(0, r.left), y0 = Math.max(0, r.top), x1 = Math.min(W, r.right), y1 = Math.min(H, r.bottom);
    for(let p = e.parentElement; p && p !== document.body; p = p.parentElement){ const s = getComputedStyle(p);
      if(/(auto|scroll|hidden)/.test(s.overflowX + s.overflowY)){ const q = p.getBoundingClientRect(); x0 = Math.max(x0, q.left); y0 = Math.max(y0, q.top); x1 = Math.min(x1, q.right); y1 = Math.min(y1, q.bottom); } }
    if(x1 - x0 < 6 || y1 - y0 < 6) continue;
    const N = 5, by = {}; let tot = 0, cov = 0, full = 0;
    for(let i = 0; i < N; i++) for(let j = 0; j < N; j++){
      const px = x0 + (i + .5)*(x1 - x0)/N, py = y0 + (j + .5)*(y1 - y0)/N; tot++;
      const t = document.elementFromPoint(px, py); if(!t) continue;
      if(t === e || e.contains(t) || t.contains(e)) continue;
      // сверху — что-то другое
      const tr = t.getBoundingClientRect();
      if(tr.width*tr.height > W*H*0.6){ full++; continue; }                   // подложка окна на весь экран
      if(t.tagName === 'CANVAS' && tr.width*tr.height > W*H*0.3){ continue; }  // поле боя под интерфейсом
      cov++; const k = nm(t); by[k] = (by[k] || 0) + 1;
    }
    if(full === tot) continue;
    const f = cov/tot;
    if(f >= 0.05 && cov + full < tot){
      const top = Object.entries(by).sort((a, b) => b[1] - a[1])[0];
      out.push({el:nm(e), text:label(e), by:top[0], frac:Math.round(f*100), rect:[r.left, r.top, r.width, r.height].map(Math.round)});
    }
  }
  // обрезанный текст без многоточия: сам текст (а не значок ::after или тень) выходит за видимую часть элемента
  const cut = [];
  for(const e of cand){ const s = getComputedStyle(e);
    if(s.textOverflow === 'ellipsis' || /(auto|scroll)/.test(s.overflowX + s.overflowY)) continue;
    let clip = null;
    for(let q = e; q && q !== document.body; q = q.parentElement){ const qs = getComputedStyle(q); if(/hidden|clip/.test(qs.overflowX + qs.overflowY)){ clip = q.getBoundingClientRect(); break; } }
    if(!clip) continue;
    const rg = document.createRange(); rg.selectNodeContents(e); const tr = rg.getBoundingClientRect();
    if(!tr.width) continue;
    const over = Math.max(0, clip.left - tr.left) + Math.max(0, tr.right - clip.right);
    if(over > 2) cut.push({el:nm(e), text:label(e), w:Math.round(clip.width), need:Math.round(tr.width)}); }
  return {over:out, cut};
}"""


def font_css():
    """@font-face с файлами из UO_FONTS (data:-адреса: странице с file:// чужие файлы шрифтов не отдаются)."""
    d = os.environ.get("UO_FONTS")
    if not d:
        return None
    css = []
    for fam, slug, weights in (("Russo One", "russo-one", (400,)), ("Rubik", "rubik", (400, 500, 700))):
        for w in weights:
            for sub, rng in (("cyrillic", "U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116"), ("latin", "U+0000-00FF,U+2000-206F,U+20AC,U+2122")):
                f = glob.glob(os.path.join(d, "**", f"{slug}-{sub}-{w}-normal.woff2"), recursive=True)
                if f:
                    b64 = base64.b64encode(open(f[0], "rb").read()).decode()
                    css.append(f"@font-face{{font-family:'{fam}';font-weight:{w};font-display:block;src:url(data:font/woff2;base64,{b64}) format('woff2');unicode-range:{rng}}}")
    return "\n".join(css)


FONT_CSS = font_css()


def boot(b, W, H, skip_tutorial=True):
    mob = W < 700
    ctx = b.new_context(viewport={"width": W, "height": H}, locale="ru-RU", is_mobile=mob, has_touch=mob)
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    pg.route("**/telegram.org/**", lambda r: r.abort())
    if FONT_CSS:
        pg.route("**/fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=FONT_CSS))
    else:
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
    pg.route("**/api/**", lambda r: r.fulfill(status=503, body="{}"))
    pg.goto("file://" + SRC)
    pg.wait_for_timeout(11000)
    try:
        pg.click("text=Готово", timeout=8000)
    except Exception:
        pass
    pg.wait_for_timeout(600)
    pg.evaluate("document.querySelector('.clsbtn[data-cls]:not([disabled])') && document.querySelector('.clsbtn[data-cls]:not([disabled])').click()")
    pg.wait_for_timeout(1500)
    if skip_tutorial:
        try:
            pg.get_by_role("button", name="Пропустить").first.click(timeout=4000)
        except Exception:
            pass
        pg.wait_for_timeout(2600)                # тост «Обучение пропущено» успевает уйти
    return ctx, pg, errs


def esc(pg):
    for _ in range(3):
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(120)
    pg.evaluate("typeof closeSheet === 'function' && closeSheet()")
    pg.wait_for_timeout(200)


def nav(pg, name):
    pg.evaluate("""n => { const b = [...document.querySelectorAll('nav.nav button')].find(e => e.innerText.trim() === n); b && b.click(); }""", name)
    pg.wait_for_timeout(700)


def states(pg, mob):
    yield "lobby", lambda: None
    yield "menu", lambda: pg.evaluate("document.getElementById('gmToggle') && document.getElementById('gmToggle').click()")
    yield "chat", lambda: (esc(pg), pg.evaluate("document.getElementById('chatBar').click()"))
    for k in ("trader", "storage", "craft"):
        yield "npc_" + k, (lambda k=k: (esc(pg), pg.evaluate(f"UI.{k}()")))
    yield "bag", lambda: (esc(pg), pg.evaluate("typeof UI !== 'undefined' && UI.bag ? UI.bag() : (document.getElementById('bagBtn') && document.getElementById('bagBtn').click())"))
    yield "world", lambda: (esc(pg), pg.evaluate("travel('scrapfields')"), pg.wait_for_timeout(2500))
    yield "world_target", lambda: (pg.evaluate("""(() => { const m = (typeof mobs !== 'undefined' ? mobs : []).filter(m => !m.dead).sort((a, b) => Math.hypot(a.x - p.x, a.y - p.y) - Math.hypot(b.x - p.x, b.y - p.y))[0];
        if(m){ p.target = m; if(typeof selectTarget === 'function') selectTarget(m); } })()"""), pg.wait_for_timeout(600))
    SUB = {"Персонаж": ("Улучшения", "Навыки", "Дрон"), "Квесты": ("Специальный", "Ежедневные"), "Профиль": ("Друзья", "История", "Язык", "Настройки")}
    for t in ("Персонаж", "Карта", "Квесты", "Гильдия", "Профиль"):
        yield "tab_" + t, (lambda t=t: (esc(pg), nav(pg, t)))
        for sub in SUB.get(t, ()):
            yield f"tab_{t}_{sub}", (lambda sub=sub: pg.evaluate("""n => { const b = [...document.querySelectorAll('main:not([hidden]) button, main:not([hidden]) [role=tab]')].find(e => e.innerText.trim() === n); if(!b) throw new Error('нет кнопки ' + n); b.click(); }""", sub))
    yield "back_game", lambda: (esc(pg), nav(pg, "Игра"))
    # окна из меню
    items = pg.evaluate("""() => [...document.querySelectorAll('#gmList button')].map(b => b.innerText.trim()).filter(t => t && !/экран/i.test(t))""")
    for it in items:
        yield "menu_" + it, (lambda it=it: (esc(pg), pg.evaluate("document.getElementById('gmToggle').click()"), pg.wait_for_timeout(300),
                                            pg.evaluate("""t => { const b = [...document.querySelectorAll('#gmList button')].find(e => e.innerText.trim() === t); b && b.click(); }""", it)))


with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=os.environ.get("UO_CHROME") or None, args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
    report = {}
    for W, H in SIZES:
        res = {}
        # обучение: первые шаги без пропуска
        ctx, pg, errs = boot(b, W, H, skip_tutorial=False)
        r = pg.evaluate(FIND)
        res["tutorial"] = r
        if SHOTS:
            pg.screenshot(path=f"ov_{W}_tutorial.png")
        ctx.close()
        ctx, pg, errs = boot(b, W, H)
        for name, act in states(pg, W < 700):
            try:
                act()
            except Exception as e:
                res[name] = {"fail": str(e)[:120]}
                continue
            pg.wait_for_timeout(700)
            res[name] = pg.evaluate(FIND)
            if SHOTS:
                pg.screenshot(path=f"ov_{W}_{name}.png")
        res["errors"] = errs
        report[f"{W}x{H}"] = res
        ctx.close()
    b.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))
