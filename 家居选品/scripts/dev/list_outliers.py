"""列出全部超界市场及中文名、异常字段，供前端页面核对。"""

import csv
from pathlib import Path

rows = list(csv.DictReader(open(Path(__file__).resolve().parents[2] / "data" / "raw_markets_1055398.csv", encoding="utf-8-sig")))
for r in rows:
    issues = []
    for col in ("concentration", "brand_concentration", "seller_concentration", "return_rate"):
        value = r.get(col)
        if value and float(value) > 100:
            issues.append(f"{col}={value}")
    if issues:
        locale = r.get("market_locale_path") or ""
        locale_name = locale.split(" / ")[-1] if locale else ""
        print(f"{r['market_name']}（{locale_name}）| 商品数 {r['product_count']} | 月销量 {r['monthly_sales']} | {'; '.join(issues)}")
