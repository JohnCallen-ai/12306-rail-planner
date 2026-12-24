#!/usr/bin/env python3
"""生成 / 校验《省—市—站》静态知识库 references/stations-kb.json。

数据来源：12306 官网首页引用的站名文件 station_name_new_v<数字>.js（字段含所属城市）。
版本号写在文件名里 —— 本脚本抓官网首页取出最新版本号，与本地 KB 的 meta.version 比对：
  python scripts/build_stations_kb.py --check   # 只比对，不写文件；0=一致 1=有新版
  python scripts/build_stations_kb.py           # 有新版或本地无 KB 才重建（--force 强制重建）

城市→省、省→邻省 是手工维护的静态表（PROVINCES / ADJACENCY），其余全部来自 12306 官方文件。
建议校验周期：30 天一次（站名表随调图变化，节奏远慢于时刻表）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KB_PATH = ROOT / "references" / "stations-kb.json"
INDEX_URL = "https://www.12306.cn/index/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------- 静态表：省 → 所属城市
PROVINCES: dict[str, list[str]] = {
    "北京": ["北京"],
    "天津": ["天津"],
    "上海": ["上海"],
    "重庆": ["重庆", "长寿", "涪陵", "万州", "梁平", "彭水", "綦江", "南川", "黔江", "石柱", "石柱县",
             "秀山", "武隆", "巫山", "云阳", "奉节", "酉阳", "丰都", "垫江", "潼南", "荣昌", "永川",
             "合川", "江津", "大足", "璧山"],
    "河北": ["石家庄", "唐山", "秦皇岛", "邯郸", "邢台", "保定", "张家口", "承德", "沧州", "廊坊",
             "衡水", "深州"],
    "山西": ["太原", "大同", "阳泉", "长治", "晋城", "朔州", "晋中", "运城", "忻州", "临汾", "吕梁"],
    "内蒙古": ["呼和浩特", "包头", "乌海", "赤峰", "通辽", "鄂尔多斯", "呼伦贝尔", "巴彦淖尔",
              "乌兰察布", "兴安", "锡林郭勒", "阿拉善", "二连浩特"],
    "辽宁": ["沈阳", "大连", "鞍山", "抚顺", "本溪", "丹东", "锦州", "营口", "阜新", "辽阳", "盘锦",
             "铁岭", "朝阳", "葫芦岛"],
    "吉林": ["长春", "吉林", "四平", "辽源", "通化", "白山", "松原", "白城", "延边"],
    "黑龙江": ["哈尔滨", "齐齐哈尔", "鸡西", "鹤岗", "双鸭山", "大庆", "伊春", "佳木斯", "七台河",
              "牡丹江", "黑河", "绥化", "加格达奇", "桦南", "林口", "马桥河"],
    "江苏": ["南京", "无锡", "徐州", "常州", "苏州", "南通", "连云港", "淮安", "盐城", "扬州", "镇江",
             "泰州", "宿迁", "仪征"],
    "浙江": ["杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "衢州", "台州", "丽水", "建德",
             "玉环", "温岭"],
    "安徽": ["合肥", "芜湖", "蚌埠", "淮南", "马鞍山", "淮北", "铜陵", "安庆", "黄山", "滁州", "阜阳",
             "宿州", "六安", "亳州", "池州", "宣城", "凤阳"],
    "福建": ["福州", "厦门", "莆田", "三明", "泉州", "漳州", "南平", "龙岩", "宁德", "长汀", "建宁",
             "沙县", "上杭", "安溪", "来舟"],
    "江西": ["南昌", "景德镇", "萍乡", "九江", "新余", "鹰潭", "赣州", "吉安", "宜春", "抚州", "上饶",
             "崇仁", "临川", "于都", "芦溪", "资溪"],
    "山东": ["济南", "青岛", "淄博", "枣庄", "东营", "烟台", "潍坊", "济宁", "泰安", "威海", "日照",
             "临沂", "德州", "聊城", "滨州", "菏泽", "莱芜"],
    "河南": ["郑州", "开封", "洛阳", "平顶山", "安阳", "鹤壁", "新乡", "焦作", "濮阳", "许昌", "漯河",
             "三门峡", "南阳", "商丘", "信阳", "周口", "驻马店", "济源"],
    "湖北": ["武汉", "黄石", "十堰", "宜昌", "襄阳", "鄂州", "荆门", "孝感", "荆州", "黄冈", "咸宁",
             "随州", "恩施", "仙桃", "潜江", "天门", "神农架", "汉川", "钟祥", "宜城", "武穴", "浠水",
             "蕲春", "京山", "当阳"],
    "湖南": ["长沙", "株洲", "湘潭", "衡阳", "邵阳", "岳阳", "常德", "张家界", "益阳", "郴州", "永州",
             "怀化", "娄底", "吉首", "邵东"],
    "广东": ["广州", "深圳", "珠海", "汕头", "佛山", "韶关", "湛江", "肇庆", "江门", "茂名", "惠州",
             "梅州", "汕尾", "河源", "阳江", "清远", "东莞", "中山", "潮州", "揭阳", "云浮"],
    "广西": ["南宁", "柳州", "桂林", "梧州", "北海", "防城港", "钦州", "贵港", "玉林", "百色", "贺州",
             "河池", "来宾", "崇左"],
    "海南": ["海口", "三亚", "儋州", "万宁", "东方", "文昌", "琼海", "澄迈", "临高", "乐东", "陵水", "昌江"],
    "四川": ["成都", "自贡", "攀枝花", "泸州", "德阳", "绵阳", "广元", "遂宁", "内江", "乐山", "南充",
             "眉山", "宜宾", "广安", "达州", "雅安", "巴中", "资阳", "阿坝藏族羌族自治州", "西昌"],
    "贵州": ["贵阳", "六盘水", "遵义", "安顺", "毕节", "铜仁", "兴义", "凯里", "都匀"],
    "云南": ["昆明", "曲靖", "玉溪", "保山", "昭通", "丽江", "普洱", "临沧", "楚雄", "蒙自", "文山",
             "景洪", "大理", "香格里拉", "勐腊", "个旧", "元江", "墨江", "宁洱", "漾濞", "永平", "峨山", "南涧"],
    "西藏": ["拉萨", "日喀则", "林芝", "山南", "那曲", "贡嘎", "岗嘎", "加查", "朗县", "米林", "桑日", "扎囊"],
    "陕西": ["西安", "铜川", "宝鸡", "咸阳", "渭南", "延安", "汉中", "榆林", "安康", "商洛", "华阴", "富平", "蒲城"],
    "甘肃": ["兰州", "嘉峪关", "金昌", "白银", "天水", "武威", "张掖", "平凉", "酒泉", "庆阳", "定西",
             "陇南", "玉门"],
    "青海": ["西宁", "海东", "海北州", "海西州", "格尔木", "德令哈", "茫崖"],
    "宁夏": ["银川", "石嘴山", "吴忠", "固原", "中卫", "灵武", "青铜峡"],
    "新疆": ["乌鲁木齐", "克拉玛依", "吐鲁番", "哈密", "昌吉", "博乐", "巴音郭楞蒙古自治州", "阿克苏",
             "阿图什", "喀什", "和田", "伊宁", "塔城", "阿勒泰", "库尔勒", "石河子", "铁门关"],
    "香港": ["香港"],
}

# ---------------------------------------------------------------- 静态表：省 → 邻省
ADJACENCY: dict[str, list[str]] = {
    "北京": ["天津", "河北"],
    "天津": ["北京", "河北"],
    "河北": ["北京", "天津", "辽宁", "内蒙古", "山西", "河南", "山东"],
    "山西": ["内蒙古", "河北", "河南", "陕西"],
    "内蒙古": ["黑龙江", "吉林", "辽宁", "河北", "山西", "陕西", "宁夏", "甘肃"],
    "辽宁": ["吉林", "内蒙古", "河北"],
    "吉林": ["黑龙江", "辽宁", "内蒙古"],
    "黑龙江": ["吉林", "内蒙古"],
    "上海": ["江苏", "浙江"],
    "江苏": ["山东", "安徽", "浙江", "上海"],
    "浙江": ["上海", "江苏", "安徽", "江西", "福建"],
    "安徽": ["江苏", "浙江", "江西", "湖北", "河南", "山东"],
    "福建": ["浙江", "江西", "广东"],
    "江西": ["浙江", "安徽", "湖北", "湖南", "广东", "福建"],
    "山东": ["河北", "河南", "安徽", "江苏"],
    "河南": ["河北", "山东", "安徽", "湖北", "陕西", "山西"],
    "湖北": ["河南", "安徽", "江西", "湖南", "重庆", "陕西"],
    "湖南": ["湖北", "江西", "广东", "广西", "贵州", "重庆"],
    "广东": ["福建", "江西", "湖南", "广西", "香港"],
    "广西": ["广东", "湖南", "贵州", "云南"],
    "海南": [],
    "重庆": ["湖北", "湖南", "贵州", "四川", "陕西"],
    "四川": ["重庆", "贵州", "云南", "西藏", "青海", "甘肃", "陕西"],
    "贵州": ["重庆", "湖南", "广西", "云南", "四川"],
    "云南": ["西藏", "四川", "贵州", "广西"],
    "西藏": ["新疆", "青海", "四川", "云南"],
    "陕西": ["山西", "河南", "湖北", "重庆", "四川", "甘肃", "宁夏", "内蒙古"],
    "甘肃": ["内蒙古", "宁夏", "陕西", "四川", "青海", "新疆"],
    "青海": ["甘肃", "四川", "西藏", "新疆"],
    "宁夏": ["内蒙古", "陕西", "甘肃"],
    "新疆": ["甘肃", "青海", "西藏"],
    "香港": ["广东"],
}

# 12306 站名表里带“城市”字段的境外车站（不进入省级锚点）
FOREIGN = {"万象", "磨丁", "琅勃拉邦", "孟赛", "纳堆", "老挝万荣"}

_FILE_RE = re.compile(r"station_name_new_v(\d+)\.js")


def fetch(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8-sig", errors="replace")


def latest_version() -> tuple[int, str]:
    """返回 (版本号, 文件名)。抓 12306 首页找 station_name_new_v<数字>.js。"""
    html = fetch(INDEX_URL)
    m = _FILE_RE.search(html)
    if not m:
        raise SystemExit("未在 12306 首页找到 station_name_new_v*.js —— 官网可能改版，请人工检查")
    return int(m.group(1)), m.group(0)


def parse_stations(js_text: str) -> list[dict]:
    """解析 station_name_new_v*.js：@简码|站名|电报码|拼音|简拼|序号|区号|城市|..."""
    out: list[dict] = []
    for seg in js_text.replace("\n", "").split("@"):
        p = seg.split("|")
        if len(p) >= 8 and p[1].strip() and p[2].strip():
            out.append({"name": p[1].strip(), "code": p[2].strip().upper(), "city": p[7].strip()})
    return out


def pick_rep(city: str, stations: list[dict]) -> tuple[str, str, bool]:
    """给一个城市选代表站（供 12306 城市码查询用）：同名站优先，其次以城市名开头的站，否则第一个。"""
    for s in stations:
        if s["name"] == city:
            return s["name"], s["code"], False
    cands = [s for s in stations if s["name"].startswith(city)]
    if cands:
        cands.sort(key=lambda s: len(s["name"]))
        return cands[0]["name"], cands[0]["code"], True
    return stations[0]["name"], stations[0]["code"], True


def build(version: int, fname: str, js_text: str) -> dict:
    stations = parse_stations(js_text)
    city2prov: dict[str, str] = {}
    for prov, cities in PROVINCES.items():
        for c in cities:
            if c in city2prov:
                raise SystemExit(f"PROVINCES 表重复城市：{c}（{city2prov[c]} 与 {prov}）")
            city2prov[c] = prov

    by_city: dict[str, list[dict]] = {}
    for s in stations:
        by_city.setdefault(s["city"], []).append(s)

    provinces: dict[str, dict] = {p: {"cities": {}} for p in PROVINCES}
    overseas: dict[str, list] = {}
    unmapped: dict[str, list] = {}

    for city, ss in by_city.items():
        pairs = [[s["name"], s["code"]] for s in ss]
        if city in FOREIGN:
            overseas[city] = pairs
        elif city in city2prov:
            prov = city2prov[city]
            rep_name, rep_code, fallback = pick_rep(city, ss)
            provinces[prov]["cities"][city] = {
                "rep": rep_name,
                "code": rep_code,
                "rep_fallback": fallback,
                "stations": pairs,
            }
        else:
            unmapped[city] = pairs

    # 去掉没有任何城市的省（基本不会有）
    provinces = {p: v for p, v in provinces.items() if v["cities"]}

    return {
        "meta": {
            "schema": 1,
            "source": f"https://www.12306.cn/index/script/core/common/{fname}",
            "station_file": fname,
            "version": version,
            "built_at": datetime.date.today().isoformat(),
            "stations": len(stations),
            "cities": len(by_city),
            "provinces": len(provinces),
            "note": "省—市—站静态字典；不含任何车次/时刻/结论。由 build_stations_kb.py 生成，建议 30 天校验一次。",
        },
        "adjacency": ADJACENCY,
        "provinces": provinces,
        "overseas": overseas,
        "unmapped": unmapped,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="生成/校验 12306 省—市—站 知识库")
    ap.add_argument("--check", action="store_true", help="只比对官网版本号，不写文件")
    ap.add_argument("--force", action="store_true", help="忽略版本号，强制重建")
    args = ap.parse_args()

    ver, fname = latest_version()
    local = json.loads(KB_PATH.read_text("utf-8")) if KB_PATH.exists() else None
    local_ver = local["meta"]["version"] if local else None

    if args.check:
        if local_ver == ver:
            print(f"站表 KB 已是最新：v{ver}（{fname}，建于 {local['meta']['built_at']}）")
            return
        print(f"站表 KB 有新版：本地 v{local_ver} → 官网 v{ver}（{fname}）；请运行 python scripts/build_stations_kb.py")
        sys.exit(1)

    if local_ver == ver and not args.force:
        print(f"站表 KB 已是最新 v{ver}（{local['meta']['built_at']}），无需重建（--force 可强制）。")
        return

    js = fetch(f"https://www.12306.cn/index/script/core/common/{fname}")
    kb = build(ver, fname, js)
    KB_PATH.parent.mkdir(parents=True, exist_ok=True)
    KB_PATH.write_text(json.dumps(kb, ensure_ascii=False, separators=(",", ":")), "utf-8")

    m = kb["meta"]
    print(f"已写入 {KB_PATH}")
    print(f"  站表 {m['station_file']}：{m['stations']} 站 / {m['cities']} 城市 / {m['provinces']} 省")
    if kb["unmapped"]:
        print("  ⚠️ 未归省的城市（请补进 PROVINCES）：" + "、".join(kb["unmapped"].keys()))
    fb = [f"{p}/{c}" for p, v in kb["provinces"].items() for c, d in v["cities"].items() if d["rep_fallback"]]
    if fb:
        print("  代表站为候选（无同名站）：" + "、".join(fb[:30]) + (" …" if len(fb) > 30 else ""))


if __name__ == "__main__":
    main()
