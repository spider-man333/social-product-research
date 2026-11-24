"""提取 chunk-951b6dca 的全部接口路径与 init 上下文。"""

import re
from pathlib import Path

text = Path("data/frontend/chunk-951b6dca.61239e0863d9.js").read_text(encoding="utf-8")
endpoints = re.findall(r'[a-z]\+"(/[a-z0-9/_-]+)"', text)
print("页面用到的接口路径:")
for path in sorted(set(endpoints)):
    print(f"  {path}")

