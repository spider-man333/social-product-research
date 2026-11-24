"""Open a visible automation Chrome for sellersprite login, then capture session and a sample response.

流程：
1. 用独立 profile 打开可见 Chrome，进入卖家精灵“选市场”页；登录态保存在该 profile，重启脚本无需重登。
2. 使用者在窗口中自行登录（脚本不接触账号密码）。
3. 双通道探测 monthly-list 会话：页面内 fetch（带 axios 风格请求头）+ 共享 Cookie 的 API 请求。
4. 登录成功后保存真实响应样例与 Cookie，供生成采集配置使用。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_config import BODY as FULL_PRODUCT_BODY  # noqa: E402

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "data" / "browser-profile"
SAMPLE = ROOT / "data" / "sample_monthly_list.json"
COOKIES = ROOT / "data" / "browser-cookies.json"
BASE = "https://www.sellersprite.com"
PAGE_URL = f"{BASE}/v2/market-research"
LIST_URL = f"{BASE}/v3/api/market-summary/monthly-list"
BODY = {**FULL_PRODUCT_BODY, "page": 1, "size": 5}
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
TIMEOUT_SECONDS = 7200

PROBE_JS = """async ([url, body, headers]) => {
    try {
        const r = await fetch(url, {
            method: 'POST',
            credentials: 'include',
            headers,
            body: JSON.stringify(body),
        });
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch (e) {}
        return {url: location.href, status: r.status, parsed, raw: text.slice(0, 240)};
    } catch (e) { return {url: location.href, error: String(e)}; }
}"""


def is_valid(parsed: object) -> bool:
    """只有接口正常返回商品列表（code=OK 且带数据）才认为登录生效。"""
    return (
        isinstance(parsed, dict)
        and parsed.get("code") == "OK"
        and isinstance(parsed.get("data"), dict)
        and bool((parsed["data"].get("items") or parsed["data"].get("list")))
    )


def main() -> None:
    PROFILE.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True,
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(PAGE_URL, wait_until="domcontentloaded")
        except Exception as exc:
            print(f"页面打开异常（可忽略，窗口仍可用）：{exc}", flush=True)
        print(f"已在自动化 Chrome 中打开卖家精灵『选市场』页面。请在窗口中登录；最长等待 {TIMEOUT_SECONDS // 60} 分钟…", flush=True)

        def probe_page() -> dict:
            try:
                return page.evaluate(PROBE_JS, [LIST_URL, BODY, HEADERS])
            except Exception as exc:
                return {"url": "?", "error": f"evaluate: {exc}"}

        def probe_api() -> dict:
            try:
                r = context.request.post(LIST_URL, data=json.dumps(BODY), headers=HEADERS, timeout=20000)
                text = r.text()
                try:
                    return {"status": r.status, "parsed": json.loads(text), "raw": text[:240]}
                except json.JSONDecodeError:
                    return {"status": r.status, "parsed": None, "raw": text[:240]}
            except Exception as exc:
                return {"status": None, "parsed": None, "raw": f"api-request 异常: {exc}"}

        payload = None
        deadline = time.time() + TIMEOUT_SECONDS
        poll = 0
        while time.time() < deadline:
            poll += 1
            page_result = probe_page()
            api_result = probe_api() if poll % 3 == 1 else None
            for result in (page_result, api_result):
                if result and is_valid(result.get("parsed")):
                    payload = result["parsed"]
                    break
            if payload is not None:
                break
            if poll % 6 == 1:
                parsed_page = page_result.get("parsed")
                parsed_api = (api_result or {}).get("parsed")
                print(
                    f"[{poll:03d}] 页面 url={str(page_result.get('url'))[:80]} "
                    f"页面探测={json.dumps(parsed_page, ensure_ascii=False)[:120] if parsed_page else str(page_result.get('status')) + ' 非JSON: ' + str(page_result.get('raw'))[:80]} | "
                    f"API 探测={json.dumps(parsed_api, ensure_ascii=False)[:120] if parsed_api else str((api_result or {}).get('status')) + ' 非JSON: ' + str((api_result or {}).get('raw'))[:80]} | "
                    f"Cookie {len(context.cookies(BASE))} 条",
                    flush=True,
                )
            time.sleep(3)

        if payload is None:
            print("等待登录超时，未取得有效会话。", flush=True)
            context.close()
            sys.exit(2)
        SAMPLE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        cookies = context.cookies(BASE)
        COOKIES.write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")
        items = (payload.get("data") or {}).get("items") or []
        sample = items[0] if items else {}
        print(f"会话有效：响应 code={payload.get('code')}，样例 {len(items)} 条，Cookie {len(cookies)} 条，均已保存到 data/。", flush=True)
        print("响应字段：" + ", ".join(sorted(sample.keys())), flush=True)
        context.close()


if __name__ == "__main__":
    main()
