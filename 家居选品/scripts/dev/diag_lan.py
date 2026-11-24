"""内网访问诊断：一次性定位「电脑/手机打不开看板」的原因。

用法：python diag_lan.py
"""

import socket
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PORT = 8501


def get_lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def read_proxy_settings() -> dict:
    result = {}
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        for name in ("ProxyEnable", "ProxyServer", "ProxyOverride", "AutoConfigURL"):
            try:
                value, _ = winreg.QueryValueEx(key, name)
                result[name] = value
            except FileNotFoundError:
                result[name] = None
        winreg.CloseKey(key)
    except Exception as exc:
        result["error"] = str(exc)
    return result


def test_http(url: str, use_proxy: bool) -> str:
    if not use_proxy:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(url, timeout=5) as response:
            body = response.read(200)
            return f"HTTP {response.status}，返回 {len(body)} 字节"
    except Exception as exc:
        return f"失败：{type(exc).__name__}: {exc}"


def main() -> None:
    lan_ip = get_lan_ip()
    print("=" * 60)
    print(f"本机内网 IP：{lan_ip}")
    print("=" * 60)

    print("\n[1] 本机端口监听状态")
    for host in ("127.0.0.1", lan_ip):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(2)
        try:
            sock.connect((host, PORT))
            print(f"  {host}:{PORT}  可连接 ✓")
        except OSError as exc:
            print(f"  {host}:{PORT}  连接失败 ✗（{exc}）")
        finally:
            sock.close()

    print("\n[2] HTTP 请求测试（绕过代理）")
    print(f"  http://127.0.0.1:{PORT}/  →  {test_http(f'http://127.0.0.1:{PORT}/', use_proxy=False)}")
    print(f"  http://{lan_ip}:{PORT}/  →  {test_http(f'http://{lan_ip}:{PORT}/', use_proxy=False)}")

    print("\n[3] 系统代理设置（浏览器默认走这里）")
    proxy = read_proxy_settings()
    for name, value in proxy.items():
        print(f"  {name} = {value}")

    if proxy.get("ProxyEnable") == 1:
        override = str(proxy.get("ProxyOverride") or "")
        if "192.168.*" in override or "<local>" in override:
            print("  → 已包含内网绕过规则，代理不是问题")
        else:
            print("  ⚠ 系统代理已开启，但没有绕过 192.168.* —— 这就是打不开的原因！")
            print("     修复命令：")
            print('     Set-ItemProperty -Path "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings" -Name ProxyOverride -Value "192.168.*;10.*;172.16.*;<local>"')
    else:
        print("  → 系统代理未开启，浏览器可直接访问内网地址")

    print("\n[4] 走浏览器同样代理设置访问内网地址")
    print(f"  http://{lan_ip}:{PORT}/  →  {test_http(f'http://{lan_ip}:{PORT}/', use_proxy=True)}")

    print("\n" + "=" * 60)
    print("结论对照：")
    print("  第2项成功、第4项失败 → 系统代理拦截，执行上面那条修复命令")
    print("  第2项就失败          → 服务未监听该 IP，检查启动参数 --host 0.0.0.0")
    print("  电脑第2项成功但手机失败 → 路由器 AP 隔离，需登录路由器关闭")
    print("=" * 60)


if __name__ == "__main__":
    main()
