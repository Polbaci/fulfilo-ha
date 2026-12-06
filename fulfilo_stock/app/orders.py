"""Comenzi eMAG -> Fulfilo (manual, la cererea utilizatorului).

Flux: utilizatorul genereaza AWB-ul in eMAG si da „procesare". In pagina add-on-ului vede comenzile din ultimele
zile; „Previzualizeaza" arata exact ce s-ar trimite, „Importa" creeaza comanda in Fulfilo (POST /v1/orders) cu
datele clientului, produsele (SKU = part_number din eMAG), AWB-ul (PDF + numar) si order_shop_id = id-ul comenzii eMAG.
Protectii: o comanda deja importata (memorata local sau gasita in Fulfilo dupa order_shop_id) nu se mai creeaza.
Nimic nu se scrie in eMAG.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from .emag_client import EmagError
from .fulfilo import FulfiloError

log = logging.getLogger("orders")

STATUS_NAMES = {0: "anulata", 1: "noua", 2: "in lucru", 3: "pregatita", 4: "finalizata", 5: "returnata"}
FULFILO_STATUSES = ("confirmed", "pre-confirmed", "new")


def _bucharest_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Bucharest"))
    except Exception:  # noqa: BLE001 - fara baza de fusuri orare: aproximam cu UTC+2
        return datetime.now(timezone(timedelta(hours=2)))


def _s(v) -> str:
    return str(v).strip() if v is not None else ""


def split_name(full: str) -> tuple[str, str]:
    parts = _s(full).split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:]) or parts[0]


def pick_awb(order_id: int, awbs: list[dict]) -> dict | None:
    """AWB-ul de livrare (awb_type 1 sau lipsa) al comenzii, cu `number` si `emag_id` pentru PDF."""
    for a in awbs:
        if a.get("order_id") != order_id or a.get("awb_type") not in (None, 1):
            continue
        inner = a.get("awb")
        inner = inner[0] if isinstance(inner, list) and inner else (inner if isinstance(inner, dict) else {})
        number = _s(inner.get("awb_number") or inner.get("awb_barcode"))
        emag_id = a.get("emag_id") or inner.get("emag_id")
        if number or emag_id:
            return {"number": number, "emag_id": emag_id}
    return None


def awb_from_order(order: dict) -> dict | None:
    """AWB-ul daca raspunsul eMAG al comenzii il contine (chei `awb`/`awbs`/`awb_number`); altfel None.
    eMAG nu permite listarea AWB-urilor: /awb/read cere obligatoriu emag_id sau reservation_id."""
    cands = []
    for key in ("awbs", "awb"):
        v = order.get(key)
        cands.extend(v if isinstance(v, list) else [v] if isinstance(v, dict) else [])
    if order.get("awb_number") or order.get("awb_emag_id"):
        cands.append({"awb_number": order.get("awb_number"), "emag_id": order.get("awb_emag_id")})
    for a in cands:
        if isinstance(a, dict):
            number = _s(a.get("awb_number") or a.get("awb_barcode") or a.get("number"))
            emag_id = a.get("emag_id") or a.get("id")
            if number or emag_id:
                return {"number": number, "emag_id": emag_id}
    return None


def build_fulfilo_order(order: dict, awb: dict | None, shop_id: str, status: str) -> tuple[dict, list[str]]:
    """Campurile POST /v1/orders pentru o comanda eMAG + lista de probleme care blocheaza importul."""
    problems: list[str] = []
    c = order.get("customer") or {}
    details = order.get("details") if isinstance(order.get("details"), dict) else {}
    ship_name = _s(c.get("shipping_contact")) or _s(c.get("name"))
    first, last = split_name(ship_name)
    bfirst, blast = split_name(_s(c.get("billing_name")) or _s(c.get("name")))
    phone = _s(c.get("shipping_phone")) or _s(c.get("phone_1"))
    if not phone:
        problems.append("lipseste telefonul de livrare")
    if not _s(c.get("shipping_street")):
        problems.append("lipseste adresa de livrare")
    products = []
    for p in order.get("products") or []:
        if not isinstance(p, dict) or p.get("status") == 0:  # produs anulat
            continue
        sku = _s(p.get("part_number") or p.get("ext_part_number"))
        if not sku:
            problems.append(f"produs fara part_number (id {p.get('id')})")
            continue
        products.append({"sku": sku, "quantity": int(p.get("quantity") or 1), "price": p.get("sale_price")})
    if not products:
        problems.append("comanda nu are produse active")
    if not shop_id:
        problems.append("shop_id Fulfilo necunoscut")
    locker = _s(details.get("locker_id"))
    legal = bool(c.get("legal_entity"))
    fields = {
        "shop_id": shop_id,
        "status": status,
        "order_shop_id": _s(order.get("id")),
        "customer_email": _s(c.get("email")) or None,
        "customer_phone": _s(c.get("phone_1")) or None,
        "customer_cui": _s(c.get("code")) or None if legal else None,
        "shipping_company_name": _s(c.get("company")) or None if legal else None,
        "shipping_first_name": first,
        "shipping_last_name": last,
        "shipping_phone": phone,
        "shipping_postcode": _s(c.get("shipping_postal_code")) or None,
        "shipping_address": _s(c.get("shipping_street")),
        "shipping_city": _s(c.get("shipping_city")),
        "shipping_county": _s(c.get("shipping_suburb")),
        "shipping_country": _s(c.get("shipping_country")) or "RO",
        "billing_company_name": _s(c.get("company")) or None if legal else None,
        "billing_first_name": bfirst or None,
        "billing_last_name": blast or None,
        "billing_phone": _s(c.get("billing_phone")) or None,
        "billing_postcode": _s(c.get("billing_postal_code")) or None,
        "billing_address": _s(c.get("billing_street")) or None,
        "billing_city": _s(c.get("billing_city")) or None,
        "billing_county": _s(c.get("billing_suburb")) or None,
        "billing_country": _s(c.get("billing_country")) or None,
        "payment_method": "cod" if order.get("payment_mode_id") == 1 else "card",
        "shipping_method": "locker" if locker else "courier",
        "shipping_cost": order.get("shipping_tax"),
        "currency": next((p.get("currency") for p in order.get("products") or [] if isinstance(p, dict) and p.get("currency")), None),
        "tags": "emag",
        "customer_notes": None,
        "custom_awb_number": (awb or {}).get("number") or None,
        "products": products,
    }
    for key in ("shipping_first_name", "shipping_city", "shipping_county"):
        if not fields[key]:
            problems.append(f"lipseste {key}")
    return {k: v for k, v in fields.items() if v is not None}, problems


class OrderService:
    def __init__(self, settings, store, emag_client_factory, fulfilo, clock=time.time):
        self.settings = settings
        self.store = store
        self._emag = emag_client_factory
        self.fulfilo = fulfilo
        self.clock = clock
        self._lock = threading.Lock()  # un singur import odata: evita dublarea la dublu-click

    # --- stare locala
    def _imported(self) -> dict:
        raw = self.store.get_meta("orders_imported")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _mark(self, emag_id, fulfilo_id) -> None:
        data = self._imported()
        data[str(emag_id)] = {"fulfilo_id": fulfilo_id, "at": self.clock()}
        self.store.set_meta("orders_imported", json.dumps(data))

    def shop_id(self) -> tuple[str, list[dict]]:
        """(shop_id ales, magazinele din Fulfilo). Setarea fulfilo_shop_id are prioritate; altfel, daca exista
        un singur magazin, il folosim."""
        shops: list[dict] = []
        try:
            shops = [s for s in (self.fulfilo.profile().get("shops") or []) if isinstance(s, dict) and s.get("id")]
        except FulfiloError as err:
            log.warning("Nu pot citi magazinele din Fulfilo: %s", err)
        if self.settings.fulfilo_shop_id:
            return self.settings.fulfilo_shop_id, shops
        if len(shops) == 1:
            return str(shops[0]["id"]), shops
        return "", shops

    def _skus(self) -> set[str]:
        return {str(p.get("sku") or "").strip().casefold() for p in self.store.get_products()}

    # --- listare
    def list_orders(self, days: int | None = None) -> dict:
        days = days or self.settings.orders_days
        since = (_bucharest_now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        client = self._emag()
        orders = client.read_orders(created_after=since)
        shop, shops = self.shop_id()
        imported = self._imported()
        skus = self._skus()
        rows = []
        for o in orders:
            if o.get("type") not in (None, 3):  # doar comenzile livrate de noi (nu Fulfilled by eMAG)
                continue
            awb = awb_from_order(o)
            fields, problems = build_fulfilo_order(o, awb, shop, self.settings.fulfilo_order_status)
            if o.get("status") == 0:
                problems.append("comanda anulata")
            if not awb:
                problems.append("AWB-ul nu apare in datele comenzii eMAG")
            for p in fields.get("products", []):
                if p["sku"].casefold() not in skus:
                    problems.append(f"SKU {p['sku']} nu exista in Fulfilo")
            c = o.get("customer") or {}
            rows.append({
                "id": o.get("id"),
                "date": o.get("date"),
                "status": o.get("status"),
                "status_name": STATUS_NAMES.get(o.get("status"), "?"),
                "customer": _s(c.get("shipping_contact")) or _s(c.get("name")),
                "city": _s(c.get("shipping_city")),
                "payment": "ramburs" if o.get("payment_mode_id") == 1 else "card/transfer",
                "products": [f"{p['quantity']} x {p['sku']}" for p in fields.get("products", [])],
                "awb": (awb or {}).get("number"),
                "imported": imported.get(str(o.get("id"))),
                "problems": problems,
            })
        rows.sort(key=lambda r: r["date"] or "", reverse=True)
        return {"since": since, "shop_id": shop, "shops": [{"id": s.get("id"), "type": s.get("type"), "status": s.get("status")} for s in shops], "orders": rows}

    # --- previzualizare / import
    def _prepare(self, order_id: int):
        client = self._emag()
        found = client.read_orders(order_id=order_id)
        order = next((o for o in found if o.get("id") == order_id), None)
        if order is None:
            raise EmagError(f"comanda {order_id} nu a fost gasita in eMAG")
        awb = awb_from_order(order)
        shop, _ = self.shop_id()
        fields, problems = build_fulfilo_order(order, awb, shop, self.settings.fulfilo_order_status)
        if order.get("status") == 0:
            problems.append("comanda anulata")
        if not awb:
            problems.append("AWB-ul nu apare in datele comenzii eMAG")
        elif not awb.get("emag_id"):
            problems.append("AWB fara emag_id: nu pot descarca PDF-ul")
        skus = self._skus()
        for p in fields.get("products", []):
            if p["sku"].casefold() not in skus:
                problems.append(f"SKU {p['sku']} nu exista in Fulfilo")
        return client, fields, awb, problems

    def raw(self, order_id: int) -> dict:
        """Comanda exact cum o intoarce eMAG (pentru diagnostic: vezi unde apare AWB-ul)."""
        found = self._emag().read_orders(order_id=order_id)
        order = next((o for o in found if o.get("id") == order_id), None)
        if order is None:
            raise EmagError(f"comanda {order_id} nu a fost gasita in eMAG")
        return order

    def preview(self, order_id: int) -> dict:
        _, fields, awb, problems = self._prepare(order_id)
        return {"order_id": order_id, "fields": fields, "awb": awb, "problems": problems,
                "note": "PDF-ul AWB se descarca din eMAG si se ataseaza ca custom_awb la import. Totalul nu se trimite: verifica-l in Fulfilo."}

    def import_order(self, order_id: int) -> dict:
        if not self._lock.acquire(blocking=False):
            raise FulfiloError("alt import este in curs")
        try:
            if str(order_id) in self._imported():
                raise FulfiloError(f"comanda {order_id} a fost deja importata in Fulfilo")
            existing = self._exists_in_fulfilo(order_id)
            if existing:
                self._mark(order_id, existing)
                raise FulfiloError(f"comanda {order_id} exista deja in Fulfilo ({existing})")
            client, fields, awb, problems = self._prepare(order_id)
            if problems:
                raise FulfiloError("; ".join(problems))
            pdf = client.read_awb_pdf(awb["emag_id"])
            name = f"AWB-{awb.get('number') or order_id}.pdf"
            created = self.fulfilo.create_order(fields, {"custom_awb": (name, pdf, "application/pdf")})
            fid = created.get("id") if isinstance(created, dict) else None
            self._mark(order_id, fid or "?")
            log.info("Comanda eMAG %s importata in Fulfilo (%s)", order_id, fid)
            return {"order_id": order_id, "fulfilo_id": fid}
        finally:
            self._lock.release()

    def _exists_in_fulfilo(self, order_id: int):
        try:
            payload = self.fulfilo._request("/v1/orders", {"order_shop_id": str(order_id)})
        except FulfiloError as err:
            raise FulfiloError(f"nu pot verifica duplicatele in Fulfilo: {err}") from err
        items = payload.get("data") if isinstance(payload, dict) else payload
        for it in items or []:
            if isinstance(it, dict) and str(it.get("order_shop_id") or "") == str(order_id):
                return it.get("id") or "?"
        return None
