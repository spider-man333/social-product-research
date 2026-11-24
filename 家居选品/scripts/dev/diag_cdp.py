"""CDP 诊断：列出标签页并直接测试各候选商品端点。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
CANDIDATE_PATHS = [
    "/v3/api/product-research/list",
    "/v3/api/market-summary/list",
    "/v3/api/custom-department/products",
    "/v3/api/market-summary/products",
]
MARKET_ID = "1055398:13679381:3256921011"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
PROBE_JS = """async ([url, body, headers]) => {
    try {
        const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
        const text = await r.text();
        try { return {status: r.status, parsed: JSON.parse(text)}; } catch (e) { return {status: r.status, parsed: null}; }
    } catch (e) { return {error: String(e)}; }
}"""


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        print("contexts:", len(browser.contexts))
        context = browser.contexts[0]
        print("标签页:")
        for pg in context.pages:
            print("  -", pg.url[:100])
        sellersprite_pages = [pg for pg in context.pages if "sellersprite" in pg.url]
        if not sellersprite_pages:
            print("没有 sellersprite 标签页")
            return
        page = sellersprite_pages[0]
        print("探测页:", page.url[:100])
        probe_body = {**FULL_BODY, "page": 1, "size": 3, "nodeIdPaths": [MARKET_ID], "nodeIdPath": MARKET_ID}
        for path in CANDIDATE_PATHS:
            result = page.evaluate(PROBE_JS, [BASE + path, probe_body, HEADERS]) or {}
            parsed = result.get("parsed")
            if isinstance(parsed, dict):
                data = parsed.get("data")
                items = len(data.get("items") or []) if isinstance(data, dict) else 0
                print(f"  {path}: code={parsed.get('code')} message={str(parsed.get('message'))[:40]} items={items}")
            else:
                print(f"  {path}: status={result.get('status')} 非JSON")


if __name__ == "__main__":
    main()
