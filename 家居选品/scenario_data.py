"""消费场景与人群规模测算。

不同品类的「谁需要它」完全不一样：
  空调罩 → 有中央空调的独栋家庭
  旅行颈枕 → 坐飞机 / 坐火车通勤 / 办公午休 / 住校的学生

所以这里按「产品 → 场景」映射，每个场景给出：人群基数、数据来源、
「其中多大比例会买」的转化假设。三者相乘才是真实可触达人数。

数据来源分两类，页面分别标注：
  1. Census ACS 官方接口实时拉取（通勤方式、通勤时长、在校学生）
  2. 行业公开统计（航空客运量、铁路客运量），常量 + 来源年份

Census 拉不到时用 FALLBACK 里的同口径公开值，并在结果里标 fallback=True，
不会静默拿旧数据冒充新数据。

用法：
    python scenario_data.py            # 拉取并缓存
    python scenario_data.py --diag     # 拉取并打印每张表的全部变量（核对索引）
    python scenario_data.py --print    # 只读缓存并输出测算
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"D:\家居选品")
CACHE = ROOT / "data" / "census_cache"
CACHE.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "data" / "scenario_data.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")

# Census 拉不到时的回退值（ACS 2023 五年调查，全国口径）。
# 这些是公开统计的整数近似值，只用于让页面在断网时仍可展示量级。
FALLBACK_CENSUS = {
    "workers": 158_000_000,             # B08301_001E 受雇人口
    "transit_commuters": 10_000_000,    # B08301_005E 公共交通通勤
    "carpoolers": 13_400_000,           # B08301_004E 拼车
    "work_from_home": 21_300_000,       # B08301_021E 居家办公
    "long_commuters_45min_plus": 23_000_000,  # B08303 45 分钟以上
    "students_enrolled": 80_000_000,    # B14001_002E 在读
    "college_students": 21_400_000,     # B14001_008E+009E 大学及以上
}


def fetch(url: str, cache_name: str, retries: int = 3, force: bool = False) -> bytes:
    cached = CACHE / cache_name
    if not force and cached.exists() and cached.stat().st_size > 100:
        return cached.read_bytes()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            cached.write_bytes(body)
            return body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            time.sleep(2 + attempt * 2)
    raise RuntimeError(f"下载失败 {url}: {last}")


def acs_national(table_id: str, cache_name: str, force: bool = False) -> dict[str, float]:
    """拉全国口径的一张 ACS 表，返回 {变量: 数值}。

    g=010XX00US 返回美国汇总行（NAME='United States'）；
    之前误用 g=010XX00US$0400000（州层级），只有 52 个州、没有汇总行，
    导致全部落回 fallback。
    """
    url = f"https://data.census.gov/api/access/data/table?g=010XX00US&id={table_id}"
    raw = fetch(url, cache_name, force=force)
    rows = (json.loads(raw).get("response") or {}).get("data") or []
    if len(rows) < 2:
        return {}
    hdr = rows[0]
    if "NAME" not in hdr:
        return {}
    ni = hdr.index("NAME")
    for row in rows[1:]:
        if not row or ni >= len(row):
            continue
        if str(row[ni]).strip().lower() != "united states":
            continue
        rec: dict[str, float] = {}
        for i, k in enumerate(hdr):
            if i >= len(row):
                continue
            try:
                rec[k] = float(row[i])
            except (TypeError, ValueError):
                continue
        return rec
    return {}


# 行业公开统计：不在 Census 里，写死常量并标注来源与年份。
# 页面会把这些和 Census 实测数据分开标注，避免看起来像同一口径。
INDUSTRY_FACTS = {
    "air_passengers_us_yr": {
        "value": 862_000_000,
        "label": "美国航空旅客登机人次（国内+国际）",
        "source": "BTS 航空旅客统计，2023 年",
        "note": "人次口径：一个人来回算两次",
        "people_estimate": 250_000_000,
        "people_note": "去重后约 2.5 亿「人」有乘机行为（行业估算）",
    },
    "amtrak_riders_yr": {
        "value": 28_600_000,
        "label": "Amtrak 年客运量",
        "source": "Amtrak 年报，2023 财年",
        "note": "不含通勤铁路",
        "people_estimate": 15_000_000,
        "people_note": "常旅客与偶发旅客合计，去重估算",
    },
    "commuter_rail_trips_yr": {
        "value": 300_000_000,
        "label": "通勤铁路年客运量",
        "source": "APTA 公共交通统计（疫情前约 4 亿，当前恢复约七成）",
        "note": "纽约、芝加哥、波士顿等大城市通勤线",
        "people_estimate": 5_000_000,
        "people_note": "通勤铁路乘客大多为固定人群，去重后人数远小于人次",
    },
}


def build(diag: bool = False, force: bool = False) -> dict:
    def show(tag: str, rec: dict, want: dict[str, str]) -> None:
        """诊断：把表里所有非零变量打出来，方便核对索引对不对。"""
        if not diag or not rec:
            return
        print(f"  --- {tag} 全部非零变量 ---")
        for k in sorted(rec):
            if k.endswith("E") and rec[k]:
                mark = " ★" if k in want else ""
                print(f"      {k:<16} {rec[k]:>15,.0f}{mark}")
        print(f"  --- 期望值: {want}")

    census: dict[str, float] = {}
    source = "census_api"

    try:
        print("[1/4] 通勤方式（B08301）", flush=True)
        b08301 = acs_national("ACSDT5Y2023.B08301", "ACS_B08301_us.json", force=force)
        # B08301 结构（2023 ACS 5 年，全国行实测）：
        #   001 合计 157,645,183
        #   003 独自开车 004 拼车 005 公共交通合计（9,987,277）
        #   006 公交 007 有轨电车 008 地铁/高架 009 铁路 010 轮渡 011 出租车
        #   012 摩托车 013 自行车 014 步行 015 其他 016 其他方式（357k）
        #   021 居家办公（21,267,373）
        census["workers"] = b08301.get("B08301_001E")
        census["transit_commuters"] = b08301.get("B08301_005E")
        census["carpoolers"] = b08301.get("B08301_004E")
        census["work_from_home"] = b08301.get("B08301_021E")
        show("B08301", b08301, {
            "B08301_001E": "受雇总人数（约 1.58 亿）",
            "B08301_005E": "公共交通合计（约 1000 万）",
            "B08301_021E": "居家办公（约 2130 万）",
        })

        print("[2/4] 通勤时长（B08303）", flush=True)
        b08303 = acs_national("ACSDT5Y2023.B08303", "ACS_B08303_us.json", force=force)
        # 001 合计 / 002 <5 分 / … / 011 45-59 分 / 012 60-89 分 / 013 90 分+
        census["long_commuters_45min_plus"] = sum(
            b08303.get(f"B08303_{i:03d}E", 0) for i in (11, 12, 13))
        show("B08303", b08303, {
            "B08303_011E": "45-59 分钟",
            "B08303_012E": "60-89 分钟",
        })

        print("[3/4] 在校学生（B14001）", flush=True)
        b14001 = acs_national("ACSDT5Y2023.B14001", "ACS_B14001_us.json", force=force)
        # 001 合计 / 002 在读 / 003 学前 / 004 幼儿园 / 005-007 1-12 年级
        #   008 大学本科 / 009 研究生 / 010 未在读
        census["students_enrolled"] = b14001.get("B14001_002E")
        census["college_students"] = (b14001.get("B14001_008E", 0)
                                      + b14001.get("B14001_009E", 0))
        show("B14001", b14001, {
            "B14001_002E": "在读总人数（约 7800 万）",
            "B14001_008E": "大学本科（约 1900 万）",
        })
    except Exception as exc:  # noqa: BLE001
        print(f"  Census 拉取失败，改用公开统计回退值: {exc}", flush=True)
        source = "fallback"

    # 补齐缺失项（部分表失败时仍能出完整结果）
    for k, v in FALLBACK_CENSUS.items():
        if not census.get(k):
            census[k] = v
            source = "fallback" if source != "fallback" else source

    print("[4/4] 旅行人数（行业统计，非 Census）", flush=True)

    return {
        "census": census,
        "census_source": source,
        "industry": INDUSTRY_FACTS,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


# 产品 → 消费场景 + 消费人群。
#
# 语义拆分（用户要求）：
#   消费场景 = 「什么时候、什么情况下会用这个品」——坐飞机、坐火车、办公室午休、宿舍。
#   消费人群 = 「这个场景里有多少人」——坐飞机 2.5 亿人、坐火车 2000 万人。
#
# 所以每个条目同时带两个维度：
#   occasion  = 场景本身（第四步展示，不讲人数）
#   audience  = 场景对应的人群（第五步展示，讲人数）
#   share     = 人群里多大比例会买（第五步的转化假设）
SCENARIO_PROFILES = {
    "travel_pillow": {
        "label": "旅行颈枕 / 旅行枕",
        "scenarios": [
            {"key": "air",
             "occasion": "长途飞行",
             "audience": "航空旅客",
             "desc": "长途航班上支撑颈部、帮助入睡；短途飞行通常不会专门带",
             "base": "air_people", "share": 0.08},
            {"key": "rail",
             "occasion": "坐火车 / 通勤铁路",
             "audience": "铁路乘客",
             "desc": "长通勤或过夜车次上靠着睡；普通通勤座位能靠，需求弱",
             "base": "rail_people", "share": 0.05},
            {"key": "transit",
             "occasion": "公共交通通勤",
             "audience": "公交 / 地铁通勤族",
             "desc": "地铁公交上打盹；大多短途，只有长途通勤才会买",
             "base": "transit_commuters", "share": 0.03},
            {"key": "office",
             "occasion": "办公室午休",
             "audience": "上班族",
             "desc": "公司午睡撑颈；很多人用外套或抱枕凑合",
             "base": "workers", "share": 0.005},
            {"key": "college",
             "occasion": "宿舍 / 图书馆",
             "audience": "在校大学生",
             "desc": "宿舍午休、图书馆打盹；学生党价格敏感",
             "base": "college_students", "share": 0.02},
        ],
    },
    "ac_cover": {
        "label": "空调外机罩",
        "scenarios": [
            {"key": "single_family",
             "occasion": "换季收纳（入冬前）",
             "audience": "独栋住宅家庭",
             "desc": "只有独栋才有室外机；入冬前给外机套罩防雪防落叶",
             "base": "single_family_households", "share": 0.08},
        ],
    },
    "weighted_blanket": {
        "label": "加重毛毯",
        "scenarios": [
            {"key": "adults",
             "occasion": "睡眠（失眠 / 焦虑）",
             "audience": "有睡眠困扰的成年人",
             "desc": "加重毯帮助放松入睡；CDC 口径约三成成年人睡眠不足",
             "base": "adults_sleep_issue", "share": 0.03},
        ],
    },
}

# 额外基线（不在 Census 主表里，但场景要用）
EXTRA_BASES = {
    "single_family_households": 82_000_000,   # 独栋房家庭（来自 region_analysis）
    "adults_sleep_issue": 70_000_000,         # CDC：约三成成年人睡眠不足
}


def compute(products: dict | None = None) -> dict:
    """把人群基数 × 转化假设算成可触达人数。"""
    if products is None:
        products = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else build()

    cen = products.get("census") or {}
    ind = products.get("industry") or {}

    def base_value(key: str) -> float:
        if key == "air_people":
            return float((ind.get("air_passengers_us_yr") or {}).get("people_estimate") or 0)
        if key == "rail_people":
            return float((ind.get("amtrak_riders_yr") or {}).get("people_estimate") or 0) \
                 + float((ind.get("commuter_rail_trips_yr") or {}).get("people_estimate") or 0)
        if key in EXTRA_BASES:
            return float(EXTRA_BASES[key])
        if key in ind:
            return float((ind.get(key) or {}).get("value") or 0)
        return float(cen.get(key) or 0)

    def base_source(key: str) -> str:
        if key in ("air_people", "rail_people"):
            return "行业统计"
        if key in EXTRA_BASES:
            return "公开估算"
        if key in ind:
            return "行业统计"
        return "Census"

    out: dict[str, dict] = {}
    for pid, prof in SCENARIO_PROFILES.items():
        rows = []
        for sc in prof["scenarios"]:
            base = base_value(sc["base"])
            rows.append({
                **sc,
                "base_value": round(base),
                "base_source": base_source(sc["base"]),
                "buyers": round(base * sc["share"]),
            })
        # 场景之间人群有重叠（坐飞机的人也可能坐火车），加总必须打折。
        # 只有一个场景时不存在重叠，系数必须是 1，否则等于凭空缩水。
        raw_total = sum(r["buyers"] for r in rows)
        overlap = 0.72 if len(rows) > 1 else 1.0
        out[pid] = {
            "label": prof["label"],
            "scenarios": rows,
            "raw_total": round(raw_total),
            "dedup_factor": overlap,
            "addressable": round(raw_total * overlap),
        }
    return out


def main() -> None:
    refresh = "--refresh" in sys.argv
    diag = "--diag" in sys.argv
    only_print = "--print" in sys.argv
    if refresh or diag or (not only_print and not OUT.exists()):
        data = build(diag=diag, force=refresh)
        OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n已写入 {OUT}")
    else:
        data = json.loads(OUT.read_text(encoding="utf-8"))

    print(f"\nCensus 数据来源: {data.get('census_source')}")
    print("\n=== Census 实测 ===")
    for k, v in (data.get("census") or {}).items():
        print(f"  {k:34} {v:>15,.0f}" if isinstance(v, (int, float)) else f"  {k:34} {v}")

    print("\n=== 行业统计 ===")
    for k, v in (data.get("industry") or {}).items():
        print(f"  {v['label']:44} {v['value']:>15,.0f}  （{v['source']}）")

    print("\n=== 场景测算 ===")
    for pid, p in compute(data).items():
        print(f"\n【{p['label']}】可触达 ≈ {p['addressable']:,} 人"
              f"（场景加总 {p['raw_total']:,} × 去重 {p['dedup_factor']}）")
        for s in p["scenarios"]:
            name = s.get("audience") or s.get("occasion") or s.get("label") or "?"
            print(f"  {name:30} 基数 {s['base_value']:>13,} × {s['share']*100:>4.1f}%"
                  f" = {s['buyers']:>11,}  [{s['base_source']}]")


if __name__ == "__main__":
    main()
