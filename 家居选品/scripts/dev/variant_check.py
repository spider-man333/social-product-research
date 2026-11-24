"""验证 filterSub 取值：检查父 ASIN 分组判断是否包含变体。"""

import json
import sys
import time
from collections import Counter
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
    body_base = {**FULL_BODY, "lowPrice": "N", "salesGrowthType": "30d", "nodeIdPaths": [NODE]}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")

        def post(body):
            result = page.evaluate(FETCH_JS, [BASE + "/v3/api/product-research", body, HEADERS]) or {}
            try:
                import json as json_mod
                return json_mod.loads(result.get("text") or "")
            except Exception:
                return {"code": "NOT_JSON"}

        for filter_sub in (False, True):
            payload = post({**body_base, "filterSub": filter_sub, "page": 1, "size": 60})
            data = payload.get("data") or {}
            items = data.get("items") or []
            parents = [it.get("parent") for it in items]
            dup_parents = sum(1 for parent, count in Counter(parents).items() if parent and count > 1)
            multi = sum(count - 1 for parent, count in Counter(parents).items() if parent and count > 1)
            print(f"filterSub={filter_sub}: items={len(items)} total={data.get('total')} 多子体父ASIN组={dup_parents} 多余子体行={multi}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()
