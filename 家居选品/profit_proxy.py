"""利润测算代理：转发到本地 profit API（http://192.168.1.114:3122）。

隔离外部接口的细节，前端只调用 /api/profit/quote。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

PROFIT_BASE = "http://192.168.1.114:3122"
TIMEOUT = 40


def _post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
    url = PROFIT_BASE + path
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"error": raw[:300]}
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"利润接口不可达：{exc}"}


CM_PER_INCH = 2.54
G_PER_LB = 453.59237


def build_body(sku: dict[str, Any]) -> dict[str, Any]:
    """把 SKU 表单转成利润接口的参数结构。

    表单用 cm / g（用户习惯），接口只认 in / lb，这里做换算。
    接口对 cm 字段会静默忽略（体积算出 0），所以必须换成英制再传。

    postcode 必须传：易达云/海鸥几家尾程报价要用它算目的地运费，
    不传就只有 4 条渠道能报价；传了有效邮编（如 91710）能出 7 条以上。
    """
    body: dict[str, Any] = {
        "marketplace": sku.get("marketplace") or "US",
        "sales_platform": sku.get("sales_platform") or "amazon_us",
        "selling_price": float(sku.get("selling_price") or 0),
        # 接口认 sourcing_cost_rmb（每单采购成本，人民币）。
        # 传 purchase_cost_cny 会被静默忽略、改用按售价估算的成本——
        # 实测传 ¥28 被换成了 ¥42.49，毛利虚高 $2.18。
        "sourcing_cost_rmb": float(sku.get("purchase_cost_cny") or 0),
        "quantity_per_order": int(sku.get("quantity_per_order") or 1),
    }
    # 履约方式由渠道比价自动决定，不再由用户选
    body["fulfillment"] = "fba"

    # 测试邮编（缺省 91710 加州奇诺）；有用户填的就用用户的
    body["postcode"] = str(sku.get("postcode") or "91710").strip()

    # 广告费率：默认 15%，由运营计划按关键词分析算出来后覆盖
    ad_rate = sku.get("ads_cost_rate")
    if ad_rate is not None and ad_rate != "":
        try:
            body["ads_cost_rate"] = float(ad_rate)
        except (TypeError, ValueError):
            pass

    def num(k: str) -> float:
        try:
            return float(sku.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0

    # 优先用 cm/g，兼容旧的 in/lb
    l_cm, w_cm, h_cm = num("length_cm"), num("width_cm"), num("height_cm")
    w_g = num("weight_g")
    if l_cm and w_cm and h_cm and w_g:
        body["dimensions"] = {
            "length_in": round(l_cm / CM_PER_INCH, 3),
            "width_in": round(w_cm / CM_PER_INCH, 3),
            "height_in": round(h_cm / CM_PER_INCH, 3),
            "weight_lb": round(w_g / G_PER_LB, 4),
        }
    else:
        l_in, w_in, h_in, w_lb = num("length_in"), num("width_in"), num("height_in"), num("weight_lb")
        if l_in and w_in and h_in and w_lb:
            body["dimensions"] = {
                "length_in": l_in, "width_in": w_in,
                "height_in": h_in, "weight_lb": w_lb,
            }
    return body


def quote(sku: dict[str, Any], mode: str = "all") -> tuple[int, Any]:
    """mode: 'all' 全渠道比价 / 'estimate' 单渠道试算。"""
    body = build_body(sku)
    if mode == "estimate":
        return _post("/api/v1/profit/estimate", body)
    return _post("/api/v1/profit/all-channels", body)


def exchange_rate() -> tuple[int, Any]:
    url = PROFIT_BASE + "/api/v1/profit/exchange-rate?pair=USD_CNY"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": str(exc)}
