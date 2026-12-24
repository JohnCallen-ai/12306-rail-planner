#!/usr/bin/env python3
"""把 plan_*.json 渲染成单文件 HTML「方案筛选器」（离线可用、零依赖）。

用法：
    python scripts/rail.py plan --date 2027-01-07 --to 上海南 --budget 370 --berth sleeper
    python scripts/report_html.py --date 2027-01-07 --to 上海南 --out 方案筛选器.html
    python scripts/report_html.py --plan ~/.cache/12306-rail/plans/plan_上海南_2027-01-07.json --out x.html

页面能力：组筛选（A/B/C 默认开、D 绕路默认关）、关键词（车次/站名）、出发站、价格区间、
到达上限、最长等待、卧铺余票、隐藏无票段、隐藏超预算、排序、点行看分段明细、中转站速查、复制方案文本。
不联网、不依赖外部字体/JS，双击即可打开。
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


CSS = r"""
:root{--bg:#f6f7f9;--card:#fff;--ink:#1f2329;--sub:#646a73;--line:#e5e6eb;--brand:#2563eb;--brand-bg:#eff6ff;
--star:#f59e0b;--ok:#059669;--warn:#d97706;--bad:#dc2626;--chip:#f2f3f5}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:18px 16px 64px}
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
input[type=text],input[type=number],input[type=time],select{height:30px;border:1px solid var(--line);border-radius:8px;padding:0 8px;font:inherit;background:#fff;color:var(--ink)}
input[type=text]{width:170px}input[type=number]{width:78px}input[type=time]{width:104px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:#fff;border-radius:999px;padding:3px 11px;font-size:13px;cursor:pointer;user-select:none}
.chip .n{color:var(--sub);font-size:12px}
.chip.on{background:var(--brand-bg);border-color:#bfdbfe;color:var(--brand);font-weight:600}
.chip.on .n{color:var(--brand)}
.chip.star{color:#92400e;border-color:#fde68a;background:#fffbeb}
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
@media (max-width:760px){.hide-sm{display:none}.wrap{padding:10px 8px 48px}}
"""

JS = r"""
(function(){
const DATA = window.__PLAN__ || {summary:{},plans:[]};
const plans = DATA.plans.map((p,i)=>Object.assign({_i:i},p));
const $ = s=>document.querySelector(s);
const esc = s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hm = t=>{if(!t)return null;const a=t.split(':');return (+a[0])*60+(+a[1]);};
const fmtWait = w=>w==null?'':(w>=60?(Math.floor(w/60)+'h'+String(w%60).padStart(2,'0')):(w+'分'));
const GROUPS = ['直达','A','B','C','D'];
const state = {q:'',groups:new Set(['直达','A','B','C']),from:'',minP:'',maxP:'',arriveBy:'',maxWait:'',sleeperOnly:false,hideSold:false,hideOver:false,sort:'star',open:new Set()};
const counts = {}; GROUPS.forEach(g=>counts[g]=0); plans.forEach(p=>{counts[p.group]=(counts[p.group]||0)+1;});
const froms = [...new Set(plans.map(p=>p.legs[0]&&p.legs[0].from).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
// 中转站计数（非 D 组，且不含首段出发站与终到站）
const viaCount = {};
plans.forEach(p=>{ if(p.group==='D')return; for(let i=0;i<p.legs.length-1;i++){const s=p.legs[i].to; if(s===p.arrive_station)continue; viaCount[s]=(viaCount[s]||0)+1;} });
const vias = Object.entries(viaCount).sort((a,b)=>b[1]-a[1]).slice(0,18);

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

function pass(p){
  if(p.group==='D' && !state.showD) return false;
  if(!state.groups.has(p.group)) return false;
  if(state.q){
    const q = state.q.trim().toLowerCase();
    if(q){
      const hay = p.legs.map(l=>[l.train,l.from,l.to,l.seat].join(' ')).join(' ') + ' ' + p.group + ' ' + (p.sleep_note||'') + ' ' + (p.notes||[]).join(' ');
      if(hay.toLowerCase().indexOf(q)<0) return false;
    }
  }
  if(state.from && p.legs[0].from!==state.from) return false;
  if(state.minP!==''){ if(p.total==null || p.total < +state.minP) return false; }
  if(state.maxP!==''){ if(p.total==null || p.total > +state.maxP) return false; }
  if(state.arriveBy){
    const lim = hm(state.arriveBy); if(p.arrive > 1440 + lim) return false;
  }
  if(state.maxWait!=='' && p.max_wait > +state.maxWait) return false;
  if(state.sleeperOnly && !(p.berth_ok===true)) return false;
  if(state.hideSold && p.legs.some(l=>l.avail===false)) return false;
  if(state.hideOver && p.over_budget) return false;
  return true;
}
function sortFn(a,b){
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
  return 0;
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
    return `<tr><td>${i+1}</td><td><b>${esc(l.train)}</b></td><td>${esc(l.from)}</td><td>${esc(l.dep)}</td><td>${esc(l.to)}</td><td>${esc(l.arr)}${plus}</td><td>${esc(l.seat||'—')}</td><td>${l.price!=null?Math.round(l.price*10)/10:'—'}</td><td>${l.avail===false?'无票':(l.avail===true?'有':'未知')}</td><td>${i<p.legs.length-1?('换 '+wait):''}${l.night?' <span class="tag gray">夜车</span>':''}</td></tr>`;
  }).join('');
  const extra = [];
  if(p.via_t && p.via_t.length) extra.push('走廊投影：'+p.via_t.map(t=>`${esc(t[1])} t=${t[0]}`).join('、'));
  if(p.group==='D' && p.reason) extra.push(p.reason);
  return `<tr class="detail"><td colspan="9">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
      <div><b>方案 #${p._i+1}</b> <span class="muted">· ${p.transfers} 次换乘 · 到达 ${esc(p.arrive_str)} · 合计 ${priceText(p)} 元 · 最长等待 ${fmtWait(p.max_wait)||'—'}</span> ${tagsHtml(p)}</div>
      <button onclick="window.__copy(${p._i})">复制方案文本</button>
    </div>
    <table style="margin-top:6px"><thead><tr><th>段</th><th>车次</th><th>上车站</th><th>开</th><th>下车站</th><th>到</th><th>席别</th><th>票价</th><th>余票</th><th>衔接</th></tr></thead><tbody>${rows}</tbody></table>
    ${extra.length?`<div class="muted" style="margin-top:4px">${extra.join('　')}</div>`:''}
  </td></tr>`;
}

function render(){
  // chips
  document.querySelectorAll('[data-group]').forEach(el=>{
    const g = el.getAttribute('data-group');
    if(g==='D') el.classList.toggle('on', state.showD);
    else el.classList.toggle('on', state.groups.has(g));
  });
  const f = plans.filter(pass).sort(sortFn);
  const stat = $('#stat');
  stat.innerHTML = `筛选结果 <b>${f.length}</b> / ${plans.length} 条　·　★优选 ${f.filter(p=>p.star).length} 条` + (state.showD?`　·　含 D 组 ${f.filter(p=>p.group==='D').length} 条`:`　·　<span class="muted">D 组（绕路 ${counts.D||0} 条）已折叠，勾“显示 D 组”可看</span>`);
  const tb = $('#tbody');
  if(!f.length){ tb.innerHTML = `<tr><td colspan="9" class="empty">没有符合条件的方案。放宽价格/到达时刻/等待时间，或勾上 D 组试试。</td></tr>`; return; }
  let htmls = [];
  f.forEach(p=>{
    const open = state.open.has(p._i);
    htmls.push(`<tr class="main ${open?'open':''}" onclick="window.__toggle(${p._i})">
      <td class="num">${p.star?'<span class="star-mark">★</span>':'<span class="muted">'+p._i+'</span>'}</td>
      <td><span class="gtag g-${esc(p.group)}">${esc(p.group)}</span></td>
      <td class="route">${routeHtml(p)}<div style="margin-top:3px">${tagsHtml(p)}</div></td>
      <td class="num">${p.transfers}换</td>
      <td class="num">${esc(p.arrive_str)}</td>
      <td class="num"><b>${priceText(p)}</b></td>
      <td class="num hide-sm">${fmtWait(p.max_wait)||'—'}</td>
      <td class="num hide-sm">${esc((p.legs.find(l=>l.night)||{}).seat||'—')}</td>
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

function bind(){
  // 组 chips
  document.querySelectorAll('[data-group]').forEach(el=>{
    el.addEventListener('click',()=>{
      const g = el.getAttribute('data-group');
      if(g==='D'){ state.showD = !state.showD; if(state.showD) state.groups.add('D'); else state.groups.delete('D'); }
      else { if(state.groups.has(g)) state.groups.delete(g); else state.groups.add(g); }
      render();
    });
  });
  $('#q').addEventListener('input',e=>{ state.q=e.target.value; render(); });
  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); });
  $('#minP').addEventListener('input',e=>{ state.minP=e.target.value; render(); });
  $('#maxP').addEventListener('input',e=>{ state.maxP=e.target.value; render(); });
  $('#arriveBy').addEventListener('change',e=>{ state.arriveBy=e.target.value; render(); });
  $('#maxWait').addEventListener('change',e=>{ state.maxWait=e.target.value; render(); });
  $('#sleeperOnly').addEventListener('change',e=>{ state.sleeperOnly=e.target.checked; render(); });
  $('#hideSold').addEventListener('change',e=>{ state.hideSold=e.target.checked; render(); });
  $('#hideOver').addEventListener('change',e=>{ state.hideOver=e.target.checked; render(); });
  $('#sort').addEventListener('change',e=>{ state.sort=e.target.value; render(); });
  $('#reset').addEventListener('click',()=>{
    state.q='';state.groups=new Set(['直达','A','B','C']);state.from='';state.minP='';state.maxP='';state.arriveBy='';state.maxWait='';state.sleeperOnly=false;state.hideSold=false;state.hideOver=false;state.showD=false;state.sort='star';state.open=new Set();
    $('#q').value='';$('#from').value='';$('#minP').value='';$('#maxP').value='';$('#arriveBy').value='';$('#maxWait').value='';$('#sleeperOnly').checked=false;$('#hideSold').checked=false;$('#hideOver').checked=false;$('#sort').value='star';
    render();
  });
  document.querySelectorAll('[data-facet]').forEach(el=>{
    el.addEventListener('click',()=>{ const s=el.getAttribute('data-facet'); state.q = (state.q===s?'':s); $('#q').value=state.q; render(); });
  });
}

function init(){
  $('#from').innerHTML = '<option value="">全部出发站</option>' + froms.map(s=>`<option value="${esc(s)}">${esc(s)}</option>`).join('');
  const facets = $('#facets');
  facets.innerHTML = vias.map(([s,n])=>`<span class="chip" data-facet="${esc(s)}">${esc(s)} <span class="n">${n}</span></span>`).join('');
  const c = counts;
  ['直达','A','B','C','D'].forEach(g=>{ const el=document.querySelector(`[data-group="${g}"] .n`); if(el) el.textContent = c[g]||0; });
  const cards = $('#cards');
  if(cards){
    const total = plans.length, stars = plans.filter(p=>p.star).length, sold = plans.filter(p=>p.legs.some(l=>l.avail===false)).length, over = plans.filter(p=>p.over_budget).length;
    const item = (label, val, hint) => `<div class="card"><b>${val}</b><span>${label}${hint?' · '+hint:''}</span></div>`;
    cards.innerHTML = item('可行链总数', total, '一条不删') + item('★优选', stars, '每组前几条') + item('A 组 1 换乘', c.A||0) + item('B 组 2 换乘', c.B||0) + item('含无票段', sold, '可勾选隐藏') + item('超预算', over, '只打标不删') + item('D 组绕路', c.D||0, '默认折叠');
  }
  const sum = DATA.summary||{};
  document.title = `${sum.from||''}→${sum.to||''} 方案筛选器`;
  bind(); render();
}
window.__PLAN__ = DATA;
document.addEventListener('DOMContentLoaded',init);
})();
"""


def build_html(data: dict, plan_path: Path) -> str:
    s = data.get("summary", {})
    title = f"{s.get('from','')} → {s.get('to','')} 铁路方案筛选器"
    sub = (f"出发日 {s.get('date','')} ｜ 预算 {s.get('budget') if s.get('budget') is not None else '不限'} 元 ｜ "
           f"席别偏好 {s.get('berth','any')} ｜ 走廊容差 {s.get('detour_tol','-0.05')} ｜ "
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
      <button id="reset">重置筛选</button>
    </div>
    <div class="row">
      <label>关键词 <input id="q" type="text" placeholder="车次 / 站名，如 景德镇"></label>
      <label>出发站 <select id="from"></select></label>
      <label>总价 <input id="minP" type="number" min="0" step="1" placeholder="最低"> – <input id="maxP" type="number" min="0" step="1" placeholder="最高"> 元</label>
      <label>到达不晚于 <input id="arriveBy" type="time" value=""></label>
      <label>最长换乘等待
        <select id="maxWait">
          <option value="">不限</option><option value="60">≤1 小时</option><option value="90">≤1.5 小时</option>
          <option value="120">≤2 小时</option><option value="180">≤3 小时</option><option value="240">≤4 小时</option>
        </select>
      </label>
    </div>
    <div class="row">
      <label><input id="sleeperOnly" type="checkbox"> 只看夜车卧铺有余票</label>
      <label><input id="hideSold" type="checkbox"> 隐藏有段无票的方案</label>
      <label><input id="hideOver" type="checkbox"> 隐藏超预算的方案</label>
      <label>排序
        <select id="sort">
          <option value="star">★优选优先（默认）</option>
          <option value="arrive">到达最早</option>
          <option value="price">总价最低</option>
          <option value="wait">最长等待最短</option>
          <option value="transfers">换乘最少</option>
        </select>
      </label>
    </div>
    <div class="row" style="margin-top:2px">
      <span class="muted" style="font-size:12px">中转站速查（点一下＝按该站筛，再点取消）：</span>
      <div class="facet" id="facets"></div>
    </div>
    <div class="count" id="stat"></div>
  </div>

  <div class="panel" style="padding:0;overflow:auto">
    <table>
      <thead><tr>
        <th>★</th><th>组</th><th>行程（点一行看分段明细）</th><th>换乘</th><th>到达</th><th>合计(元)</th><th class="hide-sm">最长等待</th><th class="hide-sm">夜车席别</th>
      </tr></thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
  <div class="legend">说明：★＝组内优选（满足预算+卧铺 → 无无票段 → 到达早 → 换乘少 → 等待短 → 总价低，每组前几条）。
  A＝1 次换乘；B＝2 次（含到达端同城接驳，如 上海松江→上海南）；C＝3 次；D＝绕路（走廊投影 t&lt;容差，默认折叠不显示，勾选可看）。
  “·无票”＝该段区间席别无余票（仍可候补）；“超预算”只打标不删除。</div>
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
