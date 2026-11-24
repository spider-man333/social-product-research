"""核查超界值：定位出现超界值的市场及其样本规模。"""

import csv
from pathlib import Path

rows = list(csv.DictReader(open(Path(__file__).resolve().parents[2] / "data" / "raw_markets_1055398.csv", encoding="utf-8-sig")))
outliers = []
for r in rows:
    issues = []
    for col in ("concentration", "brand_concentration", "seller_concentration", "return_rate"):
        value = r.get(col)
        if value and float(value) > 100:
            issues.append(f"{col}={value}")
    if issues:
        outliers.append((r["market_name"], r["product_count"], r["monthly_sales"], "; ".join(issues)))

print(f"超界市场数: {len(outliers)} / {len(rows)}")
for name, products, sales, issues in outliers[:15]:
    print(f"  {name} | 商品数 {products} | 月销量 {sales} | {issues}")
print()
small = sum(1 for _, p, _, _ in outliers if p and float(p) <= 50)
print(f"其中商品数 ≤ 50 的: {small} 个")
