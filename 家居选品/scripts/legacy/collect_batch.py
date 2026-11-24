"""依次采集多个细分市场。每个市场采集后立即写回 CSV，中途失败不影响已完成的。"""

import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PY = sys.executable
MARKETS = [
    ("Bar Sets", "1055398:284507:289754:760384:289731"),
    ("Bathroom Trays", "1055398:1063236:1063238:3731971:13749741"),
    ("Bean Bags", "1055398:1063306:1063318:107166611011:3733531"),
    ("Bed Risers", "1055398:1063252:3732231:3732271"),
]

for idx, (name, mid) in enumerate(MARKETS, 1):
    print(f"\n{'='*60}", flush=True)
    print(f"[{idx}/{len(MARKETS)}] {name}  {mid}", flush=True)
    print("=" * 60, flush=True)
    t0 = time.time()
    proc = subprocess.run(
        [PY, "collect_market.py", mid],
        cwd=r"D:\家居选品",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in (proc.stdout or "").splitlines()[-6:]:
        print("  " + line, flush=True)
    if proc.returncode != 0:
        print(f"  失败 (code={proc.returncode})", flush=True)
        for line in (proc.stderr or "").splitlines()[-4:]:
            print("  " + line, flush=True)
    print(f"  耗时 {time.time()-t0:.0f}s", flush=True)
    if idx < len(MARKETS):
        time.sleep(3)
print("\n全部完成")
