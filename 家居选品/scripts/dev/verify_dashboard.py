"""刷新看板页面并验证商品区模块与截图。"""

from playwright.sync_api import sync_playwright


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "8501" in pg.url), None)
        if page is None:
            print("没有看板标签页")
            return
        page.bring_to_front()
        page.reload(wait_until="load")
        page.wait_for_timeout(4000)
        info = page.evaluate("""() => ({
            productsModule: (document.querySelector('#products') || {}).innerText ? document.querySelector('#products').innerText.slice(0, 120) : '(空)',
            quadrantCards: [...document.querySelectorAll('#product-quadrant-block .summary')].map(e => e.innerText.replace(/\\n/g, ' ')),
            marginRows: document.querySelectorAll('#product-margin-list tbody tr').length,
            productSelect: !!document.querySelector('#product-market-select'),
        })""")
        for key, value in info.items():
            print(f"{key}: {value}")
        page.screenshot(path="data/dashboard_final.png", full_page=True)
        print("整页截图已存: data/dashboard_final.png")


if __name__ == "__main__":
    main()
