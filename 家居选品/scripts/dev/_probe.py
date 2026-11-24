import json, urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")

def probe(table):
    url = f"https://data.census.gov/api/access/data/table?g=010XX00US$0400000&id={table}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read())
        rows = (d.get("response") or {}).get("data") or []
        print(f"{table}: {len(rows)} 行")
        if len(rows) >= 2:
            hdr = rows[0]
            print("  列:", hdr[:14])
            us = [r for r in rows[1:] if r and str(r[hdr.index('NAME')]).strip() == "United States"]
            if us:
                print("  全国行:", us[0][:14])
        return rows
    except Exception as e:
        print(f"{table}: ERR {type(e).__name__} {e}")
        return None

for t in ["ACSDT5Y2023.B08301", "ACSDT5Y2023.B08303", "ACSST5Y2023.S1401"]:
    probe(t)
    print()
