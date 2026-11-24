import urllib.request, zipfile, io, sys
from pathlib import Path

OUT = Path(r"D:\家居选品\_clawhub_skills")
OUT.mkdir(exist_ok=True)

TARGETS = {
    "1688-product-find": "1688智能选品",
    "1688-source-suppliers": "1688找供应商",
}

for slug, name in TARGETS.items():
    url = f"https://wry-manatee-359.convex.site/api/v1/download?slug={slug}"
    print(f"\n{'='*60}\n{name} ({slug})")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
        print(f"  下载 {len(body)/1024:.1f} KB")
        zf = zipfile.ZipFile(io.BytesIO(body))
        dest = OUT / slug
        dest.mkdir(exist_ok=True)
        zf.extractall(dest)
        names = zf.namelist()
        print(f"  解压 {len(names)} 个文件:")
        for n in names[:30]:
            print(f"    {n}")
    except Exception as e:
        print(f"  ERR {type(e).__name__}: {e}")
