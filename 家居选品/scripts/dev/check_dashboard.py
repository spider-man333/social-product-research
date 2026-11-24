"""CDP 检查看板页面：商品区模块是否存在与内容。"""

from playwright.sync_api import sync_playwright


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "8501" in pg.url), None)
        if page is None:
            page = context.new_page()
            page.goto("http://127.0.0.1:8501", wait_until="load")
        print("看板页:", page.url)
        print("看板页:", page.url)
        page.reload(wait_until="load")
        page.wait_for_timeout(3000)
        info = page.evaluate("""() => ({
            productsExists: !!document.querySelector('#products'),
            productsHTML: (document.querySelector('#products') || {}).innerHTML ? document.querySelector('#products').innerHTML.slice(0, 200) : '(空)',
            overviewCards: document.querySelectorAll('#overview .summary').length,
            contentText: (document.querySelector('#content') || {}).innerText ? document.querySelector('#content').innerText.slice(0, 60) : '',
        })""")
        for key, value in info.items():
            print(f"{key}: {value}")
        page.screenshot(path="data/dashboard_check.png", full_page=True)
        print("截图已存: data/dashboard_check.png")


if __name__ == "__main__":
    main()
