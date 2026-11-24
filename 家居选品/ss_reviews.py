"""卖家精灵评论抓取：直接按 ASIN 拉全量评论（免费接口，不消耗 AI 额度）。

接口：POST /v3/api/review-analysis/comment
参数：{asin, market, pageNum, pageSize, keyword, order, starList, typeList, variations}

用法：
    python ss_reviews.py B0B4D192HV [ASIN2 ...] [--pages=10] [--top=5]
"""

from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"D:\家居选品")
PROFILE = ROOT / "data" / "login-profile"
OUT_DIR = ROOT / "data" / "ss_reviews"
BASE = "https://www.sellersprite.com"
MARKET = "US"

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


def normalize(raw: dict, asin: str) -> dict:
    """把卖家精灵的评论结构统一成内部格式。"""
    star = raw.get("star") or raw.get("starNum") or raw.get("rating") or 0
    ts = raw.get("date") or raw.get("reviewTime") or raw.get("reviewDate")
    period = ""
    if isinstance(ts, (int, float)) and ts > 0:
        from datetime import datetime, timezone
        period = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m")
    elif isinstance(ts, str) and len(ts) >= 7:
        period = ts[:7]
    return {
        "star": star,
        "title": (raw.get("title") or raw.get("reviewTitle") or "")[:200],
        "content": (raw.get("content") or raw.get("reviewContent") or "")[:1500],
        "period": period,
        "variant": (raw.get("variant") or raw.get("attributes") or raw.get("sku") or "")[:120],
        "asin": raw.get("asin") or asin,
    }


def collect(page, asin: str, max_pages: int = 10, page_size: int = 50) -> dict:
    all_reviews: list[dict] = []
    seen: set[str] = set()
    total = None
    for page_num in range(1, max_pages + 1):
        body = {
            "asin": asin, "market": MARKET, "pageNum": page_num, "pageSize": page_size,
            "keyword": "", "order": {"fieldName": "date", "sort": 1},
            "starList": [], "typeList": [], "variations": [],
        }
        r = page.evaluate(FETCH_JS, [BASE + "/v3/api/review-analysis/comment", body]) or {}
        parsed = r.get("parsed") or {}
        if parsed.get("code") != "OK":
            print(f"    第 {page_num} 页失败：{parsed.get('code')}", flush=True)
            break
        data = parsed.get("data") or {}
        if total is None:
            total = data.get("total")
            print(f"    服务端标注 {total} 条评论", flush=True)
        items = data.get("items") or []
        if not items:
            break
        new = 0
        for it in items:
            rev = normalize(it, asin)
            key = f"{rev['title'][:60]}|{rev['content'][:80]}"
            if key in seen:
                continue
            seen.add(key)
            all_reviews.append(rev)
            new += 1
        print(f"    第 {page_num} 页 → {len(items)} 条 / 新增 {new}（累计 {len(all_reviews)}）", flush=True)
        if len(all_reviews) >= (total or 0):
            break
        if new == 0:
            break
        time.sleep(random.uniform(1.2, 2.2))
    return {"asin": asin, "total": total, "count": len(all_reviews), "reviews": all_reviews}


def stats(reviews: list[dict]) -> dict:
    if not reviews:
        return {"total": 0}
    from collections import Counter
    dist = Counter(int(r.get("star") or 0) for r in reviews)
    neg = sum(v for k, v in dist.items() if 0 < k <= 3)
    star2 = sum(v for k, v in dist.items() if k == 2)
    star1 = sum(v for k, v in dist.items() if k == 1)
    return {
        "total": len(reviews),
        "star_dist": {str(k): dist.get(k, 0) for k in range(1, 6)},
        "neg_count": neg,
        "neg_rate": round(neg * 100 / len(reviews), 1),
        "star1": star1, "star2": star2,
    }


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    max_pages = 10
    for a in sys.argv[1:]:
        if a.startswith("--pages="):
            max_pages = max(1, int(a.split("=", 1)[1]))
    asins = [a.strip().upper() for a in args if a.strip()]
    if not asins:
        print("用法：python ss_reviews.py ASIN [ASIN ...] [--pages=10]")
        sys.exit(1)

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True, locale="zh-CN",
            args=["--disable-blink-features=AutomationControlled", "--window-position=80,50"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(BASE + "/v3/review-analysis", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3500)
        print(f"页面：{page.title()[:60]}", flush=True)

        results = []
        for idx, asin in enumerate(asins, 1):
            print(f"\n[{idx}/{len(asins)}] {asin}", flush=True)
            data = collect(page, asin, max_pages=max_pages)
            st = stats(data["reviews"])
            data["stats"] = st
            data["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            out = OUT_DIR / f"{asin}.json"
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            results.append({"asin": asin, "count": data["count"], "neg_rate": st.get("neg_rate")})
            print(f"  → {data['count']} 条，差评率 {st.get('neg_rate')}%，已存 {out.name}", flush=True)
            if idx < len(asins):
                wait = random.uniform(3, 6)
                time.sleep(wait)

        print("\n=== 汇总 ===", flush=True)
        for r in results:
            print(f"  {r['asin']}: {r['count']} 条，差评率 {r['neg_rate']}%", flush=True)
        ctx.close()


if __name__ == "__main__":
    main()
