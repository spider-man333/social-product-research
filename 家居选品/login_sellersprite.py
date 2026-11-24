"""触发卖家精灵登录并刷新 config.json 的 Cookie。

打开一个独立的 Chrome 窗口，在窗口里登录卖家精灵。脚本会持续探测商品接口，
直到**能正常翻页**（第 2 页返回数据）才认为登录生效 —— 这是完整采集的必要条件。

用法：
    python login_sellersprite.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "data" / "login-profile"
CONFIG = ROOT / "config.json"
BASE = "https://www.sellersprite.com"
PAGE_URL = f"{BASE}/v3/product-research"
PRODUCT_URL = f"{BASE}/v3/api/product-research"
TIMEOUT_SECONDS = 900

TEST_MARKET = "1055398:1063252:1199122:3732121"  # Travel Pillows
BODY = {
    "market": "us", "symbolFlag": False, "monthName": "bsr_sales_nearly",
    "selectType": "2", "filterSub": False, "weightUnit": "g",
    "order": {"field": "amz_unit", "desc": True}, "productTags": [],
    "sellerTypes": [], "eligibility": [], "pkgDimensionTypeList": [],
    "sellerNationList": [], "lowPrice": "N", "salesGrowthType": "30d",
    "marketId": 1, "nodeIdPaths": [TEST_MARKET], "nodeIdPath": TEST_MARKET,
}

FETCH_JS = """async ([url, body]) => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 20000);
    try {
        const r = await fetch(url, {
            method: 'POST', credentials: 'include', signal: ctrl.signal,
            headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
            body: JSON.stringify(body),
        });
        clearTimeout(timer);
        const text = await r.text();
        try { return {status: r.status, parsed: JSON.parse(text)}; }
        catch (e) { return {status: r.status, parsed: null, raw: text.slice(0, 120)}; }
    } catch (e) {
        clearTimeout(timer);
        return {status: 0, parsed: null, raw: String(e)};
    }
}"""


def probe(page, page_num: int) -> dict:
    body = {**BODY, "page": page_num, "size": 60}
    return page.evaluate(FETCH_JS, [PRODUCT_URL, body]) or {}


def is_logged_in(page) -> tuple[bool, str]:
    """只有第 1 页和第 2 页都能正常返回数据，才算可以完整采集。"""
    r1 = probe(page, 1)
    p1 = r1.get("parsed") or {}
    if p1.get("code") != "OK":
        return False, f"第1页未通过：{p1.get('code') or r1.get('raw', '')[:60]}"
    items1 = (p1.get("data") or {}).get("items") or []
    size1 = (p1.get("data") or {}).get("size")

    time.sleep(1.2)
    r2 = probe(page, 2)
    p2 = r2.get("parsed") or {}
    if p2.get("code") != "OK":
        return False, f"第1页{len(items1)}条(size={size1})，但第2页失败：{p2.get('code') or r2.get('raw', '')[:60]}"
    items2 = (p2.get("data") or {}).get("items") or []
    if not items2:
        return False, f"第1页{len(items1)}条，第2页空"
    asins1 = {i.get("asin") for i in items1}
    asins2 = {i.get("asin") for i in items2}
    if asins1 and asins1 == asins2:
        return False, f"第2页与第1页重复（size={size1}），说明未登录"
    return True, f"第1页{len(items1)}条 / 第2页{len(items2)}条，翻页正常"


def save_cookie(context) -> str:
    cookies = context.cookies(BASE)
    if not cookies:
        return ""
    parts = [f"{c['name']}={c['value']}" for c in cookies]
    cookie_header = "; ".join(parts)
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    config.setdefault("request", {}).setdefault("headers", {})["Cookie"] = cookie_header
    config.setdefault("products", {}).setdefault("request", {}).setdefault("headers", {})["Cookie"] = cookie_header
    CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return cookie_header


def main() -> None:
    PROFILE.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True,
            args=["--start-maximized", "--window-position=100,60",
                  "--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.bring_to_front()
        except Exception:
            pass

        print("正在打开卖家精灵…", flush=True)
        try:
            page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            print(f"页面加载异常（窗口仍可用）：{exc}", flush=True)

        print("=" * 58, flush=True)
        print("请在弹出的 Chrome 窗口里登录卖家精灵", flush=True)
        print(f"最长等待 {TIMEOUT_SECONDS // 60} 分钟，登录成功后会自动继续", flush=True)
        print("=" * 58, flush=True)

        deadline = time.time() + TIMEOUT_SECONDS
        tick = 0
        ok = False
        reason = ""
        while time.time() < deadline:
            tick += 1
            try:
                ok, reason = is_logged_in(page)
            except Exception as exc:
                ok, reason = False, f"探测异常：{str(exc)[:70]}"
            if ok:
                break
            if tick % 4 == 1:
                print(f"  [{tick:02d}] 等待登录… {reason}", flush=True)
            time.sleep(4)

        if not ok:
            print(f"等待超时，未取得可用于翻页的登录态：{reason}", flush=True)
            context.close()
            sys.exit(2)

        print(f"登录成功：{reason}", flush=True)
        time.sleep(1)
        cookie = save_cookie(context)
        print(f"已写入 config.json，Cookie 长度 {len(cookie)}", flush=True)
        context.close()
    print("完成。现在可以开始采集。", flush=True)


if __name__ == "__main__":
    main()
