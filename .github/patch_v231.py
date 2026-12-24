from pathlib import Path

def rep(path, old, new):
    p = Path(path)
    s = p.read_text("utf-8")
    assert old in s, (path, old[:60])
    p.write_text(s.replace(old, new, 1), "utf-8")

rep("scripts/rail.py",
'''        summary = {"file": str(gpath), "date": date, "from": meta["from"], "to": meta["to"],
                   "counts": counts, "total": len(plans), "budget": args.budget, "berth": args.berth,
                   "detour_tol": tol, "show_detour": bool(args.show_detour)}''',
'''        summary = {"file": str(gpath), "date": date, "from": meta["from"], "to": meta["to"],
                   "after": meta.get("after"), "arrive_before": meta.get("arrive_before"),
                   "max_transfers": max_tr, "counts": counts, "total": len(plans), "budget": args.budget,
                   "berth": args.berth, "detour_tol": tol, "show_detour": bool(args.show_detour)}''')

rep("scripts/selftest.py",
'''if __name__ == "__main__":
    test_last_mile()
    test_monotonic()
    test_completeness()
    test_detour()
    test_misc()
''',
'''def test_report_filter_rules():
    """筛选器时间口径：首段/夜车出发按出发日 00:00 起算；到达按“当日≤时刻 或 跨日≤次日时刻”。"""
    import report_html as rep
    assert rep.hm("20:00") == 1200 and rep.hm("19:30") == 1170 and rep.hm("") is None
    # 出发窗口：≥20:00 含 20:00 与次日 00:30（夜车跨零点发车，绝对分钟 1470）
    assert rep.dep_ok(20 * 60, "20:00", None) is True
    assert rep.dep_ok(19 * 60 + 59, "20:00", None) is False
    assert rep.dep_ok(24 * 60 + 30, "20:00", None) is True
    assert rep.dep_ok(24 * 60 + 30, None, "23:00") is False   # ≤23:00 只认当日 23:00 前发车
    assert rep.dep_ok(22 * 60, "20:00", "23:00") is True
    # 到达不晚于 12:00：当日 11:00 可、当日 22:00 不可（不能把白天到的算成次日 12 点前到）、次日 10:00 可、次日 13:00 不可
    assert rep.arrive_ok(11 * 60, 12 * 60) is True
    assert rep.arrive_ok(22 * 60, 12 * 60) is False
    assert rep.arrive_ok(24 * 60 + 10 * 60, 12 * 60) is True
    assert rep.arrive_ok(24 * 60 + 13 * 60, 12 * 60) is False
    print("PASS 6 筛选器时间口径（首段/夜车出发窗口、到达按日判断）")


if __name__ == "__main__":
    test_last_mile()
    test_monotonic()
    test_completeness()
    test_detour()
    test_misc()
    test_report_filter_rules()
''')

rep("SKILL.md",
'''# 4e. 方案筛选器（交付用，推荐）：plan JSON → 单文件 HTML，勾选/滑条即时筛 1000+ 条
python scripts/report_html.py --date 2027-01-07 --to 上海南 --out 方案筛选器.html''',
'''# 4e. 方案筛选器（交付用，推荐）：plan JSON → 单文件 HTML，勾选/滑条即时筛 1000+ 条
python scripts/report_html.py --date 2027-01-07 --to 上海南 --out 方案筛选器.html
#     v2.3.1 时间口径：首段出发≥/≤（chips 18/19/20/21/22 点 + 自定义时间）、夜车发车≥/≤/只看零点后发车、
#     到达不晚于（按日判断：当日≤时刻 或 跨日≤次日时刻）、只看次日到达、全程耗时上限；
#     打开即带入 plan summary 里的 after / arrive_before 约束，可改可清；另有只看★、出发站、到达方式（含/不含接驳）、
#     夜车席别、价格区间、最长等待、卧铺余票、隐藏无票/超预算、关键词、经某站换乘（独立筛选，含接驳标记）、10 种排序''')

rep("SKILL.md",
"（离线可用，组/关键词/中转站/价格/到达/等待/卧铺/无票/超预算/排序全在页面上即时筛，点行看分段、复制文本）",
"（离线可用；时间筛选：首段出发/夜车发车 ≥≤、到达不晚于按日判断、全程耗时；组/只看★/关键词/经某站换乘/出发站/到达方式/夜车席别/价格/等待/卧铺/无票/超预算/10 种排序全在页面上即时筛，点行看分段、复制文本）")

rep("README.md",
"顶部按组点选（D 绕路默认折叠）、关键词/中转站速查（点“景德镇北 30”直接筛出 30 条）、出发站、价格区间、到达不晚于、最长等待、只看卧铺有余票、隐藏无票段、隐藏超预算、五种排序；点一行展开分段明细，可一键复制方案文本。1061 条也不用翻表。",
"**时间筛选最全**：首段出发 ≥/≤（chips 18/19/20/21/22 点 + 任意自定义时刻）、夜车发车 ≥/≤（+只看零点后发车）、到达不晚于（按日判断：当日 ≤ 时刻或跨日 ≤ 次日时刻）、只看次日到达、全程耗时上限；打开即带入 `plan` 记录的原约束（如 18:00 后发车 / 次日 12:00 前到）。其余：按组点选（D 绕路默认折叠）、只看★、关键词/经某站换乘（独立筛选，点“景德镇北 30”直接筛出 30 条，门户标“接驳”）、出发站、到达方式（含/不含同城接驳）、夜车席别、价格区间、最长等待、只看卧铺有余票、隐藏无票段、隐藏超预算、10 种排序（含出发/夜车发车早晚、总耗时）；点一行展开分段明细，可一键复制方案文本。1061 条也不用翻表。")

rep("变更说明-v2.3.md",
"| `scripts/report_html.py` | **新增**：plan JSON → 单文件 HTML 方案筛选器（离线、无外部依赖）；`--no-price` 的 plan 另存 `_no-price.json`，不再覆盖已计价结果 |",
"| `scripts/report_html.py` | **新增**：plan JSON → 单文件 HTML 方案筛选器（离线、无外部依赖）；**v2.3.1** 补时间筛选（首段出发≥≤/夜车发车≥≤/只看零点后/加入到达按日判断修正/只看次日到达/全程耗时）、只看★、经某站换乘独立筛、出发站、到达方式、夜车席别、10 种排序、表格加出发/夜车列、动态计数；`plan` summary 记入 after/arrive_before/max_transfers 供筛选器默认带入；`--no-price` 的 plan 另存 `_no-price.json`，不再覆盖已计价结果 |")

rep("变更说明-v2.3.md",
"## 已知边界",
"""## v2.3.1 增补（筛选器时间维度）

- `rail.py plan`：summary 增加 `after` / `arrive_before` / `max_transfers` 字段。
- `report_html.py`：`hm()`、`arrive_ok()`、`dep_ok()` 与页面 JS 同口径，可被 `selftest.py` 单测。
  - 首段出发＝第 1 段 dep_abs；夜车发车＝night=true 段 dep_abs（都从出发日 00:00 起算，次日凌晨发车为 +1）。
  - 到达不晚于：修正旧版“当日 22:00 到也算次日 12:00 前到”的 bug。
  - 中转站从关键词里拆出为独立筛选项，支持多选（AND），接驳门户自动标“接驳”。
- `selftest.py`：新增 PASS 6 筛选器时间口径测试。

## 已知边界""")
print("patched OK")
