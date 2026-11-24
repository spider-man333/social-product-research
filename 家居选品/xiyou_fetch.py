"""西柚洞察（xydc.com）竞品广告打法采集。

用途：学竞品在「新品期 / 中期 / 后期」三个阶段分别怎么投广告，
用来给本品的广告策略提供真实参照，而不是凭空写经验值。

依赖常驻 Chrome（ss_session），需要用户扫码登录一次。

数据来源（xydc.com 的路由，已实测）：
  /ad_analysis?country=US   洞察广告 —— 竞品广告关键词、广告流量占比
  /asin?country=US          反查关键词 —— ASIN 的流量词、自然/广告排名
  /search_term?country=US   关键词分析 —— 单个词的 ABA 排名、搜索量趋势

登录方式：
    先运行 python ss_session.py，在弹出的浏览器里打开 https://www.xydc.com/
    用微信扫码登录，之后本模块复用这个会话。

用法：
    python xiyou_fetch.py login                       # 检查登录态
    python xiyou_fetch.py ad B0HGQH3L3L               # 抓竞品广告结构
    python xiyou_fetch.py kw B0HGQH3L3L               # 抓关键词反查
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
CACHE = ROOT / "data" / "xiyou_cache"
CACHE.mkdir(parents=True, exist_ok=True)
BASE = "https://www.xydc.com"


def _cache_path(kind: str, key: str) -> Path:
    safe = "".join(c if c.isalnum() else "_" for c in key.upper())
    return CACHE / f"{kind}_{safe}.json"


def is_logged_in(page) -> bool:
    """判断西柚是否已登录。"""
    try:
        page.goto(BASE + "/ad_analysis?country=US", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        body = page.locator("body").inner_text()
        # 未登录时页面会出现「微信扫码登录」和「登录/注册」
        if "微信扫码登录" in body or "登录解锁更多功能" in body:
            return False
        return True
    except Exception:
        return False


EXTRACT_AD_JS = """() => {
    // 西柚的关键词表是 header / body 分离的两个 <table>：
    //   .x-table-header > table (只有 th，0 行数据)
    //   .x-table-body   > table (只有 td，没有 th)
    // 所以按容器找，不要按 thead/tbody 配对。

    const tables = [...document.querySelectorAll('table')];

    let kwHeads = [], kwRows = [];
    let headIdx = -1;
    for (let i = 0; i < tables.length; i++) {
        const heads = [...tables[i].querySelectorAll('thead th, tr th')].map(h => h.innerText.trim());
        if (heads.some(h => h.includes('关键词')) && heads.some(h => h.includes('广告流量'))) {
            kwHeads = heads; headIdx = i; break;
        }
    }
    if (headIdx >= 0) {
        // 表头表自身有数据就用它
        const selfRows = [...tables[headIdx].querySelectorAll('tbody tr')];
        if (selfRows.length) {
            kwRows = selfRows.map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()));
        } else {
            // 否则找紧随其后、列数匹配的数据表
            for (let j = headIdx + 1; j < tables.length; j++) {
                const rs = [...tables[j].querySelectorAll('tbody tr')];
                if (!rs.length) continue;
                const first = [...rs[0].querySelectorAll('td')];
                if (first.length >= 8) {
                    kwRows = rs.map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()));
                    break;
                }
            }
        }
    }

    // 分页总数
    let totalRows = 0;
    const pager = document.querySelector('.el-pagination');
    if (pager) {
        const m = (pager.innerText || '').match(/共\\s*([\\d,]+)\\s*条/);
        if (m) totalRows = parseInt(m[1].replace(/,/g, ''), 10) || 0;
    }

    // 广告活动
    const campaigns = [];
    tables.forEach(t => {
        [...t.querySelectorAll('tbody tr')].forEach(tr => {
            const c = [...tr.querySelectorAll('td')].map(td => td.innerText.trim());
            if (c.length >= 5 && /^SP-|^SB-|^SBV-/i.test(c[1] || '')) {
                campaigns.push({asin: c[0], group: c[1], traffic: c[2], share: c[3], words: c[4]});
            }
        });
    });

    const body = document.body.innerText;
    const grab = (re) => { const m = body.match(re); return m ? m[1] : null; };
    const summary = {
        sp_count: grab(/(\\d+)\\s*\\n?SP广告活动数量/),
        sb_count: grab(/(\\d+)\\s*\\n?SB广告活动数量/),
        sbv_count: grab(/(\\d+)\\s*\\n?SBV广告活动数量/),
        ad_traffic_score: grab(/广告流量得分\\s*\\n?([\\d,]+)/),
        total_ad_keywords: (body.match(/广告关键词有\\s*(\\d+)\\s*个/) || [])[1],
        title: (body.match(/ASIN：\\s*\\n?([A-Z0-9]{10})/) || [])[1],
    };

    return {kw_heads: kwHeads, kw_rows: kwRows, campaigns, summary,
            total_rows: totalRows, body_len: body.length};
}"""


def fetch_ad_history(page, asin: str, months_back: int) -> dict[str, Any]:
    """抓某 ASIN 在「回溯 N 个月」那个时间窗内的广告词分布。

    西柚的 month_picker 支持月份区间。用不同回溯窗口对比，
    就能还原竞品「前期打什么词 → 中期 → 后期」的演变。

    months_back=0 表示最近一个月，1 表示再往前一个月，以此类推。
    """
    import datetime
    today = datetime.date.today()
    # 目标月份：从今天往回推 months_back 个月
    y, m = today.year, today.month - months_back
    while m <= 0:
        m += 12
        y -= 1
    target = f"{y}-{m:02d}"

    page.goto(BASE + "/ad_analysis?country=US", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4500)

    inp = page.locator('input[placeholder*="ASIN"], input[placeholder*="asin"]').first
    if not inp.count():
        return {"error": "找不到输入框"}
    inp.fill(asin.upper())
    page.wait_for_timeout(700)
    inp.press("Enter")
    page.wait_for_timeout(13000)

    body = page.locator("body").inner_text()
    if "微信扫码登录" in body:
        return {"error": "未登录"}
    if "数据加载失败" in body:
        return {"error": "数据加载失败", "month": target}

    # 打开月份选择器，填入目标月份区间（同月即单月）
    try:
        picker = page.locator(".month_picker.month_range").first
        if not picker.count():
            picker = page.locator(".month_picker").first
        if picker.count():
            picker.click()
            page.wait_for_timeout(1200)
            # Element UI 月区间选择器：点两次同一个月 = 单月
            cells = page.locator(".el-month-table td")
            # 找目标月份的单元格
            target_cell = page.locator(f'.el-month-table td:has-text("{m}月")').first
            if target_cell.count():
                target_cell.click()
                page.wait_for_timeout(500)
                target_cell.click()
                page.wait_for_timeout(800)
                # 确定按钮
                ok = page.locator('.el-picker-panel__footer button:has-text("确定"), button:has-text("确定")').first
                if ok.count():
                    ok.click()
                page.wait_for_timeout(6000)
    except Exception as exc:  # noqa: BLE001
        print(f"    月份切换失败：{exc}", flush=True)

    raw = page.evaluate(EXTRACT_AD_JS) or {}
    rows = raw.get("kw_rows") or []
    heads = raw.get("kw_heads") or []

    def idx_of(*names):
        for nm in names:
            for i, h in enumerate(heads):
                if nm in h:
                    return i
        return None
    i_kw = idx_of("关键词")
    i_share = idx_of("流量占比")
    i_search = idx_of("周搜索量")

    kws = []
    for c in rows:
        if not c or i_kw is None or i_kw >= len(c):
            continue
        parts = str(c[i_kw]).split("\n")
        if not parts[0].strip():
            continue
        kws.append({
            "keyword": parts[0].strip(),
            "keyword_cn": parts[1].strip() if len(parts) > 1 else "",
            "traffic_share": c[i_share] if i_share is not None and i_share < len(c) else None,
            "weekly_searches": c[i_search] if i_search is not None and i_search < len(c) else None,
        })

    return {
        "asin": asin.upper(),
        "month": target,
        "months_back": months_back,
        "keywords": kws,
        "kw_count": len(kws),
    }


def fetch_ad(page, asin: str, retries: int = 3) -> dict[str, Any]:
    """抓某个 ASIN 的广告结构（结构化）。

    每次查询前强制刷新页面，否则西柚会沿用上一次的 ASIN 结果——
    实测连续查两个 ASIN 会拿到同一份数据。
    """
    last = None
    for attempt in range(retries + 1):
        page.goto(BASE + "/ad_analysis?country=US", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)

        inp = page.locator('input[placeholder*="ASIN"], input[placeholder*="asin"]').first
        if not inp.count():
            return {"error": "找不到 ASIN 输入框，页面结构可能变了", "asin": asin}
        inp.fill("")
        inp.fill(asin.upper())
        page.wait_for_timeout(800)

        btn = page.locator('button:has-text("查询"), button:has-text("搜索")').first
        if btn.count():
            btn.click()
        else:
            inp.press("Enter")
        page.wait_for_timeout(12000)

        body = page.locator("body").inner_text()
        if "微信扫码登录" in body:
            return {"error": "未登录", "asin": asin}

        # 启用示例 ASIN 说明输入没生效
        if "示例ASIN" in body and asin.upper() not in body:
            last = f"输入未生效（仍是示例页）"
            print(f"    ! {last}，重试", flush=True)
            time.sleep(2)
            continue

        # 数据加载失败：重试几次，确实拉不到就标记失败（不要当成"没投广告"）
        if "数据加载失败" in body:
            last = "数据加载失败"
            print(f"    ! 页面报加载失败，重试（第 {attempt+1} 次）", flush=True)
            time.sleep(4)
            continue

        # 校验页面上的 ASIN 确实是我们要查的
        shown = None
        m = re.search(r"ASIN[:：]\s*\n?\s*([A-Z0-9]{10})", body)
        if m:
            shown = m.group(1)
        if shown and shown != asin.upper():
            last = f"页面显示 {shown}，不是 {asin}"
            print(f"    ! {last}，重试", flush=True)
            time.sleep(2)
            continue
        break

    raw = page.evaluate(EXTRACT_AD_JS) or {}
    heads = raw.get("kw_heads") or []
    rows = raw.get("kw_rows") or []

    # 首屏表格常常还在渲染，等一会儿再取一次
    if not rows or not heads:
        for _ in range(4):
            page.wait_for_timeout(3000)
            retry = page.evaluate(EXTRACT_AD_JS) or {}
            if retry.get("kw_rows"):
                raw = retry
                heads = raw.get("kw_heads") or []
                rows = raw.get("kw_rows") or []
                break

    # 关键词表是 Element UI 分页（.el-pagination 显示「共 N 条」），只渲染当前页。
    # 逐页翻完，否则只拿到第一页，三层结构会算偏。
    total_rows = raw.get("total_rows") or 0

    def grab_rows():
        return (page.evaluate(EXTRACT_AD_JS) or {}).get("kw_rows") or []

    if total_rows > len(rows) and rows:
        print(f"    关键词表共 {total_rows} 条，当前 {len(rows)} 行，翻页抓全", flush=True)
        for _p in range(60):
            nxt = page.locator(".el-pagination button.btn-next").first
            if not nxt.count():
                break
            try:
                if nxt.is_disabled():
                    break
                nxt.click()
            except Exception:
                break
            page.wait_for_timeout(2200)
            more = grab_rows()
            if not more:
                break
            seen = {tuple(r[:5]) for r in rows}
            added = [r for r in more if tuple(r[:5]) not in seen]
            if not added:
                break
            rows = rows + added
            if len(rows) >= total_rows:
                break
        print(f"    翻页后共 {len(rows)} 个词", flush=True)

    # 解析关键词行
    def idx_of(*names):
        for nm in names:
            for i, h in enumerate(heads):
                if nm in h:
                    return i
        return None
    i_seq = idx_of("序号")
    i_kw = idx_of("关键词")
    i_traffic = idx_of("广告流量")
    i_share = idx_of("流量占比")
    i_aba = idx_of("ABA")
    i_search = idx_of("周搜索量")
    i_diff = idx_of("竞争难度")
    i_click = idx_of("Top3 点击份额")

    def clean(v):
        if v is None: return None
        return str(v).replace("\n", " ").strip()

    keywords = []
    for c in rows:
        if not c or len(c) < 4:
            continue
        kw_raw = c[i_kw] if i_kw is not None and i_kw < len(c) else ""
        if not kw_raw:
            continue
        parts = str(kw_raw).split("\n")
        kw = parts[0].strip()
        kw_cn = parts[1].strip() if len(parts) > 1 else ""
        keywords.append({
            "keyword": kw,
            "keyword_cn": kw_cn,
            "ad_traffic": clean(c[i_traffic]) if i_traffic is not None and i_traffic < len(c) else None,
            "traffic_share": clean(c[i_share]) if i_share is not None and i_share < len(c) else None,
            "aba_rank": clean(c[i_aba]) if i_aba is not None and i_aba < len(c) else None,
            "weekly_searches": clean(c[i_search]) if i_search is not None and i_search < len(c) else None,
            "difficulty": clean(c[i_diff]) if i_diff is not None and i_diff < len(c) else None,
            "top3_click_share": clean(c[i_click]) if i_click is not None and i_click < len(c) else None,
        })

    if last:
        # 重试用尽仍拿不到正确数据，宁可报错也不要存错数据
        return {"error": f"页面数据不匹配（{last}）", "asin": asin}

    # 区分「确实没投广告」和「关键词表加载失败」
    zero_kw = bool(re.search(r"广告关键词有\s*0\s*个", body))
    return {
        "asin": asin.upper(),
        "summary": raw.get("summary") or {},
        "campaigns": raw.get("campaigns") or [],
        "keywords": keywords,
        "kw_count": len(keywords),
        "no_ad_keywords": zero_kw and len(keywords) == 0,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def fetch_keyword_reverse(page, asin: str) -> dict[str, Any]:
    """抓 ASIN 的关键词反查（自然词 + 广告词）。"""
    page.goto(BASE + "/asin?country=US", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)

    inp = page.locator('input[placeholder*="ASIN"], input[placeholder*="asin"]').first
    if not inp.count():
        return {"error": "找不到 ASIN 输入框", "asin": asin}
    inp.fill(asin.upper())
    page.wait_for_timeout(600)
    btn = page.locator('button:has-text("查询"), button:has-text("搜索")').first
    if btn.count():
        btn.click()
    else:
        inp.press("Enter")
    page.wait_for_timeout(8000)

    body = page.locator("body").inner_text()
    if "微信扫码登录" in body:
        return {"error": "未登录", "asin": asin}

    return {
        "asin": asin.upper(),
        "page_text": body[:6000],
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def pick_competitors(market_id: str, new_days: int = 180,
                     limit: int = 6) -> dict[str, list[dict]]:
    """从本地商品库挑竞品，按上架时间分新品区 / 老品区。

    去重依据：同一父体的不同子体，品牌、评论数、变体数完全相同
    （实测 216 组同父体里 206 组销量也完全一致）。
    只按「销量+品牌」去重会漏掉变体（同父体变体销量可能不同），
    实测 1266 个子体会被当成 600 个产品，按父体指纹去重后是 595 个。

    每个区各取销量 TOP N。
    返回 {'new': [...], 'old': [...]}
    """
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(ROOT / "data" / "markets.db")) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            """SELECT asin, brand, title, price, review_count, monthly_sales,
                      available_days, bsr_rank, variations
               FROM products WHERE market_id=? AND monthly_sales>0
               ORDER BY monthly_sales DESC""", (market_id,))]

    seen, uniq = set(), []
    for r in rows:
        # 父体指纹：同父体的子体 品牌/评论数/变体数 一致
        fp = (r["brand"], r["review_count"], r["variations"])
        if fp in seen:
            continue
        seen.add(fp)
        uniq.append(r)

    new = [r for r in uniq if (r["available_days"] or 99999) <= new_days][:limit]
    old = [r for r in uniq if (r["available_days"] or 99999) > new_days][:limit]
    return {"new": new, "old": old}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]

    sys.path.insert(0, str(ROOT))
    import ss_session
    from playwright.sync_api import sync_playwright

    if not ss_session.cdp_alive():
        if not ss_session.ensure_browser():
            print("无法启动常驻浏览器"); sys.exit(1)

    with sync_playwright() as p:
        browser, ctx, page = ss_session.connect(p)

        if cmd == "login":
            if is_logged_in(page):
                print("✓ 西柚已登录")
            else:
                print("✗ 未登录")
                page.goto(BASE, wait_until="domcontentloaded", timeout=45000)
                print("已在浏览器打开 https://www.xydc.com/ ，请微信扫码登录")
                deadline = time.time() + 600
                while time.time() < deadline:
                    page.wait_for_timeout(5000)
                    if is_logged_in(page):
                        print("✓ 登录成功"); break
                else:
                    print("等待超时")
            return

        if cmd == "peers":
            # 列出某市场的竞品分区，不抓数据
            if len(sys.argv) < 3:
                print("用法: python xiyou_fetch.py peers <market_id>"); sys.exit(1)
            z = pick_competitors(sys.argv[2])
            for zone, label in (("new", "新品区（≤180天）"), ("old", "老品区（>180天）")):
                print(f"\n=== {label} ===")
                for r in z[zone]:
                    print(f"  {r['asin']}  {r['brand'][:16]:18} "
                          f"{r['available_days']:.0f}天 评论{r['review_count']:.0f} "
                          f"月销{r['monthly_sales']:.0f}")
            return

        if cmd == "zone":
            # 批量抓某市场的竞品广告，按新品/老品分别落盘
            if len(sys.argv) < 3:
                print("用法: python xiyou_fetch.py zone <market_id> [每个区抓几个]"); sys.exit(1)
            market_id = sys.argv[2]
            limit = int(sys.argv[3]) if len(sys.argv) > 3 else 3
            z = pick_competitors(market_id, limit=limit)

            for zone, label in (("new", "新品区"), ("old", "老品区")):
                print(f"\n=== 抓取 {label} ===", flush=True)
                for r in z[zone]:
                    asin = r["asin"]
                    print(f"  {asin} ({r['available_days']:.0f}天) …", flush=True)
                    data = fetch_ad(page, asin)
                    if data.get("error"):
                        print(f"    ✗ {data['error']}", flush=True)
                        if data["error"] == "未登录":
                            print("需要先登录：python xiyou_fetch.py login", flush=True)
                            sys.exit(1)
                        continue
                    data["zone"] = zone
                    data["available_days"] = r["available_days"]
                    data["monthly_sales"] = r["monthly_sales"]
                    data["review_count"] = r["review_count"]
                    out = _cache_path(f"zone_{zone}", asin)
                    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                    print(f"    ✓ {out.name}", flush=True)
                    time.sleep(3)
            return

        if cmd in ("ad", "kw"):
            asin = sys.argv[2] if len(sys.argv) > 2 else ""
            if not asin:
                print("缺少 ASIN"); sys.exit(1)
            fn = fetch_ad if cmd == "ad" else fetch_keyword_reverse
            data = fn(page, asin)
            if data.get("error"):
                print("失败:", data["error"]); sys.exit(1)
            out = _cache_path(cmd, asin)
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"已写入 {out}")
            if cmd == "ad":
                s = data.get("summary") or {}
                print(f"  广告活动：SP {s.get('sp_count') or '—'} 个 / SB {s.get('sb_count') or '—'} / SBV {s.get('sbv_count') or '—'}")
                print(f"  广告流量得分：{s.get('ad_traffic_score') or '—'}")
                print(f"  抓取关键词：{data.get('kw_count')} 个")
                for k in (data.get("keywords") or [])[:8]:
                    print(f"    {k['keyword'][:32]:34} 流量{k.get('ad_traffic') or '—':>10} "
                          f"占比{k.get('traffic_share') or '—':>8} 周搜{k.get('weekly_searches') or '—'}")
                print(f"  广告活动：{[c['group'] for c in (data.get('campaigns') or [])[:10]]}")
            else:
                print((data.get("page_text") or "")[:1200])
            return

        print(f"未知命令: {cmd}")


if __name__ == "__main__":
    main()
