"""Два игрока и админ в браузерах на staging: торговля через маркет от выдачи до повторной покупки.

Админ (id из ADMIN_IDS staging) выдаёт игроку A 2 медные сферы (учтённые сервером) и начисляет игроку B 5 GRAM
(начисление работает только в тестовой сети TON); A выставляет сферу за 1 GRAM, B покупает, затем пробует купить
тот же лот ещё раз. В отчёте — балансы GRAM и сфер до и после, ответы сервера, ошибки JS и API.
Только staging:
  CRAWL_BOT_TOKEN=<BOT_TOKEN staging> python3 tools/duo_probe.py https://<staging-домен>/ [id A] [id B] [id админа]
Ожидается: B −1 GRAM, A +0,95 (комиссия 5%), сфера A −1, B +1, повтор — «Лот уже продан или снят».
"""
import os, sys, json
URL = sys.argv[1]
if "railway.app" in URL and "staging" not in URL:
    sys.exit("Только staging (в адресе нет «staging»)")
UA, UB, UADM = (int(v) for v in (sys.argv[2:5] if len(sys.argv) >= 5 else ("555000301", "555000302", "555000999")))
sys.argv = [sys.argv[0], URL]
_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_crawl.py")
exec(open(_p, encoding="utf-8").read().split("with sync_playwright() as pw:")[0])
R = {}
def P(pg, js, *a): return pg.evaluate(js, *a)
def ws_log(pg, box):
    def on_ws(ws):
        def f(payload):
            try:
                for line in (payload if isinstance(payload,str) else payload.decode()).split("\n"):
                    if line.strip():
                        d=json.loads(line)
                        if d.get("t") in ("pinv","party","pjoin","pleave","chat","pdec","err","gram","mkt"): box.append(d)
            except Exception: pass
        ws.on("framereceived", f)
    pg.on("websocket", on_ws)
with sync_playwright() as pw:
    px = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    b = pw.chromium.launch(proxy={"server": px} if px else None)
    pages = {}
    for name, uid in (("A", UA), ("B", UB), ("ADM", UADM)):
        os.environ["CRAWL_UID"]=str(uid)
        ctx,pg,errs=boot(b,1280,720)
        box=[]; ws_log(pg, box); pg.reload(); pg.wait_for_timeout(10000)
        for _ in range(3): pg.keyboard.press("Escape"); pg.wait_for_timeout(150)
        pages[name]=(ctx,pg,errs,box,uid)
    A,B,ADM = pages["A"][1], pages["B"][1], pages["ADM"][1]
    R["admin_flag"] = P(ADM, "() => !!window.NET_ADMIN")
    # --- торговля: админ начисляет B 5 GRAM, A выставляет «wire» за 1 GRAM, B покупает
    R["grant"] = P(ADM, "t => NET.api('/api/admin/grant', {kind:'item', item:'sph_cu', amount:2, target:t})", str(UA))
    A.reload(); A.wait_for_timeout(12000)
    for _ in range(3): A.keyboard.press("Escape"); A.wait_for_timeout(150)
    R["credit"] = P(ADM, "t => NET.api('/api/gram/admin/credit', {target:t, amount:5})", str(UB))
    R["B_gram_before"] = P(B, "() => NET.api('/api/gram/state', {}).then(r => r && (r.balance ?? r.bal ?? JSON.stringify(r).slice(0,160)))")
    R["A_items_before"] = P(A, "() => NET.api('/api/items/state', {}).then(r => r.sph && r.sph.sph_cu)")
    R["create"] = P(A, "() => mkApi('create', {item:{id:'sph_cu', n:1, g:0, e:0}, price:1}).then(r => r, e => ({err:e.message}))")
    lots = P(B, "() => mkApi('list', {}).then(r => r.lots.map(l => ({id:l.id, item:l.item, price:l.price, seller:l.seller})))")
    R["lots"] = lots
    lot = next((l for l in lots if l["item"].get("id")=="sph_cu"), None)
    if lot:
        R["buy"] = P(B, "id => mkApi('buy', {id}).then(r => r, e => ({err:e.message}))", lot["id"])
        R["buy_again"] = P(B, "id => mkApi('buy', {id}).then(r => r, e => ({err:e.message}))", lot["id"])   # повтор покупки
    A.wait_for_timeout(2000)
    R["B_gram_after"] = P(B, "() => NET.api('/api/gram/state', {}).then(r => r && (r.balance ?? r.bal ?? JSON.stringify(r).slice(0,160)))")
    R["A_gram_after"] = P(A, "() => NET.api('/api/gram/state', {}).then(r => r && (r.balance ?? r.bal ?? JSON.stringify(r).slice(0,160)))")
    R["B_items_after"] = P(B, "() => NET.api('/api/items/state', {}).then(r => r.sph && r.sph.sph_cu)")
    R["A_sph_after"] = P(A, "() => NET.api('/api/items/state', {}).then(r => r.sph && r.sph.sph_cu)")
    R["errors"] = {n:(p[2]) for n,p in pages.items()}
    R["api_errors"] = API_ERRS
    R["ws"] = {n:[d.get("t") for d in p[3]] for n,p in pages.items()}
    for p in pages.values(): p[0].close()
    b.close()
print(json.dumps(R, ensure_ascii=False, indent=1))
