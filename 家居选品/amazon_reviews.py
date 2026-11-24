"""打开专用 Chrome 窗口让用户登录亚马逊，登录后抓取评论页并解析。

流程：
1. 用独立 profile（data/amazon-profile）打开可见 Chrome，进入亚马逊评论页。
2. 如果被要求登录，等待用户在窗口中自行登录（脚本不接触账号密码）。
3. 登录后解析评论 DOM，抓取指定 ASIN 的全部评论并落盘。

用法：
    python amazon_reviews.py B07SXK15XQ [ASIN2 ...]
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from pathlib import Path

# 保证在新建控制台（GBK 代码页）里输出中文不崩
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "data" / "amazon-profile"
OUT_DIR = ROOT / "data" / "amazon-reviews"
LOGIN_WAIT_SECONDS = 900
MAX_PAGES = 10

# 风控规避：每页之间随机停顿，翻到后面停得更久；切换 ASIN 之前也歇一会。
PAGE_DELAY = (6.0, 12.0)
PAGE_DELAY_LATE = (12.0, 25.0)
ASIN_DELAY = (20.0, 40.0)
SCROLL_STEPS = (2, 4)


def _parse_star(text: str) -> float:
    m = re.search(r"([\d.]+)\s*out of\s*5", text or "")
    return float(m.group(1)) if m else 0.0


def _parse_date(text: str) -> str:
    # "Reviewed in the United States on October 17, 2026"
    m = re.search(r"on\s+([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})", text or "")
    if not m:
        return ""
    months = {name: i for i, name in enumerate(
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"], 1)}
    month = months.get(m.group(1))
    if not month:
        return ""
    return f"{m.group(3)}-{month:02d}"


def _logged_in(page) -> bool:
    """评论页出现 review 卡片，或页面明确显示已登录导航栏。"""
    try:
        if page.locator('[data-hook="review"]').count() > 0:
            return True
        if "ap/signin" in page.url:
            return False
        return page.locator("#nav-link-accountList").count() > 0 and "signin" not in page.url
    except Exception:
        return False


def _extract_page(page) -> list[dict]:
    """从当前评论页抽取全部评论。"""
    return page.evaluate("""() => {
        const out = [];
        document.querySelectorAll('[data-hook="review"]').forEach(card => {
            const g = (sel) => { const el = card.querySelector(sel); return el ? el.innerText.trim() : ''; };
            const starText = g('[data-hook="review-star-rating"]') || g('[data-hook="cmps-review-star-rating"]') || g('[class*="a-icon-alt"]');
            const titleEl = card.querySelector('[data-hook="review-title"]');
            let title = '';
            if (titleEl) {
                const spans = titleEl.querySelectorAll('span');
                title = spans.length >= 3 ? spans[2].innerText.trim() : titleEl.innerText.trim();
            }
            const body = g('[data-hook="review-body"]')
                || g('span[data-hook="review-body"] span')
                || g('.review-text-content');
            let variant = '';
            const vEl = card.querySelector('[data-hook="format-strip"]');
            if (vEl) variant = vEl.innerText.trim();
            out.push({
                star_text: starText,
                title: title,
                content: body,
                date_text: g('[data-hook="review-date"]'),
                variant: variant,
                profile: g('.a-profile-name'),
                verified: card.querySelector('[data-hook="avp-badge"]') ? 'Verified Purchase' : '',
            });
        });
        const countEl = document.querySelector('[data-hook="cr-filter-info-review-rating-count"]');
        const totalEl = document.querySelector('[data-hook="total-review-count"]');
        return {
            reviews: out,
            count_text: countEl ? countEl.innerText.trim() : '',
            total_text: totalEl ? totalEl.innerText.trim() : '',
        };
    }""")


def _human_pause(page, low: float, high: float) -> None:
    """随机停顿 + 轻微滚动，避免节奏过于机械。"""
    pause = random.uniform(low, high)
    steps = random.randint(*SCROLL_STEPS)
    for _ in range(steps):
        page.mouse.wheel(0, random.randint(300, 900))
        page.wait_for_timeout(random.randint(400, 1100))
    remaining = pause - steps * 0.75
    if remaining > 0:
        time.sleep(remaining)


def _extract_insights(page) -> dict:
    """抓商品详情页的评论洞察：Customers say 摘要 + 维度计数 + 全量星级分布。

    这些聚合数是基于该 ASIN 全部评分（例如 6,223 条）统计出来的，
    比页面上能看到的十几条原文更有代表性，是评论归因最可靠的输入。
    """
    return page.evaluate("""() => {
        const out = {summary: '', likes: [], dislikes: [], raw: '', star_dist: {}, total_ratings: 0};
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
        let node = null;
        while (walker.nextNode()) {
            const el = walker.currentNode;
            if (/^Customers say$/i.test((el.innerText||'').trim()) && el.children.length === 0) {
                node = el; break;
            }
        }

        // 1) 全量星级分布：从 #histogramTable 的 aria-label 读（"81 percent of reviews have 5 stars"）
        const table = document.querySelector('#histogramTable');
        if (table) {
            table.querySelectorAll('a[aria-label]').forEach(a => {
                const lab = a.getAttribute('aria-label') || '';
                const m = lab.match(/(\\d+)\\s*percent of reviews have (\\d) star/);
                if (m) out.star_dist[m[2]] = parseInt(m[1], 10);
            });
        }
        // 总评分数
        const gr = Array.from(document.querySelectorAll('*')).find(el =>
            el.children.length === 0 && /[\\d,]+ global ratings/.test(el.innerText||''));
        if (gr) out.total_ratings = parseInt((gr.innerText.match(/([\\d,]+)/)||['','0'])[1].replace(/,/g,''), 10) || 0;

        if (!node) return out;

        // 2) 摘要 + 维度计数：向上找到同时包含摘要和标签的容器
        let box = node;
        for (let i = 0; i < 8; i++) {
            const t = box.innerText || '';
            if (t.includes('Customers liked') || t.length > 500) break;
            box = box.parentElement;
            if (!box) return out;
        }
        const text = box.innerText || '';
        out.raw = text.slice(0, 1500);

        const m = text.match(/Customers say\\s*\\n([\\s\\S]*?)\\n(AI Generated|Generated from)/);
        if (m) out.summary = m[1].trim();

        const lines = text.split('\\n').map(s => s.trim()).filter(Boolean);
        let group = null;
        for (const line of lines) {
            if (/^Customers liked/i.test(line)) { group = 'likes'; continue; }
            if (/^Customers dislik/i.test(line)) { group = 'dislikes'; continue; }
            if (/^(Customers say|AI Generated|Generated from)/i.test(line)) { group = null; continue; }
            const hit = line.match(/^(.{2,40}?)\\((\\d{1,7})\\)$/);
            if (hit && group) {
                out[group].push({k: hit[1].trim(), n: parseInt(hit[2], 10)});
            }
        }
        return out;
    }""")


def collect(asin: str, page) -> dict:
    """抓取一个 ASIN 的公开评论。

    亚马逊已取消评论页分页（无分页栏、无 pageNumber 链接、无星级筛选链接），
    每个 ASIN 只能拿到当前展示的约 8 条最近评论。因此这里只取第一页，
    再逐段滚动确保懒加载内容全部渲染出来。
    """
    collected: dict[str, dict] = {}
    url = f"https://www.amazon.com/product-reviews/{asin}?reviewerType=all_reviews&sortBy=recent"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(random.randint(2500, 4500))
    if "ap/signin" in page.url or page.locator("#captchacharacters").count():
        return {"asin": asin, "error": "触发登录墙或验证码，已停止", "reviews": []}

    # 逐段滚动，让后续评论卡片渲染出来
    for _ in range(random.randint(4, 7)):
        page.mouse.wheel(0, random.randint(500, 1100))
        page.wait_for_timeout(random.randint(500, 1300))

    payload = _extract_page(page)
    items = payload.get("reviews") or []
    total_text = payload.get("total_text") or ""
    for raw in items:
        key = f"{(raw.get('title') or '')[:60]}|{(raw.get('content') or '')[:80]}"
        if key in collected:
            continue
        collected[key] = {
            "star": _parse_star(raw.get("star_text") or ""),
            "title": (raw.get("title") or "")[:200],
            "content": (raw.get("content") or "")[:1200],
            "period": _parse_date(raw.get("date_text") or ""),
            "variant": (raw.get("variant") or "")[:120],
            "profile": raw.get("profile") or "",
            "verified": raw.get("verified") or "",
        }
    print(f"    抓到 {len(collected)} 条（站点共 {total_text or '未知'}，亚马逊仅展示前若干条）", flush=True)

    # 再访问商品详情页，取基于全量评分的聚合洞察
    insights = {"summary": "", "likes": [], "dislikes": []}
    try:
        dp_url = f"https://www.amazon.com/dp/{asin}"
        page.goto(dp_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(random.randint(3000, 4500))
        for _ in range(random.randint(5, 8)):
            page.mouse.wheel(0, random.randint(700, 1100))
            page.wait_for_timeout(random.randint(450, 1000))
        insights = _extract_insights(page)
        print(
            f"    评论洞察：摘要 {len(insights.get('summary') or '')} 字，"
            f"正向标签 {len(insights.get('likes') or [])} 个，"
            f"负向标签 {len(insights.get('dislikes') or [])} 个",
            flush=True,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"    评论洞察抓取失败（不影响原文）：{str(exc)[:100]}", flush=True)

    return {
        "asin": asin,
        "reviews": list(collected.values()),
        "pages": 1,
        "total_text": total_text,
        "insights": insights,
    }


def _load_competitors(db_path: Path, asin: str, limit: int) -> list[str]:
    """从本地商品库找同市场、同品类、销量靠前的竞品 ASIN，用于抓取竞品评论。"""
    if not db_path.exists():
        return []
    import sqlite3
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT market_id, title FROM products WHERE upper(asin) = ? LIMIT 1", (asin.upper(),)
        ).fetchone()
        if not row:
            conn.close()
            return []
        seed_title = row["title"] or ""
        rows = conn.execute(
            """SELECT asin, title FROM products WHERE market_id = ?
               ORDER BY monthly_sales DESC LIMIT 400""", (row["market_id"],)
        ).fetchall()
        conn.close()
    except Exception:
        return []

    sys.path.insert(0, str(ROOT))
    import deepdive

    picked: list[str] = []
    for item in rows:
        cand = item["asin"]
        if not cand or cand.upper() == asin.upper():
            continue
        if not deepdive._same_category(seed_title, item["title"] or ""):
            continue
        picked.append(cand.upper())
        if len(picked) >= limit:
            break
    return picked


def main() -> None:
    argv = [a for a in sys.argv[1:] if a.strip()]
    include_competitors = False
    competitor_limit = 3
    asins: list[str] = []
    for arg in argv:
        if arg == "--with-competitors":
            include_competitors = True
        elif arg.startswith("--competitors="):
            include_competitors = True
            competitor_limit = max(1, min(int(arg.split("=", 1)[1] or 3), 8))
        else:
            asins.append(arg.strip().upper())
    if not asins:
        print("用法：python amazon_reviews.py ASIN [ASIN ...] [--with-competitors] [--competitors=N]")
        sys.exit(1)

    PROFILE.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(PROFILE), channel="chrome", headless=False, no_viewport=True,
            locale="en-US",
            args=[
                "--disable-blink-features=AutomationControlled",
                "--start-maximized",
                "--window-position=120,80",
            ],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        # 把窗口提到最前面，避免用户以为没弹出来
        try:
            page.bring_to_front()
            ctx.new_page().close()  # 某些环境下触发窗口激活
            page.bring_to_front()
        except Exception:
            pass
        print("已打开 Chrome 窗口，正在访问亚马逊评论页…", flush=True)

        probe_url = f"https://www.amazon.com/product-reviews/{asins[0]}/?reviewerType=all_reviews&pageNumber=1"
        page.goto(probe_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        print(f"  当前页面：{page.title()[:60]} | 评论卡片：{page.locator('[data-hook=\"review\"]').count()}", flush=True)

        if not _logged_in(page):
            print("亚马逊要求登录。请在弹出的 Chrome 窗口中登录（最长等待 "
                  f"{LOGIN_WAIT_SECONDS // 60} 分钟）…", flush=True)
            deadline = time.time() + LOGIN_WAIT_SECONDS
            while time.time() < deadline:
                if _logged_in(page):
                    break
                time.sleep(4)
            else:
                print("等待登录超时。", flush=True)
                ctx.close()
                sys.exit(2)
            print("登录成功，开始抓取。", flush=True)

        # 把种子 ASIN 展开成「种子 + 竞品」列表
        db_path = ROOT / "data" / "markets.db"
        targets: list[tuple[str, str]] = [(a, "seed") for a in asins]
        if include_competitors:
            for a in asins:
                comps = _load_competitors(db_path, a, competitor_limit)
                if comps:
                    print(f"  为 {a} 附加 {len(comps)} 个竞品：{', '.join(comps)}", flush=True)
                    targets.extend((c, "competitor") for c in comps)

        results = []
        for index, (asin, role) in enumerate(targets, 1):
            if index > 1:
                wait = random.uniform(*ASIN_DELAY)
                print(f"  切换 ASIN 前等待 {wait:.0f}s…", flush=True)
                time.sleep(wait)
            label = "种子" if role == "seed" else "竞品"
            print(f"[{index}/{len(targets)}] {asin}（{label}）", flush=True)
            data = collect(asin, page)
            data["role"] = role
            results.append(data)
            out = OUT_DIR / f"{asin}.json"
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            note = f"（{data['error']}）" if data.get("error") else ""
            print(f"  → {len(data.get('reviews') or [])} 条{note}，已存 {out}", flush=True)
        ctx.close()
    print("完成。")


if __name__ == "__main__":
    main()
