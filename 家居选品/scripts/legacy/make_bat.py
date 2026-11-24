"""生成 UTF-8 无 BOM 的采集启动脚本（避免 cmd 解析中文乱码）。

用法（在项目根目录或任意位置运行均可）：
    python scripts/legacy/make_bat.py
输出写到项目根目录的「启动采集.bat」。解释器使用当前运行本脚本的 python，
项目路径按脚本位置向上两级推导，换机器不用改。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

lines = [
    "@echo off",
    "chcp 65001 >nul",
    f'cd /d "{ROOT}"',
    "set PYTHONIOENCODING=utf-8",
    "set CHROME_VERSION=156.0.8078.47",
    f"set PY={sys.executable}",
    "echo ============================================",
    "echo 1) A Chrome window will open - please log in to SellerSprite",
    "echo 2) Then it will auto-collect products for 3 markets",
    "echo ============================================",
    '"%PY%" browser_capture.py',
    "if errorlevel 1 goto fail",
    '"%PY%" make_config.py',
    "if errorlevel 1 goto fail",
    '"%PY%" main.py collect-products --config config.json --markets "1055398:1063252:1063280:17874221011,1055398:1063252:1063268:362533011:17874236011,1055398:284507:13162311:13218891:367232011:409672" --csv data/products_1055398.csv --db data/markets.db',
    "if errorlevel 1 goto fail",
    "echo.",
    "echo === ALL DONE === ",
    "pause",
    "exit /b 0",
    ":fail",
    "echo.",
    "echo === FAILED - send the error above to Claude ===",
    "pause",
    "exit /b 1",
]

out = ROOT / "启动采集.bat"
out.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
print(f"已写入 {out}（UTF-8 无 BOM，ASCII 输出）")
