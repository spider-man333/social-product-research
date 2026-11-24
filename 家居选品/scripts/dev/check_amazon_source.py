"""验证亚马逊评论来源在深挖面板中的渲染。"""

from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8501/"
OUT = Path(__file__).resolve().parents[2] / "data" / "check-amazon-source.png"
TARGET = "B07SXK15XQ"


def main() -> None:
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1500, "height": 1100})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)

        pick = page.locator("#dd-pick")
        print("下拉存在:", pick.count() > 0)
        if pick.count():
            pick.select_option(TARGET)
            page.wait_for_timeout(2500)

        text = page.locator("#dd-body").inner_text()
        print("长度:", len(text))
        for label in ["竞品群落", "评论归因", "差评痛点", "好评驱动", "近期差评样本", "关键洞察"]:
            print(f"  {label}: {'✓' if label in text else '✗'}")

        idx = text.find("评论归因")
        print("\n--- 评论归因 ---")
        print(text[idx: idx + 400] if idx >= 0 else "未找到")

        page.locator("#deepdive").scroll_into_view_if_needed()
        page.evaluate("document.querySelector('#dd-body').scrollIntoView({block:'start'})")
        page.mouse.wheel(0, 1600)
        page.wait_for_timeout(700)
        page.screenshot(path=str(OUT))
        print(f"\n截图：{OUT}")
        print("JS 错误:", errors or "无")
        browser.close()


if __name__ == "__main__":
    main()
