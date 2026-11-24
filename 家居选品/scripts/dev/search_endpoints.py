"""全局搜索选产品列表端点字符串。"""

import re
from pathlib import Path

patterns = re.compile(r'["\'`]([^"\'`]*(?:product-list|productList|product_list|research/list|research/product)[^"\'`]*)["\'`]')
for f in Path("data/frontend").glob("*.js"):
    text = f.read_text(encoding="utf-8", errors="ignore")
    seen = set()
    for m in patterns.finditer(text):
        s = m.group(1)
        if "/" in s and len(s) < 90 and s not in seen:
            seen.add(s)
            print(f.name, "->", s)
