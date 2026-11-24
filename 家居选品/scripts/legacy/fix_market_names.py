"""修正商品区的市场全名：从 market-summary/list 取 nodeLabelName/nodeLabelLocale。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from make_config import BODY as FULL_BODY  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "https://www.sellersprite.com"
LIST_URL = BASE + "/v3/api/market-summary/list"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}
MARKET_IDS = [
    "1055398:3206324011:19149190011:3737681:9425951011",
    "1055398:13679381:3256921011",
    "1055398:3206324011:267554011:510196",
    "1055398:1063278:14087351:16183932011:14087371",
]


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.new_page())
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v2/market-research", wait_until="domcontentloaded")
        names = {}
        for mid in MARKET_IDS:
            body = {**FULL_BODY, "page": 1, "size": 1, "nodeIdPaths": [mid], "nodeIdPath": mid}
            result = page.evaluate(
                """async ([url, body, headers]) => {
                    const r = await fetch(url, {method: 'POST', credentials: 'include', headers, body: JSON.stringify(body)});
                    return {status: r.status, text: await r.text()};
                }""",
                [LIST_URL, body, HEADERS],
            ) or {}
            try:
                payload = json.loads(result.get("text") or "")
            except json.JSONDecodeError:
                payload = {}
            data = payload.get("data") or {}
            items = data.get("items") or [] if isinstance(data, dict) else []
            if items:
                names[mid] = {
                    "name": items[0].get("nodeLabelName") or "",
                    "locale": items[0].get("nodeLabelLocale") or "",
                    "path": items[0].get("nodeLabelPath") or "",
                    "locale_path": items[0].get("nodeLabelPathLocale") or "",
                }
                print(f"{mid}: {names[mid]['name']} | {names[mid]['locale']}")
            else:
                print(f"{mid}: 未取到（code={payload.get('code')}）", flush=True)
    out = Path("data/market_full_names.json")
    out.write_text(json.dumps(names, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已存:", out)


if __name__ == "__main__":
    main()
