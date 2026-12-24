from pathlib import Path
p = Path("scripts/report_html.py")
s = p.read_text("utf-8")
def rep(old, new):
    global s
    assert old in s, old[:70]
    s = s.replace(old, new, 1)

rep("""  return Object.assign({_i:i, _dep:first?first.dep_abs:null, _night:night, _via:vias,
    _conn:(p.legs||[]).some(l=>l.src==='conn'), _dur:(first && p.arrive!=null)?p.arrive-first.dep_abs:null}, p);""",
"""  const last = p.legs && p.legs[p.legs.length-1];
  return Object.assign({_i:i, _dep:first?first.dep_abs:null, _night:night, _via:vias,
    _arr:(p.arrive_station || (last&&last.to) || ''),
    _conn:(p.legs||[]).some(l=>l.src==='conn'), _dur:(first && p.arrive!=null)?p.arrive-first.dep_abs:null}, p);""")

rep("""const state = Object.assign({q:'', groups:new Set(['直达','A','B','C']), showD:false,
  from:'', arriveMode:'', vias:new Set(), sort:'star', open:new Set()}, DEF);""",
"""const state = Object.assign({q:'', groups:new Set(['直达','A','B','C']), showD:false,
  from:'', to:'', arriveMode:'', vias:new Set(), sort:'star', open:new Set()}, DEF);""")

rep("""const froms = [...new Set(plans.map(p=>p.legs[0]&&p.legs[0].from).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));""",
"""const froms = [...new Set(plans.map(p=>p.legs[0]&&p.legs[0].from).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const fromCount = {}; plans.forEach(p=>{ const s=p.legs[0]&&p.legs[0].from; if(s) fromCount[s]=(fromCount[s]||0)+1; });
const tos = [...new Set(plans.map(p=>p._arr).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const toCount = {}; plans.forEach(p=>{ if(p._arr) toCount[p._arr]=(toCount[p._arr]||0)+1; });""")

rep("""  if(state.from && p.legs[0].from!==state.from) return false;""",
"""  if(state.from && p.legs[0].from!==state.from) return false;
  if(state.to && p._arr!==state.to) return false;""")

rep("""  $('#from').value=state.from; $('#arriveMode').value=state.arriveMode; $('#sort').value=state.sort;""",
"""  $('#from').value=state.from; $('#to').value=state.to; $('#arriveMode').value=state.arriveMode; $('#sort').value=state.sort;""")

rep("""  state.q=''; state.groups=new Set(['直达','A','B','C']); state.showD=false; state.from=''; state.arriveMode='';""",
"""  state.q=''; state.groups=new Set(['直达','A','B','C']); state.showD=false; state.from=''; state.to=''; state.arriveMode='';""")

rep("""  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); blurEl(e.target); });""",
"""  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); blurEl(e.target); });
  $('#to').addEventListener('change',e=>{ state.to=e.target.value; render(); blurEl(e.target); });""")

rep("""  $('#from').innerHTML = '<option value="">全部出发站</option>' + froms.map(s=>`<option value="${esc(s)}">${esc(s)}</option>`).join('');""",
"""  $('#from').innerHTML = '<option value="">全部始发站</option>' + froms.map(s=>`<option value="${esc(s)}">${esc(s)}（${fromCount[s]||0}）</option>`).join('');
  $('#to').innerHTML = '<option value="">全部到站</option>' + tos.map(s=>`<option value="${esc(s)}">${esc(s)}（${toCount[s]||0}）</option>`).join('');""")

rep("""      <label>出发站 <select id="from"></select></label>""",
"""      <label>始发站 <select id="from"></select></label>
      <label>到站 <select id="to"></select></label>""")
p.write_text(s, "utf-8")
print("patched v2.3.3 OK")
