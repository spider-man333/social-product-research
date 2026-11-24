"""采集单个细分市场的全部商品，追加到现有 CSV 并重建统计。

用法：
    python collect_market.py "1055398:1063252:1199122:3732121"

不依赖 CDP 浏览器，直接走游客态 HTTP 接口（product-research 公开可访问）。
已有 CSV 中同一 market_id 的旧数据会被替换，其它市场保持不变。
"""

from __future__ import annotations

import csv
import json
import random
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from main import PRODUCT_FIELDS, PRODUCT_METRICS, process_products  # noqa: E402

CSV_PATH = ROOT / "data" / "products_1055398.csv"
DB_PATH = ROOT / "data" / "markets.db"
PRODUCTS_URL = "https://www.sellersprite.com/v3/api/product-research"
MARKET_LIST_URL = "https://www.sellersprite.com/v3/api/market-summary/list"
PAGE_SIZE = 60
PAGE_THROTTLE = (2.0, 3.5)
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


def _load_cookie() -> str:
    """从 config.json 读登录 Cookie；没有就退回游客态。"""
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return (cfg.get("request", {}).get("headers", {}) or {}).get("Cookie", "") or ""
    except Exception:  # noqa: BLE001
        return ""
BODY_TEMPLATE = {
    "market": "us", "symbolFlag": False, "monthName": "bsr_sales_nearly",
    "selectType": "2", "filterSub": False, "weightUnit": "g",
    "order": {"field": "amz_unit", "desc": True}, "productTags": [],
    "sellerTypes": [], "eligibility": [], "pkgDimensionTypeList": [],
    "sellerNationList": [], "lowPrice": "N", "salesGrowthType": "30d",
}
COLUMNS = ["market_id", "market_name", "market_locale_path", *PRODUCT_FIELDS.keys(), *PRODUCT_METRICS.keys(), "fetched_at"]
METRIC_SOURCE = {"review_count": "reviews", "monthly_sales": "totalUnits", "revenue": "totalAmount", "bsr_rank": "bsrRank"}


def post(url: str, body: dict) -> dict:
    headers = dict(HEADERS)
    cookie = _load_cookie()
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise RuntimeError(f"非 JSON 响应（可能未登录）：{text[:120]}")


def fetch_market_name(market_id: str) -> tuple[str, str]:
    try:
        payload = post(MARKET_LIST_URL, {**BODY_TEMPLATE, "page": 1, "size": 1,
                                         "nodeIdPaths": [market_id], "nodeIdPath": market_id})
        data = payload.get("data") or {}
        items = data.get("items") or []
        if items:
            return (items[0].get("nodeLabelName") or "").strip(), (items[0].get("nodeLabelLocale") or "").strip()
    except Exception as exc:  # noqa: BLE001
        print(f"  市场名称获取失败（不影响采集）：{exc}", flush=True)
    return "", ""


def collect(market_id: str) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    name, locale = fetch_market_name(market_id)
    fetched_at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    total = None

    for page in range(1, MAX_PAGES + 1):
        body = {**BODY_TEMPLATE, "page": page, "size": PAGE_SIZE,
                "marketId": 1, "nodeIdPaths": [market_id], "nodeIdPath": market_id}
        payload = post(PRODUCTS_URL, body)
        data = payload.get("data") or {}
        items = data.get("items") or []
        # 服务端在游客态会把每页压到 20 条，实际页大小以返回为准
        page_size = int(data.get("size") or 0) or len(items) or PAGE_SIZE
        if total is None:
            total = data.get("total")
            print(f"  市场共 {total} 个商品（服务端标注，每页 {page_size} 条）", flush=True)
        if not items:
            print(f"  第 {page} 页为空，结束", flush=True)
            break

        new = 0
        for item in items:
            asin = item.get("asin")
            if not asin or asin in seen:
                continue
            seen.add(asin)
            if not name:
                name = (item.get("nodeLabelName") or "").strip()
            if not locale:
                locale = (item.get("nodeLabelLocale") or "").strip()
            row = {"market_id": market_id,
                   "market_name": (item.get("nodeLabelName") or "").strip() or name or market_id,
                   "market_locale_path": (item.get("nodeLabelLocale") or "").strip() or locale,
                   "fetched_at": fetched_at}
            for key, source in PRODUCT_FIELDS.items():
                row[key] = item.get(source)
            for metric in PRODUCT_METRICS:
                row[metric] = item.get(METRIC_SOURCE.get(metric, metric))
            rows.append(row)
            new += 1
        print(f"  第 {page} 页 → {len(items)} 条 / 新增 {new}（累计 {len(rows)}）", flush=True)

        if total is not None and len(rows) >= int(total):
            break
        # 只有真正拿到空页才停；页大小小于请求值不代表到底
        if new == 0 and page > 1:
            print("  连续无新增，结束", flush=True)
            break
        time.sleep(random.uniform(*PAGE_THROTTLE))
    return rows


def main() -> None:
    if len(sys.argv) < 2:
        print('用法：python collect_market.py "1055398:1063252:1199122:3732121"')
        sys.exit(1)
    market_id = sys.argv[1].strip()

    print(f"开始采集市场 {market_id}")
    new_rows = collect(market_id)
    if not new_rows:
        print("未采集到任何数据，已中止（不会改动现有 CSV）")
        sys.exit(2)

    # 读取现有 CSV，剔除同市场的旧数据后追加新数据
    existing: list[dict] = []
    headers = COLUMNS
    if CSV_PATH.exists():
        with CSV_PATH.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            headers = reader.fieldnames or COLUMNS
            existing = [r for r in reader if r.get("market_id") != market_id]
    kept = len(existing)

    with CSV_PATH.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in existing:
            writer.writerow({k: row.get(k) for k in headers})
        for row in new_rows:
            writer.writerow({k: row.get(k) for k in headers})

    print(f"CSV 已更新：保留其它市场 {kept} 条 + 新增 {len(new_rows)} 条")
    process_products(str(DB_PATH), str(CSV_PATH))


if __name__ == "__main__":
    main()
