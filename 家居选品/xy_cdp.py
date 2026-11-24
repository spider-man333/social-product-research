"""西柚广告关键词采集器（CDP 方案）。

原理：不自己构造认证头，而是让**页面自己**发请求，我们在旁边用
CDP 的 Network domain 读响应体。这样凭证由浏览器负责，我们只拿数据。

关键接口（页面实测）：
  POST https://api.xydc.com/v2/asins/advertising/research/searchTerm/list/improved
  body: {
    resource:{country, asin},
    biz:{country, parentAsin, asins:[asin], page, pageSize, filters:{...}}
  }
  resp: {list:[{searchTerm, traffic, trafficRatio, ...}], total, page, pageSize, availableDate}

用法：
    python xy_cdp.py B0GK5XDBY3                      # 抓近 7 天
    python xy_cdp.py B0GK5XDBY3 2026-08-01 2026-08-31 # 抓指定区间
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
OUT = ROOT / "data" / "xiyou_cdp"
OUT.mkdir(parents=True, exist_ok=True)
API = "https://api.xydc.com/v2/asins/advertising/research/searchTerm/list/improved"
PAGE_SIZE = 20


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _open_time_picker(page) -> bool:
    """滚到关键词表，点它的时间控件。"""
    for _ in range(3):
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
            page.wait_for_timeout(1300)
            continue
        page.mouse.click(box[0]["x"], box[0]["y"])
        page.wait_for_timeout(2000)
        if page.locator(".el-picker-panel:visible").count():
            return True
    return False


def _pick_month(page, panel, year: int, month: int) -> bool:
    for _ in range(8):
        ys = panel.evaluate(
            "el => (el.innerText.match(/(\\d{4})\\s*年/g)||[]).map(s=>parseInt(s))")
        if not ys:
            break
        if min(ys) <= year <= max(ys):
            break
        btn = panel.locator(".d-arrow-left" if year < min(ys) else ".d-arrow-right").first
        try:
            btn.click(); page.wait_for_timeout(650)
        except Exception:
            return False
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


def set_month_range(page, y1: int, m1: int, y2: int, m2: int) -> bool:
    """把关键词表的时间范围设成 [y1-m1, y2-m2]。"""
    if not _open_time_picker(page):
        return False
    panel = page.locator(".el-picker-panel:visible").first
    if not panel.count():
        return False
    if not _pick_month(page, panel, y1, m1):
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
        _pick_month(page, panel, y2, m2)
    return True


def collect(page, asin: str, start: str | None = None,
            end: str | None = None, max_pages: int = 80,
            captcha_wait: int = 180) -> dict[str, Any]:
    """抓某个 ASIN 在指定时间窗的完整广告关键词列表。

    做法：让页面自己发请求，我们从 CDP 的 Network 事件里读响应体。
    凭证由浏览器负责，我们不构造也不读取任何认证信息。
    遇到验证码会等待重试（西柚的滑块通常 2-3 分钟自己消失）。
    """
    captured: list[dict] = []

    def on_resp(resp):
        if "searchTerm/list" not in resp.url:
            return
        try:
            captured.append(resp.json())
        except Exception:
            pass

    page.on("response", on_resp)

    def load_asin() -> str:
        """打开页面并查询该 ASIN，返回页面正文（用于判断状态）。"""
        page.goto("https://www.xydc.com/ad_analysis?country=US",
                  wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4500)
        box = page.locator('input[placeholder*="ASIN"], input[placeholder*="asin"]').first
        if not box.count():
            return ""
        box.fill(asin.upper())
        page.wait_for_timeout(700)
        box.press("Enter")
        page.wait_for_timeout(15000)
        # 确认页面真的切到了目标 ASIN（西柚切换有延迟）
        for _ in range(8):
            txt = page.locator("body").inner_text()
            mm = re.search(r"ASIN[:：]\s*\n?\s*([A-Z0-9]{10})", txt)
            if mm and mm.group(1) == asin.upper():
                break
            page.wait_for_timeout(2500)
        return page.locator("body").inner_text()

    body_txt = load_asin()
    if not body_txt:
        return {"error": "找不到 ASIN 输入框"}

    # 验证码：等它自己消失再继续（不直接失败，否则整轮抓取白跑）
    waited = 0
    while "拖动滑块" in body_txt and waited < captcha_wait:
        print(f"    遇到验证码，等待恢复…（已等 {waited}s）", flush=True)
        page.wait_for_timeout(15000)
        waited += 15
        body_txt = load_asin()
    if "拖动滑块" in body_txt:
        return {"error": "需要过验证码（等待超时）"}

    # 数据加载失败：重试一次
    if "数据加载失败" in body_txt:
        print("    数据加载失败，重试…", flush=True)
        page.wait_for_timeout(5000)
        body_txt = load_asin()
        if "数据加载失败" in body_txt:
            return {"error": "数据加载失败"}

    # 如果指定了时间范围，切换到该区间（会触发新的接口请求）
    if start and end:
        try:
            sy, sm = int(start[:4]), int(start[5:7])
            ey, em = int(end[:4]), int(end[5:7])
        except (ValueError, IndexError):
            return {"error": f"日期格式不对：{start} ~ {end}"}
        # 切换后页面会自己重新请求。记录切换前的数量，之后再取新增的，
        # 不要 clear()——响应可能比我们等的更慢，清了就丢了。
        before = len(captured)
        if not set_month_range(page, sy, sm, ey, em):
            return {"error": f"时间范围切换失败 {start}~{end}"}
        page.wait_for_timeout(2500)
        page.keyboard.press("Escape")
        # 最多等 30 秒，直到拿到新响应
        for _ in range(15):
            page.wait_for_timeout(2000)
            if len(captured) > before:
                break
        new_resp = captured[before:]
        print(f"    时间范围已切到 {start}~{end}，新增响应 {len(new_resp)} 个", flush=True)
        if not new_resp:
            return {"error": "切换时间范围后没有新数据"}
        # 只保留切换后拿到的（原地替换，保持 on_resp 闭包指向同一个列表）
        captured[:] = new_resp

    # 第一页由页面自己发出，已经进入 captured。
    # 后续页用「点页面上的下一页」触发——页面自己会带齐凭证。
    # （直接用 page.evaluate 发 fetch 会被 TokenEmpty 拦，因为凭证在自定义头里。）
    first = captured[0] if captured else {}
    total = int(_num(first.get("total")))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    pages = min(pages, max_pages)
    print(f"    total={total} 需翻 {pages} 页", flush=True)

    if pages > 1:
        # 每页 20 条，页数多时速度慢。限制单次最多翻的页数，
        # 前 N 页已经覆盖主要流量词，做阶段分析够用。
        for pno in range(2, min(pages, max_pages) + 1):
            nxt = page.locator(".el-pagination button.btn-next").first
            if not nxt.count():
                print(f"    [{pno}/{pages}] 没有下一页按钮，停止", flush=True)
                break
            try:
                if nxt.is_disabled():
                    print(f"    [{pno}/{pages}] 下一页已禁用，停止", flush=True)
                    break
                nxt.click(timeout=8000)
            except Exception as exc:  # noqa: BLE001
                print(f"    [{pno}/{pages}] 点击失败: {str(exc)[:60]}", flush=True)
                break
            page.wait_for_timeout(1300)
            if pno % 10 == 0 or pno == pages:
                print(f"    第 {pno}/{pages} 页（累计 {len(captured)} 个响应）", flush=True)

    # 合并去重
    seen: dict[str, dict] = {}
    for pl in captured:
        for item in pl.get("list") or []:
            kw = item.get("searchTerm")
            if not kw:
                continue
            if kw not in seen:
                seen[kw] = item
            else:
                # 取流量大的那条
                if _num(item.get("traffic")) > _num(seen[kw].get("traffic")):
                    seen[kw] = item

    if not seen:
        return {"error": "没拿到任何关键词（可能页面没加载完或没登录）",
                "asin": asin.upper(), "captured": len(captured)}

    # 数据校验：结果里必须出现查询的 ASIN。
    # 西柚切换 ASIN 有延迟，页面还没刷新完就抓会拿到上一个 ASIN 的数据。
    target = asin.upper()
    own_hits = 0
    for item in seen.values():
        for a in item.get("asinList") or []:
            if (a.get("asin") or "").upper() == target:
                own_hits += 1
    if own_hits == 0:
        sample = set()
        for item in list(seen.values())[:5]:
            for a in item.get("asinList") or []:
                if a.get("asin"):
                    sample.add(a["asin"])
        return {"error": f"数据里没有 {target}（可能抓到了上一个 ASIN 的数据）",
                "asin": target, "found_asins": sorted(sample)[:5]}

    avail = (captured[0] if captured else {}).get("availableDate") or {}
    return {
        "asin": asin.upper(),
        "total": total,
        "fetched": len(seen),
        "available_date": avail,
        "pages_captured": len(captured),
        "keywords": list(seen.values()),
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(ROOT))
    import ss_session
    from playwright.sync_api import sync_playwright

    if len(sys.argv) < 2:
        print(__doc__)
        return
    asin = sys.argv[1]
    start = sys.argv[2] if len(sys.argv) > 2 else None
    end = sys.argv[3] if len(sys.argv) > 3 else None

    if not ss_session.cdp_alive():
        ss_session.ensure_browser()

    with sync_playwright() as p:
        browser, ctx, page = ss_session.connect(p)
        print(f"\n=== {asin}  {'默认近7天' if not start else f'{start}~{end}'} ===", flush=True)
        d = collect(page, asin, start, end)
        if d.get("error"):
            print("失败:", d["error"]); sys.exit(1)

        f = OUT / f"{asin.upper()}{('_' + start) if start else ''}.json"
        f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n  时间范围: {d['available_date']}")
        print(f"  总词数: {d['total']}  实际抓到: {d['fetched']}")
        print(f"  已存 {f}")

        print("\n  TOP10（按广告流量）:")
        top = sorted(d["keywords"], key=lambda x: -_num(x.get("traffic")))[:10]
        for k in top:
            ratio = _num(k.get("trafficRatio")) * 100
            print(f"    {str(k.get('searchTerm'))[:36]:38} 流量{int(_num(k.get('traffic'))):>8,} "
                  f"占比{ratio:>5.1f}%  难度{k.get('searchTermCompetitiveDifficulty')}")


if __name__ == "__main__":
    main()
