#!/usr/bin/env python3
"""12306 官方接口最小客户端：余票、票价、停站查询。

零第三方依赖，只用标准库。所有输出为 UTF-8 文本或 JSON，便于继续加工。

用法：
    python rail.py stations --search 南昌
    python rail.py trains  --date 2027-01-08 --from 南昌 --to 上海
    python rail.py scan    --date 2027-01-07 --to 上海 --arrive-before 08:00 --hubs 九江,景德镇北,婺源,上饶,鹰潭
    python rail.py price   --date 2027-01-08 --from 南昌 --to 上海 --train V1187
    python rail.py stops   --date 2027-01-08 --from 南昌 --to 上海 --train V1187
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://kyfw.12306.cn"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CACHE = Path(os.environ.get("RAIL_CACHE_DIR") or Path.home() / ".cache" / "12306-rail")
KB_PATH = Path(__file__).resolve().parent.parent / "references" / "stations-kb.json"
QUERY_TTL_DAYS = 7  # 时刻 / 经停 / 票价缓存有效期：只管路线合理性，不追余票；--refresh 可强制重查

# 余票串中的席别索引（自 0 起）。12306 的返回体是 "|" 分隔的变长数组，索引可能随版本变化，
# 这里只取长期稳定的高段位索引，越界即跳过。
SEATS = [
    ("商务座", 32),
    ("一等座", 31),
    ("二等座", 30),
    ("动卧", 33),
    ("软卧", 23),
    ("硬卧", 28),
    ("软座", 24),
    ("硬座", 29),
    ("无座", 26),
]


class Client:
    def __init__(self, timeout: int = 15) -> None:
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._inited = False

    def get(self, path: str, referer: str | None = None) -> str:
        req = urllib.request.Request(
            BASE + path,
            headers={
                "User-Agent": UA,
                "Referer": referer or f"{BASE}/otn/leftTicket/init",
                "Accept": "*/*",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
        )
        with self.opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read()
        # 12306 常返回带 BOM 的 UTF-8，直接 json.loads 会报 Unexpected character '\ufeff'
        return raw.decode("utf-8-sig", errors="replace")

    def init(self) -> None:
        if not self._inited:
            self.get("/otn/leftTicket/init")
            self._inited = True


def load_stations(client: Client, refresh: bool = False) -> list[dict]:
    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE / "stations.json"
    if cache_file.exists() and not refresh:
        return json.loads(cache_file.read_text("utf-8"))

    txt = client.get("/otn/resources/js/framework/station_name.js")
    stations = []
    for seg in txt.split("@"):
        parts = seg.split("|")
        # 形如：bjb|北京北|VAP|beijingbei|bjb|0
        if len(parts) >= 3 and parts[1] and parts[2]:
            stations.append(
                {
                    "name": parts[1],
                    "code": parts[2],
                    "pinyin": parts[3] if len(parts) > 3 else "",
                }
            )
    if not stations:
        raise SystemExit("站名表解析失败，12306 可能改版")
    cache_file.write_text(json.dumps(stations, ensure_ascii=False), "utf-8")
    return stations


def resolve_station(stations: list[dict], name: str) -> dict:
    key = name.strip()
    if not key:
        raise SystemExit("站名不能为空")

    for s in stations:
        if s["code"].upper() == key.upper():
            return s

    exact = [s for s in stations if s["name"] == key]
    if exact:
        return exact[0]

    fuzzy = [s for s in stations if key in s["name"]]
    if len(fuzzy) == 1:
        return fuzzy[0]
    if fuzzy:
        shown = "、".join(f"{s['name']}({s['code']})" for s in fuzzy[:12])
        raise SystemExit(f"站名不唯一，请写全：{shown}")
    raise SystemExit(f"未找到车站：{key}")


def query_trains(client: Client, date: str, from_code: str, to_code: str) -> list[str]:
    """按城市对查询，返回体含该城市全部车站。"""
    query = urllib.parse.urlencode(
        {
            "leftTicketDTO.train_date": date,
            "leftTicketDTO.from_station": from_code,
            "leftTicketDTO.to_station": to_code,
            "purpose_codes": "ADULT",
        }
    )
    last = ""
    for ep in ("/otn/leftTicket/query", "/otn/leftTicket/queryA", "/otn/leftTicket/queryZ"):
        txt = client.get(f"{ep}?{query}")
        last = txt
        if txt.lstrip().startswith("{"):
            payload = json.loads(txt)
            if payload.get("status"):
                return payload.get("data", {}).get("result", []) or []
    raise SystemExit(
        "12306 未返回有效余票数据（常见原因：超出预售期、车次未开行、触发风控）。原始返回：\n"
        + last[:400]
    )


def seat_text(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw in ("--", "*"):
        return "—"
    if raw == "有":
        return "有"
    if raw.isdigit():
        return raw
    return raw


def parse_row(row: str, code2name: dict[str, str]) -> dict:
    f = row.split("|")
    get = lambda i: f[i] if i < len(f) else ""  # noqa: E731
    seats = {}
    for label, idx in SEATS:
        val = seat_text(get(idx))
        if val != "—":
            seats[label] = val
    return {
        "train": get(3),
        "train_no": get(2),
        "from_code": get(6),
        "to_code": get(7),
        "from_station": code2name.get(get(6), get(6)),
        "to_station": code2name.get(get(7), get(7)),
        "start_station": code2name.get(get(4), get(4)),
        "end_station": code2name.get(get(5), get(5)),
        "depart": get(8),
        "arrive": get(9),
        "arrive_next_day": bool(get(9)) and bool(get(8)) and get(9) < get(8),
        "duration": get(10),
        "can_buy": get(11),
        "from_no": get(16),
        "to_no": get(17),
        "seat_types": get(35),
        "seats": seats,
    }


def query_price(
    client: Client, date: str, train_no: str, from_no: str, to_no: str, seat_types: str
) -> dict:
    query = urllib.parse.urlencode(
        {
            "train_no": train_no,
            "from_station_no": from_no,
            "to_station_no": to_no,
            "seat_types": seat_types,
            "train_date": date,
        }
    )
    txt = client.get("/otn/leftTicket/queryTicketPrice?" + query)
    if not txt.lstrip().startswith("{"):
        raise SystemExit("票价接口返回非 JSON：" + txt[:300])
    payload = json.loads(txt)
    data = payload.get("data") or {}
    if isinstance(data, list):
        data = data[0] if data else {}
    return data


def query_stops(
    client: Client, date: str, train_no: str, from_code: str, to_code: str
) -> list[dict]:
    query = urllib.parse.urlencode(
        {
            "train_no": train_no,
            "from_station_telecode": from_code,
            "to_station_telecode": to_code,
            "depart_date": date,
        }
    )
    txt = client.get("/otn/czxx/queryByTrainNo?" + query)
    if not txt.lstrip().startswith("{"):
        raise SystemExit("停站接口返回非 JSON：" + txt[:300])
    payload = json.loads(txt)
    return (payload.get("data") or {}).get("data") or []


def _cache_path(kind: str, *parts: str) -> Path:
    d = CACHE / "queries"
    d.mkdir(parents=True, exist_ok=True)
    return d / ("_".join([kind, *parts]) + ".json")


def cache_read(kind: str, *parts: str):
    f = _cache_path(kind, *parts)
    if not f.exists():
        return None
    try:
        obj = json.loads(f.read_text("utf-8"))
    except Exception:
        return None
    if time.time() - obj.get("ts", 0) > QUERY_TTL_DAYS * 86400:
        return None
    return obj


def cache_write(kind: str, *parts: str, data) -> None:
    obj = {"ts": time.time(), "fetched_at": time.strftime("%Y-%m-%d %H:%M"), "data": data}
    _cache_path(kind, *parts).write_text(json.dumps(obj, ensure_ascii=False), "utf-8")


def get_trains(client, date: str, frm_code: str, to_code: str, refresh=False, no_cache=False):
    """返回 (原始行列表, 缓存取数时间或 None)。同一 (日期, 出发, 到达) 7 天内直接读盘。"""
    if not no_cache and not refresh:
        c = cache_read("trains", date, frm_code, to_code)
        if c is not None:
            return c["data"], c["fetched_at"]
    rows = query_trains(client, date, frm_code, to_code)
    if not no_cache:
        cache_write("trains", date, frm_code, to_code, data=rows)
    return rows, None


def get_stops(client, date: str, train_no: str, from_code: str, to_code: str, refresh=False, no_cache=False):
    if not no_cache and not refresh:
        c = cache_read("stops", date, train_no, from_code, to_code)
        if c is not None:
            return c["data"], c["fetched_at"]
    data = query_stops(client, date, train_no, from_code, to_code)
    if not no_cache:
        cache_write("stops", date, train_no, from_code, to_code, data=data)
    return data, None


def get_price(client, date: str, train_no: str, from_no: str, to_no: str, seat_types: str, refresh=False, no_cache=False):
    if not no_cache and not refresh:
        c = cache_read("price", date, train_no, from_no, to_no)
        if c is not None:
            return c["data"], c["fetched_at"]
    data = query_price(client, date, train_no, from_no, to_no, seat_types)
    if not no_cache:
        cache_write("price", date, train_no, from_no, to_no, data=data)
    return data, None


def load_kb() -> dict:
    if not KB_PATH.exists():
        raise SystemExit("缺少站表知识库 references/stations-kb.json —— 请先运行：python scripts/build_stations_kb.py")
    kb = json.loads(KB_PATH.read_text("utf-8"))
    age = -1
    try:
        import datetime

        age = (datetime.date.today() - datetime.date.fromisoformat(kb["meta"]["built_at"])).days
    except Exception:
        pass
    if age > 30:
        print(f"⚠️ 站表知识库已 {age} 天未校验（v{kb['meta']['version']}，建于 {kb['meta']['built_at']}）；"
              f"建议运行：python scripts/build_stations_kb.py --check")
    return kb


def kb_hubs(kb: dict, provinces: list[str], with_neighbors: bool):
    """省 → 该省全部城市的代表站。返回 (实际省份列表, [(省, 城市, 代表站名, 电报码)], 未知省)。"""
    provs = list(dict.fromkeys(provinces))
    if with_neighbors:
        for p in list(provs):
            for n in kb.get("adjacency", {}).get(p, []):
                if n not in provs:
                    provs.append(n)
    hubs, unknown = [], []
    for p in provs:
        pv = kb.get("provinces", {}).get(p)
        if not pv:
            unknown.append(p)
            continue
        for city, d in pv["cities"].items():
            hubs.append((p, city, d["rep"], d["code"]))
    return provs, hubs, unknown


def _join_short(items: list[str], limit: int = 24) -> str:
    if len(items) <= limit:
        return "、".join(items)
    return "、".join(items[:limit]) + f" …等 {len(items)} 个"


def print_table(rows: list[dict]) -> None:
    if not rows:
        print("（无符合条件的车次）")
        return
    head = f"{'车次':<8}{'出发':<10}{'开':<6}{'到达':<10}{'到':<10}{'历时':<7}席别"
    print(head)
    print("-" * 110)
    for r in rows:
        seats = " ".join(f"{k}{v}" for k, v in r["seats"].items())
        arrive = r["arrive"] + ("+1" if r.get("arrive_next_day") else "")
        print(
            f"{r['train']:<8}{r['from_station']:<10}{r['depart']:<6}"
            f"{r['to_station']:<10}{arrive:<10}{r['duration']:<7}{seats}"
        )
    print("（到达时刻带 +1 表示次日到达）")


def kb_province_map(kb: dict) -> dict[str, str]:
    """站名 → 省（读 stations-kb.json）。"""
    m: dict[str, str] = {}
    for prov, v in kb.get("provinces", {}).items():
        for city, cv in v.get("cities", {}).items():
            for nm, _code in cv.get("stations", []):
                m[nm] = prov
    return m


def kb_city_stations(kb: dict, name: str) -> list[str]:
    """站名 → 同城全部站名（读 stations-kb.json）。找不到就返回自身。"""
    for prov, v in kb.get("provinces", {}).items():
        for city, cv in v.get("cities", {}).items():
            names = [x[0] for x in cv.get("stations", [])]
            if name in names:
                return names
    return [name]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="12306 余票/票价/停站查询")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("stations", help="按关键字查车站电报码")
    p1.add_argument("--search", required=True)
    p1.add_argument("--refresh", action="store_true")

    p2 = sub.add_parser("trains", help="查某日城市对余票")
    p2.add_argument("--date", required=True)
    p2.add_argument("--from", dest="frm", required=True)
    p2.add_argument("--to", required=True)
    p2.add_argument("--train", help="只保留该车次（可逗号分隔）")
    p2.add_argument("--after", help="只看该时刻之后发车，如 18:00")
    p2.add_argument("--before", help="只看该时刻之前发车")
    p2.add_argument("--arrive-after", dest="arrive_after", help="只看该时刻之后到达，如 20:00")
    p2.add_argument("--arrive-before", dest="arrive_before", help="只看该时刻之前到达，如 08:00；筛夜车用")
    p2.add_argument("--json", action="store_true")
    p2.add_argument("--refresh", action="store_true", help="忽略本地缓存，强制重查 12306")
    p2.add_argument("--no-cache", dest="no_cache", action="store_true", help="不读不写本地缓存")

    p3 = sub.add_parser("price", help="查指定车次票价")
    p3.add_argument("--date", required=True)
    p3.add_argument("--from", dest="frm", required=True)
    p3.add_argument("--to", required=True)
    p3.add_argument("--train", required=True)
    p3.add_argument("--refresh", action="store_true")
    p3.add_argument("--no-cache", dest="no_cache", action="store_true")

    p4 = sub.add_parser("stops", help="查指定车次经停站")
    p4.add_argument("--date", required=True)
    p4.add_argument("--from", dest="frm", required=True)
    p4.add_argument("--to", required=True)
    p4.add_argument("--train", required=True)
    p4.add_argument("--refresh", action="store_true")
    p4.add_argument("--no-cache", dest="no_cache", action="store_true")

    p5 = sub.add_parser("scan", help="邻站轮询：对省内（或指定）城市批量扫夜车，合并去重为夜车全集")
    p5.add_argument("--date", required=True)
    p5.add_argument("--to", required=True)
    p5.add_argument("--arrive-before", dest="arrive_before", required=True, help="到达上限，如 08:00")
    p5.add_argument("--after", help="只看上客站发车在该时刻之后，如 18:00")
    p5.add_argument("--province", help="出发省（读站表知识库取该省各市代表站），如 江西；可重复/逗号分隔")
    p5.add_argument("--provinces", help="多个省，逗号分隔（如 江西,浙江）；与 --province 等效")
    p5.add_argument("--with-neighbors", dest="with_neighbors", action="store_true",
                    help="在 --province 基础上加该省邻省（约 5—10 倍查询量）")
    p5.add_argument("--hubs", help="手工指定邻站（城市名或电报码，逗号分隔），与 --province 二选一或叠加")
    p5.add_argument("--json", action="store_true")
    p5.add_argument("--refresh", action="store_true")
    p5.add_argument("--no-cache", dest="no_cache", action="store_true")

    p6 = sub.add_parser("gateway", help="收口站倒推（综合方案，默认）：直达兜底→收口站表G→收口站查→stops展开上客站→前段可达")
    p6.add_argument("--date", required=True)
    p6.add_argument("--from", dest="frm", required=True, help="出发城市，如 南昌")
    p6.add_argument("--to", required=True, help="到达站，如 上海南（12306 会按同城展开）")
    p6.add_argument("--accept", help="可接受的到达站，逗号分隔；默认=同城全部站（读站表知识库）")
    p6.add_argument("--arrive-before", dest="arrive_before", required=True, help="到达上限，如 12:00（跨日到达也算）")
    p6.add_argument("--after", help="前段发车下限，如 18:00")
    p6.add_argument("--province", required=True, help="出发省，如 江西：G 与上客站按 该省+邻省 过滤")
    p6.add_argument("--margin", type=int, default=30, help="前段到达与后段发车的最小余量（分钟），默认 30")
    p6.add_argument("--skip-front", dest="skip_front", action="store_true", help="跳过第 5 步前段可达查询（调试用）")
    p6.add_argument("--json", action="store_true")
    p6.add_argument("--refresh", action="store_true")
    p6.add_argument("--no-cache", dest="no_cache", action="store_true")

    args = ap.parse_args()

    client = Client()
    client.init()
    stations = load_stations(client, refresh=(args.refresh if args.cmd == "stations" else False))

    if args.cmd == "stations":
        key = args.search
        hits = [s for s in stations if key in s["name"] or key.lower() == s["pinyin"]]
        for s in hits[:40]:
            print(f"{s['name']}\t{s['code']}\t{s['pinyin']}")
        print(f"\n共 {len(hits)} 条")
        return

    if args.cmd == "scan":
        code2name = {s["code"]: s["name"] for s in stations}
        to = resolve_station(stations, args.to)

        # 锚点清单：① 知识库按省取代表站 ② --hubs 手工邻站
        hub_items: list[dict] = []  # 每项 {label, name, code}
        scope_desc = []
        if args.province or args.provinces:
            kb = load_kb()
            raw_ps = []
            if args.province:
                raw_ps += re.split(r"[,，]", args.province)
            if args.provinces:
                raw_ps += re.split(r"[,，]", args.provinces)
            raw_ps = [p.strip() for p in raw_ps if p.strip()]
            provs, hubs, unknown = kb_hubs(kb, raw_ps, args.with_neighbors)
            if unknown:
                print("⚠️ 知识库里没有这些省：" + "、".join(unknown))
            for p, city, rep, code in hubs:
                hub_items.append({"label": f"{p}/{city}", "name": rep, "code": code})
            scope_desc.append("知识库省份：" + "、".join(provs) + f"（{len(hub_items)} 个城市代表站）")
        if args.hubs:
            for h in [x.strip() for x in args.hubs.replace("，", ",").split(",") if x.strip()]:
                try:
                    st = resolve_station(stations, h)
                    hub_items.append({"label": "", "name": st["name"], "code": st["code"]})
                except SystemExit as e:
                    hub_items.append({"label": "", "name": h, "code": None, "err": str(e).splitlines()[0]})
            scope_desc.append(f"手工邻站 {len([h for h in args.hubs.split(',') if h.strip()])} 个")
        if not hub_items:
            raise SystemExit("scan 需要 --province 江西（推荐）或 --hubs 邻站1,邻站2")
        # 去重（同城异站可能指向同一电报码）
        uniq, seen_codes = [], set()
        for it in hub_items:
            if it.get("code") and it["code"] in seen_codes:
                continue
            seen_codes.add(it.get("code"))
            uniq.append(it)
        hub_items = uniq

        seen: dict[tuple[str, str], dict] = {}
        empty: list[str] = []
        failed: list[str] = []
        covered: list[str] = []
        cache_hits = 0
        for it in hub_items:
            if it.get("err"):
                failed.append(f"{it['name']}（{it['err']}）")
                continue
            hub = {"name": it["name"], "code": it["code"]}
            covered.append(it["label"] or hub["name"])
            try:
                raw, cached_at = get_trains(client, args.date, hub["code"], to["code"],
                                            refresh=args.refresh, no_cache=args.no_cache)
                if cached_at:
                    cache_hits += 1
            except SystemExit as e:
                failed.append(f"{it['label'] or it['name']}（{str(e).splitlines()[0]}）")
                continue
            hits = 0
            for r in raw:
                row = parse_row(r, code2name)
                if not row["arrive"] or row["arrive"] > args.arrive_before:
                    continue
                if args.after and row["depart"] < args.after:
                    continue
                # 停售/未开行（时刻为 24:00、历时 99:59）不进全集
                if row["arrive"] == "24:00" or row["duration"] == "99:59":
                    continue
                key = (row["train"], row["from_station"])
                if key not in seen:
                    seen[key] = row
                    hits += 1
            if hits == 0:
                empty.append(it["label"] or hub["name"])
        rows = sorted(seen.values(), key=lambda r: (r["train"], r["depart"]))
        trains = sorted({r["train"] for r in rows})
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print_table(rows)
            print(f"\n夜车全集：{len(trains)} 趟车次 / {len(rows)} 条上客记录  "
                  f"{args.date}  → {to['name']}({to['code']})  到达 ≤ {args.arrive_before}")
            if scope_desc:
                print("扫描范围：" + "；".join(scope_desc))
            print("覆盖邻站：" + _join_short(covered))
            if empty:
                print("无符合车次的邻站：" + _join_short(empty))
            if failed:
                print("未能查询的邻站：" + _join_short(failed))
            if cache_hits:
                print(f"（{cache_hits}/{len(hub_items)} 个锚点读自本地缓存，{QUERY_TTL_DAYS} 天内有效；--refresh 可强制重查）")
        return

    if args.cmd == "gateway":
        frm = resolve_station(stations, args.frm)
        to = resolve_station(stations, args.to)
        kb = load_kb()
        name2prov = kb_province_map(kb)
        scope = {args.province} | set((kb.get("adjacency") or {}).get(args.province) or [])
        _to_prov = name2prov.get(to["name"])
        if _to_prov:  # 到达省及其邻省也要纳入（如 南昌→上海：江苏是上海邻省，南京/苏州方向的车不能漏）
            scope.add(_to_prov)
            scope |= set((kb.get("adjacency") or {}).get(_to_prov) or [])
        accept = ({x.strip() for x in args.accept.split(",") if x.strip()}
                  if args.accept else set(kb_city_stations(kb, to["name"])))
        accept.add(to["name"])
        code2name = {s["code"]: s["name"] for s in stations}
        name2code = {s["name"]: s["code"] for s in stations}

        def arriving(rows: list[dict]) -> list[dict]:
            out = []
            for r in rows:
                if r["to_station"] not in accept:
                    continue
                if r["arrive"] == "24:00" or r["duration"] == "99:59":
                    continue
                if not (r["arrive_next_day"] or r["arrive"] <= args.arrive_before):
                    continue
                out.append(r)
            return out

        # 1) 直达兜底
        raw, _ = get_trains(client, args.date, frm["code"], to["code"],
                            refresh=args.refresh, no_cache=args.no_cache)
        direct = arriving([parse_row(x, code2name) for x in raw])

        # 2) G = 直达车 stops 并集（按 出发省+邻省 过滤，排除到达站本身）
        g_names: list[str] = []
        seen_g: set[str] = set()
        for r in direct:
            st, _ = get_stops(client, args.date, r["train_no"], r["from_code"], r["to_code"],
                              refresh=args.refresh, no_cache=args.no_cache)
            for s in st:
                nm = s.get("station_name")
                if not nm or nm in accept or nm in seen_g:
                    continue
                if name2prov.get(nm) not in scope:
                    continue
                seen_g.add(nm)
                g_names.append(nm)
        g_size = len(g_names)

        # 3) 收口站逐个查 → 到达车次；4) stops 展开上客站 + 自愈（上一站不在 G 的补进来，同轮再查一轮）
        hits: dict[str, dict] = {}
        fail_g: list[str] = []
        ups: dict[str, set] = {}
        healed: list[str] = []
        queue = list(g_names)
        for _rd in range(3):
            new_hits: dict[str, dict] = {}
            for nm in queue:
                code = name2code.get(nm)
                if not code:
                    if nm in g_names:
                        fail_g.append(nm)
                    continue
                try:
                    raw2, _ = get_trains(client, args.date, code, to["code"],
                                         refresh=args.refresh, no_cache=args.no_cache)
                except SystemExit:
                    if nm in g_names:
                        fail_g.append(nm)
                    continue
                for x in arriving([parse_row(r, code2name) for r in raw2]):
                    if x["train"] not in hits:
                        new_hits.setdefault(x["train"], x)
            if not new_hits:
                break
            hits.update(new_hits)
            next_q: list[str] = []
            for t, x in new_hits.items():
                st, _ = get_stops(client, args.date, x["train_no"], x["from_code"], x["to_code"],
                                  refresh=args.refresh, no_cache=args.no_cache)
                names = [s.get("station_name") for s in st]
                if len(names) >= 2:
                    prev = names[-2]
                    if prev and prev not in seen_g and prev not in accept and name2prov.get(prev) in scope:
                        seen_g.add(prev)
                        healed.append(prev)
                        next_q.append(prev)
                for nm in names[:-1]:
                    if nm and nm not in accept and name2prov.get(nm) in scope:
                        ups.setdefault(nm, set()).add(t)
            if not next_q:
                break
            queue = next_q

        # 5) 前段可达：出发城市 → 上客站
        front: dict[str, list] = {}
        for nm in ([] if args.skip_front else ups):
            code = name2code.get(nm)
            if not code:
                continue
            try:
                raw3, _ = get_trains(client, args.date, frm["code"], code,
                                     refresh=args.refresh, no_cache=args.no_cache)
            except SystemExit:
                continue
            rs = [parse_row(r, code2name) for r in raw3]
            rs = [r for r in rs if r["arrive"] != "24:00" and r["duration"] != "99:59"]
            if args.after:
                rs = [r for r in rs if r["depart"] >= args.after]
            front[nm] = rs

        coverage = (f"到达车次清单：直达兜底 {len(direct)} 趟 → G {g_size} 站（{args.province}+邻省过滤，"
                    f"{args.date} 图）→ 命中到{to['name']}车 {len(hits)} 趟 → 上客站 {len(ups)} 个 → "
                    f"前段查 {len(front)} 站 → 自愈新增 {len(healed)} 站" + (f"（{','.join(healed)}）" if healed else ""))
        out = {
            "meta": {
                "built_at": time.strftime("%Y-%m-%d %H:%M"),
                "date": args.date, "from": frm["name"], "to": to["name"], "accept": sorted(accept),
                "arrive_before": args.arrive_before, "after": args.after,
                "province": args.province, "scope": sorted(scope),
            },
            "stats": {"direct": len(direct), "G": g_size, "hits": len(hits), "ups": len(ups),
                      "front": len(front), "healed": healed, "fail_g": fail_g},
            "coverage": coverage,
            "G": g_names + healed,
            "direct": direct,
            "hits": list(hits.values()),
            "ups": {k: sorted(v) for k, v in ups.items()},
            "front": front,
        }
        gd = CACHE / "gateway"
        gd.mkdir(parents=True, exist_ok=True)
        fp = gd / f"gateway_{to['code']}_{args.date}.json"
        fp.write_text(json.dumps(out, ensure_ascii=False), "utf-8")
        if args.json:
            print(json.dumps({k: out[k] for k in ("meta", "stats", "coverage", "G")} |
                             {"hits": [{"train": x["train"], "from": x["from_station"], "depart": x["depart"],
                                        "to": x["to_station"], "arrive": x["arrive"],
                                        "next_day": x["arrive_next_day"]} for x in out["hits"]],
                              "ups": out["ups"]}, ensure_ascii=False, indent=2))
        else:
            print(coverage)
            print(f"G({g_size}): " + _join_short(g_names))
            for t, x in sorted(hits.items(), key=lambda kv: kv[1]["arrive"]):
                up_list = sorted(k for k, v in ups.items() if t in v)
                print(f"  {t:7}{x['from_station']} {x['depart']} → {x['to_station']} {x['arrive']}"
                      f"{'+1' if x['arrive_next_day'] else ''}   上客站: {_join_short(up_list, 12)}")
            if fail_g:
                print("未解析/查询失败的收口站：" + _join_short(fail_g))
            print(f"（结果已落盘：{fp}）")
        return

    frm = resolve_station(stations, args.frm)
    to = resolve_station(stations, args.to)
    code2name = {s["code"]: s["name"] for s in stations}

    raw_rows, cached_at = get_trains(client, args.date, frm["code"], to["code"],
                                     refresh=getattr(args, "refresh", False),
                                     no_cache=getattr(args, "no_cache", False))
    rows = [parse_row(r, code2name) for r in raw_rows]

    wanted = [t.strip().upper() for t in args.train.split(",")] if getattr(args, "train", None) else None

    def hit(r: dict) -> bool:
        if wanted and r["train"].upper() not in wanted:
            return False
        if getattr(args, "after", None) and r["depart"] < args.after:
            return False
        if getattr(args, "before", None) and r["depart"] > args.before:
            return False
        if getattr(args, "arrive_after", None) and r["arrive"] < args.arrive_after:
            return False
        if getattr(args, "arrive_before", None) and r["arrive"] > args.arrive_before:
            return False
        return True

    rows = [r for r in rows if hit(r)]

    if args.cmd == "trains":
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print_table(rows)
            print(f"\n共 {len(rows)} 趟  {args.date}  {frm['name']}({frm['code']}) → {to['name']}({to['code']})")
            if cached_at:
                print(f"（读自本地缓存：{cached_at} 取，{QUERY_TTL_DAYS} 天内有效；余票为当时值，--refresh 可强制重查）")
    elif args.cmd == "price":
        for r in rows:
            data, _ = get_price(client, args.date, r["train_no"], r["from_no"], r["to_no"], r["seat_types"],
                                refresh=getattr(args, "refresh", False), no_cache=getattr(args, "no_cache", False))
            keys = {
                "A9": "商务座",
                "M": "一等座",
                "O": "二等座",
                "A4": "软卧",
                "A3": "硬卧",
                "A1": "硬座",
                "WZ": "无座",
                "A6": "高级软卧",
            }
            print(f"{r['train']}  {r['from_station']} {r['depart']} → {r['to_station']} {r['arrive']}")
            for k, label in keys.items():
                if data.get(k):
                    print(f"  {label}\t{data[k]}")
            if data.get("OT"):
                for item in data["OT"]:
                    print(f"  {item.get('type')}\t{item.get('price')}")
    else:
        if rows:
            stops, stop_cached = get_stops(client, args.date, rows[0]["train_no"], frm["code"], to["code"],
                                            refresh=getattr(args, "refresh", False),
                                            no_cache=getattr(args, "no_cache", False))
        else:
            stops, stop_cached = [], None
        if not stops:
            print("（无停站数据）")
        for s in stops:
            print(
                f"{s.get('station_no', ''):>3}  {s.get('station_name', ''):<10}"
                f"到 {s.get('arrive_time', '--'):<8}开 {s.get('start_time', '--'):<8}"
                f"停 {s.get('stopover_time', '--')}"
            )
        if stop_cached:
            print(f"（读自本地缓存：{stop_cached} 取）")


if __name__ == "__main__":
    main()
