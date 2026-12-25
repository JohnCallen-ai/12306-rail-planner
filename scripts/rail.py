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
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = "https://kyfw.12306.cn"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CACHE = Path(os.environ.get("RAIL_CACHE_DIR") or Path.home() / ".cache" / "12306-rail")
KB_PATH = Path(__file__).resolve().parent.parent / "references" / "stations-kb.json"
QUERY_TTL_DAYS = 7  # 时刻 / 经停 / 票价缓存有效期：只管路线合理性，不追余票；--refresh 可强制重查
_CACHE_LOCK = threading.RLock()
_TLS = threading.local()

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
    with _CACHE_LOCK:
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
    """原子写：并发查询同一 key 时不会留下半截 JSON。"""
    obj = {"ts": time.time(), "fetched_at": time.strftime("%Y-%m-%d %H:%M"), "data": data}
    f = _cache_path(kind, *parts)
    tmp = f.with_name(f.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    with _CACHE_LOCK:
        tmp.write_text(json.dumps(obj, ensure_ascii=False), "utf-8")
        os.replace(tmp, f)


def thread_client() -> Client:
    """每个工作线程独立会话；12306 的 CookieJar 不是线程安全的。"""
    c = getattr(_TLS, "client", None)
    if c is None:
        c = Client()
        c.init()
        _TLS.client = c
    return c


def parallel_map(fn, items: list, workers: int = 1) -> list:
    """保序并行 map，返回 [(True, value) | (False, exc)]；workers<=1 时走串行。"""
    def safe(it):
        try:
            return True, fn(it)
        except (Exception, SystemExit) as e:  # SystemExit 是 BaseException，需显式接住
            return False, e

    if workers <= 1 or len(items) <= 1:
        return [safe(it) for it in items]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(safe, it) for it in items]
        return [f.result() for f in futs]


def get_trains(client, date: str, frm_code: str, to_code: str, refresh=False, no_cache=False):
    """返回 (原始行列表, 缓存取数时间或 None)。同一 (日期, 出发, 到达) 7 天内直接读盘。"""
    if not no_cache and not refresh:
        c = cache_read("trains", date, frm_code, to_code)
        if c is not None:
            return c["data"], c["fetched_at"]
    client = client or thread_client()
    rows = query_trains(client, date, frm_code, to_code)
    if not no_cache:
        cache_write("trains", date, frm_code, to_code, data=rows)
    return rows, None


def get_stops(client, date: str, train_no: str, from_code: str, to_code: str, refresh=False, no_cache=False):
    if not no_cache and not refresh:
        c = cache_read("stops", date, train_no, from_code, to_code)
        if c is not None:
            return c["data"], c["fetched_at"]
    client = client or thread_client()
    data = query_stops(client, date, train_no, from_code, to_code)
    if not no_cache:
        cache_write("stops", date, train_no, from_code, to_code, data=data)
    return data, None


def get_price(client, date: str, train_no: str, from_no: str, to_no: str, seat_types: str, refresh=False, no_cache=False):
    if not no_cache and not refresh:
        c = cache_read("price", date, train_no, from_no, to_no)
        if c is not None:
            return c["data"], c["fetched_at"]
    client = client or thread_client()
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


# ---------------------------------------------------------------------------
# v2.3：时间轴 / 多跳链 / 先验坐标（绕路判定）
# ---------------------------------------------------------------------------
COORDS_PATH = Path(__file__).resolve().parent.parent / "references" / "city-coords.json"
SEAT_LABELS = {
    "A9": "商务座", "M": "一等座", "O": "二等座", "A4": "软卧", "A3": "硬卧",
    "AI": "一等卧", "AJ": "二等卧", "A1": "硬座", "WZ": "无座", "A6": "高级软卧",
}
SLEEPER_LABELS = ("高级软卧", "软卧", "一等卧", "硬卧", "二等卧", "动卧")
# 票价接口的动卧叫法（一等卧/二等卧）与余票串里的叫法（软卧/硬卧/动卧）对应关系
SEAT_ALIASES = {
    "一等卧": ("一等卧", "软卧", "动卧"),
    "二等卧": ("二等卧", "硬卧"),
    "软卧": ("软卧", "动卧", "一等卧"),
    "硬卧": ("硬卧", "二等卧"),
}


def seat_avail(seats: dict, label: str | None):
    """某席别是否有余票：True 有 / False 无 / None 余票串里没这个席别（未知）。"""
    if not label:
        return None
    for k in SEAT_ALIASES.get(label, (label,)):
        if k in seats:
            return seats[k] not in (None, "", "—", "无", "0", "*")
    return None


def hm(t: str | None) -> int | None:
    """'HH:MM' → 当日分钟数。"""
    if not t:
        return None
    try:
        h, m = t.split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        return None


def fmt_min(x: int) -> str:
    x %= 1440
    return f"{x // 60:02d}:{x % 60:02d}"


def load_coords() -> dict:
    if not COORDS_PATH.exists():
        return {"coords": {}}
    try:
        return json.loads(COORDS_PATH.read_text("utf-8"))
    except Exception:
        return {"coords": {}}


def kb_station_index(kb: dict) -> dict:
    """站名 → {prov, city}。"""
    m: dict[str, dict] = {}
    for prov, v in kb.get("provinces", {}).items():
        for city, cv in v.get("cities", {}).items():
            for nm, _c in cv.get("stations", []):
                m.setdefault(nm, {"prov": prov, "city": city})
    return m


def corridor_t(origin_lnglat, dest_lnglat, p_lnglat) -> float | None:
    """走廊投影：t=(P-O)·(D-O)/|D-O|²。t<0 在起点身后（折返），t>1 越过终点。"""
    try:
        ox, oy = origin_lnglat
        dx, dy = dest_lnglat[0] - ox, dest_lnglat[1] - oy
        den = dx * dx + dy * dy
        if den <= 0:
            return None
        return ((p_lnglat[0] - ox) * dx + (p_lnglat[1] - oy) * dy) / den
    except Exception:
        return None


def _seq_minutes(stops: list[dict]) -> list:
    """经停表 → [(到达(自始发起累计分钟), 开车累计分钟)]，处理跨零点。"""
    res: list = []
    off = 0
    last = -1
    for s in stops:
        a = s.get("arrive_time") or ""
        d = s.get("start_time") or ""
        ta = hm(a) if a else None
        td = hm(d) if d else None
        if ta is None:
            ta = td
        if td is None:
            td = ta
        if ta is None:
            res.append(None)
            continue
        while ta + off < last:
            off += 1440
        if td + off < ta + off:
            td += 1440
        last = max(ta + off, td + off)
        res.append((ta + off, td + off))
    return res


def enumerate_chains(edges: list[dict], start_stations: set[str], accept: set[str],
                     after_min: int, deadline: int, margin: int,
                     max_transfers: int, cap: int = 20000,
                     overnight: bool = False) -> tuple[list[list[dict]], bool]:
    """在带时间（分钟，day0 00:00 起算）的有向边集上枚举 起点→accept 的所有时间可行链。

    deadline 是绝对分钟上限（次日 arrive-before）；默认允许当日到达（如 22:28 也早于次日 12:00）。
    overnight=True 时才强制要求跨日到达（arr_abs >= 1440），用于“必须过夜/必须次日到”的场景。
    纯函数、不联网：可用合成小图做回归测试。
    返回 (chains, truncated)。每条链 = 边列表；换乘次数 = len(chain)-1。
    """
    by_from: dict[str, list[dict]] = {}
    for e in edges:
        by_from.setdefault(e["from_st"], []).append(e)
    for lst in by_from.values():
        lst.sort(key=lambda e: e["dep_abs"])
    results: list[list[dict]] = []
    max_legs = max_transfers + 1
    truncated = False

    def dfs(node: str, ready: int, legs: list[dict], visited: set[str]) -> None:
        nonlocal truncated
        if len(legs) >= 1 and node in accept:
            # 到达规则：只按绝对分钟判断是否超过“次日 arrive-before”的最终时限；当日 22:28 也 <= 次日 12:00。
            # 只有明确要求过夜（overnight=True）才强制跨日到达。
            a = legs[-1]["arr_abs"]
            if a > deadline:
                return
            if overnight and a < 1440:
                return
            results.append(list(legs))
            if len(results) >= cap:
                truncated = True
            return
        if len(legs) >= max_legs or truncated:
            return
        for e in by_from.get(node, []):
            if e["dep_abs"] < ready:
                continue
            if e["arr_abs"] > deadline:
                continue
            nxt = e["to_st"]
            if nxt in visited:
                continue
            visited.add(nxt)
            legs.append(e)
            dfs(nxt, e["arr_abs"] + margin, legs, visited)
            legs.pop()
            visited.remove(nxt)
            if truncated:
                return

    for s in sorted(start_stations):
        dfs(s, after_min, [], {s})
        if truncated:
            break
    return results, truncated


def make_edge(row: dict, from_st: str, dep_abs: int, arr_abs: int, src: str,
              from_no: str | None = None, to_no: str | None = None) -> dict:
    return {
        "train": row["train"], "train_no": row.get("train_no", ""),
        "from_st": from_st, "to_st": row["to_station"],
        "from_code": row.get("from_code"), "to_code": row.get("to_code"),
        "from_no": from_no or row.get("from_no"), "to_no": to_no or row.get("to_no"),
        "seat_types": row.get("seat_types", ""),
        "dep": fmt_min(dep_abs), "arr": fmt_min(arr_abs),
        "dep_abs": dep_abs, "arr_abs": arr_abs,
        "seats": row.get("seats", {}), "day": dep_abs // 1440, "src": src,
    }


def add_days(date: str, days: int) -> str:
    import datetime
    d = datetime.date.fromisoformat(date) + datetime.timedelta(days=days)
    return d.isoformat()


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
    p5.add_argument("--workers", type=int, default=4, help="并发取数线程数，默认 4；被风控时降到 1-2")

    p6 = sub.add_parser("gateway", help="收口站倒推（综合方案，默认）：直达兜底→收口站表G→收口站查→stops展开上客站→前段可达→到达端最后一公里→多跳链路")
    p6.add_argument("--date", required=True)
    p6.add_argument("--from", dest="frm", required=True, help="出发城市，如 南昌")
    p6.add_argument("--to", required=True, help="终到站，如 上海南（只认这个站；同城其他站走“最后一公里”接驳）")
    p6.add_argument("--accept", help="可接受的终到站，逗号分隔；默认=--to 本身。同城其他站自动作为接驳门户")
    p6.add_argument("--arrive-before", dest="arrive_before", required=True,
                    help="最晚到达（按次日 HH:MM 计，如 12:00 即不晚于次日 12:00；当日 22:28 等更早到达也算）")
    p6.add_argument("--overnight", action="store_true",
                    help="必须过夜/跨日到达（arr_abs >= 次日 00:00）；默认不要求，当日到达若早于次日时限也算")
    p6.add_argument("--after", help="前段发车下限，如 18:00")
    p6.add_argument("--province", required=True, help="出发省，如 江西：G 与上客站按 该省+邻省 过滤")
    p6.add_argument("--margin", type=int, default=30, help="换乘最小余量（分钟），默认 30")
    p6.add_argument("--max-transfers", dest="max_transfers", type=int, default=3,
                    help="最多换乘次数 N（含到达端同城接驳），默认 3 → 最多 4 段车")
    p6.add_argument("--cap", type=int, default=20000, help="链路上限（防止组合爆炸），默认 20000")
    p6.add_argument("--skip-front", dest="skip_front", action="store_true", help="跳过前段可达查询（调试用）")
    p6.add_argument("--json", action="store_true")
    p6.add_argument("--refresh", action="store_true")
    p6.add_argument("--no-cache", dest="no_cache", action="store_true")
    p6.add_argument("--workers", type=int, default=4, help="并发取数线程数，默认 4；被风控时降到 1-2")

    p7 = sub.add_parser("plan", help="读 gateway 结果 → 算价格/席别 → 绕路判定 → 分组+★优选（全量不删）")
    p7.add_argument("--gateway", help="gateway 结果 JSON 路径；缺省按 --date/--to 自动找缓存")
    p7.add_argument("--date", help="出发日（缺省取 gateway 文件里的）")
    p7.add_argument("--to", help="终到站（用于自动找 gateway 缓存）")
    p7.add_argument("--budget", type=float, help="总价上限（元）；超预算不删，只标超")
    p7.add_argument("--berth", default="any", choices=["any", "sleeper", "seat"], help="夜车席别偏好：sleeper=要卧铺")
    p7.add_argument("--max-transfers", dest="max_transfers", type=int, help="只保留 ≤N 次换乘（缺省取 gateway 的）")
    p7.add_argument("--overnight", action="store_true",
                    help="只保留跨日到达（过夜）；缺省取 gateway 的 overnight 设置")
    p7.add_argument("--detour-tol", dest="detour_tol", type=float, default=-0.05,
                    help="走廊投影容差：换乘站 t<容差 判绕路，默认 -0.05")
    p7.add_argument("--show-detour", dest="show_detour", action="store_true", help="把 D 组（绕路/不推荐）也打印出来")
    p7.add_argument("--top", type=int, default=5, help="每组 ★ 优选条数，默认 5")
    p7.add_argument("--no-price", dest="no_price", action="store_true", help="不查票价（只看时刻，秒出）")
    p7.add_argument("--out", help="另存 Markdown 结果文件路径")
    p7.add_argument("--json", action="store_true")
    p7.add_argument("--refresh", action="store_true")
    p7.add_argument("--no-cache", dest="no_cache", action="store_true")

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
        # 先并发取数（保序回填），再按原顺序解析，保证结果与串行一致。
        work_idx = [i for i, it in enumerate(hub_items) if not it.get("err")]
        work_items = [hub_items[i] for i in work_idx]
        fetched = parallel_map(
            lambda it: get_trains(None, args.date, it["code"], to["code"],
                                  refresh=args.refresh, no_cache=args.no_cache),
            work_items, args.workers,
        )
        got = {i: r for i, r in zip(work_idx, fetched)}
        for i, it in enumerate(hub_items):
            if it.get("err"):
                failed.append(f"{it['name']}（{it['err']}）")
                continue
            hub = {"name": it["name"], "code": it["code"]}
            covered.append(it["label"] or hub["name"])
            ok, val = got[i]
            if not ok:
                msg = str(val).splitlines()[0] if str(val) else "查询失败"
                failed.append(f"{it['label'] or it['name']}（{msg}）")
                continue
            raw, cached_at = val
            if cached_at:
                cache_hits += 1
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
        accept = ({x.strip() for x in args.accept.split(",") if x.strip()} if args.accept else {to["name"]})
        accept.add(to["name"])
        city_st = kb_city_stations(kb, to["name"])            # 终到城市全部站（含终到站自身）
        portal_all = [s for s in city_st if s not in accept]   # 同城门户：走“最后一公里”接驳
        frm_city = kb_city_stations(kb, frm["name"])           # 出发城市全部站（起点集合）
        code2name = {s["code"]: s["name"] for s in stations}
        name2code = {s["name"]: s["code"] for s in stations}
        after_min = hm(args.after) if args.after else 0
        ab_min = hm(args.arrive_before)
        deadline = 1440 + ab_min
        margin = args.margin
        max_tr = args.max_transfers

        def valid_row(r: dict) -> bool:
            return r["arrive"] != "24:00" and r["duration"] != "99:59" and bool(r["arrive"]) and bool(r["depart"])

        overnight = bool(getattr(args, "overnight", False))

        def arr_abs_pair(r: dict):
            dep = hm(r["depart"])
            arr = hm(r["arrive"])
            if dep is None or arr is None:
                return None, None
            return dep, arr + (1440 if (r["arrive_next_day"] or arr < dep) else 0)

        def qual(r: dict) -> bool:
            """到达时限按绝对分钟判断：<= 次日 arrive-before；当日 22:28 也早于次日 12:00。
            只有显式 --overnight 才要求跨日到达。"""
            _dep, aa = arr_abs_pair(r)
            if aa is None or aa > deadline:
                return False
            if overnight and aa < 1440:
                return False
            return True

        def dep_ok(r: dict) -> bool:
            return not args.after or r["depart"] >= args.after

        # 1) 直达兜底：出发城市 → 终到城市（12306 城市对查询会返回同城全部站）
        raw, _ = get_trains(client, args.date, frm["code"], to["code"],
                            refresh=args.refresh, no_cache=args.no_cache)
        direct_all = [parse_row(x, code2name) for x in raw]
        direct_all = [r for r in direct_all if valid_row(r)]
        # 用于种 G 的“到达合格”集合（不按 --after 裁剪，避免收口站表因早班车被砍小）
        direct_accept_all = [r for r in direct_all if r["to_station"] in accept and qual(r)]
        direct_portal_all = [r for r in direct_all if r["to_station"] in portal_all and qual(r)]
        # 覆盖声明/直达组只统计同时满足 --after 的直达车
        direct = [r for r in direct_accept_all if dep_ok(r)]
        direct_portal = [r for r in direct_portal_all if dep_ok(r)]

        # 2) G = 直达车（终到 + 同城门户）stops 并集，按 出发省+邻省 过滤，排除终到城市各站
        g_names: list[str] = []
        seen_g: set[str] = set()
        for r in direct_accept_all + direct_portal_all:
            st, _ = get_stops(client, args.date, r["train_no"], r["from_code"], r["to_code"],
                              refresh=args.refresh, no_cache=args.no_cache)
            for s in st:
                nm = s.get("station_name")
                if not nm or nm in city_st or nm in seen_g:
                    continue
                if name2prov.get(nm) not in scope:
                    continue
                seen_g.add(nm)
                g_names.append(nm)
        g_size = len(g_names)

        # 3) 收口站逐个查 → 到达车次（终到 + 同城门户）；4) stops 展开上客站 + 自愈
        hit_rows: dict[str, dict] = {}
        hit_stops: dict[str, list] = {}
        fail_g: list[str] = []
        ups: dict[str, set] = {}
        healed: list[str] = []
        queue = list(g_names)
        failed_stops: list[str] = []
        for _rd in range(3):
            new_hits: dict[str, dict] = {}
            q_codes = [nm for nm in queue if name2code.get(nm)]
            q_res = parallel_map(
                lambda nm: get_trains(None, args.date, name2code[nm], to["code"],
                                      refresh=args.refresh, no_cache=args.no_cache),
                q_codes, args.workers,
            )
            q_map = dict(zip(q_codes, q_res))
            for nm in queue:
                code = name2code.get(nm)
                if not code:
                    if nm in g_names:
                        fail_g.append(nm)
                    continue
                ok, val = q_map[nm]
                if not ok:
                    if nm in g_names:
                        fail_g.append(nm)
                    continue
                raw2, _ = val
                for x in (parse_row(r, code2name) for r in raw2):
                    if not valid_row(x) or not qual(x):
                        continue
                    if x["to_station"] not in accept and x["to_station"] not in portal_all:
                        continue
                    if x["train"] not in hit_rows and x["train"] not in new_hits:
                        new_hits[x["train"]] = x
            if not new_hits:
                break
            hit_rows.update(new_hits)
            next_q: list[str] = []
            train_items = list(new_hits.items())
            stop_res = parallel_map(
                lambda tx: get_stops(None, args.date, tx[1]["train_no"], tx[1]["from_code"], tx[1]["to_code"],
                                     refresh=args.refresh, no_cache=args.no_cache),
                train_items, args.workers,
            )
            for (t, x), (ok, val) in zip(train_items, stop_res):
                if not ok:
                    failed_stops.append(t)
                    continue
                st, _ = val
                hit_stops[t] = st
                names = [s.get("station_name") for s in st]
                for nm in names[:-1]:
                    if nm and nm not in city_st and name2prov.get(nm) in scope:
                        ups.setdefault(nm, set()).add(t)
                if len(names) >= 2:
                    prev = names[-2]
                    if prev and prev not in seen_g and prev not in city_st and name2prov.get(prev) in scope:
                        seen_g.add(prev)
                        healed.append(prev)
                        next_q.append(prev)
            if not next_q:
                break
            queue = next_q

        # 4b) 到达端最后一公里：夜车落在同城门户（如 上海松江）→ 查 门户→终到城市 的早班接驳
        portals_hit = []
        for x in hit_rows.values():
            if x["to_station"] in portal_all and x["to_station"] not in portals_hit:
                portals_hit.append(x["to_station"])
        conn_rows: list[dict] = []
        conn_proxy = False
        done_src: set[str] = set()
        srcs = list(portals_hit)
        for _hop in range(2):  # 最多两跳接驳（门户→门户→终到站）
            new_src: list[str] = []
            for p in srcs:
                if p in done_src:
                    continue
                done_src.add(p)
                code = name2code.get(p)
                if not code:
                    continue
                raw_c = []
                try:  # 接驳发生在次日早上，按 date+1 查；超过预售期则以当日时刻表替代（proxy）
                    raw_c, _ = get_trains(client, add_days(args.date, 1), code, to["code"],
                                          refresh=args.refresh, no_cache=args.no_cache)
                except SystemExit:
                    conn_proxy = True
                    try:
                        raw_c, _ = get_trains(client, args.date, code, to["code"],
                                              refresh=args.refresh, no_cache=args.no_cache)
                    except SystemExit:
                        raw_c = []
                for x in (parse_row(r, code2name) for r in raw_c):
                    if not valid_row(x):
                        continue
                    if x["to_station"] not in accept and x["to_station"] not in portal_all:
                        continue
                    conn_rows.append(x)
                    if (x["to_station"] in portal_all and x["to_station"] not in done_src
                            and x["to_station"] not in new_src):
                        new_src.append(x["to_station"])
            srcs = new_src
            if not srcs:
                break

        # 5) 前段可达：出发城市 → 上客站（按上客站保序并发）
        front: dict[str, list] = {}
        f_names = [nm for nm in ([] if args.skip_front else ups) if name2code.get(nm)]
        f_res = parallel_map(
            lambda nm: get_trains(None, args.date, frm["code"], name2code[nm],
                                  refresh=args.refresh, no_cache=args.no_cache),
            f_names, args.workers,
        )
        for nm, (ok, val) in zip(f_names, f_res):
            if not ok:
                continue
            raw3, _ = val
            rs = [parse_row(r, code2name) for r in raw3]
            rs = [r for r in rs if valid_row(r)]
            if args.after:
                rs = [r for r in rs if r["depart"] >= args.after]
            front[nm] = rs

        # 6) 建边：所有候选乘车段（统一用 day0 00:00 起的绝对分钟数）
        edges: list[dict] = []
        seen_e: set = set()

        def push(e: dict) -> None:
            k = (e["train"], e["from_st"], e["to_st"], e["dep_abs"], e["arr_abs"])
            if k in seen_e:
                return
            seen_e.add(k)
            edges.append(e)

        for r in direct_all:
            dep = hm(r["depart"])
            arr = hm(r["arrive"])
            if dep is None or arr is None:
                continue
            arr_abs = arr + (1440 if (r["arrive_next_day"] or arr < dep) else 0)
            push(make_edge(r, r["from_station"], dep, arr_abs, "direct"))
        for nm, rs in front.items():
            for r in rs:
                # 「起点同城 → 起点同城」的市内摆渡（如 南昌站→南昌西站）不算一段前段，直接丢掉
                if r["to_station"] in frm_city and r["from_station"] in frm_city:
                    continue
                dep = hm(r["depart"])
                arr = hm(r["arrive"])
                if dep is None or arr is None:
                    continue
                arr_abs = arr + (1440 if (r["arrive_next_day"] or arr < dep) else 0)
                push(make_edge(r, r["from_station"], dep, arr_abs, "front"))
        for t, x in hit_rows.items():
            st = hit_stops.get(t) or []
            seq = _seq_minutes(st)
            names = [s.get("station_name") for s in st]
            arr_h = hm(x["arrive"])
            if not names or names[-1] != x["to_station"] or arr_h is None:
                continue
            arr_abs = 1440 + arr_h  # 夜车到达按次日清晨计
            dest_seq = seq[-1][0] if seq and seq[-1] else None
            if dest_seq is None:
                continue
            for i, s in enumerate(st[:-1]):
                nm = names[i]
                sm = seq[i] if i < len(seq) else None
                if not nm or not sm or sm[1] is None:
                    continue
                if nm in city_st or name2prov.get(nm) not in scope:
                    continue
                travel = dest_seq - sm[1]
                if travel <= 0:
                    continue
                dep_abs = arr_abs - travel
                if dep_abs < 0:
                    continue
                e = make_edge(x, nm, dep_abs, arr_abs, "hit",
                              from_no=str(s.get("station_no") or ""), to_no=str(x.get("to_no") or ""))
                e["from_code"] = name2code.get(nm)
                push(e)
        for x in conn_rows:
            dep = hm(x["depart"])
            arr = hm(x["arrive"])
            if dep is None or arr is None:
                continue
            dep_abs = 1440 + dep
            arr_abs = 1440 + arr + (1440 if arr < dep else 0)
            push(make_edge(x, x["from_station"], dep_abs, arr_abs, "conn"))

        # 7) 枚举 起点→accept 的全部时间可行链（≤ max_transfers 次换乘）
        raw_chains, truncated = enumerate_chains(
            edges, set(frm_city), accept, after_min, deadline, margin, max_tr, cap=args.cap,
            overnight=overnight)
        chains: list[list[dict]] = []
        seen_c: set = set()
        for c in raw_chains:
            k = tuple((e["train"], e["from_st"], e["to_st"]) for e in c)
            if k in seen_c:
                continue
            seen_c.add(k)
            chains.append(c)
        by_tr: dict[int, int] = {}
        for c in chains:
            by_tr[len(c) - 1] = by_tr.get(len(c) - 1, 0) + 1
        hit_accept_n = sum(1 for x in hit_rows.values() if x["to_station"] in accept)
        hit_portal_n = sum(1 for x in hit_rows.values() if x["to_station"] in portal_all)
        coverage = (f"到达车次：直达兜底 {len(direct)} 趟（终到{','.join(sorted(accept))}）＋同城门户直达 {len(direct_portal)} 趟"
                    f" → G {g_size} 站（{args.province}+邻省过滤，{args.date} 图）→ 收口站命中 {len(hit_rows)} 趟"
                    f"（到终到站 {hit_accept_n} / 到同城门户 {hit_portal_n}）→ 上客站 {len(ups)} 个 → 前段查 {len(front)} 站"
                    f" → 自愈新增 {len(healed)} 站" + (f"（{','.join(healed)}）" if healed else "")
                    + f" → 同城接驳 {len(conn_rows)} 段（门户 {'、'.join(portals_hit) or '无'}）"
                    + ("〔接驳为邻日时刻表替代〕" if conn_proxy else "")
                    + f" → 建边 {len(edges)} 条 → 链路 {len(chains)} 条（换乘次数分布 {dict(sorted(by_tr.items()))}）"
                    + ("〔已达 cap，结果被截断〕" if truncated else ""))
        out = {
            "meta": {
                "built_at": time.strftime("%Y-%m-%d %H:%M"), "version": "v2.3",
                "date": args.date, "from": frm["name"], "to": to["name"], "accept": sorted(accept),
                "city_stations": city_st, "portals": portal_all, "frm_city": frm_city,
                "arrive_before": args.arrive_before, "after": args.after,
                "overnight": overnight,
                "margin": margin, "max_transfers": max_tr,
                "province": args.province, "scope": sorted(scope),
                "conn_proxy": conn_proxy,
            },
            "stats": {"direct": len(direct), "direct_portal": len(direct_portal), "G": g_size,
                      "hits": len(hit_rows), "hits_accept": hit_accept_n, "hits_portal": hit_portal_n,
                      "conn_rows": len(conn_rows), "ups": len(ups), "front": len(front),
                      "edges": len(edges), "chains": len(chains), "chains_by_transfers": by_tr,
                      "by_transfers": {str(k): v for k, v in by_tr.items()},
                      "truncated": truncated, "healed": healed, "fail_g": fail_g,
                      "fail_stops": failed_stops},
            "coverage": coverage,
            "G": g_names + healed,
            "direct": direct,
            "hits": list(hit_rows.values()),
            "ups": {k: sorted(v) for k, v in ups.items()},
            "front": {k: [{"train": r["train"], "from": r["from_station"], "depart": r["depart"],
                           "to": r["to_station"], "arrive": r["arrive"]} for r in v] for k, v in front.items()},
            "edges": edges,
        }
        gd = CACHE / "gateway"
        gd.mkdir(parents=True, exist_ok=True)
        fp = gd / f"gateway_{to['code']}_{args.date}.json"
        fp.write_text(json.dumps(out, ensure_ascii=False), "utf-8")
        if args.json:
            print(json.dumps({"meta": out["meta"], "stats": out["stats"], "coverage": coverage,
                              "chains": [[{"train": e["train"], "from": e["from_st"], "dep": e["dep"],
                                           "to": e["to_st"], "arr": e["arr"], "day": e["day"]} for e in c]
                                         for c in chains]}, ensure_ascii=False, indent=2))
        else:
            print(coverage)
            print(f"G({g_size}): " + _join_short(g_names + healed))
            print(f"（结果已落盘：{fp}；下一步：rail.py plan --gateway {fp} --budget N --berth sleeper）")
        return

    if args.cmd == "plan":
        gd = CACHE / "gateway"
        gpath = Path(args.gateway) if args.gateway else None
        if gpath is None:
            if not (args.date and args.to):
                raise SystemExit("plan 需要 --gateway 文件，或同时给 --date 与 --to 自动找缓存")
            to_r = resolve_station(stations, args.to)
            gpath = gd / f"gateway_{to_r['code']}_{args.date}.json"
        if not gpath.exists():
            raise SystemExit(f"找不到 gateway 结果：{gpath}（先跑 gateway）")
        gw = json.loads(gpath.read_text("utf-8"))
        meta = gw["meta"]
        if not gw.get("edges"):
            raise SystemExit("这份 gateway 结果里没有 edges —— 请用 v2.3 的 gateway 重新跑一遍")
        date = args.date or meta["date"]
        edges = gw["edges"]
        max_tr = args.max_transfers if args.max_transfers is not None else meta.get("max_transfers", 3)
        after_min = hm(meta.get("after")) if meta.get("after") else 0
        ab_min = hm(meta["arrive_before"])
        deadline = 1440 + ab_min
        overnight = bool(getattr(args, "overnight", False) or meta.get("overnight", False))
        margin = int(meta.get("margin", 30))
        accept = set(meta["accept"])
        frm_city = set(meta["frm_city"])
        raw_chains, truncated = enumerate_chains(edges, frm_city, accept, after_min, deadline, margin, max_tr,
                                                 overnight=overnight)
        chains: list[list[dict]] = []
        seen_c: set = set()
        for c in raw_chains:
            k = tuple((e["train"], e["from_st"], e["to_st"]) for e in c)
            if k in seen_c:
                continue
            seen_c.add(k)
            chains.append(c)

        # 绕路判定：换乘站相对 起点城市→终点城市 走廊的投影 t < tol → 绕路
        kb = load_kb()
        st_idx = kb_station_index(kb)
        coords = load_coords().get("coords", {})
        to_prov = st_idx.get(meta["to"], {}).get("prov", "")
        frm_prov = st_idx.get(meta["from"], {}).get("prov", "")
        O = coords.get(frm_prov, {}).get(st_idx.get(meta["from"], {}).get("city", ""))
        D = coords.get(to_prov, {}).get(st_idx.get(meta["to"], {}).get("city", ""))
        tol = args.detour_tol

        def via_info(chain: list[dict]) -> tuple[bool, float | None, list]:
            if not O or not D:
                return False, None, []
            ts = []
            for e in chain[:-1]:
                si = st_idx.get(e["to_st"])
                xy = coords.get(si["prov"], {}).get(si["city"]) if si else None
                if not xy:
                    continue
                t = corridor_t(O, D, xy)
                if t is not None:
                    ts.append((round(t, 3), e["to_st"]))
            if not ts:
                return False, None, []
            mn = min(ts, key=lambda x: x[0])
            return (mn[0] < tol), mn[0], ts

        # 票价
        def _money(v) -> float | None:
            try:
                return float(str(v).replace("¥", "").replace("元", "").replace(",", "").strip())
            except Exception:
                return None

        price_cache: dict = {}

        def leg_price(e: dict) -> dict:
            key = (e["train_no"], e.get("from_no"), e.get("to_no"), e.get("seat_types"))
            if key in price_cache:
                return price_cache[key]
            if args.no_price or not e.get("train_no") or not e.get("from_no") or not e.get("to_no"):
                price_cache[key] = {}
                return {}
            try:
                data, _ = get_price(client, date, e["train_no"], e["from_no"], e["to_no"],
                                    e.get("seat_types", ""), refresh=args.refresh, no_cache=args.no_cache)
            except (SystemExit, Exception):
                data = {}
            row = {}
            for k, label in SEAT_LABELS.items():
                m = _money(data.get(k)) if isinstance(data, dict) else None
                if m is not None:
                    row[label] = m
            if isinstance(data, dict):
                for item in (data.get("OT") or []):
                    if isinstance(item, dict):
                        lab = SEAT_LABELS.get(item.get("type"), item.get("type"))
                        m = _money(item.get("price"))
                    else:
                        parts = str(item).replace(":", " ").replace("：", " ").split()
                        lab = SEAT_LABELS.get(parts[0], parts[0]) if parts else None
                        m = _money(parts[-1]) if len(parts) >= 2 else None
                    if lab and m is not None and lab not in row:
                        row[lab] = m
            price_cache[key] = row
            return row

        plans = []
        for chain in chains:
            transfers = len(chain) - 1
            is_detour, min_t, ts = via_info(chain)
            legs_out = []
            total = 0.0
            missing_price = False
            sleep_note = ""
            overnight_idx = None
            for i, e in enumerate(chain):
                cross = e["dep_abs"] < 1440 <= e["arr_abs"]
                if cross:
                    overnight_idx = i
            if overnight_idx is None:
                # 没有跨零点段：只有次日发车（00:00 后）或跨日到达的段才算夜车；
                # 当日 18:40→22:28 这种直达不算过夜，不能套“卧铺”偏好。
                cands = [i for i, e in enumerate(chain) if e["dep_abs"] >= 1440 or e["arr_abs"] > 1440]
                overnight_idx = max(cands, key=lambda i: chain[i]["arr_abs"] - chain[i]["dep_abs"]) if cands else None
            for i, e in enumerate(chain):
                pr = leg_price(e)
                is_night = (i == overnight_idx)
                chosen = None
                if is_night and args.berth == "sleeper":
                    cand = {k: v for k, v in pr.items() if k in SLEEPER_LABELS}
                elif is_night and args.berth == "seat":
                    cand = {k: v for k, v in pr.items() if k not in SLEEPER_LABELS}
                else:
                    cand = dict(pr)
                if cand:
                    chosen = min(cand.items(), key=lambda kv: kv[1])
                    total += chosen[1]
                elif pr:
                    chosen = min(pr.items(), key=lambda kv: kv[1])
                    total += chosen[1]
                else:
                    if not args.no_price:
                        missing_price = True
                avail = None
                if chosen:
                    avail = seat_avail(e.get("seats") or {}, chosen[0])
                legs_out.append({
                    "train": e["train"], "from": e["from_st"], "dep": e["dep"],
                    "to": e["to_st"], "arr": e["arr"], "day": e["day"],
                    "seat": chosen[0] if chosen else None, "price": chosen[1] if chosen else None,
                    "night": is_night, "src": e["src"], "avail": avail,
                })
            # 夜车卧铺是否有余票（取夜车段的 seats）
            berth_ok = None
            if overnight_idx is not None:
                seats = chain[overnight_idx].get("seats") or {}
                flags = [seat_avail(seats, k) for k in ("软卧", "硬卧", "动卧", "高级软卧")]
                if any(f is True for f in flags):
                    berth_ok = True
                    sleep_note = "卧铺有余票"
                elif any(f is False for f in flags):
                    berth_ok = False
                    sleep_note = "卧铺无余票/无卧铺席别"
                else:
                    sleep_note = "卧铺余票未知"
            # 换乘等待
            waits = [(chain[i + 1]["dep_abs"] - chain[i]["arr_abs"]) for i in range(len(chain) - 1)]
            max_wait = max(waits) if waits else 0
            over_budget = (args.budget is not None and not missing_price and total > args.budget)
            no_berth = (args.berth == "sleeper" and overnight_idx is not None and berth_ok is False)
            plans.append({
                "group": None, "transfers": transfers, "legs": legs_out,
                "arrive": chain[-1]["arr_abs"], "arrive_str": fmt_min(chain[-1]["arr_abs"]) + ("+1" if chain[-1]["arr_abs"] >= 1440 else ""),
                "arrive_station": chain[-1]["to_st"], "total": None if (missing_price or args.no_price) else round(total, 1),
                "min_t": min_t, "detour": is_detour, "via_t": ts,
                "max_wait": max_wait, "berth_ok": berth_ok, "sleep_note": sleep_note,
                "over_budget": over_budget, "no_berth": no_berth, "missing_price": missing_price,
                "star": False,
            })

        # 分组：直达 / A=1换乘 / B=2换乘 / C=3换乘 / D=绕路（只按几何判，不删）
        # 预算超、要卧铺却没卧铺：留在原组，只打标（筛选后移，不丢候选）
        for p in plans:
            p["notes"] = []
            if p["over_budget"]:
                p["notes"].append(f"超预算{args.budget:g}")
            if p["no_berth"]:
                p["notes"].append("夜车无卧铺余票")
            if p["missing_price"]:
                p["notes"].append("票价未取")
            if p["detour"]:
                p["group"] = "D"
                p["reason"] = f"绕路（走廊投影 t={p['min_t']} < 容差 {tol}）"
            else:
                p["group"] = {0: "直达", 1: "A", 2: "B", 3: "C"}.get(p["transfers"], "C")
                p["reason"] = ""
        # ★ 优选：先保证满足预算+卧铺，再按 到达早 → 换乘少 → 最长等待≤2h → 总价低
        for grp in ("直达", "A", "B", "C"):
            pool = [p for p in plans if p["group"] == grp]
            pool.sort(key=lambda p: (1 if (p["over_budget"] or p["no_berth"]) else 0,
                                     1 if any(l.get("avail") is False for l in p["legs"]) else 0,
                                     p["arrive"], p["transfers"], 1 if p["max_wait"] > 120 else 0,
                                     p["total"] if p["total"] is not None else 9e9))
            for p in pool[: max(0, args.top)]:
                p["star"] = True

        # 绝对时间挂到 legs 上（算等待时间 / 打印 +1）
        for p, chain in zip(plans, chains):
            for i, l in enumerate(p["legs"]):
                l["dep_abs"] = chain[i]["dep_abs"]
                l["arr_abs"] = chain[i]["arr_abs"]
            for i in range(len(p["legs"]) - 1):
                w = p["legs"][i + 1]["dep_abs"] - p["legs"][i]["arr_abs"]
                p["legs"][i]["wait_min"] = w
                p["legs"][i]["wait_str"] = f"{w // 60}h{w % 60:02d}" if w >= 60 else f"{w}分"

        def chain_str(p: dict) -> str:
            s = []
            for i, l in enumerate(p["legs"]):
                arr = l["arr"] + ("+1" if l["arr_abs"] >= 1440 and l["dep_abs"] < 1440 else "")
                if l["arr_abs"] >= 1440 and l["dep_abs"] >= 1440:
                    arr = l["arr"]  # 同一天（次日上午）
                seat = f"〔{l['seat']} {l['price']:g}{'·无票' if l.get('avail') is False else ''}〕" if l["seat"] else ""
                s.append(f"{l['train']} {l['from']} {l['dep']}→{l['to']} {arr}{seat}")
                if i < len(p["legs"]) - 1:
                    s.append(f" 换{p['legs'][i]['wait_str']} ")
            return "".join(s)

        def money_str(p: dict) -> str:
            if p["total"] is None:
                return "未取价" if args.no_price else "票价未取"
            bits = [f"{l['seat']}{l['price']:g}" if l["seat"] else "?" for l in p["legs"]]
            return f"{p['total']:g}（" + "+".join(bits) + "）"

        labels = {"直达": "直达（0 换乘）", "A": "A 组（1 换乘）", "B": "B 组（2 换乘，含到达端同城接驳）",
                  "C": "C 组（3 换乘）", "D": "D 组（绕路 / 不推荐，默认折叠）"}
        counts = {g: sum(1 for p in plans if p["group"] == g) for g in ("直达", "A", "B", "C", "D")}
        list_detour = args.show_detour or args.json
        lines: list[str] = []
        arr_rule = f"次日 {meta['arrive_before']} 前到" + ("（必须过夜/跨日到）" if overnight else "（当日到达也算）")
        lines.append(f"# 方案清单  {meta['from']} → {meta['to']}  出发日 {date}（{meta.get('after') or '00:00'} 后发车，{arr_rule}）")
        lines.append(f"约束：最多 {max_tr} 次换乘 ｜ 终到只认 {','.join(sorted(accept))}（同城站走最后一公里接驳） ｜ 走廊容差 t≥{tol} ｜ "
                     f"预算 {args.budget if args.budget is not None else '不限'} ｜ 席别偏好 {args.berth}"
                     + (" ｜ 必须过夜" if overnight else ""))
        if truncated:
            lines.append("⚠️ 链路命中 cap 被截断，结果可能不全")
        bad = [p for p in plans if p["missing_price"]]
        if bad:
            lines.append(f"⚠️ {len(bad)} 条链路有路段票价没取到（标“票价未取”，时刻仍有效）")
        for g in ("直达", "A", "B", "C", "D"):
            pool = [p for p in plans if p["group"] == g]
            if not pool:
                continue
            if g == "D" and not list_detour:
                lines.append("")
                lines.append(f"## {labels[g]}：{len(pool)} 条（默认不列）。想看：加 --show-detour 或说“看绕路/看 D 组”")
                continue
            pool.sort(key=lambda p: (0 if p["star"] else 1, p["arrive"], p["transfers"], p["max_wait"],
                                     p["total"] if p["total"] is not None else 9e9))
            lines.append("")
            if g == "D":
                lines.append(f"## {labels[g]}：{len(pool)} 条（仅列出，不参与★优选）")
            else:
                lines.append(f"## {labels[g]}：{len(pool)} 条（★=优选 {min(args.top, len(pool))} 条）")
            for i, p in enumerate(pool, 1):
                mark = "★" if p["star"] else " "
                extra = list(p.get("notes") or [])
                if p.get("reason"):
                    extra.insert(0, p["reason"])
                tag = ("｜" + "，".join(extra)) if extra else ""
                lines.append(f"{mark}{i:>3}. {chain_str(p)}｜{p['transfers']}换｜到 {p['arrive_str']}｜{money_str(p)}｜{p['sleep_note'] or '—'}{tag}")
        if counts.get("D", 0) and list_detour:
            lines.append("")
            lines.append("（D 组理由：绕路 = 某个换乘站落在 起点→终点 走廊后方（投影 t<容差）；或要卧铺但夜车无卧铺/无余票；或超预算）")
        if not list_detour and counts.get("D", 0):
            lines.append("")
            lines.append(f"提示：另有 D 组（绕路/不推荐）{counts['D']} 条没有列出（比如先往反方向折返再去终点的路线）。想看可以说“看绕路”，或重跑加 --show-detour。")
        summary = {"file": str(gpath), "date": date, "from": meta["from"], "to": meta["to"],
                   "after": meta.get("after"), "arrive_before": meta.get("arrive_before"),
                   "overnight": overnight,
                   "max_transfers": max_tr, "counts": counts, "total": len(plans), "budget": args.budget,
                   "berth": args.berth, "detour_tol": tol, "show_detour": bool(args.show_detour)}
        pd = CACHE / "plans"
        pd.mkdir(parents=True, exist_ok=True)
        plan_json = pd / (f"plan_{meta['to']}_{date}{'_no-price' if args.no_price else ''}.json")
        plan_json.write_text(json.dumps({"summary": summary, "plans": plans}, ensure_ascii=False), "utf-8")
        if args.out:
            Path(args.out).write_text("\n".join(lines) + "\n", "utf-8")
        if args.json:
            print(json.dumps({"summary": summary, "plans": plans}, ensure_ascii=False, indent=2))
        else:
            print("\n".join(lines))
            print(f"\n（全量 JSON（含未列出的 D 组）：{plan_json}；另存 Markdown 可加 --out 路径）")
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
                "AI": "一等卧",
                "AJ": "二等卧",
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
                    if isinstance(item, dict):
                        print(f"  {item.get('type')}\t{item.get('price')}")
                    else:
                        print(f"  {item}")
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