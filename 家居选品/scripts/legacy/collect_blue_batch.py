"""批量采集蓝海区未采集市场。

流程优化：
  1. 逐市场抓取，结果先落到临时 CSV（不反复重写主 CSV）
  2. 全部采完后再合并进主 CSV
  3. 最后统一调用一次 process_products 重建统计

支持断点续采：临时 CSV 中已有的 market_id 会跳过。
"""

from __future__ import annotations

import csv
import json
import random
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"D:\家居选品")
sys.path.insert(0, str(ROOT))

from main import PRODUCT_FIELDS, PRODUCT_METRICS  # noqa: E402

PRODUCTS_URL = "https://www.sellersprite.com/v3/api/product-research"
MAIN_CSV = ROOT / "data" / "products_1055398.csv"
TMP_CSV = ROOT / "data" / "blue_batch.csv"
TODO = ROOT / "data" / "blue_todo.json"
PROGRESS = ROOT / "data" / "blue_progress.json"
CONFIG = ROOT / "config.json"

PAGE_SIZE = 60
PAGE_THROTTLE = (2.2, 3.6)
MAX_PAGES = 40
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://www.sellersprite.com",
    "Referer": "https://www.sellersprite.com/v3/product-research",
    "X-Requested-With": "XMLHttpRequest",
}
BODY_TEMPLATE = {
    "market": "us", "symbolFlag": False, "monthName": "bsr_sales_nearly",
    "selectType": "2", "filterSub": False, "weightUnit": "g",
    "order": {"field": "amz_unit", "desc": True}, "productTags": [],
    "sellerTypes": [], "eligibility": [], "pkgDimensionTypeList": [],
    "sellerNationList": [], "lowPrice": "N", "salesGrowthType": "30d",
}
COLUMNS = ["market_id", "market_name", "market_locale_path",
           *PRODUCT_FIELDS.keys(), *PRODUCT_METRICS.keys(), "fetched_at"]
METRIC_SOURCE = {"review_count": "reviews", "monthly_sales": "totalUnits",
                 "revenue": "totalAmount", "bsr_rank": "bsrRank"}


def load_cookie() -> str:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        return (cfg.get("request", {}).get("headers", {}) or {}).get("Cookie", "") or ""
    except Exception:
        return ""


def post(url: str, body: dict) -> dict:
    headers = dict(HEADERS)
    cookie = load_cookie()
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise RuntimeError(f"非 JSON（可能登录过期）：{text[:100]}")


def collect_one(mid: str, name: str) -> tuple[list[dict], str]:
    rows: list[dict] = []
    seen: set[str] = set()
    fetched_at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    total = None
    for page in range(1, MAX_PAGES + 1):
        body = {**BODY_TEMPLATE, "page": page, "size": PAGE_SIZE, "marketId": 1,
                "nodeIdPaths": [mid], "nodeIdPath": mid}
        payload = post(PRODUCTS_URL, body)
        data = payload.get("data") or {}
        if not isinstance(data, dict):
            raise RuntimeError(f"接口异常：{str(data)[:80]}")
        items = data.get("items") or []
        if total is None:
            total = data.get("total")
        if not items:
            break
        for item in items:
            asin = item.get("asin")
            if not asin or asin in seen:
                continue
            seen.add(asin)
            row = {"market_id": mid,
                   "market_name": (item.get("nodeLabelName") or "").strip() or name,
                   "market_locale_path": (item.get("nodeLabelLocale") or "").strip(),
                   "fetched_at": fetched_at}
            for key, source in PRODUCT_FIELDS.items():
                row[key] = item.get(source)
            for metric in PRODUCT_METRICS:
                row[metric] = item.get(METRIC_SOURCE.get(metric, metric))
            rows.append(row)
        if total is not None and len(rows) >= int(total):
            break
        time.sleep(random.uniform(*PAGE_THROTTLE))
    return rows, str(total or "")


def main() -> None:
    todo = json.loads(TODO.read_text(encoding="utf-8"))

    # 断点续采：读已有临时 CSV
    finished: set[str] = set()
    existing: list[dict] = []
    if TMP_CSV.exists():
        with TMP_CSV.open(newline="", encoding="utf-8-sig") as fh:
            existing = list(csv.DictReader(fh))
        finished = {r.get("market_id") for r in existing}
        print(f"续采：临时文件已有 {len(finished)} 个市场 / {len(existing)} 条", flush=True)

    pending = [m for m in todo if m["mid"] not in finished]
    print(f"待采 {len(pending)} 个市场，总计 {len(todo)} 个", flush=True)

    ok = fail = 0
    t_start = time.time()
    with TMP_CSV.open("a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        if not existing:
            writer.writeheader()

        for idx, m in enumerate(pending, 1):
            name, mid = m["name"], m["mid"]
            elapsed = time.time() - t_start
            eta = (elapsed / idx) * (len(pending) - idx) / 60 if idx > 1 else 0
            print(f"[{idx}/{len(pending)}] {name[:30]:32} 剩 {eta:.0f} 分钟", flush=True)
            try:
                rows, total = collect_one(mid, name)
                if not rows:
                    print(f"    ✗ 无数据", flush=True)
                    fail += 1
                    continue
                for row in rows:
                    writer.writerow({k: row.get(k) for k in COLUMNS})
                fh.flush()
                print(f"    ✓ {len(rows)} 条 / 服务端 {total}", flush=True)
                ok += 1
                PROGRESS.write_text(json.dumps(
                    {"done": ok + len(finished), "total": len(todo), "last": name,
                     "at": time.strftime("%H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                print(f"    ✗ {str(exc)[:90]}", flush=True)
                fail += 1
                if "登录" in str(exc) or "JSON" in str(exc):
                    print("    >>> 疑似登录失效，停止。请重新登录后重跑本脚本续采。", flush=True)
                    break
            time.sleep(random.uniform(1.5, 3.0))

    print(f"\n采集结束：成功 {ok}，失败 {fail}", flush=True)
    print(f"总耗时 {(time.time()-t_start)/60:.1f} 分钟", flush=True)


if __name__ == "__main__":
    main()
