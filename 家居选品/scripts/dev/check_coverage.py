"""对比采集到的市场集合与类目树节点集合，找出缺失的细分市场。"""

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
tree = json.load(open(ROOT / "data" / "categories.json", encoding="utf-8"))["items"]
by_id = {i["id"]: i for i in tree}


def is_descendant_of(node_id: str, ancestor_id: str) -> bool:
    return node_id != ancestor_id and node_id.startswith(ancestor_id + ":")


home_root = "1055398"
tree_nodes = {i["id"]: i for i in tree if i["id"] == home_root or is_descendant_of(i["id"], home_root)}
tree_leaves = {
    i["id"]
    for i in tree_nodes.values()
    if not any(n != i["id"] and is_descendant_of(n, i["id"]) for n in tree_nodes)
}

rows = list(csv.DictReader(open(ROOT / "data" / "raw_markets_1055398.csv", encoding="utf-8-sig")))
collected = {r["market_id"]: r for r in rows if r["market_id"]}

missing_leaves = tree_leaves - set(collected)
missing_all = set(tree_nodes) - set(collected)
extra = set(collected) - set(tree_nodes)

print(f"树节点(含根): {len(tree_nodes)} | 树叶子: {len(tree_leaves)} | 采集市场: {len(collected)}")
print(f"叶子中未被采集: {len(missing_leaves)}")
print(f"非叶子节点中被采集(平台把中间节点也当细分市场返回): {len(set(collected) & (set(tree_nodes) - tree_leaves))}")
print(f"采集中不属于当前树缓存的: {len(extra)}")
print()
print("未被采集的叶子样例（最多 15 个）:")
for node_id in sorted(missing_leaves)[:15]:
    info = tree_nodes[node_id]
    print(f"  {info['path']} | locale={info.get('locale_path', '')}")
