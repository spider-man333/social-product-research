"""查找选市场跳转到选产品的 URL 构造。"""

import re
from pathlib import Path

text = Path("data/frontend/chunk-951b6dca.61239e0863d9.js").read_text(encoding="utf-8")
for m in re.finditer(r'.{160}product-research\?.{0,260}', text):
    print((m.group(0)).replace("\n", " "))
    print("===")

