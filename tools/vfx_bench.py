"""Нагрузочный замер картинки в браузере: N виртуальных пилотов рядом с роботом, их умения, гибели и возрождения,
бой своего робота с мобами (искры, гибель мобов). Сервер не нужен: локальная копия game.html, /api/** → 503.

  python3 tools/vfx_bench.py game.html 25 50 100 > vfx.json
  VB_GQ=0,2,3 VB_SIZE=1920x1080 VB_SEC=8 python3 tools/vfx_bench.py game.html 50

Виртуальные пилоты — записи в NET.others с положениями «как от сервера» (netSample раз в 110 мс): ходят по кругам
вокруг робота, каждые ~1,5 с применяют умение (кольцо, разрез или луч и число урона — как пакет sfx от сервера),
раз в ~12 с гибнут и через 3 с возрождаются. Свой робот бьёт ближайших мобов (критов — каждый пятый), мобы
гибнут и возрождаются. Меряется: средний FPS, 1% Low, кадр p50/p95/p99, частиц (среднее/максимум), вызовов
рисования за кадр (fill/stroke/drawImage/fillRect/fillText…), память JS. В headless Chromium рисует процессор
(без видеокарты): цифры — нижняя оценка для слабого ПК. Работает и со старым game.html (без настроек качества).
"""
import json
import os
import sys
from playwright.sync_api import sync_playwright

SRC = os.path.abspath(sys.argv[1])
COUNTS = [int(a) for a in sys.argv[2:]] or [25, 50, 100]
GQS = [int(v) for v in os.environ.get("VB_GQ", "2").split(",")]
W, H = (int(v) for v in os.environ.get("VB_SIZE", "1920x1080").split("x"))
SEC = float(os.environ.get("VB_SEC", "8"))
# VB_GEAR=1 — пилоты в крыльях, плащах и с дронами (у каждого свои, как в живом бою)
EXE = os.environ.get("VB_CHROME") or None

SETUP = """(n) => {
  const CL = Object.keys(CLASSES), cx = p.x, cy = p.y, R = 260;
  NET.others.clear();
  window.__vb = {n, t0:performance.now(), bots:[]};
  for(let i = 0; i < n; i++){
    const id = 900000 + i, cls = CL[i % CL.length], o = {id, nick:"Bot" + i, cls, fac:["aegis", "core", "vex"][i % 3], lvl:30, eq:{weapon:2, armor:2, head:1},
      hp:900, mhp:1000, cp:500, mcp:500, x:cx, y:cy, aim:0, moving:true};
    if(window.__vbGear){ const WI = Object.keys(WINGS), CI = Object.keys(CLOAKS), DI = Object.keys(DRONES);   // экипировка как у живых игроков
      o.wg = WI[i % WI.length]; o.ck = i % 2 ? CI[(i*3) % CI.length] : ""; o.dr = i % 3 === 0 ? DI[i % DI.length] : ""; }
    o.rx = o.x; o.ry = o.y; NET.others.set(id, o);
    __vb.bots.push({o, r:60 + (i*37) % R, a:i*2.399, w:(0.25 + (i % 5)*0.08)*(i % 2 ? 1 : -1), deadAt:4 + (i*0.37) % 12, cast:(i*0.13) % 1.5});
  }
  // «сеть»: положения раз в 110 мс, как пакеты pd от сервера
  __vb.net = setInterval(() => {
    const t = (performance.now() - __vb.t0)/1000;
    for(const b of __vb.bots){ const a = b.a + t*b.w; b.o.x = Math.round(cx + Math.cos(a)*b.r); b.o.y = Math.round(cy + Math.sin(a)*b.r*0.7);
      b.o.aim = +(a + Math.PI/2*Math.sign(b.w)).toFixed(2);
      const ph = (t + b.deadAt) % 15; b.o.dead = ph > 12; b.o.hp = ph > 9 ? 200 : 900;
      if(typeof netSample === "function") netSample(b.o); }
  }, 110);
  // умения виртуальных пилотов: тот же пакет, что присылает сервер (skillfx), сразу без задержки
  __vb.fx = setInterval(() => {
    if(typeof sfxApply !== "function") return;
    for(const b of __vb.bots){ if(b.o.dead || Math.random() > 0.1) continue;
      const o = b.o, C = CLASSES[o.cls] || {}, c = C.color || "#5FD4E8", k = Math.random();
      const d = {t:"sfx", from:o.id, loc:locKey, s:(C.skills && C.skills[0] && C.skills[0].id) || ""};
      if(k < 0.4) d.f = [["r", o.rx, o.ry, 110, 0.45, c]];
      else if(k < 0.7) d.f = [["s", o.rx + 20, o.ry, 0.3, 0.2, c]];
      else d.b = [[o.rx, o.ry - 20, o.rx + 140, o.ry - 30, 0.12, 0, c]];
      d.x = [[o.rx + 30, o.ry - 30, String(-(100 + (Math.random()*900|0))), "#ffffff"]];
      try{ sfxApply(d, 0); }catch(e){}
    }
  }, 150);
  // свой робот бьёт ближайших мобов: искры, криты, гибель и возрождение (мобы рядом, чтобы бой был в кадре)
  const mobs = enemies.filter(e => !e.dead).slice(0, 12);
  mobs.forEach((e, i) => { const a = i/mobs.length*Math.PI*2; e.x = e.hx = e.tx = cx + Math.cos(a)*140; e.y = e.hy = e.ty = cy + Math.sin(a)*90; e.wanderT = 999; e.cd = 999; e.chase = false; });
  __vb.hit = setInterval(() => {
    let i = 0;
    for(const e of mobs){ if(e.dead){ if(Math.random() < 0.05){ e.dead = false; e.hp = e.max; } continue; }
      if(Math.random() < 0.35){ i++; if(e.hp > e.max*0.2) hitEnemy(e, e.max*0.12, i % 5 ? "melee" : "crit"); else { e.hp = 1; hitEnemy(e, 10, "melee"); } } }
  }, 120);
  window.NET_GOD = true;
}"""

FRAMES = """ms => new Promise(res => { const d = [], parts = []; let prev = 0; const t0 = performance.now();
  function f(t){ if(prev) d.push(t - prev); prev = t; if(typeof FXP !== "undefined") parts.push(FXP.count());
    if(t - t0 < ms) requestAnimationFrame(f); else res({d, parts, heap: performance.memory ? performance.memory.usedJSHeapSize : 0}); }
  requestAnimationFrame(f); })"""

# вызовы рисования за кадр: обёртки на методах 2D-холста на ~1 с (сами обёртки тоже стоят времени — отдельный замер)
CALLS = """ms => new Promise(res => {
  const P = CanvasRenderingContext2D.prototype, names = ["fill", "stroke", "fillRect", "strokeRect", "drawImage", "fillText", "strokeText", "putImageData"], orig = {};
  let n = 0, frames = 0; for(const k of names){ orig[k] = P[k]; P[k] = function(){ n++; return orig[k].apply(this, arguments); }; }
  const t0 = performance.now(); function f(t){ frames++; if(t - t0 < ms) requestAnimationFrame(f); else { for(const k of names) P[k] = orig[k]; res(Math.round(n/Math.max(1, frames))); } }
  requestAnimationFrame(f); })"""


# время своих слоёв эффектов за кадр (только новый клиент): VB_PROF=1
PROF = """ms => new Promise(res => {
  if(typeof FX2 === "undefined") return res(null);
  const acc = {}, wrap = (o, k, name) => { const f = o[k]; o[k] = function(){ const t = performance.now(); try{ return f.apply(this, arguments); } finally { acc[name] = (acc[name] || 0) + performance.now() - t; } }; return () => o[k] = f; };
  const un = [wrap(FX2, "under", "under"), wrap(FX2, "over", "over"), wrap(FX2, "texts", "texts"), wrap(FX2, "screen", "screen"), wrap(window, "drawOthers", "drawOthers"), wrap(window, "draw", "draw"), wrap(window, "update", "update"),
    ...["drawMech", "drawNameStack", "drawEmblem", "drawUnitBars", "drawOtherDrone", "drawAuraRings", "netInterp", "walkTrack", "drawEnemy"].filter(n => typeof window[n] === "function").map(n => wrap(window, n, n))];
  let frames = 0; const t0 = performance.now(); function f(t){ frames++; if(t - t0 < ms) requestAnimationFrame(f); else { un.forEach(u => u()); const o = {}; for(const k in acc) o[k] = +(acc[k]/frames).toFixed(2); res(o); } }
  requestAnimationFrame(f); })"""


def stats(r):
    d = r["d"]
    if not d:
        return {}
    s = sorted(d)
    q = lambda x: round(s[min(len(s) - 1, int(len(s) * x))], 1)
    worst = s[-max(1, len(s) // 100):]
    pa = r["parts"] or [0]
    return {"fps": round(1000 * len(d) / sum(d), 1), "low1": round(1000 / (sum(worst) / len(worst)), 1),
            "p50": q(.5), "p95": q(.95), "p99": q(.99), "frames": len(d),
            "parts_avg": round(sum(pa) / len(pa)), "parts_max": max(pa), "heap_mb": round(r["heap"] / 1048576, 1)}


def boot(br, gqv):
    ctx = br.new_context(viewport={"width": W, "height": H}, locale="ru-RU")
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    pg.route("**/api/**", lambda r: r.fulfill(status=503, body="{}"))
    pg.route("**/telegram.org/**", lambda r: r.abort())
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.goto("file://" + SRC)
    pg.wait_for_timeout(11000)
    pg.click("text=Готово", timeout=8000)
    pg.wait_for_timeout(500)
    pg.evaluate("document.querySelector('.clsbtn[data-cls]:not([disabled])').click()")
    pg.wait_for_timeout(900)
    try:
        pg.get_by_role("button", name="Пропустить").first.click(timeout=4000)
    except Exception:
        pass
    pg.wait_for_timeout(800)
    for _ in range(3):
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(100)
    # качество: в новом клиенте — S.settings.gq, в старом — только lowfx (0 → включена «Оптимизация»)
    pg.evaluate("""q => { S.settings.gq = q; S.settings.lowfx = q === 0; if(typeof applyGfx === "function") applyGfx(); if(typeof resize === "function") resize();
      S.level = 40; travel('scrapfields'); }""", gqv)
    pg.wait_for_timeout(1500)
    for _ in range(3):
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(100)
    pg.evaluate("p.x = Math.min(W - 500, Math.max(500, p.x + 420)); p.y = Math.min(H - 400, Math.max(400, p.y - 260)); CAM.loc = null;")
    pg.wait_for_timeout(400)
    return ctx, pg, errs


with sync_playwright() as pw:
    br = pw.chromium.launch(executable_path=EXE) if EXE else pw.chromium.launch()
    out = {}
    for gqv in GQS:
        for n in COUNTS:
            ctx, pg, errs = boot(br, gqv)
            pg.evaluate("g => { window.__vbGear = g; }", int(os.environ.get("VB_GEAR", "0")))
            pg.evaluate(SETUP, n)
            pg.wait_for_timeout(1500)                                    # пилоты разошлись, эффекты набрались
            r = stats(pg.evaluate(FRAMES, int(SEC * 1000)))
            r["calls_per_frame"] = pg.evaluate(CALLS, 1000)
            if os.environ.get("VB_PROF"):
                r["prof_ms"] = pg.evaluate(PROF, 3000)
            r["dpr"] = pg.evaluate("dpr")
            # HD-роботы: сколько раз за 2 с рисовался запасной прежний спрайт (кадр ещё не построен) и сколько кадров построено
            r["hd_fallback_per_s"] = pg.evaluate("""() => new Promise(res => { if(typeof drawMechPx !== "function") return res(null);
              const f = drawMechPx; let n = 0; const b0 = HD.built; drawMechPx = function(){ n++; return f.apply(this, arguments); };
              setTimeout(() => { drawMechPx = f; res({fallback:n/2, built:(HD.built - b0)/2, cacheMB:Math.round(HD.bytes/1e6)}); }, 2000); })""")
            # сколько спрайтов роботов строится заново в секунду (кэш не вмещает всех пилотов — дорогая перестройка)
            r["sprite_builds_per_s"] = pg.evaluate("""() => new Promise(res => { if(typeof buildSprite !== "function") return res(null);
              const f = buildSprite; let n = 0; buildSprite = function(){ n++; return f.apply(this, arguments); };
              setTimeout(() => { buildSprite = f; res(n/2); }, 2000); })""")
            r["drawn_pilots"] = pg.evaluate("typeof DBG !== 'undefined' ? DBG.mechs : null")
            if os.environ.get("VB_SHOT"):                                   # снимок сцены: VB_SHOT=папка
                pg.screenshot(path=os.path.join(os.environ["VB_SHOT"], f"vfx_q{gqv}_n{n}.png"))
            r["errors"] = errs[:5]
            out[f"q{gqv}/n{n}"] = r
            ctx.close()
    br.close()
    print(json.dumps({"size": f"{W}x{H}", "sec": SEC, "runs": out}, ensure_ascii=False, indent=1))
