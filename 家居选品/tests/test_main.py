import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import (
    authentication_configured,
    api_payload,
    category_options,
    classify_markets,
    fetch_recursive_category_tree,
    flatten_category_nodes,
    flatten_response,
    normalize_category_nodes,
    percentile,
    process,
    rank_percent,
    select_category,
    sync_categories,
)


class AnalyticsTests(unittest.TestCase):
    def test_percentile_uses_linear_interpolation(self):
        values = [1, 2, 3, 4]
        self.assertEqual(percentile(values, 25), 1.75)
        self.assertEqual(percentile(values, 50), 2.5)
        self.assertEqual(percentile(values, 75), 3.25)

    def test_rank_percent_boundaries(self):
        self.assertEqual(rank_percent([10, 20, 30], 10), 0)
        self.assertEqual(rank_percent([10, 20, 30], 20), 50)
        self.assertEqual(rank_percent([10, 20, 30], 30), 100)

    def test_nested_response_path(self):
        payload = {"data": {"records": [{"name": "Pillow"}]}}
        self.assertEqual(flatten_response(payload, "data.records"), [{"name": "Pillow"}])

    def test_quadrant_classification_and_critic_weights(self):
        benchmark = {"p0": 0, "p25": 25, "p50": 50, "p75": 75, "p100": 100, "mean": 50, "count": 5}
        metrics = ("monthly_sales", "avg_review_count", "concentration", "brand_concentration", "product_count", "return_rate", "new_product_ratio", "avg_price")
        benchmarks = {metric: dict(benchmark) for metric in metrics}
        rows = [
            {"market_name": "Red", "monthly_sales": 500, "avg_review_count": 500, "concentration": 90, "brand_concentration": 90, "product_count": 500, "return_rate": 80},
            {"market_name": "Blue", "monthly_sales": 400, "avg_review_count": 20, "concentration": 20, "brand_concentration": 20, "product_count": 100, "return_rate": 10},
            {"market_name": "Dead", "monthly_sales": 50, "avg_review_count": 500, "concentration": 90, "brand_concentration": 90, "product_count": 500, "return_rate": 10},
            {"market_name": "Niche", "monthly_sales": 50, "avg_review_count": 20, "concentration": 20, "brand_concentration": 20, "product_count": 100, "return_rate": 10},
            {"market_name": "Mid", "monthly_sales": 300, "avg_review_count": 500, "concentration": 90, "brand_concentration": 90, "product_count": 500, "return_rate": 10},
        ]
        decisions, summary, critic = classify_markets(rows, benchmarks)
        self.assertEqual([d["region"] for d in decisions], ["red_ocean", "blue_ocean", "dead_sea", "niche", "red_ocean"])
        self.assertTrue(decisions[0]["vetoed"])
        self.assertEqual(summary["unclassified_count"], 0)
        self.assertEqual(summary["classified_count"], 5)
        self.assertAlmostEqual(sum(critic["weights"].values()), 1.0, places=6)
        self.assertEqual(len(critic["indicators"]), 4)
        self.assertEqual(decisions[0]["x"], 100.0)
        self.assertLess(decisions[1]["y"], 50)
        self.assertGreaterEqual(decisions[2]["y"], 50)

    def test_category_selection_injects_only_configured_id(self):
        config = {
            "request": {"params": {}},
            "category_selector": {"param": "categoryId", "location": "query", "categories": [{"id": "1055398", "name": "Home"}]},
        }
        updated, selected = select_category(config, "1055398")
        self.assertEqual(updated["request"]["params"]["categoryId"], "1055398")
        self.assertEqual(selected["name"], "Home")
        with self.assertRaises(ValueError):
            select_category(config, "not-allowed")

    def test_sellersprite_category_selection_injects_array_and_scalar(self):
        config = {
            "request": {"json_body": {"nodeIdPaths": [], "nodeIdPath": ""}},
            "category_selector": {
                "param": "nodeIdPaths",
                "mirror_param": "nodeIdPath",
                "as_array": True,
                "location": "json_body",
                "categories": [{"id": "1055398:1063236", "name": "Bath"}],
            },
        }
        updated, _ = select_category(config, "1055398:1063236")
        self.assertEqual(updated["request"]["json_body"]["nodeIdPaths"], ["1055398:1063236"])
        self.assertEqual(updated["request"]["json_body"]["nodeIdPath"], "1055398:1063236")

    def test_required_auth_needs_real_credential_header(self):
        config = {"requires_auth": True, "request": {"headers": {"Cookie": ""}}}
        self.assertFalse(authentication_configured(config))
        config["request"]["headers"]["Cookie"] = "sid=local-session"
        self.assertTrue(authentication_configured(config))
        config["request"]["headers"] = {"X-Seller-Token": "local-token"}
        self.assertTrue(authentication_configured(config))

    def test_nested_category_tree_is_normalized_and_flattened(self):
        payload = {"data": [{"nodeId": 1, "title": "Home", "childList": [{"nodeId": 2, "title": "Bedding"}]}]}
        nodes = normalize_category_nodes(payload, {"data_path": "data"})
        self.assertEqual(nodes[0]["children"][0]["id"], "2")
        self.assertEqual(flatten_category_nodes(nodes), [
            {"id": "1", "name": "Home", "path": "Home", "depth": 0},
            {"id": "2", "name": "Bedding", "path": "Home / Bedding", "depth": 1},
        ])

    def test_synced_child_category_can_be_selected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path, cache_path = root / "config.json", root / "categories.json"
            config = {
                "request": {"params": {}},
                "category_tree": {"request": {"url": "https://x.test/tree"}, "response": {"data_path": "data"}},
                "category_selector": {"param": "nodeId", "location": "query"},
            }
            config_path.write_text(json.dumps(config), encoding="utf-8")
            payload = {"data": [{"id": "root", "name": "Home", "children": [{"id": "child", "name": "Bedding"}]}]}
            with patch("main.request_json", return_value=payload):
                result = sync_categories(str(config_path), str(cache_path))
            self.assertEqual(len(result["items"]), 2)
            options = category_options(config, str(cache_path))
            updated, selected = select_category(config, "child", options)
            self.assertEqual(updated["request"]["params"]["nodeId"], "child")
            self.assertEqual(selected["path"], "Home / Bedding")

    def test_recursive_category_endpoint_builds_tree_with_metadata(self):
        root = {
            "parent": {"id": "1", "nodeLabel": "Home", "nodeLabelLocale": "家居", "products": 100},
            "items": [{"id": "1:2", "nodeLabel": "Bath", "nodeLabelLocale": "卫浴", "products": 40, "children": 1}],
        }
        child = {
            "parent": {"id": "1:2", "nodeLabel": "Bath"},
            "items": [{"id": "1:2:3", "nodeLabel": "Towels", "nodeLabelLocale": "毛巾", "products": 20, "children": 0}],
        }
        config = {
            "request": {"url": "https://x.test/nodes", "params": {}},
            "recursive": {"root_id": "1", "min_seconds": 0, "max_seconds": 0},
        }
        with patch("main.request_json", side_effect=[root, child]) as request:
            nodes = fetch_recursive_category_tree(config)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(nodes[0]["children"][0]["children"][0]["name"], "Towels")
        self.assertEqual(nodes[0]["children"][0]["locale_name"], "卫浴")
        self.assertEqual(nodes[0]["children"][0]["products"], 40)


class PipelineTests(unittest.TestCase):
    def test_process_preserves_same_named_markets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db = root / "input.csv", root / "market.db"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=["market_name", "monthly_sales"])
                writer.writeheader()
                writer.writerows([
                    {"market_name": "Panels", "monthly_sales": 200},
                    {"market_name": "Panels", "monthly_sales": 200},
                ])
            process(str(source), str(db))
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM markets").fetchone()[0], 2)
                stats = json.loads(conn.execute(
                    "SELECT stats_json FROM benchmarks WHERE metric = 'monthly_sales'"
                ).fetchone()[0])
                self.assertEqual(stats["count"], 2)
                self.assertEqual(stats["mean"], 200)
            finally:
                conn.close()

    def test_process_backfills_distinct_paths_for_same_leaf_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db, categories = root / "input.csv", root / "market.db", root / "categories.json"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=["market_name", "product_count", "monthly_sales"])
                writer.writeheader()
                writer.writerows([
                    {"market_name": "Accessories", "product_count": 100, "monthly_sales": 100},
                    {"market_name": "Accessories", "product_count": 1000, "monthly_sales": 100},
                ])
            categories.write_text(json.dumps({"items": [
                {"id": "1:2", "name": "Accessories", "path": "Home / Bath / Accessories", "locale_path": "家居 / 卫浴 / 配件", "products": 110},
                {"id": "1:3", "name": "Accessories", "path": "Home / Kitchen / Accessories", "locale_path": "家居 / 厨房 / 配件", "products": 900},
            ]}, ensure_ascii=False), encoding="utf-8")
            process(str(source), str(db), categories_file=str(categories))
            conn = sqlite3.connect(db)
            try:
                items = conn.execute("SELECT market_id, market_path FROM markets ORDER BY market_id").fetchall()
                self.assertEqual(items, [
                    ("1:2", "Home / Bath / Accessories"),
                    ("1:3", "Home / Kitchen / Accessories"),
                ])
            finally:
                conn.close()

    def test_process_excludes_markets_with_out_of_range_percent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db = root / "input.csv", root / "market.db"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=["market_name", "concentration", "return_rate"])
                writer.writeheader()
                writer.writerows([
                    {"market_name": "A", "concentration": 333.33, "return_rate": 923.38},
                    {"market_name": "B", "concentration": 42.95, "return_rate": 4.77},
                ])
            process(str(source), str(db))
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM markets").fetchone()[0], 1)
                stats = json.loads(conn.execute(
                    "SELECT stats_json FROM benchmarks WHERE metric = 'concentration'"
                ).fetchone()[0])
                self.assertEqual(stats["count"], 1)
                self.assertEqual(stats["p100"], 42.95)
            finally:
                conn.close()

    def test_process_creates_queryable_tables_and_api(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db = root / "input.csv", root / "market.db"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=["market_name", "monthly_sales", "avg_review_count"])
                writer.writeheader()
                writer.writerows([
                    {"market_name": "A", "monthly_sales": 100, "avg_review_count": 10},
                    {"market_name": "B", "monthly_sales": 200, "avg_review_count": 20},
                    {"market_name": "C", "monthly_sales": 300, "avg_review_count": 30},
                    {"market_name": "D", "monthly_sales": 400, "avg_review_count": 40},
                ])
            process(str(source), str(db))
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM market_benchmark").fetchone()[0], 12)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM market_percentiles").fetchone()[0], 36)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM market_classifications").fetchone()[0], 3)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM screened_markets").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM classification_summary").fetchone()[0], 1)
            finally:
                conn.close()
            status, result = api_payload(str(db), "/api/markets", {"search": ["b"]})
            self.assertEqual(status, 200)
            self.assertIn("B", [item["market_name"] for item in result["items"]])
            self.assertEqual(result["total"], len(result["items"]))
            target = next(item for item in result["items"] if item["market_name"] == "B")
            status, market = api_payload(str(db), f"/api/market/{target['id']}", {})
            self.assertEqual(status, 200)
            self.assertIsNotNone(market["decision"])
            self.assertIn("region", market["decision"])
            self.assertNotIn("distance", market["decision"])
            status, analysis = api_payload(str(db), "/api/analysis", {})
            self.assertEqual(status, 200)
            self.assertEqual(analysis["summary"]["market_count"], 3)
            self.assertEqual(analysis["summary"]["screened_out"], 1)
            self.assertNotIn("mahalanobis", analysis)
            status, benchmark = api_payload(str(db), "/api/benchmarks", {})
            self.assertEqual(status, 200)
            monthly = next(item for item in benchmark["items"] if item["metric"] == "monthly_sales")
            self.assertEqual(monthly["stats"]["mean"], 300)


    def test_process_partitions_markets_by_root_category(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db = root / "input.csv", root / "market.db"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "category_id", "category_name", "market_id", "market_path",
                    "market_name", "monthly_sales", "concentration", "brand_concentration",
                ])
                writer.writeheader()
                rows = []
                # 家居 8 个细分市场（销量 100-800），集中度全部相同以免触发集中度筛选
                for i in range(8):
                    rows.append({
                        "category_id": "1055398", "category_name": "Home & Kitchen",
                        "market_id": f"1055398:{i}", "market_path": f"Home & Kitchen / Sub {i}",
                        "market_name": f"Home {i}", "monthly_sales": (i + 1) * 100,
                        "concentration": 30, "brand_concentration": 40,
                    })
                # 电子 8 个细分市场，销量整体高两个数量级
                for i in range(8):
                    rows.append({
                        "category_id": "172282", "category_name": "Electronics",
                        "market_id": f"172282:{i}", "market_path": f"Electronics / Sub {i}",
                        "market_name": f"Elec {i}", "monthly_sales": (i + 1) * 10000,
                        "concentration": 30, "brand_concentration": 40,
                    })
                # 大类目根节点（路径只有一段）是汇总值，不应参与分区
                rows.append({
                    "category_id": "1055398", "category_name": "Home & Kitchen",
                    "market_id": "1055398", "market_path": "Home & Kitchen",
                    "market_name": "Home & Kitchen", "monthly_sales": 999999,
                    "concentration": 99, "brand_concentration": 99,
                })
                writer.writerows(rows)
            process(str(source), str(db))
            conn = sqlite3.connect(db)
            try:
                areas = dict(conn.execute("SELECT area_key, market_count FROM market_areas").fetchall())
                self.assertEqual(areas, {"1055398": 6, "172282": 6})
                home = json.loads(conn.execute(
                    "SELECT payload_json FROM market_areas WHERE area_key = '1055398'"
                ).fetchone()[0])
                elec = json.loads(conn.execute(
                    "SELECT payload_json FROM market_areas WHERE area_key = '172282'"
                ).fetchone()[0])
                # 每个区先用本区分布筛掉低于 P25 的（100、200 被筛掉），再对剩下的 6 个算 P50。
                # 两区 P50 各自落在本区量级上，说明标尺是分区独立的。
                self.assertEqual(home["benchmarks"]["monthly_sales"]["stats"]["p50"], 550)
                self.assertEqual(elec["benchmarks"]["monthly_sales"]["stats"]["p50"], 55000)
                # 根节点被单独记在汇总里，没有进入 markets 表
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM markets WHERE market_id = '1055398'").fetchone()[0], 0
                )
            finally:
                conn.close()
            status, analysis = api_payload(str(db), "/api/analysis", {"area": ["172282"]})
            self.assertEqual(status, 200)
            self.assertEqual(analysis["summary"]["area_name"], "Electronics")
            self.assertEqual(analysis["benchmarks"]["monthly_sales"]["stats"]["p50"], 55000)
            status, areas_payload = api_payload(str(db), "/api/areas", {})
            self.assertEqual(status, 200)
            self.assertEqual({item["key"] for item in areas_payload["items"]}, {"1055398", "172282"})

    def test_market_zone_api_returns_area_and_region(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, db = root / "input.csv", root / "market.db"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "category_id", "category_name", "market_id", "market_path",
                    "market_name", "monthly_sales", "concentration", "brand_concentration",
                ])
                writer.writeheader()
                rows = []
                for i in range(8):
                    rows.append({
                        "category_id": "1055398", "category_name": "Home & Kitchen",
                        "market_id": f"1055398:{i}", "market_path": f"Home & Kitchen / Sub {i}",
                        "market_name": f"Sub {i}", "monthly_sales": (i + 1) * 100,
                        "concentration": 30, "brand_concentration": 40,
                    })
                writer.writerows(rows)
            process(str(source), str(db))
            status, result = api_payload(str(db), "/api/market_zone", {"name": ["Sub 3"]})
            self.assertEqual(status, 200)
            self.assertEqual(result["match_type"], "exact")
            self.assertEqual(result["total"], 1)
            item = result["items"][0]
            self.assertEqual(item["market_name"], "Sub 3")
            self.assertEqual(item["area_name"], "Home & Kitchen")
            self.assertIn(item["region"], {"blue_ocean", "niche", "red_ocean", "dead_sea"})
            self.assertIn(item["area_key"], result["area_context"])
            # 模糊匹配：名称片段命中多个
            status, fuzzy = api_payload(str(db), "/api/market_zone", {"name": ["Sub"], "limit": ["5"]})
            self.assertEqual(status, 200)
            self.assertEqual(fuzzy["match_type"], "fuzzy")
            self.assertEqual(fuzzy["total"], 5)
            # 缺参数
            status, err = api_payload(str(db), "/api/market_zone", {})
            self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
