"""Client minimal pentru eMAG Marketplace API v3 (autentificare basic). Doar biblioteca standard.

Foloseste doar doua resurse:
  POST /product_offer/read  - citeste ofertele proprii (id, part_number, status, stoc)
  POST /offer/save          - actualizeaza stocul: {"data": [{"id": .., "stock": [{"warehouse_id": 1, "value": N}]}]}
Limite eMAG: 3 cereri/secunda cumulat pentru resurse non-comenzi, maxim 50 de oferte per cerere.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

log = logging.getLogger("emag")

BATCH_SIZE = 50
PAGE_SIZE = 100
AUTH_HINT = (
    "eMAG a refuzat autentificarea (401/403): verifica utilizatorul/parola API si ca IP-ul public "
    "al retelei tale este in lista de IP-uri permise din contul de Marketplace"
)


class EmagError(Exception):
    pass


class EmagAuthError(EmagError):
    """401/403 sau mesaj de tip „Invalid vendor ip": acces refuzat (IP nepermis sau credentiale gresite)."""


class EmagRateLimited(EmagError):
    pass


class EmagClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: int = 30,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        min_interval: float = 0.4,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep
        self._min_interval = min_interval
        self._last_call = 0.0
        self._auth = "Basic " + base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")

    def _throttle(self) -> None:
        wait = self._min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = time.monotonic()

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": self._auth,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "fulfilo-ha-addon/0.4",
            },
        )
        payload: Any = None
        last: Exception | None = None
        for attempt in range(3):
            self._throttle()
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                last = None
                break
            except urllib.error.HTTPError as err:
                if err.code in (401, 403):
                    raise EmagAuthError(AUTH_HINT) from err
                if err.code == 429:
                    raise EmagRateLimited("eMAG a raspuns 429 (limita de cereri depasita)") from err
                if 500 <= err.code < 600:
                    last = err
                else:
                    raise EmagError(f"HTTP {err.code} la {path}") from err
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
                last = err
            if attempt < 2:
                self._sleep(2 * (attempt + 1))
        if last is not None or not isinstance(payload, dict):
            raise EmagError(f"Cerere esuata la {path}: {last or 'raspuns neasteptat'}")
        if payload.get("isError"):
            msgs = payload.get("messages") or []
            text = "; ".join(str(m.get("text") if isinstance(m, dict) else m) for m in msgs) or "fara detalii"
            exc = EmagAuthError if re.search(r"\bip\b", text, re.I) else EmagError
            raise exc(f"eMAG a returnat eroare la {path}: {text}")
        return payload

    def read_offers(self, max_pages: int = 200) -> list[dict]:
        """Toate ofertele proprii, paginat cate 100."""
        offers: list[dict] = []
        for page in range(1, max_pages + 1):
            res = self._post("/product_offer/read", {"currentPage": page, "itemsPerPage": PAGE_SIZE}).get("results") or []
            offers.extend(o for o in res if isinstance(o, dict))
            if len(res) < PAGE_SIZE:
                break
        return offers

    def read_orders(self, created_after: str | None = None, modified_after: str | None = None,
                    status=None, order_id: int | None = None, max_pages: int = 20) -> list[dict]:
        """Comenzi (paginat cate 100). Date in format 'YYYY-mm-dd HH:ii:ss'."""
        body: dict = {}
        if created_after:
            body["createdAfter"] = created_after
        if modified_after:
            body["modifiedAfter"] = modified_after
        if status is not None:
            body["status"] = status
        if order_id:
            body["id"] = int(order_id)
        orders: list[dict] = []
        for page in range(1, max_pages + 1):
            res = self._post("/order/read", {**body, "currentPage": page, "itemsPerPage": PAGE_SIZE}).get("results") or []
            orders.extend(o for o in res if isinstance(o, dict))
            if len(res) < PAGE_SIZE:
                break
        return orders

    def read_awbs(self, max_pages: int = 10) -> list[dict]:
        """AWB-urile emise prin API (fiecare cu order_id, awb[].awb_number, emag_id)."""
        out: list[dict] = []
        for page in range(1, max_pages + 1):
            res = self._post("/awb/read", {"currentPage": page, "itemsPerPage": PAGE_SIZE}).get("results") or []
            out.extend(a for a in res if isinstance(a, dict))
            if len(res) < PAGE_SIZE:
                break
        return out

    def read_awb_pdf(self, emag_id: int, awb_format: str = "A6") -> bytes:
        """PDF-ul AWB. Documentatia are exemple cu si fara /api-3 in cale: incercam mai intai baza configurata."""
        last: Exception | None = None
        root = self.base_url.rsplit("/api-3", 1)[0]
        for base in dict.fromkeys([self.base_url, root]):
            self._throttle()
            req = urllib.request.Request(
                f"{base}/awb/read_pdf?emag_id={int(emag_id)}&awb_format={awb_format}",
                headers={"Authorization": self._auth, "Accept": "application/pdf", "User-Agent": "fulfilo-ha-addon/0.6"},
            )
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    data = resp.read()
                if data[:4] == b"%PDF":
                    return data
                last = EmagError("raspunsul nu este un PDF: " + data[:200].decode("utf-8", "replace"))
            except urllib.error.HTTPError as err:
                if err.code in (401, 403):
                    raise EmagAuthError(AUTH_HINT) from err
                last = EmagError(f"HTTP {err.code} la awb/read_pdf")
            except (urllib.error.URLError, TimeoutError) as err:
                last = EmagError(f"Cerere esuata la awb/read_pdf: {err}")
        raise last or EmagError("awb/read_pdf a esuat")

    def read_addresses(self) -> list[dict]:
        return [a for a in (self._post("/addresses/read", {"currentPage": 1, "itemsPerPage": PAGE_SIZE}).get("results") or []) if isinstance(a, dict)]

    def read_courier_accounts(self) -> list[dict]:
        return [a for a in (self._post("/courier_accounts/read", {}).get("results") or []) if isinstance(a, dict)]

    def save_awb(self, item: dict) -> dict:
        """Emite un AWB real (curier + client implicati). Nu se reincearca automat la esec de retea."""
        return self._post("/awb/save", {"data": [item]})

    def read_awb(self, reservation_id=None, emag_id=None) -> list[dict]:
        body = {"reservation_id": int(reservation_id)} if reservation_id else {"emag_id": int(emag_id)}
        return [a for a in (self._post("/awb/read", body).get("results") or []) if isinstance(a, dict)]

    def probe(self) -> None:
        """Cerere minima (o oferta) ca sa verificam accesul: ridica EmagAuthError daca IP-ul/credentialele sunt refuzate."""
        self._post("/product_offer/read", {"currentPage": 1, "itemsPerPage": 1})

    def save_stock(self, items: list[dict]) -> None:
        """items: [{"id": <id oferta>, "stock": [{"warehouse_id": 1, "value": N}]}], cel mult 50."""
        if not items:
            return
        if len(items) > BATCH_SIZE:
            raise ValueError("Maxim 50 de oferte per cerere")
        self._post("/offer/save", {"data": items})
