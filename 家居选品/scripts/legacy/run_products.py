"""一体化商品采集：同一浏览器上下文内完成登录等待、端点探测、全部市场抓取。

用法：python run_products.py
登录成功后自动在多个候选端点中探测商品列表接口，命中后改写 config.json 并抓取全部指定市场。
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import collect_products, load_json, process_products  # noqa: E402
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "data" / "browser-profile"
CSV_PATH = ROOT / "data" / "products_1055398.csv"
DB_PATH = ROOT / "data" / "markets.db"
CONFIG_PATH = ROOT / "config.json"
BASE = "https://www.sellersprite.com"
PAGE_URL = "https://www.sellersprite.com/v2/market-research"
CANDIDATE_PATHS = [
    "/v3/api/product-research/list",
    "/v3/api/market-summary/list",
    "/v3/api/custom-department/products",
]
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
TIMEOUT_SECONDS = 1800
PROBE_JS = """async ([url, body, headers]) => {
    try {
        const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
        const text = await r.text();
        try { return {status: r.status, parsed: JSON.parse(text)}; } catch (e) { return {status: r.status, parsed: null}; }
    } catch (e) { return {error: String(e)}; }
}"""
MARKET_IDS = [
    "1055398:3206324011:19149190011:3737681:9425951011",
    "1055398:13679381:3256921011",
    "1055398:3206324011:267554011:510196",
    "1055398:1063278:14087351:16183932011:14087371",
]


def is_valid(parsed: object) -> bool:
    return (
        isinstance(parsed, dict)
        and parsed.get("code") == "OK"
        and isinstance(parsed.get("data"), dict)
        and bool(parsed["data"].get("items"))
    )


def main() -> None:
    config = load_json(CONFIG_PATH)
    probe_body = {**FULL_BODY, "page": 1, "size": 3, "nodeIdPaths": [MARKET_IDS[0]], "nodeIdPath": MARKET_IDS[0]}
    csv_path = CSV_PATH
    if csv_path.exists():
        csv_path.unlink()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome", headless=False, no_viewport=True)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(PAGE_URL, wait_until="domcontentloaded")
            except Exception as exc:
                print(f"页面打开异常（可忽略）：{exc}", flush=True)
            print("已在自动化 Chrome 打开『选市场』页，请在窗口中登录；成功后自动开始采集（最长等待 30 分钟）…", flush=True)

            def endpoint_fetch(path: str, body: dict) -> dict:
                try:
                    return page.evaluate(PROBE_JS, [BASE + path, body, HEADERS]) or {}
                except Exception:
                    return {}

            deadline = time.time() + TIMEOUT_SECONDS
            winning = None
            poll = 0
            last_diag = ""
            while time.time() < deadline and not winning:
                poll += 1
                diag_parts = []
                for path in CANDIDATE_PATHS:
                    result = endpoint_fetch(path, probe_body)
                    if is_valid(result.get("parsed")):
                        winning = path
                        break
                    parsed = (result.get("parsed") or {}) if isinstance(result, dict) else {}
                    code = str(parsed.get("code") or "非JSON")
                    items = 0
                    if isinstance(parsed.get("data"), dict):
                        items = len(parsed["data"].get("items") or [])
                    diag_parts.append(f"{path.rsplit('/', 1)[-1]}={code}:{items}个")
                if winning:
                    break
                diag = " | ".join(diag_parts)
                if diag != last_diag or poll % 4 == 1:
                    print(f"[轮询 {poll}] 等待登录中… {diag}", flush=True)
                    last_diag = diag
                time.sleep(3)
            if not winning:
                print("等待登录超时。", flush=True)
                sys.exit(2)

            print(f"登录确认，商品列表端点 = {BASE + winning}，开始逐市场采集…", winning, flush=True)
            cookies = context.cookies("https://www.sellersprite.com")
            (ROOT / "data" / "browser-cookies.json").write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")
            config.setdefault("products", {})["request"]["url"] = BASE + winning
            CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

            def api_fetch(url: str, body: dict) -> dict:
                r = context.request.post(url, data=json.dumps(body), timeout=45000, headers=HEADERS)
                return json.loads(r.text())

            total_written = 0
            for index, market_id in enumerate(MARKET_IDS, 1):
                print(f"[{index}/{len(MARKET_IDS)}] 采集市场 {market_id} …", flush=True)
                written = collect_products(
                    CONFIG_PATH,
                    {"id": market_id, "name": market_id, "locale_path": ""},
                    csv_path,
                    0,
                    fetcher=api_fetch,
                )
                total_written += written
        finally:
            try:
                context.close()
            except Exception:
                pass
    process_products(str(DB_PATH), csv_path)
    print(f"全部完成：{len(MARKET_IDS)} 个市场，共 {total_written} 个商品。", flush=True)


if __name__ == "__main__":
    main()
