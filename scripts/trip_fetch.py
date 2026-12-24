#!/usr/bin/env python3
"""车次级（trip-centric）抓取与归并。

解决 12306 取数里的两个工程问题：
1. 多个枢纽 → 同一终到站的查询会反复返回同一趟车。本模块把每次查询结果只当作
   “这趟车在某个枢纽的上车记录”，按 (train_no, train) 归并成唯一车次对象；
   经停/票价按车次/区间去重，后续只查一次。
2. gateway/scan 的批量查询可并发（--workers），并保留确定性顺序。

零第三方依赖。可直接作为库被其他脚本 import，也可命令行运行：

    # 1) 从一组枢纽并发抓取并归并（会读写 rail 的缓存）
    python trip_fetch.py fetch --date 2027-01-07 --to 南昌 \
        --hubs 杭州东,金华,上饶,鹰潭北 --workers 4 --stops --out trips.json

    # 2) 只读本地缓存归并（离线，不访问 12306）
    python trip_fetch.py merge --date 2027-01-07 --to 南昌 --cache-only --out trips.json

    # 3) 同一批枢纽串行 vs 并发实测（--no-cache 强制真联网；小批量用）
    python trip_fetch.py bench --date 2027-01-08 --to 南昌 \
        --hubs 杭州东,金华,上饶,鹰潭北,义乌,诸暨 --workers 4
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rail  # noqa: E402


def _load_station_context():
    # 只读站名表（缓存存在就不联网），离线 merge 也能跑
    c = rail.Client()
    stations = rail.load_stations(c)
    code2name = {s["code"]: s["name"] for s in stations}
    return stations, code2name


def _resolve_hubs(stations, raw_hubs: list[str]) -> tuple[list[dict], list[str]]:
    hubs, errors = [], []
    seen = set()
    for h in raw_hubs:
        h = h.strip()
        if not h:
            continue
        try:
            st = rail.resolve_station(stations, h)
        except SystemExit as e:
            errors.append(f"{h}: {str(e).splitlines()[0]}")
            continue
        if st["code"] in seen:
            continue
        seen.add(st["code"])
        hubs.append({"name": st["name"], "code": st["code"]})
    return hubs, errors


def merge_hub_rows(rows: list[dict]) -> dict:
    """把多条“枢纽→终到”记录按车次归并。

    返回：{train_key: {train, train_no, hubs, segments, ...}}
    - 同一趟车的不同枢纽上客记录都保留在 segments（各枢纽的上下车时刻/区间号不同）。
    - 车次对象只建一次，经停/票价查询按车次去重。
    """
    trips: dict[str, dict] = {}
    for r in rows:
        key = r.get("train_no") or r.get("train") or ""
        if not key:
            continue
        t = trips.setdefault(key, {
            "train": r.get("train", ""),
            "train_no": r.get("train_no", ""),
            "start_station": r.get("start_station", ""),
            "end_station": r.get("end_station", ""),
            "hubs": [],
            "segments": [],
            "_seg_keys": set(),
        })
        seg_key = (r.get("from_station", ""), r.get("depart", ""),
                   r.get("to_station", ""), r.get("arrive", ""), r.get("from_no", ""))
        if seg_key not in t["_seg_keys"]:
            t["_seg_keys"].add(seg_key)
            seg = {k: r.get(k) for k in (
                "from_station", "from_code", "to_station", "to_code", "depart", "arrive",
                "arrive_next_day", "duration", "from_no", "to_no", "seat_types", "seats",
                "can_buy",
            )}
            t["segments"].append(seg)
            if r.get("from_station") and r["from_station"] not in t["hubs"]:
                t["hubs"].append(r["from_station"])
    for t in trips.values():
        t.pop("_seg_keys", None)
        t["segments"].sort(key=lambda s: (s.get("depart") or "", s.get("arrive") or ""))
        t["hubs"].sort()
    return trips


def trip_stats(trips: dict, hub_queries: int, returned_rows: int,
               errors: list[str] | None = None) -> dict:
    hub_counts = [len(t["hubs"]) for t in trips.values()]
    multi = sum(1 for n in hub_counts if n > 1)
    return {
        "hub_queries": hub_queries,
        "returned_rows": returned_rows,
        "unique_trips": len(trips),
        "unique_train_numbers": len({t["train_no"] for t in trips.values()}),
        "multi_hub_trips": multi,
        "multi_hub_rate": round(multi / len(trips), 4) if trips else 0.0,
        "avg_hubs_per_trip": round(sum(hub_counts) / len(hub_counts), 2) if hub_counts else 0.0,
        "max_hubs_per_trip": max(hub_counts) if hub_counts else 0,
        "duplicate_hub_rows": max(0, returned_rows - len(trips)),
        "failed_hubs": errors or [],
    }


def build_index(trips: dict) -> dict:
    """站→车次索引：任意枢纽站可直接查有哪些已归并的车次可上车，不再回查原 OD。"""
    idx: dict[str, list] = {}
    for t in trips.values():
        for s in t["segments"]:
            idx.setdefault(s["from_station"], []).append({
                "train": t["train"], "train_no": t["train_no"],
                "depart": s["depart"], "arrive": s["arrive"],
                "to_station": s["to_station"], "duration": s["duration"],
                "from_no": s["from_no"], "to_no": s["to_no"],
            })
    for v in idx.values():
        v.sort(key=lambda x: (x["depart"], x["train"]))
    return idx


def parse_raw_rows(raw: list[str], code2name: dict, accept: set[str] | None,
                   after: str | None, arrive_before: str | None) -> list[dict]:
    out = []
    for x in raw:
        r = rail.parse_row(x, code2name)
        if not r["arrive"] or r["arrive"] == "24:00" or r["duration"] == "99:59":
            continue
        if accept and r["to_station"] not in accept:
            continue
        if after and r["depart"] < after:
            continue
        if arrive_before and not r["arrive_next_day"] and r["arrive"] > arrive_before:
            continue
        out.append(r)
    return out


def fetch_hub_rows(date: str, to_code: str, hubs: list[dict], code2name: dict,
                   accept: set[str] | None = None, after: str | None = None,
                   arrive_before: str | None = None, workers: int = 4,
                   refresh: bool = False, no_cache: bool = False):
    """并发查 hub→to；返回 (rows, errors, cache_hits, seconds)。"""
    t0 = time.time()
    res = rail.parallel_map(
        lambda h: rail.get_trains(None, date, h["code"], to_code,
                                  refresh=refresh, no_cache=no_cache),
        hubs, workers,
    )
    rows, errors, cache_hits = [], [], 0
    for h, (ok, val) in zip(hubs, res):
        if not ok:
            errors.append(f"{h['name']}: {str(val).splitlines()[0] if str(val) else '查询失败'}")
            continue
        raw, cached_at = val
        if cached_at:
            cache_hits += 1
        rows.extend(parse_raw_rows(raw, code2name, accept, after, arrive_before))
    return rows, errors, cache_hits, round(time.time() - t0, 3)


def read_cache_hubs(date: str, to_code: str) -> list[dict]:
    """扫描查询缓存，找出已有 hub→to_code 结果的枢纽（离线归并用）。"""
    d = rail.CACHE / "queries"
    prefix = f"trains_{date}_"
    suffix = f"_{to_code}.json"
    hubs = []
    if not d.exists():
        return hubs
    for f in sorted(d.glob(prefix + "*" + suffix)):
        from_code = f.name[len(prefix):-len(suffix)]
        if not from_code or from_code == to_code:
            continue
        hubs.append({"name": from_code, "code": from_code, "_cache_file": str(f)})
    return hubs


def attach_stops(trips: dict, date: str, workers: int = 4,
                 refresh: bool = False, no_cache: bool = False) -> tuple[int, int, list[str]]:
    """每趟车只查一次经停。返回 (fetched, cache_hits, errors)。"""
    items = list(trips.values())

    def one(t):
        seg = t["segments"][0]
        return rail.get_stops(None, date, t["train_no"], seg["from_code"], seg["to_code"],
                              refresh=refresh, no_cache=no_cache)

    res = rail.parallel_map(one, items, workers)
    fetched = cache_hits = 0
    errors = []
    for t, (ok, val) in zip(items, res):
        if not ok:
            errors.append(f"{t['train']}: {str(val).splitlines()[0] if str(val) else '经停查询失败'}")
            continue
        st, cached_at = val
        if cached_at:
            cache_hits += 1
        else:
            fetched += 1
        t["stops"] = st
        # 用停站表补全各枢纽的站序，便于判定“该车是否真的在枢纽上车”
        name2seq = {s.get("station_name"): s.get("station_no") for s in st}
        for seg in t["segments"]:
            seg["from_seq"] = name2seq.get(seg["from_station"])
            seg["to_seq"] = name2seq.get(seg["to_station"])
    return fetched, cache_hits, errors


def _write_out(trips: dict, stats: dict, meta: dict, out: str | None):
    payload = {"meta": meta, "stats": stats, "trips": trips,
               "index": build_index(trips)}
    if out:
        Path(out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    return payload


def cmd_fetch(args):
    stations, code2name = _load_station_context()
    to = rail.resolve_station(stations, args.to)
    accept = {x.strip() for x in args.accept.split(",") if x.strip()} if args.accept else None
    if accept:
        accept = {rail.resolve_station(stations, x)["name"] for x in accept}
    raw_hubs = []
    if args.hubs:
        raw_hubs.extend(x.strip() for x in args.hubs.replace("，", ",").split(",") if x.strip())
    if args.hubs_file:
        raw_hubs.extend(x.strip() for x in Path(args.hubs_file).read_text("utf-8").splitlines()
                        if x.strip() and not x.startswith("#"))
    hubs, errors = _resolve_hubs(stations, raw_hubs)
    for h in hubs:
        h["name"] = h["name"]  # 保持全名
    if not hubs:
        raise SystemExit("没有可用枢纽；请用 --hubs 或 --hubs-file 给出")
    rows, qerr, cache_hits, qsec = fetch_hub_rows(
        args.date, to["code"], hubs, code2name, accept=accept, after=args.after,
        arrive_before=args.arrive_before, workers=args.workers,
        refresh=args.refresh, no_cache=args.no_cache,
    )
    trips = merge_hub_rows(rows)
    stats = trip_stats(trips, len(hubs), len(rows), errors + qerr)
    stats["hub_cache_hits"] = cache_hits
    stats["query_seconds"] = qsec
    stats["workers"] = args.workers
    if args.stops:
        t0 = time.time()
        sf, sc, se = attach_stops(trips, args.date, args.workers,
                                  refresh=args.refresh, no_cache=args.no_cache)
        stats.update({"stops_fetched": sf, "stops_cache_hits": sc,
                      "stops_seconds": round(time.time() - t0, 3),
                      "stops_errors": se})
    meta = {"date": args.date, "to": to["name"], "to_code": to["code"],
            "hubs": [h["name"] for h in hubs], "after": args.after,
            "arrive_before": args.arrive_before}
    payload = _write_out(trips, stats, meta, args.out)
    if args.out:
        print(f"已写出：{args.out}")
    print(json.dumps({"meta": meta, "stats": stats}, ensure_ascii=False, indent=2))


def cmd_merge(args):
    stations, code2name = _load_station_context()
    to = rail.resolve_station(stations, args.to)
    accept = {rail.resolve_station(stations, x)["name"]
              for x in args.accept.split(",") if x.strip()} if args.accept else None
    hubs = read_cache_hubs(args.date, to["code"])
    if args.hubs:
        wanted, _ = _resolve_hubs(stations, [x.strip() for x in args.hubs.replace("，", ",").split(",") if x.strip()])
        wanted_codes = {h["code"] for h in wanted}
        hubs = [h for h in hubs if h["code"] in wanted_codes]
    rows = []
    errors = []
    for h in hubs:
        f = Path(h["_cache_file"])
        try:
            obj = json.loads(f.read_text("utf-8"))
            raw = obj.get("data") or []
            rows.extend(parse_raw_rows(raw, code2name, accept, args.after, args.arrive_before))
        except Exception as e:
            errors.append(f"{h['name']}: {e}")
    trips = merge_hub_rows(rows)
    stats = trip_stats(trips, len(hubs), len(rows), errors)
    stats["workers"] = 1
    meta = {"date": args.date, "to": to["name"], "to_code": to["code"],
            "hubs_count": len(hubs), "after": args.after, "arrive_before": args.arrive_before,
            "source": "local-cache"}
    _write_out(trips, stats, meta, args.out)
    if args.out:
        print(f"已写出：{args.out}")
    print(json.dumps({"meta": meta, "stats": stats}, ensure_ascii=False, indent=2))


def cmd_bench(args):
    stations, code2name = _load_station_context()
    to = rail.resolve_station(stations, args.to)
    accept = {rail.resolve_station(stations, x)["name"]
              for x in args.accept.split(",") if x.strip()} if args.accept else None
    hubs, errors = _resolve_hubs(stations, [x.strip() for x in args.hubs.replace("，", ",").split(",") if x.strip()])
    if errors:
        raise SystemExit("枢纽解析失败：" + "；".join(errors))
    # 两轮都 no_cache=True，避免第一轮写缓存使第二轮“看起来变快”
    rows1, err1, _, sec1 = fetch_hub_rows(
        args.date, to["code"], hubs, code2name, accept=accept, after=args.after,
        arrive_before=args.arrive_before, workers=1, no_cache=True)
    rows2, err2, _, sec2 = fetch_hub_rows(
        args.date, to["code"], hubs, code2name, accept=accept, after=args.after,
        arrive_before=args.arrive_before, workers=args.workers, no_cache=True)
    trips1, trips2 = merge_hub_rows(rows1), merge_hub_rows(rows2)
    # 归并结果结构对拍（忽略 segments 的顺序，已排序；hubs 已排序）
    same = json.dumps(trips1, ensure_ascii=False, sort_keys=True) == \
        json.dumps(trips2, ensure_ascii=False, sort_keys=True)
    out = {
        "meta": {"date": args.date, "to": to["name"], "hubs": [h["name"] for h in hubs],
                 "workers": args.workers, "accept": sorted(accept) if accept else None,
                 "after": args.after, "arrive_before": args.arrive_before},
        "sequential": {"seconds": sec1, "stats": trip_stats(trips1, len(hubs), len(rows1), err1)},
        "concurrent": {"seconds": sec2, "stats": trip_stats(trips2, len(hubs), len(rows2), err2)},
        "speedup": round(sec1 / sec2, 2) if sec2 > 0 else None,
        "merged_equal": same,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description="车次级抓取与归并（trip-centric fetch/merge）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "merge", "bench"):
        p = sub.add_parser(name)
        p.add_argument("--date", required=True)
        p.add_argument("--to", required=True, help="终到站，如 南昌")
        p.add_argument("--accept", help="可接受终到站，逗号分隔；默认只认 --to")
        p.add_argument("--after", help="枢纽发车下限 HH:MM")
        p.add_argument("--arrive-before", dest="arrive_before", help="当日到达上限 HH:MM")
        p.add_argument("--out", help="输出 JSON 路径")
        if name in ("fetch", "bench"):
            p.add_argument("--hubs", required=True, help="枢纽站，逗号分隔")
            p.add_argument("--workers", type=int, default=4)
            p.add_argument("--stops", action="store_true", help="按车次去重后补经停")
            p.add_argument("--refresh", action="store_true")
            p.add_argument("--no-cache", dest="no_cache", action="store_true")
        if name == "fetch":
            p.add_argument("--hubs-file", help="按行给枢纽站名，一行一个")
        if name == "merge":
            p.add_argument("--hubs", help="只归并这些枢纽（缺省=缓存里全部）")
    args = ap.parse_args()
    {"fetch": cmd_fetch, "merge": cmd_merge, "bench": cmd_bench}[args.cmd](args)


if __name__ == "__main__":
    main()