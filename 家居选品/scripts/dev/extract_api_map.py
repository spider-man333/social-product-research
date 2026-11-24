"""提取 chunk-076311f1 模块 0aea 中全部函数名与端点对应关系。"""

import re
from pathlib import Path

text = Path("data/frontend/chunk-076311f1.58a7e67154a5.js").read_text(encoding="utf-8")
# 函数定义: function X(e){...Object(a["b"])(endpoint,{...})...}
pattern = re.compile(r'function ([A-Za-z$_][\w$]*)\(([^)]*)\)\{return Object\(a\["b"\]\)\(([^)]{0,120})')
count = 0
for m in pattern.finditer(text):
    name, args, endpoint_expr = m.group(1), m.group(2), m.group(3)
    if "method" in endpoint_expr or "responseType" in endpoint_expr:
        count += 1
        print(f"{name}({args[:40]}) -> {endpoint_expr[:90]}")
print("共", count)
