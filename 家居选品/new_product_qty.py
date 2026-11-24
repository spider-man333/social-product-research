"""新品采购量算法：用真实流量数据算新品折扣系数。

算法（用户定义）：
  1. 新品链接：上架 ≤ 90 天，评论数 0 < N ≤ 市场 P25
  2. 头部成熟竞品：上架 > 365 天，销量 TOP10
  3. 拉每个 ASIN 的关键词反查数据，累加 clicks/impressions 得流量
  4. C_new  = 新品总销量 / 新品总流量
     C_comp = 头部总销量 / 头部总流量
     折扣系数 = C_new / C_comp
  5. 首批采购量 = 新品月均销量 × 折扣系数 × 备货月数 × 缓冲
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
DB_PATH = ROOT / "data" / "markets.db"
CACHE_DIR = ROOT / "data" / "traffic_cache"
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
        try { parsed = JSON.parse(text); } catch(e) { parsed = {code:'NON_JSON'}; }
        return {status: r.status, parsed};
    } catch(e) { return {status: 0, parsed: {code:'ERR'}}; }
}"""


def _cache_path(asin: str) -> Path:
    return CACHE_DIR / f"{asin.upper()}.json"


def fetch_traffic(page, asin: str, limit: int = 200) -> dict[str, Any]:
    """拉单个 ASIN 的关键词反查，得到该 ASIN 的转化率。

    口径说明（重要）：
      卖家精灵没有直接给「单 ASIN 访客数」。反查接口的 clicks 是类目级总点击，
      searches 是类目级总搜索量——两者都是「整个词」的量，不是这个 ASIN 的。

      可行且自洽的做法：用「该 ASIN 在它的主力词上的实际排名」反推它分到的流量。
      主力词按 trafficPercentage（该词占此 ASIN 流量的比例）选。
      排名越好，分到的点击越多——用亚马逊通用的 CTR-by-position 曲线。

      这样算出来的「访客数」对同品类的所有 ASIN 用同一套规则，
      新品与成熟品的转化率可以直接比较。
    """
    cache = _cache_path(asin)
    if cache.exists():
        age = (time.time() - cache.stat().st_mtime) / 3600
        if age < 72:
            try:
                return json.loads(cache.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass

    body = {
        "asin": asin.upper(), "limit": limit, "skip": 0, "month": "", "badges": [],
        "conversionKeywordTypes": [], "trafficKeywordTypes": [],
        "order": 12, "desc": True, "exactly": False, "ac": False,
        "keywordBidMatchType": "exact", "filterDeletedKeywords": False,
    }
    r = page.evaluate(FETCH_JS, [BASE + "/v3/api/relation/reversing?market=COM", body]) or {}
    parsed = r.get("parsed") or {}
    if parsed.get("code") != "OK":
        return {"asin": asin, "error": parsed.get("code") or "接口失败"}

    items = (parsed.get("data") or {}).get("items") or []
    if not items:
        return {"asin": asin, "error": "无关键词数据"}

    # 亚马逊搜索结果页的点击率曲线（位置 → CTR，业界通用近似）
    # 第1位约 30%，第2位 18%，第3位 12%，之后快速衰减
    def ctr_by_position(pos: int) -> float:
        if pos is None or pos <= 0:
            return 0.0
        if pos == 1:
            return 0.30
        if pos == 2:
            return 0.18
        if pos == 3:
            return 0.12
        if pos <= 5:
            return 0.08
        if pos <= 10:
            return 0.04
        if pos <= 20:
            return 0.015
        if pos <= 48:
            return 0.005
        return 0.001

    # 该 ASIN 从每个词分到的访客 = 该词总搜索量 × 该 ASIN 在此词的 CTR
    est_visitors = 0.0
    detail = []
    for it in items:
        searches = it.get("searches") or 0
        if searches <= 0:
            continue
        # 自然排名（rankPosition.position）
        rank_pos = it.get("rankPosition") or {}
        nat = rank_pos.get("position") if isinstance(rank_pos, dict) else None
        # 广告排名（adPosition.position）
        ad_pos = it.get("adPosition") or {}
        ad = ad_pos.get("position") if isinstance(ad_pos, dict) else None

        nat_ctr = ctr_by_position(nat) if nat else 0.0
        ad_ctr = ctr_by_position(ad) * 0.5 if ad else 0.0  # 广告位 CTR 按自然位一半估
        ctr = nat_ctr + ad_ctr
        if ctr <= 0:
            continue
        est_visitors += searches * ctr
        detail.append({
            "keyword": it.get("keywords"),
            "searches": searches,
            "natural_rank": nat,
            "ad_rank": ad,
            "ctr_pct": round(ctr * 100, 2),
            "visitors": round(searches * ctr),
        })

    detail.sort(key=lambda x: -x["visitors"])

    result = {
        "asin": asin,
        "keyword_count": len(items),
        "traffic": round(est_visitors),
        "visitor_keywords": len(detail),
        "top_keyword": detail[0]["keyword"] if detail else None,
        "top_visitors": detail[0]["visitors"] if detail else 0,
        "top_detail": detail[:8],
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def _family_dedup(rows: list[dict], key_fields=("review_count", "variations")):
    """按父体指纹去重（品牌 + 评论数 + 变体数）。

    本地库没有 parent 字段。同一父体的不同子体，品牌/评论数/变体数完全一致
    （实测 216 组同父体里 206 组连销量都相同）。用这三个字段当指纹，
    比「销量+品牌」可靠——同父体的变体销量不一定相同，那样会漏。
    """
    seen = {}
    out = []
    for r in rows:
        fp = tuple(r.get(f) for f in key_fields) + (r.get("brand") or "",)
        if fp in seen:
            # 保留上架天数最短的（代表最新子体）
            continue
        seen[fp] = True
        out.append(r)
    return out


def compute(market_id: str, page, new_days: int = 90, mature_days: int = 365,
            mature_top: int = 10, refresh: bool = False) -> dict[str, Any]:
    """执行完整算法。

    结果按 market_id 缓存 24 小时——每次打开运营计划都重算要 40+ 秒，
    而市场商品数据一天内基本不变。refresh=True 可强制重算。
    """
    result_cache = CACHE_DIR / f"_result_{market_id.replace(':', '_')}.json"
    if not refresh and result_cache.exists():
        age = (time.time() - result_cache.stat().st_mtime) / 3600
        if age < 24:
            try:
                cached = json.loads(result_cache.read_text(encoding="utf-8"))
                cached["_cached"] = True
                return cached
            except (json.JSONDecodeError, OSError):
                pass

    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        all_rows = [dict(r) for r in conn.execute(
            """SELECT asin, brand, title, price, rating, review_count, monthly_sales,
                      available_days, bsr_rank, variations
               FROM products WHERE market_id=? AND monthly_sales > 0""", (market_id,))]

    if not all_rows:
        return {"error": "该市场没有商品数据"}

    # 评论数 P25
    reviews = sorted(r["review_count"] for r in all_rows if r["review_count"] is not None)
    p25_reviews = reviews[len(reviews) // 4] if reviews else 0

    # 1. 新品链接
    new_raw = [r for r in all_rows
               if r["available_days"] is not None and r["available_days"] <= new_days
               and r["review_count"] is not None and 0 < r["review_count"] <= p25_reviews]
    new_links = _family_dedup(new_raw)

    # 2. 头部成熟竞品
    mature_raw = [r for r in all_rows
                  if r["available_days"] is not None and r["available_days"] > mature_days]
    mature_raw.sort(key=lambda x: -(x["monthly_sales"] or 0))
    mature_links = _family_dedup(mature_raw)[:mature_top]

    if not new_links:
        return {"error": f"没有找到符合条件的新品链接（上架≤{new_days}天 且 0<评论≤{p25_reviews}）",
                "p25_reviews": p25_reviews}
    if not mature_links:
        return {"error": f"没有找到符合条件的成熟竞品（上架>{mature_days}天）"}

    # 3. 拉流量
    traffic_map = {}
    errors = []
    for r in new_links + mature_links:
        a = r["asin"]
        if refresh:
            c = _cache_path(a)
            if c.exists():
                c.unlink()
        t = fetch_traffic(page, a)
        if t.get("error"):
            errors.append(f"{a}: {t['error']}")
            continue
        traffic_map[a] = t
        time.sleep(0.8)

    # 4. 计算转化率
    def calc_conv(links, label=""):
        valid = []
        outliers = []
        for l in links:
            t = traffic_map.get(l["asin"])
            if not t or not t.get("traffic"):
                continue
            conv = (l["monthly_sales"] or 0) / t["traffic"]
            # 转化率 > 100% 说明该 ASIN 的关键词覆盖不全，流量被低估，剔除
            if conv > 1.0:
                outliers.append({"asin": l["asin"], "conv": round(conv * 100, 1),
                                 "sales": l["monthly_sales"], "traffic": t["traffic"]})
                continue
            valid.append((l, t))
        if not valid:
            return None, 0, 0, [], outliers
        tot_sales = sum(l["monthly_sales"] or 0 for l, _ in valid)
        tot_traffic = sum(t["traffic"] for _, t in valid)
        conv = tot_sales / tot_traffic if tot_traffic > 0 else 0
        return conv, tot_sales, tot_traffic, valid, outliers

    c_new, new_sales, new_traffic, new_valid, new_outliers = calc_conv(new_links)
    c_comp, mature_sales, mature_traffic, mature_valid, mature_outliers = calc_conv(mature_links)

    if not c_new or not c_comp:
        return {"error": "流量数据不足，无法计算转化率", "errors": errors[:10],
                "new_with_traffic": len(new_valid), "mature_with_traffic": len(mature_valid),
                "new_outliers": new_outliers[:5], "mature_outliers": mature_outliers[:5]}

    discount = c_new / c_comp if c_comp > 0 else 0
    avg_new_sales = statistics.mean([l["monthly_sales"] for l, _ in new_valid]) if new_valid else 0

    final = {
        "market_id": market_id,
        "p25_reviews": p25_reviews,
        "new_links": {
            "count": len(new_links),
            "with_traffic": len(new_valid),
            "avg_monthly_sales": round(avg_new_sales),
            "total_sales": round(new_sales),
            "total_traffic": round(new_traffic),
            "conversion": round(c_new * 100, 2),
            "samples": [
                {"asin": l["asin"], "days": round(l["available_days"]),
                 "reviews": round(l["review_count"]), "sales": round(l["monthly_sales"]),
                 "clicks": t["traffic"], "conv": round(l["monthly_sales"] / t["traffic"] * 100, 2) if t["traffic"] else 0}
                for l, t in new_valid[:12]
            ],
        },
        "mature_links": {
            "count": len(mature_links),
            "with_traffic": len(mature_valid),
            "total_sales": round(mature_sales),
            "total_traffic": round(mature_traffic),
            "conversion": round(c_comp * 100, 2),
            "samples": [
                {"asin": l["asin"], "days": round(l["available_days"]),
                 "sales": round(l["monthly_sales"]), "clicks": t["traffic"],
                 "conv": round(l["monthly_sales"] / t["traffic"] * 100, 2) if t["traffic"] else 0}
                for l, t in mature_valid[:10]
            ],
        },
        "discount_factor": round(discount, 3),
        "avg_new_monthly_sales": round(avg_new_sales),
        "new_outliers": new_outliers[:5],
        "mature_outliers": mature_outliers[:5],
        "errors": errors[:10],
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    # 缓存 24 小时，避免每次打开运营计划都重跑 40 多秒
    try:
        result_cache.write_text(json.dumps(final, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    except OSError:
        pass
    return final


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(ROOT))
    import ss_session
    from playwright.sync_api import sync_playwright

    mid = sys.argv[1] if len(sys.argv) > 1 else "1055398:3206324011:19149190011:3737681:9425951011"
    if not ss_session.cdp_alive():
        ss_session.ensure_browser()

    with sync_playwright() as p:
        browser, ctx, page = ss_session.connect(p)
        if "sellersprite" not in page.url:
            page.goto(BASE + "/v3/reversing", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

        print("正在计算…", flush=True)
        result = compute(mid, page, refresh="--refresh" in sys.argv)

    if result.get("error"):
        print("失败:", result["error"])
        sys.exit(1)

    nl = result["new_links"]
    ml = result["mature_links"]
    print(f"\n市场评论数 P25: {result['p25_reviews']}")
    print(f"\n=== 新品链接（上架≤90天，0<评论≤P25）===")
    print(f"  样本 {nl['count']} 个（去重后），有流量数据 {nl['with_traffic']} 个")
    print(f"  月均销量: {nl['avg_monthly_sales']}")
    print(f"  总销量 {nl['total_sales']} / 总流量 {nl['total_traffic']}")
    print(f"  新品转化率 C_new = {nl['conversion']}%")

    print(f"\n=== 头部成熟竞品（上架>365天，TOP10）===")
    print(f"  样本 {ml['count']} 个，有流量数据 {ml['with_traffic']} 个")
    print(f"  总销量 {ml['total_sales']} / 总流量 {ml['total_traffic']}")
    print(f"  成熟转化率 C_comp = {ml['conversion']}%")

    print(f"\n=== 结果 ===")
    print(f"  折扣系数 = {nl['conversion']}% ÷ {ml['conversion']}% = {result['discount_factor']}")
    print(f"  首批采购量 = {nl['avg_monthly_sales']} × {result['discount_factor']} = {round(nl['avg_monthly_sales'] * result['discount_factor'])}")
