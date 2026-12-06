"""Client pentru API-ul Fulfilo (OpenAPI 3.1, bearer token). Doar biblioteca standard."""
from __future__ import annotations

import json
import logging
import uuid
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

log = logging.getLogger("fulfilo")


class FulfiloError(Exception):
    pass


class FulfiloAuthError(FulfiloError):
    pass


class RateLimited(FulfiloError):
    def __init__(self, retry_after: int = 60):
        super().__init__(f"Fulfilo a raspuns 429 (limita de cereri), reincerc peste {retry_after}s")
        self.retry_after = retry_after


def parse_page(payload: Any, page: int) -> tuple[list[dict], bool]:
    """Extrage elementele si 'mai exista pagina urmatoare' dintr-un raspuns paginat (stil Laravel).

    Documentatia spune doar "Paginated set of X"; suportam forma uzuala {data: [...], links, meta}
    si, defensiv, o lista simpla.
    """
    if isinstance(payload, list):
        return payload, False
    if not isinstance(payload, dict):
        return [], False
    items = payload.get("data")
    if not isinstance(items, list):
        return [], False
    links = payload.get("links")
    if isinstance(links, dict) and "next" in links:
        return items, bool(links["next"])
    meta = payload.get("meta")
    if isinstance(meta, dict) and meta.get("last_page") is not None:
        try:
            return items, page < int(meta["last_page"])
        except (TypeError, ValueError):
            pass
    return items, False


def _to_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def normalize_product(p: dict) -> dict:
    shop = p.get("shop") if isinstance(p.get("shop"), dict) else {}
    return {
        "id": p.get("id"),
        "sku": str(p.get("sku") or ""),
        "name": p.get("name") or "",
        "barcode": p.get("barcode") or "",
        "stock": _to_int(p.get("stock")),
        "reserved": _to_int(p.get("reserved")),
        "quarantine": _to_int(p.get("quarantine")),
        "stock_alert": _to_int(p.get("stock_alert")),
        "position": p.get("position_in_warehouse"),
        "is_material": bool(p.get("is_material")),
        "not_in_warehouse": bool(p.get("not_in_warehouse")),
        "sync_stock": bool(p.get("sync_stock")),
        "shop_id": shop.get("id"),
        "updated_at": p.get("updated_at"),
    }


class FulfiloClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: int = 30,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep

    def _request(self, path: str, params: dict | None = None) -> Any:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "User-Agent": "fulfilo-ha-addon/0.1",
            },
        )
        last: Exception | None = None
        for attempt in range(3):
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                if err.code == 401:
                    raise FulfiloAuthError("Token Fulfilo invalid sau expirat (401)") from err
                if err.code == 429:
                    try:
                        retry = int(err.headers.get("Retry-After", "60"))
                    except (TypeError, ValueError):
                        retry = 60
                    raise RateLimited(retry) from err
                if 500 <= err.code < 600:
                    last = err
                else:
                    raise FulfiloError(f"HTTP {err.code} la {path}") from err
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
                last = err
            if attempt < 2:
                self._sleep(2 * (attempt + 1))
        raise FulfiloError(f"Cerere esuata la {path}: {last}")

    def _paginate(self, path: str, params: dict | None = None, max_pages: int = 500) -> Iterator[dict]:
        page = 1
        while page <= max_pages:
            payload = self._request(path, {**(params or {}), "page": page})
            items, has_next = parse_page(payload, page)
            yield from items
            if not items or not has_next:
                return
            page += 1

    def products(self) -> list[dict]:
        """GET /v1/products - fiecare produs contine stock, reserved, quarantine, stock_alert."""
        return [normalize_product(p) for p in self._paginate("/v1/products")]

    def latest_orders(self) -> list[dict]:
        """GET /v1/orders, prima pagina, cele mai noi primele - folosit doar pentru a detecta comenzi noi."""
        payload = self._request("/v1/orders", {"sort_by": "created_at", "sort_type": "DESC", "page": 1})
        items, _ = parse_page(payload, 1)
        return items

    # --- scriere (v0.6.0): creare comanda
    def profile(self) -> dict:
        data = self._request("/v1/users/profile")
        return data.get("data", data) if isinstance(data, dict) else {}

    def cancel_order(self, order_id) -> dict:
        """PATCH /v1/orders/{id} {status: cancelled}. AWB-ul nu se poate adauga dupa creare (OrderUpdateRequest nu il are):
        pentru a pune AWB pe o comanda existenta se anuleaza si se recreeaza."""
        req = urllib.request.Request(
            f"{self.base_url}/v1/orders/{order_id}",
            data=json.dumps({"status": "cancelled"}).encode("utf-8"),
            method="PATCH",
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json",
                     "Content-Type": "application/json", "User-Agent": "fulfilo-ha-addon/0.8"},
        )
        try:
            with self._open(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:400] if hasattr(err, "read") else ""
            raise FulfiloError(f"Fulfilo nu a anulat comanda (HTTP {err.code}): {detail}") from err
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            raise FulfiloError(f"Cerere esuata la anularea comenzii: {err}") from err
        return payload.get("data", payload) if isinstance(payload, dict) else {}

    def create_order(self, fields: dict, files: dict | None = None) -> dict:
        """POST /v1/orders (multipart/form-data). `fields` poate contine liste/dict-uri imbricate
        (products -> products[0][sku]); `files` = {camp: (nume_fisier, bytes, content_type)}. Nu se reincearca
        automat: o comanda dubla e mai rea decat un esec."""
        boundary = "----fulfilo" + uuid.uuid4().hex
        body = bytearray()

        def part(name: str, value: str) -> None:
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))

        for name, value in flatten_form(fields):
            part(name, value)
        for name, (fname, data, ctype) in (files or {}).items():
            body.extend(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{fname}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
            )
            body.extend(data)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("utf-8"))
        req = urllib.request.Request(
            self.base_url + "/v1/orders",
            data=bytes(body),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "fulfilo-ha-addon/0.6",
            },
        )
        try:
            with self._open(req, timeout=max(self.timeout, 60)) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = ""
            try:
                detail = err.read().decode("utf-8", "replace")[:600]
            except Exception:  # noqa: BLE001
                pass
            if err.code == 401:
                raise FulfiloAuthError("Token Fulfilo invalid sau expirat (401)") from err
            if err.code == 429:
                raise RateLimited(60) from err
            raise FulfiloError(f"Fulfilo a refuzat comanda (HTTP {err.code}): {detail}") from err
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            raise FulfiloError(f"Cerere esuata la /v1/orders: {err}") from err
        return payload.get("data", payload) if isinstance(payload, dict) else {}


def flatten_form(fields: dict, prefix: str = "") -> list[tuple[str, str]]:
    """{'products': [{'sku': 'A'}]} -> [('products[0][sku]', 'A')]; valorile None se omit, bool -> 1/0."""
    out: list[tuple[str, str]] = []
    for key, value in fields.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if value is None:
            continue
        if isinstance(value, dict):
            out.extend(flatten_form(value, name))
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                if isinstance(item, (dict, list, tuple)):
                    out.extend(flatten_form({str(i): item}, name))
                elif item is not None:
                    out.append((f"{name}[{i}]", str(item)))
        elif isinstance(value, bool):
            out.append((name, "1" if value else "0"))
        else:
            out.append((name, str(value)))
    return out
