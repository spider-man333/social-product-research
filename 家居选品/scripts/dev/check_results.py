"""检查重新打标后的区域分布、标签分布与样例。"""

import json
import sqlite3

conn = sqlite3.connect("data/markets.db")
print("区域:", conn.execute("SELECT region_label, COUNT(*) FROM market_classifications GROUP BY region_label ORDER BY 2 DESC").fetchall())
print("子类型:", conn.execute("SELECT segment, COUNT(*) FROM market_classifications GROUP BY segment ORDER BY 2 DESC").fetchall())
summary = json.loads(conn.execute("SELECT summary_json FROM classification_summary WHERE id=1").fetchone()[0])
print("否决:", summary["veto_count"])
print("标签:", summary["tag_counts"])
print("缺失指标:", summary["missing_classification_metrics"])
print()
print("=== 极品蓝海 / 存量蓝海 样例 ===")
for name, seg, price, newc, ratio in conn.execute(
    "SELECT m.market_name, c.segment, json_extract(m.values_json,'$.avg_price'),"
    " json_extract(m.values_json,'$.new_product_count'), json_extract(m.values_json,'$.new_product_ratio')"
    " FROM markets m JOIN market_classifications c ON c.market_id=m.id"
    " WHERE c.segment IN ('极品蓝海','存量蓝海') LIMIT 6"
):
    print(f"  {name} | {seg} | 均价 {price} | 新品数 {newc} | 新品占比 {ratio}")
print("=== 高单价利基样例 ===")
for name, price in conn.execute(
    "SELECT m.market_name, json_extract(m.values_json,'$.avg_price') FROM markets m"
    " JOIN market_classifications c ON c.market_id=m.id WHERE c.segment='高单价利基' LIMIT 4"
):
    print(f"  {name} | 均价 {price}")
conn.close()
