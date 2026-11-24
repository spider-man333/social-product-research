"""测试参数组合：寻找突破 2040 行上限的口径（selectType/filterSub/size）。"""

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
    body_base = {**FULL_BODY, "symbolFlag": False, "lowPrice": "N", "salesGrowthType": "30d"}
    combos = [
        {"label": "基线 selectType=2 filterSub=false size=60", "selectType": "2", "filterSub": False, "size": 60},
        {"label": "filterSub=true", "selectType": "2", "filterSub": True, "size": 60},
        {"label": "selectType=1", "selectType": "1", "filterSub": False, "size": 60},
        {"label": "selectType=1 filterSub=true", "selectType": "1", "filterSub": True, "size": 60},
        {"label": "size=100 基线", "selectType": "2", "filterSub": False, "size": 100},
        {"label": "size=10 基线", "selectType": "2", "filterSub": False, "size": 10},
    ]
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")

        def post(body):
            result = page.evaluate(FETCH_JS, [BASE + "/v3/api/product-research", body, HEADERS]) or {}
            import json as json_mod
            try:
                return json_mod.loads(result.get("text") or "")
            except Exception:
                return {"code": "NOT_JSON"}

        for combo in combos:
            body = {**body_base, "selectType": combo["selectType"], "filterSub": combo["filterSub"],
                    "page": 1, "size": combo["size"], "nodeIdPaths": [NODE]}
            payload = post(body)
            data = payload.get("data") or {}
            items = data.get("items") or []
            print(f"{combo['label']}: total={data.get('total')} items={len(items)} code={payload.get('code')}", flush=True)
            time.sleep(1)


if __name__ == "__main__":
    main()
