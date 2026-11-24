"""第 4/5 步：人群基数测算与地域需求分层。

输入：data/region_profile.json（52 州人口/收入/住房数据）
输出：data/region_tiers.json（按产品类型计算的可触达市场规模 + 州分层）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"D:\家居选品")
SRC = ROOT / "data" / "region_profile.json"
OUT = ROOT / "data" / "region_tiers.json"

# 全美基准（来自公开统计，用于交叉校验）
US_TOTALS = {
    "households": 131_000_000,        # 约 1.31 亿户
    "ac_ownership": 0.88,             # 有空调的家庭占比
    "central_ac_share": 0.65,         # 其中有中央空调的比例
    "window_ac_share": 0.25,          # 窗机比例
}

# 产品类型 → 需要的州级筛选条件
PRODUCT_PROFILES = {
    "ac_cover_outdoor": {
        "label": "空调外机防尘罩",
        "climate": ["hot", "mixed", "dry"],   # 需要中央空调的地区
        "requires_single_family": True,       # 外机需要独立房屋
        "ac_type": "central",
        "price_band": "mid",
    },
    "window_ac_cover": {
        "label": "窗机防尘套",
        "climate": ["cold", "mixed", "marine"],  # 东北部窗机为主
        "requires_single_family": False,
        "ac_type": "window",
        "price_band": "low",
    },
    "weighted_blanket": {
        "label": "加重毛毯",
        "climate": ["cold", "mixed"],
        "requires_single_family": False,
        "ac_type": None,
        "price_band": "mid",
    },
    "kitchen_storage": {
        "label": "厨房收纳",
        "climate": [],                        # 气候无关
        "requires_single_family": False,
        "ac_type": None,
        "price_band": "low",
    },
    "home_decor": {
        "label": "家居装饰",
        "climate": [],
        "requires_single_family": False,
        "ac_type": None,
        "price_band": "high",                 # 高收入州为主
    },
}


def tier_by_metric(states: list[dict], key: str, reverse: bool = True) -> list[dict]:
    """按某个指标把州分成三档。"""
    valid = [s for s in states if s.get(key) is not None]
    if not valid:
        return states
    values = sorted(s[key] for s in valid)
    n = len(values)
    p33 = values[int(n * 0.33)]
    p67 = values[int(n * 0.67)]
    for s in states:
        v = s.get(key)
        if v is None:
            s[f"{key}_tier"] = "unknown"
        elif v >= p67:
            s[f"{key}_tier"] = "high"
        elif v >= p33:
            s[f"{key}_tier"] = "mid"
        else:
            s[f"{key}_tier"] = "low"
    return states


def main() -> None:
    if not SRC.exists():
        print(f"缺少 {SRC}，先运行 region_data.py")
        sys.exit(1)

    states = json.loads(SRC.read_text(encoding="utf-8"))
    print(f"载入 {len(states)} 个州\n")

    # 补算派生指标
    for s in states:
        h = s.get("housing") or {}
        st = s.get("structure") or {}
        s["owner_rate"] = h.get("owner_rate")
        s["single_rate"] = st.get("single_rate")
        # 估算家庭数：人口 / 2.55（美国平均户规模）
        s["households_est"] = round(s["population"] / 2.55) if s.get("population") else None
        # 估算独栋房家庭数
        if s.get("households_est") and s.get("single_rate"):
            s["single_family_households"] = round(s["households_est"] * s["single_rate"] / 100)

    tier_by_metric(states, "median_household_income")
    tier_by_metric(states, "single_rate")
    tier_by_metric(states, "owner_rate")

    print("=" * 76)
    print("第 5 步 · 宏观人群基数测算")
    print("=" * 76)

    total_hh = sum(s["households_est"] for s in states if s.get("households_est"))
    total_sf = sum(s["single_family_households"] for s in states if s.get("single_family_households"))
    print(f"\n全美家庭总数（估算）: {total_hh:,.0f}")
    print(f"其中独栋房家庭      : {total_sf:,.0f} ({total_sf*100/total_hh:.1f}%)")

    print(f"\n【空调罩类产品的五层漏斗】")
    lay1 = total_hh
    lay2 = lay1 * US_TOTALS["ac_ownership"]
    lay3 = lay2 * US_TOTALS["central_ac_share"]
    lay4 = lay3 * (total_sf / total_hh)          # 独栋占比
    print(f"  第 1 层 全美家庭          : {lay1:>12,.0f}")
    print(f"  第 2 层 有空调（88%）     : {lay2:>12,.0f}")
    print(f"  第 3 层 中央空调（65%）   : {lay3:>12,.0f}")
    print(f"  第 4 层 独栋房            : {lay4:>12,.0f}")
    print(f"\n  结论：可触达市场 ≈ {lay4/1e8:.2f} 亿户，不是「{lay1/1e8:.2f} 亿户」也不是「{lay2/1e8:.2f} 亿户有空调的」")

    print("\n" + "=" * 76)
    print("第 4 步 · 地域需求分层")
    print("=" * 76)

    results = {}
    for key, prof in PRODUCT_PROFILES.items():
        pool = []
        for s in states:
            if prof["climate"] and s.get("climate") not in prof["climate"]:
                continue
            if prof["requires_single_family"] and (s.get("single_rate") or 0) < 50:
                continue
            pool.append(s)

        # 按人口排序，人口多说明潜在用户基数大
        pool.sort(key=lambda x: -(x.get("households_est") or 0))
        top = pool[:10]

        results[key] = {
            "label": prof["label"],
            "eligible_states": len(pool),
            "eligible_households": sum(s.get("households_est") or 0 for s in pool),
            "top_states": [
                {
                    "state": s["state"],
                    "households_est": s.get("households_est"),
                    "median_income": s.get("median_household_income"),
                    "income_tier": s.get("median_household_income_tier"),
                    "single_rate": s.get("single_rate"),
                    "owner_rate": s.get("owner_rate"),
                    "climate": s.get("climate"),
                }
                for s in top
            ],
        }

        print(f"\n【{prof['label']}】符合条件 {len(pool)} 个州，"
              f"合计 {results[key]['eligible_households']/1e6:.1f} 百万户")
        if top:
            print(f"  {'州':22} {'家庭数':>10} {'中位收入':>10} {'独栋率':>7} {'自有率':>7}")
            for s in top[:6]:
                inc = s.get("median_household_income")
                print(f"  {s['state'][:20]:22} {s.get('households_est') or 0:>10,} "
                      f"{('$'+format(int(inc),',')) if inc else '—':>10} "
                      f"{str(s.get('single_rate','—'))+'%':>7} "
                      f"{str(s.get('owner_rate','—'))+'%':>7}")

    # 输出完整州清单
    OUT.write_text(json.dumps({
        "us_totals": US_TOTALS,
        "funnel": {
            "households": round(lay1),
            "with_ac": round(lay2),
            "central_ac": round(lay3),
            "single_family": round(lay4),
        },
        "products": results,
        "states": states,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n\n写入 {OUT}")
    print(f"包含 {len(states)} 个州的完整数据 + {len(results)} 种产品的地域分层")


if __name__ == "__main__":
    main()
