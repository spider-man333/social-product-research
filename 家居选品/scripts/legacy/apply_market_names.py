"""将接口取回的市场全名写入 product_markets。"""

import json
import sqlite3
from pathlib import Path

names = json.load(open(Path(__file__).resolve().parents[2] / "data" / "market_full_names.json", encoding="utf-8"))
conn = sqlite3.connect(Path(__file__).resolve().parents[2] / "data" / "markets.db")
for market_id, info in names.items():
    conn.execute(
        "UPDATE product_markets SET market_name = ?, market_locale_path = ? WHERE market_id = ?",
        (info["name"] or market_id, info["locale"], market_id),
    )
conn.commit()
rows = conn.execute("SELECT market_name, product_count FROM product_markets").fetchall()
conn.close()
print("商品区市场名称已更新：")
for name, count in rows:
    print(f"  {name} - {count} 个商品")
