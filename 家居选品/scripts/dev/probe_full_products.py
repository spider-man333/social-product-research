"""实测：report 接口 t 扫频 + 选产品页 XHR 捕获。"""

import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

BASE = "https://www.sellersprite.com"
NODE = "1055398:13679381:3256921011"
GET_JS = "async (url) => { const r = await fetch(url, {credentials: 'include', headers: {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'}}); return {status: r.status, text: await r.text()}; }"
OUT = Path("data/products_endpoint_probe.json")


def api_get(page, url):
    result = page.evaluate(GET_JS, url) or {}
    try:
        return json.loads(result.get("text") or "")
    except json.JSONDecodeError:
        return {"code": "NOT_JSON", "status": result.get("status")}


def main():
    findings = {}
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")

        print("== report t 扫频 ==", flush=True)
        for t in (100, 500, 1000, 3000):
            url = (BASE + "/v2/market-research/report/1/" + quote(NODE)
                   + "?reportType=PRODUCT&t=" + str(t) + "&nrn=6&sortType=total_units&m=210001")
            payload = api_get(page, url)
            data = payload.get("data")
            count = len(data) if isinstance(data, list) else 0
            print(f"t={t}: items={count}", flush=True)
            findings["t" + str(t)] = count
            if count:
                findings["fields"] = sorted(data[0].keys())

        print("== 选产品页 XHR 捕获 ==", flush=True)
        xhrs = []

        def on_request(request):
            try:
                if request.method in ("POST", "GET") and ("list" in request.url or "research" in request.url or "product" in request.url):
                    if "sellersprite.com" in request.url and ".js" not in request.url:
                        xhrs.append({"url": request.url, "method": request.method, "body": (request.post_data or "")[:500]})
            except Exception:
                pass

        page.on("request", on_request)
        node_json = json.dumps([NODE], separators=(",", ":"))
        pr_url = (BASE + "/v3/product-research?market=us&nodeIdPaths="
                  + quote(node_json) + "&monthName=bsr_sales_nearly")
        page.goto(pr_url, wait_until="domcontentloaded")
        page.wait_for_timeout(15000)
        findings["page_url"] = page.url
        findings["xhrs"] = xhrs
        print("落地页:", page.url[:120], flush=True)
        for x in xhrs[:15]:
            print("  [" + x["method"] + "] " + x["url"][:110], flush=True)
            if x["body"]:
                print("      body:", x["body"][:200], flush=True)
    OUT.write_text(json.dumps(findings, ensure_ascii=False, indent=2)[:200000], encoding="utf-8")
    print("已存:", OUT, flush=True)


if __name__ == "__main__":
    main()
