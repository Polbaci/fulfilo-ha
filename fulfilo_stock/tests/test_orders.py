import json, os, tempfile, unittest
from types import SimpleNamespace
from app.fulfilo import FulfiloError, flatten_form
from app.orders import OrderService, awb_from_order, build_fulfilo_order, pick_awb
from app.store import Store

ORDER = {
    "id": 555, "status": 2, "type": 3, "payment_mode_id": 1, "date": "2026-12-06 09:00:00", "shipping_tax": 15.0,
    "details": {}, "products": [{"id": 1, "part_number": "MI-ZM-400-STC", "quantity": 2, "sale_price": 30.5, "currency": "RON", "status": 1}],
    "customer": {"name": "Ion Popescu", "shipping_contact": "Ion Popescu", "shipping_phone": "0700", "phone_1": "0700",
                 "email": "a@b.ro", "shipping_street": "Str. X 1", "shipping_city": "Timisoara", "shipping_suburb": "Timis",
                 "shipping_country": "RO", "shipping_postal_code": "300001", "billing_name": "Ion Popescu", "legal_entity": 0},
}
AWB = [{"order_id": 555, "emag_id": 99, "awb_type": 1, "awb": [{"emag_id": 99, "awb_number": "AWB123"}]}]
WITH_AWB = {**ORDER, "awbs": [{"emag_id": 99, "awb_number": "AWB123"}]}


class Mapping(unittest.TestCase):
    def test_pick_awb(self):
        self.assertEqual(pick_awb(555, AWB), {"number": "AWB123", "emag_id": 99})
        self.assertIsNone(pick_awb(1, AWB))
        self.assertIsNone(pick_awb(555, [{"order_id": 555, "awb_type": 2, "awb": [{"awb_number": "X"}]}]))

    def test_awb_from_order(self):
        self.assertEqual(awb_from_order(WITH_AWB), {"number": "AWB123", "emag_id": 99})
        self.assertIsNone(awb_from_order(ORDER))

    def test_build_order(self):
        f, problems = build_fulfilo_order(ORDER, {"number": "AWB123", "emag_id": 99}, "shop-uuid", "pre-confirmed")
        self.assertEqual(problems, [])
        self.assertEqual(f["payment_method"], "cod")
        self.assertEqual(f["order_shop_id"], "555")
        self.assertEqual(f["shipping_county"], "Timis")
        self.assertEqual(f["custom_awb_number"], "AWB123")
        self.assertEqual(f["products"], [{"sku": "MI-ZM-400-STC", "quantity": 2, "price": 30.5}])
        self.assertNotIn("customer_cui", f)

    def test_problems(self):
        bad = {**ORDER, "customer": {"name": "X"}, "products": []}
        _, problems = build_fulfilo_order(bad, None, "", "new")
        self.assertTrue(any("telefon" in p for p in problems))
        self.assertTrue(any("shop_id" in p for p in problems))
        self.assertTrue(any("produse" in p for p in problems))

    def test_flatten_form(self):
        self.assertEqual(flatten_form({"a": 1, "n": None, "p": [{"sku": "S", "q": 2}], "b": True}),
                         [("a", "1"), ("p[0][sku]", "S"), ("p[0][q]", "2"), ("b", "1")])


class FakeEmag:
    def __init__(self, orders=None, awbs=None):
        self.orders, self.awbs = orders if orders is not None else [WITH_AWB], awbs if awbs is not None else AWB

    def read_orders(self, **kw):
        return list(self.orders)

    def read_awbs(self):
        return list(self.awbs)

    def read_awb_pdf(self, emag_id):
        return b"%PDF-1.4 fake"


class FakeFulfilo:
    def __init__(self, existing=None):
        self.created = []
        self.existing = existing or []

    def profile(self):
        return {"shops": [{"id": "shop-uuid", "type": "emag", "status": "active"}]}

    def _request(self, path, params=None):
        return {"data": self.existing}

    def create_order(self, fields, files=None):
        self.created.append((fields, files))
        return {"id": "F-1"}


def svc(emag=None, fulfilo=None):
    st = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
    st.replace_products([{"id": "1", "sku": "MI-ZM-400-STC", "name": "Miere", "barcode": "", "stock": 5, "reserved": 0, "quarantine": 0,
                          "stock_alert": 0, "position": None, "is_material": False, "not_in_warehouse": False, "sync_stock": False,
                          "shop_id": None, "updated_at": None}])
    settings = SimpleNamespace(fulfilo_shop_id="", fulfilo_order_status="pre-confirmed", orders_days=2)
    e = emag or FakeEmag()
    f = fulfilo or FakeFulfilo()
    return OrderService(settings, st, lambda: e, f), f


class Service(unittest.TestCase):
    def test_list_marks_ready(self):
        s, _ = svc()
        rows = s.list_orders()["orders"]
        self.assertEqual(rows[0]["problems"], [])
        self.assertEqual(rows[0]["awb"], "AWB123")

    def test_import_creates_once_with_pdf(self):
        s, f = svc()
        self.assertEqual(s.import_order(555)["fulfilo_id"], "F-1")
        fields, files = f.created[0]
        self.assertEqual(files["custom_awb"][1][:4], b"%PDF")
        with self.assertRaises(FulfiloError):
            s.import_order(555)
        self.assertEqual(len(f.created), 1)

    def test_existing_in_fulfilo_is_not_duplicated(self):
        s, f = svc(fulfilo=FakeFulfilo(existing=[{"id": "F-9", "order_shop_id": "555"}]))
        with self.assertRaises(FulfiloError):
            s.import_order(555)
        self.assertEqual(f.created, [])

    def test_blocked_without_awb_or_unknown_sku(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        with self.assertRaises(FulfiloError):
            s.import_order(555)
        o2 = {**WITH_AWB, "products": [{"part_number": "NOPE", "quantity": 1, "status": 1}]}
        s2, f2 = svc(emag=FakeEmag(orders=[o2]))
        with self.assertRaises(FulfiloError):
            s2.import_order(555)
        self.assertEqual(f.created + f2.created, [])


if __name__ == "__main__":
    unittest.main()
