import unittest

from curl_to_config import parse_category_curl, parse_curl


class CurlConfigTests(unittest.TestCase):
    def test_get_query_pagination_and_auth_headers(self):
        config = parse_curl(
            'curl "https://x.test/api/list?pageNo=2&pageSize=25" '
            '-H "Cookie: sid=abc" -H "Authorization: Bearer token"'
        )
        self.assertEqual(config["request"]["url"], "https://x.test/api/list")
        self.assertEqual(config["request"]["headers"]["Cookie"], "sid=abc")
        self.assertEqual(config["pagination"]["page_param"], "pageNo")
        self.assertEqual(config["pagination"]["page_size"], 25)
        self.assertEqual(config["pagination"]["location"], "query")

    def test_category_parameter_becomes_selector(self):
        config = parse_curl('curl "https://x.test/api/list?categoryId=1055398&page=1&size=50"')
        self.assertEqual(config["category_selector"]["param"], "categoryId")
        self.assertEqual(config["category_selector"]["default_id"], "1055398")
        self.assertEqual(config["category_selector"]["categories"][0]["id"], "1055398")

    def test_post_json_body_pagination(self):
        config = parse_curl(
            'curl "https://x.test/api/list?category=home" '
            '-H "Content-Type: application/json" '
            '--data-raw "{\\"pageNum\\":1,\\"pageSize\\":100}"'
        )
        self.assertEqual(config["request"]["params"], {"category": "home"})
        self.assertEqual(config["request"]["json_body"]["pageNum"], 1)
        self.assertEqual(config["pagination"]["page_param"], "pageNum")
        self.assertEqual(config["pagination"]["page_size"], 100)
        self.assertEqual(config["pagination"]["location"], "json_body")

    def test_sellersprite_market_request_gets_known_mapping(self):
        config = parse_curl(
            'curl "https://www.sellersprite.com/v3/api/market-summary/monthly-list" '
            '-H "Content-Type: application/json" -H "Cookie: sid=abc" '
            '--data-raw "{\\"page\\":1,\\"size\\":60,\\"nodeIdPaths\\":[\\"1055398\\"]}"'
        )
        self.assertTrue(config["requires_auth"])
        self.assertEqual(config["response"]["data_path"], "data.items")
        self.assertEqual(config["category_selector"]["param"], "nodeIdPaths")
        self.assertEqual(config["category_selector"]["mirror_param"], "nodeIdPath")
        self.assertEqual(config["fields"]["monthly_sales"], ["totalSales"])
        self.assertEqual(config["fields"]["concentration"]["multiply"], 100)
        self.assertEqual(config["fields"]["new_product_count"][0], "l6NewCount")
        self.assertEqual(config["fields"]["new_product_ratio"]["paths"][0], "l6NewRatio")

    def test_sellersprite_dynamic_fields_follow_request_body(self):
        config = parse_curl(
            'curl "https://www.sellersprite.com/v3/api/market-summary/monthly-list" '
            '-H "Content-Type: application/json" -H "Cookie: sid=abc" '
            '--data-raw "{\\"page\\":1,\\"size\\":60,\\"nodeIdPaths\\":[\\"1055398\\"],\\"newReleaseNum\\":3,\\"topn\\":5}"'
        )
        self.assertEqual(config["fields"]["new_product_count"][0], "l3NewCount")
        self.assertEqual(config["fields"]["new_product_ratio"]["paths"][0], "l3NewRatio")
        self.assertEqual(config["fields"]["concentration"]["paths"][0], "top5ProductCrn")

    def test_cmd_caret_continuations(self):
        config = parse_curl(
            'curl "https://x.test/api/list" ^\n'
            '  -H "Content-Type: application/json" ^\n'
            '  --data-raw "^{^"page^":1,^"size^":50^}"'
        )
        self.assertEqual(config["request"]["json_body"], {"page": 1, "size": 50})
        self.assertEqual(config["pagination"]["location"], "json_body")

    def test_category_tree_curl_keeps_nested_mapping(self):
        config = parse_category_curl(
            'curl "https://x.test/api/tree?locale=zh" -H "Cookie: sid=abc"'
        )
        self.assertEqual(config["category_tree"]["request"]["headers"]["Cookie"], "sid=abc")
        self.assertEqual(config["category_tree"]["request"]["params"], {"locale": "zh"})
        self.assertIn("children", config["category_tree"]["response"]["children_paths"])


if __name__ == "__main__":
    unittest.main()
