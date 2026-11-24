"""监听专属 Chrome 的导出操作：捕获完整请求（3 分钟）。"""

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[2] / "data" / "export_flow_capture.json"


def main() -> None:
    captured = []
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]

        def on_request(request):
            try:
                url = request.url
                if "sellersprite.com" not in url:
                    return
                if any(k in url for k in ("export", "Export", "download", "task")):
                    captured.append({"url": url, "method": request.method, "body": request.post_data})
                    print(f"[捕获] [{request.method}] {url[:110]}", flush=True)
            except Exception:
                pass

        for pg in context.pages:
            pg.on("request", on_request)
        print("监听中… 请在专属 Chrome 里打开 空调配件 的市场详情页，切到商品列表并点击导出（180 秒）", flush=True)
        time.sleep(180)
    OUT.write_text(json.dumps({"count": len(captured), "captured": captured}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成，共捕获 {len(captured)} 个请求 →", OUT, flush=True)


if __name__ == "__main__":
    main()
