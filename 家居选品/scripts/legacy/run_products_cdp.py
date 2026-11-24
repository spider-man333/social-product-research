"""CDP 模式商品采集：连接真实浏览器，分页抓取蓝海区 4 个细分市场的全部商品并统计入库。

前置：Chrome 已带 --remote-debugging-port=9222 --user-data-dir=D:\\家居选品\\data\\chrome-cdp-profile 启动并登录卖家精灵。
用法：python run_products_cdp.py
"""

import csv
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import PRODUCT_FIELDS, PRODUCT_METRICS, load_json, process_products  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CSV_PATH = ROOT / "data" / "products_1055398.csv"
DB_PATH = ROOT / "data" / "markets.db"
CONFIG_PATH = ROOT / "config.json"
BASE = "https://www.sellersprite.com"
CDP_ENDPOINT = "http://127.0.0.1:9222"
PRODUCTS_URL = BASE + "/v3/api/product-research"
MARKET_LIST_URL = BASE + "/v3/api/market-summary/list"
PAGE_SIZE = 60
PAGE_THROTTLE = (2.5, 4.0)
RETRY_WAITS = (20, 45, 90, 180)
MARKET_IDS = [
    "1055398:3206324011:19149190011:3737681:9425951011",
    "1055398:13679381:3256921011",
    "1055398:3206324011:267554011:510196",
    "1055398:1063278:14087351:16183932011:14087371",
]
BODY_TEMPLATE = {
    "market": "us", "symbolFlag": False, "monthName": "bsr_sales_nearly",
    "selectType": "2", "filterSub": False, "weightUnit": "g",
    "order": {"field": "amz_unit", "desc": True}, "productTags": [],
    "sellerTypes": [], "eligibility": [], "pkgDimensionTypeList": [],
    "sellerNationList": [], "lowPrice": "N", "salesGrowthType": "30d",
}
MARKET_CAP = 2000
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
FETCH_JS = """async ([url, body, headers]) => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 25000);
    try {
        const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body), signal: ctrl.signal});
        clearTimeout(timer);
        return {status: r.status, text: await r.text()};
    } catch (e) {
        clearTimeout(timer);
        return {status: 0, text: '', error: String(e)};
    }
}"""
COLUMNS = ["market_id", "market_name", "market_locale_path", *PRODUCT_FIELDS.keys(), *PRODUCT_METRICS.keys(), "fetched_at"]
METRIC_SOURCE = {"review_count": "reviews", "monthly_sales": "totalUnits", "revenue": "totalAmount", "bsr_rank": "bsrRank"}


def main() -> None:
    csv_path = CSV_PATH
    market_names: dict[str, dict[str, str]] = {}
    if csv_path.exists():
        csv_path.unlink()
    written_total = 0
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(CDP_ENDPOINT)
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")
        for pg in list(context.pages):
            if pg is not page and pg.url in ("about:blank", ""):
                try:
                    pg.close()
                except Exception:
                    pass
        print("已通过 CDP 连接浏览器（口径：不展示所有变体，排除子体商品）。", flush=True)

        def api_post(url: str, body: dict) -> dict:
            result = page.evaluate(FETCH_JS, [url, body, HEADERS]) or {}
            text = result.get("text") or ""
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                raise RuntimeError(f"接口返回非 JSON（status={result.get('status')}）：{text[:150]}")

        def collect_market(market_id: str) -> tuple[int, str, str]:
            market_written = 0
            seen_asins = set()
            page_num = 1
            total = None
            market_name = market_id
            market_locale = ""
            fetched_at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
            name_payload = api_post(MARKET_LIST_URL, {**BODY_TEMPLATE, "page": 1, "size": 1, "nodeIdPaths": [market_id], "nodeIdPath": market_id})
            name_data = name_payload.get("data") or {}
            name_items = name_data.get("items") or [] if isinstance(name_data, dict) else []
            if name_items:
                market_name = (name_items[0].get("nodeLabelName") or "").strip() or market_name
                market_locale = (name_items[0].get("nodeLabelLocale") or "").strip() or market_locale
                print(f"  市场名称：{market_name}（{market_locale}）", flush=True)
            while True:
                body = {**BODY_TEMPLATE, "page": page_num, "size": PAGE_SIZE, "nodeIdPaths": [market_id]}
                items = []
                for attempt, wait in enumerate((0,) + RETRY_WAITS):
                    payload = api_post(PRODUCTS_URL, body)
                    data = payload.get("data") or {}
                    items = data.get("items") or []
                    if total is None:
                        total = data.get("total")
                    if items:
                        break
                    print(f"  第 {page_num} 页第 {attempt + 1} 次为空，退避 {wait}s 后重试…", flush=True)
                    time.sleep(wait)
                if not items:
                    print(f"  第 {page_num} 页连续为空，判定已到本市场末尾。", flush=True)
                    break
                if page_num == 1:
                    market_name = (items[0].get("nodeLabelName") or "").strip() or market_name
                    market_locale = (items[0].get("nodeLabelLocale") or "").strip() or market_locale
                    print(f"  市场名称：{market_name}（{market_locale}）", flush=True)
                new_rows = 0
                for item in items:
                    asin = item.get("asin")
                    if asin and asin in seen_asins:
                        continue
                    if asin:
                        seen_asins.add(asin)
                    row = {
                        "market_id": market_id,
                        "market_name": (item.get("nodeLabelName") or "").strip() or market_name,
                        "market_locale_path": (item.get("nodeLabelLocale") or "").strip() or market_locale,
                        "fetched_at": fetched_at,
                    }
                    for key, source in PRODUCT_FIELDS.items():
                        row[key] = item.get(source)
                    for metric in PRODUCT_METRICS:
                        row[metric] = item.get(METRIC_SOURCE.get(metric, metric))
                    if row.get("price") and row.get("profit") is not None:
                        row["margin_pct"] = round(row["profit"] / row["price"] * 100, 2)
                    writer.writerow(row)
                    new_rows += 1
                market_written += new_rows
                print(f"  第 {page_num} 页 → {len(items)} 条/新增 {new_rows}（市场累计 {market_written}/约 {total}）", flush=True)
                if total is not None and market_written >= int(total):
                    break
                if market_written >= MARKET_CAP:
                    print(f"  已达单市场上限 {MARKET_CAP} 条，停止翻页。", flush=True)
                    break
                page_num += 1
                time.sleep(random.uniform(*PAGE_THROTTLE))
            return market_written, market_name, market_locale

        if csv_path.exists():
            csv_path.unlink()
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS)
            writer.writeheader()
            for index, market_id in enumerate(MARKET_IDS, 1):
                print(f"[{index}/{len(MARKET_IDS)}] 采集市场 {market_id} …", flush=True)
                written, market_name, market_locale = collect_market(market_id)
                written_total += written
                market_names[market_id] = {"name": market_name, "locale": market_locale}
    if written_total == 0:
        print("未抓到任何商品（可能未登录或会话失效）。", flush=True)
        sys.exit(2)
    process_products(str(DB_PATH), str(csv_path))
    print(f"全部完成：{len(MARKET_IDS)} 个市场，共 {written_total} 个商品，统计已入库。", flush=True)


if __name__ == "__main__":
    main()
