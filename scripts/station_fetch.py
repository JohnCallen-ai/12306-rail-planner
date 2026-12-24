#!/usr/bin/env python3
"""车站级（station-centric）到达表与一次换乘候选生成。

背景：12306 公开接口只能“出发地→到达地”逐对查，找不到“某日到达某站的全部车次”，
于是“最全”模式要把每个第一段经停站都去查一遍（上海南→南昌曾要 262 次）。
本模块改用公开的车站途经列车表（MoeFactory / 车箱，数据为全国时刻表），
一次拿到“某日经过某站的全部车次”，再用线路详情拿每趟车的完整经停，反推所有换乘。

不绑定任何城市：--from / --to / --accept / --date 全部参数化。

用法：
    # 1) 某日某站全部到达车次（自动翻页、过滤指定日期不开行）
    python station_fetch.py board --date 2027-01-07 --station 南昌 --direction arrival

    # 2) 多站（同城模糊）到达车次，输出原始清单
    python station_fetch.py board --date 2027-01-07 --station 南昌 --fuzzy --direction arrival --json

    # 3) 任意 OD 的一次换乘候选（只查出发站表 + 到达站表 + 每趟车线路，不逐枢纽查 OD）
    python station_fetch.py transfer --date 2027-01-07 \
        --from 上海南 --to 南昌 --accept 南昌,南昌西,南昌东,南昌南 \
        --after 08:00 --arrive-before 23:59 --margin 30 --emu-only --workers 4 --out cand.json

    # 4) 只补某批车次的经停（可复用缓存）
    python station_fetch.py routes --date 2027-01-07 --trains G276/G277,D328 --workers 4
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rail  # noqa: E402

MOE_BASE = os.environ.get("MOE_BASE", "https://sharyou.moefactory.com/api")
CACHE = rail.CACHE / "moe"
TTL_DAYS = 7
_LOCK = threading.RLock()
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://rail.moefactory.com",
    "Referer": "https://rail.moefactory.com/station/trains",
}


class StationFetchError(RuntimeError):
    pass


class MoeAuthError(StationFetchError):
    pass


_MOE_LOCK = threading.Lock()
_MOE_LAST = [0.0]
_MOE_MIN_INTERVAL = float(os.environ.get("MOE_MIN_INTERVAL", "1.2"))


def _moe_pace():
    """车箱对同一 IP 有短时配额（连续约 60 次后 403，约 10 分钟恢复）。
    所有车箱请求串行限速，避免触发封禁；默认 1.2s/次（约 50 次/分）。
    """
    with _MOE_LOCK:
        gap = time.time() - _MOE_LAST[0]
        if gap < _MOE_MIN_INTERVAL:
            time.sleep(_MOE_MIN_INTERVAL - gap)
        _MOE_LAST[0] = time.time()


def _post(path: str, data: dict, retries: int = 2, timeout: int = 40) -> dict:
    body = urllib.parse.urlencode(data).encode("utf-8")
    last = ""
    for attempt in range(retries + 1):
        _moe_pace()
        req = urllib.request.Request(MOE_BASE + path, data=body, headers=_HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
            obj = json.loads(raw)
            if obj.get("code") == 200:
                return obj
            last = f"code={obj.get('code')} msg={obj.get('message')}"
            if obj.get("code") == 403:
                raise MoeAuthError(f"{path} 触发车箱限流（403）：可先用当日缓存，或回退 rail.py gateway/scan（不要当作没有车）")
        except MoeAuthError:
            raise
        except urllib.error.HTTPError as e:
            body_txt = ""
            try:
                body_txt = e.read().decode("utf-8", "replace")[:160]
            except Exception:  # noqa: BLE001
                pass
            last = f"HTTPError {e.code}: {body_txt}"
            if e.code == 403 and "稍后" in body_txt:
                raise MoeAuthError(f"{path} 触发车箱限流（{body_txt}）：可先用当日缓存，或回退 rail.py gateway/scan")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise StationFetchError(f"{path} 请求失败（{last}）")


def _cache_path(kind: str, *parts: str) -> Path:
    d = CACHE / kind
    d.mkdir(parents=True, exist_ok=True)
    safe = [re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_.-]", "_", str(p)) for p in parts]
    return d / ("_".join(safe) + ".json")


def _cache_read(kind: str, *parts: str):
    f = _cache_path(kind, *parts)
    with _LOCK:
        if not f.exists():
            return None
        try:
            obj = json.loads(f.read_text("utf-8"))
        except Exception:
            return None
    if time.time() - obj.get("ts", 0) > TTL_DAYS * 86400:
        return None
    return obj.get("data")


def _cache_write(kind: str, *parts: str, data) -> None:
    f = _cache_path(kind, *parts)
    tmp = f.with_name(f.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    with _LOCK:
        tmp.write_text(json.dumps({"ts": time.time(), "data": data}, ensure_ascii=False), "utf-8")
        os.replace(tmp, f)


def _parallel(fn, items: list, workers: int):
    def safe(x):
        try:
            return True, fn(x)
        except Exception as e:  # noqa: BLE001
            return False, e

    if workers <= 1 or len(items) <= 1:
        return [safe(x) for x in items]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        return [f.result() for f in [ex.submit(safe, x) for x in items]]


def hm(t: str | None) -> int | None:
    if not t:
        return None
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(t).strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def fmt_abs(abs_min: int | None) -> str:
    if abs_min is None:
        return ""
    day = 0
    while abs_min >= 1440:
        abs_min -= 1440
        day += 1
    while abs_min < 0:
        abs_min += 1440
        day -= 1
    return f"{abs_min // 60:02d}:{abs_min % 60:02d}" + (f"+{day}" if day > 0 else (f"{day}" if day < 0 else ""))


# ---------- 车站表 ----------

def norm_row(r: dict) -> dict:
    return {
        "train": r.get("trainNumber") or "",
        "station_train": r.get("stationTrainNumber") or "",
        "train_index": r.get("trainIndex"),
        "station": r.get("stationName") or "",
        "arrive": r.get("arrivalTime"),
        "depart": r.get("departureTime"),
        "origin": r.get("beginStationName") or "",
        "terminal": r.get("endStationName") or "",
        "origin_depart": r.get("beginStationDepartureTime"),
        "terminal_arrive": r.get("endStationArrivalTime"),
        "train_type": r.get("trainType") or "",
        "cr_type": r.get("crType", 0) or 0,
        "flag": r.get("outOfDateFlag", 0),
        "range_day_count": r.get("rangeDayCount"),
        "full_day_count": r.get("fullDayCount"),
        "duration_min": r.get("rangeDurationMinutes"),
    }



def filter_running_rows(rows: list[dict]) -> list[dict]:
    """先筛出指定日期真正开行的记录，再按 trainIndex 精确去重。

    同一 (车次, 站, 到发时刻) 可能有多条不同开行周期的记录（flag=0/2/3），
    不能先按车次+时刻去重再筛 flag，否则停运记录会把当日开行记录覆盖掉。
    不同 trainIndex 可能是同日不同交路，必须保留；完全相同的行才去重。
    """
    run_raw = [r for r in rows if r.get("outOfDateFlag", 0) == 0]
    seen, uniq = set(), []
    for r in run_raw:
        k = (r.get("trainIndex"), r.get("trainNumber"), r.get("stationName"),
             r.get("arrivalTime"), r.get("departureTime"),
             r.get("beginStationName"), r.get("endStationName"))
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def fetch_board(station: str, date: str, fuzzy: bool = False,
                workers: int = 4, refresh: bool = False, no_cache: bool = False):
    """某日经过 station 的全部车次（含到达/出发行），自动翻页。

    返回 (rows, meta)；rows 只保留指定日期真正开行的车（outOfDateFlag==0），
    包含到达行和出发行，由调用方按 arrive/depart 过滤。
    """
    d8 = date.replace("-", "")
    key = ("board", d8, station, "fuzzy" if fuzzy else "exact")
    if not refresh and not no_cache:
        c = _cache_read(*key)
        if c is not None:
            return c["rows"], {**c["meta"], "cache": True}
    first = _post("/station/query", {
        "stationName": station, "date": d8, "cursor": 0, "count": 40, "isFuzzy": fuzzy,
    })
    page = first.get("data") or {}
    total = int(page.get("totalCount") or 0)
    rows = list(page.get("data") or [])
    pages = (total + 39) // 40
    if pages > 1:
        cursors = [i * 40 for i in range(1, pages)]

        def one(cur):
            return _post("/station/query", {
                "stationName": station, "date": d8, "cursor": cur, "count": 40, "isFuzzy": fuzzy,
            }).get("data", {}).get("data", [])

        res = _parallel(one, cursors, workers)
        for cur, (ok, val) in zip(cursors, res):
            if ok:
                rows.extend(val)
            else:
                raise StationFetchError(f"车站表翻页失败（{station} {date} cursor={cur}）：{val}")
    uniq = filter_running_rows(rows)
    run = [norm_row(r) for r in uniq]
    meta = {"station": station, "date": date, "fuzzy": fuzzy, "pages": pages,
            "raw_rows": len(rows), "running_rows": len(run), "total_reported": total,
            "cache": False}
    if not no_cache:
        _cache_write(*key, data={"rows": run, "meta": meta})
    return run, meta


# ---------- 线路 ----------

def parse_route(raw_rows: list[dict]) -> list[dict]:
    """把线路详情转成有日序的绝对分钟；无到发时刻的“通过不停车”行剔除。"""
    stops, day, prev, started = [], 0, 0, False
    for r in raw_rows:
        a, d = r.get("arrivalTime"), r.get("departureTime")
        if a is None and d is None:
            continue
        st = r.get("stationName") or ""
        if not started:
            base = hm(d if d is not None else a)
            if base is None:
                continue
            started = True
            day, prev = 0, base
            stops.append({
                "station": st, "arrive": a, "depart": d,
                "arr_abs": base if a is not None else None,
                "dep_abs": base if d is not None else None,
                "railway_line": r.get("railwayLineName") or "",
                "distance": r.get("distance"),
            })
            continue
        arr_abs = None
        if a is not None:
            am = hm(a)
            if am is None:
                continue
            if am < prev:
                day += 1
            arr_abs = day * 1440 + am
            prev = am
        dep_abs = None
        if d is not None:
            dm = hm(d)
            if dm is None:
                continue
            # 停站跨零点：到 23:55 开次日 00:05；或通过车只有发车时刻
            if (a is not None and dm < hm(a)) or (a is None and dm < prev):
                day += 1
            dep_abs = day * 1440 + dm
            prev = dm
        stops.append({
            "station": st, "arrive": a, "depart": d,
            "arr_abs": arr_abs, "dep_abs": dep_abs,
            "railway_line": r.get("railwayLineName") or "",
            "distance": r.get("distance"),
        })
    return stops


TRAIN_SEARCH = "https://search.12306.cn/search/v1/train/search"
STOPS_URL = "https://kyfw.12306.cn/otn/czxx/queryByTrainNo"
_12306_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.12306.cn/",
    "Accept": "application/json, text/plain, */*",
}

_SEARCH_LOCK = threading.Lock()
_SEARCH_LAST = [0.0]
_SEARCH_MIN_INTERVAL = float(os.environ.get("RAIL_SEARCH_INTERVAL", "0.8"))


def _search_pace():
    """12306 车次搜索接口对短时并发很敏感（实测约 90 次/分钟内即 403）。
    所有 search 请求串行限速，默认 0.8s/次（约 75 次/分）；可用 RAIL_SEARCH_INTERVAL 调。
    """
    with _SEARCH_LOCK:
        gap = time.time() - _SEARCH_LAST[0]
        if gap < _SEARCH_MIN_INTERVAL:
            time.sleep(_SEARCH_MIN_INTERVAL - gap)
        _SEARCH_LAST[0] = time.time()


def _get_json(url: str, params: dict, referer: str | None = None,
              retries: int = 2, timeout: int = 20) -> dict:
    full = url + "?" + urllib.parse.urlencode(params)
    headers = dict(_12306_HEADERS)
    if referer:
        headers["Referer"] = referer
    last = ""
    for attempt in range(retries + 1):
        if url == TRAIN_SEARCH:
            _search_pace()
        req = urllib.request.Request(full, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 403:
                raise StationFetchError(f"12306 触发风控（403）：{url}；请放慢速度或稍后重试")
            if e.code == 429:
                time.sleep(2.0 * (attempt + 1))
                continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(0.5 * (attempt + 1))
    raise StationFetchError(f"12306 请求失败 {url}（{last}）")


def resolve_train_no(train_number: str, date: str) -> dict | None:
    """把站表里的车次（可能是 G276/G277 这类多号）解析成 12306 的 train_no。

    12306 的 /search/v1/train/search 只做前缀匹配，必须再按 station_train_code
    精确匹配，避免 G255 命中 G2556 这种前缀相同的另一趟车。
    """
    d8 = date.replace("-", "")
    key = ("trainno", d8, train_number)
    c = _cache_read(*key)
    if c is not None:
        return c or None
    aliases = [x.strip() for x in str(train_number).split("/") if x.strip()]
    found = None
    had_error = False
    for alias in aliases:
        try:
            obj = _get_json(TRAIN_SEARCH, {"keyword": alias, "date": d8},
                            referer="https://www.12306.cn/")
        except StationFetchError:
            had_error = True
            continue
        for row in obj.get("data") or []:
            if str(row.get("station_train_code") or "").upper() == alias.upper():
                found = {
                    "train_no": row.get("train_no"),
                    "code": row.get("station_train_code"),
                    "from_station": row.get("from_station"),
                    "to_station": row.get("to_station"),
                    "date": d8,
                }
                break
        if found:
            break
    # 网络/403 导致的失败不能缓存成“查无此车”，否则后续永远复查不到
    if found:
        _cache_write(*key, data=found)
    elif not had_error:
        _cache_write(*key, data={})
    return found


def fetch_route(train_number: str, date: str, refresh: bool = False, no_cache: bool = False,
                search_date: str | None = None) -> list[dict]:
    """经停顺序，官方源优先：12306 车次搜索 → queryByTrainNo。

    date         = 车站表日期（到达/出发所在日），用于 queryByTrainNo；
    search_date  = 车次始发日期，用于 search（跨夜车两者不同，例如 1/7 00:06 到南昌的
                   D328：search_date=1/6，queryByTrainNo 的 date=1/7）。
    """
    d8 = date.replace("-", "")
    sd8 = (search_date or date).replace("-", "")
    key = ("route12306", d8, train_number)
    if not refresh and not no_cache:
        c = _cache_read(*key)
        if c is not None:
            return c
    info = resolve_train_no(train_number, search_date or date)
    if not info or not info.get("train_no"):
        raise StationFetchError(f"12306 未解析到车次 {train_number}（search_date={search_date or date}）")
    obj = _get_json(STOPS_URL, {
        "train_no": info["train_no"],
        "from_station_telecode": "BBB",
        "to_station_telecode": "BBB",
        "depart_date": date,
    }, referer="https://kyfw.12306.cn/otn/czxx/init")
    raw = obj.get("data", {}).get("data") if isinstance(obj.get("data"), dict) else obj.get("data")
    if not raw:
        raise StationFetchError(f"12306 返回空经停：{train_number}（board_date={date}, search_date={search_date or date}）")
    route_raw = []
    for r in raw:
        a = r.get("arrive_time")
        d = r.get("start_time")
        route_raw.append({
            "stationName": r.get("station_name") or "",
            "arrivalTime": None if not a or a == "----" else a,
            "departureTime": None if not d or d == "----" else d,
        })
    stops = parse_route(route_raw)
    if not stops:
        raise StationFetchError(f"经停解析为空：{train_number}（{date}）")
    for st in stops:
        st["train_code"] = info.get("code")
        st["train_no"] = info.get("train_no")
    if not no_cache:
        _cache_write(*key, data=stops)
    return stops


def fetch_routes(train_numbers: list[str], date: str, workers: int = 4,
                 refresh: bool = False, no_cache: bool = False,
                 date_by_train: dict | None = None,
                 board_by_train: dict | None = None):
    """并发取线路；返回 ({train: stops}, [错误], 缓存命中数)。

    date_by_train = 始发日期（用于 search）；board_by_train = 车站表日期（用于
    queryByTrainNo 与缓存键）。跨夜车两者不同；不传时都退回 date。
    """
    uniq = list(dict.fromkeys(train_numbers))
    date_by_train = date_by_train or {}
    board_by_train = board_by_train or {}
    out, todo, cache_hits = {}, [], 0
    for t in uniq:
        bd = board_by_train.get(t, date)
        sd = date_by_train.get(t, date)
        if not refresh and not no_cache:
            c = _cache_read("route12306", bd.replace("-", ""), t)
            if c is not None:
                out[t] = c
                cache_hits += 1
                continue
        todo.append((t, bd, sd))
    res = _parallel(lambda x: fetch_route(x[0], x[1], refresh=refresh, no_cache=no_cache,
                                          search_date=x[2]), todo, workers)
    errors = []
    for (t, bd, sd), (ok, val) in zip(todo, res):
        if ok:
            out[t] = val
        else:
            errors.append(f"{t}@board={bd},start={sd}: {val}")
    return out, errors, cache_hits


# ---------- 通用工具 ----------

def is_emu(row: dict) -> bool:
    """按车型/席别判定动车组，绝不按车次首字母。

    2026-11 起车次编号改革后，G/T/K/X 都可能是高速动车，V/N/Z 是普速；
    因此只信 train_type（高速/动车/高速动车/城际/复兴），排除“市域”。
    """
    tt = row.get("train_type") or ""
    if "市域" in tt:
        return False
    return any(x in tt for x in ("高速", "动车", "城际", "复兴"))


def _stop_match(stops: list[dict], station: str, clock: str | None, kind: str) -> tuple[int, dict] | None:
    """找 station 在 route 中的那一段；有多个同名站时用时刻消歧。"""
    cands = [(i, s) for i, s in enumerate(stops) if s["station"] == station]
    if not cands:
        return None
    if clock:
        for i, s in cands:
            if kind == "arrive" and s.get("arrive") == clock:
                return i, s
            if kind == "depart" and s.get("depart") == clock:
                return i, s
    return cands[0]


def add_days(date: str, n: int) -> str:
    import datetime
    return (datetime.date.fromisoformat(date) + datetime.timedelta(days=n)).isoformat()


# ---------- 一次换乘候选 ----------


def join_one_transfer(first_by_hub: dict, second_by_hub: dict,
                      margin: int, deadline_abs: int) -> dict:
    """在换乘站拼接两段：等待 >= margin、到达 <= deadline、不同车次、候选去重。"""
    candidates = []
    seen_cand = set()
    hubs_used = set()
    for hub, firsts in first_by_hub.items():
        seconds = second_by_hub.get(hub) or []
        if not seconds:
            continue
        seconds = sorted(seconds, key=lambda x: x["second_depart_abs"])
        sec_deps = [x["second_depart_abs"] for x in seconds]
        for f in firsts:
            lo = bisect.bisect_left(sec_deps, f["first_arrive_abs"] + margin)
            for s in seconds[lo:]:
                if s["second_arrive_abs"] > deadline_abs:
                    continue
                if s["second_train"] == f["first_train"]:
                    continue
                key = (f["first_train"], hub, s["second_train"], s["second_to"],
                       s["second_arrive_abs"])
                if key in seen_cand:
                    continue
                seen_cand.add(key)
                total = s["second_arrive_abs"] - f["first_depart_abs"]
                wait = s["second_depart_abs"] - f["first_arrive_abs"]
                candidates.append({
                    "transfers": 1,
                    "hub": hub,
                    "first": f,
                    "second": s,
                    "wait_min": wait,
                    "total_min": total,
                    "first_depart": f["first_depart"],
                    "first_arrive": fmt_abs(f["first_arrive_abs"]),
                    "second_depart": s["second_depart"],
                    "second_arrive": s["second_arrive"],
                })
                hubs_used.add(hub)
    candidates.sort(key=lambda c: (c["total_min"], c["wait_min"], c["hub"]))
    return {"candidates": candidates, "hubs_used": sorted(hubs_used)}


def build_one_transfer(date: str, frm: str, to: str, accept: list[str] | None,
                       after: str | None, arrive_before: str | None,
                       margin: int, max_arrive_day: int, emu_only: bool,
                       fuzzy_from: bool, workers: int,
                       refresh: bool = False, no_cache: bool = False) -> dict:
    t0 = time.time()
    stations = rail.load_stations(rail.Client())
    from_st = rail.resolve_station(stations, frm)
    to_st = rail.resolve_station(stations, to)
    accept_set = set(accept) if accept else {to_st["name"]}
    # 到站表必须用同城模糊，才能覆盖同城所有站（如南昌/南昌西/南昌东/南昌南）
    dest_dates = [date] + ([add_days(date, 1)] if max_arrive_day >= 1 else [])

    # 1) 出发站表 & 到达站表（并发抓）
    jobs = [("from", date, from_st["name"], fuzzy_from)]
    for d in dest_dates:
        jobs.append(("to", d, to_st["name"], True))

    def one_board(j):
        return fetch_board(j[2], j[1], fuzzy=j[3], workers=workers,
                           refresh=refresh, no_cache=no_cache)

    bres = _parallel(one_board, jobs, min(workers, len(jobs)))
    boards = {}
    board_meta = []
    for j, (ok, val) in zip(jobs, bres):
        if not ok:
            raise StationFetchError(f"车站表失败 {j}：{val}")
        rows, meta = val
        boards[j] = rows
        board_meta.append(meta)
    from_rows = boards[("from", date, from_st["name"], fuzzy_from)]
    after_m = hm(after) if after else 0

    # 2) 第一段：只保留当日开行、从上海南发车（或指定出发站）且满足 after / 车型
    first_rows = []
    for r in from_rows:
        if not r["depart"]:
            continue
        if hm(r["depart"]) is None or hm(r["depart"]) < after_m:
            continue
        if emu_only and not is_emu(r):
            continue
        # fuzzy_from 时，出发站是城市级：保留同城所有站（由调用方按 from 站名再筛）
        if not fuzzy_from and r["station"] != from_st["name"]:
            continue
        rr = dict(r)
        rr["_board_date"] = date
        # 跨夜车按始发日期解析 12306 车次：始发时刻晚于本站时刻 → 昨天始发
        od = hm(r.get("origin_depart"))
        if od is not None and hm(r["depart"]) is not None and od > hm(r["depart"]):
            rr["_route_date"] = add_days(date, -1)
        else:
            rr["_route_date"] = date
        first_rows.append(rr)

    # 3) 第二段：到达站表，过滤 accept、到达时限
    ab_m = hm(arrive_before) if arrive_before else 23 * 60 + 59
    deadline_abs = max_arrive_day * 1440 + ab_m
    second_rows = []
    for di, d in enumerate(dest_dates):
        for r in boards[("to", d, to_st["name"], True)]:
            if not r["arrive"] or r["station"] not in accept_set:
                continue
            am = hm(r["arrive"])
            if am is None:
                continue
            arr_abs = di * 1440 + am
            if arr_abs > deadline_abs:
                continue
            rr = dict(r)
            rr["_dest_day"] = di
            rr["_arr_abs"] = arr_abs
            rr["_board_date"] = d
            od = hm(r.get("origin_depart"))
            rr["_route_date"] = add_days(d, -1) if (od is not None and od > am) else d
            second_rows.append(rr)

    # 4) 取线路：两边的唯一车次各一次（同一 trainNumber 只查一次）
    train_nums = [r["train"] for r in first_rows] + [r["train"] for r in second_rows]
    route_dates, board_dates = {}, {}
    for r in first_rows + second_rows:
        route_dates.setdefault(r["train"], r.get("_route_date", date))
        board_dates.setdefault(r["train"], r.get("_board_date", date))
    routes, route_errs, route_cache_hits = fetch_routes(
        train_nums, date, workers=workers, refresh=refresh, no_cache=no_cache,
        date_by_train=route_dates, board_by_train=board_dates)

    # 5) 第一段经停 → hub → 到达该 hub 的绝对分钟（以 query date 00:00 为 0）
    first_by_hub: dict[str, list] = {}
    first_missing_route = 0
    for r in first_rows:
        stops = routes.get(r["train"]) or []
        if not stops:
            first_missing_route += 1
            continue
        hit = _stop_match(stops, r["station"], r["depart"], "depart")
        if not hit:
            first_missing_route += 1
            continue
        idx, stop = hit
        dep_abs = hm(r["depart"])
        delta = dep_abs - stop["dep_abs"]  # route 的 day0 基准 → query date 00:00
        for s in stops[idx + 1:]:
            if s["station"] in accept_set or s["arr_abs"] is None:
                continue
            arr_abs = s["arr_abs"] + delta
            if arr_abs < dep_abs:  # 跨零点日序异常，跳过
                continue
            first_by_hub.setdefault(s["station"], []).append({
                "first_train": r["train"], "first_station_train": r["station_train"],
                "first_from": r["station"], "first_depart": r["depart"],
                "first_depart_abs": dep_abs,
                "first_arrive": s["arrive"], "first_arrive_abs": arr_abs,
                "hub": s["station"],
                "first_origin": r["origin"], "first_terminal": r["terminal"],
                "first_train_type": r["train_type"], "first_cr_type": r["cr_type"],
            })

    # 6) 第二段在 hub 的发车 → 终到站到达（以 dest 实际到达日锚定，倒推 hub 时刻）
    second_by_hub: dict[str, list] = {}
    second_missing_route = 0
    seen_second = set()
    for r in second_rows:
        stops = routes.get(r["train"]) or []
        if not stops:
            second_missing_route += 1
            continue
        hit = _stop_match(stops, r["station"], r["arrive"], "arrive")
        if not hit:
            second_missing_route += 1
            continue
        idx, dst = hit
        if dst["arr_abs"] is None:
            second_missing_route += 1
            continue
        delta = r["_arr_abs"] - dst["arr_abs"]  # 把该终到站到达对齐到 query date 的真实日期
        for s in stops[:idx]:
            if s["dep_abs"] is None:
                continue
            hub = s["station"]
            dep_abs = s["dep_abs"] + delta
            if dep_abs >= r["_arr_abs"]:
                continue
            key = (r["train"], hub, r["station"], r["arrive"], dep_abs)
            if key in seen_second:
                continue
            seen_second.add(key)
            second_by_hub.setdefault(hub, []).append({
                "second_train": r["train"], "second_station_train": r["station_train"],
                "second_from": hub, "second_depart": fmt_abs(dep_abs),
                "second_depart_abs": dep_abs, "second_to": r["station"],
                "second_arrive": fmt_abs(r["_arr_abs"]), "second_arrive_abs": r["_arr_abs"],
                "second_dest_day": r["_dest_day"], "second_origin": r["origin"],
                "second_terminal": r["terminal"], "second_train_type": r["train_type"],
                "second_cr_type": r["cr_type"],
            })

    # 7) 在 hub 处拼接：等待 ≥ margin，到达 ≤ deadline；二分找第二段候选
    joined = join_one_transfer(first_by_hub, second_by_hub, margin, deadline_abs)
    candidates, hubs_used = joined["candidates"], set(joined["hubs_used"])
    meta = {
        "date": date, "from": from_st["name"], "to": to_st["name"],
        "accept": sorted(accept_set), "after": after, "arrive_before": arrive_before,
        "margin": margin, "max_arrive_day": max_arrive_day, "emu_only": emu_only,
        "fuzzy_from": fuzzy_from, "workers": workers,
        "boards": board_meta,
        "first_rows": len(first_rows), "first_unique_trains": len({r["train"] for r in first_rows}),
        "second_rows": len(second_rows), "second_unique_trains": len({r["train"] for r in second_rows}),
        "routes_total": len(routes), "route_cache_hits": route_cache_hits,
        "route_error_count": len(route_errs),
        "route_errors": route_errs[:20],
        "first_missing_route": first_missing_route, "second_missing_route": second_missing_route,
        "hubs_with_first": len(first_by_hub), "hubs_with_second": len(second_by_hub),
        "hubs_used": len(hubs_used), "candidates": len(candidates),
        "elapsed_seconds": round(time.time() - t0, 2),
    }
    return {"meta": meta, "candidates": candidates,
            "hubs_used": sorted(hubs_used)}


def cmd_board(args):
    rows, meta = fetch_board(args.station, args.date, fuzzy=args.fuzzy,
                             workers=args.workers, refresh=args.refresh, no_cache=args.no_cache)
    if args.direction == "arrival":
        rows = [r for r in rows if r["arrive"]]
    elif args.direction == "departure":
        rows = [r for r in rows if r["depart"]]
    if args.after:
        am = hm(args.after)
        rows = [r for r in rows if (hm(r["depart"]) if args.direction != "arrival" else hm(r["arrive"] or r["depart"])) is not None
                and (hm(r["depart"]) if args.direction != "arrival" else hm(r["arrive"] or r["depart"])) >= (am or 0)]
    if args.before:
        bm = hm(args.before)
        rows = [r for r in rows if (hm(r["arrive"] or r["depart"]) if args.direction != "departure" else hm(r["depart"])) is not None
                and (hm(r["arrive"] or r["depart"]) if args.direction != "departure" else hm(r["depart"])) <= (bm or 24 * 60)]
    if args.emu_only:
        rows = [r for r in rows if is_emu(r)]
    out = {"meta": {**meta, "direction": args.direction, "returned": len(rows)}, "trains": rows}
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(out["meta"], ensure_ascii=False, indent=2))
        for r in rows[:20]:
            print(f"{r['train']:14s} {r['station']:4s} 到 {r['arrive'] or '-':5s} 开 {r['depart'] or '-':5s} "
                  f"{r['origin']}→{r['terminal']}  [{r['train_type']}]")
        if len(rows) > 20:
            print(f"... 还有 {len(rows) - 20} 行（--json 看全部）")


def cmd_routes(args):
    trains = [x.strip() for x in args.trains.replace("，", ",").split(",") if x.strip()]
    if args.file:
        trains += [x.strip() for x in Path(args.file).read_text("utf-8").splitlines()
                   if x.strip() and not x.startswith("#")]
    out = {}
    for t in trains:
        try:
            out[t] = fetch_route(t, args.date, refresh=args.refresh, no_cache=args.no_cache)
        except Exception as e:  # noqa: BLE001
            out[t] = {"error": str(e)}
    if args.out:
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({t: (len(v) if isinstance(v, list) else v) for t, v in out.items()},
                     ensure_ascii=False, indent=2))


def cmd_transfer(args):
    accept = [x.strip() for x in args.accept.replace("，", ",").split(",") if x.strip()] if args.accept else None
    result = build_one_transfer(
        args.date, args.frm, args.to, accept, args.after, args.arrive_before,
        args.margin, args.max_arrive_day, args.emu_only, args.fuzzy_from,
        args.workers, refresh=args.refresh, no_cache=args.no_cache)
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(result["meta"], ensure_ascii=False, indent=2))
    for c in result["candidates"][:10]:
        f, s = c["first"], c["second"]
        print(f"{f['first_train']:12s} {f['first_from']} {f['first_depart']}→{c['hub']} {c['first_arrive']} | "
              f"{s['second_train']:12s} {c['second_depart']}→{s['second_to']} {c['second_arrive']} | "
              f"总 {c['total_min']} 分 等 {c['wait_min']} 分")


def main():
    ap = argparse.ArgumentParser(description="车站级到达表与一次换乘候选（任意 OD）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("board", help="某日某站全部途经/到达/出发车次")
    p.add_argument("--date", required=True)
    p.add_argument("--station", required=True)
    p.add_argument("--fuzzy", action="store_true", help="同城模糊（城市全部车站）")
    p.add_argument("--direction", choices=["all", "arrival", "departure"], default="all")
    p.add_argument("--after", help="发车下限 HH:MM")
    p.add_argument("--before", help="到达/发车上限 HH:MM")
    p.add_argument("--emu-only", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--json", action="store_true")
    p.add_argument("--out")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--no-cache", dest="no_cache", action="store_true")

    p = sub.add_parser("routes", help="查车次完整线路（可批量）")
    p.add_argument("--date", required=True)
    p.add_argument("--trains", default="", help="车次，逗号分隔；trainNumber 全称如 G276/G277 或任一别名")
    p.add_argument("--file", help="每行车次的文件")
    p.add_argument("--out")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--no-cache", dest="no_cache", action="store_true")

    p = sub.add_parser("transfer", help="任意 OD 的一次换乘候选（不逐枢纽查 OD）")
    p.add_argument("--date", required=True)
    p.add_argument("--from", dest="frm", required=True, help="出发站；fuzzy-from 时可给城市")
    p.add_argument("--to", required=True, help="到达站/城市（用于解析站名；同城站由 --accept 指定）")
    p.add_argument("--accept", help="可接受到达站，逗号分隔；缺省=--to 解析出的站")
    p.add_argument("--after", help="第一段发车下限 HH:MM")
    p.add_argument("--arrive-before", dest="arrive_before", help="到达上限 HH:MM")
    p.add_argument("--max-arrive-day", dest="max_arrive_day", type=int, default=0, choices=[0, 1],
                   help="允许 0=当日到，1=也可次日到")
    p.add_argument("--margin", type=int, default=30)
    p.add_argument("--emu-only", action="store_true")
    p.add_argument("--fuzzy-from", dest="fuzzy_from", action="store_true", help="出发站按同城全部站")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--out")
    p.add_argument("--refresh", action="store_true")
    p.add_argument("--no-cache", dest="no_cache", action="store_true")

    args = ap.parse_args()
    {"board": cmd_board, "routes": cmd_routes, "transfer": cmd_transfer}[args.cmd](args)


if __name__ == "__main__":
    main()