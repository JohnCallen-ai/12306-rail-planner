#!/usr/bin/env python3
"""回归自测（离线、零网络、不写死任何真实城市/车次答案）。

用意：12306 时刻表天天变，把「景德镇北必须出现」「某车次某价」写成断言，
今天过明天挂，对别人换条线也用不上。这里只测**算法不变量**，用合成的小网络：

1. 到达端最后一公里：没有直达终到站的车，但「夜车到同城门户 + 早班接驳到终到站」
   必须被搜出来，且接驳占一次换乘额度（max_transfers=2 能出，=1 出不来）。
2. 单调性：换乘上限 1 ≤ 2 ≤ 3 的可行链集合必须逐级包含（放宽约束不能反而少方案）。
3. 完备性：和一份独立写的暴力枚举逐条比对，不许悄悄漏链。
4. 到达规则：当日到达必须 ≤ arrive-before；跨日到达按次日 arrive-before 算。
5. 绕路几何：走廊投影 t 在起点身后判绕路、前方不判；容差生效。
6. 席别余票别名：动卧的 一等卧↔软卧、二等卧↔硬卧 对应正确。

用法： python scripts/selftest.py
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rail  # noqa: E402


def edge(train: str, a: str, b: str, dep: int, arr: int, src: str = "front") -> dict:
    return {
        "train": train, "train_no": "T" + train, "from_st": a, "to_st": b,
        "dep": rail.fmt_min(dep), "arr": rail.fmt_min(arr),
        "dep_abs": dep, "arr_abs": arr, "seats": {}, "day": dep // 1440, "src": src,
    }


def keys(chains):
    return {tuple((e["train"], e["from_st"], e["to_st"]) for e in c) for c in chains}


def test_last_mile():
    """合成：甲→乙(前段) → 丙(同城门户，夜车跨零点) → 丁(终到站，早班接驳)"""
    edges = [
        edge("F1", "甲", "乙", 18 * 60 + 30, 19 * 60 + 30),
        edge("N1", "乙", "丙", 21 * 60, 24 * 60 + 6 * 60, "hit"),          # 21:00→次日06:00
        edge("C1", "丙", "丁", 24 * 60 + 6 * 60 + 30, 24 * 60 + 7 * 60, "conn"),  # 次日06:30→07:00
        # 只有把门户接驳算进链路，才能到“丁”；且它是 2 次换乘
    ]
    got2, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                     max_transfers=2, same_day_max=12 * 60)
    assert len(got2) == 1, f"最后一公里链路应恰好 1 条，实际 {len(got2)}"
    assert [e["train"] for e in got2[0]] == ["F1", "N1", "C1"]
    got1, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                     max_transfers=1, same_day_max=12 * 60)
    assert not got1, "接驳要占一次换乘：上限 1 时不应凑出 3 段链"
    # 换乘余量不够（衔接只留 10 分钟）也判不可行
    edges[2]["dep_abs"] = 24 * 60 + 6 * 60 + 10
    got_tight, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                         max_transfers=2, same_day_max=12 * 60)
    assert not got_tight, "换乘余量 30 分钟没满足，不应出链"
    print("PASS 1 到达端最后一公里（含换乘额度、换乘余量）")


def test_monotonic():
    edges = [
        edge("F1", "甲", "乙", 18 * 60 + 30, 19 * 60 + 30),
        edge("F2", "甲", "丙", 19 * 60, 19 * 60 + 40),
        edge("N1", "乙", "丙", 21 * 60, 24 * 60 + 6 * 60, "hit"),
        edge("N2", "丙", "丁", 20 * 60, 24 * 60 + 5 * 60 + 50, "hit"),
        edge("C1", "丙", "丁", 24 * 60 + 6 * 60 + 30, 24 * 60 + 7 * 60, "conn"),
        edge("H1", "乙", "丁", 22 * 60, 24 * 60 + 7 * 60, "hit"),
    ]
    res = {}
    for n in (1, 2, 3):
        got, truncated = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                                max_transfers=n, same_day_max=12 * 60)
        assert not truncated
        res[n] = keys(got)
    assert res[1] <= res[2] <= res[3], f"换乘上限放宽后集合应只增不减：{[len(res[i]) for i in (1,2,3)]}"
    assert res[1] and res[2], "样例应至少各有一条可行链"
    print(f"PASS 2 单调性（1换 {len(res[1])} 条 ⊆ 2换 {len(res[2])} 条 ⊆ 3换 {len(res[3])} 条）")


def _brute(edges, start, accept, after, deadline, margin, max_transfers, same_day_max):
    """独立暴力枚举：按边序列的笛卡尔积逐个验，不复用被测代码的 DFS 剪枝。"""
    out = set()
    n = max_transfers + 1
    for L in range(1, n + 1):
        for combo in itertools.product(edges, repeat=L):
            if len({(e["train"], e["from_st"], e["to_st"]) for e in combo}) != L:
                continue
            if combo[0]["from_st"] != start:
                continue
            nodes = [combo[0]["from_st"]] + [e["to_st"] for e in combo]
            if len(set(nodes)) != len(nodes):   # 不走重复站（含自环）
                continue
            ok = True
            for i, e in enumerate(combo):
                if i == 0:
                    if e["dep_abs"] < after:
                        ok = False
                        break
                else:
                    if e["from_st"] != combo[i - 1]["to_st"] or e["dep_abs"] < combo[i - 1]["arr_abs"] + margin:
                        ok = False
                        break
            if not ok:
                continue
            if combo[-1]["to_st"] not in accept or combo[-1]["arr_abs"] > deadline:
                continue
            a = combo[-1]["arr_abs"]
            if not (a >= 1440 or a <= same_day_max):
                continue
            out.add(tuple((e["train"], e["from_st"], e["to_st"]) for e in combo))
    return out


def test_completeness():
    edges = [
        edge("F1", "甲", "乙", 18 * 60 + 30, 19 * 60 + 30),
        edge("F2", "甲", "丙", 19 * 60, 19 * 60 + 40),
        edge("F3", "甲", "丁", 18 * 60 + 40, 22 * 60 + 28),          # 当日 22:28 到 → 应被到达规则拒
        edge("N1", "乙", "丙", 21 * 60, 24 * 60 + 6 * 60, "hit"),
        edge("N2", "丙", "戊", 20 * 60, 24 * 60 + 5 * 60 + 50, "hit"),
        edge("N3", "乙", "丁", 22 * 60, 24 * 60 + 7 * 60, "hit"),
        edge("C1", "丙", "丁", 24 * 60 + 6 * 60 + 30, 24 * 60 + 7 * 60, "conn"),
        edge("C2", "戊", "丙", 24 * 60 + 6 * 60, 24 * 60 + 6 * 60 + 20, "conn"),
        edge("X1", "乙", "乙", 20 * 60, 20 * 60 + 10),               # 自环，不许走
    ]
    got, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                   max_transfers=3, same_day_max=12 * 60)
    mine = keys(got)
    ref = _brute(edges, "甲", {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30, 3, 12 * 60)
    assert mine == ref, f"枚举结果和暴力枚举不一致：多 {mine - ref} / 少 {ref - mine}"
    assert ("F3", "甲", "丁") not in {k[0] for k in mine}, "当日 22:28 到不应算‘次日 12:00 前到’"
    assert mine, "样例应有可行链"
    print(f"PASS 3 完备性：与暴力枚举 {len(ref)} 条逐条一致（含自环拦截、当日到达拦截）")


def test_detour():
    O, D = (115.86, 28.69), (121.48, 31.24)
    dx, dy = D[0] - O[0], D[1] - O[1]
    behind = (O[0] - dx * 0.3, O[1] - dy * 0.3)
    mid = (O[0] + dx * 0.5, O[1] + dy * 0.5)
    beyond = (O[0] + dx * 1.2, O[1] + dy * 1.2)
    assert rail.corridor_t(O, D, behind) < -0.05
    assert abs(rail.corridor_t(O, D, mid) - 0.5) < 1e-6
    assert rail.corridor_t(O, D, beyond) > 1
    # 容差：微微偏后（t=-0.02）不应判绕路（容差 -0.05）
    slight = (O[0] - dx * 0.02, O[1] - dy * 0.02)
    t = rail.corridor_t(O, D, slight)
    assert -0.05 < t < 0, t
    print("PASS 4 绕路几何：起点身后判绕路、前方/微偏不判、容差生效")


def test_misc():
    seats = {"软卧": "有", "硬卧": "无"}
    assert rail.seat_avail(seats, "一等卧") is True     # 动卧 一等卧 ↔ 软卧
    assert rail.seat_avail(seats, "二等卧") is False    # 动卧 二等卧 ↔ 硬卧
    assert rail.seat_avail(seats, "硬座") is None       # 余票串里没有该席别 → 未知
    assert rail.seat_avail({"硬座": "无"}, "硬座") is False
    # 跨零点累计：21:54 开 → 次日 06:14 到 = 508 分钟
    stops = [
        {"station_name": "A", "arrive_time": "21:49", "start_time": "21:54"},
        {"station_name": "B", "arrive_time": "23:59", "start_time": "00:04"},
        {"station_name": "C", "arrive_time": "06:14", "start_time": "06:14"},
    ]
    seq = rail._seq_minutes(stops)
    assert seq[-1][0] - seq[0][1] == 500, seq
    print("PASS 5 席别余票别名 / 跨零点经停时间累计")


def test_report_filter_rules():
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
    print("\n全部通过（离线自测，不依赖 12306，不写死任何真实城市答案）")