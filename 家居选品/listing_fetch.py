"""抓取亚马逊商品详情页的 listing 内容：标题、五点描述、描述、价格、评分。

复用 data/amazon-profile 的登录态（与评论抓取同一配置）。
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

EXTRACT_JS = """() => {
    const txt = (sel) => { const el = document.querySelector(sel); return el ? el.innerText.trim() : ''; };
    const out = {};

    // 标题
    out.title = txt('#productTitle') || txt('h1#title') || txt('[data-hook="product-title"]');

    // 品牌 / byline
    out.byline = txt('#bylineInfo');
    const brandEl = document.querySelector('#bylineInfo');
    if (brandEl) {
        const bm = brandEl.innerText.match(/Brand:\\s*(.+)/i) || brandEl.innerText.match(/Visit the (.+?) Store/i);
        out.brand = bm ? bm[1].trim() : brandEl.innerText.trim();
    } else {
        out.brand = '';
    }

    // 五点描述
    const bullets = [];
    document.querySelectorAll('#feature-bullets li span.a-list-item, #featurebullets_feature_div li span').forEach(el => {
        const t = (el.innerText || '').trim();
        if (t && t.length > 5) bullets.push(t);
    });
    out.bullets = bullets;

    // 产品描述
    out.description = txt('#productDescription') || txt('#aplus');

    // 价格
    const prices = ['#corePrice_feature_div .a-offscreen', '.a-price .a-offscreen', '#priceblock_ourprice', '#priceblock_dealprice'];
    for (const s of prices) {
        const el = document.querySelector(s);
        if (el && el.innerText.trim()) { out.price = el.innerText.trim(); break; }
    }

    // 评分
    const ratingEl = document.querySelector('#acrPopover');
    if (ratingEl) {
        const m = ratingEl.getAttribute('title') || ratingEl.innerText;
        const mm = (m || '').match(/([\\d.]+) out of 5/);
        if (mm) out.rating = mm[1];
    }
    out.reviews = txt('#acrCustomerReviewText');

    // 变体
    const variants = [];
    document.querySelectorAll('#twister .a-button-text, #variation_style_name li, #variation_color_name li').forEach(el => {
        const t = (el.innerText || '').trim();
        if (t && t.length < 40 && !variants.includes(t)) variants.push(t);
    });
    out.variants = variants.slice(0, 30);

    return out;
}"""


def fetch(asin: str, timeout_seconds: int = 90) -> tuple[int, dict[str, Any]]:
    """抓取单个 ASIN 的 listing。返回 (status, payload)。"""
    asin = asin.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        return 400, {"error": f"ASIN 格式不正确：{asin}"}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return 500, {"error": "未安装 playwright"}

    url = f"https://www.amazon.com/dp/{asin}"
    cache_file = ROOT / "data" / "listing_cache" / f"{asin}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(PROFILE), channel="chrome", headless=True, locale="en-US",
                viewport={"width": 1440, "height": 960},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            for _ in range(4):
                page.mouse.wheel(0, 800)
                page.wait_for_timeout(600)

            data = page.evaluate(EXTRACT_JS)
            data["asin"] = asin
            data["url"] = url
            data["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            ctx.close()
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"抓取失败：{type(exc).__name__}: {str(exc)[:200]}"}

    if not data.get("title"):
        return 404, {
            "error": "没有抓到标题，可能是登录态失效或该页面需要验证",
            "hint": "在「抓亚马逊评论」窗口里登录一次亚马逊后重试",
        }

    # 中文翻译：标题 + 五点 + 描述
    try:
        import translate_proxy
        data["title_zh"] = translate_proxy.translate(data.get("title") or "")
        bullets = data.get("bullets") or []
        data["bullets_zh"] = translate_proxy.translate_batch(bullets) if bullets else []
        desc = (data.get("description") or "").strip()
        # 描述常常是导航噪音，只翻译有实质内容的
        if len(desc) > 40 and "Visit the" not in desc[:60]:
            data["description_zh"] = translate_proxy.translate(desc[:1500])
        else:
            data["description_zh"] = ""
    except Exception as exc:  # noqa: BLE001
        data["translate_error"] = str(exc)[:120]

    cache_file.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return 200, data
