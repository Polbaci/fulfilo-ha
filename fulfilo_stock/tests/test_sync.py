import unittest
from types import SimpleNamespace

from app.fulfilo import FulfiloError, normalize_product, parse_page
from app.store import Store
from app.sync import SyncService
from app.views import build_view, totals


class FakeClient:
    token = "x"

    def __init__(self):
        self.orders = [{"id": "o1"}, {"id": "o2"}]
        self.items = [{"sku": "A", "name": "Alfa", "stock": 10, "reserved": 2, "stock_alert": 5}]
        self.fail_products = False
        self.product_calls = 0

    def latest_orders(self):
        return list(self.orders)

    def products(self):
        self.product_calls += 1
        if self.fail_products:
            raise FulfiloError("down")
        return list(self.items)


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def make():
    client, clock = FakeClient(), Clock()
    settings = SimpleNamespace(full_refresh_hours=24, order_poll_seconds=120)
    svc = SyncService(client, Store(":memory:"), settings, clock=clock)
    return svc, client, clock


class SyncRules(unittest.TestCase):
    def test_startup_refreshes_and_baselines_orders(self):
        svc, client, _ = make()
        self.assertEqual(svc.tick(), "startup")
        self.assertEqual(client.product_calls, 1)
        self.assertEqual(svc.store.seen_order_ids(), {"o1", "o2"})

    def test_no_new_orders_no_refresh(self):
        svc, client, clock = make()
        svc.tick()
        clock.now += 600
        self.assertIsNone(svc.tick())
        self.assertEqual(client.product_calls, 1)

    def test_new_order_triggers_refresh_once(self):
        svc, client, clock = make()
        svc.tick()
        client.orders.insert(0, {"id": "o3"})
        clock.now += 120
        self.assertEqual(svc.tick(), "new_order")
        clock.now += 120
        self.assertIsNone(svc.tick())
        self.assertEqual(client.product_calls, 2)

    def test_daily_refresh_without_orders(self):
        svc, client, clock = make()
        svc.tick()
        clock.now += 23 * 3600
        self.assertIsNone(svc.tick())
        clock.now += 2 * 3600
        self.assertEqual(svc.tick(), "daily")

    def test_failed_refresh_keeps_order_unseen_and_retries(self):
        svc, client, clock = make()
        svc.tick()
        client.orders.insert(0, {"id": "o3"})
        client.fail_products = True
        clock.now += 120
        self.assertIsNone(svc.tick())
        self.assertIn("down", svc.status()["last_error"])
        client.fail_products = False
        clock.now += 120
        self.assertEqual(svc.tick(), "new_order")
        self.assertIsNone(svc.status()["last_error"])

    def test_empty_product_list_keeps_old_data(self):
        svc, client, clock = make()
        svc.tick()
        client.items = []
        client.orders.insert(0, {"id": "o9"})
        clock.now += 120
        self.assertIsNone(svc.tick())
        self.assertEqual(len(svc.store.get_products()), 1)

    def test_manual_refresh(self):
        svc, client, clock = make()
        svc.tick()
        clock.now += 60
        self.assertEqual(svc.tick(manual=True), "manual")


class Parsing(unittest.TestCase):
    def test_parse_page_laravel_links(self):
        items, nxt = parse_page({"data": [{"id": 1}], "links": {"next": "http://x?page=2"}}, 1)
        self.assertEqual((len(items), nxt), (1, True))
        _, nxt = parse_page({"data": [{"id": 1}], "links": {"next": None}}, 2)
        self.assertFalse(nxt)

    def test_parse_page_meta_and_list(self):
        _, nxt = parse_page({"data": [1], "meta": {"last_page": 3}}, 2)
        self.assertTrue(nxt)
        _, nxt = parse_page({"data": [1], "meta": {"last_page": 3}}, 3)
        self.assertFalse(nxt)
        self.assertEqual(parse_page([{"a": 1}], 1), ([{"a": 1}], False))

    def test_normalize_product_handles_strings_and_nulls(self):
        p = normalize_product({"sku": "B", "stock": "7", "reserved": None, "shop": {"id": "s1"}})
        self.assertEqual((p["stock"], p["reserved"], p["shop_id"]), (7, 0, "s1"))


class Views(unittest.TestCase):
    def test_available_low_and_out(self):
        prods = [
            {"sku": "A", "name": "a", "stock": 10, "reserved": 6, "stock_alert": 5},
            {"sku": "B", "name": "b", "stock": 3, "reserved": 3, "stock_alert": 5},
            {"sku": "C", "name": "c", "stock": 50, "reserved": 0, "stock_alert": 5},
        ]
        view = {p["sku"]: p for p in build_view(prods)}
        self.assertTrue(view["A"]["low_stock"])
        self.assertTrue(view["B"]["out_of_stock"])
        self.assertFalse(view["B"]["low_stock"])
        self.assertFalse(view["C"]["low_stock"])
        t = totals(list(view.values()))
        self.assertEqual((t["low_stock"], t["out_of_stock"], t["total_available"]), (1, 1, 54))
        raw = {p["sku"]: p for p in build_view(prods, subtract_reserved=False)}
        self.assertEqual(raw["A"]["available"], 10)

    def test_exclude_skus_is_case_insensitive_and_removes_from_totals(self):
        prods = [
            {"sku": "PACK-BOX", "name": "Cutie", "stock": 1500, "reserved": 0, "stock_alert": 20},
            {"sku": "A", "name": "a", "stock": 5, "reserved": 0, "stock_alert": 20},
        ]
        view = build_view(prods, exclude_skus=[" pack-box "])
        self.assertEqual([p["sku"] for p in view], ["A"])
        t = totals(view, hidden=len(prods) - len(view))
        self.assertEqual((t["total_available"], t["hidden"], t["low_stock"]), (5, 1, 1))

    def test_hide_out_of_stock(self):
        prods = [
            {"sku": "A", "name": "a", "stock": 0, "reserved": 0, "stock_alert": 20},
            {"sku": "B", "name": "b", "stock": 3, "reserved": 3, "stock_alert": 20},
            {"sku": "C", "name": "c", "stock": 2, "reserved": 0, "stock_alert": 20},
        ]
        self.assertEqual(len(build_view(prods)), 3)
        shown = build_view(prods, hide_out_of_stock=True)
        self.assertEqual([p["sku"] for p in shown], ["C"])
        # fara scadere de rezervat, B (3 din 3) ramane vizibil
        shown = build_view(prods, subtract_reserved=False, hide_out_of_stock=True)
        self.assertEqual([p["sku"] for p in shown], ["B", "C"])

    def test_excluded_and_hidden_combine(self):
        prods = [
            {"sku": "X", "name": "x", "stock": 9, "reserved": 0, "stock_alert": 0},
            {"sku": "Y", "name": "y", "stock": 0, "reserved": 0, "stock_alert": 0},
            {"sku": "Z", "name": "z", "stock": 4, "reserved": 0, "stock_alert": 0},
        ]
        view = build_view(prods, exclude_skus=["X"], hide_out_of_stock=True)
        self.assertEqual([p["sku"] for p in view], ["Z"])


class SettingsParsing(unittest.TestCase):
    def test_exclude_skus_from_options_list_and_string(self):
        import json, os, tempfile
        from app.config import load_settings

        for raw, expected in (
            (["PACK-BOX", " CUT-CURIER-S ", ""], ["PACK-BOX", "CUT-CURIER-S"]),
            ("A1, B2 ,", ["A1", "B2"]),
            (None, []),
        ):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump({"exclude_skus": raw, "hide_out_of_stock": True}, fh)
            os.environ["OPTIONS_PATH"] = fh.name
            try:
                s = load_settings()
            finally:
                os.environ.pop("OPTIONS_PATH", None)
                os.unlink(fh.name)
            self.assertEqual(s.exclude_skus, expected)
            self.assertTrue(s.hide_out_of_stock)


if __name__ == "__main__":
    unittest.main()
