"""地域分层与人群基数测算：从 Census 官方接口拉州级数据。

数据源（均无需 API Key）：
  - data.census.gov/api/access/data/table   州级 ACS 详细表
  - www2.census.gov 静态 CSV                州人口估算

输出：
  data/region_profile.json   各州人口、收入、住房结构、自有率
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"D:\家居选品")
OUT = ROOT / "data" / "region_profile.json"
CACHE = ROOT / "data" / "census_cache"
CACHE.mkdir(exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")

STATE_FIPS = {
    "01": "Alabama", "02": "Alaska", "04": "Arizona", "05": "Arkansas",
    "06": "California", "08": "Colorado", "09": "Connecticut", "10": "Delaware",
    "11": "District of Columbia", "12": "Florida", "13": "Georgia", "15": "Hawaii",
    "16": "Idaho", "17": "Illinois", "18": "Indiana", "19": "Iowa",
    "20": "Kansas", "21": "Kentucky", "22": "Louisiana", "23": "Maine",
    "24": "Maryland", "25": "Massachusetts", "26": "Michigan", "27": "Minnesota",
    "28": "Mississippi", "29": "Missouri", "30": "Montana", "31": "Nebraska",
    "32": "Nevada", "33": "New Hampshire", "34": "New Jersey", "35": "New Mexico",
    "36": "New York", "37": "North Carolina", "38": "North Dakota", "39": "Ohio",
    "40": "Oklahoma", "41": "Oregon", "42": "Pennsylvania", "44": "Rhode Island",
    "45": "South Carolina", "46": "South Dakota", "47": "Tennessee", "48": "Texas",
    "49": "Utah", "50": "Vermont", "51": "Virginia", "53": "Washington",
    "54": "West Virginia", "55": "Wisconsin", "56": "Wyoming",
}

# 气候区（能源部/NOAA 口径），用于识别冬季长度与空调需求
CLIMATE_ZONE = {
    # 炎热潮湿（南部）
    "01": "hot", "12": "hot", "13": "hot", "22": "hot", "28": "hot",
    "40": "hot", "45": "hot", "48": "hot",
    # 混合潮湿
    "05": "mixed", "21": "mixed", "24": "mixed", "29": "mixed",
    "37": "mixed", "47": "mixed", "51": "mixed", "10": "mixed",
    "11": "mixed",
    # 炎热干燥
    "04": "dry", "32": "dry", "35": "dry",
    # 海洋性
    "41": "marine", "53": "marine", "06": "marine",
    # 寒冷（北部）
    "17": "cold", "18": "cold", "19": "cold", "20": "cold", "26": "cold",
    "27": "cold", "31": "cold", "38": "cold", "39": "cold", "42": "cold",
    "46": "cold", "50": "cold", "55": "cold", "09": "cold", "25": "cold",
    "33": "cold", "34": "cold", "36": "cold", "44": "cold", "23": "cold",
    "02": "cold", "16": "cold", "30": "cold", "49": "cold", "56": "cold",
    "54": "cold", "15": "marine",
}


def fetch(url: str, cache_name: str | None = None, retries: int = 3) -> bytes:
    if cache_name:
        cached = CACHE / cache_name
        if cached.exists() and cached.stat().st_size > 100:
            return cached.read_bytes()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            if cache_name:
                (CACHE / cache_name).write_bytes(body)
            return body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            time.sleep(2 + attempt * 2)
    raise RuntimeError(f"下载失败 {url}: {last}")


def acs_table(table_id: str, cache_name: str) -> dict[str, dict]:
    """拉州级 ACS 表，返回 {州名: {变量: 值}}。

    g=010XX00US$0400000 表示「全国下辖的全部州」，比逐个州查询省 50 倍请求。
    """
    url = f"https://data.census.gov/api/access/data/table?g=010XX00US$0400000&id={table_id}"
    print(f"  拉取 {table_id} …", flush=True)
    raw = fetch(url, cache_name)
    payload = json.loads(raw)
    resp = payload.get("response") or {}
    rows = resp.get("data") or []
    if len(rows) < 2:
        return {}
    headers = rows[0]
    name_idx = headers.index("NAME") if "NAME" in headers else None
    if name_idx is None:
        return {}
    out: dict[str, dict] = {}
    for row in rows[1:]:
        if not row or name_idx >= len(row) or not row[name_idx]:
            continue
        name = str(row[name_idx]).strip()
        record = {}
        for i, key in enumerate(headers):
            if i >= len(row):
                continue
            record[key] = row[i]
        out[name] = record
    print(f"    得到 {len(out)} 个地区", flush=True)
    return out


def main() -> None:
    print("=" * 60)
    print("第 4/5 步数据采集：美国州级人口与住房结构")
    print("=" * 60)

    # 1. 州人口估算（静态 CSV）
    print("\n[1/4] 州人口估算")
    csv_body = fetch(
        "https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/state/totals/NST-EST2024-ALLDATA.csv",
        "NST-EST2024-ALLDATA.csv")
    lines = csv_body.decode("utf-8", errors="replace").splitlines()
    header = lines[0].split(",")
    i_state = header.index("STATE")
    i_name = header.index("NAME")
    i_pop = header.index("POPESTIMATE2024")
    i_hh = header.index("HOUSEHOLDS2024") if "HOUSEHOLDS2024" in header else None
    population: dict[str, int] = {}
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) <= i_pop:
            continue
        fips = parts[i_state].strip().zfill(2)
        if fips == "00":
            continue
        name = parts[i_name].strip()
        try:
            population[name] = int(float(parts[i_pop]))
        except (ValueError, IndexError):
            continue
    print(f"  {len(population)} 个州/地区")

    # 2. 家庭收入中位数（S1901）
    print("\n[2/4] 家庭收入中位数")
    s1901 = acs_table("ACSST5Y2023.S1901", "ACSST5Y2023_S1901.json")
    # S1901_C01_012E = 家庭收入中位数
    income: dict[str, float] = {}
    for name, rec in s1901.items():
        val = rec.get("S1901_C01_012E")
        try:
            if val and float(val) > 0:
                income[name] = float(val)
        except (ValueError, TypeError):
            continue
    print(f"  有收入数据的地区: {len(income)}")

    # 3. 住房自有率（B25003）
    print("\n[3/4] 住房自有率")
    b25003 = acs_table("ACSDT5Y2023.B25003", "ACSDT5Y2023_B25003.json")
    tenure: dict[str, dict] = {}
    for name, rec in b25003.items():
        try:
            total = float(rec.get("B25003_001E") or 0)
            owner = float(rec.get("B25003_002E") or 0)
            renter = float(rec.get("B25003_003E") or 0)
            if total > 0:
                tenure[name] = {
                    "total": total, "owner": owner, "renter": renter,
                    "owner_rate": round(owner * 100 / total, 1),
                }
        except (ValueError, TypeError):
            continue
    print(f"  有住房数据的地区: {len(tenure)}")

    # 4. 房屋结构（B25024）——独栋占比，
    print("\n[4/4] 房屋结构（独栋占比）")
    b25024 = acs_table("ACSDT5Y2023.B25024", "ACSDT5Y2023_B25024.json")
    structure: dict[str, dict] = {}
    for name, rec in b25024.items():
        try:
            total = float(rec.get("B25024_001E") or 0)
            single = float(rec.get("B25024_002E") or 0)  # 1-unit detached
            if total > 0:
                structure[name] = {
                    "total": total, "single_detached": single,
                    "single_rate": round(single * 100 / total, 1),
                }
        except (ValueError, TypeError):
            continue
    print(f"  有结构数据的地区: {len(structure)}")

    # 合并
    print("\n合并…")
    fips_by_name = {v: k for k, v in STATE_FIPS.items()}
    result = []
    for name, pop in population.items():
        fips = fips_by_name.get(name, "")
        entry = {
            "state": name,
            "fips": fips,
            "climate": CLIMATE_ZONE.get(fips, "unknown"),
            "population": pop,
            "median_household_income": income.get(name),
            "housing": tenure.get(name),
            "structure": structure.get(name),
        }
        result.append(entry)

    result.sort(key=lambda x: -(x["population"] or 0))
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n完成：{len(result)} 个州写入 {OUT}")
    complete = sum(1 for r in result if r["median_household_income"] and r["housing"] and r["structure"])
    print(f"数据完整（收入+住房+结构）: {complete} 个州")

    print("\n前 10 个州概览:")
    print(f"{'州':22} {'人口':>10} {'中位收入':>9} {'自有率':>7} {'独栋率':>7} {'气候':>7}")
    for r in result[:10]:
        h = r["housing"] or {}
        s = r["structure"] or {}
        inc = r["median_household_income"]
        print(f"{r['state'][:20]:22} {r['population']:>10,} "
              f"{('$'+format(int(inc),',')) if inc else '—':>9} "
              f"{str(h.get('owner_rate','—'))+'%':>7} "
              f"{str(s.get('single_rate','—'))+'%':>7} {r['climate']:>7}")


if __name__ == "__main__":
    main()
