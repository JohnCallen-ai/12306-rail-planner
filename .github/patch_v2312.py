from pathlib import Path
p = Path("scripts/report_html.py")
s = p.read_text("utf-8")
def rep(old, new):
    global s
    assert old in s, old[:70]
    s = s.replace(old, new, 1)

rep(""".sep{width:1px;height:20px;background:var(--line);margin:0 2px}
@media (max-width:760px){.hide-sm{display:none}.wrap{padding:10px 8px 48px}}""",
""".sep{width:1px;height:20px;background:var(--line);margin:0 2px}
.fbody.hide{display:none}
#toggleF{white-space:nowrap}
@media (max-width:760px){.hide-sm{display:none}.wrap{padding:10px 8px 48px}.filters{position:static;box-shadow:none}}""")

rep("""      <span class="sep"></span>
      <button id="reset">重置筛选</button>
    </div>

    <div class="row">
      <span class="grp">首段出发</span>""",
"""      <span class="sep"></span>
      <button id="toggleF">收起筛选</button>
      <button id="reset">重置筛选</button>
    </div>
    <div id="fbody">

    <div class="row">
      <span class="grp">首段出发</span>""")
rep("""      <div class="facet" id="facets"></div>
    </div>
    <div class="count" id="stat"></div>""",
"""      <div class="facet" id="facets"></div>
    </div>
    </div>
    <div class="count" id="stat"></div>""")

rep("""function bindTime(id, key){
  const el=$(id);
  el.addEventListener('input',e=>{ state[key]=e.target.value; render(); });
  el.addEventListener('change',e=>{ state[key]=e.target.value; render(); });
}""",
"""function blurEl(el){ try{ if(el && el.blur) el.blur(); }catch(e){} }   // 手机上收起时间选择器/键盘，让页面能滑回列表
function bindTime(id, key){
  const el=$(id);
  el.addEventListener('input',e=>{ state[key]=e.target.value; render(); });
  el.addEventListener('change',e=>{ state[key]=e.target.value; render(); blurEl(e.target); });
}""")

rep("""      const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
      state[k] = (String(state[k])===v) ? '' : v;
      syncInputs(); render();""",
"""      const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
      state[k] = (String(state[k])===v) ? '' : v;
      syncInputs(); render(); blurEl(document.activeElement);""")

rep("""  $('#q').addEventListener('input',e=>{ state.q=e.target.value; render(); });
  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); });
  $('#arriveMode').addEventListener('change',e=>{ state.arriveMode=e.target.value; render(); });""",
"""  $('#q').addEventListener('input',e=>{ state.q=e.target.value; render(); });
  $('#q').addEventListener('change',e=>{ blurEl(e.target); });
  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); blurEl(e.target); });
  $('#arriveMode').addEventListener('change',e=>{ state.arriveMode=e.target.value; render(); blurEl(e.target); });""")

rep("""  $('#durMax').addEventListener('change',e=>{ state.durMax=e.target.value; render(); });
  $('#maxWait').addEventListener('change',e=>{ state.maxWait=e.target.value; render(); });
  $('#berth').addEventListener('change',e=>{ state.berth=e.target.value; render(); });
  $('#minP').addEventListener('input',e=>{ state.priceMin=e.target.value; render(); });
  $('#maxP').addEventListener('input',e=>{ state.priceMax=e.target.value; render(); });
  $('#sort').addEventListener('change',e=>{ state.sort=e.target.value; render(); });
  $('#reset').addEventListener('click',reset);""",
"""  $('#durMax').addEventListener('change',e=>{ state.durMax=e.target.value; render(); blurEl(e.target); });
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
  $('#reset').addEventListener('click',reset);""")
p.write_text(s, "utf-8")
print("patched v2.3.2 OK")
