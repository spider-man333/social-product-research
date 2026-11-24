"""浏览器内深挖采集：在已登录的卖家精灵页面里用 fetch 打接口，把评论与群落拉回来。

为什么不能直接用 urllib：卖家精灵的评论/商品检索接口要求浏览器会话，
带过期 Cookie 反而被判 ERR_GLOBAL_SESSION_EXPIRED，只有页面内 fetch（credentials: include）才稳。

用法：
    python deepdive_browser.py B0CQMW86M5 [B07QKSV72H ...]

首次运行会弹出一个独立 Chrome 窗口，请在其中登录卖家精灵；登录态保存在
data/deepdive-profile，之后重跑无需再登录。结果落到 data/deepdive/<ASIN>.json。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import deepdive  # noqa: E402

PROFILE = ROOT / "data" / "deepdive-profile"
OUT_DIR = ROOT / "data" / "deepdive"
BASE = "https://www.sellersprite.com"
PAGE_URL = f"{BASE}/v3/review-analysis"
LOGIN_WAIT_SECONDS = 1200

FETCH_JS = """async ([url, method, body]) => {
    const opt = {method, credentials: 'include', headers: {'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'}};
    if (body) opt.body = JSON.stringify(body);
    try {
        const r = await fetch(url, opt);
        const text = await r.text();
        let parsed = null;
        try { parsed = JSON.parse(text); } catch (e) { parsed = {code: 'ERR_NON_JSON', text: text.slice(0, 300)}; }
        return {status: r.status, parsed};
    } catch (e) {
        return {status: 0, parsed: {code: 'ERR_FETCH', text: String(e)}};
    }
}"""


def _call(page, url: str, method: str = "POST", body: dict | None = None) -> dict:
    result = page.evaluate(FETCH_JS, [url, method, body])
    return (result or {}).get("parsed") or {}


def _session_ok(page) -> bool:
    probe = _call(page, f"{BASE}/v3/api/product-research", "POST", deepdive._product_body(asin="B0CQMW86M5", size=1))
    return probe.get("code") == "OK"


def _wait_login(page, timeout: int = LOGIN_WAIT_SECONDS) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _session_ok(page):
            return True
        time.sleep(4)
    return False


def _collect_via_browser(page, asin: str) -> dict:
    """在页面上下文里完成：种子 → 家族 → 群落 → 趋势 → 评论。"""
    seed_raw = None
    payload = _call(page, deepdive.PRODUCT_URL, "POST", deepdive._product_body(asin=asin, size=5))
    items = deepdive._items(payload)
    for item in items:
        if (item.get("asin") or "").upper() == asin.upper():
            seed_raw = item
            break
    if seed_raw is None and items:
        seed_raw = items[0]

    source = "browser"
    if seed_raw is None:
        seed_raw = deepdive.local_seed(ROOT / "data" / "markets.db", asin)
        source = "local" if seed_raw else source
    if seed_raw is None:
        return {"asin": asin, "error": "卖家精灵与本地商品库都找不到该 ASIN"}

    seed = deepdive._compact(seed_raw)

    siblings_raw: list[dict] = [seed_raw]
    parent = (seed_raw.get("parent") or "").strip()
    brand = (seed_raw.get("brand") or "").strip()
    if parent and brand:
        sib_payload = _call(page, deepdive.PRODUCT_URL, "POST", deepdive._product_body(brand=brand, size=100))
        siblings_raw = [i for i in deepdive._items(sib_payload) if (i.get("parent") or "") == parent] or [seed_raw]

    community_raw = deepdive.fetch_community(seed_raw, "")  # 先用游客 API 试
    community_source = "sellersprite"
    if not community_raw:
        node_path = (seed_raw.get("nodeIdPath") or "").strip()
        body = deepdive._product_body(size=200)
        if node_path:
            body["nodeIdPaths"] = [node_path]
            body["nodeIdPath"] = node_path
        comm_payload = _call(page, deepdive.PRODUCT_URL, "POST", body)
        community_raw = deepdive._items(comm_payload)
    if not community_raw:
        community_raw = deepdive.local_community(ROOT / "data" / "markets.db", seed_raw)
        community_source = "local" if community_raw else community_source

    seed_price = deepdive._num(seed_raw.get("price")) or 0
    filtered = []
    for item in community_raw:
        if parent and (item.get("parent") or "") == parent:
            continue
        price = deepdive._num(item.get("price"))
        if seed_price and price is not None and (price < seed_price * 0.4 or price > seed_price * 2.5):
            continue
        filtered.append(item)
    community = deepdive._collapse_community([deepdive._compact(i) for i in filtered])[: deepdive.COMMUNITY_SIZE]
    community = [c for c in community if deepdive._same_category(seed.get("title") or "", c.get("title") or "")]

    trends: dict[str, list] = {}
    for item in siblings_raw:
        sib_asin = item.get("asin")
        if not sib_asin:
            continue
        trend_payload = _call(page, deepdive.TREND_URL.format(market=deepdive.MARKET_ID, asin=sib_asin), "GET")
        trends[sib_asin] = (trend_payload.get("data") or {}).get("trend") or []

    family = deepdive._family(siblings_raw, trends) if len(siblings_raw) > 1 else None

    # 评论：种子 + 其它子体，全星级
    raw_reviews: list[dict] = []
    review_error = None
    targets = [seed["asin"]] + [i.get("asin") for i in siblings_raw if i.get("asin") and i.get("asin") != seed["asin"]]
    for target in targets[:6]:
        for page_num in range(1, deepdive.REVIEW_PAGES + 1):
            body = {
                "asin": target, "keyword": "", "market": "US",
                "pageNum": page_num, "pageSize": deepdive.REVIEW_PAGE_SIZE,
                "reviewEndTime": None, "reviewStartTime": None,
                "order": {"fieldName": "date", "sort": 1},
                "starList": [], "typeList": [], "variations": [],
            }
            payload = _call(page, deepdive.COMMENT_URL, "POST", body)
            if payload.get("code") != "OK":
                review_error = payload.get("code") or "ERR"
                break
            page_items = deepdive._items(payload)
            for item in page_items:
                item["_asin"] = target
            raw_reviews.extend(page_items)
            if len(page_items) < deepdive.REVIEW_PAGE_SIZE:
                break
            time.sleep(0.8)
        if review_error:
            break

    seen: set[str] = set()
    reviews: list[dict] = []
    for raw in raw_reviews:
        review = deepdive._normalize_review(raw, raw.get("_asin") or seed["asin"] or "")
        key = f"{review['title'][:60]}|{review['content'][:80]}"
        if key in seen:
            continue
        seen.add(key)
        reviews.append(review)

    brand_of = {i.get("asin") or "": i.get("brand") or "" for i in siblings_raw}
    brand_of.setdefault(seed["asin"] or "", seed.get("brand") or "")
    analysis = (
        deepdive.analyze_reviews(reviews, brand_of=brand_of)
        if reviews else {"available": False, "reason": review_error or "无评论语料"}
    )

    result = {
        "asin": asin,
        "fetched_at": deepdive._now(),
        "source": {"seed": source, "community": community_source},
        "seed": seed,
        "siblings": [deepdive._compact(i) for i in siblings_raw],
        "community": community,
        "family": family,
        "trend": trends.get(seed["asin"] or "", []),
        "trends": trends,
        "reviews": reviews,
        "review_error": review_error,
        "review_analysis": analysis,
        "stats": deepdive._stats(seed, [], community),
        "insights": deepdive._insights(seed, [], community, family, analysis),
        "decision": deepdive._decision(seed, [], community, family, analysis),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"{asin}.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def main() -> None:
    asins = [a.strip().upper() for a in sys.argv[1:] if a.strip()]
    if not asins:
        print("用法：python deepdive_browser.py ASIN [ASIN ...]")
        sys.exit(1)

    PROFILE.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            print(f"页面打开异常（可忽略）：{exc}", flush=True)

        print("正在检查卖家精灵登录态…", flush=True)
        if not _session_ok(page):
            print(f"未登录。请在弹出的 Chrome 窗口中登录卖家精灵（最长等待 {LOGIN_WAIT_SECONDS // 60} 分钟）…", flush=True)
            if not _wait_login(page):
                print("等待登录超时。", flush=True)
                context.close()
                sys.exit(2)
        print("登录态有效，开始采集。", flush=True)

        for index, asin in enumerate(asins, 1):
            print(f"[{index}/{len(asins)}] 深挖 {asin} …", flush=True)
            try:
                result = _collect_via_browser(page, asin)
            except Exception as exc:  # noqa: BLE001
                print(f"  失败：{exc}", flush=True)
                continue
            if result.get("error"):
                print(f"  失败：{result['error']}", flush=True)
                continue
            analysis = result.get("review_analysis") or {}
            print(
                f"  完成：群落 {len(result['community'])} · 家族 {len((result.get('family') or {}).get('children', []))} 子体 · "
                f"趋势 {len(result['trend'])} 点 · 评论 {analysis.get('total', 0)} 条",
                flush=True,
            )
        context.close()
    print(f"结果目录：{OUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
