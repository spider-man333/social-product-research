"""删除 load() 中的散点图渲染块（从 lr fetch 到 sbox 写入）。"""

import re
from pathlib import Path

path = Path("D:/家居选品/dashboard.html")
text = path.read_text(encoding="utf-8")
# 删除散点渲染块：从 const lr=await fetch 到 if(sbox)sbox.innerHTML=svg;（含两端的行首空白）
pattern = re.compile(r"\n {10}const lr=await fetch\(`/api/products/list.*?\n {10}if\(sbox\)sbox\.innerHTML=svg;", re.S)
new_text, n = pattern.subn("", text)
path.write_text(new_text, encoding="utf-8")
print("删除块数:", n)
