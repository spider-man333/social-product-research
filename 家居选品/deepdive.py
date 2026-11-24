"""选后深挖（第三步）：给定一个 ASIN，产出竞品群落、家族解构、趋势、评论归因。

数据来源（均为卖家精灵前端同款接口）：
  - POST /v3/api/product-research          竞品群落（按品牌 / 节点 / ASIN 检索，无需登录）
  - GET  /v3/api/trends/amz-unit-trend/... 父子体月度销量与价格趋势（无需登录）
  - POST /v3/api/review-analysis/comment   评论原文（需要登录态，过期会返回 ERR_GLOBAL_SESSION_EXPIRED）

设计原则：
  - 群落、家族、趋势只要网络可用就能算；评论归因缺登录态时降级为「未采集」，不阻塞其它面板。
  - 所有网络结果落盘到 data/deepdive/<ASIN>.json，重复打开不再打接口。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BASE = "https://www.sellersprite.com"
PRODUCT_URL = BASE + "/v3/api/product-research"
TREND_URL = BASE + "/v3/api/trends/amz-unit-trend/{market}/{asin}"
COMMENT_URL = BASE + "/v3/api/review-analysis/comment"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Origin": BASE,
    "Referer": BASE + "/v3/product-research",
    "X-Requested-With": "XMLHttpRequest",
    "Content-Type": "application/json",
}

MARKET_ID = 1
COMMUNITY_SIZE = 40
REVIEW_PAGES = 3
REVIEW_PAGE_SIZE = 50
THROTTLE = 1.2

# 差评痛点词典：一条评论命中任一正则即计入该痛点。词根按家居/家居用品通用场景设计，
# 品类专有词由调用方通过 extra_pains 追加。
PAIN_RULES: dict[str, str] = {
    "质量差·易坏": r"(broke|broken|broke after|fell apart|cheaply made|flimsy|poor quality|defective|stopped working|quit working)",
    "尺寸不符": r"(too small|too large|smaller than|bigger than|doesn't fit|didn't fit|not the size|wrong size|dimensions)",
    "缺件·发错": r"(missing|not included|wrong item|wrong color|incomplete|only received|didn't come with|arrived without)",
    "破损·包装": r"(damaged|broken in shipping|dented|scratched|cracked|arrived broken|poorly packaged|packaging)",
    "气味·异味": r"(smell|smells|odor|odour|stinks|chemical smell|off-gassing|fumes)",
    "安装困难": r"(hard to install|difficult to install|instructions|confusing|no instructions|assembly|install)",
    "使用不便": r"(hard to use|difficult to use|awkward|cumbersome|annoying to|takes forever|inconvenient)",
    "清洁麻烦": r"(hard to clean|difficult to clean|can't clean|cannot clean|stains|washing|dishwasher|rust)",
    "不稳固": r"(wobbl|unstable|tips over|tipped over|falls over|not sturdy|not stable|shaky)",
    "色差·实物不符": r"(color is|colour is|different than|not as pictured|looks different|picture|photo doesn't)",
    "性价比低": r"(overpriced|not worth|waste of money|too expensive|rip off|for the price)",
    "粘性失效": r"(not sticky|doesn't stick|won't stick|peeled off|fell off|adhesive|sticker)",
}

POS_RULES: dict[str, str] = {
    "质量好·结实": r"(well made|sturdy|solid|durable|high quality|great quality|heavy duty|built well)",
    "颜值高·好看": r"(beautiful|gorgeous|pretty|cute|looks great|looks nice|elegant|lovely|adorable)",
    "超值·实惠": r"(great value|worth the price|good price|affordable|bargain|cheap but|price is right)",
    "好安装·好用": r"(easy to install|easy to assemble|easy to use|super easy|simple to|quick to set up)",
    "尺寸合适": r"(perfect size|great size|fits perfectly|just right|right size|exactly what)",
    "包装好": r"(well packaged|packaged well|arrived in perfect|protected)",
    "送礼合适": r"(bought as a gift|gift for|gave as a gift|present for)",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _post(url: str, body: dict[str, Any], cookie: str = "", timeout: int = 30) -> dict[str, Any]:
    """发 POST。带过期 cookie 会被判 ERR_GLOBAL_SESSION_EXPIRED，因此失败时自动改用游客态重试。"""
    def attempt(use_cookie: bool) -> dict[str, Any]:
        headers = dict(HEADERS)
        if use_cookie and cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"code": "ERR_NON_JSON", "text": text[:300]}

    payload = attempt(True)
    if payload.get("code") == "ERR_GLOBAL_SESSION_EXPIRED" and cookie:
        payload = attempt(False)
    return payload


def _get(url: str, cookie: str = "", timeout: int = 30) -> dict[str, Any]:
    headers = dict(HEADERS)
    headers.pop("Content-Type", None)
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"code": "ERR_NON_JSON", "text": text[:300]}


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _product_body(**extra: Any) -> dict[str, Any]:
    body = {
        "market": "us",
        "symbolFlag": False,
        "monthName": "bsr_sales_nearly",
        "selectType": "2",
        "filterSub": False,
        "weightUnit": "g",
        "order": {"field": "amz_unit", "desc": True},
        "productTags": [],
        "sellerTypes": [],
        "eligibility": [],
        "pkgDimensionTypeList": [],
        "sellerNationList": [],
        "lowPrice": "N",
        "salesGrowthType": "30d",
        "page": 1,
        "size": 60,
        "marketId": MARKET_ID,
    }
    body.update(extra)
    return body


def _items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """接口异常时 data 可能是字符串，统一兜底成空列表。"""
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    items = data.get("items")
    return items if isinstance(items, list) else []


# ---------- 本地商品库（无网络也可用） ----------

def _local_row(conn: Any, asin: str) -> dict[str, Any] | None:
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        """SELECT asin, title, brand, image_url, price, rating, review_count, monthly_sales,
                  revenue, profit, bsr_rank, sellers, variations, available_date, available_days,
                  seller_name, seller_type, market_id
           FROM products WHERE upper(asin) = ? LIMIT 1""",
        (asin.upper(),),
    ).fetchone()
    if not row:
        return None
    item = dict(row)
    # 转成与接口一致的字段名，供下游统一处理
    return {
        "asin": item["asin"], "title": item["title"], "brand": item["brand"],
        "imageUrl": item["image_url"], "price": item["price"], "rating": item["rating"],
        "reviews": item["review_count"], "amzUnit": item["monthly_sales"],
        "totalAmount": item["revenue"], "profit": item["profit"], "bsrRank": item["bsr_rank"],
        "sellers": item["sellers"], "variations": item["variations"],
        "availableDays": item["available_days"], "availableDate": item["available_date"],
        "sellerName": item["seller_name"], "sellerType": item["seller_type"],
        "nodeLabelPath": item.get("market_name") or "",
        "_market_id": item["market_id"],
        "_source": "local",
    }


def local_seed(db_path: str | Path, asin: str) -> dict[str, Any] | None:
    with closing(sqlite3.connect(str(db_path))) as conn:
        return _local_row(conn, asin)


def load_amazon_reviews(review_dir: str | Path, asin: str, extra_asins: list[str] | None = None) -> list[dict[str, Any]]:
    """读取 amazon_reviews.py 抓下来的评论缓存（种子 + 家族子体）。"""
    folder = Path(review_dir)
    if not folder.exists():
        return []
    targets = [asin.strip().upper()] + [a.strip().upper() for a in (extra_asins or [])]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for target in targets:
        path = folder / f"{target}.json"
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for raw in payload.get("reviews") or []:
            review = _normalize_review(raw, target)
            key = f"{review['title'][:60]}|{review['content'][:80]}"
            if key in seen:
                continue
            seen.add(key)
            out.append(review)
    return out


def load_competitor_insights(review_dir: str | Path, asins: list[str], limit: int = 5) -> list[dict[str, Any]]:
    """汇总竞品的亚马逊评论洞察，用于判断痛点是品类级还是某家自己的问题。"""
    folder = Path(review_dir)
    if not folder.exists():
        return []
    out: list[dict[str, Any]] = []
    for asin in asins:
        path = folder / f"{asin.strip().upper()}.json"
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        insights = payload.get("insights") or {}
        if not insights:
            continue
        star_dist = insights.get("star_dist") or {}
        neg_share = None
        if star_dist:
            neg_share = round(float(sum(int(star_dist.get(str(s), 0)) for s in (1, 2, 3))), 1)
        out.append({
            "asin": asin.strip().upper(),
            "role": payload.get("role") or "competitor",
            "total_ratings": insights.get("total_ratings") or 0,
            "neg_share": neg_share,
            "summary": (insights.get("summary") or "")[:400],
            "likes": (insights.get("likes") or [])[:8],
            "dislikes": insights.get("dislikes") or [],
            "review_count": len(payload.get("reviews") or []),
            "avg_star": round(sum(r.get("star") or 0 for r in (payload.get("reviews") or [])) /
                              max(len(payload.get("reviews") or []), 1), 2),
        })
        if len(out) >= limit:
            break
    return out


def load_amazon_insights(review_dir: str | Path, asin: str) -> dict[str, Any] | None:
    """读取亚马逊详情页的评论洞察：摘要 + 维度计数 + 全量星级分布。

    这些计数按该 ASIN 全部评分统计，比页面上能看到的十几条原文可靠得多。
    """
    path = Path(review_dir) / f"{asin.strip().upper()}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    insights = payload.get("insights") or {}
    if not insights.get("summary") and not insights.get("likes"):
        return None
    likes = insights.get("likes") or []
    dislikes = insights.get("dislikes") or []
    total = sum(item.get("n") or 0 for item in likes) or 1

    # 全量星级分布：判断真实差评率的依据（不是那几条可见原文）
    star_dist = insights.get("star_dist") or {}
    total_ratings = insights.get("total_ratings") or 0
    neg_share = None
    neg_count = None
    if star_dist:
        neg_pct = sum(int(star_dist.get(str(s), 0)) for s in (1, 2, 3))
        neg_share = round(float(neg_pct), 1)
        if total_ratings:
            neg_count = round(total_ratings * neg_pct / 100)

    return {
        "summary": insights.get("summary") or "",
        "likes": [{**item, "pct": round((item.get("n") or 0) * 100 / total, 1)} for item in likes],
        "dislikes": dislikes,
        "star_dist": star_dist,
        "total_ratings": total_ratings,
        "neg_share": neg_share,
        "neg_count": neg_count,
        "total_text": payload.get("total_text") or "",
    }


def local_community(db_path: str | Path, seed: dict[str, Any], size: int = COMMUNITY_SIZE) -> list[dict[str, Any]]:
    """同一已采集市场内按销量取头部商品，价格带按种子 ±60% 过滤。"""
    market_id = seed.get("_market_id")
    if not market_id:
        return []
    price = _num(seed.get("price")) or 0
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT asin, title, brand, image_url, price, rating, review_count, monthly_sales,
                      revenue, profit, bsr_rank, sellers, variations, available_date, available_days,
                      seller_name, seller_type
               FROM products WHERE market_id = ? ORDER BY monthly_sales DESC LIMIT 800""",
            (market_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if (item["asin"] or "").upper() == (seed.get("asin") or "").upper():
            continue
        p = _num(item["price"])
        if price and p is not None and (p < price * 0.4 or p > price * 2.5):
            continue
        out.append({
            "asin": item["asin"], "title": item["title"], "brand": item["brand"],
            "imageUrl": item["image_url"], "price": item["price"], "rating": item["rating"],
            "reviews": item["review_count"], "amzUnit": item["monthly_sales"],
            "totalAmount": item["revenue"], "profit": item["profit"], "bsrRank": item["bsr_rank"],
            "sellers": item["sellers"], "variations": item["variations"],
            "availableDays": item["available_days"], "availableDate": item["available_date"],
            "sellerName": item["seller_name"], "sellerType": item["seller_type"],
            "_source": "local",
        })
        if len(out) >= size * 6:
            break
    if len(out) < 3:
        # 价格带过滤过严（例如高价小众品），退回只按销量取头部，品类相关性交给下游过滤
        out = []
        for row in rows:
            item = dict(row)
            if (item["asin"] or "").upper() == (seed.get("asin") or "").upper():
                continue
            out.append({
                "asin": item["asin"], "title": item["title"], "brand": item["brand"],
                "imageUrl": item["image_url"], "price": item["price"], "rating": item["rating"],
                "reviews": item["review_count"], "amzUnit": item["monthly_sales"],
                "totalAmount": item["revenue"], "profit": item["profit"], "bsrRank": item["bsr_rank"],
                "sellers": item["sellers"], "variations": item["variations"],
                "availableDays": item["available_days"], "availableDate": item["available_date"],
                "sellerName": item["seller_name"], "sellerType": item["seller_type"],
                "_source": "local",
            })
            if len(out) >= size * 6:
                break
    return out


def fetch_seed(asin: str, cookie: str = "") -> dict[str, Any] | None:
    """取种子 ASIN 自身的完整商品行。

    size 必须给 20：卖家精灵对未登录/受限会话强制每页 20 条，请求更小的 size
    会直接返回空列表（登录态有效时 size=5 才可用，不能依赖）。
    """
    payload = _post(PRODUCT_URL, _product_body(asin=asin, size=20), cookie)
    items = _items(payload)
    for item in items:
        if (item.get("asin") or "").upper() == asin.upper():
            return item
    return items[0] if items else None


def fetch_siblings(seed: dict[str, Any], cookie: str = "") -> list[dict[str, Any]]:
    """同父体（变体家族）全部子体。product-research 的 parent 过滤无效，按品牌取回后本地筛。"""
    brand = (seed.get("brand") or "").strip()
    parent = (seed.get("parent") or "").strip()
    if not brand or not parent:
        return [seed]
    payload = _post(PRODUCT_URL, _product_body(brand=brand, size=100), cookie)
    items = _items(payload)
    siblings = [i for i in items if (i.get("parent") or "") == parent]
    if not siblings:
        siblings = [seed]
    if not any((i.get("asin") or "") == seed.get("asin") for i in siblings):
        siblings.insert(0, seed)
    return siblings


def fetch_community(seed: dict[str, Any], cookie: str = "", size: int = COMMUNITY_SIZE) -> list[dict[str, Any]]:
    """竞品群落：同节点下按销量排序，取种子价格带 ±60% 内的头部商品，剔除自身家族。

    取回量为目标数量的 6 倍，因为合并同父体后条数会大幅缩减。
    卖家精灵对未登录/受限会话强制每页 20 条（其他 size 直接返回空列表），
    所以固定按 20 条一页翻页凑量。
    """
    node_path = (seed.get("nodeIdPath") or "").strip()
    parent = (seed.get("parent") or "").strip()
    seed_price = _num(seed.get("price")) or 0
    wanted = size * 6
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    per_page = 20
    max_pages = max(1, -(-wanted // per_page))  # ceil
    for page in range(1, min(max_pages, 10) + 1):
        body = _product_body(size=per_page, page=page)
        if node_path:
            body["nodeIdPaths"] = [node_path]
            body["nodeIdPath"] = node_path
        elif seed.get("nodeId"):
            body["nodeIdPaths"] = [str(seed["nodeId"])]
            body["nodeIdPath"] = str(seed["nodeId"])
        else:
            break
        payload = _post(PRODUCT_URL, body, cookie)
        page_items = _items(payload)
        for item in page_items:
            asin = (item.get("asin") or "").upper()
            if asin and asin not in seen:
                seen.add(asin)
                items.append(item)
        if len(page_items) < per_page or len(items) >= wanted:
            break
    if not items:
        # 登录态有效时不受每页 20 条限制，按原方式一次拉足
        body = _product_body(size=min(wanted, 200))
        if node_path:
            body["nodeIdPaths"] = [node_path]
            body["nodeIdPath"] = node_path
        elif seed.get("nodeId"):
            body["nodeIdPaths"] = [str(seed["nodeId"])]
            body["nodeIdPath"] = str(seed["nodeId"])
        payload = _post(PRODUCT_URL, body, cookie)
        items = _items(payload)

    picked: list[dict[str, Any]] = []
    for item in items:
        if (item.get("parent") or "") == parent and parent:
            continue
        price = _num(item.get("price"))
        if seed_price and price is not None:
            if price < seed_price * 0.4 or price > seed_price * 2.5:
                continue
        picked.append(item)
        if len(picked) >= size * 6:
            break
    return picked


def fetch_trend(asin: str, cookie: str = "") -> list[dict[str, Any]]:
    payload = _get(TREND_URL.format(market=MARKET_ID, asin=asin), cookie)
    if payload.get("code") != "OK":
        return []
    return (payload.get("data") or {}).get("trend") or []


def fetch_comments(asin: str, cookie: str, market: str = "US") -> dict[str, Any]:
    """全星级拉评论。子体维度，父体本身通常无评论。"""
    collected: list[dict[str, Any]] = []
    for page in range(1, REVIEW_PAGES + 1):
        body = {
            "asin": asin, "keyword": "", "market": market,
            "pageNum": page, "pageSize": REVIEW_PAGE_SIZE,
            "reviewEndTime": None, "reviewStartTime": None,
            "order": {"fieldName": "date", "sort": 1},
            "starList": [], "typeList": [], "variations": [],
        }
        payload = _post(COMMENT_URL, body, cookie)
        if payload.get("code") != "OK":
            return {"error": payload.get("code"), "message": payload.get("message"), "items": collected}
        items = _items(payload)
        collected.extend(items)
        if len(items) < REVIEW_PAGE_SIZE:
            break
        time.sleep(THROTTLE)
    return {"items": collected}


def _normalize_review(raw: dict[str, Any], asin: str = "") -> dict[str, Any]:
    """兼容三种来源：卖家精灵接口（title/content）、本地缓存（t/c）、亚马逊抓取（title/content）。"""
    ts = raw.get("date") or raw.get("reviewTime") or raw.get("reviewDate")
    period = ""
    if isinstance(ts, (int, float)) and ts > 0:
        period = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m")
    elif isinstance(ts, str) and len(ts) >= 7:
        period = ts[:7]
    return {
        "star": raw.get("star") or raw.get("starNum") or raw.get("rating") or 0,
        "title": (raw.get("title") or raw.get("t") or "")[:120],
        "content": (raw.get("content") or raw.get("c") or "")[:500],
        "period": period,
        "variant": raw.get("variant") or raw.get("attributes") or "",
        "_asin": asin,
    }


def _hit_rate(reviews: list[dict[str, Any]], rules: dict[str, str]) -> list[dict[str, Any]]:
    """按「命中的评论数 / 该组评论总数」算提及率。分母必须是传入的这一组（差评组或好评组），
    不能用全部评论，否则好评里的正向词占比会被差评稀释掉。"""
    total = len(reviews) or 1
    counts: Counter[str] = Counter()
    for review in reviews:
        text = f"{review['title']} {review['content']}".lower()
        for key, pattern in rules.items():
            if re.search(pattern, text):
                counts[key] += 1
    return [
        {"k": key, "v": round(count * 100 / total, 1), "n": count}
        for key, count in counts.most_common()
        if count
    ]


STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "but", "was", "are", "have", "has", "had",
    "not", "you", "your", "they", "them", "their", "there", "here", "from", "would", "could",
    "should", "very", "just", "like", "get", "got", "one", "two", "all", "any", "can", "will",
    "what", "when", "where", "which", "who", "how", "why", "because", "about", "into", "out",
    "more", "most", "some", "such", "than", "then", "these", "those", "its", "it", "is", "be",
    "been", "being", "do", "does", "did", "doing", "a", "an", "of", "to", "in", "on", "at",
    "as", "by", "or", "if", "no", "so", "up", "we", "us", "my", "me", "i", "am", "were", "also",
    "even", "only", "really", "still", "much", "made", "make", "makes", "use", "used", "using",
    "item", "product", "products", "one", "thing", "things", "good", "great", "bad", "nice",
    "bought", "buy", "purchase", "purchased", "ordered", "order", "review", "received", "go",
    "went", "well", "back", "after", "before", "first", "time", "times", "day", "days", "way",
    # 差评里几乎必然出现、但不指向任何具体问题的泛词
    "work", "works", "worked", "working", "want", "wanted", "need", "needed", "think", "thought",
    "know", "knew", "sure", "please", "thanks", "thank", "sorry", "unfortunately", "however",
    "disappointed", "disappointing", "return", "returned", "refund", "money", "star", "stars",
    "amazon", "seller", "customer", "service", "take", "took", "takes", "put", "putting",
}

# 品类自适应痛点的触发门槛：至少出现这么多条差评，且覆盖至少这么多比例
ADAPTIVE_MIN_COUNT = 3
ADAPTIVE_MIN_RATIO = 0.04


def _word_stem(word: str) -> str:
    """粗略词形归并：prints/pressed 这类复数与常见后缀归到同一词根，避免同一个问题重复计数。"""
    for suffix in ("ies", "es", "s", "ing", "ed"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def detect_pains(
    reviews: list[dict[str, Any]],
    negatives: list[dict[str, Any]],
    rules: dict[str, str],
    top_n: int = 8,
) -> list[dict[str, Any]]:
    """品类自适应痛点识别。

    先跑通用词典（跨品类都成立的问题，如破损、缺件），再用「差评里的高频实词」
    补上这个品类特有的问题（例如爪印套装的印泥、粘土）。两者合并后按命中率排序。

    通用词典是否「够用」不看条目数，而看它覆盖了多少条差评 —— 如果大部分差评没有被
    任何通用规则命中，说明这个品类有自己的问题，必须补自适应词。
    """
    base = _hit_rate(negatives or reviews, rules)
    total = len(negatives) or 1
    covered = sum(
        1 for review in negatives
        if any(re.search(pattern, f"{review.get('title') or ''} {review.get('content') or ''}".lower())
               for pattern in rules.values())
    )
    if covered / total >= 0.5 and len(base) >= top_n:
        return base[:top_n]

    # 统计差评里出现过的词，以及它出现在多少条评论中（按词根归并）
    word_docs: Counter[str] = Counter()
    for review in negatives:
        text = f"{review.get('title') or ''} {review.get('content') or ''}".lower()
        words = {_word_stem(w) for w in re.findall(r"[a-z]{4,}", text) if w not in STOPWORDS}
        for word in words:
            word_docs[word] += 1

    threshold = max(ADAPTIVE_MIN_COUNT, int(total * ADAPTIVE_MIN_RATIO))
    known = {entry["k"] for entry in base}
    adaptive: list[dict[str, Any]] = []
    # 只取最能代表这个品类问题的词；同一篇差评里常一起出现的词会重复计数，所以按频次截断
    for word, count in word_docs.most_common(60):
        if count < threshold:
            break
        label = f"高频问题词：{word}"
        if label in known:
            continue
        pattern = rf"\b{re.escape(word)}[a-z]*\b"
        hits = sum(
            1 for review in negatives
            if re.search(pattern, f"{review.get('title') or ''} {review.get('content') or ''}".lower())
        )
        if not hits:
            continue
        adaptive.append({"k": label, "v": round(hits * 100 / total, 1), "n": hits})
        known.add(label)
        if len(adaptive) >= 3:
            break

    combined = base + adaptive
    combined.sort(key=lambda entry: -entry["v"])
    return combined[:top_n]


def analyze_reviews(
    reviews: list[dict[str, Any]],
    extra_pains: dict[str, str] | None = None,
    brand_of: dict[str, str] | None = None,
    amazon_insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """brand_of: asin -> 品牌，用于出品牌差评率对照表。
    amazon_insights: 亚马逊详情页的聚合洞察（基于全量评分的维度计数），优先于关键词匹配。"""
    if not reviews:
        return {"available": False, "reason": "无评论语料"}
    negatives = [r for r in reviews if (r.get("star") or 5) <= 3]
    positives = [r for r in reviews if (r.get("star") or 5) >= 4]
    neg_rate = round(len(negatives) * 100 / len(reviews), 1)

    # 全量差评率以亚马逊官方星级分布为准（3 星及以下算差评），
    # 它覆盖全部评分，比页面上能看到的几条原文可靠得多。
    official = amazon_insights or {}
    if official.get("neg_share") is not None:
        neg_rate = official["neg_share"]

    pains_rules = dict(PAIN_RULES)
    if extra_pains:
        pains_rules.update(extra_pains)
    # 痛点必须只从差评里算：没有差评就是没有痛点，不能拿好评去凑
    pains = detect_pains(negatives, negatives, pains_rules)[:8] if negatives else []
    positives_hit = _hit_rate(positives, POS_RULES)[:8] if positives else []

    # 自适应词不在 pains_rules 里，统一补成可直接 re.search 的正则
    pain_patterns: dict[str, str] = {}
    for entry in pains:
        key = entry["k"]
        if key in pains_rules:
            pain_patterns[key] = pains_rules[key]
        elif key.startswith("高频问题词："):
            pain_patterns[key] = rf"\b{re.escape(key.split('：', 1)[1])}[a-z]*\b"
        else:
            pain_patterns[key] = re.escape(key)

    # 差评率按半年
    half: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for review in reviews:
        period = review.get("period") or ""
        if len(period) < 7:
            continue
        year, month = period[:4], int(period[5:7])
        bucket = f"{year}H{1 if month <= 6 else 2}"
        half[bucket][0] += 1
        if (review.get("star") or 5) <= 3:
            half[bucket][1] += 1
    trend = [
        {"p": key, "t": value[0], "r": round(value[1] * 100 / value[0], 1) if value[0] else 0.0}
        for key, value in sorted(half.items())
    ]

    # 痛点按年（每 100 条评论提及率）
    year_total: Counter[str] = Counter()
    year_hits: dict[str, Counter[str]] = defaultdict(Counter)
    for review in reviews:
        period = review.get("period") or ""
        if len(period) < 4:
            continue
        year = period[:4]
        year_total[year] += 1
        text = f"{review['title']} {review['content']}".lower()
        for entry in pains[:4]:
            if re.search(pain_patterns[entry["k"]], text):
                year_hits[year][entry["k"]] += 1
    pain_by_year = [
        {
            "y": year,
            "t": year_total[year],
            "r": {entry["k"]: round(year_hits[year][entry["k"]] * 100 / year_total[year], 1) for entry in pains[:4]},
        }
        for year in sorted(year_total)
    ]

    # 近期差评：取最近 18 个月，避免写死日期导致新数据筛不出来
    cutoff = (datetime.now() - timedelta(days=548)).strftime("%Y-%m")
    recent = [r for r in negatives if (r.get("period") or "") >= cutoff] or negatives
    recent_negs = sorted(
        recent, key=lambda r: r.get("period") or "", reverse=True,
    )[:20]

    # 品牌差评率对照：跨品牌看哪些痛点是品类级、哪些是某家自己的执行问题
    brand_compare: list[dict[str, Any]] = []
    if brand_of:
        per_brand: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for review in reviews:
            brand = (brand_of.get(review.get("_asin") or "") or "").strip()
            if brand:
                per_brand[brand].append(review)
        for brand, group in per_brand.items():
            if len(group) < 3:
                continue
            neg = [r for r in group if (r.get("star") or 5) <= 3]
            entry = {
                "b": brand,
                "n": len(group),
                "neg": round(len(neg) * 100 / len(group), 1),
                "p": {},
            }
            base = neg or group
            for pain in pains[:4]:
                hits = sum(1 for r in base if re.search(pain_patterns[pain["k"]], f"{r['title']} {r['content']}".lower()))
                entry["p"][pain["k"]] = round(hits * 100 / len(base), 1)
            brand_compare.append(entry)
        brand_compare.sort(key=lambda e: -e["n"])

    return {
        "available": True,
        "total": len(reviews),
        "neg_rate": neg_rate,
        "neg_rate_source": "amazon_star_dist" if official.get("neg_share") is not None else "visible_sample",
        "amazon_aspects": amazon_insights,
        "sample_warning": (
            f"本页可见的评论原文只有 {len(reviews)} 条，占比统计基于这些原文；"
            "维度热度来自亚马逊基于全部评分的聚合统计，更有代表性。"
            if len(reviews) <= 20 else None
        ),
        "star_dist": {str(star): sum(1 for r in reviews if (r.get("star") or 0) == star) for star in range(1, 6)},
        "pains": pains,
        "positives": positives_hit,
        "trend": trend,
        "pain_by_year": pain_by_year,
        "brand_compare": brand_compare,
        "recent_negs": recent_negs,
    }


def _compact(item: dict[str, Any]) -> dict[str, Any]:
    """把接口返回的胖对象压成前端需要的字段。"""
    return {
        "asin": item.get("asin"),
        "title": (item.get("title") or "")[:120],
        "brand": item.get("brand") or "",
        "parent": item.get("parent") or "",
        "price": _num(item.get("price")),
        "rating": _num(item.get("rating")),
        "reviews": _num(item.get("reviews")),
        "sales": _num(item.get("amzUnit")),
        "total_units": _num(item.get("totalUnits")),
        "revenue": _num(item.get("totalAmount")),
        "profit": _num(item.get("profit")),
        "fba": _num(item.get("fba")),
        "variations": _num(item.get("variations")),
        "available_days": _num(item.get("availableDays")),
        "available_date": item.get("availableDate"),
        "bsr": _num(item.get("bsrRank")),
        "sellers": _num(item.get("sellers")),
        "seller_name": item.get("sellerName") or "",
        "seller_nation": item.get("sellerNation") or "",
        "seller_type": item.get("sellerType") or "",
        "image": item.get("imageUrl") or item.get("bigImageUrl") or "",
        "big_image": item.get("bigImageUrl") or item.get("imageUrl") or "",
        "sku": item.get("sku") or "",
        "dimensions": item.get("dimensions") or "",
        "weight": item.get("weight") or "",
        "node_label": item.get("nodeLabelPath") or "",
        "node_label_cn": item.get("nodeLabelPathLocale") or "",
        "video": item.get("video") == "Y",
        "ebc": item.get("ebc") == "Y",
        "amazon_choice": item.get("amazonChoice") or "",
        "best_seller": item.get("bestSeller") or "",
        "new_release": item.get("newRelease") or "",
        "lqs": _num(item.get("lqs")),
        "review_rate": _num(item.get("reviewsRate")),
        "review_inc": _num(item.get("reviewsIncreasement")),
        "sales_trend": item.get("amzUnitTrend") or item.get("amzUnitTrends") or [],
        "subcategories": item.get("subcategories") or [],
    }


def _family(siblings: list[dict[str, Any]], trends: dict[str, list[dict[str, Any]]]) -> dict[str, Any] | None:
    if len(siblings) < 2:
        return None
    children = []
    for item in siblings:
        series = trends.get(item.get("asin") or "", [])
        units = [entry["unit"] for entry in series if entry.get("unit") is not None]
        recent6 = units[-6:]
        prev6 = units[-12:-6]
        r6 = sum(recent6) / len(recent6) if recent6 else 0
        p6 = sum(prev6) / len(prev6) if prev6 else 0
        if not prev6:
            direction = "新"
        elif r6 > p6 * 1.1:
            direction = "涨"
        elif r6 < p6 * 0.9:
            direction = "跌"
        else:
            direction = "平"
        compact = _compact(item)
        children.append({
            "color": (item.get("sku") or "").split(":", 1)[-1].strip() or (item.get("asin") or ""),
            "asin": item.get("asin"),
            "last": units[-1] if units else (_num(item.get("amzUnit")) or 0),
            "price": _num(item.get("price")),
            "tr": direction,
            "image": compact["image"],
            "months": [{"date": entry.get("date"), "unit": entry.get("unit"), "price": entry.get("price")} for entry in series[-12:]],
        })
    total = sum(child["last"] or 0 for child in children) or 1
    for child in children:
        child["share"] = round((child["last"] or 0) * 100 / total, 1)
    children.sort(key=lambda c: -(c["last"] or 0))
    return {
        "children": children,
        "total": round(total),
        "main": children[0],
        "note": f"{len(children)} 个子体合计最近月销 {round(total)}，主力 {children[0]['color']} 占 {children[0]['share']}%",
    }


def _write_ss_reviews(ss_reviews_dir: Path, asin: str, reviews: list[dict[str, Any]]) -> Path | None:
    """把深挖抓到的评论写穿成 ss_reviews 文件，让评论分析与同款合并直接可用。

    只在该 ASIN 还没有 ss_reviews 文件时写入，避免覆盖手动抓的全量数据。
    """
    out = Path(ss_reviews_dir) / f"{asin.upper()}.json"
    if out.exists():
        return None
    rows: list[dict[str, Any]] = []
    for r in reviews:
        try:
            star = float(r.get("star") or 0)
        except (TypeError, ValueError):
            star = 0.0
        rows.append({
            "star": star,
            "title": r.get("title") or "",
            "content": r.get("content") or "",
            "period": r.get("period") or "",
            "variant": r.get("variant") or r.get("skus") or "",
            "asin": (r.get("_asin") or r.get("asin") or asin).upper(),
        })
    dist: dict[int, int] = {s: 0 for s in range(1, 6)}
    for r in rows:
        s = int(r["star"] or 0)
        if s in dist:
            dist[s] += 1
    neg = dist[1] + dist[2] + dist[3]
    payload = {
        "asin": asin.upper(),
        "total": len(rows),
        "count": len(rows),
        "reviews": rows,
        "stats": {
            "total": len(rows),
            "star_dist": {str(s): dist[s] for s in (5, 4, 3, 2, 1)},
            "neg_count": neg,
            "neg_rate": round(neg * 100 / max(len(rows), 1), 2),
            "star1": dist[1],
            "star2": dist[2],
        },
        "fetched_at": _now(),
        "source": "deepdive",
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return out


def collect_deepdive(
    asin: str,
    out_dir: str | Path,
    cookie: str = "",
    with_reviews: bool = True,
    market: str = "US",
    db_path: str | Path | None = None,
    review_dir: str | Path | None = None,
    ss_reviews_dir: str | Path | None = None,
) -> dict[str, Any]:
    """采集并落盘一个 ASIN 的深挖数据。评论与网络接口失败都不影响可以本地计算的板块。"""
    asin = asin.strip().upper()
    out_path = Path(out_dir) / f"{asin}.json"

    seed_raw = fetch_seed(asin, cookie)
    source = "sellersprite"
    if not seed_raw and db_path:
        seed_raw = local_seed(db_path, asin)
        source = "local" if seed_raw else source

    if not seed_raw:
        hint = ""
        probe = _post(PRODUCT_URL, _product_body(asin=asin, size=20), "")
        if probe.get("code") == "ERR_GLOBAL_SESSION_EXPIRED":
            hint = "卖家精灵商品接口当前要求登录态且会话已失效，且该 ASIN 不在已采集的商品库中。请先在浏览器登录卖家精灵刷新 Cookie，或先在商品区采集该 ASIN 所属细分市场。"
        return {"asin": asin, "error": "找不到该 ASIN 的数据。" + hint}

    seed = _compact(seed_raw)
    siblings_raw = fetch_siblings(seed_raw, cookie) if seed_raw.get("parent") else [seed_raw]
    siblings = [_compact(item) for item in siblings_raw]

    community_raw = fetch_community(seed_raw, cookie)
    community_source = "sellersprite"
    if not community_raw and db_path:
        community_raw = local_community(db_path, seed_raw)
        community_source = "local" if community_raw else community_source
    community = _collapse_community([_compact(item) for item in community_raw])[:COMMUNITY_SIZE]
    # 相关性过滤：剔除节点里混进来的别品类商品（例如空调罩节点下的遥控器收纳盒）
    seed_title = seed.get("title") or ""
    community = [c for c in community if _same_category(seed_title, c.get("title") or "")]

    trends: dict[str, list[dict[str, Any]]] = {}
    for item in siblings_raw:
        sibling_asin = item.get("asin")
        if not sibling_asin:
            continue
        trends[sibling_asin] = fetch_trend(sibling_asin, cookie)
        time.sleep(THROTTLE)
    if seed["asin"] and seed["asin"] not in trends:
        trends[seed["asin"]] = fetch_trend(seed["asin"], cookie)

    family = _family(siblings_raw, trends) if len(siblings_raw) > 1 else None
    seed_trend = trends.get(seed["asin"] or "", [])

    reviews_payload: dict[str, Any] = {"items": []}
    review_error = None
    review_source = None

    # 优先用亚马逊官网抓下来的评论（用户指定的口径）；没有再退回卖家精灵评论接口
    sibling_asins = [i.get("asin") or "" for i in siblings_raw if i.get("asin")]
    if with_reviews and review_dir:
        cached = load_amazon_reviews(review_dir, seed["asin"] or asin, sibling_asins)
        if cached:
            reviews_payload = {"items": cached}
            review_source = "amazon"
            print(f"  使用亚马逊官网评论缓存：{len(cached)} 条", flush=True)

    if with_reviews and review_source is None:
        reviews_payload = fetch_comments(seed["asin"] or asin, cookie, market)
        for item in reviews_payload.get("items") or []:
            item["_asin"] = seed["asin"] or asin
        if reviews_payload.get("error"):
            review_error = reviews_payload.get("error")
        else:
            review_source = "sellersprite"
        # 家族其它子体也拉一遍，凑全语料
        for item in siblings_raw:
            sibling_asin = item.get("asin")
            if not sibling_asin or sibling_asin == seed["asin"]:
                continue
            extra = fetch_comments(sibling_asin, cookie, market)
            if extra.get("error"):
                break
            for review in extra.get("items") or []:
                review["_asin"] = sibling_asin
            reviews_payload["items"] = (reviews_payload.get("items") or []) + (extra.get("items") or [])
            time.sleep(THROTTLE)

    seen: set[str] = set()
    reviews: list[dict[str, Any]] = []
    for raw in reviews_payload.get("items") or []:
        if raw.get("title") is not None and raw.get("content") is not None and raw.get("_asin"):
            # 已经是归一化后的结构（亚马逊缓存路径）
            review = raw
        else:
            review = _normalize_review(raw, raw.get("_asin") or seed["asin"] or "")
        key = f"{review['title'][:60]}|{review['content'][:80]}"
        if key in seen:
            continue
        seen.add(key)
        reviews.append(review)

    brand_of = {item.get("asin") or "": item.get("brand") or "" for item in siblings_raw}
    brand_of.setdefault(seed["asin"] or "", seed.get("brand") or "")
    amazon_insights = load_amazon_insights(review_dir, seed["asin"] or asin) if review_dir else None
    competitor_insights = (
        load_competitor_insights(
            review_dir,
            [c.get("asin") or "" for c in community if c.get("asin")],
            5,
        )
        if review_dir else []
    )
    analysis = (
        analyze_reviews(reviews, brand_of=brand_of, amazon_insights=amazon_insights)
        if reviews else {"available": False, "reason": review_error or "无评论语料"}
    )
    analysis["competitors"] = competitor_insights

    result = {
        "asin": asin,
        "fetched_at": _now(),
        "source": {"seed": source, "community": community_source},
        "seed": seed,
        "siblings": siblings,
        "community": community,
        "family": family,
        "trend": seed_trend,
        "trends": trends,
        "reviews": reviews,
        "review_error": review_error,
        "review_source": review_source,
        "review_analysis": analysis,
        "stats": _stats(seed, siblings, community),
        "insights": _insights(seed, siblings, community, family, analysis),
        "decision": _decision(seed, siblings, community, family, analysis),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    # 写穿：深挖的评论同步成 ss_reviews 文件，评论分析与同款合并即可使用
    if ss_reviews_dir and reviews:
        try:
            _write_ss_reviews(Path(ss_reviews_dir), asin, reviews)
        except OSError:
            pass
    return result


def _title_tokens(title: str) -> set[str]:
    """标题里的实词，用于判断两个商品是否同一品类。"""
    stop = {
        "for", "with", "and", "the", "a", "an", "of", "to", "in", "on", "by", "set", "pack",
        "inch", "inches", "cm", "size", "new", "up", "out", "from", "your", "you", "this",
        "that", "all", "one", "two", "3", "2", "1", "4", "5", "6", "8", "10", "12",
    }
    words = re.findall(r"[a-z]{3,}", (title or "").lower())
    return {w for w in words if w not in stop}


def _same_category(seed_title: str, title: str, threshold: float = 0.34) -> bool:
    """标题词重合率低于阈值即视为不同品类，剔除掉节点下混进来的无关商品。

    用两边词汇量的较小值做分母（交集至少覆盖较短标题的三分之一），
    避免种子标题很长、竞品标题很短时被误杀。
    """
    a, b = _title_tokens(seed_title), _title_tokens(title)
    if not a or not b:
        return True
    return len(a & b) / min(len(a), len(b)) >= threshold


def _collapse_community(community: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一变体家族合并成一行，避免多个子体重复占位。

    判定顺序：有 parent 时用 parent；本地库没有 parent 时用「品牌 + 销量 + 评分数」——
    同一父体的子体在卖家精灵里共用父体销量与评分数，这三个字段完全相同即视为同一家族。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for item in community:
        parent = (item.get("parent") or "").strip()
        if parent:
            key = "p:" + parent
        else:
            brand = (item.get("brand") or "").strip().lower()
            sales = item.get("sales")
            reviews = item.get("reviews")
            key = f"f:{brand}|{sales}|{reviews}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)

    collapsed: list[dict[str, Any]] = []
    for key in order:
        members = groups[key]
        rep = dict(max(members, key=lambda c: c.get("sales") or 0))
        if len(members) > 1:
            prices = [m["price"] for m in members if m.get("price")]
            rep["variant_count"] = len(members)
            rep["price_range"] = [min(prices), max(prices)] if prices else None
            rep["variant_asins"] = [m.get("asin") for m in members][:12]
        collapsed.append(rep)
    collapsed.sort(key=lambda c: -(c.get("sales") or 0))
    return collapsed


def _stats(seed: dict[str, Any], siblings: list[dict[str, Any]], community: list[dict[str, Any]]) -> dict[str, Any]:
    prices = [c["price"] for c in community if c.get("price")]
    sales = [c["sales"] for c in community if c.get("sales") is not None]
    total_sales = sum(sales) or 0
    top = max(community, key=lambda c: c.get("sales") or 0, default=None)
    return {
        "community_size": len(community),
        "price_min": min(prices) if prices else None,
        "price_max": max(prices) if prices else None,
        "community_sales": round(total_sales),
        "seed_share": round((seed.get("sales") or 0) * 100 / total_sales, 1) if total_sales else None,
        "leader": {"asin": top["asin"], "brand": top["brand"], "sales": top["sales"]} if top else None,
        "sibling_count": len(siblings),
        "new_count": sum(1 for c in community if (c.get("available_days") or 9999) <= 183),
        "cn_count": sum(1 for c in community if (c.get("seller_nation") or "").upper() == "CN"),
    }


def _insights(
    seed: dict[str, Any],
    siblings: list[dict[str, Any]],
    community: list[dict[str, Any]],
    family: dict[str, Any] | None,
    analysis: dict[str, Any],
) -> list[str]:
    out: list[str] = []
    prices = [c["price"] for c in community if c.get("price")]
    if prices:
        lo, hi = min(prices), max(prices)
        seed_price = seed.get("price") or 0
        share = (seed_price - lo) * 100 / (hi - lo) if hi > lo else 0
        position = "低于群落最低价" if seed_price < lo else ("高于群落最高价" if seed_price > hi else f"落在区间 {min(max(share, 0), 100):.0f}% 分位")
        out.append(f"群落价格带 ${lo:.2f}-${hi:.2f}，种子 ${seed_price:.2f} {position}。")
    new_items = [c for c in community if (c.get("available_days") or 9999) <= 183 and (c.get("sales") or 0) > 0]
    if new_items:
        best = max(new_items, key=lambda c: c.get("sales") or 0)
        out.append(f"近半年上架且有销量的竞品 {len(new_items)} 个，最强一个是 {best['asin']}（{best.get('sales')} 件/月，上架 {best.get('available_days')} 天）。")
    else:
        out.append("近半年上架且有销量的竞品为 0 —— 该价格带新品通路不畅，入场难度偏高。")
    cn = sum(1 for c in community if (c.get("seller_nation") or "").upper() == "CN")
    if community:
        if cn:
            out.append(f"群落中国卖家 {cn}/{len(community)} 个（{cn * 100 / len(community):.0f}%），定价竞争主要来自中国供应链。")
        else:
            out.append(f"群落 {len(community)} 个竞品中未识别到中国卖家（本地库不含卖家国籍字段，联网采集可补齐）。")
    if family and len(family.get("children") or []) > 1:
        children = family["children"]
        main = family.get("main") or children[0]
        share = main.get("share")
        if share is None:
            total = family.get("total") or sum(c.get("last") or 0 for c in children) or 1
            share = round((main.get("last") or 0) * 100 / total, 1)
        out.append(f"种子属于 {len(children)} 子体家族，主力子体占家族销量 {share}% —— 单看一个子体会低估家族整体份额。")
    if analysis.get("available"):
        pains = analysis.get("pains") or []
        if pains:
            top = pains[0]
            out.append(f"差评第一痛点「{top['k']}」提及率 {top['v']}%（{analysis['total']} 条语料中 {top['n']} 条），是差异化最直接的切入点。")
        out.append(f"样本差评率 {analysis['neg_rate']}%，低于 8% 属于品控健康，高于 15% 说明类目普遍存在问题。")
    else:
        out.append("评论语料未采集到（需要卖家精灵登录态），痛点归因暂缺。")
    return out


def _decision(
    seed: dict[str, Any],
    siblings: list[dict[str, Any]],
    community: list[dict[str, Any]],
    family: dict[str, Any] | None,
    analysis: dict[str, Any],
) -> dict[str, Any]:
    prices = sorted(c["price"] for c in community if c.get("price"))
    if prices:
        p25 = prices[int(len(prices) * 0.25)]
        p75 = prices[int(len(prices) * 0.75)]
        title = f"入场价格建议 ${p25:.2f}-${p75:.2f}（群落 P25-P75）"
    else:
        title = "价格带数据不足"
    points: list[str] = []
    if analysis.get("available"):
        for pain in (analysis.get("pains") or [])[:3]:
            points.append(f"针对「{pain['k']}」（提及 {pain['v']}%）做结构改良，直接吃竞品差评。")
        for pos in (analysis.get("positives") or [])[:2]:
            points.append(f"「{pos['k']}」是被验证的卖点（提及 {pos['v']}%），必须继承。")
    if family:
        children = family.get("children") or []
        if children:
            main = family.get("main") or children[0]
            share = main.get("share")
            if share is None:
                total = family.get("total") or sum(c.get("last") or 0 for c in children) or 1
                share = round((main.get("last") or 0) * 100 / total, 1)
            color = main.get("color") or main.get("asin") or "主力"
            points.append(f"家族结构：主力 {color} 占 {share}%，新品应优先抢这个规格的份额。")
    margin = seed.get("profit")
    if margin is not None:
        points.append(f"种子毛利率 {margin:.1f}%，新品定价需保证不低于此水平才能覆盖广告成本。")
    if not points:
        points.append("数据不足，无法给出决策建议。")
    return {"title": title, "points": points}


def load_deepdive(out_dir: str | Path, asin: str) -> dict[str, Any] | None:
    path = Path(out_dir) / f"{asin.strip().upper()}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))

def list_deepdives(out_dir: str | Path) -> list[dict[str, Any]]:
    folder = Path(out_dir)
    if not folder.exists():
        return []
    items = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        seed = data.get("seed") or {}
        items.append({
            "asin": data.get("asin"),
            "title": seed.get("title") or "",
            "brand": seed.get("brand") or "",
            "image": seed.get("image") or "",
            "sales": seed.get("sales"),
            "price": seed.get("price"),
            "fetched_at": data.get("fetched_at") or "",
            "community_size": len(data.get("community") or []),
            "review_count": len(data.get("reviews") or []),
        })
    return items
