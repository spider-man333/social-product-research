"""检查市场详情页的分页控件与商品表状态。"""

from playwright.sync_api import sync_playwright

NODE = "1055398:13679381:3256921011"


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        context = browser.contexts[0]
        page = next((pg for pg in context.pages if "sellersprite" in pg.url), context.pages[0])
        print("页面:", page.url[:120])
        info = page.evaluate("""() => {
            const pagination = document.querySelector('.el-pagination') || document.querySelector('[class*=pagination]');
            const tabs = [...document.querySelectorAll('.el-tabs__item, [role=tab], .nav-item')].map(e => e.innerText.trim()).filter(Boolean);
            const nextBtn = document.querySelector('.btn-next');
            return {
                url: location.href,
                paginationText: pagination ? pagination.innerText.replace(/\\n/g, ' | ') : '未找到',
                paginationHTML: pagination ? pagination.outerHTML.slice(0, 600) : '未找到',
                nextBtnExists: !!nextBtn,
                nextBtnDisabled: nextBtn ? nextBtn.disabled || nextBtn.classList.contains('disabled') : null,
                tabs: tabs.slice(0, 12),
                bodyLen: document.body.innerText.length,
            };
        }""")
        for key, value in info.items():
            print(f"{key}: {str(value)[:300]}")


if __name__ == "__main__":
    main()
