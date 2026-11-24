"""诊断：四个市场的接口 total、深翻页行为（第 33-37 页）与已抓数量对比。"""

import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
NODES = [
    "1055398:3206324011:19149190011:3737681:9425951011",
    "1055398:13679381:3256921011",
    "1055398:3206324011:267554011:510196",
    "1055398:1063278:14087351:16183932011:14087371",
]
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
FETCH_JS = """async ([url, body, headers]) => {
    const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
    return {status: r.status, text: await r.text()};
}"""


def main() -> None:
    captured_counts = Counter()
    csv_path = Path("data/products_1055398.csv")
    if csv_path.exists():
        with open(csv_path, encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                captured_counts[row["market_id"]] += 1
    body_base = {**FULL_BODY, "symbolFlag": False, "lowPrice": "N", "salesGrowthType": "30d"}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")

        def post(body):
            result = page.evaluate(FETCH_JS, [BASE + "/v3/api/product-research", body, HEADERS]) or {}
            try:
                return json.loads(result.get("text") or "")
            except json.JSONDecodeError:
                return {"code": "NOT_JSON"}

        for node in NODES:
            probe = post({**body_base, "page": 1, "size": 60, "nodeIdPaths": [node]})
            data = probe.get("data") or {}
            api_total = data.get("total")
            got = captured_counts.get(node, 0)
            print(f"\n市场 …{node.split(':')[-1]}: 接口total={api_total} 已抓={got} 差={int(api_total or 0) - got}", flush=True)
            for page_num in (33, 34, 35, 36, 37):
                body = {**body_base, "page": page_num, "size": 60, "nodeIdPaths": [node]}
                payload = post(body)
                data = payload.get("data") or {}
                items = data.get("items") or []
                first_asin = items[0].get("asin") if items else "-"
                print(f"  第 {page_num} 页: items={len(items)} code={payload.get('code')} 首ASIN={first_asin}", flush=True)
                time.sleep(1.5)


if __name__ == "__main__":
    main()
