"""Игра «по-настоящему» на staging: новый игрок в браузере идёт в локацию и воюет в режиме АВТО, а скрипт
снимает, что засчитал сервер — опыт, уровень, лут (kres), убийства мобов (mdie), ошибки JS и API, потом
перезагружает страницу и проверяет, что прогресс сохранился на сервере, и забирает награды квестов.

Только staging, никогда не боевой (тот же tg_stub, что у tools/ui_crawl.py):
  CRAWL_BOT_TOKEN=<BOT_TOKEN staging> python3 tools/play_probe.py https://<staging-домен>/ scrapfields 6 > play.json
Аргументы: адрес, локация (по умолчанию scrapfields), минуты боя (по умолчанию 5), CRAWL_UID — id игрока.
АВТО включается из скрипта (autoAllowed → true, setAuto) — в игре это кнопка VIP, и она только на клиенте: всё,
что засчитывает сервер, проверяется как у обычного игрока (игрок не админ, бюджет урона и проверки мобов включены).
"""
import collections
import json
import os
import sys
import time

sys.argv = [sys.argv[0]] + sys.argv[1:]
URL = sys.argv[1]
LOC = sys.argv[2] if len(sys.argv) > 2 else "scrapfields"
MIN = float(sys.argv[3]) if len(sys.argv) > 3 else 5
if "railway.app" in URL and "staging" not in URL:
    sys.exit("Только staging (в адресе нет «staging»)")

_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_crawl.py"), encoding="utf-8").read()
_argv, sys.argv = sys.argv, [sys.argv[0], URL]
exec(_src.split("with sync_playwright() as pw:")[0])        # boot, tg_stub, API_ERRS, LIVE
sys.argv = _argv

SNAP = """() => ({lvl: S.level, exp: Math.round(S.exp || 0), scrap: S.scrap, cores: S.cores, kills: S.kills,
  inv: (S.inv || []).length, hp: Math.round(S.hp), loc: locKey})"""


def main():
    uid = int(os.environ.get("CRAWL_UID", "555000101"))
    os.environ["CRAWL_UID"] = str(uid)
    ws_in = collections.Counter()
    drops, errs_ws = [], []

    def on_ws(ws):
        def frame(payload):
            try:
                for line in (payload if isinstance(payload, str) else payload.decode()).split("\n"):
                    if not line.strip():
                        continue
                    d = json.loads(line)
                    t = d.get("t")
                    ws_in[t] += 1
                    if t == "kres" and d.get("drops"):
                        drops.extend(x.get("id") or x.get("type") or str(x)[:30] if isinstance(x, dict) else str(x)[:30] for x in d["drops"])
                    if t in ("err", "error", "loc_fix", "pos_fix"):
                        errs_ws.append(d)
            except Exception:
                pass
        ws.on("framereceived", frame)

    out = {"loc": LOC, "minutes": MIN, "uid": uid}
    px = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    with sync_playwright() as pw:
        b = pw.chromium.launch(proxy={"server": px} if px else None)
        ctx, pg, errs = boot(b, 1920, 1080)
        pg.on("websocket", on_ws)
        pg.reload()                                   # чтобы перехватить WebSocket с самого начала
        pg.wait_for_timeout(9000)
        out["start"] = pg.evaluate(SNAP)
        pg.evaluate(f"travel({json.dumps(LOC)})")
        pg.wait_for_timeout(3000)
        pg.evaluate("autoAllowed = () => true; setAuto(true)")
        samples, t0 = [], time.time()
        while time.time() - t0 < MIN * 60:
            pg.wait_for_timeout(30000)
            s = pg.evaluate(SNAP)
            s["t"] = int(time.time() - t0)
            samples.append(s)
            if not pg.evaluate("auto"):
                pg.evaluate("autoAllowed = () => true; setAuto(true)")   # после смерти/возрождения АВТО могло выключиться
        out["samples"] = samples
        pg.evaluate("setAuto(false)")
        pg.evaluate("travel('lobby')")
        pg.wait_for_timeout(4000)
        out["end"] = pg.evaluate(SNAP)
        # награды квестов: открыть «Квесты» и нажать всё, что можно забрать
        claims = 0
        try:
            pg.get_by_role("button", name="Квесты", exact=True).first.click(timeout=3000)
            pg.wait_for_timeout(1200)
            for _ in range(10):
                btn = pg.get_by_role("button", name="Забрать")
                if not btn.count():
                    break
                btn.first.click(timeout=2000)
                claims += 1
                pg.wait_for_timeout(1200)
        except Exception as e:
            out["claim_note"] = str(e)[:120]
        out["quest_claims"] = claims
        out["after_claims"] = pg.evaluate(SNAP)
        pg.wait_for_timeout(5000)                     # сохранение уходит раз в несколько секунд
        pg.reload()
        pg.wait_for_timeout(12000)
        out["after_reload"] = pg.evaluate(SNAP)
        out["ws_in"] = dict(ws_in.most_common(25))
        out["drops"] = collections.Counter(drops).most_common(20)
        out["ws_fixes"] = errs_ws[:10]
        out["js_errors"] = errs
        out["api_errors"] = API_ERRS
        ctx.close()
        b.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))


main()
