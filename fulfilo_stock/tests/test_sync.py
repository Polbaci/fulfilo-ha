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


if __name__ == "__main__":
    unittest.main()
