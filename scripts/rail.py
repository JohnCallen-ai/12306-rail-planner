#!/usr/bin/env python3
"""12306 官方接口最小客户端：余票、票价、停站查询。

零第三方依赖，只用标准库。所有输出为 UTF-8 文本或 JSON，便于继续加工。适用于任意城市对。

用法：
    python rail.py stations --search 上海
    python rail.py trains  --date 2027-01-08 --from 出发城市 --to 目的城市 --after 18:00
    python rail.py trains  --date 2027-01-08 --from 出发城市 --to 目的城市 --arrive-before 08:00
    python rail.py price   --date 2027-01-08 --from 出发城市 --to 目的城市 --train V1187
    python rail.py stops   --date 2027-01-08 --from 出发城市 --to 目的城市 --train V1187
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://kyfw.12306.cn"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CACHE = Path(os.environ.get("RAIL_CACHE_DIR") or Path.home() / ".cache" / "12306-rail")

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


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="12306 余票/票价/停站查询，适用任意城市对")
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

    p3 = sub.add_parser("price", help="查指定车次票价")
    p3.add_argument("--date", required=True)
    p3.add_argument("--from", dest="frm", required=True)
    p3.add_argument("--to", required=True)
    p3.add_argument("--train", required=True)

    p4 = sub.add_parser("stops", help="查指定车次经停站")
    p4.add_argument("--date", required=True)
    p4.add_argument("--from", dest="frm", required=True)
    p4.add_argument("--to", required=True)
    p4.add_argument("--train", required=True)

    args = ap.parse_args()

    client = Client()
    client.init()
    stations = load_stations(client, refresh=getattr(args, "refresh", False))

    if args.cmd == "stations":
        key = args.search
        hits = [s for s in stations if key in s["name"] or key.lower() == s["pinyin"]]
        for s in hits[:40]:
            print(f"{s['name']}\t{s['code']}\t{s['pinyin']}")
        print(f"\n共 {len(hits)} 条")
        return

    frm = resolve_station(stations, args.frm)
    to = resolve_station(stations, args.to)
    code2name = {s["code"]: s["name"] for s in stations}

    rows = [parse_row(r, code2name) for r in query_trains(client, args.date, frm["code"], to["code"])]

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
    elif args.cmd == "price":
        for r in rows:
            data = query_price(client, args.date, r["train_no"], r["from_no"], r["to_no"], r["seat_types"])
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
        stops = query_stops(client, args.date, rows[0]["train_no"], frm["code"], to["code"]) if rows else []
        if not stops:
            print("（无停站数据）")
        for s in stops:
            print(
                f"{s.get('station_no', ''):>3}  {s.get('station_name', ''):<10}"
                f"到 {s.get('arrive_time', '--'):<8}开 {s.get('start_time', '--'):<8}"
                f"停 {s.get('stopover_time', '--')}"
            )


if __name__ == "__main__":
    main()
