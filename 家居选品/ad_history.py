"""按竞品生命周期阶段抓广告词，拼出完整打法时间线。

阶段定义（按竞品自己的上架天数）：
  启动期  0-30 天
  前期    30-90 天
  中期    90-180 天
  后期    180 天以上（看它最近 3 个月在投什么）

西柚只保留约 3 个月数据，所以能抓到的窗口取决于竞品上架多久：
  上架 ≤90 天  → 能抓 0-30、30-90
  上架 90-180  → 能抓 90-180
  上架 >180 天 → 只能抓最近 3 个月（代表「后期」）

用法：
    python ad_history.py B0HFTCT3J7 32       # 抓单个数：ASIN + 上架天数
    python ad_history.py --plan              # 只看计划，不抓
"""
from __future__ import annotations

import datetime
import json
import random
import re
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\家居选品")
CACHE = ROOT / "data" / "xiyou_history"
CACHE.mkdir(parents=True, exist_ok=True)
BASE = "https://www.xydc.com"

# 阶段定义：key, 标签, 起始天数, 结束天数
STAGES = [
    ("s0_30", "0-30 天（启动期）", 0, 30),
    ("s30_90", "30-90 天（前期）", 30, 90),
    ("s90_180", "90-180 天（中期）", 90, 180),
]
LATE = ("late", "后期（成熟期）", None, None)


def window_of(days_listed: int, lo: int, hi: int) -> tuple[int, int, int, int]:
    """竞品上架后第 lo~hi 天，对应的日历月份区间（起年, 起月, 止年, 止月）。"""
    today = datetime.date.today()
    launch = today - datetime.timedelta(days=days_listed)
    start = launch + datetime.timedelta(days=lo)
    end = launch + datetime.timedelta(days=max(lo, hi - 1))
    return start.year, start.month, end.year, end.month


def recent_window(months: int = 3) -> tuple[int, int, int, int]:
    """最近 N 个月（用于老品的「后期」）。"""
    today = datetime.date.today()
    y2, m2 = today.year, today.month
    total = y2 * 12 + (m2 - 1) - (months - 1)
    return total // 12, total % 12 + 1, y2, m2


def plan_for(days_listed: int, retention_months: int = 3) -> list[dict]:
    """某个竞品能抓哪些阶段。

    西柚只保留约 3 个月数据，早于这个窗口的阶段抓了也是 0 词，
    所以直接跳过，避免白跑。
    """
    out = []
    today = datetime.date.today()
    oldest = today.year * 12 + (today.month - 1) - (retention_months - 1)
    oldest_y, oldest_m = oldest // 12, oldest % 12 + 1

    for key, label, lo, hi in STAGES:
        if days_listed < hi:
            continue
        y1, m1, y2, m2 = window_of(days_listed, lo, hi)
        # 只要「结束月」落在保留期内就能抓；开始月更早的部分会被西柚自动截断。
        if (y2 * 12 + m2) < (oldest_y * 12 + oldest_m):
            continue
        out.append({"key": key, "label": label,
                    "window": [y1, m1, y2, m2],
                    "clipped": (y1 * 12 + m1) < (oldest_y * 12 + oldest_m)})

    # 后期：只要上架满 90 天，就能看它「最近 3 个月」在投什么
    # （这时候它已经过了启动期，能反映当前阶段的打法）
    if days_listed >= 90:
        y1, m1, y2, m2 = recent_window(3)
        out.append({"key": "late", "label": LATE[1], "window": [y1, m1, y2, m2]})
    return out


# ---------------- 浏览器操作 ----------------

def open_time_picker(page, retries: int = 3) -> bool:
    for _ in range(retries):
        page.evaluate("""() => {
            const ts=[...document.querySelectorAll('table')];
            for(let i=0;i<ts.length;i++){
                const th=[...ts[i].querySelectorAll('thead th, tr th')].map(h=>h.innerText.trim());
                if(th.some(h=>h.includes('关键词'))&&th.some(h=>h.includes('广告流量'))){
                    ts[i].scrollIntoView({block:'center'}); return;
                }
            }
        }""")
        page.wait_for_timeout(900)
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)
        box = page.evaluate("""() => {
            const o=[];
            document.querySelectorAll('.month_picker').forEach(el=>{
                const r=el.getBoundingClientRect();
                if(r.width>0&&r.height>0&&r.top>0&&r.top<innerHeight)
                    o.push({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
            });
            return o;
        }""")
        if not box:
            page.wait_for_timeout(1400)
            continue
        page.mouse.click(box[0]["x"], box[0]["y"])
        page.wait_for_timeout(2000)
        if page.locator(".el-picker-panel:visible").count():
            return True
    return False


def _go_to_year(page, panel, year: int) -> bool:
    for _ in range(8):
        ys = panel.evaluate(
            "el => (el.innerText.match(/(\\d{4})\\s*年/g)||[]).map(s=>parseInt(s))")
        if not ys:
            return False
        if min(ys) <= year <= max(ys):
            return True
        btn = panel.locator(".d-arrow-left" if year < min(ys) else ".d-arrow-right").first
        try:
            btn.click(); page.wait_for_timeout(650)
        except Exception:
            return False
    return False


def _click_month(page, panel, year: int, month: int) -> bool:
    _go_to_year(page, panel, year)
    cells = panel.locator(".el-month-table td")
    for i in range(cells.count()):
        c = cells.nth(i)
        try:
            if c.inner_text().strip() != f"{month}月":
                continue
            cls = c.get_attribute("class") or ""
            if "disabled" in cls or not c.is_visible():
                continue
            c.click()
            page.wait_for_timeout(750)
            return True
        except Exception:
            continue
    return False


def set_range(page, y1: int, m1: int, y2: int, m2: int) -> bool:
    panel = page.locator(".el-picker-panel:visible").first
    if not panel.count():
        return False
    if not _click_month(page, panel, y1, m1):
        return False
    if (y1, m1) == (y2, m2):
        cells = panel.locator(".el-month-table td")
        for i in range(cells.count()):
            c = cells.nth(i)
            try:
                cls = c.get_attribute("class") or ""
                if c.inner_text().strip() == f"{m1}月" and "in-range" in cls and c.is_visible():
                    c.click(); page.wait_for_timeout(750); break
            except Exception:
                continue
    else:
        _click_month(page, panel, y2, m2)
    return True


def kw_count(page):
    body = page.locator("body").inner_text()
    m = re.search(r"广告关键词有\s*(\d+)\s*个", body)
    return int(m.group(1)) if m else 0


def extract_keywords(page, max_pages: int = 80) -> list[dict]:
    js = """() => {
        const ts=[...document.querySelectorAll('table')];
        let heads=[], rows=[];
        for(let i=0;i<ts.length;i++){
            const th=[...ts[i].querySelectorAll('thead th, tr th')].map(h=>h.innerText.trim());
            if(th.some(h=>h.includes('关键词'))&&th.some(h=>h.includes('广告流量'))){
                heads=th;
                for(let j=i+1;j<ts.length;j++){
                    const rs=[...ts[j].querySelectorAll('tbody tr')];
                    if(rs.length){rows=rs.map(r=>[...r.querySelectorAll('td')].map(td=>td.innerText.trim()));break;}
                }
                break;
            }
        }
        const pg=document.querySelector('.el-pagination');
        const m=pg?(pg.innerText.match(/共\\s*([\\d,]+)\\s*条/)||[]):[];
        return {heads, rows, total:m[1]?parseInt(m[1].replace(/,/g,'')):0};
    }"""
    d = page.evaluate(js) or {}
    heads, rows, total = d.get("heads") or [], d.get("rows") or [], d.get("total") or 0
    seen = {tuple(r[:4]) for r in rows}
    for _ in range(max_pages):
        if len(rows) >= total:
            break
        nxt = page.locator(".el-pagination button.btn-next").first
        if not nxt.count():
            break
        try:
            if nxt.is_disabled():
                break
            nxt.click()
        except Exception:
            break
        page.wait_for_timeout(1600)
        more = (page.evaluate(js) or {}).get("rows") or []
        added = [r for r in more if tuple(r[:4]) not in seen]
        if not added:
            break
        for r in added:
            seen.add(tuple(r[:4]))
        rows += added

    def idx(*names):
        for nm in names:
            for i, h in enumerate(heads):
                if nm in h:
                    return i
        return None
    ik, it, ish, ise = idx("关键词"), idx("广告流量"), idx("流量占比"), idx("周搜索量")
    out = []
    for c in rows:
        if ik is None or ik >= len(c):
            continue
        p = str(c[ik]).split("\n")
        if not p[0].strip():
            continue
        out.append({
            "keyword": p[0].strip(),
            "keyword_cn": p[1].strip() if len(p) > 1 else "",
            "ad_traffic": c[it] if it is not None and it < len(c) else None,
            "traffic_share": c[ish] if ish is not None and ish < len(c) else None,
            "weekly_searches": c[ise] if ise is not None and ise < len(c) else None,
        })
    return out


def load_asin(page, asin: str) -> str | None:
    """打开某个 ASIN 的反查页，返回错误信息或 None。"""
    page.goto(BASE + "/ad_analysis?country=US", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4500)
    inp = page.locator('input[placeholder*="ASIN"], input[placeholder*="asin"]').first
    if not inp.count():
        return "找不到输入框"
    inp.fill(asin.upper())
    page.wait_for_timeout(700)
    inp.press("Enter")
    page.wait_for_timeout(14000)

    body = page.locator("body").inner_text()
    if "拖动滑块" in body:
        return "需要过验证码"
    m = re.search(r"ASIN[:：]\s*\n?\s*([A-Z0-9]{10})", body)
    if not m:
        return "页面没显示 ASIN"
    if m.group(1) != asin.upper():
        return f"页面显示 {m.group(1)}"
    if "数据加载失败" in body:
        return "数据加载失败"
    return None


def fetch_asin(page, asin: str, days_listed: int, force: bool = False) -> dict:
    """抓一个竞品所有能抓的阶段。已有缓存则跳过。"""
    out_path = CACHE / f"{asin.upper()}.json"
    cached = {}
    if out_path.exists() and not force:
        try:
            cached = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
    # 旧缓存可能没有 key 字段，按 label 反推补上
    LABEL_TO_KEY = {v[1]: v[0] for v in STAGES}
    LABEL_TO_KEY[LATE[1]] = "late"
    norm = []
    for s in cached.get("stages") or []:
        if not isinstance(s, dict):
            continue
        if not s.get("key"):
            s["key"] = LABEL_TO_KEY.get(s.get("label"))
        norm.append(s)
    cached["stages"] = norm
    done = {s["key"] for s in norm if s.get("key") and s.get("count")}

    plan = plan_for(days_listed)
    todo = [p for p in plan if p["key"] not in done]
    if not todo:
        print(f"  {asin}: 全部阶段已有缓存 {sorted(done)}", flush=True)
        return cached

    err = load_asin(page, asin)
    if err:
        print(f"  {asin}: 打开失败（{err}）", flush=True)
        return {"asin": asin, "days_listed": days_listed,
                "stages": cached.get("stages") or [], "error": err}

    results = list(cached.get("stages") or [])
    for p in todo:
        y1, m1, y2, m2 = p["window"]
        label = p["label"]
        print(f"    {label}  {y1}-{m1:02d}~{y2}-{m2:02d} …", end="", flush=True)
        got = None
        for attempt in range(3):
            if not open_time_picker(page):
                print(" 打不开控件", flush=True)
                break
            if not set_range(page, y1, m1, y2, m2):
                page.keyboard.press("Escape")
                page.wait_for_timeout(1500)
                continue
            page.wait_for_timeout(7000)
            n = kw_count(page)
            if n == 0:
                page.wait_for_timeout(5000)
                n = kw_count(page)
            if n > 0:
                got = extract_keywords(page)
                page.keyboard.press("Escape")
                break
            page.keyboard.press("Escape")
            page.wait_for_timeout(2000 + attempt * 1500)

        if got:
            print(f" {len(got)} 词", flush=True)
            results = [s for s in results if s.get("key") != p["key"]]
            results.append({**p, "count": len(got), "keywords": got})
        else:
            print(" 无数据", flush=True)
            results = [s for s in results if s.get("key") != p["key"]]
            results.append({**p, "count": 0, "keywords": []})
        time.sleep(3 + random.random() * 3)

    data = {"asin": asin.upper(), "days_listed": days_listed,
            "stages": results, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"    已存 {out_path.name}", flush=True)
    return data


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(ROOT))

    if "--plan" in sys.argv:
        for d in (32, 69, 130, 170, 400):
            print(f"\n上架 {d} 天可抓：")
            for p in plan_for(d):
                y1, m1, y2, m2 = p["window"]
                print(f"  {p['label']:20} {y1}-{m1:02d} ~ {y2}-{m2:02d}")
        return

    if len(sys.argv) < 3:
        print(__doc__)
        return
    asin = sys.argv[1]
    days = int(sys.argv[2])

    import ss_session
    from playwright.sync_api import sync_playwright
    if not ss_session.cdp_alive():
        ss_session.ensure_browser()

    with sync_playwright() as p:
        browser, ctx, page = ss_session.connect(p)
        print(f"\n=== {asin}  上架 {days} 天 ===", flush=True)
        d = fetch_asin(page, asin, days, force="--force" in sys.argv)
        for s in d.get("stages") or []:
            print(f"  {s['label']}: {s['count']} 词")


if __name__ == "__main__":
    main()
