"""逐层排查商品区：数据库 → API → 页面。"""

import json
import sqlite3
import urllib.request

fail = []


def check(label, ok, detail=""):
    print(f"[{'OK' if ok else '异常'}] {label}: {detail}")
    if not ok:
        fail.append(label)


conn = sqlite3.connect("data/markets.db")
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'product%'")]
check("数据库商品表存在", set(["product_markets", "products", "product_stats", "product_quadrant_stats", "product_margin_stats"]).issubset(set(tables)), f"现有: {tables}")
pm = conn.execute("SELECT market_id, market_name, product_count FROM product_markets").fetchall()
check("product_markets 行数", len(pm) == 4, str([(r[0][-12:], r[2], r[1][:20]) for r in pm]))
pc = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
check("products 行数", pc == 6934, f"{pc}")
qs = conn.execute("SELECT COUNT(*) FROM product_quadrant_stats").fetchone()[0]
check("象限统计行数", qs > 0, f"{qs}")
conn.close()

d = json.loads(urllib.request.urlopen("http://127.0.0.1:8501/api/products/overview", timeout=10).read())
check("API overview 返回市场数", len(d.get("items", [])) == 4, f"{len(d.get('items', []))}")

mid = "1055398:13679381:3256921011"
import urllib.parse
s = json.loads(urllib.request.urlopen("http://127.0.0.1:8501/api/products/stats?market_id=" + urllib.parse.quote(mid), timeout=10).read())
check("API stats 返回指标数", len(s.get("stats", [])) > 0, f"{len(s.get('stats', []))}")
check("API stats 象限数", len(s.get("quadrants", [])) > 0, f"{len(s.get('quadrants', []))}")
check("API stats 利润结构", len(s.get("margins", [])) > 0, f"{len(s.get('margins', []))}")

html = urllib.request.urlopen("http://127.0.0.1:8501/", timeout=10).read().decode("utf-8")
check("页面含 renderProducts", "renderProducts" in html)
check("页面含 #products 容器", 'id="products"' in html)
check("页面含象限区块", "product-quadrant-block" in html)

print()
print("异常项:", fail if fail else "无 —— 数据库/API/页面模板三层全部正常")
