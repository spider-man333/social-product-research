"""修正已采集 CSV 中 gross_margin 的量级：接口返回的已是百分数，此前被误乘 100。"""

import csv
from pathlib import Path

path = Path(__file__).resolve().parents[2] / "data" / "raw_markets_1055398.csv"
with path.open(newline="", encoding="utf-8-sig") as handle:
    reader = csv.DictReader(handle)
    columns = reader.fieldnames
    rows = list(reader)
fixed = 0
for row in rows:
    value = row.get("gross_margin")
    if value:
        row["gross_margin"] = round(float(value) / 100, 4)
        fixed += 1
with path.open("w", newline="", encoding="utf-8-sig") as handle:
    writer = csv.DictWriter(handle, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
print(f"已修正 {fixed} 行 gross_margin（÷100），共 {len(rows)} 行")
