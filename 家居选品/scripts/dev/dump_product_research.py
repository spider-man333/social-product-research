"""Dump /v3/api/product-research 的真实商品字段。"""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://www.sellersprite.com"
URL = BASE + "/v3/api/product-research"
MARKET_ID = "1055398:13679381:3256921011"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
PROBE_JS = """async ([url, body, headers]) => {
    const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
    return {status: r.status, text: await r.text()};
}"""
BODY = {
    "market": "us", "page": 1, "size": 3, "symbolFlag": False, "monthName": "bsr_sales_nearly",
    "selectType": "2", "filterSub": False, "weightUnit": "g",
    "order": {"field": "amz_unit", "desc": True}, "productTags": [],
    "nodeIdPaths": [MARKET_ID], "sellerTypes": [], "eligibility": [],
    "pkgDimensionTypeList": [], "sellerNationList": [],
    "lowPrice": "N", "salesGrowthType": "30d",
}


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")
        result = page.evaluate(PROBE_JS, [URL, BODY, HEADERS])
    text = (result or {}).get("text") or ""
    payload = json.loads(text)
    out = Path(__file__).resolve().parents[2] / "data" / "product_research_dump.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    data = payload.get("data") or {}
    print("code:", payload.get("code"), "| total:", data.get("total") if isinstance(data, dict) else "?")
    items = data.get("items") or [] if isinstance(data, dict) else []
    if items:
        print("首条字段:", ", ".join(sorted(items[0].keys())))
        first_path = Path(__file__).resolve().parents[2] / "data" / "product_first_item.json"
        first_path.write_text(json.dumps(items[0], ensure_ascii=False, indent=2), encoding="utf-8")
        print("首条完整样例已存:", first_path)
    print("完整响应已存:", out)


if __name__ == "__main__":
    main()
