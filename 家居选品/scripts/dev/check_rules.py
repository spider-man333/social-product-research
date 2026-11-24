"""验证互斥表述的规则表与落位结果。"""

import json
import urllib.request

data = json.loads(urllib.request.urlopen("http://127.0.0.1:8501/api/analysis", timeout=10).read())
print("规则数:", len(data["rules"]), "| 待研判:", data["summary"]["unclassified_count"])
for rule in data["rules"]:
    if "之外" in rule["formula"] or "未命中" in rule["formula"]:
        print(f"  {rule['segment']}: {rule['formula']}")
counts = data["summary"]["segment_counts"]
print()
for zone, names in {
    "蓝海区": ["极品蓝海", "稳健蓝海", "存量蓝海", "潜力蓝海"],
    "利基区": ["优质利基", "高单价利基", "伪需求利基", "大众利基"],
    "红海区": ["绞肉机红海", "高价红海", "虚假繁荣红海", "门槛红海", "高需红海"],
    "死海区": ["绝对死海", "枯竭死海", "低需求市场"],
}.items():
    total = sum(counts.get(n, 0) for n in names)
    detail = " · ".join(f"{n} {counts.get(n, 0)}" for n in names)
    print(f"{zone} 合计 {total}: {detail}")
print("合计:", sum(counts.values()))
