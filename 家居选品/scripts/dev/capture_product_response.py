"""捕获 reportType=PRODUCT 的响应体（商品列表 JSON）。"""

import json
import time
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

BASE = "https://www.sellersprite.com"
MARKET_ID = "1055398:13679381:3256921011"
DETAIL_URL = f"{BASE}/v2/market-research/1/{quote(MARKET_ID)}?topN=10&newReleaseNum=6&sampleCount=100"
OUT = Path(__file__).resolve().parents[2] / "data" / "product_report_dump.json"


def main() -> None:
    saved = {"body": None}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(f"{BASE}/v2/market-research", wait_until="domcontentloaded")

        def on_response(response):
            try:
                if "reportType=PRODUCT" in response.url and saved["body"] is None:
                    saved["body"] = {"url": response.url, "body": response.text()}
            except Exception:
                pass

        page.on("response", on_response)
        page.reload(wait_until="load")
        page.wait_for_timeout(15000)
    body = saved["body"]
    if not body:
        print("未捕获到 PRODUCT 响应")
        return
    payload = json.loads(body["body"])
    data = payload.get("data") or {}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2)[:400000], encoding="utf-8")
    print("code:", payload.get("code"), "| data 顶层键:", ", ".join(list(data.keys())[:20]) if isinstance(data, dict) else type(data).__name__)
    items = None
    if isinstance(data, dict):
        for key in ("products", "items", "list", "records", "rows"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if items is None and isinstance(data.get("list"), list):
            items = data["list"]
    if items:
        print("商品条数:", len(items))
        print("首条字段:", ", ".join(sorted(items[0].keys())))
        first_path = Path(__file__).resolve().parents[2] / "data" / "product_first_item.json"
        first_path.write_text(json.dumps(items[0], ensure_ascii=False, indent=2), encoding="utf-8")
        print("首条样例已存:", first_path)
    print("完整响应已存:", OUT)


if __name__ == "__main__":
    main()
