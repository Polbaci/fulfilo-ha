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
