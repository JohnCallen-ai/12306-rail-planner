#!/usr/bin/env python3
"""把 plan_*.json 渲染成单文件 HTML「方案筛选器」（离线可用、零依赖）。

用法：
    python scripts/rail.py plan --date 2027-01-07 --to 上海南 --budget 370 --berth sleeper
    python scripts/report_html.py --date 2027-01-07 --to 上海南 --out 方案筛选器.html
    python scripts/report_html.py --plan ~/.cache/12306-rail/plans/plan_上海南_2027-01-07.json --out x.html

时间口径（v2.3.1）：
  - 首段出发：第 1 段上车时刻（分钟，从出发日 00:00 起算）；
  - 夜车发车：过夜主段（night=true）的发车时刻，同样从出发日 00:00 起算，
    所以 23:00 后发车与次日 00:30 发车能按同一时间轴比较（如“≥20:00”会包含次日凌晨发的夜车）；
  - 到达不晚于：按绝对到达时间 ≤ 次日该时刻（当日 22:00 到也早于次日 12:00，应算；如必须过夜，用“只看次日到达”）。

页面能力：首段出发≥/≤、夜车发车≥/≤/凌晨、到达不晚于（按日判断）、只看次日到达、总耗时上限、
组筛选（D 绕路默认折叠）、只看★、中转站独立速查（含接驳标记）、出发站、到达方式（含/不含接驳）、
夜车席别、总价区间、最长等待、卧铺余票、隐藏无票段、隐藏超预算、关键词、多种排序、
桌面端表格 + 手机端车票卡片/底部筛选抽屉；点行看分段明细、复制方案文本。不联网、不依赖外部字体/JS，双击即可打开。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import time
from pathlib import Path

CACHE = Path(os.environ.get("RAIL_CACHE_DIR") or Path.home() / ".cache" / "12306-rail")


def find_plan(plan: str | None, date: str | None, to: str | None) -> Path:
    if plan:
        p = Path(os.path.expanduser(plan))
        if not p.exists():
            raise SystemExit(f"找不到 plan 文件：{p}")
        return p
    if not (date and to):
        raise SystemExit("需要 --plan 文件，或 --date 与 --to 自动找缓存")
    p = CACHE / "plans" / f"plan_{to}_{date}.json"
    if not p.exists():
        raise SystemExit(f"找不到 {p}；先跑 rail.py plan")
    return p


def hm(t: str | None) -> int | None:
    """'HH:MM' → 从 00:00 起的分钟数；空值返回 None。与页面 JS 的 hm() 同口径。"""
    if not t:
        return None
    a = str(t).split(":")
    return int(a[0]) * 60 + int(a[1])


def arrive_ok(arrive_abs: int, lim_min: int) -> bool:
    """到达不晚于次日 lim：按绝对分钟判断，当日到达（如 22:28）也早于次日 12:00。
    如必须过夜，用“只看次日到达”（arrive_abs >= 1440）单独约束。与页面 JS 的 arriveOk() 同口径。"""
    return arrive_abs <= 1440 + lim_min


def dep_ok(dep_abs: int | None, ge: str | int | None = None, le: str | int | None = None) -> bool:
    """出发时间窗口判断（从出发日 00:00 起算的绝对分钟）。与页面 JS 的首段/夜车发车筛选同口径。"""
    if dep_abs is None:
        return False
    g = hm(ge) if isinstance(ge, str) else ge
    l = hm(le) if isinstance(le, str) else le
    if g is not None and dep_abs < g:
        return False
    if l is not None and dep_abs > l:
        return False
    return True


CSS = r"""
:root{--bg:#f6f7f9;--card:#fff;--ink:#1f2329;--sub:#646a73;--line:#e5e6eb;--brand:#2563eb;--brand-bg:#eff6ff;
--star:#f59e0b;--ok:#059669;--warn:#d97706;--bad:#dc2626;--chip:#f2f3f5}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif}
.wrap{max-width:1320px;margin:0 auto;padding:18px 16px 64px}
h1{font-size:22px;margin:0 0 6px}
.sub{color:var(--sub);font-size:13px}
.cards{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:120px}
.card b{font-size:20px;display:block}
.card span{color:var(--sub);font-size:12px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:12px}
.filters{position:sticky;top:0;z-index:10;box-shadow:0 2px 10px rgba(0,0,0,.04)}
.row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:6px 0}
.row label{font-size:12px;color:var(--sub);display:flex;gap:4px;align-items:center}
.row .grp{font-size:12px;color:var(--sub);font-weight:600;white-space:nowrap}
input[type=text],input[type=number],input[type=time],select{height:30px;border:1px solid var(--line);border-radius:8px;padding:0 8px;font:inherit;background:#fff;color:var(--ink)}
input[type=text]{width:170px}input[type=number]{width:78px}input[type=time]{width:104px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:#fff;border-radius:999px;padding:3px 11px;font-size:13px;cursor:pointer;user-select:none}
.chip .n{color:var(--sub);font-size:12px}
.chip.on{background:var(--brand-bg);border-color:#bfdbfe;color:var(--brand);font-weight:600}
.chip.on .n{color:var(--brand)}
.chip.star{color:#92400e;border-color:#fde68a;background:#fffbeb}
.chip.sm{padding:1px 9px;font-size:12px}
button{font:inherit;border:1px solid var(--line);background:#fff;border-radius:8px;padding:4px 10px;cursor:pointer}
button.primary{background:var(--brand);color:#fff;border-color:var(--brand)}
.count{font-size:13px;color:var(--sub);margin:4px 0 0}
.count b{color:var(--ink)}
table{width:100%;border-collapse:collapse;background:var(--card)}
th,td{padding:8px 8px;border-bottom:1px solid var(--line);vertical-align:top;text-align:left;font-size:13px}
th{background:#fafbfc;color:var(--sub);font-weight:600;white-space:nowrap;position:sticky;top:0}
tr.main{cursor:pointer}
tr.main:hover{background:#fafcff}
tr.main.open{background:#f5f9ff}
td.num{white-space:nowrap;font-variant-numeric:tabular-nums}
.gtag{display:inline-block;min-width:34px;text-align:center;border-radius:6px;padding:1px 6px;font-size:12px;font-weight:600}
.g-A{background:#ecfdf5;color:#047857}.g-B{background:#eff6ff;color:#1d4ed8}.g-C{background:#f5f3ff;color:#6d28d9}
.g-直达{background:#fef3c7;color:#92400e}.g-D{background:#fef2f2;color:#b91c1c}
.star-mark{color:var(--star);font-weight:700}
.route .leg{white-space:nowrap}
.route .tr{color:var(--sub)}
.route .wait{color:var(--warn);font-size:12px;margin:0 2px}
.route .seat{color:var(--sub);font-size:12px}
.route .plus{color:var(--sub);font-size:11px;vertical-align:super}
.tag{display:inline-block;border-radius:5px;padding:0 5px;font-size:11px;margin:1px 2px 0 0;border:1px solid transparent}
.tag.warn{background:#fff7ed;color:#c2410c;border-color:#fed7aa}
.tag.bad{background:#fef2f2;color:#b91c1c;border-color:#fecaca}
.tag.ok{background:#ecfdf5;color:#047857;border-color:#a7f3d0}
.tag.gray{background:#f3f4f6;color:#4b5563;border-color:#e5e7eb}
.detail{background:#fbfcfe}
.detail table{background:transparent}
.detail th,.detail td{border-bottom:1px dashed var(--line);padding:5px 6px}
.muted{color:var(--sub)}
.facet{margin-top:6px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.facet .chip{padding:1px 9px;font-size:12px}
.legend{color:var(--sub);font-size:12px;margin-top:6px}
.empty{padding:36px;text-align:center;color:var(--sub)}
.sep{width:1px;height:20px;background:var(--line);margin:0 2px}
.fbody.hide{display:none}
#toggleF{white-space:nowrap}
@media (max-width:760px){.hide-sm{display:none}.wrap{padding:10px 8px 48px}.filters{position:static;box-shadow:none}}

/* ================= v2.7 Mobile H5（车票卡片 + 底部筛选抽屉） ================= */
.mobile-app, .sheet-backdrop { display: none; }
.m-sheet-head, .m-sheet-foot { display: none; }

@media (max-width: 900px) {
  html, body { background: #0f161c; }
  body { color: #f5f0e6; }
  body.sheet-open { overflow: hidden; }
  .wrap { padding: 0; max-width: none; }
  .desk-head, .desk-table, .desk-legend { display: none !important; }

  .mobile-app {
    display: block; position: relative; max-width: 480px; min-height: 100vh; margin: 0 auto;
    padding: 0 0 calc(84px + env(safe-area-inset-bottom, 0px));
    background:
      radial-gradient(120% 70% at 50% -10%, rgba(116,141,160,.22) 0%, rgba(30,43,54,0) 58%),
      radial-gradient(90% 60% at 100% 100%, rgba(84,64,48,.28) 0%, rgba(15,22,28,0) 70%),
      linear-gradient(180deg, #16222b 0%, #121b22 46%, #0d1419 100%);
    overflow: hidden;
  }
  .mobile-app:before {
    content: ""; position: absolute; inset: 0; pointer-events: none; opacity: .18;
    background-image: repeating-linear-gradient(115deg, rgba(255,255,255,.04) 0 1px, transparent 1px 5px);
    mix-blend-mode: soft-light;
  }
  .m-header { position: relative; z-index: 2; padding: 20px 20px 0; }
  .m-eyebrow { font-size: 11px; color: #c7bda9; letter-spacing: .9px; font-weight: 500; display: flex; align-items: center; gap: 8px; }
  .m-eyebrow .m-rule { width: 22px; height: 1px; background: #b84a32; display: inline-block; }
  .m-title { margin: 6px 0 0; font-size: 27px; line-height: 1.15; letter-spacing: .4px; font-weight: 900; color: #fffaf0; }
  .m-title .arrow { display: inline-block; margin: 0 5px; color: #d55436; font-weight: 700; transform: translateY(-1px); }
  .m-sub { margin-top: 6px; font-size: 12px; color: #cfc5b2; letter-spacing: .2px; font-weight: 400; }
  .m-sub b { color: #f3e9d4; font-weight: 600; }

  .m-tabs {
    position: relative; z-index: 5; display: flex; gap: 22px; padding: 14px 20px 0;
    overflow-x: auto; -webkit-overflow-scrolling: touch; scrollbar-width: none;
    background: linear-gradient(180deg, rgba(18,27,34,.96), rgba(18,27,34,.78) 82%, rgba(18,27,34,0));
  }
  .m-tabs::-webkit-scrollbar { display: none; }
  .m-tab { font-size: 13px; color: #9d9689; padding-bottom: 9px; white-space: nowrap; font-weight: 500; position: relative; cursor: pointer; }
  .m-tab b { font-weight: 700; margin-left: 3px; font-size: 11px; color: #b9ae9b; vertical-align: 1px; }
  .m-tab.active { color: #fff8e9; font-weight: 800; font-size: 14px; }
  .m-tab.active b { color: #f0b09d; }
  .m-tab.active:after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px; border-radius: 2px; background: #d55436; box-shadow: 0 1px 5px rgba(213,84,54,.5); }

  .m-sort { display: flex; gap: 17px; align-items: center; padding: 10px 20px 7px; position: relative; z-index: 2; overflow-x: auto; scrollbar-width: none; }
  .m-sort::-webkit-scrollbar { display: none; }
  .m-sort-item { font-size: 11px; color: #999589; letter-spacing: .2px; white-space: nowrap; cursor: pointer; padding-bottom: 2px; }
  .m-sort-item.active { color: #f6ead3; font-weight: 700; position: relative; }
  .m-sort-item.active:after { content: ""; position: absolute; left: 0; right: 0; bottom: -2px; height: 1px; background: #d55436; }

  .m-tray {
    position: relative; margin: 5px 15px 0; padding: 12px 10px 26px; border-radius: 22px 22px 0 0;
    background: linear-gradient(180deg, rgba(255,255,255,.055), rgba(255,255,255,.012) 55%, rgba(0,0,0,0));
    box-shadow: inset 0 2px 10px rgba(0,0,0,.38), inset 0 -1px 0 rgba(255,255,255,.04); z-index: 1;
  }
  .m-tray:before { content: ""; position: absolute; left: 14px; right: 14px; top: 0; height: 1px; background: linear-gradient(90deg, transparent, rgba(255,255,255,.14), transparent); }
  .m-empty { padding: 52px 18px; text-align: center; color: #d8cfbd; font-size: 13px; line-height: 1.8; }
  .m-more { position: relative; z-index: 2; display: flex; justify-content: center; padding: 2px 20px 18px; }
  .m-more button { width: 100%; max-width: 350px; height: 46px; border-radius: 999px; border: 1px solid rgba(245,239,227,.22); background: rgba(245,239,227,.06); color: #f3ead8; font-size: 13px; font-weight: 600; }
  .m-end { color: #817b70; font-size: 11px; padding: 8px 0; }

  /* 车票卡片：白边 + 纸芯厚度 + 伪 3D */
  .scene { perspective: 1100px; perspective-origin: 50% 45%; margin: 0 0 27px; }
  .scene:last-child { margin-bottom: 0; }
  .ticket {
    width: calc(100% - 4px); max-width: 360px; margin: 0 auto; position: relative; border-radius: 10px; padding: 5px;
    background: linear-gradient(135deg, #fffdf8 0%, #f7f3ea 48%, #eee8da 100%);
    border: 1px solid rgba(255,255,255,.82);
    box-shadow:
      1px 1px 0 #fffaf0, 2px 2px 0 #eee7d9, 3px 3px 0 #e1d8c6,
      4px 4px 0 #d1c6b1, 5px 5px 0 #beaf96, 6px 6px 0 #a9987d,
      7px 7px 0 #968468, 9px 11px 12px rgba(0,0,0,.58), 0 25px 34px rgba(0,0,0,.46);
    transform-style: preserve-3d; cursor: pointer; -webkit-tap-highlight-color: transparent;
  }
  .scene:nth-child(odd) .ticket { transform: rotateX(4.2deg) rotateY(-2.4deg) rotateZ(-.55deg); }
  .scene:nth-child(even) .ticket { transform: rotateX(3.2deg) rotateY(2.0deg) rotateZ(.35deg); }
  .ticket.open { transform: rotateX(0deg) rotateY(0deg) rotateZ(0deg) !important; }
  .ticket:active { filter: brightness(.98); }
  .ticket:after {
    content: ""; position: absolute; inset: 5px; border-radius: 5px; pointer-events: none; z-index: 4;
    background: linear-gradient(118deg, rgba(255,255,255,.34) 0%, rgba(255,255,255,.13) 17%, rgba(255,255,255,0) 38%, rgba(255,255,255,0) 72%, rgba(255,255,255,.09) 100%);
    mix-blend-mode: screen;
  }
  .ticket.open:after { display: none; }
  .face {
    position: relative; width: 100%; border-radius: 5px; overflow: hidden;
    aspect-ratio: 350 / 219; background-color: #cfe4f2;
    background-image: var(--ticket-bg, linear-gradient(160deg, #e8f4fb, #b9d9ec));
    background-size: cover; background-position: center;
    box-shadow: inset 0 0 0 1px rgba(20,33,61,.24), inset 0 0 16px rgba(255,255,255,.4);
    color: #13213a;
  }
  .face:before { content: ""; position: absolute; inset: 0; background: linear-gradient(155deg, rgba(255,255,255,.30), rgba(255,255,255,0) 32%, rgba(8,62,100,.06) 100%); pointer-events: none; }
  .face-inner { position: relative; z-index: 2; height: 100%; padding: 10px 14px 9px; display: flex; flex-direction: column; }
  .topline { display: flex; justify-content: space-between; align-items: flex-start; height: 17px; }
  .serial { font-family: "DejaVu Sans Mono", monospace; font-size: 12px; font-weight: 700; letter-spacing: 1.4px; color: #bf2d28; text-shadow: 0 0 1px rgba(255,255,255,.25); }
  .sold { font-size: 10.5px; font-weight: 700; letter-spacing: .7px; color: #1a2b42; }
  .sold span { font-weight: 500; letter-spacing: 0; opacity: .9; }
  .journey { display: flex; align-items: flex-end; justify-content: space-between; margin-top: 1px; }
  .station { font-size: clamp(21px, 6.7vw, 26px); line-height: 1.1; font-weight: 900; letter-spacing: 1px; color: #101c30; text-shadow: 0 1px 0 rgba(255,255,255,.35); white-space: nowrap; }
  .mid { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; padding: 0 5px 3px; min-width: 0; }
  .trainno { font-family: "DejaVu Sans Condensed", "DejaVu Sans", sans-serif; font-size: clamp(14px, 4.6vw, 18px); font-weight: 700; letter-spacing: .3px; line-height: 1; color: #112038; margin-bottom: 5px; white-space: nowrap; }
  .track { position: relative; width: 100%; height: 1px; background: #172a47; opacity: .9; }
  .track:after { content: ""; position: absolute; right: -1px; top: -3.5px; border-left: 7px solid #172a47; border-top: 4px solid transparent; border-bottom: 4px solid transparent; }
  .timerow { display: flex; align-items: baseline; justify-content: space-between; margin-top: 3px; }
  .time { font-family: "DejaVu Sans Condensed", "DejaVu Sans", sans-serif; font-size: clamp(20px, 6.2vw, 24px); font-weight: 700; letter-spacing: .2px; line-height: 1; color: #0e1a2e; white-space: nowrap; }
  .plus { color: #1a2b42; font-size: 11px; vertical-align: super; margin-left: 1px; }
  .duration { font-size: 10.5px; font-weight: 600; color: #1f3553; letter-spacing: .3px; white-space: nowrap; }
  .daterow { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-top: 5px; font-size: 10.5px; font-weight: 600; color: #1a2d49; letter-spacing: .2px; }
  .daterow .tag { font-weight: 700; color: #163657; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .divider { height: 1px; margin-top: 7px; background: repeating-linear-gradient(90deg, #203653 0 4px, transparent 4px 7px); opacity: .6; }
  .bottom { display: flex; align-items: flex-end; justify-content: space-between; flex: 1; padding-top: 5px; min-height: 0; }
  .fare { display: flex; align-items: baseline; gap: 5px; padding-bottom: 2px; white-space: nowrap; }
  .fare .k { font-size: 9.5px; font-weight: 700; color: #223a58; letter-spacing: .6px; }
  .fare .v { font-family: "DejaVu Sans Condensed", "DejaVu Sans", sans-serif; font-size: clamp(16px, 5vw, 19px); font-weight: 700; color: #0f1d32; letter-spacing: .2px; }
  .fare .seat { font-size: 9.5px; font-weight: 600; color: #24425f; margin-left: 4px; }
  .barcode { width: clamp(72px, 28vw, 104px); height: 29px; margin-left: auto; margin-right: 12px; position: relative; opacity: .9;
    background: repeating-linear-gradient(90deg, #111f33 0 1.5px, transparent 1.5px 3.2px, #111f33 3.2px 4px, transparent 4px 6.4px, #111f33 6.4px 8.4px, transparent 8.4px 9.5px); }
  .stamp { width: 52px; height: 52px; flex: 0 0 52px; border: 2px solid rgba(190,45,40,.86); border-radius: 50%; display: flex; flex-direction: column; align-items: center; justify-content: center; color: #bf2d28; transform: rotate(-9deg); position: relative; margin-right: 1px; margin-bottom: -1px; background: rgba(255,255,255,.04); }
  .stamp:before { content: ""; position: absolute; inset: 3px; border: 1px solid rgba(190,45,40,.55); border-radius: 50%; }
  .stamp b { font-size: 11px; line-height: 1; letter-spacing: 1px; font-weight: 800; }
  .stamp small { font-size: 6.5px; line-height: 1; margin-top: 3px; letter-spacing: .6px; font-weight: 600; }

  /* 展开明细（手机端竖排） */
  .ticket-detail { position: relative; z-index: 3; margin-top: 4px; padding: 12px 12px 10px; border-radius: 5px; background: #f8f4ea; color: #14213a; cursor: default; }
  .m-leg { padding: 8px 0; border-bottom: 1px dashed rgba(20,33,61,.22); }
  .m-leg:first-child { padding-top: 0; }
  .m-leg-top { display: flex; align-items: baseline; gap: 8px; font-size: 12px; font-weight: 600; }
  .m-leg-top b { font-family: "DejaVu Sans Condensed", "DejaVu Sans", sans-serif; font-size: 15px; letter-spacing: .3px; white-space: nowrap; }
  .m-leg-top span { font-size: 12px; line-height: 1.45; }
  .m-leg-meta { margin-top: 3px; font-size: 11px; color: #2c405c; }
  .m-wait { margin-top: 4px; font-size: 11px; color: #a3482d; font-weight: 600; }
  .m-notes { display: flex; flex-wrap: wrap; gap: 6px; padding-top: 8px; }
  .m-notes span { font-size: 10px; color: #a42e25; background: #fbe9e5; border-radius: 4px; padding: 2px 6px; }
  .m-detail-foot { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding-top: 10px; }
  .m-detail-foot span { font-size: 12px; font-weight: 600; }
  .m-detail-foot b { font-family: "DejaVu Sans Condensed", "DejaVu Sans", sans-serif; font-size: 17px; }
  .m-detail-foot button { height: 36px; padding: 0 13px; border-radius: 999px; border: 1px solid rgba(20,33,61,.3); background: #fffdf8; color: #14213a; font-size: 12px; font-weight: 700; }

  /* 底部筛选入口 */
  .m-filter-fab {
    position: fixed; left: 50%; bottom: calc(16px + env(safe-area-inset-bottom, 0px)); transform: translateX(-50%);
    z-index: 30; display: flex; align-items: center; gap: 8px; max-width: calc(100vw - 32px);
    background: #f7f1e5; color: #1a232b; border: 0; border-radius: 999px; padding: 12px 19px;
    font-size: 13px; font-weight: 700; box-shadow: 0 8px 24px rgba(0,0,0,.42), 0 1px 0 rgba(255,255,255,.6) inset; white-space: nowrap;
  }
  .m-filter-fab .ico { width: 14px; height: 14px; display: inline-block; position: relative; flex: 0 0 14px; }
  .m-filter-fab .ico:before { content: ""; position: absolute; left: 0; right: 0; top: 3px; height: 1.5px; background: #1a232b; border-radius: 2px; box-shadow: 0 5px 0 #1a232b; }
  .m-filter-fab small { font-weight: 500; color: #5f5a50; font-size: 11px; margin-left: 2px; overflow: hidden; text-overflow: ellipsis; }

  /* 手机端筛选抽屉：沿用同一套筛选 DOM，不重复造控件 */
  .sheet-backdrop { display: block; position: fixed; inset: 0; z-index: 40; background: rgba(3,7,10,.58); opacity: 0; pointer-events: none; transition: opacity .22s ease; }
  .sheet-backdrop.show { opacity: 1; pointer-events: auto; }
  .panel.filters {
    position: fixed !important; left: 0 !important; right: 0 !important; bottom: 0 !important; top: auto !important;
    z-index: 50 !important; max-width: 480px; margin: 0 auto !important; max-height: 88vh;
    display: flex !important; flex-direction: column; padding: 0 !important;
    border-radius: 24px 24px 0 0 !important; border: 0 !important; background: #f5efe3 !important; color: #14213a !important;
    box-shadow: 0 -10px 40px rgba(0,0,0,.5) !important; overflow: hidden;
    transform: translateY(105%); opacity: 0; pointer-events: none; transition: transform .26s cubic-bezier(.22,.75,.2,1), opacity .2s ease;
  }
  .panel.filters.open { transform: translateY(0); opacity: 1; pointer-events: auto; }
  .m-sheet-head { display: flex !important; align-items: center; gap: 10px; padding: 10px 16px 11px; border-bottom: 1px dashed rgba(20,33,61,.24); flex: 0 0 auto; background: #f5efe3; }
  .m-sheet-head .m-grip { width: 34px; height: 4px; border-radius: 4px; background: rgba(20,33,61,.3); position: absolute; left: 50%; top: 6px; transform: translateX(-50%); }
  .m-sheet-head b { margin-top: 6px; font-size: 16px; font-weight: 900; letter-spacing: .5px; color: #14213a; }
  .m-sheet-head .m-close { margin-left: auto; margin-top: 5px; width: 34px; height: 34px; border-radius: 50%; border: 1px solid rgba(20,33,61,.25); background: #fffdf8; color: #14213a; font-size: 21px; line-height: 30px; padding: 0; }
  .panel.filters .row { display: flex; flex-wrap: wrap; gap: 9px 11px; align-items: center; margin: 0 0 11px; padding: 0; }
  .panel.filters .row:last-child { margin-bottom: 0; }
  .panel.filters .f-toprow { padding: 12px 16px 0; margin-bottom: 8px; border-bottom: 1px dashed rgba(20,33,61,.15); padding-bottom: 10px; }
  .panel.filters .f-toprow .fgroup-chips, .panel.filters .f-toprow .sep, .panel.filters .f-toprow #toggleF, .panel.filters .f-toprow #reset { display: none !important; }
  .panel.filters .f-toprow label { font-size: 13px; font-weight: 700; color: #263c58; }
  #fbody { overflow-y: auto; -webkit-overflow-scrolling: touch; padding: 4px 16px 10px; flex: 1 1 auto; min-height: 0; }
  .panel.filters .row label { font-size: 12px; color: #32445c; gap: 6px; }
  .panel.filters .grp { font-size: 12px; color: #16263d; font-weight: 800; letter-spacing: .4px; display: block; width: 100%; margin-bottom: -2px; }
  .panel.filters .sep { display: none; }
  .panel.filters input[type=text], .panel.filters input[type=number], .panel.filters input[type=time], .panel.filters select {
    height: 42px; border: 1px solid rgba(20,33,61,.25); border-radius: 10px; padding: 0 10px; background: #fffdf8; color: #14213a; font-size: 16px; box-shadow: none;
  }
  .panel.filters input[type=text] { width: min(100%, 260px); }
  .panel.filters input[type=number] { width: 86px; }
  .panel.filters input[type=time] { width: 124px; }
  .panel.filters select { max-width: 100%; }
  .panel.filters .chips { display: flex; flex-wrap: wrap; gap: 7px; }
  .panel.filters .chip { display: inline-flex; align-items: center; gap: 6px; min-height: 38px; padding: 4px 13px; border: 1px solid rgba(20,33,61,.22); border-radius: 999px; background: #fffdf8; color: #2a3c55; font-size: 12px; cursor: pointer; }
  .panel.filters .chip .n { color: #6b6356; font-size: 11px; }
  .panel.filters .chip.on { background: #fff1e6; border-color: #d55436; color: #a9361e; font-weight: 700; }
  .panel.filters .chip.on .n { color: #a9361e; }
  .panel.filters .facet { display: flex; flex-wrap: wrap; gap: 6px; width: 100%; }
  .panel.filters .muted { color: #526178 !important; font-size: 12px !important; }
  .panel.filters .count { display: none; }
  .m-sheet-foot { display: flex !important; gap: 10px; padding: 10px 16px calc(12px + env(safe-area-inset-bottom, 0px)); border-top: 1px dashed rgba(20,33,61,.24); background: #f5efe3; flex: 0 0 auto; }
  .m-sheet-foot button { height: 48px; border-radius: 14px; border: 1px solid rgba(20,33,61,.22); background: #fffdf8; color: #14213a; font-size: 14px; font-weight: 700; flex: 0 0 28%; }
  .m-sheet-foot button.primary { flex: 1; border-color: #14213a; background: #14213a; color: #fffaf0; }
  #toast { bottom: calc(78px + env(safe-area-inset-bottom, 0px)) !important; z-index: 80; }
}

@media (max-width: 370px) {
  .m-tray { margin-left: 10px; margin-right: 10px; padding-left: 7px; padding-right: 7px; }
  .face-inner { padding-left: 11px; padding-right: 11px; }
  .barcode { margin-right: 7px; }
  .stamp { width: 46px; height: 46px; flex-basis: 46px; }
}
"""

JS = r"""(function(){
const DATA = window.__PLAN__ || {summary:{},plans:[]};
const SUM = DATA.summary || {};
const GROUPS = ['直达','A','B','C','D'];
const plans = (DATA.plans||[]).map((p,i)=>{
  const first = p.legs && p.legs[0];
  const night = (p.legs||[]).find(l=>l.night) || null;
  const vias = [];
  for(let k=0;k<p.legs.length-1;k++){ vias.push(p.legs[k].to); }
  const last = p.legs && p.legs[p.legs.length-1];
  return Object.assign({_i:i, _dep:first?first.dep_abs:null, _night:night, _via:vias,
    _arr:(p.arrive_station || (last&&last.to) || ''),
    _conn:(p.legs||[]).some(l=>l.src==='conn'), _dur:(first && p.arrive!=null)?p.arrive-first.dep_abs:null}, p);
});
const $ = s=>document.querySelector(s);
const esc = s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hm = t=>{if(!t)return null;const a=String(t).split(':');const h=+a[0],m=+a[1];if(isNaN(h)||isNaN(m))return null;return h*60+m;};
const fmtWait = w=>w==null?'':(w>=60?(Math.floor(w/60)+'h'+String(w%60).padStart(2,'0')):(w+'分'));
function durCN(min){
  if(min==null) return '';
  const h=Math.floor(min/60), m=Math.round(min%60);
  return h ? (h+'小时'+String(m).padStart(2,'0')+'分') : (m+'分');
}
function arriveOk(abs,lim){ return abs<=1440+lim; }
function depOk(abs,ge,le){ if(abs==null)return false; const g=hm(ge),l=hm(le); if(g!=null&&abs<g)return false; if(l!=null&&abs>l)return false; return true; }

const DEF = {depGe:SUM.after||'', depLe:'', nightGe:'', nightLe:'', nightMidnight:false,
  arriveBy:SUM.arrive_before||'', nextDayOnly:false, durMax:'', maxWait:'',
  priceMin:'', priceMax:'', sleeperOnly:false, berth:'', hideSold:false, hideOver:false, starOnly:false};
const state = Object.assign({q:'', groups:new Set(['直达','A','B','C']), showD:false,
  from:'', to:'', arriveMode:'', vias:new Set(), sort:'star', open:new Set(),
  mLimit:50, _sig:''}, DEF);

const froms = [...new Set(plans.map(p=>p.legs[0]&&p.legs[0].from).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const fromCount = {}; plans.forEach(p=>{ const s=p.legs[0]&&p.legs[0].from; if(s) fromCount[s]=(fromCount[s]||0)+1; });
const tos = [...new Set(plans.map(p=>p._arr).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh'));
const toCount = {}; plans.forEach(p=>{ if(p._arr) toCount[p._arr]=(toCount[p._arr]||0)+1; });
const nightSeats = {};
plans.forEach(p=>{ if(p._night && p._night.seat) nightSeats[p._night.seat]=(nightSeats[p._night.seat]||0)+1; });
const portalSet = new Set();
const allVia = {};
plans.forEach(p=>{
  p.legs.forEach((l,k)=>{ if(k<p.legs.length-1 && p.legs[k+1].src==='conn') portalSet.add(l.to); });
  new Set(p._via).forEach(s=>{ allVia[s]=(allVia[s]||0)+1; });
});
const vias = Object.entries(allVia).sort((a,b)=>b[1]-a[1]).slice(0,28).map(x=>x[0]);

function pass(p, opt){
  opt = opt || {};
  if(!opt.ignoreD && p.group==='D' && !state.showD) return false;
  if(!opt.ignoreGroup && !state.groups.has(p.group)) return false;
  if(state.q){
    const q = state.q.trim().toLowerCase();
    if(q){
      const hay = p.legs.map(l=>[l.train,l.from,l.to,l.seat].join(' ')).join(' ') + ' ' + p.group + ' ' + (p.sleep_note||'') + ' ' + (p.notes||[]).join(' ');
      if(hay.toLowerCase().indexOf(q)<0) return false;
    }
  }
  if(state.from && p.legs[0].from!==state.from) return false;
  if(state.to && p._arr!==state.to) return false;
  if(state.arriveMode==='conn' && !p._conn) return false;
  if(state.arriveMode==='direct' && p._conn) return false;
  if(!depOk(p._dep, state.depGe, state.depLe)) return false;
  if(state.nightGe || state.nightLe || state.nightMidnight){
    if(!p._night) return false;
    const nd = p._night.dep_abs;
    if(!depOk(nd, state.nightGe, state.nightLe)) return false;
    if(state.nightMidnight && !(nd>=1440)) return false;
  }
  if(state.arriveBy){ const lim=hm(state.arriveBy); if(lim==null || !arriveOk(p.arrive, lim)) return false; }
  if(state.nextDayOnly && !(p.arrive>=1440)) return false;
  if(state.durMax!=='' && !(p._dur!=null && p._dur <= +state.durMax)) return false;
  if(state.maxWait!=='' && p.max_wait > +state.maxWait) return false;
  if(state.priceMin!=='' && (p.total==null || p.total < +state.priceMin)) return false;
  if(state.priceMax!=='' && (p.total==null || p.total > +state.priceMax)) return false;
  if(state.sleeperOnly && !(p.berth_ok===true)) return false;
  if(state.berth && (!p._night || (p._night.seat||'')!==state.berth)) return false;
  if(state.hideSold && p.legs.some(l=>l.avail===false)) return false;
  if(state.hideOver && p.over_budget) return false;
  if(state.starOnly && !p.star) return false;
  if(!opt.ignoreVia && state.vias.size){ for(const v of state.vias){ if(p._via.indexOf(v)<0) return false; } }
  return true;
}
function sortFn(a,b){
  const nn = x=>x._night?x._night.dep_abs:9e9;
  const val = x=>(x._dur!=null && x.total!=null) ? x._dur*x.total : null;
  if(state.sort==='value'){
    const va=val(a), vb=val(b);
    if(va==null && vb==null) return a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
    if(va==null) return 1;
    if(vb==null) return -1;
    return va-vb || a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
  }
  if(state.sort==='star'){
    if(!!b.star - !!a.star) return (!!b.star - !!a.star);
    const go = {A:1,B:2,C:3,'直达':0,D:9};
    if((go[a.group]||9)!==(go[b.group]||9)) return (go[a.group]||9)-(go[b.group]||9);
    return a.arrive-b.arrive || a.transfers-b.transfers || a.max_wait-b.max_wait;
  }
  if(state.sort==='arrive') return a.arrive-b.arrive || (a.total||9e9)-(b.total||9e9);
  if(state.sort==='price') return (a.total||9e9)-(b.total||9e9) || a.arrive-b.arrive;
  if(state.sort==='wait') return a.max_wait-b.max_wait || a.arrive-b.arrive;
  if(state.sort==='transfers') return a.transfers-b.transfers || a.arrive-b.arrive;
  if(state.sort==='depAsc') return (a._dep||9e9)-(b._dep||9e9);
  if(state.sort==='depDesc') return (b._dep||-1)-(a._dep||-1);
  if(state.sort==='nightAsc') return nn(a)-nn(b) || a.arrive-b.arrive;
  if(state.sort==='nightDesc') return (b._night?b._night.dep_abs:-1)-(a._night?a._night.dep_abs:-1);
  if(state.sort==='dur') return (a._dur||9e9)-(b._dur||9e9);
  return 0;
}

function legText(l,idx){
  const arrPlus = (l.arr_abs>=1440 && l.dep_abs<1440) ? '<span class="plus">+1</span>' : '';
  let s = `<span class="leg"><b>${esc(l.train)}</b> ${esc(l.from)} ${esc(l.dep)}→${esc(l.to)} ${esc(l.arr)}${arrPlus}`;
  if(l.seat) s += ` <span class="seat">〔${esc(l.seat)} ${l.price!=null?Math.round(l.price*10)/10:''}${l.avail===false?'·无票':''}〕</span>`;
  s += '</span>';
  return s;
}
function routeHtml(p){
  let out = [];
  p.legs.forEach((l,i)=>{
    out.push(legText(l,i));
    if(i < p.legs.length-1) out.push(`<span class="wait">⇄换${esc(l.wait_str||fmtWait(l.wait_min))}</span>`);
  });
  return out.join(' ');
}
function tagsHtml(p){
  let t = [];
  if(p.sleep_note) t.push(`<span class="tag ${p.berth_ok?'ok':'gray'}">${esc(p.sleep_note)}</span>`);
  (p.notes||[]).forEach(n=>{
    const cls = n.indexOf('超预算')>=0||n.indexOf('无卧铺')>=0 ? 'bad' : (n.indexOf('无票')>=0?'warn':'gray');
    t.push(`<span class="tag ${cls}">${esc(n)}</span>`);
  });
  if(p.group==='D' && p.reason) t.push(`<span class="tag bad">${esc(p.reason)}</span>`);
  return t.join('');
}
function priceText(p){ return p.total==null ? '—' : (Math.round(p.total*10)/10).toString(); }
function valueScore(p){ return (p._dur!=null && p.total!=null) ? p._dur*p.total : null; }
function valueText(p){ return valueScore(p)==null ? '—' : Math.round(p._dur/60*p.total).toString(); }
function depCell(p){
  const f = p.legs[0]||{};
  const plus = (f.dep_abs>=1440)?'<span class="plus">+1</span>':'';
  return `${esc(f.dep||'—')}${plus}`;
}
function nightCell(p){
  if(!p._night) return '<span class="muted">—</span>';
  const n = p._night;
  const plus = (n.dep_abs>=1440)?'<span class="plus">+1</span>':'';
  return `${esc(n.dep)}${plus}开 <span class="muted">${esc(n.seat||'')}</span>`;
}

function detailHtml(p){
  let rows = p.legs.map((l,i)=>{
    const plus = (l.arr_abs>=1440 && l.dep_abs<1440) ? '+1' : '';
    let wait = '';
    if(i < p.legs.length-1){
      const nxt = p.legs[i+1];
      const w = (nxt.dep_abs!=null && l.arr_abs!=null) ? nxt.dep_abs - l.arr_abs : null;
      wait = w==null?esc(l.wait_str||''):fmtWait(w);
    }
    return `<tr><td>${i+1}</td><td><b>${esc(l.train)}</b></td><td>${esc(l.from)}</td><td>${esc(l.dep)}</td><td>${esc(l.to)}</td><td>${esc(l.arr)}${plus}</td><td>${esc(l.seat||'—')}</td><td>${l.price!=null?Math.round(l.price*10)/10:'—'}</td><td>${l.avail===false?'无票':(l.avail===true?'有':'未知')}</td><td>${i<p.legs.length-1?('换 '+wait):''}${l.night?' <span class="tag gray">夜车</span>':''}${l.src==='conn'?' <span class="tag gray">接驳</span>':''}</td></tr>`;
  }).join('');
  const extra = [];
  if(p.via_t && p.via_t.length) extra.push('走廊投影：'+p.via_t.map(t=>`${esc(t[1])} t=${t[0]}`).join('、'));
  if(p.group==='D' && p.reason) extra.push(p.reason);
  return `<tr class="detail"><td colspan="9">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
      <div><b>方案 #${p._i+1}</b> <span class="muted">· ${esc((p.legs[0]||{}).dep||'')} 出发 · 到达 ${esc(p.arrive_str)} · ${p.transfers} 次换乘 · 合计 ${priceText(p)} 元 · 全程 ${p._dur!=null?fmtWait(p._dur):'—'} · 最长等待 ${fmtWait(p.max_wait)||'—'} · 性价比值 ${valueText(p)} 元·时（越小越好）</span> ${tagsHtml(p)}</div>
      <button onclick="window.__copy(${p._i})">复制方案文本</button>
    </div>
    <table style="margin-top:6px"><thead><tr><th>段</th><th>车次</th><th>上车站</th><th>开</th><th>下车站</th><th>到</th><th>席别</th><th>票价</th><th>余票</th><th>衔接</th></tr></thead><tbody>${rows}</tbody></table>
    ${extra.length?`<div class="muted" style="margin-top:4px">${extra.join('　')}</div>`:''}
  </td></tr>`;
}

/* ---------- Mobile H5: ticket cards ---------- */
function dateCN(){
  const p=String(SUM.date||'').split('-');
  return p.length===3 ? (p[0]+'年'+p[1]+'月'+p[2]+'日') : String(SUM.date||'');
}
function serialOf(p){ return 'A'+String(100000+p._i).padStart(6,'0'); }
function arrMark(l, plus){
  return esc(l.arr)+(plus?'<span class="plus">+1</span>':'');
}
function mobileDetail(p){
  const legs = p.legs.map((l,i)=>{
    const plus = (l.arr_abs>=1440 && l.dep_abs<1440) ? '+1' : '';
    let wait = '';
    if(i < p.legs.length-1){
      const w = p.legs[i+1].dep_abs - l.arr_abs;
      wait = `<div class="m-wait">换乘等待 ${esc(fmtWait(w))}${p.legs[i+1].src==='conn'?' · 同城接驳':''}</div>`;
    }
    const price = l.price!=null ? (' · '+Math.round(l.price*10)/10+'元') : '';
    const avail = l.avail===false ? ' · 无票' : (l.avail===true?' · 有票':'');
    return `<div class="m-leg"><div class="m-leg-top"><b>${esc(l.train)}</b><span>${esc(l.from)} ${esc(l.dep)} → ${esc(l.to)} ${esc(l.arr)}${plus}</span></div><div class="m-leg-meta">${esc(l.seat||'—')}${price}${avail}${l.src==='conn'?' · 接驳':''}${l.night?' · 夜车':''}</div>${wait}</div>`;
  }).join('');
  const notes=(p.notes||[]).concat(p.reason?[p.reason]:[]);
  const noteHtml=notes.length?`<div class="m-notes">${notes.map(n=>`<span>${esc(n)}</span>`).join('')}</div>`:'';
  return `<div class="ticket-detail" onclick="event.stopPropagation()">${legs}${noteHtml}<div class="m-detail-foot"><span>合计 <b>${p.total==null?'—':'¥'+Math.round(p.total*10)/10}</b></span><button onclick="window.__copy(${p._i})">复制方案</button></div></div>`;
}
function ticketCard(p, idx){
  const legs=p.legs, first=legs[0], last=legs[legs.length-1];
  const direct=p.transfers===0;
  const open=state.open.has(p._i);
  const trainCenter = direct ? esc(first.train) : (p.transfers+' 次换乘');
  const pnum = p.total==null ? '—' : ('¥'+Math.round(p.total*10)/10);
  const seat = (first && first.seat) ? first.seat : '';
  const arrPlus = (p.arrive>=1440 && first.dep_abs<1440);
  const tag = (p.arrive>=1440?'次日到达':'当日到达') + ' · ' + (direct?'直达':p.transfers+'次换乘') + (p._conn?' · 含接驳':'') + (p.group==='D'?' · 绕路':'');
  return `<div class="scene"><div class="ticket ${idx%2?'t2':'t1'} ${open?'open':''}" onclick="window.__toggle(${p._i})">
    <div class="face"><div class="face-inner">
      <div class="topline"><span class="serial">${serialOf(p)}</span><span class="sold">${esc(first.from)}<span>售</span></span></div>
      <div class="journey"><div class="station">${esc(first.from)}</div><div class="mid"><div class="trainno">${trainCenter}</div><div class="track"></div></div><div class="station">${esc(last.to)}</div></div>
      <div class="timerow"><span class="time">${esc(first.dep)}</span><span class="duration">${esc(durCN(p._dur))}</span><span class="time">${arrMark(last, arrPlus)}</span></div>
      <div class="daterow"><span>${dateCN()}</span><span class="tag">${esc(tag)}</span></div>
      <div class="divider"></div>
      <div class="bottom"><div class="fare"><span class="k">票价</span><span class="v">${pnum}</span>${seat?`<span class="seat">${esc(seat)}</span>`:''}</div><div class="barcode"></div>${p.star?'<div class="stamp"><b>★ 优选</b><small>RAIL PLAN</small></div>':''}</div>
    </div></div>
    ${open?mobileDetail(p):''}
  </div></div>`;
}
function mobileTabsHtml(base, gc){
  const activeAll = !state.showD && state.groups.size===4 && state.groups.has('直达') && state.groups.has('A') && state.groups.has('B') && state.groups.has('C');
  const activeOne = g => !state.showD && state.groups.size===1 && state.groups.has(g);
  const allCount = base.filter(p=>p.group!=='D').length;
  const item=(key,label,count,active)=>`<div class="m-tab ${active?'active':''}" data-mtab="${key}">${label}<b>${count}</b></div>`;
  return item('all','全部',allCount,activeAll)
    + item('直达','直达',gc['直达']||0,activeOne('直达'))
    + item('A','1换',gc.A||0,activeOne('A'))
    + item('B','2换',gc.B||0,activeOne('B'))
    + item('C','3换',gc.C||0,activeOne('C'))
    + item('D','D绕路',gc.D||0,state.showD && state.groups.size===1 && state.groups.has('D'));
}
function mobileSortHtml(){
  const opts=[['star','★ 优选'],['arrive','到达最早'],['dur','总耗时'],['price','价格最低'],['value','性价比'],['transfers','换乘少']];
  return opts.map(([k,label])=>`<div class="m-sort-item ${state.sort===k?'active':''}" data-msort="${k}">${label}</div>`).join('');
}
function renderMobile(f, base, gc){
  const list=$('#mobileList');
  if(!list) return;
  const total=f.length;
  const shown=f.slice(0, state.mLimit);
  list.innerHTML = shown.length ? shown.map((p,i)=>ticketCard(p,i)).join('') : '<div class="m-empty">没有符合条件的方案。<br>放宽出发/到达时刻、价格或换乘条件，或打开筛选试试。</div>';
  const more=$('#mLoadMore');
  if(more){
    if(total>shown.length) more.innerHTML=`<button type="button" onclick="window.__loadMore()">加载更多（还有 ${total-shown.length} 条）</button>`;
    else if(total>0) more.innerHTML=`<div class="m-end">已显示全部 ${total} 条</div>`;
    else more.innerHTML='';
  }
  const tabs=$('#mTabs'); if(tabs) tabs.innerHTML=mobileTabsHtml(base,gc);
  const sort=$('#mSort'); if(sort) sort.innerHTML=mobileSortHtml();
  const totalEl=$('#mTotal'); if(totalEl) totalEl.textContent=total;
  const apply=$('#mApply'); if(apply) apply.textContent=`查看 ${total} 条方案`;
  const sum=$('#mFilterSummary');
  if(sum){
    const af=state.depGe||SUM.after||'不限';
    const ab=state.arriveBy||SUM.arrive_before||'不限';
    sum.textContent=`${af} 后 · 次日 ${ab} 前`;
  }
}

function syncInputs(){
  $('#depGe').value=state.depGe; $('#depLe').value=state.depLe;
  $('#nightGe').value=state.nightGe; $('#nightLe').value=state.nightLe;
  $('#nightMidnight').checked=state.nightMidnight;
  $('#arriveBy').value=state.arriveBy; $('#nextDayOnly').checked=state.nextDayOnly;
  $('#durMax').value=state.durMax; $('#maxWait').value=state.maxWait;
  $('#minP').value=state.priceMin; $('#maxP').value=state.priceMax;
  $('#sleeperOnly').checked=state.sleeperOnly; $('#berth').value=state.berth;
  $('#hideSold').checked=state.hideSold; $('#hideOver').checked=state.hideOver; $('#starOnly').checked=state.starOnly;
  $('#from').value=state.from; $('#to').value=state.to; $('#arriveMode').value=state.arriveMode; $('#sort').value=state.sort;
  $('#q').value=state.q;
}
function filterSig(){
  const ks=['q','showD','from','to','arriveMode','depGe','depLe','nightGe','nightLe','nightMidnight','arriveBy','nextDayOnly','durMax','maxWait','priceMin','priceMax','sleeperOnly','berth','hideSold','hideOver','starOnly','sort'];
  return JSON.stringify(ks.map(k=>state[k]).concat([[...state.groups].sort(), [...state.vias].sort()]));
}

function render(){
  const sig=filterSig();
  if(state._sig!==sig){ state._sig=sig; state.mLimit=50; }
  const f = plans.filter(p=>pass(p)).sort(sortFn);
  // 桌面端动态计数
  const base = plans.filter(p=>pass(p,{ignoreVia:true,ignoreGroup:true,ignoreD:true}));
  const gc = {}; GROUPS.forEach(g=>gc[g]=0); base.forEach(p=>{gc[p.group]=(gc[p.group]||0)+1;});
  GROUPS.forEach(g=>{ const el=document.querySelector(`[data-group="${g}"] .n`); if(el) el.textContent=gc[g]||0; });
  document.querySelectorAll('[data-group]').forEach(el=>{
    const g = el.getAttribute('data-group');
    if(g==='D') el.classList.toggle('on', state.showD); else el.classList.toggle('on', state.groups.has(g));
  });
  document.querySelectorAll('[data-quick]').forEach(el=>{
    const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
    el.classList.toggle('on', String(state[k])===v);
  });
  const vbase = plans.filter(p=>pass(p,{ignoreVia:true}));
  const vc={}; vbase.forEach(p=>{ new Set(p._via).forEach(s=>{vc[s]=(vc[s]||0)+1;}); });
  $('#facets').innerHTML = vias.map(s=>{
    const n=vc[s]||0; if(!n && !state.vias.has(s)) return '';
    const pl = portalSet.has(s)?'<span class="tag gray">接驳</span>':'';
    return `<span class="chip sm ${state.vias.has(s)?'on':''}" data-facet="${esc(s)}">${esc(s)}${pl}<span class="n">${n}</span></span>`;
  }).join('');
  const stat = $('#stat');
  stat.innerHTML = `筛选结果 <b>${f.length}</b> / ${plans.length} 条　·　★优选 ${f.filter(p=>p.star).length} 条` + (state.showD?`　·　含 D 组 ${f.filter(p=>p.group==='D').length} 条`:`　·　<span class="muted">D 组（绕路 ${gc.D||0} 条）已折叠，勾“D 绕路”可看</span>`);
  const cards = $('#cards');
  if(cards){
    const total=plans.length, stars=plans.filter(p=>p.star).length, conn=plans.filter(p=>p._conn).length,
      sold=plans.filter(p=>p.legs.some(l=>l.avail===false)).length, over=plans.filter(p=>p.over_budget).length;
    const item=(label,val,hint)=>`<div class="card"><b>${val}</b><span>${label}${hint?' · '+hint:''}</span></div>`;
    cards.innerHTML = item('可行链总数', total, '一条不删') + item('★优选', stars, '每组前几条') + item('A 组 1 换乘', plans.filter(p=>p.group==='A').length)
      + item('B 组 2 换乘', plans.filter(p=>p.group==='B').length) + item('含同城接驳', conn, '松江/虹桥等→上海南')
      + item('含无票段', sold, '可勾选隐藏') + item('超预算', over, '只打标不删') + item('D 组绕路', plans.filter(p=>p.group==='D').length, '默认折叠');
  }
  const tb = $('#tbody');
  if(tb){
    if(!f.length){ tb.innerHTML = `<tr><td colspan="9" class="empty">没有符合条件的方案。放宽出发/到达时刻、价格或等待时间，或勾上 D 组试试。</td></tr>`; }
    else {
      let htmls = [];
      f.forEach(p=>{
        const open = state.open.has(p._i);
        htmls.push(`<tr class="main ${open?'open':''}" onclick="window.__toggle(${p._i})">
          <td class="num">${p.star?'<span class="star-mark">★</span>':'<span class="muted">'+p._i+'</span>'}</td>
          <td><span class="gtag g-${esc(p.group)}">${esc(p.group)}</span></td>
          <td class="num">${depCell(p)}</td>
          <td class="route">${routeHtml(p)}<div style="margin-top:3px">${tagsHtml(p)}</div></td>
          <td class="num">${p.transfers}换</td>
          <td class="num">${esc(p.arrive_str)}</td>
          <td class="num"><b>${priceText(p)}</b></td>
          <td class="num hide-sm">${fmtWait(p.max_wait)||'—'}</td>
          <td class="num hide-sm">${nightCell(p)}</td>
        </tr>`);
        if(open) htmls.push(detailHtml(p));
      });
      tb.innerHTML = htmls.join('');
    }
  }
  renderMobile(f, base, gc);
}

window.__toggle = i=>{ if(state.open.has(i)) state.open.delete(i); else state.open.add(i); render(); };
window.__loadMore = ()=>{ state.mLimit += 50; render(); };
window.__copy = i=>{
  const p = plans.find(x=>x._i===i);
  const lines = p.legs.map((l,k)=>{
    const plus = (l.arr_abs>=1440&&l.dep_abs<1440)?'+1':'';
    let s = `${k+1}. ${l.train} ${l.from} ${l.dep}→${l.to} ${l.arr}${plus}` + (l.seat?` ${l.seat}${l.price!=null?' '+Math.round(l.price*10)/10+'元':''}`:'');
    if(k<p.legs.length-1) s += `（换 ${l.wait_str||fmtWait(l.wait_min)}）`;
    return s;
  });
  const txt = lines.join('\n') + `\n到达 ${p.arrive_str} ${p.arrive_station}｜${p.transfers}次换乘｜合计 ${priceText(p)} 元｜${p.sleep_note||''}`;
  const done = ()=>{ const b=$('#toast'); b.textContent='已复制'; b.style.opacity=1; setTimeout(()=>b.style.opacity=0,1200); };
  if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(txt).then(done,()=>fallbackCopy(txt,done)); } else fallbackCopy(txt,done);
};
function fallbackCopy(txt,done){ const ta=document.createElement('textarea'); ta.value=txt; document.body.appendChild(ta); ta.select(); try{document.execCommand('copy');}catch(e){} document.body.removeChild(ta); done(); }

function blurEl(el){ try{ if(el && el.blur) el.blur(); }catch(e){} }
function bindTime(id, key){
  const el=$(id);
  el.addEventListener('input',e=>{ state[key]=e.target.value; render(); });
  el.addEventListener('change',e=>{ state[key]=e.target.value; render(); blurEl(e.target); });
}
function bindCheck(id, key){
  $(id).addEventListener('change',e=>{ state[key]=e.target.checked; render(); });
}
function reset(){
  Object.assign(state, DEF);
  state.q=''; state.groups=new Set(['直达','A','B','C']); state.showD=false; state.from=''; state.to=''; state.arriveMode='';
  state.vias=new Set(); state.sort='star'; state.open=new Set(); state.mLimit=50; state._sig='';
  syncInputs(); render();
}
function bindMobile(){
  const tabs=$('#mTabs');
  if(tabs) tabs.addEventListener('click',e=>{
    const el=e.target.closest('[data-mtab]'); if(!el) return;
    const k=el.getAttribute('data-mtab');
    if(k==='all'){ state.groups=new Set(['直达','A','B','C']); state.showD=false; }
    else if(k==='D'){ state.groups=new Set(['D']); state.showD=true; }
    else { state.groups=new Set([k]); state.showD=false; }
    state.open=new Set();
    render();
  });
  const ms=$('#mSort');
  if(ms) ms.addEventListener('click',e=>{
    const el=e.target.closest('[data-msort]'); if(!el) return;
    state.sort=el.getAttribute('data-msort'); syncInputs(); render();
  });
  const panel=$('#filterPanel'), backdrop=$('#sheetBackdrop'), openBtn=$('#openFilter');
  const closeSheet=()=>{
    if(panel) panel.classList.remove('open');
    if(backdrop) backdrop.classList.remove('show');
    document.body.classList.remove('sheet-open');
    blurEl(document.activeElement);
  };
  if(openBtn) openBtn.addEventListener('click',()=>{
    if(panel) panel.classList.add('open');
    if(backdrop) backdrop.classList.add('show');
    document.body.classList.add('sheet-open');
  });
  const mClose=$('#mClose'); if(mClose) mClose.addEventListener('click',closeSheet);
  const mApply=$('#mApply'); if(mApply) mApply.addEventListener('click',()=>{
    closeSheet();
    try{ window.scrollTo({top:0,behavior:'smooth'}); }catch(e){ window.scrollTo(0,0); }
  });
  const mReset=$('#mReset'); if(mReset) mReset.addEventListener('click',reset);
  if(backdrop) backdrop.addEventListener('click',closeSheet);
  document.addEventListener('keydown',e=>{ if(e.key==='Escape') closeSheet(); });
}
function bind(){
  document.querySelectorAll('[data-group]').forEach(el=>{
    el.addEventListener('click',()=>{
      const g = el.getAttribute('data-group');
      if(g==='D'){ state.showD = !state.showD; if(state.showD) state.groups.add('D'); else state.groups.delete('D'); }
      else { if(state.groups.has(g)) state.groups.delete(g); else state.groups.add(g); }
      render();
    });
  });
  document.querySelectorAll('[data-quick]').forEach(el=>{
    el.addEventListener('click',()=>{
      const k=el.getAttribute('data-quick'), v=el.getAttribute('data-val');
      state[k] = (String(state[k])===v) ? '' : v;
      syncInputs(); render(); blurEl(document.activeElement);
    });
  });
  $('#q').addEventListener('input',e=>{ state.q=e.target.value; render(); });
  $('#q').addEventListener('change',e=>{ blurEl(e.target); });
  $('#from').addEventListener('change',e=>{ state.from=e.target.value; render(); blurEl(e.target); });
  $('#to').addEventListener('change',e=>{ state.to=e.target.value; render(); blurEl(e.target); });
  $('#arriveMode').addEventListener('change',e=>{ state.arriveMode=e.target.value; render(); blurEl(e.target); });
  bindTime('#depGe','depGe'); bindTime('#depLe','depLe');
  bindTime('#nightGe','nightGe'); bindTime('#nightLe','nightLe');
  bindTime('#arriveBy','arriveBy');
  bindCheck('#nightMidnight','nightMidnight'); bindCheck('#nextDayOnly','nextDayOnly');
  bindCheck('#sleeperOnly','sleeperOnly'); bindCheck('#hideSold','hideSold');
  bindCheck('#hideOver','hideOver'); bindCheck('#starOnly','starOnly');
  $('#durMax').addEventListener('change',e=>{ state.durMax=e.target.value; render(); blurEl(e.target); });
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
  $('#reset').addEventListener('click',reset);
  $('#facets').addEventListener('click',e=>{
    const el=e.target.closest('[data-facet]'); if(!el) return;
    const s=el.getAttribute('data-facet');
    if(state.vias.has(s)) state.vias.delete(s); else state.vias.add(s);
    render();
  });
}

function init(){
  $('#from').innerHTML = '<option value="">全部始发站</option>' + froms.map(s=>`<option value="${esc(s)}">${esc(s)}（${fromCount[s]||0}）</option>`).join('');
  $('#to').innerHTML = '<option value="">全部到站</option>' + tos.map(s=>`<option value="${esc(s)}">${esc(s)}（${toCount[s]||0}）</option>`).join('');
  $('#berth').innerHTML = '<option value="">任意</option>' + Object.entries(nightSeats).sort((a,b)=>b[1]-a[1]).map(([s,n])=>`<option value="${esc(s)}">${esc(s)}（${n}）</option>`).join('');
  const sum = SUM;
  document.title = `${sum.from||''}→${sum.to||''} 方案筛选器`;
  syncInputs(); bind(); bindMobile(); render();
}
window.__PLAN__ = DATA;
document.addEventListener('DOMContentLoaded',init);
})();
"""


def ticket_bg_css() -> str:
    asset = Path(__file__).resolve().parent / "assets" / "ticket_blue_bg.jpg"
    if asset.exists():
        import base64
        uri = "data:image/jpeg;base64," + base64.b64encode(asset.read_bytes()).decode("ascii")
        return f'url("{uri}")'
    return "linear-gradient(160deg,#e8f4fb,#b9d9ec)"


def build_html(data: dict, plan_path: Path) -> str:
    s = data.get("summary", {})
    title = f"{s.get('from','')} → {s.get('to','')} 铁路方案筛选器"
    after = s.get('after') or '不限'
    ab = s.get('arrive_before') or '不限'
    overnight_note = "（必须过夜）" if s.get('overnight') else "（当日到达也算）"
    sub = (f"出发日 {s.get('date','')} ｜ 约束 {html.escape(str(after))} 后发车 · 次日 {html.escape(str(ab))} 前到{overnight_note} ｜ "
           f"预算 {s.get('budget') if s.get('budget') is not None else '不限'} 元 ｜ 席别偏好 {s.get('berth','any')} ｜ 走廊容差 {s.get('detour_tol','-0.05')} ｜ "
           f"共 {len(data.get('plans', []))} 条可行链（生成于 {time.strftime('%Y-%m-%d %H:%M')}，数据源 {html.escape(plan_path.name)}）")
    payload = json.dumps({"summary": s, "plans": data.get("plans", [])}, ensure_ascii=False)
    payload = payload.replace("</", "<\\/")
    m_from = html.escape(str(s.get('from', '出发')))
    m_to = html.escape(str(s.get('to', '到达')))
    m_date = html.escape(str(s.get('date', '')))
    m_after = html.escape(str(after))
    m_ab = html.escape(str(ab))
    m_sub_rule = f"次日 {m_ab} 前到" + ("（必须过夜）" if s.get('overnight') else "")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{html.escape(title)}</title>
<style>:root{{--ticket-bg:{ticket_bg_css()}}}</style>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
  <div class="desk-head">
    <h1>{html.escape(title)}</h1>
    <div class="sub">{sub}</div>
    <div class="cards" id="cards"></div>
  </div>

  <div class="panel filters" id="filterPanel">
    <div class="m-sheet-head"><span class="m-grip"></span><b>筛选条件</b><button class="m-close" id="mClose" type="button" aria-label="关闭">×</button></div>
    <div class="row f-toprow">
      <div class="chips fgroup-chips">
        <span class="chip on" data-group="直达">直达 <span class="n">0</span></span>
        <span class="chip on" data-group="A">A 1换 <span class="n">0</span></span>
        <span class="chip on" data-group="B">B 2换 <span class="n">0</span></span>
        <span class="chip on" data-group="C">C 3换 <span class="n">0</span></span>
        <span class="chip" data-group="D">D 绕路(默认折叠) <span class="n">0</span></span>
      </div>
      <span class="sep"></span>
      <label><input id="starOnly" type="checkbox"> 只看 ★ 优选</label>
      <span class="sep"></span>
      <button id="toggleF" type="button">收起筛选</button>
      <button id="reset" type="button">重置筛选</button>
    </div>
    <div id="fbody">

    <div class="row">
      <span class="grp">首段出发</span>
      <label>不早于 <input id="depGe" type="time"></label>
      <span class="chips">
        <span class="chip sm" data-quick="depGe" data-val="18:00">18:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="19:00">19:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="20:00">20:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="21:00">21:00后</span>
        <span class="chip sm" data-quick="depGe" data-val="22:00">22:00后</span>
      </span>
      <label>不晚于 <input id="depLe" type="time"></label>
    </div>

    <div class="row">
      <span class="grp">夜车发车</span>
      <label>不早于 <input id="nightGe" type="time"></label>
      <span class="chips">
        <span class="chip sm" data-quick="nightGe" data-val="20:00">20:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="21:00">21:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="22:00">22:00后</span>
        <span class="chip sm" data-quick="nightGe" data-val="23:00">23:00后</span>
      </span>
      <label>不晚于 <input id="nightLe" type="time"></label>
      <label><input id="nightMidnight" type="checkbox"> 只在零点后发车（次日）</label>
    </div>

    <div class="row">
      <span class="grp">到达</span>
      <label>不晚于 <input id="arriveBy" type="time"></label>
      <label><input id="nextDayOnly" type="checkbox"> 只看次日到达</label>
      <span class="sep"></span>
      <label>全程耗时
        <select id="durMax">
          <option value="">不限</option><option value="600">≤10 小时</option><option value="720">≤12 小时</option>
          <option value="840">≤14 小时</option><option value="960">≤16 小时</option><option value="1080">≤18 小时</option>
        </select>
      </label>
      <label>最长换乘等待
        <select id="maxWait">
          <option value="">不限</option><option value="60">≤1 小时</option><option value="90">≤1.5 小时</option>
          <option value="120">≤2 小时</option><option value="180">≤3 小时</option><option value="240">≤4 小时</option>
        </select>
      </label>
    </div>

    <div class="row">
      <label>始发站 <select id="from"></select></label>
      <label>到站 <select id="to"></select></label>
      <label>到达方式
        <select id="arriveMode">
          <option value="">全部</option>
          <option value="conn">含同城接驳（经门户→终到站）</option>
          <option value="direct">直达终到（无接驳）</option>
        </select>
      </label>
      <label>夜车席别 <select id="berth"></select></label>
      <label>总价 <input id="minP" type="number" min="0" step="1" placeholder="最低"> – <input id="maxP" type="number" min="0" step="1" placeholder="最高"> 元</label>
    </div>

    <div class="row">
      <label>关键词 <input id="q" type="text" placeholder="车次 / 站名 / 席别，如 景德镇"></label>
      <label><input id="sleeperOnly" type="checkbox"> 只看夜车卧铺有余票</label>
      <label><input id="hideSold" type="checkbox"> 隐藏有段无票的方案</label>
      <label><input id="hideOver" type="checkbox"> 隐藏超预算的方案</label>
      <label>排序
        <select id="sort">
          <option value="star">★优选优先（默认）</option>
          <option value="arrive">到达最早</option>
          <option value="depAsc">出发最早</option>
          <option value="depDesc">出发最晚</option>
          <option value="nightAsc">夜车发车最早</option>
          <option value="nightDesc">夜车发车最晚</option>
          <option value="dur">总耗时最短</option>
          <option value="price">总价最低</option>
          <option value="value">性价比最高（耗时×价格）</option>
          <option value="wait">最长等待最短</option>
          <option value="transfers">换乘最少</option>
        </select>
      </label>
    </div>

    <div class="row" style="margin-top:2px">
      <span class="muted" style="font-size:12px">经某站换乘（点一下＝只看经该站换乘，可多选，再点取消）：</span>
      <div class="facet" id="facets"></div>
    </div>
    </div>
    <div class="count" id="stat"></div>
    <div class="m-sheet-foot"><button id="mReset" type="button">重置</button><button id="mApply" class="primary" type="button">查看方案</button></div>
  </div>

  <div class="panel desk-table" style="padding:0;overflow:auto">
    <table>
      <thead><tr>
        <th>★</th><th>组</th><th>出发</th><th>行程（点一行看分段明细）</th><th>换乘</th><th>到达</th><th>合计(元)</th><th class="hide-sm">最长等待</th><th class="hide-sm">夜车发车 / 席别</th>
      </tr></thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
  <div class="legend desk-legend">说明：★＝组内优选（满足预算+卧铺 → 无无票段 → 到达早 → 换乘少 → 等待短 → 总价低，每组前几条）。
  A＝1 次换乘；B＝2 次（含到达端同城接驳，如 上海松江→上海南）；C＝3 次；D＝绕路（走廊投影 t&lt;容差，默认折叠不显示，勾选可看）。
  时间口径：首段出发＝你上第一趟车的时刻；夜车发车＝过夜主段发车时刻（次日凌晨发车标 +1）；到达不晚于＝绝对到达时间 ≤ 次日该时刻（当日 22:28 也算，必须过夜另勾“只看次日到达”）。
  “·无票”＝该段区间席别无余票（仍可候补）；“超预算”只打标不删除。
  性价比最高＝排序按「全程耗时(小时)×合计票价(元)」从小到大排，数值越小性价比越高；票价未取到的方案排最后。</div>
</div>

<div class="mobile-app" id="mobileApp">
  <div class="m-header">
    <div class="m-eyebrow"><span class="m-rule"></span><span>{m_date} · 行程票</span></div>
    <div class="m-title">{m_from}<span class="arrow">→</span>{m_to}</div>
    <div class="m-sub"><b>{m_after}</b> 后出发 · {m_sub_rule} · 共 <span id="mTotal">{len(data.get('plans', []))}</span> 张行程票</div>
  </div>
  <div class="m-tabs" id="mTabs"></div>
  <div class="m-sort" id="mSort"></div>
  <div class="m-tray" id="mobileList"></div>
  <div class="m-more" id="mLoadMore"></div>
  <button class="m-filter-fab" id="openFilter" type="button"><span class="ico"></span><span>筛选</span><small id="mFilterSummary"></small></button>
</div>
<div class="sheet-backdrop" id="sheetBackdrop"></div>
<div id="toast" style="position:fixed;left:50%;bottom:28px;transform:translateX(-50%);background:#111;color:#fff;padding:6px 14px;border-radius:8px;opacity:0;transition:opacity .2s;pointer-events:none;font-size:13px"></div>
<script>window.__PLAN__ = {payload};</script>
<script>{JS}</script>
</body>
</html>
"""


def main() -> None:
    ap = argparse.ArgumentParser(description="plan_*.json → 单文件 HTML 方案筛选器")
    ap.add_argument("--plan", help="plan_*.json 路径；缺省按 --date/--to 找缓存")
    ap.add_argument("--date")
    ap.add_argument("--to")
    ap.add_argument("--out", default="方案筛选器.html", help="输出 HTML 路径")
    args = ap.parse_args()
    p = find_plan(args.plan, args.date, args.to)
    data = json.loads(p.read_text("utf-8"))
    out = Path(os.path.expanduser(args.out))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_html(data, p), "utf-8")
    n = len(data.get("plans", []))
    print(f"已生成筛选器：{out}（{n} 条方案，{out.stat().st_size/1024:.0f} KB，单文件离线可用）")


if __name__ == "__main__":
    main()
