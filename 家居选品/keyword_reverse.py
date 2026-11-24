"""ASIN 反查全部流量词：汇总搜索量、筛选核心词与广告词。

数据源：卖家精灵关键词反查（/v3/api/relation/reversing）
给出一个 ASIN，返回它带来的所有搜索词，以及每个词的：
  月搜索量、月购买量、购买率、自然排名、广告排名、流量占比、转化占比、标题密度、SPR

用途：
  1. 需求验证：汇总所有词的总搜索量，比单个词准
  2. Listing：核心词进标题，场景词进五点
  3. 广告：按搜索量×转化占比排序，选出该投的词
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
CACHE_DIR = ROOT / "data" / "reverse_cache"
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


def _cache_path(asin: str) -> Path:
    return CACHE_DIR / f"{asin.upper()}.json"


def fetch_raw(page, asin: str, limit: int = 200) -> dict[str, Any]:
    """调反查接口拿全部关键词。"""
    body = {
        "asin": asin.upper(), "limit": limit, "skip": 0, "month": "", "badges": [],
        "conversionKeywordTypes": [], "trafficKeywordTypes": [],
        "order": 12, "desc": True, "exactly": False, "ac": False,
        "keywordBidMatchType": "exact", "filterDeletedKeywords": False,
    }
    r = page.evaluate(FETCH_JS, [BASE + "/v3/api/relation/reversing?market=COM", body]) or {}
    parsed = r.get("parsed") or {}
    if parsed.get("code") != "OK":
        return {"error": parsed.get("code") or "接口失败",
                "message": parsed.get("message") or str(parsed)[:120]}
    return parsed.get("data") or {}


def _filter_relevant(rows: list[dict], asin_title: str = "") -> tuple[list[dict], list[dict]]:
    """按品类核心词过滤掉无关关键词。

    反查接口会带回同一店铺/同一广告活动的其它品类的词
    （如空调罩 ASIN 带出 patio furniture covers、bbq grill cover）。

    判定规则：
      1. 关键词里出现种子的核心名词（air conditioner / ac / hvac 都算）
      2. 或者与种子标题的二元组有交集
    """
    import re as _re

    if not asin_title:
        return rows, []

    STOP = {
        "for", "with", "and", "the", "a", "an", "of", "to", "in", "on", "by",
        "set", "pack", "cover", "covers", "large", "small", "heavy", "duty",
        "waterproof", "outdoor", "outside", "inside", "universal", "inch",
        "inches", "black", "grey", "white", "beige", "brown",
    }

    # 从种子标题提取核心品类词组
    title_lower = (asin_title or "").lower()
    # 空调类：air conditioner / ac / hvac / a/c 视为同一组
    ac_terms = {"air conditioner", "airconditioner", "ac", "a/c", "hvac", "air con"}
    is_ac = any(t in title_lower for t in ("air conditioner", "airconditioner", "ac ", "hvac"))

    def _norm(text: str) -> str:
        """归一化：把 ac/a/c/airconditioner 统一成 air conditioner。"""
        t = (text or "").lower()
        t = _re.sub(r"\ba\s*/\s*c\b", "air conditioner", t)
        t = _re.sub(r"\bairconditioner\b", "air conditioner", t)
        t = _re.sub(r"\bhvac\b", "air conditioner", t)
        t = _re.sub(r"(?<![a-z])ac(?![a-z])", "air conditioner", t)
        return t

    # 单复数归一：travel pillows → travel pillow。
    # 不归一会把标题里的 "Travel Pillows" 和关键词 "travel pillow" 判成无关，
    # 实测因此丢掉了 23 万搜索量的主词和 8 万级的长尾词。
    def _singular(w: str) -> str:
        if len(w) <= 4:
            return w
        if w.endswith("ies") and len(w) > 5:
            return w[:-3] + "y"
        if w.endswith(("ches", "shes", "sses", "xes", "zes")):
            return w[:-2]
        if w.endswith("ss"):
            return w
        if w.endswith("s"):
            return w[:-1]
        return w

    def bigrams(text: str) -> set[str]:
        ws = [_singular(w) for w in _re.findall(r"[a-z]{3,}", _norm(text)) if w not in STOP]
        return {f"{ws[i]} {ws[i+1]}" for i in range(len(ws) - 1)}

    seed_bg = bigrams(asin_title)
    if not seed_bg and not is_ac:
        return rows, []

    kept, dropped = [], []
    for r in rows:
        kw = r.get("keyword") or ""
        kw_norm = _norm(kw)
        kw_bg = bigrams(kw)

        # 规则1：二元组有交集
        if kw_bg & seed_bg:
            kept.append(r)
            continue
        # 规则2：空调类关键词，含 air conditioner 且含 cover
        if is_ac and "air conditioner" in kw_norm and ("cover" in kw_norm or "covers" in kw_norm):
            kept.append(r)
            continue
        dropped.append(r)
    return kept, dropped


def analyze(data: dict[str, Any], asin: str, asin_title: str = "") -> dict[str, Any]:
    """汇总关键词数据，分三类：核心词、流量词、广告词。"""
    items = data.get("items") or data.get("list") or []
    if not items:
        return {"error": "接口返回 0 个关键词", "asin": asin}

    # 字段名兼容（不同版本可能不同）
    def g(it, *keys, default=None):
        for k in keys:
            if k in it and it[k] is not None:
                return it[k]
        return default

    rows = []
    for it in items:
        vol = g(it, "searches", "searchVolume", "monthSearch")
        if vol is None:
            continue
        # 自然排名（rankPosition 是个对象）
        rank_pos = it.get("rankPosition") or {}
        ad_pos = it.get("adPosition") or {}
        rows.append({
            "keyword": g(it, "keywords", "keyword", "kw", default=""),
            "keyword_cn": g(it, "keywordCn", default=""),
            "searches": vol,
            "purchases": g(it, "purchases", "purchaseCount"),
            "clicks": g(it, "clicks", "clickCount"),
            "impressions": g(it, "impressions"),
            "purchase_rate": g(it, "purchaseRate", "buyRate"),
            "traffic_pct": g(it, "trafficPercentage", "trafficPct"),
            "conversion_pct": g(it, "conversionShareRate", "conversionPct"),
            "natural_rank": rank_pos.get("position") if isinstance(rank_pos, dict) else None,
            "ad_rank": ad_pos.get("position") if isinstance(ad_pos, dict) else None,
            "natural_ratio": g(it, "naturalRatio"),
            "ad_ratio": g(it, "adRatio"),
            "title_density": g(it, "titleDensityExact", "titleDensity"),
            "cpr": g(it, "cprExact", "spr"),
            "products": g(it, "products", "productCount"),
            "bid": g(it, "bid", "suggestBid"),
            "bid_max": g(it, "bidMax"),
            "bid_min": g(it, "bidMin"),
            "growth": g(it, "searchesGrowth", "yearlyGrowthRate"),
            "positions": g(it, "position", default=""),
            "badges": g(it, "badges", default=[]),
        })

    if not rows:
        return {"error": "关键词列表为空", "asin": asin}

    # 过滤掉无关品类（如空调罩 ASIN 带出的 patio furniture covers）
    if asin_title:
        rows, dropped = _filter_relevant(rows, asin_title)
    else:
        dropped = []

    # 总搜索量（同 ASIN 带来的所有词）
    total_search = sum(r["searches"] or 0 for r in rows)
    # 去重后的搜索量估算：头部词贡献大部分流量，简单加总会重复计算
    # 用「流量占比」加权更准，没有就用加总
    with_traffic = [r for r in rows if r.get("traffic_pct")]
    if with_traffic:
        # 用流量占比归一化后估算真实总曝光
        pct_sum = sum(r["traffic_pct"] for r in with_traffic)
        est_total = sum(r["searches"] for r in with_traffic) if pct_sum > 0 else total_search
    else:
        est_total = total_search

    # 按搜索量排序
    rows.sort(key=lambda x: -(x["searches"] or 0))

    # 每个关键词的独立 ACOS（需要该词的 clicks / purchases / bid）
    # 注意：clicks/purchases 是「该关键词在整个类目下的」数据，不是单个 ASIN 的。
    # 已验证：3 个不同 ASIN 在同一关键词上的 clicks 完全相同。
    kw_acos = []
    for r in rows:
        bid = r.get("bid")
        clicks = r.get("clicks")
        purchases = r.get("purchases")
        if not bid or not clicks or not purchases:
            continue
        # 样本太小不可靠：点击少于 50 次的词，CVR 波动极大（1 次购买就能让 CVR 翻倍）
        if clicks < 50:
            continue
        cvr = purchases / clicks          # 该词的购买/点击
        kw_acos.append({
            **r,
            "cvr": round(cvr * 100, 2),
            "ctr": round(clicks / r["searches"] * 100, 1) if r["searches"] else None,
        })
    # 按 CVR 降序（转化越好的词越值得投）
    kw_acos.sort(key=lambda x: -(x["cvr"] or 0))

    # 核心词：搜索量 TOP + 自然排名靠前
    core = [r for r in rows if (r["searches"] or 0) >= 5000][:10]

    # 广告词：有广告排名 + 转化尚可
    ad_words = sorted(
        [r for r in rows if r.get("ad_rank") or (r.get("bid") and r["bid"] > 0)],
        key=lambda x: -((x["searches"] or 0) * (x.get("conversion_pct") or 0.01))
    )[:15]

    # 长尾词：搜索量 500-5000，竞争小
    long_tail = [r for r in rows if 500 <= (r["searches"] or 0) < 5000][:15]

    # 统计
    searches_list = [r["searches"] for r in rows if r["searches"]]
    bids = [r["bid"] for r in rows if r.get("bid")]

    return {
        "asin": asin,
        "asin_title": asin_title,
        "keyword_count": len(rows),
        "dropped_count": len(dropped),
        "dropped_keywords": [
            {"keyword": r.get("keyword"), "searches": r.get("searches")} for r in dropped[:10]
        ],
        "total_search_sum": total_search,
        "est_total_search": est_total,
        "median_search": round(statistics.median(searches_list)) if searches_list else 0,
        "avg_bid": round(statistics.mean(bids), 2) if bids else None,
        "bid_min": min(bids) if bids else None,
        "bid_max": max(bids) if bids else None,
        "core_keywords": core,
        "ad_keywords": ad_words,
        "long_tail": long_tail,
        "kw_acos_data": kw_acos[:60],
        "all_keywords": rows[:100],
    }


def get(asin: str, refresh: bool = False, max_age_hours: float = 24, asin_title: str = "") -> dict[str, Any]:
    cache = _cache_path(asin)
    if cache.exists() and not refresh:
        age = (time.time() - cache.stat().st_mtime) / 3600
        if age < max_age_hours:
            try:
                return json.loads(cache.read_text(encoding="utf-8"))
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
            page.goto(BASE + "/v3/keyword-reverse", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

        raw = fetch_raw(page, asin)
        if raw.get("error"):
            return raw
        result = analyze(raw, asin, asin_title)
        if not result.get("error"):
            result["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    target = sys.argv[1] if len(sys.argv) > 1 else "B0B4D192HV"
    d = get(target, refresh="--refresh" in sys.argv)
    if d.get("error"):
        print(f"失败: {d}")
        sys.exit(1)

    print(f"ASIN {d['asin']}")
    print(f"  关键词数: {d['keyword_count']}")
    print(f"  搜索量加总: {d['total_search_sum']:,}")
    print(f"  中位搜索量: {d['median_search']:,}")
    print(f"  平均竞价: ${d['avg_bid']} (${d['bid_min']}-${d['bid_max']})")

    print(f"\n=== 核心词（搜索量 ≥5000）{len(d['core_keywords'])} 个 ===")
    for k in d["core_keywords"]:
        print(f"  {k['keyword'][:38]:40} 搜{k['searches']:>7,}  自然排名{k['natural_rank'] or '—':>6}")

    print(f"\n=== 广告词（按搜索量×转化排序）{len(d['ad_keywords'])} 个 ===")
    for k in d["ad_keywords"][:10]:
        print(f"  {k['keyword'][:38]:40} 搜{k['searches']:>7,}  竞价${k['bid'] or '—'}")

    print(f"\n=== 长尾词 {len(d['long_tail'])} 个 ===")
    for k in d["long_tail"][:8]:
        print(f"  {k['keyword'][:38]:40} 搜{k['searches']:>7,}")
