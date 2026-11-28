// Пределы прочности, CP и брони для PvP (pvpguard.HP_AB / DEF_AB) — настоящей формулой stat() из game.html.
//
// Запуск: node tools/stat_caps.js [путь к game.html] > caps.json
// Скрипт выполняет игровой код в node с заглушками браузера и для каждого уровня перебирает классы, лучшее
// снаряжение (золотое +15, обычное и уникальный сет), руны (по 3 одинаковых), лучшие дрона, артефакт, крылья,
// плащ, зелье прочности, пассивки «Живучесть» 10 и «Монолит» 10 (Глифоносец) и полный кодекс. Очки улучшений u — отдельно: на выходе
// для уровня L пара [a, b], где наибольшая прочность при u очках в «Прочность» не больше a + b·u
// (то же для брони и очков в «Броню»). Сервер знает уровень и купленные очки, а остальное берёт по максимуму.
// Самоцветы Кодекса в таблицы не входят: их сервер знает у каждого игрока сам. gemK — наибольший множитель плоского бонуса
// самоцветов к прочности и броне (класс, «Живучесть», руны, дрон, зелье…): pvpguard.GEM_K, прибавка = GEM_K × бонус игрока.
// После правок баланса в game.html перезапусти и перенеси числа в pvpguard.py (test_pvp_caps.py это проверяет).
const fs = require("fs"), vm = require("vm"), path = require("path");
const html = fs.readFileSync(process.argv[2] || path.join(__dirname, "..", "game.html"), "utf8");
const m = [...html.matchAll(/<script(?![^>]*src)[^>]*>([\s\S]*?)<\/script>/g)];
const code = m[0][1];
const handler = {
  get(t, k){ if(k === Symbol.toPrimitive) return () => 0; if(k === "then") return undefined; if(k === "length") return 0;
    if(k === Symbol.iterator) return function*(){}; if(k === "toString" || k === "valueOf") return () => "";
    if(!(k in t.__s)) t.__s[k] = mk(); return t.__s[k]; },
  set(t, k, v){ t.__s[k] = v; return true; },
  apply(){ return mk(); }, construct(){ return mk(); }, has(){ return true; }
};
function mk(){ const f = function(){}; f.__s = {}; return new Proxy(f, handler); }
const store = {};
const ctx = {
  console, Math, Date, JSON, Object, Array, String, Number, Boolean, Symbol, Map, Set, WeakMap, WeakSet, Promise, RegExp, Error, TypeError,
  parseInt, parseFloat, isFinite, isNaN, Intl, encodeURIComponent, decodeURIComponent, Proxy, Reflect, Uint8Array, Float32Array, Int32Array, ArrayBuffer, BigInt,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {}, requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
  queueMicrotask: () => {}, fetch: () => new Promise(() => {}), WebSocket: function(){ return mk(); }, Image: function(){ return mk(); }, Audio: function(){ return mk(); },
  AudioContext: function(){ return mk(); }, MutationObserver: function(){ return {observe(){}}; }, ResizeObserver: function(){ return {observe(){}}; },
  IntersectionObserver: function(){ return {observe(){}}; }, performance: {now: () => Date.now()}, navigator: mk(), location: {protocol:"https:", host:"x", search:"", hash:"", reload(){}, href:"https://x/"},
  localStorage: {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; }},
  sessionStorage: {getItem: () => null, setItem(){}, removeItem(){}}, document: mk(), Telegram: mk(), screen: mk(), devicePixelRatio: 1,
  innerWidth: 400, innerHeight: 800, addEventListener(){}, removeEventListener(){}, matchMedia: () => ({matches:false, addEventListener(){}}),
  getComputedStyle: () => mk(), CSS: mk(), Blob: function(){}, URL: mk(), btoa: s => s, atob: s => s, alert(){}, confirm: () => false, prompt: () => null,
  TextEncoder, TextDecoder, NodeFilter: mk(), Node: mk(), HTMLElement: function(){}, Event: function(){}, CustomEvent: function(){}, KeyboardEvent: function(){}, FormData: function(){}, Headers: function(){}, XMLHttpRequest: function(){ return mk(); }, BroadcastChannel: function(){ return mk(); }, Worker: function(){ return mk(); }, OffscreenCanvas: function(){ return mk(); }, crypto: {getRandomValues: a => a, randomUUID: () => "u"}, Path2D: function(){ return mk(); }, DOMParser: function(){ return mk(); },
};
ctx.document.createTreeWalker = () => ({nextNode: () => null, currentNode: null});
ctx.document.querySelectorAll = () => [];
ctx.window = ctx; ctx.self = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
try { vm.runInContext(code, ctx, {filename:"game.js"}); } catch(e){ console.error("LOAD ERROR:", e && e.stack ? e.stack.split("\n").slice(0, 4).join("\n") : e); }
const run = s => vm.runInContext(s, ctx);

const out = JSON.parse(run(`(() => {
  const now0 = Date.now();
  cxBonusCache = {atk:0, def:CODEX.reduce((a,c)=>a+(c.bon.def||0),0), hp:CODEX.reduce((a,c)=>a+(c.bon.hp||0),0), crit:0};
  const SLOTS = ["weapon","head","armor","module","core","legs"];
  const UMAX = 300;
  const hpAB = [], defAB = [];
  const GFULL = Object.fromEntries(GEM_IDS.map(id => [id, GEM_MAX])); S.gemCx = GFULL; const GB = gemBonus(); S.gemCx = {};
  let kh = 0, kd = 0;
  for(let L = 1; L <= LEVEL_CAP; L++){
    let a = 0, b = 0, da = 0, db = 0;
    for(const cls of Object.keys(CLASSES)){
      const opts = {};
      for(const sl of SLOTS){
        const cand = [...GEAR_IDS, ...UNIQ_IDS].filter(id => { const it = ITEMS[id]; return it.slot === sl && (it.lvl || 0) <= L && (!it.cls || it.cls === cls) && (!it.uniq || it.set === cls); });
        const pick = f => cand.slice().sort((x, y) => (gearStats(y, 3, 15)[f] || 0) - (gearStats(x, 3, 15)[f] || 0))[0];
        const top = Math.max(0, ...cand.filter(id => !ITEMS[id].uniq).map(id => ITEMS[id].tier || 0));
        opts[sl] = [...new Set([pick("hp"), pick("def"), cand.find(id => ITEMS[id].tier === top && !ITEMS[id].uniq), ...cand.filter(id => ITEMS[id].uniq)].filter(Boolean))];
      }
      let combos = [{}];
      for(const sl of SLOTS){ const next = []; for(const c of combos) for(const id of opts[sl]) next.push({...c, [sl]:id}); combos = next; }
      const runeSets = [["r_bastion","r_bastion","r_bastion","r_hp","r_hp","r_hp"], ["r_bastion","r_bastion","r_bastion","r_def","r_def","r_def"]];
      const acc = [["d_sol","a_heart","wg_phoenix","ck_aurora"], ["d_aegis","a_plate","wg_titan","ck_bastion"], ["d_aegis","a_heart","wg_titan","ck_aurora"]];
      for(const c of combos) for(const runes of runeSets) for(const [dr, ar, wg, ck] of acc){
        S.cls = cls; S.level = L; S.max_hp = 50 + 10*(L-1); S.attack = 6 + 2*(L-1); S.defense = 2 + (L-1);
        S.pas = {vital:PAS_MAX, monolith:PAS_MAX}; S.pots = {hp: now0 + 1e9};     // «Монолит» действует только у Глифоносца (pasLv проверяет класс)
        S.inv = [dr, ar, wg, ck].map(id => ({id, n:1})); S.store = [];
        S.eq = {}; SLOTS.forEach((sl, i) => { S.eq[sl] = {id:c[sl], n:1, g:3, e:15, r:[runes[i]]}; });
        S.drone = dr; S.art = ar; S.wing = wg; S.cloak = ck;
        S.up = {}; const s0 = stat();
        S.up = {hp:UMAX, def:UMAX}; const s1 = stat();
        a = Math.max(a, s0.maxhp); b = Math.max(b, (s1.maxhp - s0.maxhp)/UMAX);
        da = Math.max(da, s0.def); db = Math.max(db, (s1.def - s0.def)/UMAX);
        S.up = {}; S.gemCx = GFULL; const sg = stat(); S.gemCx = {};
        kh = Math.max(kh, (sg.maxhp - s0.maxhp)/GB.hp); kd = Math.max(kd, (sg.def - s0.def)/GB.def);
      }
    }
    hpAB.push([a, Math.ceil(b*1000)/1000]); defAB.push([da, Math.ceil(db*1000)/1000]);
  }
  // Наибольшая честная скорость атаки (ударов в секунду) по классам — для предела частоты ударов по пилотам
  // (webserver.PVP_APS_MAX): всё, что ускоряет, по максимуму — «Скорость атаки» 120, пассивки, руны, самоцветы,
  // снаряжение и уникальный сет, дрон, артефакт, крылья, плащ — и самый сильный бафф скорости умения 10 уровня.
  const aps = {}, skills = {};
  const bestRune = (() => { let bid = null, bv = -1; for(const id of RUNE_IDS){ const v = (RUNES[id].b || {}).rate || 0; if(v > bv){ bv = v; bid = id; } } return bid; })();
  for(const cls of [...Object.keys(CLASSES), ""]){
    S.cls = cls; S.level = LEVEL_CAP; S.max_hp = 50 + 10*(LEVEL_CAP - 1); S.attack = 6 + 2*(LEVEL_CAP - 1); S.defense = 2 + (LEVEL_CAP - 1);
    S.pas = Object.fromEntries(PASSIVES.map(p => [p.id, PAS_MAX])); S.gemCx = GFULL; S.pots = {};
    S.up = {aspd:UPGRADES.find(u => u.id === "aspd").max};
    S.inv = []; S.store = []; S.drone = S.art = S.wing = S.cloak = null; S.eq = {};
    const slot = (sl, id) => ({id, n:1, g:3, e:15, r:bestRune ? [bestRune] : []});
    for(const sl of SLOTS){
      const cand = [...GEAR_IDS, ...UNIQ_IDS].filter(id => { const it = ITEMS[id]; return it.slot === sl && (!it.cls || it.cls === cls) && (!it.uniq || it.set === cls); });
      let bid = null, bv = -1;
      for(const id of cand){ S.eq[sl] = slot(sl, id); const v = stat().rate; if(v > bv){ bv = v; bid = id; } }
      S.eq[sl] = bid ? slot(sl, bid) : null;
    }
    const own = UNIQ_IDS.filter(id => ITEMS[id].set === cls);           // весь уникальный сет — с бонусом комплекта
    if(own.length){ const keep = S.eq, before = stat().rate; S.eq = {...keep}; own.forEach(id => { S.eq[ITEMS[id].slot] = slot(ITEMS[id].slot, id); }); if(stat().rate < before) S.eq = keep; }
    for(const [k, table] of [["drone", DRONES], ["art", ARTS], ["wing", WINGS], ["cloak", CLOAKS]]){
      let bid = null, bv = stat().rate;
      for(const id of Object.keys(table)){ S.inv = [...S.inv.filter(x => x.k !== k), {id, n:1, k}]; S[k] = id; const v = stat().rate; if(v > bv){ bv = v; bid = id; } }
      S.inv = S.inv.filter(x => x.k !== k); if(bid) S.inv.push({id:bid, n:1, k}); S[k] = bid;
    }
    const C = cls ? CLASSES[cls] : NO_CLASS;
    let buff = 0;
    for(const sk of (C.skills || [])){ const a = skillAt(sk, SKILL_MAX); if(a.buff === "rate") buff = Math.max(buff, a.v || 0); if(a.buff2 === "rate") buff = Math.max(buff, a.v2 || 0); }
    aps[cls || "-"] = Math.ceil(C.rate*stat().rate*(1 + buff)*100)/100;
    // умения, которые бьют пилота (как в game.html → useSkill для PvP: PVP_SKILLS по pvpAs || type), и их
    // самая короткая честная перезарядка: 10 уровень умения и наибольшее сокращение перезарядки (пассивки, сет)
    if(cls){
      const keep = S.eq; S.eq = {...keep}; own.forEach(id => { S.eq[ITEMS[id].slot] = slot(ITEMS[id].slot, id); });
      const cdr = Math.max(stat().cdr, (() => { const t = S.eq; S.eq = keep; const v = stat().cdr; S.eq = t; return v; })()); S.eq = keep;
      skills[cls] = C.skills.map(sk => skillAt(sk, SKILL_MAX)).filter(a => PVP_SKILLS.includes(a.pvpAs || a.type))
        .map(a => [Math.floor(a.cd*(1 - cdr)*100)/100, a.pstun ? 1 : 0, a.slow ? 1 : 0]);
    }
  }
  // Наибольший честный урон в секунду по боссу события (мировой босс, Кровавая башня) — worldboss/tower через
  // bossguard: урон пилота засчитывается не быстрее, чем позволяет игра. Модель — dps = a + b·очки + k·атака самоцветов:
  // a — без очков улучшений и самоцветов; b — лучшая раскладка 300 очков (атака, скорость атаки, крит, сила крита),
  // поделённая на 300 (произведение множителей выпукло — хорда сверху); k — прибавка от всех самоцветов на единицу
  // их атаки при 300 очках. Всё остальное — по максимуму: снаряжение +15 высшего грейда с лучшей руной, пассивки,
  // зелье силы, дрон, артефакт, крылья, плащ, бафф атаки и скорости умения 10 уровня, урон умений с их перезарядкой.
  const bossDps = [];
  let bossGemK = 0;
  {
    const GEM0 = {}, GATK = gemBonus.call ? (() => { S.gemCx = GFULL; const g = gemBonus().atk; S.gemCx = {}; return g; })() : 0;
    const OFF = ["atk", "aspd", "crit", "cpow"];
    const best = (() => { const r = {}; for(const f of ["atk", "rate", "crit", "cpow"]){ let bid = null, bv = -1; for(const id of RUNE_IDS){ const v = (RUNES[id].b || {})[f] || 0; if(v > bv){ bv = v; bid = id; } } r[f] = bid; } return r; })();
    const dpsNow = (cls) => {
      const st = stat(), C = CLASSES[cls];
      let ab = 0, rb = 0;
      for(const sk of (C.skills || [])){ const a = skillAt(sk, SKILL_MAX); if(a.buff === "atk") ab = Math.max(ab, a.v || 0); if(a.buff2 === "atk") ab = Math.max(ab, a.v2 || 0);
        if(a.buff === "rate") rb = Math.max(rb, a.v || 0); if(a.buff2 === "rate") rb = Math.max(rb, a.v2 || 0); }
      const hit = st.atk*(1 + ab)*(1 + Math.min(100, st.crit)/100*(st.critPow - 1));
      let d = hit*C.rate*st.rate*(1 + rb);
      for(const sk of (C.skills || [])){ const a = skillAt(sk, SKILL_MAX); if(a.mult && a.cd) d += hit*a.mult*(1 + st.skillDmg)/(a.cd*(1 - st.cdr)); }
      return d;
    };
    for(let L = 1; L <= LEVEL_CAP; L++){
      let A = 0, B = 0, K = 0;
      for(const cls of Object.keys(CLASSES)){
        S.cls = cls; S.level = L; S.max_hp = 50 + 10*(L - 1); S.attack = 6 + 2*(L - 1); S.defense = 2 + (L - 1);
        S.pas = Object.fromEntries(PASSIVES.map(p => [p.id, PAS_MAX])); S.pots = {atk:now0 + 1e9}; S.up = {}; S.gemCx = GEM0;
        S.inv = []; S.store = []; S.drone = S.art = S.wing = S.cloak = null; S.eq = {};
        // снаряжение и руны — по урону в секунду при всех очках в атаке и всех самоцветах (самая «ударная» сборка)
        S.up = {atk:300}; S.gemCx = GFULL;
        for(const sl of SLOTS){
          const cand = [...GEAR_IDS, ...UNIQ_IDS].filter(id => { const it = ITEMS[id]; return it.slot === sl && (it.lvl || 0) <= L && (!it.cls || it.cls === cls) && (!it.uniq || it.set === cls); });
          let bid = null, br = null, bv = -1;
          for(const id of cand) for(const rf of Object.values(best)){ S.eq[sl] = {id, n:1, g:3, e:15, r:[rf]}; const v = dpsNow(cls); if(v > bv){ bv = v; bid = id; br = rf; } }
          S.eq[sl] = bid ? {id:bid, n:1, g:3, e:15, r:[br]} : null;
        }
        const own = UNIQ_IDS.filter(id => ITEMS[id].set === cls && (ITEMS[id].lvl || 0) <= L);
        if(own.length){ const keep = S.eq, before = dpsNow(cls); S.eq = {...keep}; own.forEach(id => { S.eq[ITEMS[id].slot] = {id, n:1, g:3, e:15, r:[best.atk]}; }); if(dpsNow(cls) < before) S.eq = keep; }
        for(const [k, table] of [["drone", DRONES], ["art", ARTS], ["wing", WINGS], ["cloak", CLOAKS]]){
          let bid = null, bv = dpsNow(cls);
          for(const id of Object.keys(table)){ S.inv = [...S.inv.filter(x => x.k !== k), {id, n:1, k}]; S[k] = id; const v = dpsNow(cls); if(v > bv){ bv = v; bid = id; } }
          S.inv = S.inv.filter(x => x.k !== k); if(bid) S.inv.push({id:bid, n:1, k}); S[k] = bid;
        }
        // a: без очков и самоцветов
        S.up = {}; S.gemCx = GEM0; const d0 = dpsNow(cls);
        // b: 300 очков по лучшему приросту (по 10 за шаг) — без самоцветов
        const up = {}; S.up = up;
        for(let pts = 0; pts < 300; pts += 10){
          let bk = null, bv = -1;
          for(const k of OFF){ const mx = upMax(UPGRADES.find(u => u.id === k)); if((up[k] || 0) + 10 > mx) continue; up[k] = (up[k] || 0) + 10; const v = dpsNow(cls); up[k] -= 10; if(v > bv){ bv = v; bk = k; } }
          if(!bk) break; up[bk] = (up[bk] || 0) + 10;
        }
        const d300 = dpsNow(cls);
        // k: все самоцветы поверх 300 очков, на единицу их атаки
        S.gemCx = GFULL; const dg = dpsNow(cls); S.gemCx = GEM0;
        A = Math.max(A, d0); B = Math.max(B, (d300 - d0)/300); K = Math.max(K, GATK ? (dg - d300)/GATK : 0);
      }
      bossDps.push([Math.ceil(A), Math.ceil(B*100)/100]);
      bossGemK = Math.max(bossGemK, Math.ceil(K*100)/100);
    }
    S.up = {}; S.gemCx = {}; S.pots = {};
  }
  return JSON.stringify({hp:hpAB, def:defAB, aps, skills, bossDps, bossGemK, gemK:[Math.ceil(kh*1000)/1000, Math.ceil(kd*1000)/1000], gemFlat:[GB.hp, GB.def], upMax:UMAX, cpPer:UPGRADES.find(u => u.id === "cpup").per, levelCap:LEVEL_CAP,
    ptsPerLevel:3, packPts:Object.fromEntries(PACKS.filter(p => (p.rew||[]).some(r => r.id === "pts")).map(p => [p.id, p.rew.find(r => r.id === "pts").n]))});
})()`));
process.stdout.write(JSON.stringify(out) + "\n");
