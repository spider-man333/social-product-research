"""打印当前可访问的看板地址，并检查局域网可达性。

用法：
    python show_lan_url.py
"""

from __future__ import annotations

import socket
import sys
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PORT = 8501


def lan_ips() -> list[tuple[str, str]]:
    """返回 [(网卡名, IP)]，排除回环和 APIPA（169.254）。"""
    results: list[tuple[str, str]] = []
    try:
        import subprocess
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-NetIPAddress -AddressFamily IPv4 | "
             "Where-Object {$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' "
             "-and $_.AddressState -eq 'Preferred'} | "
             "ForEach-Object { \"$($_.InterfaceAlias)|$($_.IPAddress)\" }"],
            capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace")
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if "|" in line:
                iface, ip = line.split("|", 1)
                results.append((iface.strip(), ip.strip()))
    except Exception:
        pass
    if not results:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            results.append(("默认网卡", s.getsockname()[0]))
            s.close()
        except OSError:
            pass
    return results


def probe(ip: str) -> tuple[bool, str]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{ip}:{PORT}/", timeout=4) as r:
            return True, f"HTTP {r.status}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:60]


def main() -> None:
    ips = lan_ips()
    if not ips:
        print("没有找到可用的内网 IP。请确认已连接 WiFi 或有线网络。")
        return

    print("=" * 62)
    print("看板可访问地址")
    print("=" * 62)
    best = None
    for iface, ip in ips:
        ok, detail = probe(ip)
        mark = "✓" if ok else "✗"
        print(f"\n  {mark} http://{ip}:{PORT}/")
        print(f"     网卡：{iface}   状态：{detail}")
        if ok and best is None:
            best = ip

    if best:
        print("\n" + "=" * 62)
        print(f"手机/其他设备访问：http://{best}:{PORT}/")
        print("=" * 62)
    else:
        print("\n服务似乎没有正常响应，检查是否已启动：" )
        print("  python main.py serve --db data/markets.db --config config.json --host 0.0.0.0 --port 8501")

    print("\n注意：IP 由路由器分配，换 WiFi 或重启路由后可能变化。")
    print("每次想知道当前地址，重新运行本脚本即可。")


if __name__ == "__main__":
    main()
