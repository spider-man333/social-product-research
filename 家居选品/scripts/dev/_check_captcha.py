import sys
sys.path.insert(0, r"D:\家居选品")
import ss_session
from playwright.sync_api import sync_playwright

BASE = "https://www.xydc.com"
with sync_playwright() as p:
    browser, ctx, page = ss_session.connect(p)
    page.goto(BASE + "/ad_analysis?country=US", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(6000)
    body = page.locator("body").inner_text()
    print("需要验证码:", "拖动滑块" in body)
    print("已登录:", "微信扫码登录" not in body)
    if "拖动滑块" in body:
        print("!!! 需要人工过验证码 !!!")
    browser.close()
