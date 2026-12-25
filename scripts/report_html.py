#!/usr/bin/env python3
"""把 plan_*.json 渲染成单文件 HTML「方案筛选器」（离线可用、零依赖）。

用法：
    python scripts/rail.py plan --date 2027-01-07 --to 上海南 --budget 370 --berth sleeper
    python scripts/report_html.py --date 2027-01-07 --to 上海南 --out 方案筛选器.html
    python scripts/report_html.py --plan ~/.cache/12306-rail/plans/plan_上海南_2027-01-07.json --out x.html

时间口径（v2.3.1）：
  - 首段出发：第 1 段上车时刻（分钟，从出发日 00:00 起算）；
  - 夜车发车：过夜主段（night=true）的发车时刻，同样从出发日 00:00 起算，
    所以 23:00 后发车与次日 00:30 发车能按同一时间轴比较（如“≥20:00”会包含次日凌晨发的夜车）；
  - 到达不晚于：按绝对到达时间 ≤ 次日该时刻（当日 22:00 到也早于次日 12:00，应算；如必须过夜，用“只看次日到达”）。

页面能力：首段出发≥/≤、夜车发车≥/≤/凌晨、到达不晚于（按日判断）、只看次日到达、总耗时上限、
组筛选（D 绕路默认折叠）、只看★、中转站独立速查（含接驳标记）、出发站、到达方式（含/不含接驳）、
夜车席别、总价区间、最长等待、卧铺余票、隐藏无票段、隐藏超预算、关键词、多种排序、
点行看分段明细、复制方案文本。不联网、不依赖外部字体/JS，双击即可打开。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import time
from pathlib import Path

CACHE = Path(os.environ.get("RAIL_CACHE_DIR") or Path.home() / ".cache" / "12306-rail")


def find_plan(plan: str | None, date: str | None, to: str | None) -> Path:
    if plan:
        p = Path(os.path.expanduser(plan))
        if not p.exists():
            raise SystemExit(f"找不到 plan 文件：{p}")
        return p
    if not (date and to):
        raise SystemExit("需要 --plan 文件，或 --date 与 --to 自动找缓存")
    p = CACHE / "plans" / f"plan_{to}_{date}.json"
    if not p.exists():
        raise SystemExit(f"找不到 {p}；先跑 rail.py plan")
    return p


def hm(t: str | None) -> int | None:
    """'HH:MM' → 从 00:00 起的分钟数；空值返回 None。与页面 JS 的 hm() 同口径。"""
    if not t:
        return None
    a = str(t).split(":")
    return int(a[0]) * 60 + int(a[1])


def arrive_ok(arrive_abs: int, lim_min: int) -> bool:
    """到达不晚于次日 lim：按绝对分钟判断，当日到达（如 22:28）也早于次日 12:00。
    如必须过夜，用“只看次日到达”（arrive_abs >= 1440）单独约束。与页面 JS 的 arriveOk() 同口径。"""
    return arrive_abs <= 1440 + lim_min


def dep_ok(dep_abs: int | None, ge: str | int | None = None, le: str | int | None = None) -> bool:
    """出发时间窗口判断（从出发日 00:00 起算的绝对分钟）。与页面 JS 的首段/夜车发车筛选同口径。"""
    if dep_abs is None:
        return False
    g = hm(ge) if isinstance(ge, str) else ge
    l = hm(le) if isinstance(le, str) else le
    if g is not None and dep_abs < g:
        return False
    if l is not None and dep_abs > l:
        return False
    return True


CSS = r"""
:root{--bg:#f6f7f9;--card:#fff;--ink:#1f2329;--sub:#646a73;--line:#e5e6eb;--brand:#2563eb;--brand-bg:#eff6ff;
--star:#f59e0b;--ok:#059669;--warn:#d97706;--bad:#dc2626;--chip:#f2f3f5}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif}
.wrap{max-width:1320px;margin:0 auto;padding:18px 16px 64px}
h1{font-size:22px;margin:0 0 6px}
.sub{color:var(--sub);font-size:13px}
.cards{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:120px}
.card b{font-size:20px;display:block}
.card span{color:var(--sub);font-size:12px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:12px}
.filters{position:sticky;top:0;z-index:10;box-shadow:0 2px 10px rgba(0,0,0,.04)}
.row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:6px 0}
.row label{font-size:12px;color:var(--sub);display:flex;gap:4px;align-items:center}
.row .grp{font-size:12px;color:var(--sub);font-weight:600;white-space:nowrap}
input[type=text],input[type=number],input[type=time],select{height:30px;border:1px solid var(--line);border-radius:8px;padding:0 8px;font:inherit;background:#fff;color:var(--ink)}
input[type=text]{width:170px}input[type=number]{width:78px}input[type=time]{width:104px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:#fff;border-radius:999px;padding:3px 11px;font-size:13px;cursor:pointer;user-select:none}
.chip .n{color:var(--sub);font-size:12px}
.chip.on{background:var(--brand-bg);border-color:#bfdbfe;color:var(--brand);font-weight:600}
.chip.on .n{color:var(--brand)}
.chip.star{color:#92400e;border-color:#fde68a;background:#fffbeb}
.chip.sm{padding:1px 9px;font-size:12px}
button{font:inherit;border:1px solid var(--line);background:#fff;border-radius:8px;padding:4px 10px;cursor:pointer}
button.primary{background:var(--brand);color:#fff;border-color:var(--brand)}
.count{font-size:13px;color:var(--sub);margin:4px 0 0}
.count b{color:var(--ink)}
table{width:100%;border-collapse:collapse;background:var(--card)}
th,td{padding:8px 8px;border-bottom:1px solid var(--line);vertical-align:top;text-align:left;font-size:13px}
th{background:#fafbfc;color:var(--sub);font-weight:600;white-space:nowrap;position:sticky;top:0}
tr.main{cursor:pointer}
tr.main:hover{background:#fafcff}
tr.main.open{background:#f5f9ff}
td.num{white-space:nowrap;font-variant-numeric:tabular-nums}
.gtag{display:inline-block;min-width:34px;text-align:center;border-radius:6px;padding:1px 6px;font-size:12px;font-weight:600}
.g-A{background:#ecfdf5;color:#047857}.g-B{background:#eff6ff;color:#1d4ed8}.g-C{background:#f5f3ff;color:#6d28d9}
.g-直达{background:#fef3c7;color:#92400e}.g-D{background:#fef2f2;color:#b91c1c}
.star-mark{color:var(--star);font-weight:700}
.route .leg{white-space:nowrap}
.route .tr{color:var(--sub)}
.route .wait{color:var(--warn);font-size:12px;margin:0 2px}
.route .seat{color:var(--sub);font-size:12px}
.route .plus{color:var(--sub);font-size:11px;vertical-align:super}
.tag{display:inline-block;border-radius:5px;padding:0 5px;font-size:11px;margin:1px 2px 0 0;border:1px solid transparent}
.tag.warn{background:#fff7ed;color:#c2410c;border-color:#fed7aa}
.tag.bad{background:#fef2f2;color:#b91c1c;border-color:#fecaca}
.tag.ok{background:#ecfdf5;color:#047857;border-color:#a7f3d0}
.tag.gray{background:#f3f4f6;color:#4b5563;border-color:#e5e7eb}
.detail{background:#fbfcfe}
.detail table{background:transparent}
.detail th,.detail td{border-bottom:1px dashed var(--line);padding:5px 6px}
.muted{color:var(--sub)}
.facet{margin-top:6px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.facet .chip{padding:1px 9px;font-size:12px}
.legend{color:var(--sub);font-size:12px;margin-top:6px}
.empty{padding:36px;text-align:center;color:var(--sub)}
.sep{width:1px;height:20px;background:var(--line);margin:0 2px}
.fbody.hide{display:none}
#toggleF{white-space:nowrap}
@media (max-width:760px){.hide-sm{display:none}.wrap{padding:10px 8px 48px}.filters{position:static;box-shadow:none}}
"""

JS = r"""
(function(){
const DATA = window.__PLAN__ || {summary:{},plans:[]};
const SUM = DATA.summary || {};
const GROUPS = ['直达','A','B','C','D'];
const plans = (DATA.plans||[]).map((p,i)=>{
  const first = p.legs && p.legs[0];
  const night = (p.legs||[]).find(l=>l.night) || null;
  const vias = [];
  for(let k=0;k<p.legs.length-1;k++){ vias.push(p.legs[k].to); }
  const last = p.legs && p.legs[p.legs.length-1];
  return Object.assign({_i:i, _dep:first?first.dep_abs:null, _night:night, _via:vias,
    _arr:(p.arrive_station || (last&&last.to) || ''),
    _conn:(p.legs||[]).some(l=>l.src==='conn'), _dur:(first && p.arrive!=null)?p.arrive-first.dep_abs:null}, p);
});
const $ = s=>document.querySelector(s);
const esc = s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hm = t=>{if(!t)return null;const a=String(t).split(':');const h=+a[0],m=+a[1];if(isNaN(h)||isNaN(m))return null;return h*60+m;};
const fmtWait = w=>w==null?'':(w>=60?(Math.floor(w/60)+'h'+String(w%60).padStart(2,'0')):(w+'分'));
function arriveOk(abs,lim){ return abs<=1440+lim; }
function depOk(abs,ge,le){ if(abs==null)return false; const g=hm(ge),l=hm(le); if(g!=null&&abs<g)return false; if(l!=null&&abs>l)return false; return true; }

const DEF = {depGe:SUM.after||'', depLe:'', nightGe:'', nightLe:'', nightMidnight:false,
  arriveBy:SUM.arrive_before||'', nextDayOnly:false, durMax:'', maxWait:'',
  priceMin:'', priceMax:'', sleeperOnly:false, berth:'', hideSold:false, hideOver:false, starOnly:false};
const state = Object.assign({q:'', groups:new Set(['直达','A','B','C']), showD:false,
  from:'', to:'', arriveMode:'', vias:new Set(), sort:'star', open:new Set()}, DEF);

const froms = [...new Set(plans.map(p=>p.legs[0]&&p.legs[0].from).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const fromCount = {}; plans.forEach(p=>{ const s=p.legs[0]&&p.legs[0].from; if(s) fromCount[s]=(fromCount[s]||0)+1; });
const tos = [...new Set(plans.map(p=>p._arr).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const toCount = {}; plans.forEach(p=>{ if(p._arr) toCount[p._arr]=(toCount[p._arr]||0)+1; });
// 夜车席别（动态从数据里取）
const nightSeats = {};
plans.forEach(p=>{ if(p._night && p._night.seat) nightSeats[p._night.seat]=(nightSeats[p._night.seat]||0)+1; });
// 中转站（换乘站）集合与接驳标记
const portalSet = new Set();
const allVia = {};
plans.forEach(p=>{
  p.legs.forEach((l,k)=>{ if(k<p.legs.length-1 && p.legs[k+1].src==='conn') portalSet.add(l.to); });
  new Set(p._via).forEach(s=>{ allVia[s]=(allVia[s]||0)+1; });
});
const vias = Object.entries(allVia).sort((a,b)=>b[1]-a[1]).slice(0,28).map(x=>x[0]);

function pass(p, opt){
  opt = opt || {};
  if(!opt.ignoreD && p.group==='D' && !state.showD) return false;
  if(!opt.ignoreGroup && !state.groups.has(p.group)) return false;
  if(state.q){
    const q = state.q.trim().toLowerCase();
    if(q){
      const hay = p.legs.map(l=>[l.train,l.from,l.to,l.seat].join(' ')).join(' ') + ' ' + p.group + ' ' + (p.sleep_note||'') + ' ' + (p.notes||[]).join(' ');
      if(hay.toLowerCase().indexOf(q)<0) return false;
    }
  }
  if(state.from && p.legs[0].from!==state.from) return false;
  if(state.to && p._arr!==state.to) return false;
  if(state.arriveMode==='conn' && !p._conn) return false;
  if(state.arriveMode==='direct' && p._conn) return false;
  if(!depOk(p._dep, state.depGe, state.depLe)) return false;
  if(state.nightGe || state.nightLe || state.nightMidnight){
    if(!p._night) return false;
    const nd = p._night.dep_abs;
    if(!depOk(nd, state.nightGe, state.nightLe)) return false;
    if(state.nightMidnight && !(nd>=1440)) return false;
  }
  if(state.arriveBy){ const lim=hm(state.arriveBy); if(lim==null || !arriveOk(p.arrive, lim)) return false; }
  if(state.nextDayOnly && !(p.arrive>=1440)) return false;
  if(state.durMax!=='' && !(p._dur!=null && p._dur <= +state.durMax)) return false;
  if(state.maxWait!=='' && p.max_wait > +state.maxWait) return false;
  if(state.priceMin!=='' && (p.total==null || p.total < +state.priceMin)) return false;
  if(state.priceMax!=='' && (p.total==null || p.total > +state.priceMax)) return false;
  if(state.sleeperOnly && !(p.berth_ok===true)) return false;
  if(state.berth && (!p._night || (p._night.seat||'')!==state.berth)) return false;
  if(state.hideSold && p.legs.some(l=>l.avail===false)) return false;
  if(state.hideOver && p.over_budget) return false;
  if(state.starOnly && !p.star) return false;
  if(!opt.ignoreVia && state.vias.size){ for(const v of state.vias){ if(p._via.indexOf(v)<0) return false; } }
  return true;
}
function sortFn(a,b){
  const nn = x=>x._night?x._night.dep_abs:9e9;
  const val = x=>(x._dur!=null && x.total!=null) ? x._dur*x.total : null;  // 性价比值：全程耗时(分钟)×合计票价，越小越好
  if(state.sort==='value'){
    const va=val(a), vb=val(b);
    if(va==null && vb==null) return a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
    if(va==null) return 1;
    if(vb==null) return -1;
    return va-vb || a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
  }
  if(state.sort==='star'){
    if(!!b.star - !!a.star) return (!!b.star - !!a.star);
    const go = {A:1,B:2,C:3,'直达':0,D:9};
    if((go[a.group]||9)!==(go[b.group]||9)) return (go[a.group]||9)-(go[b.group]||9);
    return a.arrive-b.arrive || a.transfers-b.transfers || a.max_wait-b.max_wait;
  }
  if(state.sort==='arrive') return a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
  if(state.sort==='price') return (a.total||9e9)-(b.total||9e9) || a.arrive-b.arrive;
  if(state.sort==='wait') return a.max_wait-b.max_wait || a.arrive-b.arrive;
  if(state.sort==='transfers') return a.transfers-b.transfers || a.arrive-b.arrive;
  if(state.sort==='depAsc') return (a._dep||9e9)-(b._dep||9e9);
  if(state.sort==='depDesc') return (b._dep||-1)-(a._dep||-1);
  if(state.sort==='nightAsc') return nn(a)-nn(b) || a.arrive-b.arrive;
  if(state.sort==='nightDesc') return (b._night?b._night.dep_abs:-1)-(a._night?a._night.dep_abs:-1);
  if(state.sort==='dur') return (a._dur||9e9)-(b._dur||9e9);
  return 0;
}

function legText(l,idx){
  const arrPlus = (l.arr_abs>=1440 && l.dep_abs<1440) ? '<span class="plus">+1</span>' : '';
  let s = `<span class="leg"><b>${esc(l.train)}</b> ${esc(l.from)} ${esc(l.dep)}→${esc(l.to)} ${esc(l.arr)}${arrPlus}`;
  if(l.seat) s += ` <span class="seat">〔${esc(l.seat)} ${l.price!=null?Math.round(l.price*10)/10:''}${l.avail===false?'·无票':''}〕</span>`;
  s += '</span>';
  return s;
}
function routeHtml(p){
  let out = [];
  p.legs.forEach((l,i)=>{
    out.push(legText(l,i));
    if(i < p.legs.length-1) out.push(`<span class="wait">⇄换${esc(l.wait_str||fmtWait(l.wait_min))}</span>`);
  });
  return out.join(' ');
}
function tagsHtml(p){
  let t = [];
  if(p.sleep_note) t.push(`<span class="tag ${p.berth_ok?'ok':'gray'}">${esc(p.sleep_note)}</span>`);
  (p.notes||[]).forEach(n=>{
    const cls = n.indexOf('超预算')>=0||n.indexOf('无卧铺')>=0 ? 'bad' : (n.indexOf('无票')>=0?'warn':'gray');
    t.push(`<span class="tag ${cls}">${esc(n)}</span>`);
  });
  if(p.group==='D' && p.reason) t.push(`<span class="tag bad">${esc(p.reason)}</span>`);
  return t.join('');
}
function priceText(p){ return p.total==null ? '—' : (Math.round(p.total*10)/10).toString(); }
function valueScore(p){ return (p._dur!=null && p.total!=null) ? p._dur*p.total : null; }
function valueText(p){ return valueScore(p)==null ? '—' : Math.round(p._dur/60*p.total).toString(); }
function depCell(p){
  const f = p.legs[0]||{};
  const plus = (f.dep_abs>=1440)?'<span class="plus">+1</span>':'';
  return `${esc(f.dep||'—')}${plus}`;
}
function nightCell(p){
  if(!p._night) return '<span class="muted">—</span>';
  const n = p._night;
  const plus = (n.dep_abs>=1440)?'<span class="plus">+1</span>':'';
  return `${esc(n.dep)}${plus}开 <span class="muted">${esc(n.seat||'')}</span>`;
}

function detailHtml(p){
  let rows = p.legs.map((l,i)=>{
    const plus = (l.arr_abs>=1440 && l.dep_abs<1440) ? '+1' : '';
    let wait = '';
    if(i < p.legs.length-1){
      const nxt = p.legs[i+1];
      const w = (nxt.dep_abs!=null && l.arr_abs!=null) ? nxt.dep_abs - l.arr_abs : null;
      wait = w==null?esc(l.wait_str||''):fmtWait(w);
    }
    return `<tr><td>${i+1}</td><td><b>${esc(l.train)}</b></td><td>${esc(l.from)}</td><td>${esc(l.dep)}</td><td>${esc(l.to)}</td><td>${esc(l.arr)}${plus}</td><td>${esc(l.seat||'—')}</td><td>${l.price!=null?Math.round(l.price*10)/10:'—'}</td><td>${l.avail===false?'无票':(l.avail===true?'有':'未知')}</td><td>${i<p.legs.length-1?('换 '+wait):''}${l.night?' <span class="tag gray">夜车</span>':''}${l.src==='conn'?' <span class="tag gray">接驳</span>':''}</td></tr>`;
  }).join('');
  const extra = [];
  if(p.via_t && p.via_t.length) extra.push('走廊投影：'+p.via_t.map(t=>`${esc(t[1])} t=${t[0]}`).join('、'));
  if(p.group==='D' && p.reason) extra.push(p.reason);
  return `<tr class="detail"><td colspan="9">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
      <div><b>方案 #${p._i+1}</b> <span class="muted">· ${esc((p.legs[0]||{}).dep||'')} 出发 · 到达 ${esc(p.arrive_str)} · ${p.transfers} 次换乘 · 合计 ${priceText(p)} 元 · 全程 ${p._dur!=null?fmtWait(p._dur):'—'} · 最长等待 ${fmtWait(p.max_wait)||'—'} · 性价比值 ${valueText(p)} 元·时（越小越好）</span> ${tagsHtml(p)}</div>
      <button onclick="window.__copy(${p._i})">复制方案文本</button>
    </div>
    <table style="margin-top:6px"><thead><tr><th>段</th><th>车次</th><th>上车站</th><th>开</th><th>下车站</th><th>到</th><th>席别</th><th>票价</th><th>余票</th><th>衔接</th></tr></thead><tbody>${rows}</tbody></table>
    ${extra.length?`<div class="muted" style="margin-top:4px">${extra.join('　')}</div>`:''}
  </td></tr>`;
}

function syncInputs(){
  $('#depGe').value=state.depGe; $('#depLe').value=state.depLe;
  $('#nightGe').value=state.nightGe; $('#nightLe').value=state.nightLe;
  $('#nightMidnight').checked=state.nightMidnight;
  $('#arriveBy').value=state.arriveBy; $('#nextDayOnly').checked=state.nextDayOnly;
  $('#durMax').value=state.durMax; $('#maxWait').value=state.maxWait;
  $('#minP').value=state.priceMin; $('#maxP').value=state.priceMax;
  $('#sleeperOnly').checked=state.sleeperOnly; $('#berth').value=state.berth;
  $('#hideSold').checked=state.hideSold; $('#hideOver').checked=state.hideOver; $('#starOnly').checked=state.starOnly;
  $('#from').value=state.from; $('#to').value=state.to; $('#arriveMode').value=state.arriveMode; $('#sort').value=state.sort;
  $('#q').value=state.q;
}

function render(){
  const f = plans.filter(p=>pass(p)).sort(sortFn);
  // 动态计数：各组在“其它筛选条件”下还剩多少
  const base = plans.filter(p=>pass(p,{ignoreVia:true,ignoreGroup:true,ignoreD:true}));
  const gc = {}; GROUPS.forEach(g=>gc[g]=0); base.forEach(p=>{gc[p.group]=(gc[p.group]||0)+1;});
  GROUPS.forEach(g=>{ const el=document.querySelector(`[data-group="${g}"] .n`); if(el) el.textContent=gc[g]||0; });
  document.querySelectorAll('[data-group]').forEach(el=>{
    const g = el.getAttribute('data-group');
    if(g==='D') el.classList.toggle('on', state.showD); else el.classList.toggle('on', state.groups.has(g));
  });
  document.querySelectorAll('[data-quick]').forEach(el=>{
    const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
    el.classList.toggle('on', String(state[k])===v);
  });
  // 中转站 chips 动态计数
  const vbase = plans.filter(p=>pass(p,{ignoreVia:true}));
  const vc={}; vbase.forEach(p=>{ new Set(p._via).forEach(s=>{vc[s]=(vc[s]||0)+1;}); });
  $('#facets').innerHTML = vias.map(s=>{
    const n=vc[s]||0; if(!n && !state.vias.has(s)) return '';
    const pl = portalSet.has(s)?'<span class="tag gray">接驳</span>':'';
    return `<span class="chip sm ${state.vias.has(s)?'on':''}" data-facet="${esc(s)}">${esc(s)}${pl}<span class="n">${n}</span></span>`;
  }).join('');
  const stat = $('#stat');
  stat.innerHTML = `筛选结果 <b>${f.length}</b> / ${plans.length} 条　·　★优选 ${f.filter(p=>p.star).length} 条` + (state.showD?`　·　含 D 组 ${f.filter(p=>p.group==='D').length} 条`:`　·　<span class="muted">D 组（绕路 ${gc.D||0} 条）已折叠，勾“D 绕路”可看</span>`);
  const cards = $('#cards');
  if(cards){
    const total=plans.length, stars=plans.filter(p=>p.star).length, conn=plans.filter(p=>p._conn).length,
      sold=plans.filter(p=>p.legs.some(l=>l.avail===false)).length, over=plans.filter(p=>p.over_budget).length;
    const item=(label,val,hint)=>`<div class="card"><b>${val}</b><span>${label}${hint?' · '+hint:''}</span></div>`;
    cards.innerHTML = item('可行链总数', total, '一条不删') + item('★优选', stars, '每组前几条') + item('A 组 1 换乘', plans.filter(p=>p.group==='A').length)
      + item('B 组 2 换乘', plans.filter(p=>p.group==='B').length) + item('含同城接驳', conn, '松江/虹桥等→上海南')
      + item('含无票段', sold, '可勾选隐藏') + item('超预算', over, '只打标不删') + item('D 组绕路', plans.filter(p=>p.group==='D').length, '默认折叠');
  }
  const tb = $('#tbody');
  if(!f.length){ tb.innerHTML = `<tr><td colspan="9" class="empty">没有符合条件的方案。放宽出发/到达时刻、价格或等待时间，或勾上 D 组试试。</td></tr>`; return; }
  let htmls = [];
  f.forEach(p=>{
    const open = state.open.has(p._i);
    htmls.push(`<tr class="main ${open?'open':''}" onclick="window.__toggle(${p._i})">
      <td class="num">${p.star?'<span class="star-mark">★</span>':'<span class="muted">'+p._i+'</span>'}</td>
      <td><span class="gtag g-${esc(p.group)}">${esc(p.group)}</span></td>
      <td class="num">${depCell(p)}</td>
      <td class="route">${routeHtml(p)}<div style="margin-top:3px">${tagsHtml(p)}</div></td>
      <td class="num">${p.transfers}换</td>
      <td class="num">${esc(p.arrive_str)}</td>
      <td class="num"><b>${priceText(p)}</b></td>
      <td class="num hide-sm">${fmtWait(p.max_wait)||'—'}</td>
      <td class="num hide-sm">${nightCell(p)}</td>
    </tr>`);
    if(open) htmls.push(detailHtml(p));
  });
  tb.innerHTML = htmls.join('');
}

window.__toggle = i=>{ if(state.open.has(i)) state.open.delete(i); else state.open.add(i); render(); };
window.__copy = i=>{
  const p = plans.find(x=>x._i===i);
  const lines = p.legs.map((l,k)=>{
    const plus = (l.arr_abs>=1440&&l.dep_abs<1440)?'+1':'';
    let s = `${k+1}. ${l.train} ${l.from} ${l.dep}→${l.to} ${l.arr}${plus}` + (l.seat?` ${l.seat}${l.price!=null?' '+Math.round(l.price*10)/10+'元':''}`:'');
    if(k<p.legs.length-1) s += `（换 ${l.wait_str||fmtWait(l.wait_min)}）`;
    return s;
  });
  const txt = lines.join('\n') + `\n到达 ${p.arrive_str} ${p.arrive_station}｜${p.transfers}次换乘｜合计 ${priceText(p)} 元｜${p.sleep_note||''}`;
  const done = ()=>{ const b=$('#toast'); b.textContent='已复制'; b.style.opacity=1; setTimeout(()=>b.style.opacity=0,1200); };
  if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(txt).then(done,()=>fallbackCopy(txt,done)); } else fallbackCopy(txt,done);
};
function fallbackCopy(txt,done){ const ta=document.createElement('textarea'); ta.value=txt; document.body.appendChild(ta); ta.select(); try{document.execCommand('copy');}catch(e){} document.body.removeChild(ta); done(); }

function blurEl(el){ try{ if(el && el.blur) el.blur(); }catch(e){} }   // 手机上收起时间选择器/键盘，让页面能滑回列表
function bindTime(id, key){
  const el=$(id);
  el.addEventListener('input',e=>{ state[key]=e.target.value; render(); });
  el.addEventListener('change',e=>{ state[key]=e.target.value; render(); blurEl(e.target); });
}
function bindCheck(id, key){
  $(id).addEventListener('change',e=>{ state[key]=e.target.checked; render(); });
}
function reset(){
  Object.assign(state, DEF);
  state.q=''; state.groups=new Set(['直达','A','B','C']); state.showD=false; state.from=''; state.to=''; state.arriveMode='';
  state.vias=new Set(); state.sort='star'; state.open=new Set();
  syncInputs(); render();
}
function bind(){
  document.querySelectorAll('[data-group]').forEach(el=>{
    el.addEventListener('click',()=>{
      const g = el.getAttribute('data-group');
      if(g==='D'){ state.showD = !state.showD; if(state.showD) state.groups.add('D'); else state.groups.delete('D'); }
      else { if(state.groups.has(g)) state.groups.delete(g); else state.groups.add(g); }
      render();
    });
  });
  document.querySelectorAll('[data-quick]').forEach(el=>{
    el.addEventListener('click',()=>{
      const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
      state[k] = (String(state[k])===v) ? '' : v;
      syncInputs(); render(); blurEl(document.activeElement);
    });
  });
  $('#q').addEventListener('input',e=>{ state.q=e.target.value; render(); });
  $('#q').addEventListener('change',e=>{ blurEl(e.target); });
  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); blurEl(e.target); });
  $('#to').addEventListener('change',e=>{ state.to=e.target.value; render(); blurEl(e.target); });
  $('#arriveMode').addEventListener('change',e=>{ state.arriveMode=e.target.value; render(); blurEl(e.target); });
  bindTime('#depGe','depGe'); bindTime('#depLe','depLe');
  bindTime('#nightGe','nightGe'); bindTime('#nightLe','nightLe');
  bindTime('#arriveBy','arriveBy');
  bindCheck('#nightMidnight','nightMidnight'); bindCheck('#nextDayOnly','nextDayOnly');
  bindCheck('#sleeperOnly','sleeperOnly'); bindCheck('#hideSold','hideSold');
  bindCheck('#hideOver','hideOver'); bindCheck('#starOnly','starOnly');
  $('#durMax').addEventListener('change',e=>{ state.durMax=e.target.value; render(); blurEl(e.target); });
  $('#maxWait').addEventListener('change',e=>{ state.maxWait=e.target.value; render(); blurEl(e.target); });
  $('#berth').addEventListener('change',e=>{ state.berth=e.target.value; render(); blurEl(e.target); });
  $('#minP').addEventListener('input',e=>{ state.priceMin=e.target.value; render(); });
  $('#maxP').addEventListener('input',e=>{ state.priceMax=e.target.value; render(); });
  $('#minP').addEventListener('change',e=>{ blurEl(e.target); });
  $('#maxP').addEventListener('change',e=>{ blurEl(e.target); });
  $('#sort').addEventListener('change',e=>{ state.sort=e.target.value; render(); blurEl(e.target); });
  $('#toggleF').addEventListener('click',()=>{
    const b=$('#fbody'); const hid=b.classList.toggle('hide');
    $('#toggleF').textContent = hid?'展开筛选':'收起筛选';
    blurEl(document.activeElement);
  });
  $('#reset').addEventListener('click',reset);
  $('#facets').addEventListener('click',e=>{
    const el=e.target.closest('[data-facet]'); if(!el) return;
    const s=el.getAttribute('data-facet');
    if(state.vias.has(s)) state.vias.delete(s); else state.vias.add(s);
    render();
  });
}

function init(){
  $('#from').innerHTML = '<option value="">全部始发站</option>' + froms.map(s=>`<option value="${esc(s)}">${esc(s)}（${fromCount[s]||0}）</option>`).join('');
  $('#to').innerHTML = '<option value="">全部到站</option>' + tos.map(s=>`<option value="${esc(s)}">${esc(s)}（${toCount[s]||0}）</option>`).join('');
  $('#berth').innerHTML = '<option value="">任意</option>' + Object.entries(nightSeats).sort((a,b)=>b[1]-a[1]).map(([s,n])=>`<option value="${esc(s)}">${esc(s)}（${n}）</option>`).join('');
  const sum = SUM;
  document.title = `${sum.from||''}→${sum.to||''} 方案筛选器`;
  syncInputs(); bind(); render();
}
window.__PLAN__ = DATA;
document.addEventListener('DOMContentLoaded',init);
})();
"""


def build_html(data: dict, plan_path: Path) -> str:
    s = data.get("summary", {})
    title = f"{s.get('from','')} → {s.get('to','')} 铁路方案筛选器"
    after = s.get('after') or '不限'
    ab = s.get('arrive_before') or '不限'
    overnight_note = "（必须过夜）" if s.get('overnight') else "（当日到达也算）"
    sub = (f"出发日 {s.get('date','')} ｜ 约束 {html.escape(str(after))} 后发车 · 次日 {html.escape(str(ab))} 前到{overnight_note} ｜ "
           f"预算 {s.get('budget') if s.get('budget') is not None else '不限'} 元 ｜ 席别偏好 {s.get('berth','any')} ｜ 走廊容差 {s.get('detour_tol','-0.05')} ｜ "
           f"共 {len(data.get('plans', []))} 条可行链（生成于 {time.strftime('%Y-%m-%d %H:%M')}，数据源 {html.escape(plan_path.name)}）")
    payload = json.dumps({"summary": s, "plans": data.get("plans", [])}, ensure_ascii=False)
    payload = payload.replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
  <h1>{html.escape(title)}</h1>
  <div class="sub">{sub}</div>

  <div class="cards" id="cards"></div>

  <div class="panel filters">
    <div class="row">
      <div class="chips">
        <span class="chip on" data-group="直达">直达 <span class="n">0</span></span>
        <span class="chip on" data-group="A">A 1换 <span class="n">0</span></span>
        <span class="chip on" data-group="B">B 2换 <span class="n">0</span></span>
        <span class="chip on" data-group="C">C 3换 <span class="n">0</span></span>
        <span class="chip" data-group="D">D 绕路(默认折叠) <span class="n">0</span></span>
      </div>
      <span class="sep"></span>
      <label><input id="starOnly" type="checkbox"> 只看 ★ 优选</label>
      <span class="sep"></span>
      <button id="toggleF">收起筛选</button>
      <button id="reset">重置筛选</button>
    </div>
    <div id="fbody">

    <div class="row">
      <span class="grp">首段出发</span>
      <label>不早于 <input id="depGe" type="time"></label>
      <span class="chips">
        <span class="chip sm" data-quick="depGe" data-val="18:00">18:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="19:00">19:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="20:00">20:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="21:00">21:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="22:00">22:00后</span>
      </span>
      <label>不晚于 <input id="depLe" type="time"></label>
    </div>

    <div class="row">
      <span class="grp">夜车发车</span>
      <label>不早于 <input id="nightGe" type="time"></label>
      <span class="chips">
        <span class="chip sm" data-quick="nightGe" data-val="20:00">20:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="21:00">21:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="22:00">22:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="23:00">23:00后</span>
      </span>
      <label>不晚于 <input id="nightLe" type="time"></label>
      <label><input id="nightMidnight" type="checkbox"> 只在零点后发车（次日）</label>
    </div>

    <div class="row">
      <span class="grp">到达</span>
      <label>不晚于 <input id="arriveBy" type="time"></label>
      <label><input id="nextDayOnly" type="checkbox"> 只看次日到达</label>
      <span class="sep"></span>
      <label>全程耗时
        <select id="durMax">
          <option value="">不限</option><option value="600">≤10 小时</option><option value="720">≤12 小时</option>
          <option value="840">≤14 小时</option><option value="960">≤16 小时</option><option value="1080">≤18 小时</option>
        </select>
      </label>
      <label>最长换乘等待
        <select id="maxWait">
          <option value="">不限</option><option value="60">≤1 小时</option><option value="90">≤1.5 小时</option>
          <option value="120">≤2 小时</option><option value="180">≤3 小时</option><option value="240">≤4 小时</option>
        </select>
      </label>
    </div>

    <div class="row">
      <label>始发站 <select id="from"></select></label>
      <label>到站 <select id="to"></select></label>
      <label>到达方式
        <select id="arriveMode">
          <option value="">全部</option>
          <option value="conn">含同城接驳（经门户→终到站）</option>
          <option value="direct">直达终到（无接驳）</option>
        </select>
      </label>
      <label>夜车席别 <select id="berth"></select></label>
      <label>总价 <input id="minP" type="number" min="0" step="1" placeholder="最低"> – <input id="maxP" type="number" min="0" step="1" placeholder="最高"> 元</label>
    </div>

    <div class="row">
      <label>关键词 <input id="q" type="text" placeholder="车次 / 站名 / 席别，如 景德镇"></label>
      <label><input id="sleeperOnly" type="checkbox"> 只看夜车卧铺有余票</label>
      <label><input id="hideSold" type="checkbox"> 隐藏有段无票的方案</label>
      <label><input id="hideOver" type="checkbox"> 隐藏超预算的方案</label>
      <label>排序
        <select id="sort">
          <option value="star">★优选优先（默认）</option>
          <option value="arrive">到达最早</option>
          <option value="depAsc">出发最早</option>
          <option value="depDesc">出发最晚</option>
          <option value="nightAsc">夜车发车最早</option>
          <option value="nightDesc">夜车发车最晚</option>
          <option value="dur">总耗时最短</option>
          <option value="price">总价最低</option>
          <option value="value">性价比最高（耗时×价格）</option>
          <option value="wait">最长等待最短</option>
          <option value="transfers">换乘最少</option>
        </select>
      </label>
    </div>

    <div class="row" style="margin-top:2px">
      <span class="muted" style="font-size:12px">经某站换乘（点一下＝只看经该站换乘，可多选，再点取消）：</span>
      <div class="facet" id="facets"></div>
    </div>
    </div>
    <div class="count" id="stat"></div>
  </div>

  <div class="panel" style="padding:0;overflow:auto">
    <table>
      <thead><tr>
        <th>★</th><th>组</th><th>出发</th><th>行程（点一行看分段明细）</th><th>换乘</th><th>到达</th><th>合计(元)</th><th class="hide-sm">最长等待</th><th class="hide-sm">夜车发车 / 席别</th>
      </tr></thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
  <div class="legend">说明：★＝组内优选（满足预算+卧铺 → 无无票段 → 到达早 → 换乘少 → 等待短 → 总价低，每组前几条）。
  A＝1 次换乘；B＝2 次（含到达端同城接驳，如 上海松江→上海南）；C＝3 次；D＝绕路（走廊投影 t&lt;容差，默认折叠不显示，勾选可看）。
  时间口径：首段出发＝你上第一趟车的时刻；夜车发车＝过夜主段发车时刻（次日凌晨发车标 +1）；到达不晚于＝当日到 ≤ 该时刻，或跨日到 ≤ 次日该时刻。
  “·无票”＝该段区间席别无余票（仍可候补）；“超预算”只打标不删除。
  性价比最高＝排序按「全程耗时(小时)×合计票价(元)」从小到大排，数值越小性价比越高；票价未取到的方案排最后。</div>
</div>
<div id="toast" style="position:fixed;left:50%;bottom:28px;transform:translateX(-50%);background:#111;color:#fff;padding:6px 14px;border-radius:8px;opacity:0;transition:opacity .2s;pointer-events:none;font-size:13px"></div>
<script>window.__PLAN__ = {payload};</script>
<script>{JS}</script>
</body>
</html>
"""


def main() -> None:
    ap = argparse.ArgumentParser(description="plan_*.json → 单文件 HTML 方案筛选器")
    ap.add_argument("--plan", help="plan_*.json 路径；缺省按 --date/--to 找缓存")
    ap.add_argument("--date")
    ap.add_argument("--to")
    ap.add_argument("--out", default="方案筛选器.html", help="输出 HTML 路径")
    args = ap.parse_args()
    p = find_plan(args.plan, args.date, args.to)
    data = json.loads(p.read_text("utf-8"))
    out = Path(os.path.expanduser(args.out))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_html(data, p), "utf-8")
    n = len(data.get("plans", []))
    print(f"已生成筛选器：{out}（{n} 条方案，{out.stat().st_size/1024:.0f} KB，单文件离线可用）")


if __name__ == "__main__":
    main()
