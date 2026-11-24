"""从亚马逊商品页抓取「相似商品」区块，作为竞品来源。

比按销量排序准确：这是亚马逊自己算的相关性。
抓三个区块：
  - Customers who viewed this item also viewed（看过还看）
  - Similar items that may deliver to you quickly（相似且可快速送达）
  - Compare with similar items（同类对比表）

返回每个商品的 ASIN、标题、价格、图片，再回本地库补销量/评分等。
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
PROFILE = ROOT / "data" / "amazon-profile"
OUT_DIR = ROOT / "data" / "similar_cache"
BASE = "https://www.amazon.com"

EXTRACT_JS = """() => {
    const out = {seed: {}, blocks: [], all_asins: []};

    // 种子商品
    const t = document.querySelector('#productTitle');
    out.seed.title = t ? t.innerText.trim() : '';
    const p = document.querySelector('#corePrice_feature_div .a-offscreen, .a-price .a-offscreen');
    out.seed.price = p ? p.innerText.trim() : '';

    const targetTexts = [
        'Customers who viewed this item also viewed',
        'Similar items that may deliver to you quickly',
        'Compare with similar items',
        'Products related to this item',
        'Customers also bought'
    ];

    const allSeen = new Set();

    targetTexts.forEach(txt => {
        const h = Array.from(document.querySelectorAll('h1,h2,h3,span,a'))
            .find(el => (el.innerText||'').trim() === txt);
        if (!h) return;

        let box = h;
        for (let i = 0; i < 8; i++) {
            if (!box.parentElement) break;
            box = box.parentElement;
            const n = box.querySelectorAll('a[href*="/dp/"]').length;
            if (n >= 2) break;
        }

        const items = [];
        const localSeen = new Set();
        box.querySelectorAll('a[href*="/dp/"]').forEach(a => {
            const m = (a.getAttribute('href')||'').match(/\\/dp\\/([A-Z0-9]{10})/);
            if (!m) return;
            const asin = m[1];
            if (localSeen.has(asin)) return;
            localSeen.add(asin);

            let card = a;
            for (let i = 0; i < 6; i++) {
                if (!card.parentElement) break;
                card = card.parentElement;
                if (card.querySelector('.a-price') || card.querySelector('img')) break;
            }
            const img = card.querySelector('img');
            const priceEl = card.querySelector('.a-price .a-offscreen');
            items.push({
                asin,
                price: priceEl ? priceEl.innerText.trim() : '',
                title: img ? (img.getAttribute('alt')||'').trim().slice(0,120) : '',
                image: img ? (img.getAttribute('src')||'') : '',
                in_listing: true
            });
            allSeen.add(asin);
        });

        if (items.length) {
            out.blocks.push({heading: txt, count: items.length, items});
        }
    });

    out.all_asins = Array.from(allSeen);
    return out;
}"""


STOPWORDS = {
    "for", "with", "and", "the", "a", "an", "of", "to", "in", "on", "by", "set",
    "inch", "inches", "cm", "size", "new", "up", "out", "from", "your", "you",
    "this", "that", "all", "one", "two", "3", "2", "1", "4", "5", "6", "8", "10",
    "pack", "pcs", "heavy", "duty", "waterproof", "600d", "polyester",
    "canvas", "tough", "large", "small", "xl", "xxl", "grey", "black", "white",
    # cover 太泛（TV cover / hot tub cover 都会命中），交给品类词判断
    "cover", "covers", "protector", "protection",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z]{3,}", (text or "").lower())
    return {w for w in words if w not in STOPWORDS}


def _core_phrase(title: str) -> str:
    """提取标题里的品类核心词（去掉品牌名后的前几个词）。"""
    t = (title or "").lower()
    # 去掉常见品牌前缀（全大写单词）
    parts = t.split()
    while parts and (parts[0].isupper() or len(parts[0]) <= 3):
        parts = parts[1:]
    return " ".join(parts[:9])


def _same_category(seed_title: str, item_title: str) -> bool:
    """判断是否同品类。

    空调罩 vs 电视罩：词重合度高（cover/waterproof/heavy）但品类完全不同。
    做法是要求「核心品类词的二元组」有重合，例如 air conditioner / hot tub / tv。
    """
    import re as _re

    item_title = (item_title or "").strip()
    # 标题太短（如 "TV Cover"、"AC Cover"）无法判断，保守剔除
    words = _re.findall(r"[a-z]{2,}", item_title.lower())
    if len(words) <= 2:
        return False

    seed_core = _core_phrase(seed_title)
    item_core = _core_phrase(item_title)

    # 提取二元组（连续两个词）
    def bigrams(s: str) -> set[str]:
        ws = [w for w in _re.findall(r"[a-z]{3,}", s) if w not in STOPWORDS]
        return {f"{ws[i]} {ws[i+1]}" for i in range(len(ws) - 1)}

    sb, ib = bigrams(seed_core), bigrams(item_core)
    if sb and ib and (sb & ib):
        return True

    # 二元组不重合时，退回单词重合度（更严格阈值）
    a, b = _tokens(seed_title), _tokens(item_title)
    if not a or not b:
        return True
    overlap = len(a & b) / min(len(a), len(b))
    return overlap >= 0.5


def filter_blocks(data: dict[str, Any]) -> dict[str, Any]:
    """过滤掉与种子不同品类的商品。

    「Compare with similar items」这类区块容易混进配件和相邻品类
    （如空调罩里混入 TV 罩、热水浴缸罩），需要按品类核心词剔除。
    """
    seed_title = (data.get("seed") or {}).get("title", "")
    if not seed_title:
        return data

    kept_blocks = []
    removed: list[str] = []
    for block in data.get("blocks") or []:
        kept = []
        for it in block.get("items") or []:
            title = it.get("title") or ""
            if _same_category(seed_title, title):
                kept.append(it)
            else:
                removed.append(f"{it.get('asin')} {title[:50]}")
        if kept:
            kept_blocks.append({**block, "count": len(kept), "items": kept})

    data["blocks"] = kept_blocks
    data["removed_low_relevance"] = removed[:20]
    data["all_asins"] = list({it["asin"] for b in kept_blocks for it in b.get("items") or []})
    return data


def fetch(asin: str, headless: bool = True) -> tuple[int, dict[str, Any]]:
    """抓取一个 ASIN 的相似商品。"""
    asin = asin.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        return 400, {"error": f"ASIN 格式不正确：{asin}"}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return 500, {"error": "未安装 playwright"}

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache = OUT_DIR / f"{asin}.json"
    # 缓存 24 小时
    if cache.exists() and (time.time() - cache.stat().st_mtime) < 86400:
        try:
            return 200, json.loads(cache.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    url = f"{BASE}/dp/{asin}"
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(PROFILE), channel="chrome", headless=headless, locale="en-US",
                viewport={"width": 1440, "height": 960},
                args=["--disable-blink-features=AutomationControlled"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            # 滚动触发懒加载
            for _ in range(10):
                page.mouse.wheel(0, 1000)
                page.wait_for_timeout(700)

            data = page.evaluate(EXTRACT_JS)
            data["asin"] = asin
            data["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            ctx.close()
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"抓取失败：{type(exc).__name__}: {str(exc)[:200]}"}

    if not data.get("seed", {}).get("title"):
        return 404, {"error": "没抓到商品标题，页面可能需要登录或验证",
                      "hint": "在评论抓取窗口里登录亚马逊后重试"}

    data = filter_blocks(data)

    if not data.get("blocks"):
        return 404, {"error": "页面上没有找到同品类的相似商品",
                      "hint": "可能是关联推荐里没有同款，或标题相关性过滤太严"}

    cache.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return 200, data


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    target = sys.argv[1] if len(sys.argv) > 1 else "B0B4D192HV"
    status, payload = fetch(target, headless=False)
    print(f"status={status}")
    if status == 200:
        print(f"种子: {payload['seed']['title'][:60]}  {payload['seed']['price']}")
        for b in payload["blocks"]:
            print(f"\n【{b['heading']}】{b['count']} 个")
            for it in b["items"][:10]:
                print(f"  {it['asin']} {it['price'] or '(无价)':10} {it['title'][:55]}")
        print(f"\n去重后共 {len(payload['all_asins'])} 个 ASIN")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
