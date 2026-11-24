"""探测商品列表接口：验证端点、请求体形状与响应字段（无头模式，复用已登录 profile）。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import load_json  # noqa: E402
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "data" / "browser-profile"
RESULT = ROOT / "data" / "probe_products_result.json"

MARKET_ID = sys.argv[1] if len(sys.argv) > 1 else "1055398:13679381:3256921011"


def main() -> None:
    config = load_json(ROOT / "config.json")
    pcfg = config.get("products") or {}
    url = (pcfg.get("request") or {}).get("url")
    market_param = pcfg.get("market_param", "nodeIdPaths")
    market_param_single = pcfg.get("market_param_single", "nodeIdPath")
    bodies = [
        {**FULL_BODY, "page": 1, "size": 3,
         market_param: [MARKET_ID], market_param_single: MARKET_ID},
        {"page": 1, "size": 3, market_param: [MARKET_ID], market_param_single: MARKET_ID},
    ]
    urls = [
        "https://www.sellersprite.com/v3/api/custom-department/products",
        "https://www.sellersprite.com/v3/api/market-analysis/products",
        "https://www.sellersprite.com/v2/market-research/products",
        "https://www.sellersprite.com/v3/api/market-summary/products",
    ]
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome", headless=True)
        try:
            attempts = []
            for url in urls:
                for index, body in enumerate(bodies):
                    r = context.request.post(url, data=json.dumps(body), timeout=30000,
                                             headers={"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"})
                    text = r.text()
                    try:
                        payload = json.loads(text)
                    except json.JSONDecodeError:
                        payload = {"code": "NOT_JSON", "raw": text[:200]}
                    attempts.append({"url": url, "body": body, "payload": payload})
                    data = payload.get("data") if isinstance(payload, dict) else None
                    if isinstance(data, dict) and (data.get("items") or data.get("list") or data.get("records")):
                        break
                data = attempts[-1]["payload"].get("data") if isinstance(attempts[-1]["payload"], dict) else None
                if isinstance(data, dict) and (data.get("items") or data.get("list") or data.get("records")):
                    break
        finally:
            context.close()
    RESULT.write_text(json.dumps({"attempts": attempts}, ensure_ascii=False, indent=2), encoding="utf-8")
    for index, attempt in enumerate(attempts):
        payload = attempt["payload"]
        code = payload.get("code") if isinstance(payload, dict) else "NOT_JSON"
        message = payload.get("message") if isinstance(payload, dict) else ""
        print(f"尝试 {index} {attempt['url'].split('/api/')[-1]} body#{list(attempt['body'].keys())[:2]}: code={code} message={str(message)[:60]}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict) and (data.get("items") or data.get("list") or data.get("records")):
            items = data.get("items") or data.get("list") or []
            print("✓ 命中! total=", data.get("total"), " 首条字段:", ", ".join(sorted(items[0].keys())))
            RESULT.write_text(json.dumps({"winning_index": index, "url": attempt["url"], "body": attempt["body"], "payload": payload}, ensure_ascii=False, indent=2), encoding="utf-8")
            return
    print("全部候选均未命中商品数据，详见", RESULT)
    sys.exit(2)


if __name__ == "__main__":
    main()
