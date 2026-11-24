"""卖家精灵评论抓取：用浏览器会话调用，绕开 cookie 过期问题。

目标：空调防尘罩（Accessories 市场）+ TOP 竞品家族代表的评论。
"""

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"D:\家居选品")
PROFILE = ROOT / "data" / "login-profile"
OUT = ROOT / "data" / "ss_reviews"
OUT.mkdir(exist_ok=True)
BASE = "https://www.sellersprite.com"

FETCH_JS = """async ([url, method, body]) => {
    const opt = {method, credentials: 'include',
                 headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'}};
    if (body) opt.body = JSON.stringify(body);
    try {
        const r = await fetch(url, opt);
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch(e) { parsed = {code:'NON_JSON', raw:text.slice(0,150)}; }
        return {status: r.status, parsed};
    } catch(e) { return {status: 0, parsed: {code:'FETCH_ERR', raw:String(e)}}; }
}"""


def call(page, path, method="GET", body=None):
    return page.evaluate(FETCH_JS, [BASE + path, method, body]) or {}


def main() -> None:
    asins = sys.argv[1:] or ["B0B4D192HV"]
    asins = [a.strip().upper() for a in asins if a.strip()]

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True, locale="zh-CN",
            args=["--disable-blink-features=AutomationControlled", "--window-position=100,60"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        page.goto(BASE + "/v3/review-analysis", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        title = page.title()
        print(f"页面: {title[:60]}", flush=True)

        if "登录" in title:
            print("需要登录。请在窗口中登录卖家精灵（最长等 10 分钟）…", flush=True)
            deadline = time.time() + 600
            while time.time() < deadline:
                r = call(page, "/v3/api/review-analysis/label")
                parsed = r.get("parsed") or {}
                if parsed.get("code") == "OK":
                    print("登录成功", flush=True)
                    break
                time.sleep(5)
            else:
                print("等待登录超时", flush=True)
                ctx.close()
                return

        results = []
        for asin in asins:
            print(f"\n=== {asin} ===", flush=True)
            # 1. 评论列表
            path = f"/v3/api/review-analysis/list?keyword={asin}&market=US&pageSize=50&pageNum=1&label="
            r = call(page, path)
            parsed = r.get("parsed") or {}
            code = parsed.get("code")
            data = parsed.get("data")
            print(f"  评论列表: status={r.get('status')} code={code}", flush=True)
            n = 0
            if isinstance(data, dict):
                items = data.get("items") or data.get("records") or []
                n = len(items)
                print(f"    条数: {n}, keys: {list(data.keys())[:8]}", flush=True)
                if items:
                    print(f"    首条: {json.dumps(items[0], ensure_ascii=False)[:250]}", flush=True)
            elif isinstance(data, list):
                n = len(data)
                print(f"    列表 {n} 项", flush=True)
                if data:
                    print(f"    首项: {json.dumps(data[0], ensure_ascii=False)[:250]}", flush=True)

            (OUT / f"{asin}_list.json").write_text(
                json.dumps(parsed, ensure_ascii=False, indent=1), encoding="utf-8")

            # 2. 星级分布
            time.sleep(1.5)
            path2 = f"/v3/api/review/analysis/star/list?asin={asin}&market=US"
            r2 = call(page, path2)
            p2 = r2.get("parsed") or {}
            print(f"  星级分布: code={p2.get('code')}", flush=True)
            if p2.get("code") == "OK":
                print(f"    {json.dumps(p2.get('data'), ensure_ascii=False)[:250]}", flush=True)
            (OUT / f"{asin}_star.json").write_text(
                json.dumps(p2, ensure_ascii=False, indent=1), encoding="utf-8")

            results.append({"asin": asin, "list_code": code, "star_code": p2.get("code"), "count": n})
            time.sleep(2.5)

        print(f"\n=== 汇总 ===", flush=True)
        for r in results:
            print(f"  {r['asin']}: 列表={r['list_code']} 星级={r['star_code']} 条数={r['count']}", flush=True)
        print(f"\n结果目录: {OUT}", flush=True)
        page.wait_for_timeout(3000)
        ctx.close()


if __name__ == "__main__":
    main()
