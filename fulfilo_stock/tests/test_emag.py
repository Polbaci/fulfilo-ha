import base64
import io
import json
import unittest
import urllib.error
from types import SimpleNamespace

from app.emag_client import BATCH_SIZE, EmagClient, EmagError, EmagRateLimited
from app.sinks.emag import EmagSink
from app.store import Store
from app.sync import SyncService


def settings(**kw):
    base = dict(
        emag_enabled=True, emag_dry_run=False, emag_username="u", emag_password="p",
        emag_warehouse_id=1, emag_stock_buffer=0, emag_sku_overrides={},
        emag_zero_guard=2, subtract_reserved=True, exclude_skus=[], full_refresh_hours=24, order_poll_seconds=120,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def product(sku, stock, reserved=0, name=None):
    return {"sku": sku, "name": name or sku, "stock": stock, "reserved": reserved, "stock_alert": 0}


class FakeEmag:
    def __init__(self, offers):
        self.offers = offers
        self.saved = []  # fiecare element = o cerere (lista de oferte)
        self.fail_ids = set()
        self.rate_limit = False
        self.read_error = None

    def read_offers(self):
        if self.read_error:
            raise self.read_error
        return list(self.offers)

    def save_stock(self, items):
        if self.rate_limit:
            raise EmagRateLimited("429")
        if any(i["id"] in self.fail_ids for i in items):
            raise EmagError("oferta invalida")
        self.saved.append(items)


def offer(oid, part_number, stock=None, status=1):
    o = {"id": oid, "part_number": part_number, "status": status}
    if stock is not None:
        o["stock"] = [{"warehouse_id": 1, "value": stock}]
    return o


def make(offers, **kw):
    st = Store(":memory:")
    client = FakeEmag(offers)
    sink = EmagSink(settings(**kw), st, client=client, clock=lambda: 1000.0)
    return sink, client, st


class Matching(unittest.TestCase):
    def test_matches_by_part_number_case_insensitive_and_ignores_unmatched(self):
        sink, client, _ = make([offer(11, "mi-af-400-stc", stock=0)])
        sink.push([product("MI-AF-400-STC", 13), product("NU-E-IN-EMAG", 5)])
        self.assertEqual(client.saved, [[{"id": 11, "stock": [{"warehouse_id": 1, "value": 13}]}]])
        st = sink.status()
        self.assertEqual((st["matched"], st["unmatched"], st["pushed"]), (1, ["NU-E-IN-EMAG"], 1))

    def test_override_by_id(self):
        sink, client, _ = make([offer(77, "ALTCEVA", stock=1)], emag_sku_overrides={"a1": 77})
        sink.push([product("A1", 4)])
        self.assertEqual(client.saved[0][0]["id"], 77)

    def test_end_of_life_offers_are_skipped(self):
        sink, client, _ = make([offer(5, "A", stock=1, status=2)])
        sink.push([product("A", 9)])
        self.assertEqual(client.saved, [])
        self.assertEqual(sink.status()["ended"], ["A"])

    def test_excluded_skus_are_not_sent_but_out_of_stock_is_sent_as_zero(self):
        sink, client, _ = make([offer(1, "PACK-BOX", stock=5), offer(2, "B", stock=3)], exclude_skus=["PACK-BOX"])
        sink.push([product("PACK-BOX", 1500), product("B", 0)])
        self.assertEqual(client.saved, [[{"id": 2, "stock": [{"warehouse_id": 1, "value": 0}]}]])


class Diagnostics(unittest.TestCase):
    def test_lists_emag_offers_that_no_fulfilo_sku_claimed(self):
        offers = [offer(1, "A", stock=0), {"id": 2, "part_number": "COD-EMAG-X", "name": "Miere afine", "status": 1}]
        sink, _, _ = make(offers, emag_dry_run=True)
        sink.push([product("A", 3), product("FARA-PERECHE", 2)])
        st = sink.status()
        self.assertEqual(st["unmatched_offers"], [{"id": 2, "part_number": "COD-EMAG-X", "name": "Miere afine"}])
        self.assertEqual(st["unmatched"], ["FARA-PERECHE"])

    def test_first_check_after_restart_runs_even_with_fresh_stock(self):
        class FakeFulfilo:
            token = "x"

            def latest_orders(self):
                return [{"id": "o1"}]

            def products(self):
                raise AssertionError("nu trebuie sa ceara Fulfilo din nou")

        st = Store(":memory:")
        st.replace_products([{"sku": "A", "name": "A", "stock": 4, "reserved": 0, "quarantine": 0, "stock_alert": 0}])
        st.set_meta("last_stock_sync", 999_999.0)
        st.set_meta("orders_baselined", "1")
        st.add_seen_orders(["o1"])
        emag = FakeEmag([offer(1, "A", stock=0)])
        sink = EmagSink(settings(emag_dry_run=True), st, client=emag, clock=lambda: 1_000_000.0)
        svc = SyncService(FakeFulfilo(), st, settings(), sinks=[sink], clock=lambda: 1_000_000.0)
        self.assertIsNone(svc.tick())
        self.assertEqual(len(sink.status()["changes"]), 1)


class Quantities(unittest.TestCase):
    def test_subtracts_reserved_and_buffer_and_clamps(self):
        sink, client, _ = make([offer(1, "A", stock=0), offer(2, "B", stock=0), offer(3, "C", stock=0)], emag_stock_buffer=2)
        sink.push([product("A", 10, reserved=3), product("B", 1), product("C", 999999)])
        got = {i["id"]: i["stock"][0]["value"] for i in client.saved[0]}
        self.assertEqual(got, {1: 5, 3: 65535})  # B: 1-2 -> 0, egal cu stocul din eMAG, deci nu se trimite

    def test_warehouse_id_is_used(self):
        sink, client, _ = make([offer(1, "A", stock=0)], emag_warehouse_id=3)
        sink.push([product("A", 4)])
        self.assertEqual(client.saved[0][0]["stock"][0]["warehouse_id"], 3)


class ChangeDetection(unittest.TestCase):
    def test_only_changes_are_sent_and_emag_side_drift_is_not_overwritten(self):
        sink, client, _ = make([offer(1, "A", stock=10)])
        sink.push([product("A", 10)])
        self.assertEqual(client.saved, [])  # deja egal
        sink.push([product("A", 7)])
        self.assertEqual(len(client.saved), 1)
        # eMAG a scazut stocul la 6 dupa o comanda; Fulfilo inca zice 7 -> nu suprascriem
        client.offers = [offer(1, "A", stock=6)]
        sink.push([product("A", 7)])
        self.assertEqual(len(client.saved), 1)
        sink.push([product("A", 5)])
        self.assertEqual(len(client.saved), 2)

    def test_unknown_emag_stock_is_pushed_once(self):
        sink, client, _ = make([offer(1, "A")])  # raspunsul nu contine stocul
        sink.push([product("A", 4)])
        sink.push([product("A", 4)])
        self.assertEqual(len(client.saved), 1)

    def test_reset_cache_reconciles_with_emag(self):
        sink, client, _ = make([offer(1, "A", stock=4)])
        sink.push([product("A", 4)])
        client.offers = [offer(1, "A", stock=1)]
        sink.push([product("A", 4)])
        self.assertEqual(client.saved, [])
        sink.reset_cache()
        sink.push([product("A", 4)])
        self.assertEqual(client.saved[0][0]["stock"][0]["value"], 4)


class ZeroGuard(unittest.TestCase):
    def _many(self):
        offers = [offer(i, f"S{i}", stock=5) for i in range(1, 5)]
        sink, client, st = make(offers)
        return sink, client, st

    def test_mass_zero_is_blocked_but_other_changes_go_through(self):
        sink, client, st = self._many()
        sink.push([product("S1", 0), product("S2", 0), product("S3", 0), product("S4", 9)])
        state = sink.status()
        self.assertEqual(sorted(c["sku"] for c in state["blocked_zero"]), ["S1", "S2", "S3"])
        sent = [i["id"] for req in client.saved for i in req]
        self.assertEqual(sent, [4])

    def test_sku_status(self):
        sink, client, _ = make([offer(1, "A", stock=5), offer(2, "B", stock=5)])
        sink.push([product("A", 5), product("B", 7), product("C", 1)])
        self.assertEqual(sink.status()["sku_status"], {"A": "synced", "B": "synced", "C": "unmatched"})

    def test_sku_status_dry_run_is_pending(self):
        sink, client, _ = make([offer(1, "A", stock=5)], emag_dry_run=True)
        sink.push([product("A", 7)])
        self.assertEqual(sink.status()["sku_status"], {"A": "pending"})

    def test_few_zeros_are_allowed(self):
        sink, client, _ = self._many()
        sink.push([product("S1", 0), product("S2", 0), product("S3", 5), product("S4", 5)])
        self.assertEqual(sink.status()["blocked_zero"], [])
        self.assertEqual(sorted(i["id"] for req in client.saved for i in req), [1, 2])

    def test_force_sends_zeros_once(self):
        sink, client, _ = self._many()
        prods = [product("S1", 0), product("S2", 0), product("S3", 0), product("S4", 5)]
        sink.push(prods)
        sink.allow_zero_once()
        sink.reset_cache()
        sink.push(prods)
        self.assertEqual(sink.status()["blocked_zero"], [])
        self.assertEqual(sorted(i["id"] for req in client.saved for i in req), [1, 2, 3])
        sink.reset_cache()
        sink.push([product("S1", 5), product("S2", 5), product("S3", 5), product("S4", 0)])
        sink.reset_cache()
        sink.push(prods)  # fara force: iar blocat
        self.assertEqual(len(sink.status()["blocked_zero"]), 3)


class DryRunAndFailures(unittest.TestCase):
    def test_dry_run_writes_nothing_and_keeps_plan(self):
        sink, client, _ = make([offer(1, "A", stock=0)], emag_dry_run=True)
        sink.push([product("A", 4)])
        self.assertEqual(client.saved, [])
        st = sink.status()
        self.assertEqual((st["pushed"], len(st["changes"]), st["dry_run"]), (0, 1, True))
        client.offers = [offer(1, "A", stock=0)]
        sink.settings.emag_dry_run = False
        sink.push([product("A", 4)])
        self.assertEqual(len(client.saved), 1)  # simularea nu a retinut nimic ca "trimis"

    def test_batches_of_50(self):
        n = BATCH_SIZE + 5
        sink, client, _ = make([offer(i, f"S{i}", stock=0) for i in range(1, n + 1)])
        sink.push([product(f"S{i}", 3) for i in range(1, n + 1)])
        self.assertEqual([len(b) for b in client.saved], [BATCH_SIZE, 5])

    def test_one_bad_offer_does_not_block_the_rest_of_the_batch(self):
        sink, client, _ = make([offer(1, "A", stock=0), offer(2, "B", stock=0), offer(3, "C", stock=0)])
        client.fail_ids = {2}
        sink.push([product("A", 1), product("B", 1), product("C", 1)])
        sent = sorted(i["id"] for batch in client.saved for i in batch)
        self.assertEqual(sent, [1, 3])
        st = sink.status()
        self.assertEqual((st["pushed"], st["failed"]), (2, ["B"]))
        self.assertIn("B:", st["error"])
        self.assertTrue(sink.needs_retry(1000.0 + 601))

    def test_rate_limit_keeps_changes_for_retry(self):
        sink, client, _ = make([offer(1, "A", stock=0)])
        client.rate_limit = True
        sink.push([product("A", 4)])
        self.assertIn("429", sink.status()["error"])
        client.rate_limit = False
        sink.push([product("A", 4)])
        self.assertEqual(len(client.saved), 1)

    def test_read_failure_is_recorded_and_retried(self):
        sink, client, _ = make([])
        client.read_error = EmagError("cade eMAG")
        sink.push([product("A", 4)])
        self.assertEqual(sink.status()["error"], "cade eMAG")
        self.assertFalse(sink.needs_retry(1000.0 + 10))
        self.assertTrue(sink.needs_retry(1000.0 + 601))

    def test_disabled_without_credentials(self):
        sink, _, _ = make([], emag_password="")
        self.assertFalse(sink.enabled)


class Wiring(unittest.TestCase):
    def test_sync_service_pushes_after_refresh_and_retries_failed_sink(self):
        class FakeFulfilo:
            token = "x"

            def latest_orders(self):
                return [{"id": "o1"}]

            def products(self):
                return [{"sku": "A", "name": "A", "stock": 4, "reserved": 0, "quarantine": 0, "stock_alert": 0}]

        clock = {"t": 1_000_000.0}
        st = Store(":memory:")
        emag = FakeEmag([offer(1, "A", stock=0)])
        emag.rate_limit = True
        sink = EmagSink(settings(), st, client=emag, clock=lambda: clock["t"])
        svc = SyncService(FakeFulfilo(), st, settings(), sinks=[sink], clock=lambda: clock["t"])
        self.assertEqual(svc.tick(), "startup")
        self.assertEqual(emag.saved, [])
        clock["t"] += 700
        emag.rate_limit = False
        self.assertIsNone(svc.tick())  # nicio comanda noua, dar sink-ul reincearca
        self.assertEqual(len(emag.saved), 1)


class HttpClient(unittest.TestCase):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def client(self, handler):
        return EmagClient("https://x/api-3", "user", "pass", opener=handler, sleep=lambda s: None, min_interval=0)

    def test_basic_auth_pagination_and_paths(self):
        calls = []

        def handler(req, timeout=None):
            body = json.loads(req.data)
            calls.append((req.full_url, body, req.headers["Authorization"]))
            page = body["currentPage"]
            results = [{"id": i} for i in range(100)] if page == 1 else [{"id": 1000}]
            return self.Resp(json.dumps({"isError": False, "results": results}).encode())

        offers = self.client(handler).read_offers()
        self.assertEqual(len(offers), 101)
        self.assertEqual([c[0] for c in calls], ["https://x/api-3/product_offer/read"] * 2)
        self.assertEqual(calls[0][1], {"currentPage": 1, "itemsPerPage": 100})
        self.assertEqual(calls[0][2], "Basic " + base64.b64encode(b"user:pass").decode())

    def test_save_stock_payload(self):
        seen = {}

        def handler(req, timeout=None):
            seen["url"], seen["body"] = req.full_url, json.loads(req.data)
            return self.Resp(b'{"isError": false, "results": []}')

        items = [{"id": 5, "stock": [{"warehouse_id": 1, "value": 3}]}]
        self.client(handler).save_stock(items)
        self.assertEqual(seen["url"], "https://x/api-3/offer/save")
        self.assertEqual(seen["body"], {"data": items})
        with self.assertRaises(ValueError):
            self.client(handler).save_stock([{"id": i} for i in range(BATCH_SIZE + 1)])

    def test_error_mapping(self):
        def http(code):
            def handler(req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
            return handler

        with self.assertRaises(EmagRateLimited):
            self.client(http(429)).read_offers()
        with self.assertRaisesRegex(EmagError, "IP"):
            self.client(http(403)).read_offers()

        def is_error(req, timeout=None):
            return self.Resp(json.dumps({"isError": True, "messages": [{"text": "stoc invalid"}]}).encode())

        with self.assertRaisesRegex(EmagError, "stoc invalid"):
            self.client(is_error).save_stock([{"id": 1}])

    def test_retries_server_errors_then_succeeds(self):
        n = {"i": 0}

        def handler(req, timeout=None):
            n["i"] += 1
            if n["i"] < 3:
                raise urllib.error.HTTPError(req.full_url, 502, "x", {}, None)
            return self.Resp(b'{"isError": false, "results": []}')

        self.assertEqual(self.client(handler).read_offers(), [])
        self.assertEqual(n["i"], 3)


if __name__ == "__main__":
    unittest.main()
