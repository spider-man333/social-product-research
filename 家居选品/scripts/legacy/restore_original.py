"""剔除后采集的市场，只保留原来的 4 个蓝海市场，并重建统计。"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import process_products  # noqa: E402

CSV_PATH = Path(__file__).resolve().parents[2] / "data" / "products_1055398.csv"
DB_PATH = Path(__file__).resolve().parents[2] / "data" / "markets.db"

KEEP = {
    "1055398:3206324011:19149190011:3737681:9425951011",
    "1055398:13679381:3256921011",
    "1055398:3206324011:267554011:510196",
    "1055398:1063278:14087351:16183932011:14087371",
}

with CSV_PATH.open(newline="", encoding="utf-8-sig") as handle:
    reader = csv.DictReader(handle)
    columns = reader.fieldnames
    rows = [row for row in reader if row.get("market_id") in KEEP]

by_market = {}
for row in rows:
    by_market[row["market_id"]] = by_market.get(row["market_id"], 0) + 1

with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as handle:
    writer = csv.DictWriter(handle, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)

print(f"已保留 {len(rows)} 条商品数据：")
for market_id, count in by_market.items():
    print(f"  {market_id}  {count} 条")

process_products(str(DB_PATH), str(CSV_PATH))
print("统计已重建完成。")
