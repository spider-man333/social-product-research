"""Dump /market-summary/list 的真实响应结构，用于修正字段映射。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
URL = BASE + "/v3/api/market-summary/list"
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
    body = {**FULL_BODY, "page": 1, "size": 10, "nodeIdPaths": [MARKET_ID], "nodeIdPath": MARKET_ID}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(PAGE_URL.replace(BASE, "") if False else "https://www.sellersprite.com/v2/market-research")
        result = page.evaluate(PROBE_JS, [URL, body, HEADERS])
    parsed = (result or {}).get("parsed") or {}
    data = parsed.get("data") if isinstance(parsed, dict) else None
    out = Path(__file__).resolve().parents[2] / "data" / "list_response_dump.json"
    out.write_text(json.dumps(parsed if isinstance(parsed, dict) else parsed, ensure_ascii=False, indent=2)[:200000], encoding="utf-8")
    print("code:", parsed.get("code") if isinstance(parsed, dict) else "非JSON")
    if isinstance(data, dict):
        items = data.get("items") or data.get("list") or []
        print("total:", data.get("total"), "| items:", len(items))
        if items:
            first = items[0]
            print("首条字段:", ", ".join(sorted(first.keys())))
            Path(__file__).resolve().parents[2].joinpath("data").joinpath("first_item.json").write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
    print("完整响应已存:", out)


if __name__ == "__main__":
    main()
