"""探测选产品的导出接口：POST export 创建导出任务，查看响应。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
NODE = "1055398:3206324011:19149190011:3737681:9425951011"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
POST_JS = """async ([url, body, headers]) => {
    const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
    return {status: r.status, text: await r.text()};
}"""


def main() -> None:
    body = {**FULL_BODY, "symbolFlag": False, "lowPrice": "N", "salesGrowthType": "30d",
            "nodeIdPaths": [NODE], "page": 1, "size": 60}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")
        for url in (BASE + "/v3/api/product-research/export",):
            result = page.evaluate(POST_JS, [url, body, HEADERS]) or {}
            text = result.get("text") or ""
            print("POST", url)
            print("status:", result.get("status"))
            print(text[:800])
            Path("data/export_probe.json").write_text(text[:20000], encoding="utf-8")


if __name__ == "__main__":
    main()
