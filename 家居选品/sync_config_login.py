"""把 CDP 导出的最新 Cookie 和一级类目清单写回 config.json。

Cookie 过期时重新跑 scripts/cdp_cookies.mjs，再跑本脚本即可。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    cookie_file = ROOT / "data" / "_sellersprite_cookie.txt"
    roots_file = ROOT / "data" / "root_categories.json"
    if not cookie_file.exists():
        sys.exit("缺少 data/_sellersprite_cookie.txt，请先运行 node scripts/cdp_cookies.mjs")
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    config["request"]["headers"]["Cookie"] = cookie_file.read_text(encoding="utf-8").strip()
    if roots_file.exists():
        roots = json.loads(roots_file.read_text(encoding="utf-8"))["items"]
        config["category_selector"]["categories"] = [
            {"id": item["id"], "name": item["name"]} for item in roots
        ]
    (ROOT / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"config.json 已更新：Cookie {len(config['request']['headers']['Cookie'])} 字符，"
          f"{len(config['category_selector']['categories'])} 个一级类目")


if __name__ == "__main__":
    main()
