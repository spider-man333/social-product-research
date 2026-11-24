"""从截断的 dump 中提取第一条完整商品记录。"""

import json
from pathlib import Path

text = Path("data/product_research_dump.json").read_text(encoding="utf-8")
i = text.find('"items"')
j = text.find("{", i)
first, _ = json.JSONDecoder().raw_decode(text[j:])
out = Path("data/first_item.json")
out.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
print("字段数:", len(first))
for key in ("asin", "title", "brand", "price", "rating", "reviews", "totalUnits", "totalAmount", "totalRevenue", "lqs", "bsrRank", "fba", "publishDate", "availableDate", "sellers", "variations", "sellerName", "sellerType"):
    print(f"  {key} = {str(first.get(key))[:60]}")
