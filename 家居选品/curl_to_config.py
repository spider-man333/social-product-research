"""Convert a browser's copied cURL request into a collector config."""

from __future__ import annotations

import argparse
import json
import re
import shlex
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit


def parse_curl(text: str) -> dict:
    text = re.sub(r"\\\s*\r?\n", " ", text.strip())
    text = re.sub(r"\^\s*\r?\n", " ", text)
    # Chrome's Windows "Copy as cURL (cmd)" escapes inner JSON quotes with ^.
    text = re.sub(r'\^"', r'\\"', text).replace("^", "")
    tokens = shlex.split(text, posix=True)
    url = ""
    method = "GET"
    headers = {}
    data = None
    unquote = lambda value: value.strip().strip('"\'')
    i = 1 if tokens and tokens[0].lower() in ("curl", "curl.exe") else 0
    while i < len(tokens):
        token = tokens[i]
        if token in ("-X", "--request") and i + 1 < len(tokens):
            method = unquote(tokens[i + 1]); i += 2; continue
        if token in ("-H", "--header") and i + 1 < len(tokens):
            header = unquote(tokens[i + 1])
            if ":" in header:
                key, value = header.split(":", 1); headers[key.strip()] = value.strip()
            i += 2; continue
        if token in ("--data", "--data-raw", "--data-binary", "-d") and i + 1 < len(tokens):
            data = unquote(tokens[i + 1]); method = "POST"; i += 2; continue
        if not token.startswith("-") and not url:
            url = unquote(token)
        i += 1
    if not url:
        raise ValueError("未找到 cURL URL")
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    clean_url = f"{parts.scheme}://{parts.netloc}{parts.path}"
    config = {
        "request": {"url": clean_url, "method": method, "headers": headers, "params": params},
        "pagination": {"page_param": "page", "size_param": "size", "start_page": 1, "page_size": 50, "max_pages": 0, "location": "query" if method == "GET" else "json_body"},
        "throttle": {"min_seconds": 3, "max_seconds": 5, "max_retries": 3},
        "response": {"data_path": "data.list", "total_path": "data.total"},
        "fields": {
            "market_id": ["nodeIdPath", "id"], "market_path": ["nodeLabelPath", "path"],
            "market_locale_path": ["nodeLabelPathLocale", "localePath"],
            "market_name": ["name", "marketName", "title"], "monthly_sales": ["monthlySales", "sales"],
            "avg_monthly_sales": ["avgMonthlySales"], "product_count": ["productCount"],
            "avg_review_count": ["avgReviewCount", "reviewCount"], "avg_price": ["avgPrice", "averagePrice"],
            "concentration": ["concentration"], "return_rate": ["returnRate"],
            "new_product_count": ["newProductCount", "newReleaseProducts"],
            "new_product_ratio": {"paths": ["newProductRatio", "newReleaseRatio"], "auto_percent": True},
            "gross_margin": ["grossMargin"]
        }
    }
    if data:
        try:
            config["request"]["json_body"] = json.loads(data)
        except json.JSONDecodeError:
            config["request"]["form_body"] = dict(parse_qsl(data, keep_blank_values=True))
            config["pagination"]["location"] = "form_body"
    page_names, size_names = ("page", "pageNo", "pageNum", "current"), ("size", "pageSize", "limit")
    sources = [("query", params), ("json_body", config["request"].get("json_body", {})), ("form_body", config["request"].get("form_body", {}))]
    for location, source in sources:
        found_page = next((name for name in page_names if name in source), None)
        found_size = next((name for name in size_names if name in source), None)
        if found_page or found_size:
            config["pagination"]["location"] = location
            if found_page:
                config["pagination"]["page_param"] = found_page
            if found_size:
                config["pagination"]["size_param"] = found_size
                config["pagination"]["page_size"] = int(source[found_size])
            break
    category_names = ("categoryId", "category_id", "nodeIdPaths", "nodeIdPath", "nodeId", "browseNodeId")
    for location, source in sources:
        category_param = next((name for name in category_names if name in source), None)
        if category_param:
            raw_category = source[category_param]
            category_id = str(raw_category[0] if isinstance(raw_category, list) and raw_category else raw_category)
            config["category_selector"] = {
                "param": category_param,
                "location": location,
                "default_id": category_id,
                "categories": [{"id": category_id, "name": category_id}],
            }
            if isinstance(raw_category, list):
                config["category_selector"]["as_array"] = True
            break
    if clean_url.rstrip("/").endswith("/v3/api/market-summary/monthly-list"):
        body = config["request"].setdefault("json_body", {})
        node_paths = body.get("nodeIdPaths")
        default_id = str(node_paths[0]) if isinstance(node_paths, list) and node_paths else str(body.get("nodeIdPath", "1055398"))
        config["requires_auth"] = True
        config["pagination"].update({"page_param": "page", "size_param": "size", "page_size": int(body.get("size", 60)), "location": "json_body"})
        config["response"] = {"data_path": "data.items", "total_path": "data.total"}
        config["category_selector"] = {
            "param": "nodeIdPaths",
            "mirror_param": "nodeIdPath",
            "as_array": True,
            "location": "json_body",
            "default_id": default_id,
            "categories": [{"id": default_id, "name": default_id}],
        }
        # 前端按 topn/newReleaseNum 动态拼接字段名：top{N}ProductCrn、l{M}NewCount/l{M}NewRatio
        topn = str(body.get("topn", "")).strip() or "10"
        release = str(body.get("newReleaseNum", "")).strip() or "6"
        config["fields"] = {
            "market_id": ["nodeIdPath"],
            "market_path": ["nodeLabelPath"],
            "market_locale_path": ["nodeLabelPathLocale"],
            "market_name": ["nodeLabelName", "nodeLabelLocale", "nodeLabelPath"],
            "monthly_sales": ["totalSales"],
            "avg_monthly_sales": ["avgSales"],
            "product_count": ["totalProducts"],
            "avg_review_count": ["avgReviews"],
            "avg_price": ["avgPrice", "averagePrice", "price"],
            "concentration": {"paths": [f"top{topn}ProductCrn", "top10ProductCrn", "top10_product_crn"], "multiply": 100},
            "brand_concentration": {"paths": [f"top{topn}BrandCrn", "top10BrandCrn"], "multiply": 100},
            "seller_concentration": {"paths": [f"top{topn}SellerCrn", "top10SellerCrn"], "multiply": 100},
            "return_rate": ["returnRatio", "avgReturnRatio"],
            "new_product_count": [f"l{release}NewCount", "newReleaseProducts", "newProductCount", "new_release_count"],
            "new_product_ratio": {"paths": [f"l{release}NewRatio", "newReleaseRatio", "newProductRatio", "new_release_ratio"], "auto_percent": True},
            "gross_margin": ["avgProfit"],
        }
    return config


def parse_category_curl(text: str) -> dict:
    request = parse_curl(text)["request"]
    return {
        "category_tree": {
            "request": request,
            "response": {
                "data_path": "data",
                "id_paths": ["id", "nodeId", "categoryId", "browseNodeId"],
                "name_paths": ["name", "title", "label", "categoryName"],
                "children_paths": ["children", "childList", "subCategories", "nodes"],
            },
        }
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", default="config.json")
    parser.add_argument("--kind", choices=("market", "category-tree"), default="market")
    parser.add_argument("--base", default=None, help="保留基础配置中的其他段，并合并本次抓包")
    args = parser.parse_args()
    text = Path(args.input).read_text(encoding="utf-8")
    generated = parse_category_curl(text) if args.kind == "category-tree" else parse_curl(text)
    config = json.loads(Path(args.base).read_text(encoding="utf-8")) if args.base else {}
    config.update(generated)
    Path(args.output).write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.kind == "category-tree":
        print(f"已生成 {args.output}。请检查 category_tree.response.data_path 后运行 sync-categories。")
    else:
        print(f"已生成 {args.output}。请检查 response.data_path 和 fields 映射后再运行 collect。")


if __name__ == "__main__": main()
