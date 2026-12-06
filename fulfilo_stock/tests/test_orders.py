import json, os, tempfile, unittest
from types import SimpleNamespace
from app.fulfilo import FulfiloError, flatten_form
from app.orders import OrderService, awb_from_order, build_awb_request, build_fulfilo_order, norm_phone, pick_awb
from app.store import Store

ORDER = {
    "id": 555, "status": 2, "type": 3, "payment_mode_id": 3, "date": "2026-12-06 09:00:00", "shipping_tax": 15.0,
    "details": {}, "products": [{"id": 1, "part_number": "MI-ZM-400-STC", "quantity": 2, "sale_price": 30.5, "currency": "RON", "status": 1}],
    "customer": {"name": "Ion Popescu", "shipping_contact": "Ion Popescu", "shipping_phone": "0712345678", "phone_1": "0712345678",
                 "email": "a@b.ro", "shipping_street": "Str. X 1", "shipping_city": "Timisoara", "shipping_suburb": "Timis",
                 "shipping_country": "RO", "shipping_postal_code": "300001", "shipping_locality_id": "4321", "billing_name": "Ion Popescu", "legal_entity": 0},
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
        self.assertEqual(f["payment_method"], "card")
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

    def test_sku_comes_from_ext_part_number(self):
        o = {**ORDER, "products": [{"part_number": "10-72612", "ext_part_number": "4260303292533", "quantity": 1, "sale_price": "49.39", "status": 1}]}
        f, _ = build_fulfilo_order(o, None, "s", "new")
        self.assertEqual(f["products"][0]["sku"], "4260303292533")

    def test_awb_request(self):
        sender = {"name": "Firma SRL", "contact": "Ana", "phone1": "0711111111", "locality_id": 1, "street": "Str. Test 1"}
        settings = SimpleNamespace(awb_weight_kg=1.5, awb_courier_account_id=0)
        item, problems = build_awb_request(ORDER, settings, sender)
        self.assertEqual(problems, [])
        self.assertEqual(item["receiver"]["locality_id"], 4321)
        self.assertEqual((item["cod"], item["parcel_number"], item["weight"]), (0, 1, 1.5))
        cod_order = {**ORDER, "payment_mode_id": 1}
        self.assertTrue(any("ramburs" in p for p in build_awb_request(cod_order, settings, sender)[1]))
        self.assertTrue(any("in lucru" in p for p in build_awb_request({**ORDER, "status": 1}, settings, sender)[1]))

    def test_locker_needs_numeric_id(self):
        o = {**ORDER, "details": {"locker_id": "uuid-1", "locker_name": "easybox X", "courier_external_office_id": "8699"}}
        f, _ = build_fulfilo_order(o, None, "s", "new")
        self.assertEqual((f["shipping_method"], f["locker_id"]), ("locker", 8699))
        self.assertIn("easybox X", f["customer_notes"])
        o2 = {**ORDER, "details": {"locker_id": "uuid-1", "locker_name": "easybox X"}}
        f2, _ = build_fulfilo_order(o2, None, "s", "new")
        self.assertEqual(f2["shipping_method"], "courier")
        self.assertNotIn("locker_id", f2)

    def test_locker_order_uses_locker_courier_account(self):
        sender = {"name": "F", "contact": "A", "phone1": "0711111111", "locality_id": 1, "street": "Str 1"}
        settings = SimpleNamespace(awb_weight_kg=1, awb_courier_account_id=302442, awb_locker_courier_account_id=139536)
        lock = {**ORDER, "details": {"locker_id": "uuid-1"}}
        self.assertEqual(build_awb_request(lock, settings, sender)[0]["courier_account_id"], 139536)
        self.assertEqual(build_awb_request(ORDER, settings, sender)[0]["courier_account_id"], 302442)

    def test_genius_home_delivery_uses_genius_account(self):
        sender = {"name": "F", "contact": "A", "phone1": "0711111111", "locality_id": 1, "street": "Str 1"}
        settings = SimpleNamespace(awb_weight_kg=1, awb_courier_account_id=302442, awb_locker_courier_account_id=139536, awb_genius_courier_account_id=299601)
        genius = {**ORDER, "emag_club": 1}
        self.assertEqual(build_awb_request(genius, settings, sender)[0]["courier_account_id"], 299601)
        self.assertEqual(build_awb_request(ORDER, settings, sender)[0]["courier_account_id"], 302442)
        lock = {**genius, "details": {"locker_id": "u"}}
        self.assertEqual(build_awb_request(lock, settings, sender)[0]["courier_account_id"], 139536)

    def test_norm_phone(self):
        self.assertEqual(norm_phone("0040 712-345 678"), "+40712345678")
        self.assertEqual(norm_phone("0712 345 678"), "0712345678")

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

    saved_awbs = None

    def save_awb(self, item):
        self.saved_awbs = (self.saved_awbs or []) + [item]
        return {"results": [{"reservation_id": 7}]}

    def read_awb(self, reservation_id=None, emag_id=None):
        return [{"order_id": 555, "emag_id": 99, "awb_type": 1, "awb": [{"emag_id": 99, "awb_number": "NEW-AWB"}]}]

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

    cancelled = None

    def cancel_order(self, order_id):
        self.cancelled = (self.cancelled or []) + [order_id]
        return {}

    def create_order(self, fields, files=None):
        self.created.append((fields, files))
        return {"id": "F-%d" % len(self.created)}


def svc(emag=None, fulfilo=None):
    st = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
    st.replace_products([{"id": "1", "sku": "MI-ZM-400-STC", "name": "Miere", "barcode": "", "stock": 5, "reserved": 0, "quarantine": 0,
                          "stock_alert": 0, "position": None, "is_material": False, "not_in_warehouse": False, "sync_stock": False,
                          "shop_id": None, "updated_at": None}])
    settings = SimpleNamespace(fulfilo_shop_id="", fulfilo_order_status="pre-confirmed", orders_days=2, awb_weight_kg=1.0,
                               awb_courier_account_id=0, awb_sender_address_id="", awb_sender_name="Firma SRL", awb_sender_contact="Ana",
                               awb_sender_phone="0711111111", awb_sender_locality_id=1, awb_sender_street="Str. Test 1", awb_sender_zipcode="")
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

    def test_generate_awb_and_import_with_pdf_once(self):
        e = FakeEmag(orders=[ORDER])
        s, f = svc(emag=e)
        s.import_order(555, generate_awb=True)
        fields, files = f.created[0]
        self.assertEqual(fields["custom_awb_number"], "NEW-AWB")
        self.assertEqual(files["custom_awb"][1][:4], b"%PDF")
        self.assertEqual(len(e.saved_awbs), 1)

    def test_awb_not_issued_twice_when_import_fails_then_retried(self):
        e = FakeEmag(orders=[ORDER])
        s, f = svc(emag=e)
        orig = f.create_order
        calls = {"n": 0}

        def flaky(fields, files=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FulfiloError("fulfilo jos")
            return orig(fields, files)
        f.create_order = flaky
        with self.assertRaises(FulfiloError):
            s.import_order(555, generate_awb=True)
        s.import_order(555, generate_awb=True)
        self.assertEqual(len(e.saved_awbs), 1)  # AWB-ul se reia, nu se emite altul
        self.assertEqual(len(f.created), 1)

    def test_manual_awb_number_and_pdf(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        s.import_order(555, awb_number="MY-AWB", awb_pdf=b"%PDF-1.4 mine")
        fields, files = f.created[0]
        self.assertEqual(fields["custom_awb_number"], "MY-AWB")
        self.assertEqual(files["custom_awb"][1], b"%PDF-1.4 mine")
        self.assertEqual(files["custom_awb"][0], "AWB-MY-AWB.pdf")

    def test_manual_awb_must_be_pdf(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        with self.assertRaises(FulfiloError):
            s.import_order(555, awb_number="X", awb_pdf=b"not a pdf")
        self.assertEqual(f.created, [])

    def test_replace_without_awb_does_not_cancel_old_order(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        s.import_order(555, awb_number="OLD", awb_pdf=b"%PDF-old")
        f.existing = [{"id": "F-1", "order_shop_id": "555", "status": "new"}]
        with self.assertRaises(FulfiloError):
            s.import_order(555, replace=True)
        self.assertIsNone(f.cancelled)

    def test_replace_cancels_old_and_recreates_with_awb(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        s.import_order(555, awb_number="OLD", awb_pdf=b"%PDF-old")
        f.existing = [{"id": "F-1", "order_shop_id": "555", "status": "new"}]
        with self.assertRaises(FulfiloError):     # fara replace: refuzat
            s.import_order(555, awb_number="A", awb_pdf=b"%PDF-x")
        res = s.import_order(555, awb_number="A", awb_pdf=b"%PDF-x", replace=True)
        self.assertEqual(f.cancelled, ["F-1"])
        self.assertEqual(len(f.created), 2)
        self.assertTrue(res["replaced"])
        self.assertEqual(f.created[1][0]["custom_awb_number"], "A")

    def test_cancelled_existing_does_not_block(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]), fulfilo=FakeFulfilo(existing=[{"id": "F-0", "order_shop_id": "555", "status": "cancelled"}]))
        s.import_order(555, awb_number="A", awb_pdf=b"%PDF-x")
        self.assertEqual(len(f.created), 1)

    def test_cod_order_never_generates_awb(self):
        e = FakeEmag(orders=[{**ORDER, "payment_mode_id": 1}])
        s, f = svc(emag=e)
        with self.assertRaises(FulfiloError):
            s.import_order(555, generate_awb=True)
        self.assertIsNone(e.saved_awbs)
        self.assertEqual(f.created, [])

    def test_blocked_on_unknown_sku(self):
        o2 = {**WITH_AWB, "products": [{"part_number": "NOPE", "quantity": 1, "status": 1}]}
        s2, f2 = svc(emag=FakeEmag(orders=[o2]))
        with self.assertRaises(FulfiloError):
            s2.import_order(555)
        self.assertEqual(f2.created, [])

    def test_import_without_awb_is_refused(self):
        s, f = svc(emag=FakeEmag(orders=[ORDER]))
        self.assertEqual(s.list_orders()["orders"][0]["problems"], [])
        with self.assertRaises(FulfiloError):
            s.import_order(555)
        self.assertEqual(f.created, [])


if __name__ == "__main__":
    unittest.main()
