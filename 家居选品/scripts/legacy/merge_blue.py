"""把批量采集的临时 CSV 合并进主 CSV，并重建统计入库。"""

import csv
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(r"D:\家居选品")
sys.path.insert(0, str(ROOT))

from main import process_products  # noqa: E402

MAIN = ROOT / "data" / "products_1055398.csv"
TMP = ROOT / "data" / "blue_batch.csv"
DB = ROOT / "data" / "markets.db"

# 读临时数据
with TMP.open(newline="", encoding="utf-8-sig") as fh:
    tmp_rows = list(csv.DictReader(fh))
new_markets = {r["market_id"] for r in tmp_rows}
print(f"临时文件: {len(tmp_rows):,} 条 / {len(new_markets)} 个市场")

# 读主 CSV，剔除与新市场重复的部分
with MAIN.open(newline="", encoding="utf-8-sig") as fh:
    reader = csv.DictReader(fh)
    headers = reader.fieldnames
    main_rows = [r for r in reader if r.get("market_id") not in new_markets]
print(f"主 CSV 保留: {len(main_rows):,} 条")

# 写回
with MAIN.open("w", newline="", encoding="utf-8-sig") as fh:
    writer = csv.DictWriter(fh, fieldnames=headers)
    writer.writeheader()
    for row in main_rows:
        writer.writerow({k: row.get(k) for k in headers})
    for row in tmp_rows:
        writer.writerow({k: row.get(k) for k in headers})
print(f"合并后总计: {len(main_rows) + len(tmp_rows):,} 条")

# 重建统计
print("\n正在重建统计…", flush=True)
process_products(str(DB), str(MAIN))
