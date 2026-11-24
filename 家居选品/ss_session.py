"""常驻 Chrome 会话管理：登录一次，长期复用。

问题：卖家精灵的登录 cookie（Sprite-X-Token / rank-login-user）是会话级的
（persistent=0），浏览器进程一关就没了。之前的脚本每次用完 ctx.close()，
导致每次都要重新登录。

方案：启动一个**常驻**的 Chrome 进程，带 --remote-debugging-port。
之后所有脚本通过 CDP 连接它，只连接不关闭，会话就一直保留。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(r"D:\家居选品")
PROFILE = ROOT / "data" / "login-profile"
CDP_PORT = 9333
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _chrome_path() -> str | None:
    for p in CHROME_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_browser(headless: bool = False) -> bool:
    """确保常驻浏览器在跑。返回是否可用。"""
    if cdp_alive():
        return True

    exe = _chrome_path()
    if not exe:
        print("找不到 Chrome，请手动启动：", file=sys.stderr)
        print(f'  chrome.exe --remote-debugging-port={CDP_PORT} --user-data-dir="{PROFILE}"', file=sys.stderr)
        return False

    PROFILE.mkdir(parents=True, exist_ok=True)
    args = [
        exe,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
    ]
    if headless:
        args.append("--headless=new")
    subprocess.Popen(args, close_fds=True)

    for _ in range(30):
        time.sleep(0.8)
        if cdp_alive():
            return True
    return False


def connect(p):
    """连接常驻浏览器，返回 (browser, context, page)。不关闭浏览器。"""
    browser = p.chromium.connect_over_cdp(CDP_URL)
    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    return browser, ctx, page


def check_login(page) -> bool:
    """检查卖家精灵登录态。"""
    try:
        page.goto("https://www.sellersprite.com/v3/keyword-miner",
                  wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        title = page.title()
        return "关键词" in title and "登录" not in title
    except Exception:
        return False


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"检查常驻浏览器 (端口 {CDP_PORT})…")
    if not ensure_browser():
        print("启动失败")
        sys.exit(1)
    print("浏览器已就绪")

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser, ctx, page = connect(p)
        print(f"已连接，当前页面数: {len(ctx.pages)}")

        if check_login(page):
            print("✓ 登录态有效")
        else:
            print("登录态无效，请在打开的浏览器窗口里登录卖家精灵")
            print(f"  当前页面: {page.title()[:60]}")
            try:
                page.goto("https://www.sellersprite.com/v3/keyword-miner",
                          wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            deadline = time.time() + 600
            while time.time() < deadline:
                page.wait_for_timeout(4000)
                if check_login(page):
                    print("✓ 登录成功，会话已保存在常驻浏览器里，后续脚本不用再登录")
                    break
            else:
                print("等待超时")
        # 关键：不关闭 browser / ctx
        print("\n浏览器保持运行。后续脚本用 connect() 复用这个会话即可。")
        print(f"关闭方法: 手动关掉那个 Chrome 窗口，或 taskkill 对应进程")


if __name__ == "__main__":
    main()
