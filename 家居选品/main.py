"""Home & Kitchen market collector, scorer, and local dashboard server."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
# 默认展示的市场区：家居沿用原有口径
DEFAULT_AREA_ID = "1055398"
DEFAULT_METRICS = {
    "monthly_sales": {"label": "月总销量", "direction": "positive", "format": "number"},
    "avg_monthly_sales": {"label": "月均销量", "direction": "positive", "format": "number"},
    "product_count": {"label": "商品总数", "direction": "positive", "format": "number"},
    "avg_review_count": {"label": "平均评分数", "direction": "negative", "format": "number"},
    "avg_price": {"label": "平均价格", "direction": "neutral", "format": "currency"},
    "concentration": {"label": "商品集中度", "direction": "negative", "format": "percent"},
    "brand_concentration": {"label": "品牌集中度", "direction": "negative", "format": "percent"},
    "seller_concentration": {"label": "卖家集中度", "direction": "negative", "format": "percent"},
    "return_rate": {"label": "退货率", "direction": "negative", "format": "percent"},
    # 卖家精灵的 l6NewCount 是「100 个抽样商品里的 6 个月新品数」，
    # l6NewRatio 是同一批抽样的占比（两者数值几乎相同）。标签要标明抽样口径，
    # 否则会被误读成整个市场只有这么几个新品。
    "new_product_count": {"label": "新品数量（100 个抽样中）", "direction": "positive", "format": "number"},
    "new_product_ratio": {"label": "新品占比（抽样）", "direction": "positive", "format": "percent"},
    "gross_margin": {"label": "平均毛利率", "direction": "positive", "format": "percent"},
}


def load_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def get_path(value: Any, path: str | None, default: Any = None) -> Any:
    if not path:
        return value
    current = value
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return default
    return current


def first_path(record: dict[str, Any], paths: Any) -> Any:
    if not isinstance(paths, list):
        paths = [paths]
    for path in paths:
        value = get_path(record, str(path))
        if value not in (None, ""):
            return value
    return None


def number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "")
    try:
        return float(text)
    except ValueError:
        return None


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * p / 100
    low, high = math.floor(position), math.ceil(position)
    if low == high:
        return values[low]
    return values[low] + (values[high] - values[low]) * (position - low)


def rank_percent(values: list[float], value: float) -> float:
    """Linear percentile rank, used for the visual marker and Pxx label."""
    if len(values) <= 1:
        return 50.0
    ordered = sorted(values)
    if value <= ordered[0]:
        return 0.0
    if value >= ordered[-1]:
        return 100.0
    for index in range(1, len(ordered)):
        if value <= ordered[index]:
            left, right = ordered[index - 1], ordered[index]
            if right == left:
                return index * 100 / (len(ordered) - 1)
            fraction = (value - left) / (right - left)
            return ((index - 1) + fraction) * 100 / (len(ordered) - 1)
    return 100.0


X_METRIC = "monthly_sales"
BARRIER_METRICS = ("avg_review_count", "concentration", "brand_concentration", "product_count")
QUADRANTS = [
    {"region": "red_ocean", "region_label": "红海区", "segment": "高需高壁", "formula": "X ≥ 50 且 Y ≥ 50", "description": "需求大，但老链接壁垒极深，神仙打架。"},
    {"region": "blue_ocean", "region_label": "蓝海区", "segment": "高需低壁", "formula": "X ≥ 50 且 Y < 50", "description": "需求大，且没有巨头垄断评论，最完美的捡钱区。"},
    {"region": "dead_sea", "region_label": "死海区", "segment": "低需高壁", "formula": "X < 50 且 Y ≥ 50", "description": "需求小，且仅有的流量被几个老卖家吃干抹净。"},
    {"region": "niche", "region_label": "利基区", "segment": "低需低壁", "formula": "X < 50 且 Y < 50", "description": "没人买也没人抢。适合做高客单价或特定微创新。"},
]


TAG_RULES = [
    {"label": "退货黑洞", "formula": "退货率 > P75", "description": "退货率高于 P75，售后成本极高", "tone": "danger"},
    {"label": "售后极优", "formula": "退货率 < P25", "description": "售后成本极低，加分项", "tone": "good"},
    {"label": "寡头垄断", "formula": "集中度 > P75", "description": "流量被头部吸干，极度危险，建议放弃", "tone": "danger"},
    {"label": "流量分散", "formula": "集中度 < P25", "description": "流量没被大卖吸干，人人有机会", "tone": "good"},
    {"label": "新品友好", "formula": "新品数量 > P50 或 新品占比 > P50", "description": "市场有活力，新品容易冒头", "tone": "good"},
    {"label": "低价内卷", "formula": "平均价格 < P25", "description": "除非供应链极强，否则避开", "tone": "danger"},
    {"label": "高客单高利润", "formula": "平均价格 > P75", "description": "客单价高、利润空间大", "tone": "good"},
    {"label": "高毛利", "formula": "平均毛利率 > P75", "description": "平均毛利率高于 P75，利润空间厚", "tone": "good"},
    {"label": "低毛利", "formula": "平均毛利率 < P25", "description": "平均毛利率低于 P25，盈利空间薄", "tone": "danger"},
]


def _condition_matches(
    value: float | None,
    benchmark: dict[str, float] | None,
    operator: str,
    target: float | tuple[float, float],
) -> bool:
    if value is None or benchmark is None:
        return False
    if operator == "lt":
        return value < benchmark[f"p{int(target)}"]
    if operator == "gt":
        return value > benchmark[f"p{int(target)}"]
    low, high = target
    return benchmark[f"p{int(low)}"] <= value <= benchmark[f"p{int(high)}"]


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 1.0
    mean_x, mean_y = sum(xs) / n, sum(ys) / n
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    if var_x == 0 or var_y == 0:
        return 1.0
    return cov / (var_x ** 0.5 * var_y ** 0.5)


def classify_markets(
    rows: list[dict[str, Any]],
    benchmarks: dict[str, dict[str, float]],
    metric_labels: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """P 值四象限分区：X = 月总销量 P 值；Y = 四项门槛指标 P 值的 CRITIC 加权；原点 = P50。"""
    columns = {}
    for metric in (X_METRIC, *BARRIER_METRICS):
        values = [float(row.get(metric) or 0.0) for row in rows]
        ordered = sorted(values)
        columns[metric] = [rank_percent(ordered, value) for value in values] if ordered else []
    n = len(rows)
    y_columns = {metric: columns[metric] for metric in BARRIER_METRICS}
    sigma = {}
    for metric, col in y_columns.items():
        mean = sum(col) / n if n else 0.0
        sigma[metric] = (sum((value - mean) ** 2 for value in col) / n) ** 0.5 if n else 0.0
    correlation = {
        f"{a}|{b}": _pearson(y_columns[a], y_columns[b])
        for a in BARRIER_METRICS for b in BARRIER_METRICS if a != b
    }
    info = {
        metric: sigma[metric] * sum(1 - correlation[f"{metric}|{other}"] for other in BARRIER_METRICS if other != metric)
        for metric in BARRIER_METRICS
    }
    total_info = sum(info.values())
    weights = {metric: (info[metric] / total_info if total_info else 1 / len(BARRIER_METRICS)) for metric in BARRIER_METRICS}
    critic = {
        "indicators": list(BARRIER_METRICS),
        "labels": {metric: (metric_labels or {}).get(metric) or DEFAULT_METRICS[metric]["label"] for metric in BARRIER_METRICS},
        "sigma": {metric: round(value, 2) for metric, value in sigma.items()},
        "correlation": {key: round(value, 4) for key, value in correlation.items()},
        "conflict": {
            metric: round(sum(1 - correlation[f"{metric}|{other}"] for other in BARRIER_METRICS if other != metric), 2)
            for metric in BARRIER_METRICS
        },
        "info": {metric: round(value, 2) for metric, value in info.items()},
        "weights": {metric: round(value, 4) for metric, value in weights.items()},
        "x_metric": X_METRIC,
    }

    region_counts = {"blue_ocean": 0, "niche": 0, "red_ocean": 0, "dead_sea": 0}
    segment_counts: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    decisions: list[dict[str, Any]] = []
    classification_metrics = set(BARRIER_METRICS) | {X_METRIC, "return_rate", "concentration", "new_product_count", "new_product_ratio", "avg_price"}

    for index, row in enumerate(rows):
        x_value = columns[X_METRIC][index]
        y_value = sum(weights[metric] * y_columns[metric][index] for metric in BARRIER_METRICS)
        if x_value >= 50:
            quadrant = QUADRANTS[0] if y_value >= 50 else QUADRANTS[1]
        else:
            quadrant = QUADRANTS[2] if y_value >= 50 else QUADRANTS[3]
        decision = {
            "region": quadrant["region"], "region_label": quadrant["region_label"],
            "segment": quadrant["segment"], "description": quadrant["description"],
            "formula": quadrant["formula"], "matched": True,
            # 保留 2 位：1 位会把 49.96 显示成 50.0，与「Y < 50 归蓝海」的判定冲突
            "x": round(x_value, 2), "y": round(y_value, 2),
        }

        tags: list[dict[str, str]] = []
        return_value, return_benchmark = row.get("return_rate"), benchmarks.get("return_rate")
        if _condition_matches(return_value, return_benchmark, "gt", 75):
            tags.append({"code": "return_black_hole", "label": "退货黑洞", "tone": "danger", "description": "退货率高于 P75，售后成本极高"})
        elif _condition_matches(return_value, return_benchmark, "lt", 25):
            tags.append({"code": "after_sales_excellent", "label": "售后极优", "tone": "good", "description": "退货率低于 P25，售后成本极低"})

        concentration_value, concentration_benchmark = row.get("concentration"), benchmarks.get("concentration")
        if _condition_matches(concentration_value, concentration_benchmark, "gt", 75):
            tags.append({"code": "oligopoly", "label": "寡头垄断", "tone": "danger", "description": "集中度高于 P75，流量被头部吸干，极度危险，建议放弃"})
        elif _condition_matches(concentration_value, concentration_benchmark, "lt", 25):
            tags.append({"code": "distributed_traffic", "label": "流量分散", "tone": "good", "description": "集中度低于 P25，流量没被大卖吸干，人人有机会"})

        if any(_condition_matches(row.get(metric), benchmarks.get(metric), "gt", 50) for metric in ("new_product_count", "new_product_ratio")):
            tags.append({"code": "new_product_friendly", "label": "新品友好", "tone": "good", "description": "新品数量或占比高于 P50，市场有活力，新品容易冒头"})

        price_value, price_benchmark = row.get("avg_price"), benchmarks.get("avg_price")
        if _condition_matches(price_value, price_benchmark, "lt", 25):
            tags.append({"code": "low_price_pressure", "label": "低价内卷", "tone": "danger", "description": "平均价格低于 P25，除非供应链极强，否则避开"})
        elif _condition_matches(price_value, price_benchmark, "gt", 75):
            tags.append({"code": "high_ticket", "label": "高客单高利润", "tone": "good", "description": "平均价格高于 P75，客单价高、利润空间大"})

        margin_value, margin_benchmark = row.get("gross_margin"), benchmarks.get("gross_margin")
        if _condition_matches(margin_value, margin_benchmark, "gt", 75):
            tags.append({"code": "high_margin", "label": "高毛利", "tone": "good", "description": "平均毛利率高于 P75，利润空间厚"})
        elif _condition_matches(margin_value, margin_benchmark, "lt", 25):
            tags.append({"code": "low_margin", "label": "低毛利", "tone": "danger", "description": "平均毛利率低于 P25，盈利空间薄"})

        missing = sorted(metric for metric in classification_metrics if row.get(metric) is None)
        decision.update({
            "tags": tags,
            "vetoed": any(tag["code"] == "return_black_hole" for tag in tags),
            "missing_metrics": missing,
        })
        decisions.append(decision)
        region_counts[decision["region"]] += 1
        segment_counts[decision["segment"]] = segment_counts.get(decision["segment"], 0) + 1
        for tag in tags:
            tag_counts[tag["label"]] = tag_counts.get(tag["label"], 0) + 1

    missing_metrics = [metric for metric in classification_metrics if metric not in benchmarks]
    summary = {
        "market_count": len(rows),
        "metric_count": len(benchmarks),
        "classified_count": len(rows),
        "unclassified_count": 0,
        "veto_count": sum(int(decision["vetoed"]) for decision in decisions),
        "region_counts": region_counts,
        "segment_counts": segment_counts,
        "tag_counts": tag_counts,
        "missing_classification_metrics": sorted(missing_metrics),
    }
    return decisions, summary, critic


def normalize_record(raw: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "market_id": str(first_path(raw, fields.get("market_id", ["nodeIdPath", "node_id_path"])) or ""),
        "market_path": str(first_path(raw, fields.get("market_path", ["nodeLabelPath", "node_label_path"])) or ""),
        "market_locale_path": str(first_path(raw, fields.get("market_locale_path", ["nodeLabelPathLocale", "node_label_path_locale"])) or ""),
        "market_name": str(first_path(raw, fields.get("market_name")) or "未命名市场"),
    }
    for key in DEFAULT_METRICS:
        spec = fields.get(key, key)
        paths = spec.get("paths", spec.get("path", key)) if isinstance(spec, dict) else spec
        value = number(first_path(raw, paths))
        multiplier = float(spec.get("multiply", 1)) if isinstance(spec, dict) else 1
        if value is not None and isinstance(spec, dict) and spec.get("auto_percent") and abs(value) <= 1:
            value *= 100
        result[key] = value * multiplier if value is not None else None
    return result


def flatten_response(payload: Any, data_path: str | None) -> list[dict[str, Any]]:
    rows = get_path(payload, data_path) if data_path else payload
    if isinstance(rows, dict):
        rows = rows.get("items", rows.get("list", rows.get("records", [])))
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def request_json(request_cfg: dict[str, Any]) -> Any:
    """Fetch one non-paginated JSON request, preserving copied browser headers."""
    url = request_cfg["url"]
    method = request_cfg.get("method", "GET").upper()
    params = dict(request_cfg.get("params", {}))
    body = request_cfg.get("json_body")
    form = request_cfg.get("form_body")
    query = urllib.parse.urlencode(params, doseq=True)
    if query:
        url = f"{url}{'&' if '?' in url else '?'}{query}"
    if method == "GET":
        data = None
    elif form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
    else:
        data = json.dumps(body or {}).encode("utf-8")
    headers = {str(k): str(v) for k, v in request_cfg.get("headers", {}).items() if v}
    headers.setdefault("Accept", "application/json")
    if form is not None:
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data:
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=45) as response:
        return json.loads(response.read().decode("utf-8-sig"))


def normalize_category_nodes(payload: Any, response_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize arbitrary nested category JSON to {id, name, children} nodes."""
    root = get_path(payload, response_cfg.get("data_path")) if response_cfg.get("data_path") else payload
    if isinstance(root, dict):
        root = root.get("items", root.get("list", root.get("records", [root])))
    if not isinstance(root, list):
        root = [root] if isinstance(root, dict) else []
    id_paths = response_cfg.get("id_paths", ["id", "nodeId", "categoryId", "browseNodeId"])
    name_paths = response_cfg.get("name_paths", ["name", "title", "label", "categoryName"])
    children_paths = response_cfg.get("children_paths", ["children", "childList", "subCategories", "nodes"])

    def normalize(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        node_id = first_path(raw, id_paths)
        name = first_path(raw, name_paths)
        if node_id in (None, "") or name in (None, ""):
            return None
        children = first_path(raw, children_paths) or []
        if isinstance(children, dict):
            children = children.get("items", children.get("list", children.get("children", [])))
        normalized_children = [item for child in children if (item := normalize(child)) is not None] if isinstance(children, list) else []
        return {"id": str(node_id), "name": str(name), "children": normalized_children}

    return [node for item in root if (node := normalize(item)) is not None]


def flatten_category_nodes(
    nodes: list[dict[str, Any]],
    parent_path: str = "",
    depth: int = 0,
    parent_locale_path: str = "",
) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for node in nodes:
        path = f"{parent_path} / {node['name']}" if parent_path else node["name"]
        locale_name = node.get("locale_name") or ""
        locale_path = f"{parent_locale_path} / {locale_name}" if parent_locale_path and locale_name else locale_name
        flattened.append({
            "id": node["id"],
            "name": node["name"],
            "path": path,
            "depth": depth,
            **({"locale_name": locale_name, "locale_path": locale_path} if locale_name else {}),
            **({"products": node["products"]} if node.get("products") is not None else {}),
        })
        flattened.extend(flatten_category_nodes(node.get("children", []), path, depth + 1, locale_path))
    return flattened


def fetch_recursive_category_tree(tree_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    recursive = tree_cfg["recursive"]
    root_id = str(recursive["root_id"])
    id_path = recursive.get("id_path", "id")
    name_path = recursive.get("name_path", "nodeLabel")
    label_path = recursive.get("label_path", "label")
    locale_name_path = recursive.get("locale_name_path", "nodeLabelLocale")
    products_path = recursive.get("products_path", "products")
    child_count_path = recursive.get("child_count_path", "children")
    items_path = recursive.get("items_path", "items")
    parent_path = recursive.get("parent_path", "parent")
    node_param = recursive.get("node_param", "nodeIdPath")
    max_nodes = int(recursive.get("max_nodes", 10000))
    min_seconds = float(recursive.get("min_seconds", 0.15))
    max_seconds = float(recursive.get("max_seconds", 0.35))
    max_retries = int(recursive.get("max_retries", 3))
    request_count = 0

    def fetch(node_id: str) -> Any:
        nonlocal request_count
        request_cfg = dict(tree_cfg["request"])
        request_cfg["params"] = dict(request_cfg.get("params", {}))
        request_cfg["params"][node_param] = node_id
        for attempt in range(max_retries + 1):
            try:
                payload = request_json(request_cfg)
                request_count += 1
                if request_count % 25 == 0:
                    print(f"  已读取 {request_count} 个父类目节点…")
                return payload
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt >= max_retries:
                    raise
                time.sleep(min(30, 2 ** attempt * 2 + random.random()))
        raise RuntimeError(f"类目节点请求失败：{node_id}")

    def node_from(raw: dict[str, Any], fallback_id: str | None = None) -> dict[str, Any]:
        node_id = first_path(raw, id_path) or fallback_id
        label = first_path(raw, label_path)
        name = first_path(raw, name_path)
        if not name and label:
            name = str(label).split(":")[-1]
        if not node_id or not name:
            raise ValueError("类目接口返回了缺少 id 或名称的节点")
        products = number(first_path(raw, products_path))
        return {
            "id": str(node_id),
            "name": str(name),
            "locale_name": str(first_path(raw, locale_name_path) or ""),
            "products": int(products) if products is not None else None,
            "children": [],
        }

    root_payload = fetch(root_id)
    root_raw = get_path(root_payload, parent_path, {}) or {}
    root = node_from(root_raw, root_id)
    pending: list[tuple[dict[str, Any], Any]] = [(root, root_payload)]
    seen = {root["id"]}
    total_nodes = 1

    while pending:
        parent, payload = pending.pop()
        raw_children = get_path(payload, items_path, []) or []
        for raw in raw_children:
            if not isinstance(raw, dict):
                continue
            child = node_from(raw)
            if child["id"] in seen:
                continue
            seen.add(child["id"])
            parent["children"].append(child)
            total_nodes += 1
            if total_nodes > max_nodes:
                raise RuntimeError(f"类目节点超过安全上限 {max_nodes}，请检查接口是否存在循环")
            child_count = int(number(first_path(raw, child_count_path)) or 0)
            if child_count > 0:
                if request_count > 1:
                    time.sleep(random.uniform(min_seconds, max_seconds))
                pending.append((child, fetch(child["id"])))
    print(f"类目树读取完成：{total_nodes} 个节点，{request_count} 次请求")
    return [root]


def sync_categories(config_path: str, output: str) -> dict[str, Any]:
    config = load_json(config_path)
    tree_cfg = config.get("category_tree")
    if not tree_cfg or not tree_cfg.get("request", {}).get("url"):
        raise ValueError("配置缺少 category_tree.request.url，请先抓取类目树 XHR 并填入配置")
    if tree_cfg.get("recursive"):
        nodes = fetch_recursive_category_tree(tree_cfg)
    else:
        payload = request_json(tree_cfg["request"])
        nodes = normalize_category_nodes(payload, tree_cfg.get("response", {}))
    if not nodes:
        raise ValueError("类目树接口未解析出节点，请检查 category_tree.response 字段映射")
    result = {"synced_at": datetime.now(timezone.utc).isoformat(), "nodes": nodes, "items": flatten_category_nodes(nodes)}
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def category_options(config: dict[str, Any], categories_file: str | None = None) -> list[dict[str, str]]:
    configured = config.get("category_selector", {}).get("categories", [])
    if categories_file and Path(categories_file).exists():
        cached = load_json(categories_file)
        options = [{
            "id": str(item["id"]),
            "name": str(item["name"]),
            "path": str(item.get("path", item["name"])),
            "depth": int(item.get("depth", 0)),
            "locale_name": str(item.get("locale_name", "")),
            "locale_path": str(item.get("locale_path", "")),
            "products": item.get("products"),
        } for item in cached.get("items", [])]
        # 配置里显式列出的一级类目（例如跨多个大类目采集）也要能选
        known = {item["id"] for item in options}
        for item in configured:
            if item.get("id") is None or str(item["id"]) in known:
                continue
            options.append({
                "id": str(item["id"]), "name": str(item.get("name") or item["id"]),
                "path": str(item.get("name") or item["id"]), "depth": 0,
                "locale_name": "", "locale_path": "", "products": None,
            })
        return options
    if categories_file and config.get("category_tree"):
        return []
    return [{"id": str(item["id"]), "name": str(item.get("name") or item["id"]), "path": str(item.get("name") or item["id"]), "depth": 0} for item in configured if item.get("id") is not None]


def select_category(config: dict[str, Any], category_id: str | None, allowed_options: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], dict[str, str] | None]:
    if category_id is None:
        return config, None
    options = allowed_options if allowed_options is not None else category_options(config)
    selected = next((item for item in options if item["id"] == str(category_id)), None)
    if options and selected is None:
        raise ValueError(f"未知类目 ID：{category_id}")
    selected = selected or {"id": str(category_id), "name": str(category_id)}
    selector = config.get("category_selector", {})
    param = selector.get("param", "categoryId")
    location = selector.get("location", "query")
    request_cfg = config["request"]
    target_name = {"query": "params", "json_body": "json_body", "form_body": "form_body"}.get(location, "params")
    target = request_cfg.setdefault(target_name, {})
    target[param] = [selected["id"]] if selector.get("as_array") else selected["id"]
    mirror_param = selector.get("mirror_param")
    if mirror_param:
        target[mirror_param] = selected["id"]
    return config, selected


def market_endpoint_configured(config: dict[str, Any]) -> bool:
    url = str(config.get("request", {}).get("url", ""))
    return bool(url and "example.invalid" not in url)


def authentication_configured(config: dict[str, Any]) -> bool:
    if not config.get("requires_auth"):
        return True
    request_cfg = config.get("request", {})
    headers = {str(key).lower(): str(value).strip() for key, value in request_cfg.get("headers", {}).items()}
    if any(headers.get(name) for name in ("cookie", "authorization", "token", "x-token", "x-auth-token")):
        return True
    if any(value and ("token" in name or "auth" in name) for name, value in headers.items()):
        return True
    for source_name in ("params", "json_body", "form_body"):
        source = request_cfg.get(source_name, {}) or {}
        if any(source.get(name) not in (None, "") for name in ("sign", "signature", "token", "access_token")):
            return True
    return False


def request_page(config: dict[str, Any], page: int) -> tuple[Any, int]:
    request_cfg = config["request"]
    pagination = config.get("pagination", {})
    params = dict(request_cfg.get("params", {}))
    url = request_cfg["url"]
    method = request_cfg.get("method", "GET").upper()
    body = dict(request_cfg.get("json_body") or {})
    form = dict(request_cfg.get("form_body") or {})
    pagination_location = pagination.get("location", "query" if method == "GET" else "json_body")
    page_param = pagination.get("page_param", "page")
    size_param = pagination.get("size_param", "size")
    if pagination_location == "query":
        params[page_param] = page
        params[size_param] = pagination.get("page_size", 50)
    elif pagination_location == "form_body":
        form[page_param] = page
        form[size_param] = pagination.get("page_size", 50)
    else:
        body[page_param] = page
        body[size_param] = pagination.get("page_size", 50)
    query = urllib.parse.urlencode(params, doseq=True)
    if query:
        url = f"{url}{'&' if '?' in url else '?'}{query}"
    if method == "GET":
        data = None
    elif form:
        data = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
    else:
        data = json.dumps(body).encode("utf-8")
    headers = {str(k): str(v) for k, v in request_cfg.get("headers", {}).items() if v}
    headers.setdefault("Accept", "application/json")
    if form:
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data:
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    throttle = config.get("throttle", {})
    retries = int(throttle.get("max_retries", 3))
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                final_url = response.geturl()
                content_type = response.headers.get("Content-Type", "")
                raw = response.read()
                if "/user/login" in final_url or "text/html" in content_type.lower():
                    raise RuntimeError("卖家精灵登录已失效或缺少接口鉴权；请重新登录并导入市场列表 XHR 的 cURL")
                try:
                    return json.loads(raw.decode("utf-8-sig")), response.status
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise RuntimeError("市场列表接口没有返回 JSON；请检查登录状态、Cookie/Token 和接口地址") from exc
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise RuntimeError(f"卖家精灵接口鉴权失败 HTTP {exc.code}；请重新登录并更新 Cookie/Token") from exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt >= retries:
                raise RuntimeError(f"接口请求失败 HTTP {exc.code}: {url}") from exc
            wait = min(60, 2 ** attempt * 3 + random.random() * 2)
            print(f"HTTP {exc.code}，第 {attempt + 1} 次重试，等待 {wait:.1f}s")
            time.sleep(wait)
    raise RuntimeError("接口请求未返回")


def normalize_market_path(value: Any) -> str:
    text = str(value or "").strip()
    if " / " not in text and ":" in text:
        return " / ".join(part.strip() for part in text.split(":") if part.strip())
    return text


def collect(
    config_path: str,
    output: str,
    max_pages: int = 0,
    category_id: str | None = None,
    categories_file: str | None = None,
    overwrite: bool = False,
    progress: Any = None,
) -> dict[str, Any]:
    config = load_json(config_path)
    categories = category_options(config, categories_file)
    config, selected_category = select_category(config, category_id, categories)
    category_by_id = {item["id"]: item for item in categories}
    fields = config.get("fields", {})
    pagination = config.get("pagination", {})
    page = int(pagination.get("start_page", 1))
    page_size = int(pagination.get("page_size", 50))
    configured_max = int(max_pages or pagination.get("max_pages", 0))
    total: int | None = None
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "category_id", "category_name", "market_id", "market_path", "market_locale_path",
        "market_name", *DEFAULT_METRICS.keys(), "source_page", "collected_at",
    ]
    exists = not overwrite and destination.exists() and destination.stat().st_size > 0
    if exists:
        with destination.open(newline="", encoding="utf-8-sig") as existing_handle:
            existing_columns = next(csv.reader(existing_handle), [])
        if existing_columns != columns:
            raise ValueError("现有 CSV 列结构与当前版本不一致，请使用 --overwrite 或更换输出文件")
        # 断点续抓：截掉最后一行所在页（可能是半页），从该页重新抓，避免重复
        with destination.open(newline="", encoding="utf-8-sig") as existing_handle:
            existing_rows = list(csv.DictReader(existing_handle))
        last_page = 0
        for existing_row in existing_rows:
            try:
                last_page = max(last_page, int(existing_row.get("source_page") or 0))
            except (TypeError, ValueError):
                continue
        if last_page:
            page = last_page
            kept = [row for row in existing_rows if str(row.get("source_page")) != str(last_page)]
            with destination.open("w", newline="", encoding="utf-8-sig") as rewrite_handle:
                rewrite_writer = csv.DictWriter(rewrite_handle, fieldnames=columns)
                rewrite_writer.writeheader()
                rewrite_writer.writerows(kept)
            print(f"  检测到已有数据，丢弃未抓完的第 {last_page} 页，从第 {page} 页继续")
    mode = "a" if exists else "w"
    total_rows = 0
    with destination.open(mode, newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        if not exists:
            writer.writeheader()
        while True:
            print(f"请求第 {page} 页…")
            payload, _ = request_page(config, page)
            rows = flatten_response(payload, config.get("response", {}).get("data_path"))
            for raw in rows:
                item = normalize_record(raw, fields)
                category_match = category_by_id.get(item["market_id"])
                item["market_path"] = normalize_market_path(item["market_path"] or (category_match or {}).get("path"))
                item["market_locale_path"] = normalize_market_path(item["market_locale_path"] or (category_match or {}).get("locale_path"))
                item.update({
                    "category_id": selected_category["id"] if selected_category else "",
                    "category_name": selected_category["name"] if selected_category else "",
                    "source_page": page,
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                })
                writer.writerow(item)
                total_rows += 1
            handle.flush()
            total_value = get_path(payload, config.get("response", {}).get("total_path"))
            if total_value is not None:
                total = number(total_value)
            print(f"  写入 {len(rows)} 条，累计约 {page * page_size}/{int(total) if total else '?'}")
            if progress:
                progress({"page": page, "rows": total_rows, "total": int(total) if total else None})
            if not rows or (configured_max and page - int(pagination.get("start_page", 1)) + 1 >= configured_max):
                break
            if total is not None and page * page_size >= total:
                break
            if len(rows) < page_size and total is None:
                break
            delay = random.uniform(float(config.get("throttle", {}).get("min_seconds", 3)), float(config.get("throttle", {}).get("max_seconds", 5)))
            print(f"  等待 {delay:.1f}s")
            time.sleep(delay)
            page += 1
    if total_rows == 0:
        raise RuntimeError("接口返回 0 条市场数据，请检查类目 ID、筛选参数和 response.data_path")
    return {"rows": total_rows, "category": selected_category, "output": str(destination)}


def read_csv(path: str) -> list[dict[str, Any]]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def match_market_categories(
    rows: list[dict[str, Any]],
    category_index: dict[str, list[dict[str, Any]]],
) -> None:
    """Backfill unique category paths for legacy CSVs that only stored leaf labels."""
    rows_by_name: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_name.setdefault(row["market_name"], []).append(row)
    for name, named_rows in rows_by_name.items():
        candidates = category_index.get(name, [])
        candidate_by_id = {str(item.get("id", "")): item for item in candidates}
        used = {row["market_id"] for row in named_rows if row.get("market_id")}
        pending = [row for row in named_rows if not row.get("market_id")]
        available = [item for item in candidates if str(item.get("id", "")) not in used]
        if pending and len(available) >= len(pending):
            # Category-tree product counts and market-table product counts come from
            # different snapshots, but their relative scale reliably separates
            # same-named leaves. A bitmask assignment prevents reusing one node.
            states: dict[int, tuple[float, list[int]]] = {0: (0.0, [])}
            for row in pending:
                next_states: dict[int, tuple[float, list[int]]] = {}
                row_count = max(0.0, float(row.get("product_count") or 0.0))
                for mask, (cost, choices) in states.items():
                    for index, item in enumerate(available):
                        bit = 1 << index
                        if mask & bit:
                            continue
                        item_count = max(0.0, float(item.get("products") or 0.0))
                        candidate = cost + abs(math.log1p(row_count) - math.log1p(item_count))
                        new_mask = mask | bit
                        current = next_states.get(new_mask)
                        if current is None or candidate < current[0]:
                            next_states[new_mask] = (candidate, [*choices, index])
                states = next_states
            if states:
                _, choices = min(states.values(), key=lambda state: state[0])
                for row, choice in zip(pending, choices):
                    row["market_id"] = str(available[choice].get("id", ""))
        elif pending and available:
            remaining_rows = pending[:]
            remaining_items = available[:]
            while remaining_rows and remaining_items:
                row, item = min(
                    ((row, item) for row in remaining_rows for item in remaining_items),
                    key=lambda pair: abs(
                        math.log1p(max(0.0, float(pair[0].get("product_count") or 0.0)))
                        - math.log1p(max(0.0, float(pair[1].get("products") or 0.0)))
                    ),
                )
                row["market_id"] = str(item.get("id", ""))
                remaining_rows.remove(row)
                remaining_items.remove(item)
        for row in named_rows:
            item = candidate_by_id.get(row.get("market_id", ""))
            if item:
                row["market_path"] = row.get("market_path") or str(item.get("path", ""))
                row["market_locale_path"] = row.get("market_locale_path") or str(item.get("locale_path", ""))
        for index, row in enumerate(named_rows):
            if not row.get("market_id"):
                identity = "|".join(str(row.get(key, "")) for key in ("market_name", "monthly_sales", "product_count", "source_page")) + f"|{index}"
                row["market_id"] = f"snapshot:{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]}"
                row["market_path"] = row.get("market_path") or f"{row.get('category_name') or 'Home & Kitchen'} / {name}"
                row["market_locale_path"] = row.get("market_locale_path") or name


def assign_market_areas(rows: list[dict[str, Any]]) -> None:
    """按一级类目（category_id / category_name）划分市场区。

    家居现有口径保持不变：Home & Kitchen 就是一个市场区，区内仍然用它的全部
    细分市场算分位数、做四象限。其他一级类目各自独立算一套，互不干扰。

    路径只有一段的行就是大类目自己的根节点，它是整区的汇总值；把它当成一个
    细分市场会和它自己的子市场重复计算，并因为体量最大而压垮本区的分位数，
    所以标记为 area_root，分区统计时排除。
    """
    for row in rows:
        key = str(row.get("category_id") or "").strip()
        name = str(row.get("category_name") or "").strip()
        path_parts = [part.strip() for part in str(row.get("market_path") or "").split(" / ") if part.strip()]
        locale_parts = [part.strip() for part in str(row.get("market_locale_path") or "").split(" / ") if part.strip()]
        if not key:
            key = path_parts[0] if path_parts else (name or "未分区")
            name = name or key
        row["area_key"] = key
        row["area_name"] = name or key
        row["area_locale"] = locale_parts[0] if locale_parts else ""
        # 类目根节点本身（路径只有一段）是整区汇总，不参与分区
        row["area_root"] = len(path_parts) <= 1


def build_benchmarks(rows: list[dict[str, Any]], metrics: dict[str, Any]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    for metric in metrics:
        values = [r[metric] for r in rows if r[metric] is not None]
        if not values:
            continue
        result[metric] = {
            "mean": sum(values) / len(values),
            "p0": percentile(values, 0) or 0,
            "p25": percentile(values, 25) or 0,
            "p50": percentile(values, 50) or 0,
            "p75": percentile(values, 75) or 0,
            "p100": percentile(values, 100) or 0,
            "count": len(values),
        }
    return result


def screen_reason(row: dict[str, Any], full_benchmarks: dict[str, dict[str, float]]) -> str | None:
    checks = (
        ("monthly_sales", "p25", "lt", "月总销量 < P25"),
        ("concentration", "p75", "gt", "商品集中度 > P75"),
        ("brand_concentration", "p75", "gt", "品牌集中度 > P75"),
    )
    for metric, key, operator, label in checks:
        benchmark = full_benchmarks.get(metric)
        value = row.get(metric)
        if benchmark is None or value is None:
            continue
        if (operator == "lt" and value < benchmark[key]) or (operator == "gt" and value > benchmark[key]):
            return label
    return None


def score_partition(
    rows: list[dict[str, Any]],
    metrics: dict[str, Any],
    metric_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """对一组市场重算完整体检口径：第一层筛选、分位、CRITIC 权重、四象限与标签。

    一个市场区就是一个 partition，用本区自己的分布当基准，而不是全类目的分布。
    """
    source = [row for row in rows if not row.get("area_root")]
    # 第一层筛选阈值取自本区全量分布
    full_benchmarks = build_benchmarks(source, metrics)
    survivors: list[dict[str, Any]] = []
    screened_rows: list[tuple[dict[str, Any], str]] = []
    for row in source:
        reason = screen_reason(row, full_benchmarks)
        if reason:
            screened_rows.append((row, reason))
        else:
            survivors.append(row)
    # 指标统计、标签阈值与象限坐标均采用第一层筛选后的口径重新计算
    benchmarks = build_benchmarks(survivors, metrics)
    for row in survivors:
        ranks = {}
        for metric in benchmarks:
            value = row.get(metric)
            if value is None:
                continue
            values = [r[metric] for r in survivors if r[metric] is not None]
            ranks[metric] = round(rank_percent(values, value), 1)
        row["ranks"] = json.dumps(ranks, ensure_ascii=False)
    decisions, analysis_summary, critic = classify_markets(survivors, benchmarks, metric_labels)
    analysis_summary["screened_out"] = len(screened_rows)
    analysis_summary["benchmark_count"] = len(survivors)
    analysis_summary["full_benchmark_count"] = len(source)
    analysis_summary["area_root_excluded"] = len(rows) - len(source)
    analysis_summary["screen_thresholds"] = {
        "monthly_sales_p25": (full_benchmarks.get("monthly_sales") or {}).get("p25"),
        "concentration_p75": (full_benchmarks.get("concentration") or {}).get("p75"),
        "brand_concentration_p75": (full_benchmarks.get("brand_concentration") or {}).get("p75"),
    }
    for row, decision in zip(survivors, decisions):
        row["decision"] = decision
    return {
        "survivors": survivors,
        "screened": screened_rows,
        "full_benchmarks": full_benchmarks,
        "benchmarks": benchmarks,
        "summary": analysis_summary,
        "critic": critic,
    }


def process(
    input_path: str,
    db_path: str,
    scored_output: str | None = None,
    metrics_cfg: dict[str, Any] | None = None,
    analysis_cfg: dict[str, Any] | None = None,
    categories_file: str | None = None,
) -> None:
    raw_rows = read_csv(input_path)
    category_index: dict[str, list[dict[str, Any]]] = {}
    category_path = Path(categories_file) if categories_file else Path(input_path).resolve().parent / "categories.json"
    if category_path.exists():
        try:
            for item in load_json(category_path).get("items", []):
                category_index.setdefault(str(item.get("name", "")), []).append(item)
        except (OSError, json.JSONDecodeError):
            category_index = {}
    category_ids = {str(row.get("category_id")) for row in raw_rows if row.get("category_id")}
    category_names = {str(row.get("category_name")) for row in raw_rows if row.get("category_name")}
    metrics = {key: dict(value) for key, value in DEFAULT_METRICS.items()}
    for key, value in (metrics_cfg or {}).items():
        metrics[key] = {**metrics.get(key, {}), **value}
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        row = {
            "category_id": raw.get("category_id") or "",
            "category_name": raw.get("category_name") or "",
            "market_id": raw.get("market_id") or "",
            "market_path": normalize_market_path(raw.get("market_path")),
            "market_locale_path": normalize_market_path(raw.get("market_locale_path")),
            "market_name": raw.get("market_name") or "未命名市场",
            "source_page": raw.get("source_page") or "",
        }
        for metric in metrics:
            row[metric] = number(raw.get(metric))
        if any(row[m] is not None for m in metrics):
            # The same leaf label can exist under several Amazon browse paths.
            # Each source row is a distinct market and must influence the benchmark.
            rows.append(row)
    # 缺失指标按 0 填充，市场一律保留（有空值的数据用 0 替代）
    null_filled = [row for row in rows if any(row[m] is None for m in metrics)]
    for row in null_filled:
        for m in metrics:
            if row[m] is None:
                row[m] = 0.0
    if null_filled:
        print(f"数据清洗：{len(null_filled)} 个市场存在空值指标，已用 0 填充")
    # 含超界百分比伪值的市场整体剔除：集中度/退货率等超过 100% 属平台统计伪值，不做参考
    excluded_indices = {
        index for index, row in enumerate(rows)
        if any(
            row.get(m) is not None and metrics[m].get("format") == "percent" and row[m] > 100
            for m in metrics
        )
    }
    if excluded_indices:
        print(f"数据清洗：剔除 {len(excluded_indices)} 个含超界百分比伪值的市场")
        rows = [row for index, row in enumerate(rows) if index not in excluded_indices]
    match_market_categories(rows, category_index)
    assign_market_areas(rows)
    metric_labels = {key: spec.get("label", key) for key, spec in metrics.items()}
    # 每个一级类目各自一套口径：筛选阈值、分位、CRITIC 权重、四象限、标签全部本区自算
    area_rows: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        area_rows.setdefault(row["area_key"], []).append(row)
    areas: list[dict[str, Any]] = []
    scored_rows: list[dict[str, Any]] = []
    screened_rows: list[tuple[dict[str, Any], str]] = []
    def decorate(stats_set: dict[str, dict[str, float]]) -> dict[str, dict[str, Any]]:
        """给统计结果补上 label/format，前端与 /api/benchmarks 用同一种结构。"""
        return {
            metric: {
                "label": metrics[metric].get("label", metric),
                "direction": metrics[metric].get("direction", "positive"),
                "format": metrics[metric].get("format", "number"),
                "stats": stats,
            }
            for metric, stats in stats_set.items()
        }

    for key, members in area_rows.items():
        area_analysis = score_partition(members, metrics, metric_labels)
        first = members[0]
        area = {
            "key": key,
            "name": first["area_name"],
            "locale": first["area_locale"],
            "market_count": len(area_analysis["survivors"]),
            "screened_out": area_analysis["summary"]["screened_out"],
            "summary": area_analysis["summary"],
            "critic": area_analysis["critic"],
            "benchmarks": decorate(area_analysis["benchmarks"]),
            "full_benchmarks": decorate(area_analysis["full_benchmarks"]),
        }
        areas.append(area)
        scored_rows.extend(area_analysis["survivors"])
        screened_rows.extend(area_analysis["screened"])
    areas.sort(key=lambda item: (-item["market_count"], item["name"]))
    # 默认展示区：家居口径保持不变；没有家居时退回市场数最多的类目
    default_area = next((a for a in areas if a["key"] == DEFAULT_AREA_ID), areas[0])
    analysis_summary = dict(default_area["summary"])
    analysis_summary["areas"] = [
        {"key": a["key"], "name": a["name"], "locale": a["locale"], "market_count": a["market_count"],
         "screened_out": a["screened_out"]}
        for a in areas
    ]
    analysis_summary["area_key"] = default_area["key"]
    analysis_summary["area_name"] = default_area["name"]
    analysis_summary["areas_total"] = sum(a["market_count"] for a in areas)
    analysis_summary["null_filled_markets"] = len(null_filled)
    analysis_summary["excluded_invalid_markets"] = len(excluded_indices)
    analysis_summary["area_root_excluded"] = sum(1 for row in rows if row.get("area_root"))
    analysis_summary["category_id"] = None
    analysis_summary["category_name"] = "全部类目" if len(areas) > 1 else (default_area["name"] or "未标记类目")
    benchmarks = {metric: spec["stats"] for metric, spec in default_area["benchmarks"].items()}
    full_benchmarks = {metric: spec["stats"] for metric, spec in default_area["full_benchmarks"].items()}
    critic = default_area["critic"]
    rows = scored_rows
    if screened_rows:
        print(f"第一层筛选：筛掉 {len(screened_rows)} 个（月总销量 < P25 / 商品或品牌集中度 > P75），已记录到看板")
    db = Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
        DROP TABLE IF EXISTS markets;
        DROP TABLE IF EXISTS benchmarks;
        DROP TABLE IF EXISTS market_benchmark;
        DROP TABLE IF EXISTS market_scored;
        DROP TABLE IF EXISTS market_percentiles;
        DROP TABLE IF EXISTS decision_thresholds;
        DROP TABLE IF EXISTS market_decisions;
        DROP TABLE IF EXISTS market_classifications;
        DROP TABLE IF EXISTS analysis_summary;
        DROP TABLE IF EXISTS classification_summary;
        DROP TABLE IF EXISTS screened_markets;
        DROP TABLE IF EXISTS critic;
        DROP TABLE IF EXISTS market_areas;
        CREATE TABLE markets (id INTEGER PRIMARY KEY, category_id TEXT NOT NULL, category_name TEXT NOT NULL, area_key TEXT NOT NULL DEFAULT '', area_name TEXT NOT NULL DEFAULT '', area_locale TEXT NOT NULL DEFAULT '', market_id TEXT NOT NULL, market_path TEXT NOT NULL, market_locale_path TEXT NOT NULL, market_name TEXT NOT NULL, values_json TEXT NOT NULL, ranks_json TEXT NOT NULL);
        CREATE TABLE market_areas (area_key TEXT PRIMARY KEY, area_name TEXT NOT NULL, area_locale TEXT NOT NULL, market_count INTEGER NOT NULL, payload_json TEXT NOT NULL);
        CREATE TABLE benchmarks (stage TEXT NOT NULL, metric TEXT NOT NULL, label TEXT NOT NULL, direction TEXT NOT NULL, value_format TEXT NOT NULL, stats_json TEXT NOT NULL, PRIMARY KEY (stage, metric));
        CREATE TABLE market_benchmark (
            metric TEXT PRIMARY KEY, label TEXT NOT NULL, direction TEXT NOT NULL,
            sample_count INTEGER NOT NULL, mean REAL NOT NULL, p0 REAL NOT NULL,
            p25 REAL NOT NULL, p50 REAL NOT NULL, p75 REAL NOT NULL, p100 REAL NOT NULL
        );
        CREATE TABLE market_percentiles (
            market_id INTEGER NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL,
            percentile REAL NOT NULL,
            PRIMARY KEY (market_id, metric),
            FOREIGN KEY (market_id) REFERENCES markets(id)
        );
        CREATE TABLE market_classifications (
            market_id INTEGER PRIMARY KEY, region TEXT NOT NULL, region_label TEXT NOT NULL,
            segment TEXT NOT NULL, description TEXT NOT NULL, formula TEXT NOT NULL,
            matched INTEGER NOT NULL, vetoed INTEGER NOT NULL, tags_json TEXT NOT NULL,
            missing_metrics_json TEXT NOT NULL, x REAL NOT NULL, y REAL NOT NULL,
            FOREIGN KEY (market_id) REFERENCES markets(id)
        );
        CREATE TABLE classification_summary (id INTEGER PRIMARY KEY CHECK (id = 1), summary_json TEXT NOT NULL);
        CREATE TABLE screened_markets (id INTEGER PRIMARY KEY, market_id TEXT NOT NULL, market_name TEXT NOT NULL, market_path TEXT NOT NULL, market_locale_path TEXT NOT NULL, area_key TEXT NOT NULL DEFAULT '', area_name TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL, values_json TEXT NOT NULL);
        CREATE TABLE critic (id INTEGER PRIMARY KEY CHECK (id = 1), critic_json TEXT NOT NULL);
        """)
        for row in rows:
            values = {m: row.get(m) for m in metrics}
            cursor = conn.execute("INSERT INTO markets(category_id, category_name, area_key, area_name, area_locale, market_id, market_path, market_locale_path, market_name, values_json, ranks_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (row["category_id"], row["category_name"], row["area_key"], row["area_name"], row["area_locale"], row["market_id"], row["market_path"], row["market_locale_path"], row["market_name"], json.dumps(values), row["ranks"]))
            ranks = json.loads(row["ranks"])
            for metric, value in values.items():
                if value is not None and metric in ranks:
                    conn.execute(
                        "INSERT INTO market_percentiles(market_id, metric, value, percentile) VALUES (?, ?, ?, ?)",
                        (cursor.lastrowid, metric, value, ranks[metric]),
                    )
            decision = row["decision"]
            conn.execute(
                """INSERT INTO market_classifications(
                    market_id, region, region_label, segment, description, formula,
                    matched, vetoed, tags_json, missing_metrics_json, x, y
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cursor.lastrowid, decision["region"], decision["region_label"], decision["segment"],
                    decision["description"], decision["formula"], int(decision["matched"]),
                    int(decision["vetoed"]), json.dumps(decision["tags"], ensure_ascii=False),
                    json.dumps(decision["missing_metrics"], ensure_ascii=False),
                    decision["x"], decision["y"],
                ),
            )
        for row, reason in screened_rows:
            values = {m: row.get(m) for m in metrics}
            conn.execute(
                "INSERT INTO screened_markets(market_id, market_name, market_path, market_locale_path, area_key, area_name, reason, values_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (row["market_id"], row["market_name"], row["market_path"], row["market_locale_path"], row["area_key"], row["area_name"], reason, json.dumps(values, ensure_ascii=False)),
            )
        for stage, stats_set in (("screened", benchmarks), ("full", full_benchmarks)):
            for metric, stats in stats_set.items():
                conn.execute("INSERT INTO benchmarks(stage, metric, label, direction, value_format, stats_json) VALUES (?, ?, ?, ?, ?, ?)", (stage, metric, metrics[metric].get("label", metric), metrics[metric].get("direction", "positive"), metrics[metric].get("format", "number"), json.dumps(stats)))
        for metric, stats in benchmarks.items():
            conn.execute(
                "INSERT INTO market_benchmark(metric, label, direction, sample_count, mean, p0, p25, p50, p75, p100) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (metric, metrics[metric].get("label", metric), metrics[metric].get("direction", "positive"), stats["count"], stats["mean"], stats["p0"], stats["p25"], stats["p50"], stats["p75"], stats["p100"]),
            )
        conn.execute("INSERT INTO classification_summary(id, summary_json) VALUES (1, ?)", (json.dumps(analysis_summary, ensure_ascii=False),))
        conn.execute("INSERT INTO critic(id, critic_json) VALUES (1, ?)", (json.dumps(critic, ensure_ascii=False),))
        for area in areas:
            conn.execute(
                "INSERT INTO market_areas(area_key, area_name, area_locale, market_count, payload_json) VALUES (?, ?, ?, ?, ?)",
                (area["key"], area["name"], area["locale"], area["market_count"], json.dumps(area, ensure_ascii=False)),
            )
        conn.commit()
    if scored_output:
        output = Path(scored_output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            columns = ["category_id", "category_name", "area_key", "area_name", "market_id", "market_path", "market_locale_path", "market_name", *metrics.keys(), "ranks", "region", "region_label", "segment", "formula", "tags", "vetoed", "missing_metrics"]
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                exported = {key: row.get(key) for key in ["market_id", "market_path", "market_locale_path", "market_name", *metrics.keys(), "ranks"]}
                exported.update({"category_id": row.get("category_id") or "", "category_name": row.get("category_name") or ""})
                exported.update({"area_key": row.get("area_key") or "", "area_name": row.get("area_name") or ""})
                exported.update({
                    "region": row["decision"]["region"], "region_label": row["decision"]["region_label"],
                    "segment": row["decision"]["segment"], "formula": row["decision"]["formula"],
                    "tags": json.dumps(row["decision"]["tags"], ensure_ascii=False),
                    "vetoed": row["decision"]["vetoed"],
                    "missing_metrics": json.dumps(row["decision"]["missing_metrics"], ensure_ascii=False),
                })
                writer.writerow(exported)
    print(f"已处理 {len(areas)} 个市场区、{len(rows)} 个市场，写入 {db_path}；空值填充 {analysis_summary['null_filled_markets']} 个；剔除异常市场 {analysis_summary['excluded_invalid_markets']} 个；第一层筛掉 {len(screened_rows)} 个")


PRODUCT_METRICS = {
    "price": {"label": "价格", "format": "currency"},
    "rating": {"label": "星级", "format": "number"},
    "review_count": {"label": "评分数", "format": "number"},
    "monthly_sales": {"label": "月销量", "format": "number"},
    "revenue": {"label": "月销售额", "format": "currency"},
    "profit": {"label": "毛利率", "format": "percent"},
    "bsr_rank": {"label": "大类BSR", "format": "number"},
    "sellers": {"label": "卖家数", "format": "number"},
    "variations": {"label": "变体数", "format": "number"},
}
PRODUCT_FIELDS = {
    "asin": "asin",
    "title": "title",
    "brand": "brand",
    "seller_name": "sellerName",
    "seller_type": "sellerType",
    "fba": "fba",
    "available_date": "availableDate",
    "available_days": "availableDays",
    "image_url": "imageUrl",
}
PRODUCT_FIELD_ALIASES = {
    "price": ("price", "buyBoxPrice", "listingPrice"),
    "profit": ("profit", "fbaProfit"),
    "rating": ("rating",),
    "review_count": ("reviews", "reviewCount"),
    "monthly_sales": ("totalUnits", "units", "amzUnit"),
    "revenue": ("totalAmount", "amount"),
    "bsr_rank": ("bsrRank",),
    "sellers": ("sellers",),
    "variations": ("variations",),
    "margin_pct": ("margin", "profitRate"),
}


PRODUCT_METRIC_SOURCE = {"review_count": "reviews", "monthly_sales": "totalUnits", "revenue": "totalAmount", "bsr_rank": "bsrRank"}


def _epoch_to_date(value: Any) -> str | None:
    """把毫秒/秒时间戳或日期字符串统一转成 YYYY-MM-DD。"""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        try:
            stamp = float(value)
            if stamp > 1e11:
                stamp /= 1000
            return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return None
    text = str(value).strip()[:10]
    try:
        datetime.strptime(text, "%Y-%m-%d")
        return text
    except ValueError:
        return None


def collect_products(config_path: str, market: dict[str, str], csv_output: str, max_pages: int = 0, fetcher: Any = None) -> int:
    """按页抓取一个细分市场的全部商品，追加写入 CSV。fetcher 可注入浏览器内抓取函数。"""
    config = load_json(config_path)
    pcfg = config.get("products") or {}
    request_cfg = dict(pcfg.get("request") or {})
    if not request_cfg.get("url"):
        raise ValueError("配置缺少 products.request.url，请先完成卖家精灵会话验证")

    def default_fetcher(url: str, body: dict[str, Any]) -> Any:
        return request_json({**request_cfg, "url": url, "method": "POST", "json_body": body})

    fetch = fetcher or default_fetcher
    page_size = int(pcfg.get("page_size", 60))
    throttle = pcfg.get("throttle") or {"min_seconds": 2, "max_seconds": 3.5}
    body_template = dict(pcfg.get("body") or {})
    columns = ["market_id", "market_name", "market_locale_path", *PRODUCT_FIELDS.keys(), *PRODUCT_METRICS.keys(), "fetched_at"]
    destination = Path(csv_output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    exists = destination.exists() and destination.stat().st_size > 0
    market_cap = 2000
    total = None
    page = 1
    written = 0
    fetched_at = datetime.now(timezone.utc).isoformat()
    market_name = market["name"]
    market_locale = market.get("locale_path", "")
    with destination.open("a" if exists else "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        if not exists:
            writer.writeheader()
        while not max_pages or page <= max_pages:
            body = dict(body_template)
            body["nodeIdPaths"] = [market["id"]]
            body["page"] = page
            body["size"] = page_size
            payload = fetch(request_cfg["url"], body)
            data = payload.get("data") or {}
            product_rows = data.get("items") or [] if isinstance(data, dict) else []
            if total is None and isinstance(data, dict):
                total = number(data.get("total"))
            if not product_rows:
                break
            if page == 1:
                sample = product_rows[0]
                market_name = (sample.get("nodeLabelName") or "").strip() or market_name
                market_locale = (sample.get("nodeLabelLocale") or "").strip() or market_locale
                print(f"  市场名称：{market_name}（{market_locale}）", flush=True)
            page_written = 0
            for raw in product_rows:
                record = {
                    "market_id": market["id"],
                    "market_name": (raw.get("nodeLabelName") or "").strip() or market_name,
                    "market_locale_path": (raw.get("nodeLabelLocale") or "").strip() or market_locale,
                    "fetched_at": fetched_at,
                }
                for key, source in PRODUCT_FIELDS.items():
                    value = raw.get(source)
                    if key == "available_date":
                        value = _epoch_to_date(value)
                    record[key] = value
                for metric in PRODUCT_METRICS:
                    aliases = PRODUCT_FIELD_ALIASES.get(metric, (PRODUCT_METRIC_SOURCE.get(metric, metric),))
                    value = None
                    for alias in aliases:
                        value = raw.get(alias)
                        if value not in (None, ""):
                            break
                    record[metric] = number(value) if metric not in () else value
                price_value = number(record.get("price"))
                profit_value = number(record.get("profit"))
                record["price"] = price_value
                record["profit"] = profit_value
                record["margin_pct"] = profit_value
                writer.writerow({key: record.get(key) for key in columns})
                written += 1
                page_written += 1
            handle.flush()
            print(f"  第 {page} 页写入 {page_written} 条，累计 {written}/{int(total) if total else '?'}", flush=True)
            if written >= market_cap:
                print(f"  已达单市场上限 {market_cap} 条，停止翻页。", flush=True)
                break
            if total is not None and written >= int(total):
                break
            time.sleep(random.uniform(float(throttle.get("min_seconds", 2)), float(throttle.get("max_seconds", 3.5))))
            page += 1
    if written == 0:
        raise RuntimeError(f"商品接口返回 0 条：{market['name']}")
    return written


def process_products(db_path: str, csv_path: str) -> None:
    """读取商品 CSV，按细分市场重建商品表，并计算指标统计与四象限/新品/利润标签。"""
    rows = read_csv(csv_path)
    markets: dict[str, dict[str, Any]] = {}
    products: dict[str, list[dict[str, Any]]] = {}
    for raw in rows:
        market_id = raw.get("market_id") or ""
        if not market_id:
            continue
        markets.setdefault(market_id, {
            "market_id": market_id, "market_name": raw.get("market_name") or "",
            "market_locale_path": raw.get("market_locale_path") or "",
            "fetched_at": raw.get("fetched_at") or "", "product_count": 0,
        })
        # 首行可能是占位名（等于 market_id）或空串，后续行若带真实名称就补上
        info = markets[market_id]
        cand_name = (raw.get("market_name") or "").strip()
        if cand_name and cand_name != market_id and info["market_name"].strip() in ("", market_id):
            info["market_name"] = cand_name
        cand_locale = (raw.get("market_locale_path") or "").strip()
        if cand_locale and not info["market_locale_path"].strip():
            info["market_locale_path"] = cand_locale
        if not info["fetched_at"] and raw.get("fetched_at"):
            info["fetched_at"] = raw["fetched_at"]
        record = {key: raw.get(key) for key in PRODUCT_FIELDS}
        record["available_days"] = number(raw.get("available_days"))
        record["available_date"] = _epoch_to_date(raw.get("available_date"))
        for metric in PRODUCT_METRICS:
            record[metric] = number(raw.get(metric))
        # 零销量商品直接剔除：无销售记录的商品不参与分析
        if (record.get("monthly_sales") or 0) <= 0:
            continue
        products.setdefault(market_id, []).append(record)
    db = Path(db_path)
    db.parent.mkdir(parents=True, exist_ok=True)
    today = date.today()
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
        DROP TABLE IF EXISTS products;
        DROP TABLE IF EXISTS product_markets;
        DROP TABLE IF EXISTS product_stats;
        DROP TABLE IF EXISTS product_quadrant_stats;
        CREATE TABLE product_markets (market_id TEXT PRIMARY KEY, market_name TEXT, market_locale_path TEXT, fetched_at TEXT, product_count INTEGER);
        CREATE TABLE products (id INTEGER PRIMARY KEY, market_id TEXT NOT NULL, asin TEXT, title TEXT, brand TEXT, seller_name TEXT, seller_type TEXT, fba TEXT, available_date TEXT, available_days REAL, image_url TEXT, quadrant TEXT, is_new INTEGER, price_tag TEXT, margin_tag TEXT, price REAL, rating REAL, review_count REAL, monthly_sales REAL, revenue REAL, profit REAL, bsr_rank REAL, sellers REAL, variations REAL);
        CREATE TABLE product_stats (market_id TEXT, metric TEXT, label TEXT, format TEXT, count INTEGER, mean REAL, p0 REAL, p25 REAL, p50 REAL, p75 REAL, p100 REAL, PRIMARY KEY (market_id, metric));
        CREATE TABLE product_quadrant_stats (market_id TEXT, quadrant TEXT, cnt INTEGER, new_cnt INTEGER, PRIMARY KEY (market_id, quadrant));
        """)
        for market_id, info in markets.items():
            product_list = products.get(market_id, [])
            info["product_count"] = len(product_list)
            sales_list = sorted(p["monthly_sales"] for p in product_list if p["monthly_sales"] is not None)
            review_list = sorted(p["review_count"] for p in product_list if p["review_count"] is not None)
            margin_list = sorted(p["profit"] for p in product_list if p["profit"] is not None)
            price_list = sorted(p["price"] for p in product_list if p["price"] is not None)
            m_p25 = percentile(margin_list, 25) if margin_list else None
            m_p50 = percentile(margin_list, 50) if margin_list else None
            m_p75 = percentile(margin_list, 75) if margin_list else None
            price_p25 = percentile(price_list, 25) if price_list else None
            price_p75 = percentile(price_list, 75) if price_list else None
            p50_sales = percentile(sales_list, 50) if sales_list else None
            p50_review = percentile(review_list, 50) if review_list else None
            quadrant_counts: dict[str, dict[str, int]] = {}
            new_count = 0
            for item in product_list:
                sales, reviews = item["monthly_sales"], item["review_count"]
                sales_high = sales is not None and p50_sales is not None and sales > p50_sales
                reviews_high = reviews is not None and p50_review is not None and reviews > p50_review
                if sales_high and reviews_high:
                    quadrant = "统治者"
                elif sales_high:
                    quadrant = "破局者"
                elif reviews_high:
                    quadrant = "衰退者"
                else:
                    quadrant = "炮灰"
                price_value = item.get("price")
                margin_value = item.get("profit")
                if price_value is None or price_p75 is None:
                    price_tag = None
                elif price_value > price_p75:
                    price_tag = "高价"
                elif price_value < price_p25:
                    price_tag = "低价"
                else:
                    price_tag = "中间价格"
                if margin_value is None or m_p75 is None:
                    margin_tag = None
                elif margin_value > m_p75:
                    margin_tag = "高毛利"
                elif margin_value < m_p25:
                    margin_tag = "低毛利"
                else:
                    margin_tag = "中等"
                item["quadrant"] = quadrant
                item["price_tag"] = price_tag
                item["margin_tag"] = margin_tag
                new_flag = 0
                days_value = number(item.get("available_days"))
                if days_value is not None:
                    new_flag = 1 if days_value <= 183 else 0
                else:
                    try:
                        new_flag = 1 if (today - datetime.strptime(_epoch_to_date(item["available_date"]) or "", "%Y-%m-%d").date()).days <= 183 else 0
                    except Exception:
                        new_flag = 0
                item["is_new"] = new_flag
                new_count += item["is_new"]
                qbucket = quadrant_counts.setdefault(quadrant, {"cnt": 0, "new_cnt": 0})
                qbucket["cnt"] += 1
                qbucket["new_cnt"] += item["is_new"]
            conn.execute(
                "INSERT INTO product_markets(market_id, market_name, market_locale_path, fetched_at, product_count) VALUES (?, ?, ?, ?, ?)",
                (market_id, info["market_name"], info["market_locale_path"], info["fetched_at"], info["product_count"]),
            )
            for item in product_list:
                conn.execute(
                    """INSERT INTO products(market_id, asin, title, brand, seller_name, seller_type, fba, available_date, available_days, image_url, quadrant, is_new, price_tag, margin_tag, price, rating, review_count, monthly_sales, revenue, profit, bsr_rank, sellers, variations)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (market_id, item["asin"], item["title"], item["brand"], item["seller_name"], item["seller_type"], item["fba"], item["available_date"], item["available_days"], item.get("image_url"), item["quadrant"], item["is_new"], item["price_tag"], item["margin_tag"], item["price"], item["rating"], item["review_count"], item["monthly_sales"], item["revenue"], item["profit"], item["bsr_rank"], item["sellers"], item["variations"]),
                )
            for metric, spec in PRODUCT_METRICS.items():
                values = sorted(item[metric] for item in product_list if item[metric] is not None)
                if not values:
                    continue
                conn.execute(
                    """INSERT INTO product_stats(market_id, metric, label, format, count, mean, p0, p25, p50, p75, p100)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        market_id, metric, spec["label"], spec["format"], len(values),
                        sum(values) / len(values),
                        percentile(values, 0) or 0, percentile(values, 25) or 0,
                        percentile(values, 50) or 0, percentile(values, 75) or 0,
                        percentile(values, 100) or 0,
                    ),
                )
            for quadrant, bucket in quadrant_counts.items():
                conn.execute(
                    "INSERT INTO product_quadrant_stats(market_id, quadrant, cnt, new_cnt) VALUES (?, ?, ?, ?)",
                    (market_id, quadrant, bucket["cnt"], bucket["new_cnt"]),
                )
        for market_id, info in markets.items():
            conn.execute("""UPDATE product_markets SET
                market_name = CASE
                    WHEN product_markets.market_name IS NULL
                      OR TRIM(product_markets.market_name) = ''
                      OR TRIM(product_markets.market_name) = product_markets.market_id
                    THEN COALESCE((SELECT m.market_name FROM markets m WHERE m.market_id = product_markets.market_id), product_markets.market_name)
                    ELSE product_markets.market_name END,
                market_locale_path = COALESCE(NULLIF(product_markets.market_locale_path, ''), (SELECT m.market_locale_path FROM markets m WHERE m.market_id = product_markets.market_id))""",
                )
        conn.commit()
    print(f"商品统计完成：{len(markets)} 个细分市场、{sum(m['product_count'] for m in markets.values())} 个商品，写入 {db_path}")


def demo(output: str) -> None:
    random.seed(42)
    names = ["Pillow", "Kitchen Storage", "Bedding", "Bath Towels", "Wall Decor", "Table Lamps", "Cookware", "Rugs", "Desk Organizers", "Curtains", "Dining Chairs", "Closet Organizers"]
    rows = []
    for i in range(96):
        base = random.lognormvariate(9.1, 0.75)
        rows.append({"category_id": "1055398", "category_name": "Home & Kitchen（演示）", "market_name": f"{random.choice(names)} {i + 1:02d}", "monthly_sales": round(base), "avg_monthly_sales": round(base / random.uniform(8, 28)), "product_count": round(random.lognormvariate(7, 0.7)), "avg_review_count": round(random.lognormvariate(5.2, 0.45)), "concentration": round(random.uniform(18, 83), 1), "return_rate": round(random.uniform(2.2, 14.5), 1), "gross_margin": round(random.uniform(18, 54), 1)})
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=["category_id", "category_name", "market_name", *DEFAULT_METRICS.keys()])
        writer.writeheader(); writer.writerows(rows)
    print(f"已生成 {len(rows)} 条演示数据：{output}")


def api_payload(db_path: str, path: str, query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if path == "/api/analysis":
            summary_row = conn.execute("SELECT summary_json FROM classification_summary WHERE id = 1").fetchone()
            if not summary_row:
                return 404, {"error": "尚未生成分析结果，请先运行 process"}
            full_summary = json.loads(summary_row[0])
            areas = [
                {"key": row[0], "name": row[1], "locale": row[2], "market_count": row[3],
                 "screened_out": json.loads(row[4]).get("screened_out", 0)}
                for row in conn.execute("SELECT area_key, area_name, area_locale, market_count, payload_json FROM market_areas ORDER BY market_count DESC, area_name")
            ]
            area_key = (query.get("area") or [""])[0].strip()
            area_row = None
            if area_key:
                area_row = conn.execute(
                    "SELECT payload_json FROM market_areas WHERE area_key = ?", (area_key,)
                ).fetchone()
                if not area_row:
                    return 404, {"error": f"未知市场区：{area_key}"}
                payload = json.loads(area_row[0])
                summary = {**payload["summary"]}
                critic = payload.get("critic")
                benchmarks = payload.get("benchmarks") or {}
                full_benchmarks = payload.get("full_benchmarks") or {}
                summary["category_name"] = payload["name"]
                summary["area_key"] = payload["key"]
                summary["area_name"] = payload["name"]
            else:
                critic_row = conn.execute("SELECT critic_json FROM critic WHERE id = 1").fetchone()
                summary = full_summary
                critic = json.loads(critic_row[0]) if critic_row else None
                benchmarks = {
                    row[0]: {"label": row[1], "direction": row[2], "format": row[3], "stats": json.loads(row[4])}
                    for row in conn.execute("SELECT metric, label, direction, value_format, stats_json FROM benchmarks WHERE stage = 'screened'")
                }
                full_benchmarks = {
                    row[0]: {"label": row[1], "direction": row[2], "format": row[3], "stats": json.loads(row[4])}
                    for row in conn.execute("SELECT metric, label, direction, value_format, stats_json FROM benchmarks WHERE stage = 'full'")
                }
            summary["areas"] = areas
            rules = [
                {
                    "region": quadrant["region"], "region_label": quadrant["region_label"],
                    "segment": quadrant["segment"], "formula": quadrant["formula"],
                    "description": quadrant["description"],
                }
                for quadrant in QUADRANTS
            ]
            return 200, {
                "summary": summary,
                "areas": areas,
                "rules": rules,
                "tag_rules": TAG_RULES,
                "critic": critic,
                "benchmarks": benchmarks,
                "full_benchmarks": full_benchmarks,
            }
        if path == "/api/market_zone":
            # 对外接口：输入细分市场名称 → 属于哪个市场区（一级类目）、落在哪个分区（四象限）
            name = (query.get("name") or [""])[0].strip()
            if not name:
                return 400, {"error": "缺少 name 参数（细分市场名称、路径片段或 market_id）"}
            try:
                limit = min(max(1, int((query.get("limit") or ["10"])[0])), 50)
            except ValueError:
                limit = 10
            needle = f"%{name}%"
            sql = """SELECT m.market_id, m.market_name, m.market_path, m.market_locale_path,
                        m.area_key, m.area_name,
                        c.region, c.region_label, c.segment, c.formula, c.x, c.y, c.vetoed, c.tags_json,
                        json_extract(m.values_json, '$.monthly_sales'),
                        json_extract(m.values_json, '$.avg_price'),
                        json_extract(m.values_json, '$.product_count'),
                        json_extract(m.values_json, '$.avg_review_count'),
                        json_extract(m.values_json, '$.return_rate'),
                        json_extract(m.values_json, '$.gross_margin')
                    FROM markets m JOIN market_classifications c ON c.market_id = m.id
                    WHERE m.market_name = ? OR m.market_name LIKE ? OR m.market_locale_path LIKE ?
                       OR m.market_id = ? OR m.market_path LIKE ?
                    ORDER BY CASE WHEN m.market_name = ? THEN 0 WHEN m.market_name LIKE ? THEN 1 ELSE 2 END,
                        CASE c.region WHEN 'blue_ocean' THEN 0 WHEN 'niche' THEN 1
                            WHEN 'red_ocean' THEN 2 WHEN 'dead_sea' THEN 3 ELSE 4 END,
                        m.market_name LIMIT ?"""
            params = [name, needle, needle, name, needle, name, name, limit]
            rows = conn.execute(sql, params).fetchall()
            exact_rows = [r for r in rows if r[1] == name]
            match_type = "exact" if exact_rows else "fuzzy"
            final = exact_rows if exact_rows else rows
            metrics_keys = ("monthly_sales", "avg_price", "product_count",
                            "avg_review_count", "return_rate", "gross_margin")
            items = []
            for r in final:
                item = {
                    "market_id": r[0], "market_name": r[1], "market_path": r[2],
                    "market_locale_path": r[3],
                    "area_key": r[4], "area_name": r[5],
                    "region": r[6], "region_label": r[7], "segment": r[8],
                    "formula": r[9], "x": r[10], "y": r[11], "vetoed": bool(r[12]),
                    "tags": json.loads(r[13] or "[]"),
                    "metrics": {k: r[14 + i] for i, k in enumerate(metrics_keys)},
                }
                items.append(item)
            # 附上涉及到的市场区概览（该区的四象限分布），方便调用方给上下文
            area_payloads = {
                row[0]: json.loads(row[1])
                for row in conn.execute("SELECT area_key, payload_json FROM market_areas")
            }
            area_context = {}
            for key in dict.fromkeys(i["area_key"] for i in items):
                area = area_payloads.get(key) or {}
                summary = area.get("summary") or {}
                area_context[key] = {
                    "area_key": key,
                    "name": area.get("name") or "",
                    "locale": area.get("locale") or "",
                    "market_count": area.get("market_count"),
                    "region_counts": summary.get("region_counts", {}),
                }
            return 200, {
                "query": name, "match_type": match_type,
                "total": len(items), "items": items, "area_context": area_context,
                "note": "region 为四象限分区（blue_ocean 蓝海 / niche 利基 / red_ocean 红海 / dead_sea 死海），"
                        "坐标与分区均按所属市场区（一级类目）内部分布计算",
            }
        if path == "/api/areas":
            rows = conn.execute(
                """SELECT m.area_key, MAX(m.area_name), MAX(m.area_locale),
                          COUNT(*) AS total,
                          SUM(CASE WHEN c.market_id IS NOT NULL THEN 1 ELSE 0 END) AS classified
                   FROM markets m LEFT JOIN market_classifications c ON c.market_id = m.id
                   GROUP BY m.area_key
                   ORDER BY total DESC, m.area_name"""
            ).fetchall()
            payloads = {
                row[0]: json.loads(row[1])
                for row in conn.execute("SELECT area_key, payload_json FROM market_areas")
            }
            items = []
            for row in rows:
                area = payloads.get(row[0]) or {}
                summary = area.get("summary") or {}
                bench = area.get("benchmarks") or {}
                # 兼容两种存档结构：{metric: {label, format, stats}} 或 {metric: {p50, ...}}
                p50 = {}
                for metric, spec in bench.items():
                    stats = spec.get("stats") if isinstance(spec, dict) and "stats" in spec else spec
                    p50[metric] = (stats or {}).get("p50")
                items.append({
                    "key": row[0], "name": row[1], "locale": row[2],
                    "market_count": row[3], "classified": row[4],
                    "screened_out": summary.get("screened_out", 0),
                    "region_counts": summary.get("region_counts", {}),
                    "p50": p50,
                })
            return 200, {"items": items, "total": len(items)}
        if path == "/api/scatter":
            area_key = (query.get("area") or [""])[0].strip()
            sql = """SELECT m.id, m.market_name, c.x, c.y, c.region, c.region_label
                FROM markets m JOIN market_classifications c ON c.market_id = m.id
                WHERE c.matched = 1"""
            params: list[Any] = []
            if area_key:
                sql += " AND m.area_key = ?"
                params.append(area_key)
            items = conn.execute(sql, params).fetchall()
            return 200, {"items": [{
                "id": row[0], "market_name": row[1], "x": row[2], "y": row[3],
                "region": row[4], "region_label": row[5],
            } for row in items], "total": len(items)}
        if path == "/api/products/overview":
            try:
                items = conn.execute(
                    """SELECT p.market_id,
                              COALESCE(NULLIF(p.market_name, ''), NULLIF(p.market_name, p.market_id), m.market_name) AS market_name,
                              COALESCE(NULLIF(p.market_locale_path, ''), m.market_locale_path) AS market_locale_path,
                              p.product_count, p.fetched_at
                    FROM product_markets p LEFT JOIN markets m ON m.market_id = p.market_id
                    ORDER BY p.market_name"""
                ).fetchall()
            except sqlite3.OperationalError:
                items = []
            return 200, {"items": [{
                "market_id": row[0], "market_name": row[1], "market_locale_path": row[2],
                "product_count": row[3], "fetched_at": row[4],
            } for row in items], "total": len(items)}
        if path == "/api/products/stats":
            market_id = (query.get("market_id") or [""])[0]
            try:
                market = conn.execute("SELECT market_name, market_locale_path, product_count, fetched_at FROM product_markets WHERE market_id = ?", (market_id,)).fetchone()
                stats = conn.execute("SELECT metric, label, format, count, mean, p0, p25, p50, p75, p100 FROM product_stats WHERE market_id = ? ORDER BY rowid", (market_id,)).fetchall()
                quadrants = conn.execute("SELECT quadrant, cnt, new_cnt FROM product_quadrant_stats WHERE market_id = ?", (market_id,)).fetchall()
            except sqlite3.OperationalError:
                market, stats, quadrants = None, [], []
            if not market:
                return 404, {"error": "未找到该细分市场的商品数据"}
            return 200, {
                "market": {"market_id": market_id, "market_name": market[0], "market_locale_path": market[1], "product_count": market[2], "fetched_at": market[3]},
                "stats": [{"metric": row[0], "label": row[1], "format": row[2], "count": row[3], "mean": row[4], "p0": row[5], "p25": row[6], "p50": row[7], "p75": row[8], "p100": row[9]} for row in stats],
                "quadrants": [{"quadrant": row[0], "cnt": row[1], "new_cnt": row[2]} for row in quadrants],
            }
        if path == "/api/products/list":
            market_id = (query.get("market_id") or [""])[0]
            quadrant = (query.get("quadrant") or [""])[0]
            limit = min(int((query.get("limit") or ["500"])[0]), 2000)
            sql = """SELECT asin, title, brand, seller_name, seller_type, fba, available_date, available_days, image_url, quadrant, is_new, price_tag, margin_tag,
                     price, rating, review_count, monthly_sales, revenue, profit, bsr_rank, sellers, variations
                     FROM products WHERE market_id = ?"""
            params: list[Any] = [market_id]
            if quadrant:
                sql += " AND quadrant = ?"
                params.append(quadrant)
            sql += " ORDER BY monthly_sales DESC LIMIT ?"
            params.append(limit)
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []
            return 200, {"items": [{
                "asin": row[0], "title": row[1], "brand": row[2], "seller_name": row[3], "seller_type": row[4],
                "fba": row[5], "available_date": row[6], "available_days": row[7], "image_url": row[8], "quadrant": row[9], "is_new": row[10], "price_tag": row[11], "margin_tag": row[12],
                "price": row[13], "rating": row[14], "review_count": row[15], "monthly_sales": row[16],
                "revenue": row[17], "profit": row[18], "bsr_rank": row[19], "sellers": row[20], "variations": row[21],
            } for row in rows], "total": len(rows)}
        if path == "/api/benchmarks":
            items = []
            full_items = []
            for row in conn.execute("SELECT metric, label, direction, value_format, stats_json, stage FROM benchmarks ORDER BY rowid"):
                entry = {"metric": row[0], "label": row[1], "direction": row[2], "format": row[3], "stats": json.loads(row[4])}
                (full_items if row[5] == "full" else items).append(entry)
            return 200, {"items": items, "full_items": full_items}
        if path == "/api/markets":
            search = (query.get("search") or [""])[0].lower()
            zone = (query.get("zone") or [""])[0]
            segment = (query.get("segment") or [""])[0]
            area_key = (query.get("area") or [""])[0].strip()
            try:
                offset = max(0, int((query.get("offset") or ["0"])[0]))
                limit = min(max(0, int((query.get("limit") or ["200"])[0])), 2000)
            except ValueError:
                offset, limit = 0, 200
            needle = f"%{search}%"
            where = ["(lower(m.market_name) LIKE ? OR lower(m.market_path) LIKE ? OR lower(m.market_locale_path) LIKE ? OR lower(m.market_id) LIKE ?)"]
            params: list[Any] = [needle, needle, needle, needle]
            if zone:
                where.append("c.region = ?")
                params.append(zone)
            if segment:
                where.append("c.segment = ?")
                params.append(segment)
            if area_key:
                where.append("m.area_key = ?")
                params.append(area_key)
            where_sql = " AND ".join(where)
            region_order = "CASE c.region WHEN 'blue_ocean' THEN 0 WHEN 'niche' THEN 1 WHEN 'red_ocean' THEN 2 WHEN 'dead_sea' THEN 3 ELSE 4 END"
            total = conn.execute(
                f"SELECT COUNT(*) FROM markets m JOIN market_classifications c ON c.market_id = m.id WHERE {where_sql}", params
            ).fetchone()[0]
            rows = conn.execute(
                f"""SELECT m.id, m.market_id, m.market_name, m.market_path, m.market_locale_path,
                    c.region, c.region_label, c.segment, c.vetoed, m.area_key, m.area_name
                FROM markets m JOIN market_classifications c ON c.market_id = m.id
                WHERE {where_sql}
                ORDER BY {region_order}, c.segment, m.market_name, m.market_path LIMIT ? OFFSET ?""",
                [*params, limit, offset],
            ).fetchall()
            return 200, {
                "items": [{
                    "id": row[0], "market_id": row[1], "market_name": row[2],
                    "market_path": row[3], "market_locale_path": row[4],
                    "region": row[5], "region_label": row[6], "segment": row[7], "vetoed": bool(row[8]),
                    "area_key": row[9], "area_name": row[10],
                } for row in rows],
                "total": total, "offset": offset, "limit": limit,
            }
        if path == "/api/screened":
            search = (query.get("search") or [""])[0].lower()
            area_key = (query.get("area") or [""])[0].strip()
            needle = f"%{search}%"
            sql = """SELECT market_name, market_path, market_locale_path, reason, values_json, area_name
                FROM screened_markets
                WHERE (lower(market_name) LIKE ? OR lower(market_path) LIKE ? OR lower(market_locale_path) LIKE ?)"""
            params: list[Any] = [needle, needle, needle]
            if area_key:
                sql += " AND area_key = ?"
                params.append(area_key)
            sql += " ORDER BY reason, market_name LIMIT 1000"
            items = conn.execute(sql, params).fetchall()
            return 200, {"items": [{
                "market_name": row[0], "market_path": row[1], "market_locale_path": row[2],
                "reason": row[3], "values": json.loads(row[4]), "area_name": row[5],
            } for row in items], "total": len(items)}
        if path.startswith("/api/market/"):
            market_id = path.rsplit("/", 1)[-1]
            row = conn.execute("SELECT id, category_id, category_name, market_id, market_path, market_locale_path, market_name, values_json, ranks_json, area_key, area_name FROM markets WHERE id = ?", (market_id,)).fetchone()
            if not row:
                return 404, {"error": "市场不存在"}
            decision = conn.execute("""SELECT region, region_label, segment, description, formula,
                matched, vetoed, tags_json, missing_metrics_json, x, y
                FROM market_classifications WHERE market_id = ?""", (market_id,)).fetchone()
            decision_json = None
            if decision:
                decision_json = {
                    "region": decision[0], "region_label": decision[1], "segment": decision[2],
                    "description": decision[3], "formula": decision[4], "matched": bool(decision[5]),
                    "vetoed": bool(decision[6]), "tags": json.loads(decision[7]),
                    "missing_metrics": json.loads(decision[8]),
                    "x": decision[9], "y": decision[10],
                }
            return 200, {
                "id": row[0], "category_id": row[1], "category_name": row[2],
                "market_id": row[3], "market_path": row[4], "market_locale_path": row[5],
                "market_name": row[6], "values": json.loads(row[7]),
                "ranks": json.loads(row[8]),
                "area_key": row[9], "area_name": row[10],
                "decision": decision_json,
            }
    return 404, {"error": "路径不存在"}


def serve(
    db_path: str,
    host: str,
    port: int,
    config_path: str | None = None,
    categories_file: str | None = None,
) -> None:
    # 看板进程会按需懒加载 deepdive / scenario_ai / ali1688 等同目录模块；
    # 用 python -I（隔离模式）启动时脚本目录不在 sys.path，这里统一补上。
    # _vendor 是项目本地依赖目录（anthropic / playwright），运行时 Python 被刷新后包不会丢
    for extra in (ROOT / "_vendor", ROOT):
        p = str(extra)
        if p not in sys.path:
            sys.path.insert(0, p)

    # ---------- 卖家精灵登录窗口（CDP 常驻浏览器） ----------
    LOGIN_PORT = 9333
    LOGIN_URL = "https://www.sellersprite.com/v3/keyword-reverse"

    def cdp_alive(timeout: float = 2.5) -> bool:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{LOGIN_PORT}/json/version")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status == 200
        except Exception:  # noqa: BLE001
            return False

    def kill_stale_login_chrome() -> None:
        """CDP 挂死但进程还占着 login-profile 时，先清掉再重启（该窗口就是登录专用窗口）。"""
        ps = (
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            "Where-Object { $_.CommandLine -like '*login-profile*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=30)
        except Exception:  # noqa: BLE001
            pass

    def launch_login_browser() -> tuple[bool, str]:
        """弹出卖家精灵登录窗口；返回 (是否成功, 消息)。"""
        if not cdp_alive():
            kill_stale_login_chrome()
            exe = None
            for cand in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                         r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
                if Path(cand).exists():
                    exe = cand
                    break
            if not exe:
                return False, "本机没有找到 Chrome，请手动打开卖家精灵登录"
            profile = Path(db_path).resolve().parent / "login-profile"
            profile.mkdir(parents=True, exist_ok=True)
            args = [exe, f"--remote-debugging-port={LOGIN_PORT}", f"--user-data-dir={profile}",
                    "--no-first-run", "--no-default-browser-check",
                    "--disable-blink-features=AutomationControlled", LOGIN_URL]
            try:
                subprocess.Popen(args, close_fds=True)
            except Exception as exc:  # noqa: BLE001
                return False, f"启动浏览器失败：{exc}"
            for _ in range(25):
                time.sleep(0.8)
                if cdp_alive():
                    return True, "登录窗口已打开"
            return False, "浏览器已启动但调试端口未就绪，请直接在窗口中操作"
        # 已在跑：直接开一个新标签到登录页
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{LOGIN_PORT}/json/new?{urllib.parse.urlencode({'url': LOGIN_URL})}",
                method="PUT")
            with urllib.request.urlopen(req, timeout=8):
                pass
            return True, "登录窗口已打开（新标签页）"
        except Exception as exc:  # noqa: BLE001
            return False, f"打开标签页失败：{exc}"

    def export_cookie_from_browser() -> tuple[str, str]:
        """通过 CDP 从登录窗口导出 Cookie（node 脚本），返回 (cookie, 错误消息)。"""
        node = shutil.which("node")
        if not node:
            return "", "本机没有 node，无法自动导出 Cookie；请手动更新 config.json 的 Cookie"
        script = ROOT / "scripts" / "cdp_cookies.mjs"
        if not script.exists():
            return "", "缺少 scripts/cdp_cookies.mjs"
        try:
            proc = subprocess.run([node, str(script)], cwd=str(ROOT),
                                  capture_output=True, timeout=45, text=True)
        except subprocess.TimeoutExpired:
            return "", "导出 Cookie 超时（浏览器调试端口无响应）"
        cookie_file = Path(db_path).resolve().parent / "_sellersprite_cookie.txt"
        if cookie_file.exists():
            cookie = cookie_file.read_text(encoding="utf-8").strip()
            if cookie:
                return cookie, ""
        return "", (proc.stderr or proc.stdout or "导出 Cookie 失败").strip()[:200]

    def test_login(cookie: str) -> bool:
        """用候选 Cookie 请求一个需要登录态的接口，判断是否有效。"""
        body = json.dumps({"marketId": 1, "page": 1, "size": 20, "monthName": "bsr_sales_nearly",
                           "selectType": "2", "filterSub": False, "weightUnit": "g",
                           "order": {"field": "total_sales", "desc": True},
                           "nodeIdPaths": ["1055398"], "nodeIdPath": "1055398"}).encode("utf-8")
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
                   "Accept": "application/json", "Content-Type": "application/json",
                   "X-Requested-With": "XMLHttpRequest", "Cookie": cookie,
                   "Referer": "https://www.sellersprite.com/v2/market-research"}
        req = urllib.request.Request("https://www.sellersprite.com/v3/api/market-summary/monthly-list",
                                     data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if "json" not in ctype.lower():
                    return False
                payload = json.loads(resp.read().decode("utf-8-sig"))
                return payload.get("code") == "OK"
        except Exception:  # noqa: BLE001
            return False

    def sync_cookie_to_config(cookie: str) -> None:
        """把浏览器里导出的新 Cookie 写回 config.json 的两处请求头。"""
        if not config_path or not Path(config_path).exists():
            return
        try:
            cfg = load_json(config_path)
            cfg.setdefault("request", {}).setdefault("headers", {})["Cookie"] = cookie
            cfg.setdefault("products", {}).setdefault("request", {}).setdefault("headers", {})["Cookie"] = cookie
            Path(config_path).write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except (json.JSONDecodeError, OSError):
            pass

    def build_plan_payload(asin: str, refresh_ai: bool, collect: bool, with_listing: bool = True) -> tuple[int, dict[str, Any]]:
        """对外接口：输入 ASIN → 组装完整运营计划（数据缺失时自动采集）。

        with_listing=True 时同时调用 AI 写 Listing，一步返回全部功能。
        """
        asin = asin.strip().upper()
        data_dir = Path(db_path).resolve().parent
        dd_file = data_dir / "deepdive" / f"{asin}.json"
        dd: dict[str, Any] = {}
        if dd_file.exists():
            try:
                dd = json.loads(dd_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                dd = {}
        collected_now = False
        collect_error = None
        if collect and not (dd.get("seed") or {}).get("asin"):
            with deepdive_lock:
                if deepdive_state.get("status") == "running":
                    return 409, {"error": f"正在采集 {deepdive_state.get('asin')}，请稍后重试",
                                 "retry_after_seconds": 30}
                deepdive_state.update({"status": "running", "asin": asin})
            try:
                import deepdive as _dd
                config, _ = public_config()
                cookie = ""
                try:
                    cookie = str(config.get("request", {}).get("headers", {}).get("Cookie", ""))
                except (AttributeError, TypeError):
                    cookie = ""
                result = _dd.collect_deepdive(
                    asin, data_dir / "deepdive", cookie=cookie, with_reviews=True,
                    db_path=db_path, review_dir=data_dir / "amazon-reviews",
                    ss_reviews_dir=data_dir / "ss_reviews")
                if result.get("error"):
                    collect_error = result["error"]
                else:
                    dd = result
                    collected_now = True
            except Exception as exc:  # noqa: BLE001
                collect_error = str(exc)
            finally:
                with deepdive_lock:
                    deepdive_state.update({"status": "done", "asin": asin})
        seed = dd.get("seed") or {}
        if not seed.get("asin"):
            return 404, {"error": f"无法获取 {asin} 的数据",
                         "collect_error": collect_error,
                         "hint": "采集需要有效的卖家精灵会话；登录态过期时请在看板运营计划里点「打开登录窗口」重新登录"}

        def _f(value: Any) -> float | None:
            try:
                n = float(value)
                return n if n == n else None
            except (TypeError, ValueError):
                return None

        # ---- 商品：优先本地商品库，新商品用深挖 seed ----
        product: dict[str, Any] | None = None
        market_meta: dict[str, Any] = {}
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    """SELECT p.*, m.market_name, m.market_path, m.market_locale_path, m.area_name
                       FROM products p LEFT JOIN markets m ON m.market_id = p.market_id
                       WHERE upper(p.asin)=? LIMIT 1""", (asin,)).fetchone()
                if row:
                    product = dict(row)
                    mr = conn.execute("SELECT * FROM product_markets WHERE market_id=?",
                                      (product.get("market_id"),)).fetchone()
                    market_meta = dict(mr) if mr else {}
        except sqlite3.Error:
            product = None
        if product:
            product_out = {
                "asin": asin, "title": product.get("title"), "brand": product.get("brand"),
                "price": _f(product.get("price")), "rating": _f(product.get("rating")),
                "review_count": _f(product.get("review_count")),
                "monthly_sales": _f(product.get("monthly_sales")),
                "revenue": _f(product.get("revenue")), "profit_margin_pct": _f(product.get("profit")),
                "bsr_rank": _f(product.get("bsr_rank")),
                "available_days": _f(product.get("available_days")),
                "variations": _f(product.get("variations")),
                "seller_type": product.get("seller_type"),
                "source": "local_db",
            }
        else:
            product_out = {
                "asin": asin, "title": seed.get("title"), "brand": seed.get("brand"),
                "price": _f(seed.get("price")), "rating": _f(seed.get("rating")),
                "review_count": _f(seed.get("reviews")), "monthly_sales": _f(seed.get("sales")),
                "revenue": _f(seed.get("revenue")), "profit_margin_pct": _f(seed.get("profit")),
                "bsr_rank": _f(seed.get("bsr")), "available_days": _f(seed.get("available_days")),
                "variations": _f(seed.get("variations")), "seller_type": seed.get("seller_type"),
                "source": "deepdive_seed",
            }

        # ---- 市场与竞品群落 ----
        community = dd.get("community") or []
        competitors = sorted(
            [c for c in community if c.get("asin") and c.get("asin") != asin],
            key=lambda c: -(_f(c.get("sales")) or 0))
        st = dd.get("stats") or {}
        market_out = {
            "node_id_path": seed.get("nodeIdPath"),
            "node_label": seed.get("node_label"),
            "node_label_cn": seed.get("node_label_cn"),
            "market_name": product.get("market_name") if product else None,
            "market_locale_path": product.get("market_locale_path") if product else None,
            "area_name": product.get("area_name") if product else None,
            "community_size": st.get("community_size") or len(community),
            "community_sales": st.get("community_sales"),
            "seed_share_pct": st.get("seed_share"),
            "price_min": st.get("price_min"), "price_max": st.get("price_max"),
            "leader": st.get("leader"),
        }
        competitor_list = [{
            "asin": c.get("asin"), "title": c.get("title"), "brand": c.get("brand"),
            "price": _f(c.get("price")), "rating": _f(c.get("rating")),
            "reviews": _f(c.get("reviews")), "monthly_sales": _f(c.get("sales")),
            "available_days": _f(c.get("available_days")), "fba_fee": _f(c.get("fba")),
            "image": c.get("image"),
        } for c in competitors[:20]]

        # ---- 评论：本品 + 有评论数据的同款竞品合并归纳 ----
        reviews_out = None
        try:
            import review_summary as _rs
            peers = []
            for c in competitors:
                a = (c.get("asin") or "").upper()
                if a and (data_dir / "ss_reviews" / f"{a}.json").exists():
                    peers.append(a)
                if len(peers) >= 6:
                    break
            title_hint = product_out.get("title") or ""
            reviews_out = _rs.build_for_asins([asin] + peers, title_hint=title_hint)
        except Exception as exc:  # noqa: BLE001
            reviews_out = {"error": str(exc)}

        # ---- 关键词反查（需要卖家精灵登录态；失败不阻断整个计划）----
        keywords_out = None
        try:
            import keyword_reverse as _kr
            keywords_out = _kr.get(asin, asin_title=product_out.get("title") or "")
        except Exception as exc:  # noqa: BLE001
            keywords_out = {"error": str(exc)}
        kw_needs_login = bool(keywords_out and keywords_out.get("error"))

        # ---- 场景 / 人群 / 定向（AI，结果缓存）----
        scenario_file = data_dir / "scenario_ai" / f"{asin}.json"
        scenario_out = None
        if scenario_file.exists() and not refresh_ai:
            try:
                scenario_out = json.loads(scenario_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                scenario_out = None
        if not scenario_out:
            try:
                import scenario_ai as _sa
                card = _sa.build_fact_card(db_path, asin, deepdive_dir=data_dir / "deepdive")
                scenario_out = _sa.analyze(card)
                scenario_out["asin"] = asin
                scenario_out["fact_card"] = card
                scenario_out["generated_at"] = datetime.now(timezone.utc).isoformat()
                scenario_file.parent.mkdir(parents=True, exist_ok=True)
                scenario_file.write_text(json.dumps(scenario_out, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                scenario_out = {"error": str(exc)}

        # ---- 定价参考：市场分位优先，缺失时用竞品群落价格分位 ----
        price_band = None
        try:
            if product and product.get("market_id"):
                with closing(sqlite3.connect(db_path)) as conn:
                    row = conn.execute(
                        "SELECT p25, p50, p75 FROM product_stats WHERE market_id=? AND metric='price'",
                        (product.get("market_id"),)).fetchone()
                if row:
                    price_band = {"p25": row[0], "p50": row[1], "p75": row[2], "source": "market_product_stats"}
            if price_band is None:
                prices = sorted(p for p in (_f(c.get("price")) for c in community) if p)
                if prices:
                    import statistics as _stat
                    def pct(p: float) -> float:
                        k = (len(prices) - 1) * p / 100
                        lo, hi = int(k), min(int(k) + 1, len(prices) - 1)
                        return prices[lo] + (prices[hi] - prices[lo]) * (k - lo)
                    price_band = {"p25": round(pct(25), 2), "p50": round(pct(50), 2),
                                  "p75": round(pct(75), 2), "source": "community_prices"}
        except sqlite3.Error:
            pass
        pricing_out = {
            "price_band": price_band,
            "list_price": product_out.get("price"),
            "suggested_range": None,
        }
        if price_band and price_band.get("p25") is not None:
            pricing_out["suggested_range"] = {
                "floor": price_band["p25"], "median": price_band["p50"], "ceiling": price_band["p75"],
                "note": "新品建议落在 P25-P50 之间起步，有差异化卖点可上探 P75",
            }
        # 价格带分布（按月销量加权）：竞品落在哪些价格区间、各占多少销量
        if community:
            pts = [(_f(c.get("price")), _f(c.get("sales")) or 0) for c in community]
            pts = [(p, s) for p, s in pts if p and p > 0]
            if pts:
                lo = min(p for p, _ in pts)
                hi = max(p for p, _ in pts)
                raw_w = max((hi - lo) / 4, 1)
                width = next((x for x in (1, 2, 3, 5, 10, 20, 25, 50, 100) if x >= raw_w),
                             math.ceil(raw_w))
                start = math.floor(lo / width) * width
                total_s = sum(s for _, s in pts) or 1
                bands = []
                a = start
                while a < hi:
                    in_b = [(p, s) for p, s in pts if a <= p < a + width]
                    b_sales = sum(s for _, s in in_b)
                    if in_b:
                        bands.append({
                            "range": f"${a}-${a + width}", "count": len(in_b),
                            "sales": round(b_sales),
                            "sales_pct": round(b_sales * 100 / total_s),
                        })
                    a += width
                pricing_out["price_bands_weighted"] = bands

        # ---- 渠道决策：四维需求验证 + 平台特征（从看板逻辑移植）----
        unit_price = product_out.get("price") or (price_band or {}).get("p50") or 0
        margin_pct = product_out.get("profit_margin_pct")
        margin = (margin_pct / 100) if margin_pct and margin_pct > 3 else None
        margin_note = None
        if margin is None:
            margin = 0.25
            margin_note = "本地没有该商品毛利率，按类目常见 25% 估算"
        title_lower = ((product_out.get("title") or "") + " " + (market_out.get("node_label") or "")).lower()
        feats = {
            "standard": bool(__import__("re").search(r"cover|罩|rack|架|organizer|收纳|storage|holder|tool|滤|filter|配件", title_lower)),
            "visual": bool(__import__("re").search(r"装饰|摆件|花瓶|挂饰|ornament|decor|vase|wreath|art|画|灯|light", title_lower)),
            "high_price": unit_price >= 60,
            "low_price": 0 < unit_price < 25,
            "bulky": bool(__import__("re").search(r"furniture|家具|sofa|沙发|table|桌|chair|椅|bed|床|mat|垫|cabinet|柜", title_lower)),
            "seasonal": bool(__import__("re").search(r"圣诞|christmas|halloween|万圣|节日|holiday|party|派对|礼物|gift", title_lower)),
        }
        rev = keywords_out if keywords_out and not keywords_out.get("error") else None
        d1_search = rev.get("total_search_sum") if rev else None
        dedup: list[dict[str, Any]] = []
        seen_fp: set[str] = set()
        for c in community:
            fp = f"{c.get('brand') or ''}|{c.get('reviews')}|{c.get('variant_count')}"
            if fp in seen_fp:
                continue
            seen_fp.add(fp)
            dedup.append(c)
        top20 = sorted(dedup, key=lambda c: -(_f(c.get("sales")) or 0))[:20]
        top20_sales = sum(_f(c.get("sales")) or 0 for c in top20)
        d2_pass = top20_sales >= 5000
        all_sales = sum(_f(c.get("sales")) or 0 for c in dedup)
        top3 = sorted(dedup, key=lambda c: -(_f(c.get("sales")) or 0))[:3]
        cr3_brand = 0.0
        if all_sales > 0:
            brand_sales: dict[str, float] = {}
            for c in dedup:
                b = c.get("brand") or "?"
                brand_sales[b] = brand_sales.get(b, 0) + (_f(c.get("sales")) or 0)
            cr3_brand = sum(sorted(brand_sales.values(), reverse=True)[:3]) * 100 / all_sales
        new_in_top = sum(1 for c in sorted(
            (c for c in dedup if _f(c.get("bsr")) is not None), key=lambda c: _f(c.get("bsr")))[:100]
            if (_f(c.get("available_days")) or 9999) <= 183)
        d3_pass = cr3_brand <= 60 and new_in_top >= 3
        kw_acos = rev.get("kw_acos_data") if rev else None
        d4_pass = None
        ok_words = 0
        if kw_acos and margin:
            rows_ok = 0
            for k in kw_acos:
                cvr = (_f(k.get("cvr")) or 0) / 100
                bid = _f(k.get("bid"))
                a = bid / (cvr * unit_price) if bid and cvr and unit_price else None
                if a is not None and a <= margin * 0.8:
                    rows_ok += 1
            ok_words = rows_ok
            d4_pass = rows_ok > 0
        elif margin and unit_price:
            d4_pass = None
        gates = {
            "d1_search_volume": {"value": d1_search, "pass": (d1_search or 0) >= 20000 if d1_search else None,
                                 "threshold": "月搜索量合计 ≥ 20000（反查全部词加总）"},
            "d2_market_size": {"value": round(top20_sales), "pass": d2_pass,
                               "threshold": "同节点 Top20 竞品月销合计 ≥ 5000"},
            "d3_concentration": {"cr3_brand_pct": round(cr3_brand, 1), "new_in_bsr_top100": new_in_top,
                                 "pass": d3_pass, "threshold": "品牌 CR3 ≤ 60% 且 BSR 前 100 里新品 ≥ 3 个"},
            "d4_ads_cost": {"investable_words": ok_words or None, "pass": d4_pass,
                            "threshold": "存在 ACOS ≤ 毛利率×80% 的可投关键词"},
        }
        passed = sum(1 for g in gates.values() if g.get("pass") is True)
        demand_ok = all(g.get("pass") is True for g in gates.values())
        demand_marginal = passed >= 2
        can_direct_sell = bool(feats["standard"] and demand_ok)
        test_first = (not can_direct_sell) and demand_marginal
        m_p50_sales = None
        try:
            if product and product.get("market_id"):
                with closing(sqlite3.connect(db_path)) as conn:
                    row = conn.execute(
                        "SELECT p50 FROM product_stats WHERE market_id=? AND metric='monthly_sales'",
                        (product.get("market_id"),)).fetchone()
                m_p50_sales = row[0] if row else None
        except sqlite3.Error:
            m_p50_sales = None
        if m_p50_sales is None and community:
            sales_sorted = sorted(_f(c.get("sales")) or 0 for c in community)
            m_p50_sales = sales_sorted[len(sales_sorted) // 2] if sales_sorted else 0
        est_daily = (m_p50_sales or 0) * 0.05 / 30
        test_qty = max(20, math.ceil(est_daily * 30 * 1.2 / 10) * 10)
        direct_qty = max(50, math.ceil(est_daily * 60 * 1.2 / 50) * 50)
        if can_direct_sell:
            recommendation = "平台直接卖（亚马逊）"
        elif test_first:
            recommendation = "小批量测试（先测试需求再放大）"
        else:
            recommendation = "暂不建议进场（四维验证通过不足，需求或竞争结构不支持）"
        decision_out = {
            "unit_price": unit_price, "margin_ratio": margin, "margin_note": margin_note,
            "product_features": feats,
            "gates": gates, "gates_passed": passed,
            "recommendation": recommendation,
            "can_direct_sell": can_direct_sell, "test_first": test_first,
            "test_quantity": test_qty, "direct_quantity": direct_qty,
            "note": "首批量为按市场 P50 销量 5% 新品份额的估算；第六步手动填 SKU 成本后得到精确利润",
        }

        # ---- AI 写 Listing（标题 + 五点 + 后台搜索词）----
        listing_out = None
        if with_listing:
            listing_out = _build_listing_result(asin, refresh=refresh_ai)

        return 200, {
            "asin": asin,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "data_source": {
                "product": product_out.get("source"),
                "deepdive_fetched_at": dd.get("fetched_at"),
                "collected_now": collected_now,
                "collect_error": collect_error,
                "keyword_needs_login": kw_needs_login,
            },
            "product": product_out,
            "market": market_out,
            "competitors": competitor_list,
            "reviews": reviews_out,
            "keywords": keywords_out,
            "scenario": scenario_out,
            "pricing": pricing_out,
            "listing": listing_out,
            "decision": decision_out,
        }

    def _build_listing_result(asin: str, refresh: bool = False) -> dict[str, Any]:
        """组装 Listing AI 的 brief 并调用模型，返回结果；失败返回 {"error": ...}。"""
        data_dir = Path(db_path).resolve().parent
        cache_file = data_dir / "listing_ai" / f"{asin}.json"
        if not refresh and cache_file.exists():
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
        try:
            dd = {}
            dd_file = data_dir / "deepdive" / f"{asin}.json"
            if dd_file.exists():
                try:
                    dd = json.loads(dd_file.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    dd = {}
            seed = dd.get("seed") or {}
            with closing(sqlite3.connect(db_path)) as conn:
                row = conn.execute(
                    """SELECT p.title, p.price, p.rating, p.review_count, m.market_name,
                              m.market_locale_path
                       FROM products p LEFT JOIN markets m ON m.market_id = p.market_id
                       WHERE upper(p.asin)=? LIMIT 1""", (asin,)).fetchone()
            if row:
                own_title, own_price, own_rating, own_reviews, market_name, market_locale = row
            else:
                own_title = seed.get("title")
                own_price = seed.get("price")
                own_rating = seed.get("rating")
                own_reviews = seed.get("reviews")
                market_name = (seed.get("node_label") or "").split(":")[-1] or None
                market_locale = seed.get("node_label_cn")
            comp_titles = []
            for c in sorted(dd.get("community") or [],
                            key=lambda x: -float(x.get("sales") or 0)):
                t = (c.get("title") or "").strip()
                if t and c.get("asin") != asin:
                    comp_titles.append({"title": t[:200], "price": c.get("price"),
                                        "sales": c.get("sales")})
                if len(comp_titles) >= 15:
                    break
            own_listing = None
            lst_file = data_dir / "listing_cache" / f"{asin}.json"
            if lst_file.exists():
                try:
                    lst = json.loads(lst_file.read_text(encoding="utf-8"))
                    own_listing = {"title": (lst.get("title") or "")[:250],
                                   "bullets": [b[:300] for b in (lst.get("bullets") or [])[:7]]}
                except (json.JSONDecodeError, OSError):
                    own_listing = None
            review_themes = None
            try:
                import review_summary as _rsmod
                peers = []
                for c in dd.get("community") or []:
                    a = (c.get("asin") or "").upper()
                    if a and a != asin and (data_dir / "ss_reviews" / f"{a}.json").exists():
                        peers.append(a)
                    if len(peers) >= 6:
                        break
                review_themes = _rsmod.build_for_asins(
                    [asin] + peers, title_hint=own_title or "")
            except Exception as exc:  # noqa: BLE001
                review_themes = {"error": str(exc)}
            keywords = None
            try:
                import keyword_reverse as _kr
                keywords = _kr.get(asin, asin_title=own_title or "")
            except Exception as exc:  # noqa: BLE001
                keywords = {"error": str(exc)}
            kw_core = []
            if keywords and not keywords.get("error"):
                for k in (keywords.get("core_keywords") or [])[:10]:
                    kw_core.append({"keyword": k.get("keyword"),
                                    "searches": k.get("searches") or k.get("monthly_search")})
            brief = {
                "product": {"asin": asin, "title": own_title, "price": own_price,
                            "rating": own_rating, "review_count": own_reviews,
                            "market_name": market_name, "market_locale_path": market_locale},
                "competitor_titles": comp_titles,
                "own_listing_current": own_listing,
                "review_themes": {
                    "neg_rate": review_themes.get("neg_rate") if isinstance(review_themes, dict) else None,
                    "pains": (review_themes.get("pains") or [])[:5] if isinstance(review_themes, dict) else [],
                    "gains": (review_themes.get("gains") or [])[:5] if isinstance(review_themes, dict) else [],
                },
                "keywords": {"total_search_sum": keywords.get("total_search_sum") if keywords else None,
                             "core": kw_core},
            }
            import scenario_ai as _sa
            result = _sa.write_listing(brief)
            result["asin"] = asin
            result["brief"] = brief
            result["generated_at"] = datetime.now(timezone.utc).isoformat()
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            return result
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}

    job_lock = threading.Lock()
    job_state: dict[str, Any] = {"status": "idle"}
    categories_cache = Path(categories_file) if categories_file else Path(db_path).resolve().parent / "categories.json"
    deepdive_dir = Path(db_path).resolve().parent / "deepdive"
    deepdive_lock = threading.Lock()
    deepdive_state: dict[str, Any] = {"status": "idle", "asin": None}
    # 评论汇总按 ASIN 集合缓存，避免每次重绘都重新分类 + 翻译
    _review_summary_cache: dict[str, Any] = {}

    def public_config() -> tuple[dict[str, Any], bool]:
        if not config_path or not Path(config_path).exists():
            return {}, False
        config = load_json(config_path)
        return config, market_endpoint_configured(config) and authentication_configured(config)

    def category_sync_enabled(config: dict[str, Any]) -> bool:
        url = str(config.get("category_tree", {}).get("request", {}).get("url", ""))
        return bool(url and "example.invalid" not in url)

    def update_job(**changes: Any) -> None:
        with job_lock:
            job_state.update(changes)

    def run_collection(category_id: str, max_pages: int) -> None:
        temp_db: Path | None = None
        try:
            config, _ = public_config()
            options = category_options(config, str(categories_cache))
            category = next(item for item in options if item["id"] == category_id)
            digest = hashlib.sha256(category_id.encode("utf-8")).hexdigest()[:10]
            data_dir = Path(db_path).resolve().parent
            raw_path = data_dir / f"raw_{digest}.csv"
            scored_path = data_dir / f"scored_{digest}.csv"
            temp_db = data_dir / f"markets_{digest}.next.db"
            update_job(status="running", stage="collecting", category=category, page=0, rows=0, error=None)
            collect(
                config_path or "",
                str(raw_path),
                max_pages,
                category_id,
                str(categories_cache),
                overwrite=True,
                progress=lambda state: update_job(status="running", stage="collecting", category=category, **state),
            )
            update_job(status="running", stage="processing", category=category)
            process(str(raw_path), str(temp_db), str(scored_path), config.get("metrics"), config.get("analysis"), str(categories_cache))
            with closing(sqlite3.connect(temp_db)) as source, closing(sqlite3.connect(db_path)) as destination:
                source.backup(destination)
            summary_status, summary_payload = api_payload(db_path, "/api/analysis", {})
            update_job(status="completed", stage="completed", category=category, summary=summary_payload.get("summary") if summary_status == 200 else None)
        except Exception as exc:
            update_job(status="failed", stage="failed", error=str(exc))
        finally:
            if temp_db and temp_db.exists():
                temp_db.unlink()

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            # 供外部平台（网页端）跨域调用
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:  # noqa: N802
            # 跨域预检（外部平台网页端调用）
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "86400")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            # 优雅退出：只允许本机调用。用于重启时关掉旧进程，
            # 避免每改一次代码就多留一个端口在跑。
            if parsed.path == "/api/shutdown":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self.send_json(403, {"error": "只允许本机调用"}); return
                self.send_json(200, {"ok": True, "port": getattr(self, "port_ref", None)})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if parsed.path == "/api/categories":
                config, enabled = public_config()
                endpoint_configured = market_endpoint_configured(config)
                auth_configured = authentication_configured(config)
                sync_enabled = category_sync_enabled(config)
                options = category_options(config, str(categories_cache))
                cached = load_json(categories_cache) if categories_cache.exists() else {}
                summary_status, summary_payload = api_payload(db_path, "/api/analysis", {})
                current_summary = summary_payload.get("summary") if summary_status == 200 else None
                if not sync_enabled and not categories_cache.exists():
                    message = "请先抓取卖家精灵类目弹窗的 XHR，并配置 category_tree.request"
                elif sync_enabled and not categories_cache.exists():
                    message = "类目接口已配置，请先同步类目结构"
                elif not endpoint_configured:
                    message = "类目已就绪；抓取市场数据前还需配置市场列表接口"
                elif not auth_configured and current_summary and current_summary.get("market_count"):
                    message = (
                        f"已从登录页面导入 {current_summary['market_count']} 条真实市场数据；"
                        "再次自动抓取需导入 monthly-list 请求的 cURL 鉴权"
                    )
                elif not auth_configured:
                    message = "市场列表接口已识别；请先登录卖家精灵并导入该 XHR 的 cURL 鉴权"
                else:
                    message = f"已加载 {len(options)} 个类目节点"
                self.send_json(200, {
                    "items": options,
                    "nodes": cached.get("nodes", []),
                    "synced_at": cached.get("synced_at"),
                    "sync_enabled": sync_enabled,
                    "collection_enabled": enabled,
                    "endpoint_configured": endpoint_configured,
                    "auth_configured": auth_configured,
                    "enabled": enabled,
                    "current": current_summary,
                    "message": message,
                })
                return
            if parsed.path == "/api/sku/get":
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                sku_file = Path(db_path).resolve().parent / "sku_inputs.json"
                store: dict[str, Any] = {}
                if sku_file.exists():
                    try:
                        store = json.loads(sku_file.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        store = {}
                self.send_json(200, {"asin": asin, "sku": store.get(asin),
                                      "skus": (store.get(asin) or {}).get("skus") or []})
                return
            if parsed.path == "/api/product_lookup":
                # 按 ASIN（或标题片段）找商品，返回 ASIN + market_id，用于直接打开运营计划
                q = (urllib.parse.parse_qs(parsed.query).get("q") or [""])[0].strip()
                if not q:
                    self.send_json(400, {"error": "缺少 q"}); return
                with closing(sqlite3.connect(db_path)) as conn:
                    conn.row_factory = sqlite3.Row
                    if len(q) == 10 and q.upper().isalnum():
                        rows = conn.execute(
                            """SELECT asin, title, brand, price, monthly_sales, market_id, image_url
                               FROM products WHERE upper(asin)=? LIMIT 1""", (q.upper(),)).fetchall()
                    else:
                        like = f"%{q}%"
                        rows = conn.execute(
                            """SELECT asin, title, brand, price, monthly_sales, market_id, image_url
                               FROM products WHERE title LIKE ? OR brand LIKE ?
                               ORDER BY monthly_sales DESC LIMIT 20""", (like, like)).fetchall()
                    items = [dict(r) for r in rows]
                    if items:
                        mids = {r["market_id"] for r in items if r.get("market_id")}
                        name_map: dict[str, str] = {}
                        if mids:
                            ph = ",".join("?" * len(mids))
                            for m in conn.execute(
                                    f"SELECT market_id, market_name FROM product_markets WHERE market_id IN ({ph})",
                                    list(mids)):
                                name_map[m[0]] = m[1]
                        for it in items:
                            it["market_name"] = name_map.get(it.get("market_id"), "")
                self.send_json(200, {"items": items, "count": len(items), "query": q})
                return
            if parsed.path == "/api/family":
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                asins = [a.strip().upper() for a in
                         (urllib.parse.parse_qs(parsed.query).get("asins") or [""])[0].split(",") if a.strip()]
                targets = list(dict.fromkeys([asin] + asins)) if asin or asins else []
                if not targets:
                    self.send_json(400, {"error": "缺少 asin"}); return
                with closing(sqlite3.connect(db_path)) as conn:
                    conn.row_factory = sqlite3.Row
                    placeholders = ",".join("?" * len(targets))
                    rows = conn.execute(
                        f"""SELECT asin, title, brand, image_url, price, rating, review_count,
                                   monthly_sales, revenue, profit, available_days, variations,
                                   market_id
                            FROM products WHERE upper(asin) IN ({placeholders})""",
                        targets).fetchall()
                    items = [dict(r) for r in rows]
                    # 补市场名（来自 product_markets）
                    if items:
                        mids = {r["market_id"] for r in items if r.get("market_id")}
                        name_map: dict[str, str] = {}
                        if mids:
                            ph = ",".join("?" * len(mids))
                            for m in conn.execute(
                                    f"SELECT market_id, market_name FROM product_markets WHERE market_id IN ({ph})",
                                    list(mids)):
                                name_map[m[0]] = m[1]
                        for it in items:
                            it["market_name"] = name_map.get(it.get("market_id"), "")
                self.send_json(200, {"items": items, "count": len(items), "requested": targets})
                return
            if parsed.path == "/api/new_product_qty":
                market_id = (urllib.parse.parse_qs(parsed.query).get("market_id") or [""])[0]
                refresh = (urllib.parse.parse_qs(parsed.query).get("refresh") or ["0"])[0] == "1"
                if not market_id:
                    self.send_json(400, {"error": "缺少 market_id"}); return
                try:
                    import new_product_qty
                    # 先查缓存：命中就直接返回，不碰浏览器（连接 CDP 要 1 秒多）
                    _rc = (Path(db_path).resolve().parent / "traffic_cache"
                           / f"_result_{market_id.replace(':', '_')}.json")
                    if not refresh and _rc.exists():
                        _age = (time.time() - _rc.stat().st_mtime) / 3600
                        if _age < 24:
                            try:
                                _cached = json.loads(_rc.read_text(encoding="utf-8"))
                                _cached["_cached"] = True
                                self.send_json(200, _cached)
                                return
                            except (json.JSONDecodeError, OSError):
                                pass

                    import ss_session
                    from playwright.sync_api import sync_playwright
                    if not ss_session.cdp_alive():
                        ss_session.ensure_browser()
                    with sync_playwright() as p:
                        browser, ctx, page = ss_session.connect(p)
                        if "sellersprite" not in page.url:
                            page.goto("https://www.sellersprite.com/v3/reversing",
                                      wait_until="domcontentloaded", timeout=60000)
                            page.wait_for_timeout(3000)
                        result = new_product_qty.compute(market_id, page, refresh=refresh)
                    self.send_json(200, result)
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/keyword_reverse":
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                refresh = (urllib.parse.parse_qs(parsed.query).get("refresh") or ["0"])[0] == "1"
                title = (urllib.parse.parse_qs(parsed.query).get("title") or [""])[0]
                if not asin:
                    self.send_json(400, {"error": "缺少 asin"}); return
                try:
                    import keyword_reverse
                    # 没传标题就从商品库补
                    if not title:
                        with closing(sqlite3.connect(db_path)) as conn:
                            row = conn.execute(
                                "SELECT title FROM products WHERE upper(asin)=? LIMIT 1", (asin,)).fetchone()
                            if row:
                                title = row[0] or ""
                    self.send_json(200, keyword_reverse.get(asin, refresh=refresh, asin_title=title))
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/keyword":
                keyword = (urllib.parse.parse_qs(parsed.query).get("q") or [""])[0].strip()
                refresh = (urllib.parse.parse_qs(parsed.query).get("refresh") or ["0"])[0] == "1"
                if not keyword:
                    self.send_json(400, {"error": "缺少 q 参数"}); return
                try:
                    import keyword_volume
                    self.send_json(200, keyword_volume.get(keyword, refresh=refresh))
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/similar":
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                refresh = (urllib.parse.parse_qs(parsed.query).get("refresh") or ["0"])[0] == "1"
                if not asin:
                    self.send_json(400, {"error": "缺少 asin"}); return
                try:
                    import similar_fetch
                    if refresh:
                        cache = Path(db_path).resolve().parent / "similar_cache" / f"{asin}.json"
                        if cache.exists():
                            cache.unlink()
                    status, result = similar_fetch.fetch(asin, headless=True)
                    # 回本地库补销量/评分
                    if status == 200 and result.get("all_asins"):
                        asins = result["all_asins"]
                        with closing(sqlite3.connect(db_path)) as conn:
                            conn.row_factory = sqlite3.Row
                            ph = ",".join("?" * len(asins))
                            rows = conn.execute(
                                f"""SELECT asin, title, brand, price, rating, review_count,
                                           monthly_sales, revenue, profit, available_days,
                                           image_url, variations
                                    FROM products WHERE upper(asin) IN ({ph})""",
                                asins).fetchall()
                            local = {r["asin"]: dict(r) for r in rows}
                        result["local_data"] = local
                        result["local_hit"] = len(local)
                    self.send_json(status, result)
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/xiyou_history":
                # 竞品生命周期四阶段的广告词，拼成完整打法时间线。
                try:
                    base = Path(db_path).resolve().parent
                    # 优先用 CDP 抓的规范阶段数据（含精确流量和难度分）
                    stages_file = base / "xiyou_stages" / "stages.json"
                    if stages_file.exists():
                        try:
                            sd = json.loads(stages_file.read_text(encoding="utf-8"))
                            if sd.get("stages"):
                                self.send_json(200, {
                                    "stages": sd["stages"],
                                    "source": "cdp",
                                })
                                return
                        except (json.JSONDecodeError, OSError):
                            pass

                    raw_items = []
                    # 两个目录都读：v2 是迁移后的规范结构，history 是新抓的原始结果。
                    # 同一个 ASIN 以「阶段数更多」的为准。
                    by_asin: dict[str, dict] = {}
                    for dname in ("xiyou_history_v2", "xiyou_history"):
                        ddir = base / dname
                        if not ddir.exists():
                            continue
                        for f in sorted(ddir.glob("*.json")):
                            try:
                                d = json.loads(f.read_text(encoding="utf-8"))
                            except (json.JSONDecodeError, OSError):
                                continue
                            a = d.get("asin")
                            if not a:
                                continue
                            n = len([s for s in (d.get("stages") or []) if s.get("count")])
                            prev = by_asin.get(a)
                            if prev is None or n > len([s for s in (prev.get("stages") or [])
                                                        if s.get("count")]):
                                by_asin[a] = d
                    raw_items = list(by_asin.values())

                    def _n(v):
                        if v is None:
                            return 0.0
                        mm = re.match(r"^\s*(-?[\d.]+)", str(v).replace(",", ""))
                        try:
                            return float(mm.group(1)) if mm else 0.0
                        except ValueError:
                            return 0.0

                    def _p(v):
                        if v is None or v == "":
                            return 0.0
                        try:
                            return float(str(v).replace("%", "").replace(",", "").strip())
                        except ValueError:
                            return 0.0

                    STAGE_ORDER = ["s0_30", "s30_90", "s90_180", "late"]
                    STAGE_LABEL = {
                        "s0_30": "0-30 天（启动期）",
                        "s30_90": "30-90 天（前期）",
                        "s90_180": "90-180 天（中期）",
                        "late": "后期（成熟期）",
                    }

                    # 按阶段汇总所有竞品
                    agg: dict[str, dict] = {}
                    asin_list = []
                    for d in raw_items:
                        asin_list.append({"asin": d.get("asin"),
                                          "days_listed": d.get("days_listed")})
                        for st in d.get("stages") or []:
                            k = st.get("key")
                            if k not in STAGE_LABEL:
                                continue
                            kws = st.get("keywords") or []
                            slot = agg.setdefault(k, {
                                "key": k, "label": STAGE_LABEL[k],
                                "samples": 0, "total": 0,
                                "tier_sum": {"head": 0.0, "mid": 0.0, "tail": 0.0},
                                "keywords": {},
                            })
                            slot["total"] += 1
                            if not kws:
                                continue
                            slot["samples"] += 1
                            tiers = {"head": 0.0, "mid": 0.0, "tail": 0.0}
                            for kw in kws:
                                ws = _n(kw.get("weekly_searches"))
                                sh = _p(kw.get("traffic_share"))
                                t = "head" if ws >= 50000 else ("mid" if ws >= 5000 else "tail")
                                tiers[t] += sh
                                hit = slot["keywords"].setdefault(kw["keyword"], {
                                    "keyword": kw["keyword"],
                                    "keyword_cn": kw.get("keyword_cn") or "",
                                    "weekly_searches": ws,
                                    "traffic_share": 0.0,
                                    "count": 0,
                                })
                                hit["traffic_share"] += sh
                                hit["count"] += 1
                            tot = sum(tiers.values()) or 1
                            for t in tiers:
                                slot["tier_sum"][t] += tiers[t] * 100 / tot

                    stages_out = []
                    for k in STAGE_ORDER:
                        slot = agg.get(k)
                        if not slot:
                            stages_out.append({"key": k, "label": STAGE_LABEL[k],
                                               "samples": 0, "total": 0,
                                               "tier_mix": None, "top_keywords": []})
                            continue
                        n = slot["samples"] or 1
                        stages_out.append({
                            "key": k,
                            "label": slot["label"],
                            "samples": slot["samples"],
                            "total": slot["total"],
                            "tier_mix": {t: round(slot["tier_sum"][t] / n) for t in slot["tier_sum"]},
                            "top_keywords": sorted(
                                slot["keywords"].values(),
                                key=lambda x: -x["traffic_share"])[:30],
                        })

                    self.send_json(200, {
                        "stages": stages_out,
                        "asins": asin_list,
                        "count": len(raw_items),
                    })
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/xiyou_status":
                # 竞品广告抓取进度：市场内总量 / 已抓 / 待抓
                try:
                    import xiyou_fetch
                    mid = (urllib.parse.parse_qs(parsed.query).get("market_id") or [""])[0]
                    if not mid:
                        self.send_json(400, {"error": "缺少 market_id"}); return
                    z = xiyou_fetch.pick_competitors(mid, limit=10_000)
                    all_asins = [r["asin"] for r in z["new"]] + [r["asin"] for r in z["old"]]
                    cdir = Path(db_path).resolve().parent / "xiyou_cache"
                    done = set()
                    if cdir.exists():
                        for f in cdir.glob("ad_*.json"):
                            try:
                                d = json.loads(f.read_text(encoding="utf-8"))
                                if not d.get("error") and d.get("keywords"):
                                    done.add(d["asin"])
                            except (json.JSONDecodeError, OSError):
                                continue
                    self.send_json(200, {
                        "market_id": mid,
                        "total": len(all_asins),
                        "new_total": len(z["new"]),
                        "old_total": len(z["old"]),
                        "fetched": len([a for a in all_asins if a in done]),
                        "pending": len([a for a in all_asins if a not in done]),
                        "fetched_asins": sorted(a for a in all_asins if a in done),
                    })
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/xiyou_ads":
                # 竞品广告实测（西柚洞察）：按新品区/老品区返回，供广告打法参照
                try:
                    import xiyou_fetch
                    cdir = Path(db_path).resolve().parent / "xiyou_cache"
                    items = []
                    if cdir.exists():
                        for f in sorted(cdir.glob("ad_*.json")):
                            try:
                                d = json.loads(f.read_text(encoding="utf-8"))
                            except (json.JSONDecodeError, OSError):
                                continue
                            if d.get("error") or not d.get("asin"):
                                continue
                            items.append(d)

                    def _num(v):
                        if v is None:
                            return 0.0
                        m = re.match(r"^\s*([-\d.]+)", str(v).replace(",", ""))
                        try:
                            return float(m.group(1)) if m else 0.0
                        except ValueError:
                            return 0.0

                    def _pct(v):
                        if v is None or v == "":
                            return 0.0
                        try:
                            return float(str(v).replace("%", "").replace(",", "").strip())
                        except ValueError:
                            return 0.0

                    out = []
                    for d in items:
                        kws = d.get("keywords") or []
                        tiers = {"head": 0.0, "mid": 0.0, "tail": 0.0}
                        for k in kws:
                            ws = _num(k.get("weekly_searches"))
                            t = "head" if ws >= 50000 else ("mid" if ws >= 5000 else "tail")
                            tiers[t] += _pct(k.get("traffic_share"))
                        tot = sum(tiers.values()) or 1
                        sp = int(_num((d.get("summary") or {}).get("sp_count")))
                        out.append({
                            "asin": d["asin"],
                            "zone": d.get("zone"),
                            "brand": d.get("brand"),
                            "available_days": d.get("available_days"),
                            "monthly_sales": d.get("monthly_sales"),
                            "sp_count": sp,
                            "ad_traffic_score": _num((d.get("summary") or {}).get("ad_traffic_score")),
                            "keyword_count": len(kws),
                            # 有广告活动但抓不到词 = 页面加载失败，不能当成「不投词」
                            "kw_incomplete": sp > 0 and len(kws) == 0,
                            "no_ad_keywords": d.get("no_ad_keywords") is True,
                            "tier_mix": {k: round(v * 100 / tot) for k, v in tiers.items()} if kws else None,
                            # 全量词（按流量占比排序）用于统计各阶段的打法，不能只给 top5，
                            # 否则长尾词会被漏掉，三层结构算偏。
                            "all_keywords": [
                                {"keyword": k.get("keyword"), "keyword_cn": k.get("keyword_cn"),
                                 "weekly_searches": _num(k.get("weekly_searches")),
                                 "traffic_share": _pct(k.get("traffic_share"))}
                                for k in sorted(kws, key=lambda x: -_pct(x.get("traffic_share")))
                            ],
                            "top_keywords": [
                                {"keyword": k.get("keyword"), "keyword_cn": k.get("keyword_cn"),
                                 "weekly_searches": _num(k.get("weekly_searches")),
                                 "traffic_share": _pct(k.get("traffic_share"))}
                                for k in sorted(kws, key=lambda x: -_pct(x.get("traffic_share")))[:5]
                            ],
                        })

                    # ===== 按产品年龄还原「打法演变」 =====
                    # 西柚的月份回溯不稳定，改用横向对比：
                    # 同样是竞品，上架 60 天的现在就是「前期」，上架 1000 天的就是「成熟期」。
                    # 分两大区：新品区（<180天，即 6 个月以下）看「怎么打起来」，
                    # 老品区（≥180天）看「打起来之后怎么守」。
                    def age_bucket(days):
                        if days is None:
                            return None
                        if days < 30:
                            return "n1"       # 新品 0-30 天
                        if days < 90:
                            return "n2"       # 新品 30-90 天
                        if days < 180:
                            return "n3"       # 新品 90-180 天
                        if days < 365:
                            return "o1"       # 老品 180-365 天
                        return "o2"           # 老品 365 天+

                    buckets = {
                        "n1": {"label": "0-30 天", "desc": "新品 · 刚上架", "zone": "new"},
                        "n2": {"label": "30-90 天", "desc": "新品 · 抢排名", "zone": "new"},
                        "n3": {"label": "90-180 天", "desc": "新品 · 起量期", "zone": "new"},
                        "o1": {"label": "180-365 天", "desc": "老品 · 成长期", "zone": "old"},
                        "o2": {"label": "365 天+", "desc": "老品 · 成熟期", "zone": "old"},
                    }
                    stages = {}
                    for it in out:
                        b = age_bucket(it["available_days"])
                        if not b:
                            continue
                        st = stages.setdefault(b, {
                            "key": b, **buckets[b],
                            "total": 0, "valid": 0, "no_ads": 0, "failed": 0,
                            "asins": [], "keywords": {},
                        })
                        st["total"] += 1
                        if it["sp_count"] == 0:
                            st["no_ads"] += 1
                            continue
                        if not it["tier_mix"]:
                            st["failed"] += 1
                            continue
                        st["valid"] += 1
                        st["asins"].append(it["asin"])
                        # 全量关键词都参与统计，不只是 top5——
                        # 只统计 top5 会漏掉长尾，把三层结构算偏。
                        for k in (it.get("all_keywords") or it["top_keywords"]):
                            kw = k["keyword"]
                            if not kw:
                                continue
                            hit = st["keywords"].setdefault(
                                kw, {"keyword": kw, "keyword_cn": k["keyword_cn"],
                                     "share": 0.0, "count": 0,
                                     "weekly_searches": k["weekly_searches"]})
                            hit["share"] += k["traffic_share"]
                            hit["count"] += 1
                            hit["weekly_searches"] = max(hit["weekly_searches"],
                                                         k["weekly_searches"])

                    for st in stages.values():
                        if st["asins"]:
                            vs = [x for x in out if x["asin"] in st["asins"]]
                            for key in ("head", "mid", "tail"):
                                vals = [x["tier_mix"][key] for x in vs if x["tier_mix"]]
                                st[f"avg_{key}"] = round(sum(vals) / len(vals)) if vals else None
                        st["top_keywords"] = sorted(
                            st["keywords"].values(),
                            key=lambda x: -x["share"])[:8]
                        del st["keywords"]

                    self.send_json(200, {
                        "items": out,
                        "count": len(out),
                        "stages": stages,
                        "stage_order": ["n1", "n2", "n3", "o1", "o2"],
                    })
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/scenarios":
                # 消费场景与人群规模：按品类给出「谁需要它、有多少人」
                try:
                    import scenario_data
                    f = Path(db_path).resolve().parent / "scenario_data.json"
                    if not f.exists():
                        self.send_json(404, {"error": "场景数据尚未生成",
                                              "hint": "运行 python scenario_data.py"}); return
                    raw = json.loads(f.read_text(encoding="utf-8"))
                    computed = scenario_data.compute(raw)
                    self.send_json(200, {**raw, "products": computed})
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/ai_config":
                # 模型接入配置：中转地址 / API Key，存 data/ai_config.json
                cfg_file = Path(db_path).resolve().parent / "ai_config.json"
                cfg: dict[str, Any] = {}
                if cfg_file.exists():
                    try:
                        cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        cfg = {}
                key = str(cfg.get("api_key") or "")
                self.send_json(200, {
                    "base_url": str(cfg.get("base_url") or ""),
                    "model": str(cfg.get("model") or ""),
                    "fallback_model": str(cfg.get("fallback_model") or ""),
                    "effort": str(cfg.get("effort") or ""),
                    "max_tokens": str(cfg.get("max_tokens") or ""),
                    "api_key_set": bool(key),
                    "api_key_tail": key[-4:] if key else "",
                })
                return
            if parsed.path == "/api/plan":
                # 对外接口：输入 ASIN → 完整运营计划（竞品/评论/场景AI/关键词/Listing/渠道决策）
                qs = urllib.parse.parse_qs(parsed.query)
                asin = (qs.get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin 参数"}); return
                refresh_ai = (qs.get("refresh_ai") or ["0"])[0] == "1"
                collect = (qs.get("collect") or ["1"])[0] != "0"
                with_listing = (qs.get("with_listing") or ["1"])[0] != "0"
                status, payload = build_plan_payload(asin, refresh_ai, collect, with_listing)
                self.send_json(status, payload); return
            if parsed.path == "/api/listing_ai":
                # 对外/看板通用：根据竞品标题、评论可优化点、关键词，让模型直接写 Listing
                qs = urllib.parse.parse_qs(parsed.query)
                asin = (qs.get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin 参数"}); return
                refresh = (qs.get("refresh") or ["0"])[0] == "1"
                result = _build_listing_result(asin, refresh=refresh)
                if "error" in result and result.get("error"):
                    self.send_json(500, result)
                else:
                    self.send_json(200, result)
                return
            if parsed.path == "/api/sellersprite/login":
                ok, message = launch_login_browser()
                self.send_json(202 if ok else 500, {"ok": ok, "message": message})
                return
            if parsed.path == "/api/sellersprite/login-status":
                cdp = cdp_alive()
                cookie, err = ("", "浏览器调试端口未连接，请先点「打开登录窗口」")
                if cdp:
                    cookie, err = export_cookie_from_browser()
                logged = bool(cookie) and test_login(cookie)
                synced = False
                if logged:
                    sync_cookie_to_config(cookie)
                    synced = True
                    # 同步后清掉缓存文件，避免旧凭据残留
                    try:
                        (Path(db_path).resolve().parent / "_sellersprite_cookie.txt").unlink()
                    except OSError:
                        pass
                self.send_json(200, {
                    "cdp": cdp, "logged_in": logged, "cookie_synced": synced,
                    "error": None if logged else err,
                })
                return
            if parsed.path == "/api/scenario_ai":
                # 消费场景 / 消费人群：让 Claude 按商品事实卡做结构化推理
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin 参数"}); return
                cache_file = Path(db_path).resolve().parent / "scenario_ai" / f"{asin}.json"
                if "refresh" not in parsed.query and cache_file.exists():
                    try:
                        self.send_json(200, json.loads(cache_file.read_text(encoding="utf-8"))); return
                    except (json.JSONDecodeError, OSError):
                        pass
                try:
                    import scenario_ai
                    card = scenario_ai.build_fact_card(db_path, asin)
                    result = scenario_ai.analyze(card)
                    result["asin"] = asin
                    result["fact_card"] = card
                    result["generated_at"] = datetime.now(timezone.utc).isoformat()
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
                    self.send_json(200, result)
                except ValueError as exc:
                    self.send_json(404, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/review_peers":
                # 列出本地已抓过评论的 ASIN，供运营计划挑同款竞品做评论合并。
                # 必须限定在同一市场，否则会把别的品类（如空调罩）的评论带进来。
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                rdir = Path(db_path).resolve().parent / "ss_reviews"
                same_market: set[str] = set()
                with closing(sqlite3.connect(db_path)) as conn:
                    row = conn.execute(
                        "SELECT market_id FROM products WHERE upper(asin)=? LIMIT 1", (asin,)).fetchone()
                    if row and row[0]:
                        same_market = {
                            (r[0] or "").upper() for r in conn.execute(
                                "SELECT asin FROM products WHERE market_id=?", (row[0],))
                        }
                peers: list[tuple[str, int]] = []
                if rdir.exists():
                    for f in sorted(rdir.glob("*.json")):
                        stem = f.stem.upper()
                        if not stem or stem.endswith("_LIST") or stem.endswith("_STAR"):
                            continue
                        if stem == asin:
                            continue
                        # 只收同市场的；拿不到市场信息时退化为不收，宁可少不要错
                        if same_market and stem not in same_market:
                            continue
                        try:
                            d = json.loads(f.read_text(encoding="utf-8"))
                        except (json.JSONDecodeError, OSError):
                            continue
                        n = len(d.get("reviews") or [])
                        if n:
                            peers.append((stem, n))
                peers.sort(key=lambda x: -x[1])
                self.send_json(200, {
                    "asin": asin,
                    "asins": [a for a, _ in peers],
                    "counts": {a: n for a, n in peers},
                    "same_market_size": len(same_market),
                })
                return
            if parsed.path == "/api/review_summary":
                # 按「本品 + 同款竞品」的 ASIN 集合动态汇总，不再返回全局混装结果。
                # 之前是把 ss_reviews 目录里所有 ASIN 混在一起，换品后会拿别的品类的评论当结论。
                qs = urllib.parse.parse_qs(parsed.query)
                asin = (qs.get("asin") or [""])[0].strip().upper()
                peers = [a.strip().upper() for a in (qs.get("peers") or [""])[0].split(",") if a.strip()]
                if not asin:
                    self.send_json(400, {"error": "缺少 asin"}); return
                targets = list(dict.fromkeys([asin] + peers))
                cache_key = "|".join(sorted(targets))
                cached = _review_summary_cache.get(cache_key)
                if cached is not None:
                    self.send_json(200, cached); return
                try:
                    import review_summary
                    # 用商品标题选主题库（枕头类不能套空调罩的「防护有效/阻碍通风」）
                    title_hint = ""
                    with closing(sqlite3.connect(db_path)) as conn:
                        row = conn.execute(
                            "SELECT title FROM products WHERE upper(asin)=? LIMIT 1",
                            (asin,)).fetchone()
                        if row and row[0]:
                            title_hint = row[0]
                    data = review_summary.build_for_asins(targets, title_hint=title_hint)
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)}); return
                if not data:
                    self.send_json(404, {
                        "error": f"{asin} 还没有评论数据",
                        "hint": f"运行 python ss_reviews.py {asin} 抓取评论",
                        "requested": targets}); return
                _review_summary_cache[cache_key] = data
                self.send_json(200, data)
                return
            if parsed.path == "/api/ss_reviews":
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin"}); return
                f = Path(db_path).resolve().parent / "ss_reviews" / f"{asin}.json"
                if not f.exists():
                    self.send_json(404, {"error": f"{asin} 还没有卖家精灵评论数据",
                                          "hint": "运行 python ss_reviews.py " + asin}); return
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError) as exc:
                    self.send_json(500, {"error": str(exc)}); return
                # 附加中文翻译（只翻前若干条，避免太慢）
                limit_q = (urllib.parse.parse_qs(parsed.query).get("translate") or ["0"])[0]
                limit = int(limit_q or 0)
                if limit > 0:
                    try:
                        import translate_proxy
                        reviews = data.get("reviews") or []
                        for rev in reviews[:limit]:
                            if not rev.get("title_zh") and rev.get("title"):
                                rev["title_zh"] = translate_proxy.translate(rev["title"])
                            if not rev.get("content_zh") and rev.get("content"):
                                rev["content_zh"] = translate_proxy.translate(rev["content"][:800])
                    except Exception as exc:  # noqa: BLE001
                        data["translate_error"] = str(exc)[:120]
                self.send_json(200, data)
                return
            if parsed.path == "/api/listing":
                import listing_fetch
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin"}); return
                refresh = (urllib.parse.parse_qs(parsed.query).get("refresh") or ["0"])[0] == "1"
                cache = Path(db_path).resolve().parent / "listing_cache" / f"{asin}.json"
                # 已有缓存且不强制刷新，直接返回，不再打开浏览器
                if cache.exists() and not refresh:
                    try:
                        self.send_json(200, json.loads(cache.read_text(encoding="utf-8")))
                        return
                    except (json.JSONDecodeError, OSError):
                        pass
                try:
                    status, result = listing_fetch.fetch(asin)
                    self.send_json(status, result)
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/supply/status":
                import ali1688
                payload = ali1688.ak_status()
                payload["oauth"] = ali1688.oauth_status()
                self.send_json(200, payload)
                return
            if parsed.path == "/api/supply/oauth/start":
                import ali1688
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    timeout = int((qs.get("timeout") or ["300"])[0])
                except ValueError:
                    timeout = 300
                try:
                    self.send_json(200, ali1688.start_oauth(max(30, min(timeout, 900))))
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/supply/image_scan":
                import ali1688
                qs = urllib.parse.parse_qs(parsed.query)
                img = (qs.get("img") or [""])[0].strip()
                if not img:
                    self.send_json(400, {"error": "缺少 img（图片 URL 或本地路径）"}); return
                try:
                    def _num(key):
                        v = (qs.get(key) or [""])[0].strip()
                        return float(v) if v else None
                    result = ali1688.scan(
                        "",
                        amazon_price=_num("price"),
                        amazon_sales=int(_num("sales")) if _num("sales") else None,
                        image=img,
                        page_size=int(_num("size") or 50),
                    )
                    self.send_json(200, result)
                except ali1688.Ali1688Error as exc:
                    self.send_json(exc.status or 500, {"error": str(exc), "code": exc.code})
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/supply/scan":
                import ali1688
                qs = urllib.parse.parse_qs(parsed.query)
                kw = (qs.get("q") or [""])[0].strip()
                if not kw:
                    self.send_json(400, {"error": "缺少 q（关键词）"}); return
                try:
                    def _num(key):
                        v = (qs.get(key) or [""])[0].strip()
                        return float(v) if v else None
                    result = ali1688.scan(
                        kw,
                        amazon_price=_num("price"),
                        amazon_sales=int(_num("sales")) if _num("sales") else None,
                        refresh=(qs.get("refresh") or ["0"])[0] == "1",
                        page_size=int(_num("size") or 50),
                        sort_type=(qs.get("sort") or [""])[0],
                    )
                    self.send_json(200, result)
                except ali1688.Ali1688Error as exc:
                    self.send_json(exc.status or 500, {"error": str(exc), "code": exc.code})
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/region":
                region_file = Path(db_path).resolve().parent / "region_tiers.json"
                if not region_file.exists():
                    self.send_json(404, {"error": "地域数据尚未生成，请先运行 region_data.py 和 region_analysis.py"}); return
                try:
                    self.send_json(200, json.loads(region_file.read_text(encoding="utf-8")))
                except (json.JSONDecodeError, OSError) as exc:
                    self.send_json(500, {"error": str(exc)})
                return
            if parsed.path == "/api/collection-status":
                with job_lock:
                    payload = dict(job_state)
                self.send_json(200, payload)
                return
            if parsed.path == "/api/deepdive/list":
                import deepdive as _dd
                self.send_json(200, {"items": _dd.list_deepdives(deepdive_dir)})
                return
            if parsed.path == "/api/deepdive/status":
                with deepdive_lock:
                    payload = dict(deepdive_state)
                self.send_json(200, payload)
                return
            if parsed.path == "/api/deepdive":
                import deepdive as _dd
                asin = (urllib.parse.parse_qs(parsed.query).get("asin") or [""])[0].strip().upper()
                if not asin:
                    self.send_json(400, {"error": "缺少 asin 参数"}); return
                data = _dd.load_deepdive(deepdive_dir, asin)
                if not data:
                    self.send_json(404, {"error": "该 ASIN 尚未深挖，请先点击深挖"}); return
                self.send_json(200, data)
                return
            if parsed.path.startswith("/api/"):
                status, payload = api_payload(db_path, parsed.path, urllib.parse.parse_qs(parsed.query))
                self.send_json(status, payload); return
            if parsed.path in ("/", "/index.html"):
                body = (ROOT / "dashboard.html").read_bytes()
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            self.send_response(404); self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/profit/quote":
                try:
                    import profit_proxy
                    length = min(int(self.headers.get("Content-Length", "0")), 65536)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    mode = str(payload.get("mode") or "all")
                    sku = payload.get("sku") or {}
                    if not sku.get("selling_price") or not sku.get("purchase_cost_cny"):
                        self.send_json(400, {"error": "售价和采购价必填"}); return
                    status, result = profit_proxy.quote(sku, mode)
                    self.send_json(status if status < 500 else 502, result)
                except (ValueError, json.JSONDecodeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/sku/save":
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 262144)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    asin = str(payload.get("asin", "")).strip().upper()
                    if not asin:
                        self.send_json(400, {"error": "缺少 asin"}); return
                    sku_file = Path(db_path).resolve().parent / "sku_inputs.json"
                    store: dict[str, Any] = {}
                    if sku_file.exists():
                        try:
                            store = json.loads(sku_file.read_text(encoding="utf-8"))
                        except (json.JSONDecodeError, OSError):
                            store = {}

                    skus = payload.get("skus")
                    if isinstance(skus, list) and skus:
                        # 多 SKU：存列表，同时把第一个写成 sku 字段做兼容
                        entry: dict[str, Any] = {
                            "skus": skus,
                            "marketplace": payload.get("marketplace") or "US",
                        }
                        first = dict(skus[0])
                        first["marketplace"] = entry["marketplace"]
                        entry.update(first)
                    else:
                        # 旧的单 SKU 路径
                        entry = dict(payload.get("sku") or {})

                    entry["_saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    store[asin] = entry
                    sku_file.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
                    self.send_json(200, {"ok": True, "asin": asin, "entry": entry,
                                         "count": len(skus or [])})
                except (ValueError, json.JSONDecodeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/ai_config":
                # 保存模型接入配置；留空的字段表示沿用默认
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 8192)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    cfg = {
                        "base_url": str(payload.get("base_url") or "").strip(),
                        "api_key": str(payload.get("api_key") or "").strip(),
                        "model": str(payload.get("model") or "").strip(),
                        "fallback_model": str(payload.get("fallback_model") or "").strip(),
                        "effort": str(payload.get("effort") or "").strip(),
                        "max_tokens": str(payload.get("max_tokens") or "").strip(),
                    }
                    cfg_file = Path(db_path).resolve().parent / "ai_config.json"
                    cfg_file.parent.mkdir(parents=True, exist_ok=True)
                    cfg_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
                    self.send_json(200, {"ok": True, "api_key_set": bool(cfg["api_key"]),
                                         "api_key_tail": cfg["api_key"][-4:] if cfg["api_key"] else ""})
                except (ValueError, json.JSONDecodeError, OSError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/supply/ak":
                try:
                    import ali1688
                    length = min(int(self.headers.get("Content-Length", "0")), 8192)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    raw = str(payload.get("ak") or "").strip()
                    if not raw:
                        self.send_json(400, {"error": "缺少 ak"}); return
                    path = ali1688.save_ak(raw)
                    self.send_json(200, {"ok": True, "path": str(path), **ali1688.ak_status()})
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self.send_json(500, {"error": str(exc)})
                return
            if self.path == "/api/deepdive/amazon":
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 16384)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    asin = str(payload.get("asin", "")).strip().upper()
                    if not asin:
                        self.send_json(400, {"error": "请填写 ASIN"}); return
                    with_competitors = payload.get("with_competitors", True)
                    competitor_limit = max(1, min(int(payload.get("competitors") or 3), 8))
                    data_dir = Path(db_path).resolve().parent
                    log_path = data_dir / "amazon_reviews.log"
                    script = ROOT / "amazon_reviews.py"
                    log_handle = log_path.open("a", encoding="utf-8", errors="replace")
                    log_handle.write(
                        f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} 抓取亚马逊评论 {asin}"
                        f"{'（含竞品）' if with_competitors else ''} ===\n"
                    )
                    log_handle.flush()
                    args = [sys.executable, "-u", str(script), asin]
                    if with_competitors:
                        args.append(f"--competitors={competitor_limit}")
                    try:
                        subprocess.Popen(
                            args,
                            cwd=str(ROOT),
                            stdout=log_handle,
                            stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if sys.platform == "win32" else 0,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log_handle.write(f"启动失败：{exc}\n")
                        log_handle.close()
                        self.send_json(500, {"error": f"启动抓取进程失败：{exc}"}); return
                    log_handle.close()
                    self.send_json(202, {"status": "started", "asin": asin, "log": str(log_path), "out": str(data_dir / "amazon-reviews" / f"{asin}.json")})
                except (ValueError, json.JSONDecodeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/deepdive/browser":
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 16384)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    asins = [str(a).strip().upper() for a in (payload.get("asins") or []) if str(a).strip()]
                    if payload.get("asin"):
                        asins.append(str(payload["asin"]).strip().upper())
                    asins = list(dict.fromkeys(asins))
                    if not asins:
                        self.send_json(400, {"error": "请提供至少一个 ASIN"}); return
                    log_path = Path(db_path).resolve().parent / "deepdive_browser.log"
                    script = ROOT / "deepdive_browser.py"
                    with log_path.open("a", encoding="utf-8") as log_handle:
                        log_handle.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动 {','.join(asins)} ===\n")
                        log_handle.flush()
                        subprocess.Popen(
                            [sys.executable, str(script), *asins],
                            cwd=str(ROOT),
                            stdout=log_handle,
                            stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if sys.platform == "win32" else 0,
                        )
                    self.send_json(202, {"status": "started", "asins": asins, "log": str(log_path)})
                except (ValueError, json.JSONDecodeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/deepdive/collect":
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 16384)
                    payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    asin = str(payload.get("asin", "")).strip().upper()
                    with_reviews = bool(payload.get("with_reviews", True))
                    if not asin or len(asin) < 8:
                        self.send_json(400, {"error": "请填写有效的 ASIN"}); return
                    config, _ = public_config()
                    cookie = ""
                    try:
                        cookie = str(config.get("request", {}).get("headers", {}).get("Cookie", ""))
                    except (AttributeError, TypeError):
                        cookie = ""
                    import deepdive as _dd
                    with deepdive_lock:
                        if deepdive_state.get("status") == "running":
                            self.send_json(409, {"error": f"正在深挖 {deepdive_state.get('asin')}，请等待完成"}); return
                        deepdive_state.update({"status": "running", "asin": asin, "started": time.time()})
                    def run_deepdive() -> None:
                        try:
                            result = _dd.collect_deepdive(
                                asin, deepdive_dir, cookie=cookie, with_reviews=with_reviews,
                                db_path=db_path, review_dir=Path(db_path).resolve().parent / "amazon-reviews",
                                ss_reviews_dir=Path(db_path).resolve().parent / "ss_reviews",
                            )
                            with deepdive_lock:
                                if result.get("error"):
                                    deepdive_state.update({"status": "failed", "error": result["error"]})
                                else:
                                    deepdive_state.update({"status": "done", "asin": asin})
                        except Exception as exc:  # noqa: BLE001
                            with deepdive_lock:
                                deepdive_state.update({"status": "failed", "error": str(exc)})
                    threading.Thread(target=run_deepdive, daemon=True).start()
                    self.send_json(202, {"status": "running", "asin": asin})
                except (ValueError, json.JSONDecodeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/categories/sync":
                try:
                    config, enabled = public_config()
                    if not category_sync_enabled(config):
                        self.send_json(400, {"error": "类目树接口尚未配置，请先复制类目弹窗 XHR 的 cURL"}); return
                    result = sync_categories(config_path or "", str(categories_cache))
                    self.send_json(200, {
                        **result,
                        "sync_enabled": True,
                        "collection_enabled": enabled,
                        "enabled": enabled,
                        "message": f"已同步 {len(result['items'])} 个类目节点",
                    })
                except Exception as exc:
                    detail = str(exc)
                    if categories_cache.exists() and ("WinError 10013" in detail or "访问权限不允许" in detail):
                        cached = load_json(categories_cache)
                        self.send_json(200, {
                            **cached,
                            "sync_enabled": True,
                            "collection_enabled": False,
                            "enabled": False,
                            "warning": "联网刷新未完成，已继续使用本地完整类目结构",
                            "message": f"已加载本地 {len(cached.get('items', []))} 个类目节点",
                        })
                        return
                    self.send_json(502, {"error": detail})
                return
            if self.path != "/api/collect":
                self.send_json(404, {"error": "路径不存在"}); return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 16384)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                category_id = str(payload.get("category_id", ""))
                max_pages = max(0, int(payload.get("max_pages", 0)))
                config, enabled = public_config()
                if not enabled:
                    if market_endpoint_configured(config) and not authentication_configured(config):
                        self.send_json(400, {"error": "市场列表接口已识别，但缺少有效 Cookie/Token；请登录卖家精灵并导入该 XHR 的 cURL"}); return
                    self.send_json(400, {"error": "真实接口尚未配置"}); return
                if category_id not in {item["id"] for item in category_options(config, str(categories_cache))}:
                    self.send_json(400, {"error": "请选择有效类目"}); return
                with job_lock:
                    if job_state.get("status") == "running":
                        self.send_json(409, {"error": "已有采集任务正在运行"}); return
                    job_state.clear(); job_state.update({"status": "queued", "category_id": category_id})
                threading.Thread(target=run_collection, args=(category_id, max_pages), daemon=True).start()
                self.send_json(202, {"status": "queued", "category_id": category_id})
            except (ValueError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})

        def log_message(self, format: str, *args: Any) -> None:
            return
    server = ThreadingHTTPServer((host, port), Handler)
    Handler.port_ref = port
    print(f"看板已启动：http://{host}:{port}  （Ctrl+C 停止）")
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="家居选品市场采集、基准计算和看板")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("demo", help="生成演示 CSV"); p.add_argument("--output", default="data/demo_markets.csv")
    p = sub.add_parser("sync-categories", help="同步并缓存卖家精灵类目树"); p.add_argument("--config", required=True); p.add_argument("--output", default="data/categories.json")
    p = sub.add_parser("collect", help="按配置分页采集 JSON 接口"); p.add_argument("--config", required=True); p.add_argument("--output", default="data/raw_markets.csv"); p.add_argument("--max-pages", type=int, default=0); p.add_argument("--category-id", default=None, help="类目 ID；未填写时使用配置中的默认类目"); p.add_argument("--categories-file", default="data/categories.json", help="同步后的类目树缓存"); p.add_argument("--overwrite", action="store_true", help="覆盖该类目已有原始 CSV")
    p = sub.add_parser("process", help="计算分位数、划分机会区域与标签并写入 SQLite；缺失指标自动以 0 填充"); p.add_argument("--input", required=True); p.add_argument("--db", default="data/markets.db"); p.add_argument("--scored-output", default=None); p.add_argument("--config", default=None); p.add_argument("--categories-file", default=None)
    p = sub.add_parser("collect-products", help="抓取细分市场的全部商品并计算指标统计入库")
    p.add_argument("--config", required=True)
    p.add_argument("--markets", required=True, help="逗号分隔的市场 Node ID 路径")
    p.add_argument("--csv", default="data/products_1055398.csv")
    p.add_argument("--db", default="data/markets.db")
    p.add_argument("--max-pages", type=int, default=0)
    p = sub.add_parser("process-products", help="基于已采集的商品 CSV 重建商品统计与标签入库（不重新抓取）")
    p.add_argument("--db", default="data/markets.db")
    p.add_argument("--csv", default="data/products_1055398.csv")
    p = sub.add_parser("serve", help="启动本地看板"); p.add_argument("--db", default="data/markets.db"); p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=8501); p.add_argument("--config", default=None, help="真实采集配置；提供后看板可同步类目并启动采集"); p.add_argument("--categories-file", default=None, help="类目树缓存；默认放在数据库同目录")
    args = parser.parse_args()
    if args.command == "demo": demo(args.output)
    elif args.command == "sync-categories":
        result = sync_categories(args.config, args.output)
        print(f"类目结构同步完成，共 {len(result['items'])} 个节点，已写入 {args.output}")
    elif args.command == "collect":
        config = load_json(args.config)
        options = category_options(config, args.categories_file)
        category_id = args.category_id
        if options and category_id is None:
            default_id = str(config.get("category_selector", {}).get("default_id", ""))
            if default_id in {item["id"] for item in options}:
                category_id = default_id
            elif len(options) == 1:
                category_id = options[0]["id"]
            elif sys.stdin.isatty():
                print("请选择要抓取的卖家精灵大类目：")
                for index, item in enumerate(options, 1): print(f"  {index}. {item['name']} ({item['id']})")
                selected = int(input("输入编号：").strip())
                category_id = options[selected - 1]["id"]
            else:
                raise SystemExit("配置包含多个类目，请使用 --category-id 指定")
        result = collect(args.config, args.output, args.max_pages, category_id, args.categories_file, overwrite=args.overwrite)
        print(f"类目 {(result.get('category') or {}).get('name', '未标记')} 完成，写入 {result['rows']} 条")
    elif args.command == "process":
        cfg = load_json(args.config) if args.config else {}
        process(args.input, args.db, args.scored_output, cfg.get("metrics"), cfg.get("analysis"), args.categories_file)
    elif args.command == "collect-products":
        market_ids = [item.strip() for item in args.markets.split(",") if item.strip()]
        with closing(sqlite3.connect(args.db)) as conn:
            for market_id in market_ids:
                row = conn.execute("SELECT market_name, market_locale_path FROM markets WHERE market_id = ?", (market_id,)).fetchone()
                name, locale = (row[0], row[1]) if row else (market_id, "")
                collect_products(args.config, {"id": market_id, "name": name, "locale_path": locale}, args.csv, args.max_pages)
        process_products(args.db, args.csv)
    elif args.command == "process-products":
        process_products(args.db, args.csv)
    elif args.command == "serve": serve(args.db, args.host, args.port, args.config, args.categories_file)


if __name__ == "__main__":
    main()
