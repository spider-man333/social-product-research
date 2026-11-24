"""空调防尘罩品类评论归因：跨 ASIN 汇总痛点、爽点、品牌对照。"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(r"D:\家居选品")
sys.path.insert(0, str(ROOT))

import deepdive as dd  # noqa: E402

SRC = ROOT / "data" / "ss_reviews"
BRANDS = {
    "B0B4D192HV": "ULTCOVER",
    "B09DNSCG1Z": "Mrrihand",
    "B07QKSV72H": "MODERN WAVE",
    "B0CFZRC1NS": "TOHONFOO",
    "B07HMDTPWP": "COSFLY",
}

all_reviews = []
per_brand = defaultdict(list)
for asin, brand in BRANDS.items():
    p = SRC / f"{asin}.json"
    if not p.exists():
        print(f"跳过 {asin}（无数据）")
        continue
    d = json.loads(p.read_text(encoding="utf-8"))
    for r in d.get("reviews") or []:
        r["asin"] = asin
        r["brand"] = brand
        all_reviews.append(r)
        per_brand[brand].append(r)

print(f"总评论: {len(all_reviews)} 条，来自 {len(per_brand)} 个品牌\n")

# 差异分析
an = dd.analyze_reviews(all_reviews, brand_of={a: b for a, b in BRANDS.items()})

print("=" * 70)
print("一、整体星级与差评率")
print("=" * 70)
dist = an.get("star_dist") or {}
total = an.get("total", 0)
for k in [5, 4, 3, 2, 1]:
    v = dist.get(str(k), 0)
    print(f"  {k} 星: {v:>4} 条 ({v*100/max(total,1):>4.1f}%)")
neg = sum(dist.get(str(k), 0) for k in (1, 2, 3))
print(f"  差评（3 星及以下）: {neg} 条 / {neg*100/max(total,1):.1f}%")

print("\n" + "=" * 70)
print("二、差评痛点 TOP")
print("=" * 70)
for p in (an.get("pains") or [])[:10]:
    print(f"  {p['k']:22} {p['v']:>5.1f}%  ({p['n']} 条)")

print("\n" + "=" * 70)
print("三、好评驱动 TOP")
print("=" * 70)
for p in (an.get("positives") or [])[:8]:
    print(f"  {p['k']:22} {p['v']:>5.1f}%  ({p['n']} 条)")

print("\n" + "=" * 70)
print("四、品牌差评率对照")
print("=" * 70)
rows = []
for brand, revs in per_brand.items():
    n = len(revs)
    negs = [r for r in revs if (r.get("star") or 5) <= 3]
    rate = len(negs) * 100 / max(n, 1)
    stars = [r.get("star") or 0 for r in revs]
    avg = sum(stars) / max(len(stars), 1)
    rows.append((brand, n, len(negs), rate, avg))
rows.sort(key=lambda x: -x[3])
print(f"  {'品牌':16} {'样本':>6} {'差评数':>7} {'差评率':>8} {'均分':>7}")
for brand, n, negs, rate, avg in rows:
    flag = "  <<< 最高" if rate == rows[0][3] else ""
    print(f"  {brand:16} {n:>6} {negs:>7} {rate:>7.1f}% {avg:>7.2f}{flag}")

# 各品牌的痛点分布
print("\n" + "=" * 70)
print("五、各品牌痛点分布（占本品牌差评比例）")
print("=" * 70)
rules = dict(dd.PAIN_RULES)
top_pains = [p["k"] for p in (an.get("pains") or [])[:5]]
# 补上自适应词
for p in (an.get("pains") or [])[:5]:
    k = p["k"]
    if k.startswith("高频问题词："):
        import re
        rules[k] = rf"\b{re.escape(k.split('：',1)[1])}[a-z]*\b"

print(f"  {'品牌':14}" + "".join(f"{k[:12]:>14}" for k in top_pains))
for brand, n, negs, rate, avg in rows:
    negs_list = [r for r in per_brand[brand] if (r.get("star") or 5) <= 3]
    base = len(negs_list) or 1
    line = f"  {brand:14}"
    import re
    for k in top_pains:
        pat = rules.get(k, re.escape(k))
        hits = sum(1 for r in negs_list
                   if re.search(pat, f"{r.get('title','')} {r.get('content','')}".lower()))
        line += f"{hits*100/base:>13.1f}%"
    print(line)

print("\n" + "=" * 70)
print("六、近期差评样本（最近 15 条）")
print("=" * 70)
recent = sorted([r for r in all_reviews if (r.get("star") or 5) <= 3],
                key=lambda r: r.get("period") or "", reverse=True)[:15]
for r in recent:
    print(f"\n  [{r.get('brand')}|{r.get('period')}|{r.get('star')}星] {(r.get('title') or '')[:70]}")
    print(f"    {(r.get('content') or '')[:200]}")

# 存结果
out = {
    "asin_count": len(per_brand),
    "review_total": len(all_reviews),
    "star_dist": dist,
    "neg_rate": an.get("neg_rate"),
    "pains": an.get("pains"),
    "positives": an.get("positives"),
    "brand_compare": [
        {"brand": b, "n": n, "neg": negs, "rate": rate, "avg_star": round(avg, 2)}
        for b, n, negs, rate, avg in rows
    ],
}
(ROOT / "data" / "ac_cover_analysis.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"\n\n结果已存 data/ac_cover_analysis.json")
