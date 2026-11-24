"""在选产品页点击下一页，捕获深翻页请求参数。"""

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[2] / "data" / "pagination_capture.json"


def main() -> None:
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "product-research" in pg.url), None)
        if page is None:
            print("未找到选产品页标签——请先在专属 Chrome 里打开选产品页（26713 那个）")
            return
        print("页面:", page.url[:130], flush=True)

        def on_request(request):
            try:
                if request.method == "POST" and "product-research" in request.url:
                    captured.append({"url": request.url, "body": request.post_data})
                    print(f"[捕获] page 请求 body 前 220 字:", (request.post_data or "")[:220], flush=True)
            except Exception:
                pass

        page.on("request", on_request)
        for click in range(1, 4):
            try:
                page.locator(".btn-next").first.click(timeout=5000)
                print(f"第 {click} 次点击下一页 ✓", flush=True)
            except Exception as exc:
                print(f"第 {click} 次点击失败：{str(exc)[:80]}", flush=True)
            page.wait_for_timeout(8000)
    OUT.write_text(json.dumps({"count": len(captured), "captured": captured}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已存:", OUT, flush=True)


if __name__ == "__main__":
    main()
