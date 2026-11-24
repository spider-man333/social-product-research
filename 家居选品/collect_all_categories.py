"""按一级类目批量采集卖家精灵市场列表，写入 data/raw_all_category.csv。

每个一级类目单独抓，逐页追加；已抓过的类目会跳过重抓（除非 --refresh）。
类目清单来自 data/root_categories.json。

用法：
    python collect_all_categories.py                 # 抓所有还没有数据的类目
    python collect_all_categories.py --refresh       # 全部重抓（覆盖）
    python collect_all_categories.py --only 1055398  # 只抓指定类目
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from main import DEFAULT_METRICS, collect, load_json  # noqa: E402

CONFIG = ROOT / "config.json"
ROOTS = ROOT / "data" / "root_categories.json"
OUTPUT = ROOT / "data" / "raw_all_category.csv"
PARTS = ROOT / "data" / "raw_parts"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="覆盖已抓过的类目")
    parser.add_argument("--only", default=None, help="只抓这些类目 ID（逗号分隔）")
    args = parser.parse_args()

    roots = json.loads(ROOTS.read_text(encoding="utf-8"))["items"]
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        roots = [item for item in roots if item["id"] in wanted]

    PARTS.mkdir(parents=True, exist_ok=True)
    columns = [
        "category_id", "category_name", "market_id", "market_path", "market_locale_path",
        "market_name", *DEFAULT_METRICS.keys(), "source_page", "collected_at",
    ]

    # 每个类目的市场总数，用来判断是否抓完（缺这个文件时退化为「有文件就跳过」）
    totals_file = ROOT / "data" / "root_category_totals.json"
    expected = {}
    if totals_file.exists():
        for item in json.loads(totals_file.read_text(encoding="utf-8")):
            if item.get("total"):
                expected[str(item["id"])] = int(item["total"])

    done = 0
    for index, item in enumerate(roots, 1):
        part = PARTS / f"raw_{item['id']}.csv"
        have = sum(1 for _ in part.open(encoding="utf-8-sig")) - 1 if part.exists() else 0
        want = expected.get(item["id"])
        complete = have > 0 and (want is None or have >= want)
        if complete and not args.refresh:
            print(f"[{index}/{len(roots)}] 跳过 {item['name']}（已完成 {have}{'/' + str(want) if want else ''} 行）", flush=True)
            done += 1
            continue
        resume = have > 0 and not args.refresh
        print(f"[{index}/{len(roots)}] 抓取 {item['name']} [{item['id']}]"
              f"{f'（续抓，已有 {have}/{want} 行）' if resume else ''} …", flush=True)
        try:
            rows = 0
            # 接口偶发超时：同一类目重试几次，续抓会自动从断点页继续
            for attempt in range(4):
                try:
                    result = collect(
                        str(CONFIG), str(part), max_pages=0, category_id=item["id"],
                        categories_file=str(ROOT / "data" / "categories.json"),
                        overwrite=(attempt == 0 and args.refresh),
                    )
                    rows = sum(1 for _ in part.open(encoding="utf-8-sig")) - 1
                    break
                except Exception as exc:  # noqa: BLE001
                    have = sum(1 for _ in part.open(encoding="utf-8-sig")) - 1 if part.exists() else 0
                    print(f"    第 {attempt + 1} 次中断：{exc}（已有 {have} 行）", flush=True)
                    if attempt == 3:
                        raise
                    import time as _t
                    _t.sleep(8 + attempt * 7)
            print(f"    完成 {rows} 条", flush=True)
            done += 1
        except Exception as exc:  # noqa: BLE001
            print(f"    失败：{exc}", flush=True)
            continue

    # 合并成一个文件，供 process 一次性算全部分区
    total = 0
    missing = []
    with OUTPUT.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out, fieldnames=columns)
        writer.writeheader()
        for item in roots:
            part = PARTS / f"raw_{item['id']}.csv"
            if not part.exists():
                missing.append(item["name"])
                continue
            seen = set()
            with part.open(newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    # 中断重跑可能留下半页重复，按 market_id 去重
                    key = row.get("market_id") or ""
                    if key and key in seen:
                        continue
                    seen.add(key)
                    writer.writerow({key2: row.get(key2, "") for key2 in columns})
                    total += 1
    print(f"\n合并完成：{total} 个市场 → {OUTPUT}")
    if missing:
        print(f"未采集的类目：{', '.join(missing)}")


if __name__ == "__main__":
    main()
