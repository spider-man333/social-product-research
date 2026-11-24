"""探测 report/module-export：尝试直接下载商品列表文件。"""

import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
NODE = "1055398:3206324011:19149190011:3737681:9425951011"
HEADERS = {"Accept": "application/json, text/plain, */*", "X-Requested-With": "XMLHttpRequest"}


def main() -> None:
    url = (BASE + "/v3/api/market-summary/report/module-export?marketId=1&nodeIdPath="
           + quote(NODE) + "&reportType=PRODUCT&t=100&nrn=6&sortType=total_units&m=210001")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        response = context.request.get(url, timeout=60000, headers=HEADERS)
        body = response.body()
        content_type = response.headers.get("content-type", "")
        print("status:", response.status, "| content-type:", content_type, "| bytes:", len(body))
        out = Path("data/module_export_probe.bin")
        out.write_bytes(body)
        print("前 16 字节:", body[:16])
        print("已存:", out)


if __name__ == "__main__":
    main()
