"""用完整前端风格请求体验证 monthly-list 会话与字段（无头模式，复用已登录 profile）。"""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "data" / "browser-profile"
RESULT = ROOT / "data" / "probe_body_result.json"
LIST_URL = "https://www.sellersprite.com/v3/api/market-summary/monthly-list"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"}

BODY = {
    "marketId": 1,
    "page": 1,
    "size": 5,
    "monthName": "bsr_sales_nearly",
    "selectType": "2",
    "filterSub": False,
    "weightUnit": "g",
    "subCategoryCode": "",
    "subCategoryDesc": "",
    "order": {"field": "total_sales", "desc": True},
    "sampleCount": 100,
    "sampleNum": "",
    "op": "",
    "topn": 10,
    "newReleaseNum": 6,
    "symbolFlag": "",
    "video": "",
    "productTags": [],
    "nodeIdPaths": ["1055398"],
    "nodeIdPath": "1055398",
    "sellerTypes": [],
    "eligibility": [],
    "pkgDimensionTypeList": [],
    "sellerNationList": [],
    "minAvgSales": "", "maxAvgSales": "", "minAvgRevenue": "", "maxAvgRevenue": "",
    "minAvgBsr": "", "maxAvgBsr": "", "minAvgPrice": "", "maxAvgPrice": "",
    "minAvgWeight": "", "maxAvgWeight": "", "minAvgVolume": "", "maxAvgVolume": "",
    "minHeadListingAvgBsr": "", "maxHeadListingAvgBsr": "",
    "minHeadListingAvgSales": "", "maxHeadListingAvgSales": "",
}


def main() -> None:
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(PROFILE), channel="chrome", headless=True)
        try:
            r = context.request.post(LIST_URL, data=json.dumps(BODY), headers=HEADERS, timeout=30000)
            text = r.text()
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = {"raw": text[:300]}
        finally:
            context.close()
    RESULT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    data = payload.get("data") or {}
    items = data.get("items") or []
    print("code:", payload.get("code"), "| message:", payload.get("message"))
    print("total:", data.get("total"))
    if items:
        item = items[0]
        print("第一条:", item.get("nodeLabelName"), "|", item.get("nodeLabelLocale"))
        print("字段:", ", ".join(sorted(item.keys())))


if __name__ == "__main__":
    main()
