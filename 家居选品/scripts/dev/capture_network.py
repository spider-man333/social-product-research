"""CDP 网络监听：捕获选产品列表的完整 POST 请求体（不截断），并清理空白标签页。"""

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://www.sellersprite.com"
DETAIL_URL = f"{BASE}/v2/market-research/1/1055398%3A13679381%3A3256921011?topN=10&newReleaseNum=6&sampleCount=100"
OUT = Path(__file__).resolve().parents[2] / "data" / "network_capture.json"


def main() -> None:
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        for pg in list(context.pages):
            if pg.url in ("about:blank", ""):
                try:
                    pg.close()
                except Exception:
                    pass
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(f"{BASE}/v2/market-research", wait_until="domcontentloaded")

        def on_request(request):
            try:
                if request.method == "POST" and "product-research" in request.url:
                    captured.append({"url": request.url, "body": request.post_data})
            except Exception:
                pass

        page.on("request", on_request)
        try:
            page.reload(wait_until="load")
        except Exception as exc:
            print("reload 超时（忽略）:", str(exc)[:80], flush=True)
        page.wait_for_timeout(15000)
    OUT.write_text(json.dumps({"count": len(captured), "captured": captured}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"捕获 {len(captured)} 个 product-research POST 请求 →", OUT)
    for item in captured:
        print("URL:", item["url"])
        print("完整请求体:")
        print(item["body"])
        print("===")
