#!/usr/bin/env python3
"""回归自测（离线、零网络、不写死任何真实城市/车次答案）。

用意：12306 时刻表天天变，把「景德镇北必须出现」「某车次某价」写成断言，
今天过明天挂，对别人换条线也用不上。这里只测**算法不变量**，用合成的小网络：

1. 到达端最后一公里：没有直达终到站的车，但「夜车到同城门户 + 早班接驳到终到站」
   必须被搜出来，且接驳占一次换乘额度（max_transfers=2 能出，=1 出不来）。
2. 单调性：换乘上限 1 ≤ 2 ≤ 3 的可行链集合必须逐级包含（放宽约束不能反而少方案）。
3. 完备性：和一份独立写的暴力枚举逐条比对，不许悄悄漏链。
4. 到达规则：按绝对分钟判断 <= 次日 arrive-before（当日 22:28 也算）；只有 overnight=True 才强制跨日。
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
                                     max_transfers=2)
    assert len(got2) == 1, f"最后一公里链路应恰好 1 条，实际 {len(got2)}"
    assert [e["train"] for e in got2[0]] == ["F1", "N1", "C1"]
    got1, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                     max_transfers=1)
    assert not got1, "接驳要占一次换乘：上限 1 时不应凑出 3 段链"
    # 换乘余量不够（衔接只留 10 分钟）也判不可行
    edges[2]["dep_abs"] = 24 * 60 + 6 * 60 + 10
    got_tight, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                         max_transfers=2)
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
                                                max_transfers=n)
        assert not truncated
        res[n] = keys(got)
    assert res[1] <= res[2] <= res[3], f"换乘上限放宽后集合应只增不减：{[len(res[i]) for i in (1,2,3)]}"
    assert res[1] and res[2], "样例应至少各有一条可行链"
    print(f"PASS 2 单调性（1换 {len(res[1])} 条 ⊆ 2换 {len(res[2])} 条 ⊆ 3换 {len(res[3])} 条）")


def _brute(edges, start, accept, after, deadline, margin, max_transfers, overnight=False):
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
            if overnight and a < 1440:
                continue
            out.add(tuple((e["train"], e["from_st"], e["to_st"]) for e in combo))
    return out


def test_completeness():
    edges = [
        edge("F1", "甲", "乙", 18 * 60 + 30, 19 * 60 + 30),
        edge("F2", "甲", "丙", 19 * 60, 19 * 60 + 40),
        edge("F3", "甲", "丁", 18 * 60 + 40, 22 * 60 + 28),          # 当日 22:28 到 → 早于次日12:00，应保留
        edge("N1", "乙", "丙", 21 * 60, 24 * 60 + 6 * 60, "hit"),
        edge("N2", "丙", "戊", 20 * 60, 24 * 60 + 5 * 60 + 50, "hit"),
        edge("N3", "乙", "丁", 22 * 60, 24 * 60 + 7 * 60, "hit"),
        edge("C1", "丙", "丁", 24 * 60 + 6 * 60 + 30, 24 * 60 + 7 * 60, "conn"),
        edge("C2", "戊", "丙", 24 * 60 + 6 * 60, 24 * 60 + 6 * 60 + 20, "conn"),
        edge("X1", "乙", "乙", 20 * 60, 20 * 60 + 10),               # 自环，不许走
    ]
    got, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30,
                                   max_transfers=3)
    mine = keys(got)
    ref = _brute(edges, "甲", {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30, 3)
    assert mine == ref, f"枚举结果和暴力枚举不一致：多 {mine - ref} / 少 {ref - mine}"
    assert ("F3", "甲", "丁") in {k[0] for k in mine}, "当日 22:28 到早于次日 12:00，不应被误杀"
    assert mine, "样例应有可行链"
    print(f"PASS 3 完备性：与暴力枚举 {len(ref)} 条逐条一致（含自环拦截、当日 22:28 保留）")


def test_arrival_semantics():
    """到达口径：默认‘不晚于次日 12:00’包含当日 22:28；overnight=True 才强制跨日。"""
    edges = [
        edge("D1", "甲", "丁", 18 * 60 + 40, 22 * 60 + 28, "direct"),  # 当日 22:28
        edge("D2", "甲", "丁", 8 * 60 + 3, 12 * 60 + 10, "direct"),   # 当日 12:10
        edge("N1", "甲", "丁", 21 * 60, 24 * 60 + 6 * 60, "direct"),  # 次日 06:00
    ]
    got, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30, 2)
    k = {x[0] for x in keys(got)}
    assert ("D1", "甲", "丁") in k, "当日 22:28 必须保留"
    assert ("N1", "甲", "丁") in k, "次日 06:00 必须保留"
    assert ("D2", "甲", "丁") not in k, "08:03 出发不满足 18:00 后"
    got_day, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 8 * 60, 24 * 60 + 12 * 60, 30, 2)
    assert ("D2", "甲", "丁") in {x[0] for x in keys(got_day)}, "当日 12:10 也早于次日 12:00，应保留"
    got_ov, _ = rail.enumerate_chains(edges, {"甲"}, {"丁"}, 18 * 60, 24 * 60 + 12 * 60, 30, 2,
                                      overnight=True)
    assert {x[0] for x in keys(got_ov)} == {("N1", "甲", "丁")}, "overnight=True 只留跨日到达"
    print("PASS 3b 到达口径：默认含当日 22:28，overnight 才只留跨日")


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


def test_report_mobile_structure():
    """筛选器包含手机端车票卡片容器、底部筛选抽屉与内嵌票面底图。"""
    import report_html as rep
    data = {"summary": {"from": "甲", "to": "乙", "date": "2027-01-08", "after": "18:00",
                        "arrive_before": "12:00", "max_transfers": 2, "counts": {}, "total": 0,
                        "budget": None, "berth": "any"},
            "plans": []}
    h = rep.build_html(data, Path("x.json"))
    assert 'id="mobileList"' in h and 'id="filterPanel"' in h and 'id="openFilter"' in h
    assert 'viewport-fit=cover' in h and '--ticket-bg' in h
    print("PASS 6b 手机端车票卡片结构：容器、筛选抽屉、内嵌底图齐备")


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
    # 到达不晚于次日 12:00：当日 11:00/22:00 都算（都早于次日 12:00），次日 10:00 可、次日 13:00 不可
    assert rep.arrive_ok(11 * 60, 12 * 60) is True
    assert rep.arrive_ok(22 * 60, 12 * 60) is True
    assert rep.arrive_ok(24 * 60 + 10 * 60, 12 * 60) is True
    assert rep.arrive_ok(24 * 60 + 13 * 60, 12 * 60) is False
    print("PASS 6 筛选器时间口径（首段/夜车出发窗口、到达不晚于次日）")


def test_trip_merge_invariants():
    """车次归并：同车多枢纽合并为一个车次对象，segments 不丢、重复项幂等、站索引可直接复用。"""
    import trip_fetch as tf
    rows = [
        {"train": "T1", "train_no": "N1", "from_station": "甲", "from_code": "A", "to_station": "终", "to_code": "Z",
         "depart": "08:00", "arrive": "09:00", "from_no": "01", "to_no": "05", "duration": "01:00",
         "seat_types": "O", "seats": {"二等座": "有"}},
        {"train": "T1", "train_no": "N1", "from_station": "乙", "from_code": "B", "to_station": "终", "to_code": "Z",
         "depart": "08:30", "arrive": "09:00", "from_no": "02", "to_no": "05", "duration": "00:30",
         "seat_types": "O", "seats": {"二等座": "有"}},
        {"train": "T1", "train_no": "N1", "from_station": "甲", "from_code": "A", "to_station": "终", "to_code": "Z",
         "depart": "08:00", "arrive": "09:00", "from_no": "01", "to_no": "05", "duration": "01:00",
         "seat_types": "O", "seats": {"二等座": "有"}},
        {"train": "T2", "train_no": "N2", "from_station": "甲", "from_code": "A", "to_station": "终", "to_code": "Z",
         "depart": "10:00", "arrive": "11:00", "from_no": "01", "to_no": "03", "duration": "01:00",
         "seat_types": "O", "seats": {"二等座": "有"}},
    ]
    trips = tf.merge_hub_rows(rows)
    assert len(trips) == 2 and set(trips["N1"]["hubs"]) == {"甲", "乙"}
    assert len(trips["N1"]["segments"]) == 2          # 同车不同枢纽时刻都保留，重复记录只留一条
    idx = tf.build_index(trips)
    assert [x["train"] for x in idx["甲"]] == ["T1", "T2"]
    assert [x["train"] for x in idx["乙"]] == ["T1"]
    assert trips == tf.merge_hub_rows(rows)           # 幂等
    print("PASS 7 车次归并：多枢纽合并、segments 不丢、重复幂等、站索引可复用")


def test_station_board_dedupe_and_emu():
    """车站表：必须先筛当日开行再去重，不能用停运记录覆盖当日开行；动车按车型判定。"""
    import station_fetch as sf
    rows = [
        # 同一 trainIndex 的停运记录排在前面，当日开行记录排在后面
        {"trainIndex": 1, "trainNumber": "K1", "stationName": "甲", "arrivalTime": "09:00",
         "departureTime": "09:05", "beginStationName": "A", "endStationName": "B", "outOfDateFlag": 2},
        {"trainIndex": 1, "trainNumber": "K1", "stationName": "甲", "arrivalTime": "09:00",
         "departureTime": "09:05", "beginStationName": "A", "endStationName": "B", "outOfDateFlag": 0},
        # 重复的当日开行行（同 trainIndex）只留一条
        {"trainIndex": 1, "trainNumber": "K1", "stationName": "甲", "arrivalTime": "09:00",
         "departureTime": "09:05", "beginStationName": "A", "endStationName": "B", "outOfDateFlag": 0},
        # 同车次同站同时刻但不同 trainIndex：不同交路，保留
        {"trainIndex": 2, "trainNumber": "K1", "stationName": "甲", "arrivalTime": "09:00",
         "departureTime": "09:05", "beginStationName": "A", "endStationName": "B", "outOfDateFlag": 0},
        {"trainIndex": 3, "trainNumber": "K2", "stationName": "甲", "arrivalTime": "10:00",
         "departureTime": "10:05", "beginStationName": "A", "endStationName": "B", "outOfDateFlag": 3},
    ]
    run = sf.filter_running_rows(rows)
    assert len(run) == 2 and {r["trainIndex"] for r in run} == {1, 2}, run
    assert all(r["outOfDateFlag"] == 0 for r in run)

    assert sf.is_emu({"train_type": "高速", "cr_type": 0}) is True       # 2026 新编号：K/T/X 也可能是高速
    assert sf.is_emu({"train_type": "高速动车", "cr_type": 0}) is True
    assert sf.is_emu({"train_type": "动车", "cr_type": 0}) is True
    assert sf.is_emu({"train_type": "市域", "cr_type": 0}) is False
    assert sf.is_emu({"train_type": "新空调特快", "cr_type": 1}) is False
    print("PASS 8 车站表：先筛开行再去重、不同 trainIndex 保留、动车按车型判定")


def test_station_route_parse():
    """经停解析：跨零点按日累加；同名站按到发时刻消歧。"""
    import station_fetch as sf
    raw = [
        {"stationName": "甲", "arrivalTime": None, "departureTime": "23:40"},
        {"stationName": "乙", "arrivalTime": "23:55", "departureTime": "00:05"},
        {"stationName": "丙", "arrivalTime": "06:10", "departureTime": None},
    ]
    stops = sf.parse_route(raw)
    assert stops[0]["dep_abs"] == 23 * 60 + 40
    assert stops[1]["arr_abs"] == 23 * 60 + 55 and stops[1]["dep_abs"] == 24 * 60 + 5
    assert stops[2]["arr_abs"] == 24 * 60 + 6 * 60 + 10
    hit = sf._stop_match(stops, "乙", "00:05", "depart")
    assert hit and hit[0] == 1
    assert sf._stop_match(stops, "不存在", None, "arrive") is None
    print("PASS 9 经停解析：跨零点日序、同名站按时刻消歧")


def test_one_transfer_join_invariants():
    """一次换乘拼接：等待 >= margin、到达 <= deadline、不坐同一趟车、不重复候选。"""
    import station_fetch as sf
    first_by_hub = {
        "枢纽": [
            {"first_train": "A1", "first_station_train": "A1", "first_from": "甲",
             "first_depart": "08:00", "first_depart_abs": 480,
             "first_arrive": "09:00", "first_arrive_abs": 540, "hub": "枢纽",
             "first_origin": "甲", "first_terminal": "乙", "first_train_type": "高速", "first_cr_type": 0},
            {"first_train": "A2", "first_station_train": "A2", "first_from": "甲",
             "first_depart": "08:10", "first_depart_abs": 490,
             "first_arrive": "09:20", "first_arrive_abs": 560, "hub": "枢纽",
             "first_origin": "甲", "first_terminal": "乙", "first_train_type": "高速", "first_cr_type": 0},
        ]
    }
    second_by_hub = {
        "枢纽": [
            {"second_train": "B1", "second_station_train": "B1", "second_from": "枢纽",
             "second_depart": "09:20", "second_depart_abs": 560, "second_to": "终",
             "second_arrive": "11:00", "second_arrive_abs": 660, "second_dest_day": 0,
             "second_origin": "枢纽", "second_terminal": "终", "second_train_type": "高速", "second_cr_type": 0},
            {"second_train": "A1", "second_station_train": "A1", "second_from": "枢纽",
             "second_depart": "09:40", "second_depart_abs": 580, "second_to": "终",
             "second_arrive": "11:20", "second_arrive_abs": 680, "second_dest_day": 0,
             "second_origin": "枢纽", "second_terminal": "终", "second_train_type": "高速", "second_cr_type": 0},
            {"second_train": "B2", "second_station_train": "B2", "second_from": "枢纽",
             "second_depart": "09:55", "second_depart_abs": 595, "second_to": "终",
             "second_arrive": "11:50", "second_arrive_abs": 710, "second_dest_day": 0,
             "second_origin": "枢纽", "second_terminal": "终", "second_train_type": "高速", "second_cr_type": 0},
        ]
    }
    got = sf.join_one_transfer(first_by_hub, second_by_hub, margin=30, deadline_abs=720)
    pairs = {(c["first"]["first_train"], c["second"]["second_train"]) for c in got["candidates"]}
    # A1 到 09:00 → 只能接 09:40/09:55（09:20 等待仅 20 分，不够 30）
    assert ("A1", "B1") not in pairs, pairs
    assert ("A1", "A1") not in pairs, "不能同车换乘"
    assert ("A1", "B2") in pairs, pairs
    # A2 到 09:20 → 接 09:55（等待 35 分）；B1 09:20 等待 0 分，不应出现
    assert ("A2", "B2") in pairs, pairs
    assert ("A2", "B1") not in pairs, pairs
    # 候选唯一
    keys = [(c["first"]["first_train"], c["hub"], c["second"]["second_train"],
             c["second"]["second_to"], c["second"]["second_arrive_abs"]) for c in got["candidates"]]
    assert len(keys) == len(set(keys))
    print("PASS 10 一次换乘拼接：等待余量、到达时限、禁止同车、候选去重")


if __name__ == "__main__":
    test_last_mile()
    test_monotonic()
    test_completeness()
    test_arrival_semantics()
    test_detour()
    test_misc()
    test_report_mobile_structure()
    test_report_filter_rules()
    test_trip_merge_invariants()
    test_station_board_dedupe_and_emu()
    test_station_route_parse()
    test_one_transfer_join_invariants()
    print("\n全部通过（离线自测，不依赖 12306，不写死任何真实城市答案）")