"""冷却后重测深翻页：区分限流与硬上限。"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
NODE = "1055398:3206324011:19149190011:3737681:9425951011"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
FETCH_JS = """async ([url, body, headers]) => {
    const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
    return {status: r.status, text: await r.text()};
}"""


def main() -> None:
    print("冷却 120 秒…", flush=True)
    time.sleep(120)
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
            except Exception:
                return {"code": "NOT_JSON"}

        import json as json_mod
        probe = post({**body_base, "page": 1, "size": 60, "nodeIdPaths": [NODE]})
        data = probe.get("data") or {}
        print("第 1 页: total =", data.get("total") if isinstance(data, dict) else None, flush=True)
        for page_num in (33, 34, 35, 36):
            body = {**body_base, "page": page_num, "size": 60, "nodeIdPaths": [NODE]}
            payload = post(body)
            data = payload.get("data") or {}
            items = data.get("items") or [] if isinstance(data, dict) else []
            print(f"第 {page_num} 页: items={len(items)} code={payload.get('code')}", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main()
