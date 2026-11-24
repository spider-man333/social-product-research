"""关键词搜索量抓取：给市场份额与需求验证用。

数据源：卖家精灵关键词挖掘接口（需登录态，走常驻浏览器）。
接口：POST /v3/api/keyword-miner
返回每个关键词的：月搜索量、月购买量、购买率、商品数、需供比、
建议竞价、25 个月搜索趋势、头部 ASIN 点击占比。

用法：
    python keyword_volume.py "air conditioner cover"
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
CACHE_DIR = ROOT / "data" / "keyword_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
BASE = "https://www.sellersprite.com"

FETCH_JS = """async ([url, body]) => {
    try {
        const r = await fetch(url, {
            method: 'POST', credentials: 'include',
            headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'},
            body: JSON.stringify(body),
        });
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch(e) { parsed = {code:'NON_JSON', raw:text.slice(0,150)}; }
        return {status: r.status, parsed};
    } catch(e) { return {status: 0, parsed: {code:'ERR', raw:String(e)}}; }
}"""


def _cache_path(keyword: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in keyword).strip()
    return CACHE_DIR / f"{safe}.json"


def fetch_keyword(page, keyword: str, size: int = 20) -> dict[str, Any]:
    """调接口拿关键词数据。"""
    body = {
        "keyword": keyword, "market": 1, "pageNum": 1, "pageSize": size,
        "historyDate": "", "orderBy": 21, "desc": True,
        "filterRootWord": 0, "matchType": 0,
        "amazonChoice": False, "keywordBidMatchType": "exact",
    }
    result = page.evaluate(FETCH_JS, [BASE + "/v3/api/keyword-miner", body]) or {}
    parsed = result.get("parsed") or {}
    if parsed.get("code") != "OK":
        return {"error": parsed.get("code") or "接口失败",
                "message": parsed.get("message") or str(parsed)[:100]}
    return parsed.get("data") or {}


def season_stats(trends: list[dict]) -> dict[str, Any]:
    """按日历月聚合算季节性。

    不直接用「24 个月最大值 ÷ 最小值」：一个数据毛刺或一个缺数月就能
    算出几十上百倍（实测 outdoor ac unit cover 得到 2174 倍）。
    改成同一个月跨年平均，再比峰值谷值，数字才是可解释的。
    """
    by_month: dict[str, list[int]] = {}
    for t in trends or []:
        m = (t.get("month") or "")[4:]
        v = t.get("search")
        if len(m) == 2 and m.isdigit() and v:
            by_month.setdefault(m, []).append(v)

    # 至少 8 个日历月有数才可信，否则是低量词的数据缺口
    if len(by_month) < 8:
        return {"seasonality": None, "season_strength": "unknown",
                "month_index": [], "peak_months": [], "trough_months": [],
                "peak_month": None, "peak_month_label": "数据不足",
                "peak_median": None}

    avg = {m: statistics.mean(v) for m, v in by_month.items()}
    overall = statistics.mean(avg.values())
    index_norm = {m: round(v / overall, 2) for m, v in avg.items()}
    hi = max(avg.values())
    lo = min(v for v in avg.values() if v > 0)
    seasonality = round(hi / lo, 1) if lo > 0 else None
    peak_median = round(hi / statistics.median(list(avg.values())), 1)

    peak_months = sorted((m for m, v in index_norm.items() if v >= 1.3), key=int)
    trough_months = sorted((m for m, v in index_norm.items() if v <= 0.6), key=int)
    peak_month = max(avg, key=avg.get)

    if seasonality is None:
        strength = "unknown"
    elif seasonality >= 5:
        strength = "strong"
    elif seasonality >= 2:
        strength = "medium"
    else:
        strength = "flat"

    return {
        "seasonality": seasonality,
        "season_strength": strength,
        "peak_median": peak_median,
        "peak_month": peak_month,
        "peak_month_label": "、".join(f"{m}月" for m in peak_months) if peak_months
                            else f"{peak_month}月",
        "peak_months": peak_months,
        "trough_months": trough_months,
        "month_index": [
            {"month": m, "index": index_norm[m], "avg_search": round(avg[m])}
            for m in sorted(index_norm, key=int)
        ],
        "months_covered": len(avg),
    }


def analyze(data: dict[str, Any], keyword: str) -> dict[str, Any]:
    """从原始数据里提取需求验证需要的指标。"""
    items = data.get("items") or []
    # 找精确匹配的那条
    exact = next((it for it in items if (it.get("keyword") or "").lower() == keyword.lower()), None)
    main = exact or (items[0] if items else {})

    trends = main.get("trends") or []
    # 最近 12 个月的搜索量
    recent12 = [t.get("search") or 0 for t in trends[-12:] if t.get("search") is not None]
    # 前 12 个月
    prev12 = [t.get("search") or 0 for t in trends[-24:-12] if t.get("search") is not None]

    avg_recent = statistics.mean(recent12) if recent12 else 0
    avg_prev = statistics.mean(prev12) if prev12 else 0
    if avg_prev > 0:
        yoy = round((avg_recent - avg_prev) * 100 / avg_prev, 1)
    else:
        yoy = None

    # 趋势方向
    if yoy is None:
        direction = "unknown"
    elif yoy > 15:
        direction = "up"
    elif yoy < -15:
        direction = "down"
    else:
        direction = "flat"

    # 季节波动：按日历月跨年平均后再比，避免单月毛刺放大倍数
    season = season_stats(trends)

    return {
        "keyword": main.get("keyword") or keyword,
        "keyword_cn": main.get("keywordCn") or "",
        "monthly_search": main.get("searches"),
        "monthly_purchase": main.get("purchases"),
        "purchase_rate": main.get("purchaseRate"),
        "products": main.get("products"),
        "ad_products": main.get("adProducts"),
        "supply_demand_ratio": main.get("supplyDemandRatio"),
        "avg_price": main.get("avgPrice"),
        "avg_reviews": main.get("avgReviews"),
        "bid": main.get("bid"),
        "bid_min": main.get("bidMin"),
        "bid_max": main.get("bidMax"),
        # 点击量：用来算 CTR 和真实转化率（购买/点击）
        "clicks": main.get("clicks"),
        "impressions": main.get("impressions"),
        "monopoly_click_rate": main.get("monopolyClickRate"),
        "top_asins": [
            {"asin": a.get("asin"), "click_rate": a.get("clickRate"),
             "conv_share": a.get("conversionShareRate")}
            for a in (main.get("monopolyAsinDtos") or [])[:5]
        ],
        "trend_yoy": yoy,
        "trend_direction": direction,
        "seasonality": season["seasonality"],
        "season_strength": season["season_strength"],
        "peak_median": season["peak_median"],
        "peak_month": season["peak_month"],
        "peak_month_label": season["peak_month_label"],
        "peak_months": season["peak_months"],
        "trough_months": season["trough_months"],
        "month_index": season["month_index"],
        "months_covered": season["months_covered"],
        "recent_12_avg": round(avg_recent),
        "trends": [{"month": t.get("month"), "search": t.get("search")} for t in trends[-24:]],
        "related": [
            {"keyword": it.get("keyword"), "searches": it.get("searches"),
             "purchases": it.get("purchases"), "purchase_rate": it.get("purchaseRate"),
             "supply_demand_ratio": it.get("supplyDemandRatio")}
            for it in items[1:11] if it.get("searches")
        ],
    }


def _backfill_season(d: dict[str, Any]) -> dict[str, Any]:
    """老缓存只有 seasonality、没有 month_index，按新口径补算，不重新抓取。"""
    if d.get("month_index") is None and d.get("trends"):
        s = season_stats(d["trends"])
        d.update({
            "seasonality": s["seasonality"],
            "season_strength": s["season_strength"],
            "peak_median": s["peak_median"],
            "peak_month": s["peak_month"],
            "peak_month_label": s["peak_month_label"],
            "peak_months": s["peak_months"],
            "trough_months": s["trough_months"],
            "month_index": s["month_index"],
            "months_covered": s["months_covered"],
        })
    return d


def get(keyword: str, refresh: bool = False, max_age_hours: float = 24) -> dict[str, Any]:
    """获取关键词数据，优先读缓存。"""
    cache = _cache_path(keyword)
    if cache.exists() and not refresh:
        age = (time.time() - cache.stat().st_mtime) / 3600
        if age < max_age_hours:
            try:
                return _backfill_season(json.loads(cache.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                pass

    sys.path.insert(0, str(ROOT))
    import ss_session
    from playwright.sync_api import sync_playwright

    if not ss_session.cdp_alive():
        if not ss_session.ensure_browser():
            return {"error": "无法启动常驻浏览器"}

    with sync_playwright() as p:
        browser, ctx, page = ss_session.connect(p)
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v3/keyword-miner", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

        raw = fetch_keyword(page, keyword)
        if raw.get("error"):
            return raw
        result = analyze(raw, keyword)
        result["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    kw = sys.argv[1] if len(sys.argv) > 1 else "air conditioner cover"
    d = get(kw, refresh="--refresh" in sys.argv)
    if d.get("error"):
        print(f"失败: {d}")
        sys.exit(1)
    print(f"关键词: {d['keyword']} ({d.get('keyword_cn','')})")
    print(f"  月搜索量:  {d.get('monthly_search'):,}" if d.get('monthly_search') else "  月搜索量: —")
    print(f"  月购买量:  {d.get('monthly_purchase')}")
    print(f"  购买率:    {d.get('purchase_rate')}")
    print(f"  商品数:    {d.get('products'):,}" if d.get('products') else "  商品数: —")
    print(f"  需供比:    {d.get('supply_demand_ratio')}")
    print(f"  建议竞价:  ${d.get('bid')} (${d.get('bid_min')}-${d.get('bid_max')})")
    print(f"  同比:      {d.get('trend_yoy')}% ({d.get('trend_direction')})")
    print(f"  季节性:    峰值/谷底 = {d.get('seasonality')}（{d.get('season_strength')}）"
          f" 旺季 {d.get('peak_month_label')}  峰/中位 {d.get('peak_median')}")
    print(f"  头部集中:  {d.get('monopoly_click_rate')}")
