"""Замер кадров и движения на ПК: FPS стоя и при ходьбе, длинные кадры, скорость робота при разной частоте кадров.

Локальная копия game.html, /api/** отвечает 503, telegram.org отключён — на сервер ничего не пишется.
Нужен Playwright с Chromium.

  python3 tools/fps_probe.py game.html 1920x1080 1280x720 3840x2160 > fps.json

По каждому размеру:
  idle / walk      — FPS, кадр p50/p95/p99 (мс), кадров дольше 50 мс, стоя и при ходьбе (W, затем D);
  speed            — пройдено пикселей мира за секунду ходьбы без замедления и с замедлением процессора ×4 и ×8
                     (CDP Emulation.setCPUThrottlingRate): у честного движения скорость не зависит от FPS,
                     пока кадр короче 50 мс (dt в loop() ограничен 0,05 с — дальше игра честно «замедляется»);
  errors           — ошибки JS за прогон.
В headless Chromium рисует процессор (без видеокарты), поэтому FPS здесь — нижняя оценка для слабого ПК.
"""
import json
import os
import sys
from playwright.sync_api import sync_playwright

SRC = os.path.abspath(sys.argv[1])
SIZES = [tuple(int(v) for v in a.split("x")) for a in sys.argv[2:]] or [(1920, 1080)]

FRAMES = """ms => new Promise(res => { const d = []; let prev = 0; const t0 = performance.now();
  function f(t){ if(prev) d.push(t - prev); prev = t; if(t - t0 < ms) requestAnimationFrame(f); else res(d); }
  requestAnimationFrame(f); })"""


def stats(d):
    if not d:
        return {}
    s = sorted(d)
    q = lambda x: round(s[min(len(s) - 1, int(len(s) * x))], 1)
    return {"fps": round(1000 * len(d) / sum(d), 1), "p50": q(.5), "p95": q(.95), "p99": q(.99),
            "long50": sum(1 for v in d if v > 50), "frames": len(d)}


def boot(b, W, H):
    ctx = b.new_context(viewport={"width": W, "height": H}, locale="ru-RU")
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    pg.route("**/api/**", lambda r: r.fulfill(status=503, body="{}"))
    pg.route("**/telegram.org/**", lambda r: r.abort())
    pg.goto("file://" + SRC)
    pg.wait_for_timeout(12000)
    pg.click("text=Готово", timeout=8000)
    pg.wait_for_timeout(600)
    pg.evaluate("document.querySelector('.clsbtn[data-cls]:not([disabled])').click()")
    pg.wait_for_timeout(1200)
    pg.get_by_role("button", name="Пропустить").first.click(timeout=5000)
    pg.wait_for_timeout(1500)
    for _ in range(3):
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(150)
    pg.mouse.click(W // 2, H // 2)                  # фокус на игру
    return ctx, pg, errs


def walk_speed(pg, key, sec=1.5):
    a = pg.evaluate("[p.x, p.y]")
    t0 = pg.evaluate("performance.now()")
    pg.keyboard.down(key)
    pg.wait_for_timeout(int(sec * 1000))
    pg.keyboard.up(key)
    t1 = pg.evaluate("performance.now()")
    b = pg.evaluate("[p.x, p.y]")
    dist = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    return round(dist / ((t1 - t0) / 1000), 1)


with sync_playwright() as pw:
    br = pw.chromium.launch()
    out = {}
    for W, H in SIZES:
        ctx, pg, errs = boot(br, W, H)
        r = {"idle": stats(pg.evaluate(FRAMES, 5000))}
        pg.keyboard.down("KeyW")
        walk = pg.evaluate(FRAMES, 2500)
        pg.keyboard.up("KeyW")
        pg.keyboard.down("KeyD")
        walk += pg.evaluate(FRAMES, 2500)
        pg.keyboard.up("KeyD")
        r["walk"] = stats(walk)
        cdp = ctx.new_cdp_session(pg)
        sp = {}
        for rate in (1, 4, 8):
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": rate})
            fr = stats(pg.evaluate(FRAMES, 1500))
            key = "KeyA" if rate % 2 else "KeyS"      # туда-обратно, чтобы не упереться в край карты
            sp[f"x{rate}"] = {"px_per_s": walk_speed(pg, key), "fps": fr.get("fps"), "p95": fr.get("p95")}
            pg.keyboard.down("KeyW" if key == "KeyS" else "KeyD")
            pg.wait_for_timeout(400)
            pg.keyboard.up("KeyW" if key == "KeyS" else "KeyD")
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
        r["speed"] = sp
        r["errors"] = errs
        out[f"{W}x{H}"] = r
        ctx.close()
    br.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
