"""Comenzi eMAG -> Fulfilo (manual, la cererea utilizatorului).

Flux: utilizatorul genereaza AWB-ul in eMAG si da „procesare". In pagina add-on-ului vede comenzile din ultimele
zile; „Previzualizeaza" arata exact ce s-ar trimite, „Importa" creeaza comanda in Fulfilo (POST /v1/orders) cu
datele clientului, produsele (SKU = part_number din eMAG), AWB-ul (daca eMAG il ofera; altfel il atasezi tu in Fulfilo) si order_shop_id = id-ul comenzii eMAG.
Protectii: o comanda deja importata (memorata local sau gasita in Fulfilo dupa order_shop_id) nu se mai creeaza.
Nimic nu se scrie in eMAG.
"""
from __future__ import annotations

import json
import logging
import re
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
        # SKU-ul vanzatorului (cel din Fulfilo) e in ext_part_number; part_number e codul intern eMAG (ex. 10-72612)
        sku = _s(p.get("ext_part_number") or p.get("part_number"))
        if not sku:
            problems.append(f"produs fara part_number (id {p.get('id')})")
            continue
        products.append({"sku": sku, "quantity": int(p.get("quantity") or 1), "price": p.get("sale_price")})
    if not products:
        problems.append("comanda nu are produse active")
    if not shop_id:
        problems.append("shop_id Fulfilo necunoscut")
    locker = _s(details.get("locker_id"))
    # Fulfilo cere locker_id numeric daca shipping_method=locker; eMAG da id-ul punctului curierului in
    # courier_external_office_id. Fara id numeric, livram ca „courier" (locker-ul ramane in note si pe AWB).
    office = _s(details.get("courier_external_office_id"))
    locker_id = int(office) if locker and office.isdigit() else None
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
        "shipping_method": "locker" if locker_id else "courier",
        "locker_id": locker_id,
        "shipping_cost": order.get("shipping_tax"),
        "currency": next((p.get("currency") for p in order.get("products") or [] if isinstance(p, dict) and p.get("currency")), None),
        "tags": "emag",
        "customer_notes": (f"Locker: {_s(details.get('locker_name'))}" if locker and _s(details.get("locker_name")) else None),
        "custom_awb_number": (awb or {}).get("number") or None,
        "products": products,
    }
    for key in ("shipping_first_name", "shipping_city", "shipping_county"):
        if not fields[key]:
            problems.append(f"lipseste {key}")
    return {k: v for k, v in fields.items() if v is not None}, problems


def norm_phone(v) -> str:
    """eMAG cere ^\\+?[0-9]{8,11}$: scoatem spatii/puncte; 0040712... -> +40712..."""
    t = re.sub(r"[^0-9+]", "", _s(v))
    if t.startswith("00"):
        t = "+" + t[2:]
    return t


def is_genius(order: dict) -> bool:
    """Client eMAG Genius: emag_club=1 sau flag membership=premium / genius_delivery_fee."""
    if str(order.get("emag_club") or "0") in ("1", "true", "True"):
        return True
    for f in order.get("flags") or []:
        if not isinstance(f, dict):
            continue
        if f.get("flag") == "genius_delivery_fee" or (f.get("flag") == "membership" and str(f.get("value")).lower() == "premium"):
            return True
    return False


def build_awb_request(order: dict, settings, sender: dict) -> tuple[dict, list[str]]:
    """Cererea eMAG /awb/save pentru o comanda. Ramburs (COD) nu e suportat: suma s-ar putea calcula gresit."""
    problems: list[str] = []
    c = order.get("customer") or {}
    details = order.get("details") if isinstance(order.get("details"), dict) else {}
    if order.get("payment_mode_id") == 1:
        problems.append("comanda cu ramburs: AWB-ul se genereaza manual (suma de incasat nu se calculeaza automat)")
    if order.get("status") not in (2, 3):
        problems.append("comanda trebuie sa fie in lucru (confirmata) ca sa emiti AWB")
    name = _s(c.get("shipping_contact")) or _s(c.get("name"))
    phone = norm_phone(c.get("shipping_phone") or c.get("phone_1"))
    try:
        loc = int(c.get("shipping_locality_id"))
    except (TypeError, ValueError):
        loc = 0
        problems.append("lipseste shipping_locality_id (locatia clientului in eMAG)")
    if len(name) < 3:
        problems.append("nume destinatar prea scurt")
    if not re.match(r"^\+?[0-9]{8,11}$", phone):
        problems.append(f"telefon destinatar invalid pentru eMAG: {phone or '-'}")
    receiver = {"name": name, "contact": name, "phone1": phone, "locality_id": loc, "street": _s(c.get("shipping_street")),
                "legal_entity": 1 if c.get("legal_entity") else 0}
    if _s(c.get("shipping_postal_code")):
        receiver["zipcode"] = _s(c.get("shipping_postal_code"))
    item = {
        "order_id": order.get("id"), "sender": sender, "receiver": receiver,
        "is_oversize": 0, "envelope_number": 0, "parcel_number": 1, "weight": settings.awb_weight_kg, "cod": 0,
    }
    locker_account = getattr(settings, "awb_locker_courier_account_id", 0)
    if _s(details.get("locker_id")):
        item["locker_id"] = _s(details.get("locker_id"))
    # livrarea la locker are nevoie de un cont de curier pentru lockere (DPD/Sameday „Regular" nu merge)
    # locker -> cont locker; client Genius (livrare la adresa) -> cont Genius; altfel contul implicit
    if _s(details.get("locker_id")):
        account = locker_account
    elif is_genius(order):
        account = getattr(settings, "awb_genius_courier_account_id", 0)
    else:
        account = 0
    account = account or settings.awb_courier_account_id
    if account:
        item["courier_account_id"] = account
    return item, problems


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
        # profilul nu listeaza magazine: daca toate produsele din Fulfilo au acelasi shop_id, e magazinul nostru
        ids = {p.get("shop_id") for p in self.store.get_products() if p.get("shop_id")}
        if not shops and len(ids) == 1:
            return str(next(iter(ids))), shops
        return "", shops

    # --- AWB (emis prin API)
    def _awbs(self) -> dict:
        raw = self.store.get_meta("orders_awb")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _save_awb(self, order_id, info: dict) -> None:
        data = self._awbs()
        data[str(order_id)] = info
        self.store.set_meta("orders_awb", json.dumps(data))

    def sender(self) -> dict:
        s = self.settings
        if s.awb_sender_name and s.awb_sender_phone and s.awb_sender_locality_id and s.awb_sender_street:
            out = {"name": s.awb_sender_name, "contact": s.awb_sender_contact or s.awb_sender_name,
                   "phone1": norm_phone(s.awb_sender_phone), "locality_id": s.awb_sender_locality_id, "street": s.awb_sender_street}
            if s.awb_sender_zipcode:
                out["zipcode"] = s.awb_sender_zipcode
            if s.awb_sender_address_id:
                out["address_id"] = s.awb_sender_address_id
            return out
        raise FulfiloError("expeditorul AWB nu e configurat: completeaza awb_sender_* in add-on (vezi /api/awb/context pentru adresele din eMAG)")

    def context(self) -> dict:
        """Adresele si conturile de curier din eMAG, ca sa completezi expeditorul/curierul."""
        client = self._emag()
        return {"addresses": client.read_addresses(), "courier_accounts": client.read_courier_accounts()}

    def _poll_awb(self, client, info: dict, tries: int = 8):
        for _ in range(tries):
            ref = {"reservation_id": info.get("reservation_id")} if info.get("reservation_id") else {"emag_id": info.get("emag_id")}
            for a in client.read_awb(**ref):
                got = pick_awb(a.get("order_id") or info.get("order_id"), [{**a, "order_id": a.get("order_id") or info.get("order_id")}])
                if got and got.get("number"):
                    return got
            time.sleep(3)
        return None

    def ensure_awb(self, order: dict, client) -> dict:
        """AWB-ul comenzii: reia unul deja emis de noi sau emite unul nou (o singura data per comanda)."""
        oid = order.get("id")
        info = self._awbs().get(str(oid))
        if not info:
            item, problems = build_awb_request(order, self.settings, self.sender())
            if problems:
                raise FulfiloError("; ".join(problems))
            res = client.save_awb(item).get("results")
            first = res[0] if isinstance(res, list) and res else (res if isinstance(res, dict) else {})
            info = {"order_id": oid, "reservation_id": first.get("reservation_id"), "emag_id": first.get("emag_id") or first.get("id"), "at": self.clock()}
            if not info["reservation_id"] and not info["emag_id"]:
                raise FulfiloError(f"eMAG nu a intors id-ul AWB-ului: {json.dumps(res)[:300]}")
            self._save_awb(oid, info)  # inainte de orice altceva: nu emitem a doua oara
            log.info("AWB emis pentru comanda %s: %s", oid, info)
        if not info.get("number"):
            got = self._poll_awb(client, info)
            if not got:
                raise FulfiloError("AWB emis, dar eMAG nu l-a livrat inca; apasa din nou peste cateva secunde (nu se emite altul)")
            info.update(number=got["number"], emag_id=got["emag_id"] or info.get("emag_id"))
            self._save_awb(oid, info)
        return info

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
        client, fields, awb, problems = self._prepare(order_id)
        awb_request, awb_problems = None, []
        try:
            order = client.read_orders(order_id=order_id)[0]
            awb_request, awb_problems = build_awb_request(order, self.settings, self.sender())
        except Exception as err:  # noqa: BLE001 - previzualizarea nu trebuie sa pice din cauza expeditorului
            awb_problems = [str(err)]
        issued = self._awbs().get(str(order_id))
        return {"order_id": order_id, "fields": fields, "awb": awb or issued, "problems": problems,
                "awb_request_if_generated": awb_request, "awb_problems": awb_problems,
                "note": "Comanda se creeaza FARA AWB (AWB-ul il atasezi tu manual in Fulfilo); daca eMAG ar da AWB-ul in comanda, se trimite si el. Totalul nu se trimite: verifica-l in Fulfilo."}

    def import_order(self, order_id: int, generate_awb: bool = False, awb_number: str = "", awb_pdf: bytes | None = None,
                     replace: bool = False) -> dict:
        if not self._lock.acquire(blocking=False):
            raise FulfiloError("alt import este in curs")
        try:
            if awb_pdf is not None and not awb_pdf.startswith(b"%PDF"):
                raise FulfiloError("fisierul AWB nu este un PDF")
            if awb_pdf is not None and len(awb_pdf) > 10 * 1024 * 1024:
                raise FulfiloError("fisierul AWB depaseste 10 MB (limita Fulfilo)")
            client, fields, awb, problems = self._prepare(order_id)
            if problems:
                raise FulfiloError("; ".join(problems))
            has_awb = awb_pdf is not None or generate_awb or str(order_id) in self._awbs() or bool(awb and awb.get("emag_id"))
            if not has_awb:
                # AWB-ul se poate da in Fulfilo doar la creare, deci nu mai cream comenzi fara el
                raise FulfiloError("comanda se creeaza in Fulfilo doar cu AWB: incarca PDF-ul AWB-ului sau alege Genereaza AWB")
            existing = self._exists_in_fulfilo(order_id)
            known = self._imported().get(str(order_id))
            if replace:
                target = (existing or {}).get("id") or (known or {}).get("fulfilo_id")
                if target and target != "?" and (existing or {}).get("status") != "cancelled":
                    self.fulfilo.cancel_order(target)
                    log.info("Comanda Fulfilo %s anulata pentru recreare (eMAG %s)", target, order_id)
                data = self._imported()
                data.pop(str(order_id), None)
                self.store.set_meta("orders_imported", json.dumps(data))
            else:
                if known:
                    raise FulfiloError(f"comanda {order_id} a fost deja importata in Fulfilo")
                if existing and existing.get("status") != "cancelled":
                    self._mark(order_id, existing.get("id") or "?")
                    raise FulfiloError(f"comanda {order_id} exista deja in Fulfilo ({existing.get('id')})")
            files = None
            if awb_pdf is not None or awb_number:  # AWB dat de utilizator (generat manual in eMAG)
                if awb_number:
                    fields["custom_awb_number"] = awb_number
                if awb_pdf is not None:
                    files = {"custom_awb": (f"AWB-{awb_number or order_id}.pdf", awb_pdf, "application/pdf")}
            elif generate_awb or str(order_id) in self._awbs():
                order = client.read_orders(order_id=order_id)[0]
                awb = self.ensure_awb(order, client)
                fields["custom_awb_number"] = awb["number"]
                if awb.get("emag_id"):
                    files = {"custom_awb": (f"AWB-{awb.get('number') or order_id}.pdf", client.read_awb_pdf(awb["emag_id"]), "application/pdf")}
            elif awb and awb.get("emag_id"):  # AWB oferit chiar de eMAG in datele comenzii
                files = {"custom_awb": (f"AWB-{awb.get('number') or order_id}.pdf", client.read_awb_pdf(awb["emag_id"]), "application/pdf")}
                if awb.get("number"):
                    fields["custom_awb_number"] = awb["number"]
            created = self.fulfilo.create_order(fields, files)
            fid = created.get("id") if isinstance(created, dict) else None
            self._mark(order_id, fid or "?")
            log.info("Comanda eMAG %s importata in Fulfilo (%s)", order_id, fid)
            return {"order_id": order_id, "fulfilo_id": fid, "replaced": replace}
        finally:
            self._lock.release()

    def _exists_in_fulfilo(self, order_id: int):
        try:
            payload = self.fulfilo._request("/v1/orders", {"order_shop_id": str(order_id)})
        except FulfiloError as err:
            raise FulfiloError(f"nu pot verifica duplicatele in Fulfilo: {err}") from err
        items = payload.get("data") if isinstance(payload, dict) else payload
        found = None
        for it in items or []:
            if isinstance(it, dict) and str(it.get("order_shop_id") or "") == str(order_id):
                live = it if it.get("status") != "cancelled" else None
                if live or not found:
                    found = {"id": it.get("id") or "?", "status": it.get("status")}
        return found
