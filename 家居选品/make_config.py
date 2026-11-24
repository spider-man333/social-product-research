"""用自动化浏览器保存的 Cookie 合成 curl 文本，经 curl_to_config 生成 config.json。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from curl_to_config import parse_curl  # noqa: E402

ROOT = Path(__file__).resolve().parent
COOKIES = ROOT / "data" / "browser-cookies.json"
CURL_TXT = ROOT / "data" / "curl.txt"
CONFIG = ROOT / "config.json"

BODY = {
    "marketId": 1,
    "page": 1,
    "size": 60,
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
    import os

    cookies = json.loads(COOKIES.read_text(encoding="utf-8"))
    pairs = [f"{c['name']}={c['value']}" for c in cookies if "sellersprite.com" in str(c.get("domain", ""))]
    if not pairs:
        raise SystemExit("browser-cookies.json 中没有卖家精灵的 Cookie，请先运行 browser_capture.py 登录")
    cookie_header = "; ".join(pairs)
    # WAF 会直接 403 掉 Python-urllib 的默认 UA，必须带上与本机 Chrome 一致的浏览器请求头
    major = os.environ.get("CHROME_VERSION", "156.0.0.0").split(".")[0]
    ua = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    header_lines = "".join(
        f'-H "{name}: {value}" '
        for name, value in {
            "User-Agent": ua,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Origin": "https://www.sellersprite.com",
            "Referer": "https://www.sellersprite.com/v2/market-research",
            "X-Requested-With": "XMLHttpRequest",
        }.items()
    )
    body_text = json.dumps(BODY, ensure_ascii=False).replace('"', '\\"')
    curl_text = (
        'curl "https://www.sellersprite.com/v3/api/market-summary/monthly-list" '
        f'-H "Cookie: {cookie_header}" '
        f"{header_lines}"
        '-H "Content-Type: application/json" '
        f'--data-raw "{body_text}"'
    )
    CURL_TXT.write_text(curl_text, encoding="utf-8")
    config = parse_curl(curl_text)
    config.setdefault("throttle", {}).update({"min_seconds": 3, "max_seconds": 5, "max_retries": 3})
    headers = config["request"].setdefault("headers", {})
    config["products"] = {
        "request": {
            "url": "https://www.sellersprite.com/v3/api/product-research",
            "headers": dict(headers),
        },
        "body": {
            "market": "us", "symbolFlag": False, "monthName": "bsr_sales_nearly",
            "selectType": "2", "filterSub": False, "weightUnit": "g",
            "order": {"field": "amz_unit", "desc": True}, "productTags": [],
            "sellerTypes": [], "eligibility": [], "pkgDimensionTypeList": [],
            "sellerNationList": [], "lowPrice": "N", "salesGrowthType": "30d",
        },
        "page_size": 60,
        "throttle": {"min_seconds": 2.5, "max_seconds": 4.0},
    }
    CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = config["fields"]
    print(f"已生成 {CONFIG.name}（Cookie {len(pairs)} 条）")
    print("字段映射抽查：")
    print("  avg_price:", fields["avg_price"])
    print("  new_product_count:", fields["new_product_count"])
    print("  new_product_ratio:", fields["new_product_ratio"])
    print("  concentration:", fields["concentration"])


if __name__ == "__main__":
    main()
