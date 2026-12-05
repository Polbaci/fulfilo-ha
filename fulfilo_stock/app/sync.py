"""Logica de sincronizare.

Regula ceruta: stocul se reimprospateaza cand apare o comanda noua in Fulfilo, iar daca nu apare
nicio comanda, cel putin o data la `full_refresh_hours` ore (implicit 24).

Detectia comenzilor noi: la fiecare `order_poll_seconds` se cere prima pagina din /v1/orders (cele mai
noi primele) si se compara id-urile cu cele deja vazute. O comanda e marcata "vazuta" abia dupa ce
reimprospatarea stocului a reusit, deci un esec nu pierde declansatorul.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from .fulfilo import FulfiloError, RateLimited

log = logging.getLogger("sync")


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()


class SyncService:
    def __init__(self, client, store, settings, sinks=None, clock=time.time):
        self.client = client
        self.store = store
        self.settings = settings
        self.sinks = list(sinks or [])
        self.clock = clock
        self._wake = threading.Event()
        self._manual = False
        self._manual_lock = threading.Lock()

    # --- pasi individuali
    def check_orders(self) -> list[str]:
        """Intoarce id-urile comenzilor nemaivazute. La prima rulare doar fixeaza punctul de pornire."""
        orders = self.client.latest_orders()
        ids = [str(o["id"]) for o in orders if o.get("id")]
        self.store.set_meta("last_order_check", self.clock())
        if not self.store.get_meta("orders_baselined"):
            self.store.add_seen_orders(ids)
            self.store.set_meta("orders_baselined", "1")
            return []
        seen = self.store.seen_order_ids()
        return [i for i in ids if i not in seen]

    def refresh_stock(self, reason: str, new_order_ids=()) -> int:
        products = self.client.products()
        if not products and self.store.get_products():
            raise FulfiloError("Fulfilo a returnat 0 produse; pastrez datele anterioare")
        self.store.replace_products(products)
        now = self.clock()
        self.store.set_meta("last_stock_sync", now)
        self.store.set_meta("last_reason", reason)
        self.store.set_meta("last_error", "")
        if new_order_ids:
            self.store.add_seen_orders(new_order_ids)
        self.store.log_sync(now, reason, len(products))
        log.info("Stoc reimprospatat (%s): %d produse", reason, len(products))
        for sink in self.sinks:
            if not sink.enabled:
                continue
            try:
                sink.push(products)
            except Exception:  # un sink defect nu trebuie sa strice afisarea stocului
                log.exception("Sink %s a esuat", sink.name)
        return len(products)

    def _set_error(self, message: str) -> None:
        self.store.set_meta("last_error", message)
        self.store.set_meta("last_error_at", self.clock())

    # --- un pas de planificare
    def tick(self, manual: bool = False) -> str | None:
        now = self.clock()
        last_sync = float(self.store.get_meta("last_stock_sync") or 0)

        new_ids: list[str] = []
        try:
            new_ids = self.check_orders()
        except RateLimited as err:
            self._set_error(str(err))
            raise
        except FulfiloError as err:
            self._set_error(str(err))
            log.warning("Verificarea comenzilor a esuat: %s", err)

        if manual:
            reason = "manual"
        elif new_ids:
            reason = "new_order"
        elif last_sync == 0:
            reason = "startup"
        elif now - last_sync >= self.settings.full_refresh_hours * 3600:
            reason = "daily"
        else:
            self._retry_sinks(now)
            return None

        try:
            self.refresh_stock(reason, new_ids)
        except RateLimited as err:
            self._set_error(str(err))
            raise
        except FulfiloError as err:
            self._set_error(str(err))
            log.warning("Reimprospatarea stocului a esuat (%s): %s", reason, err)
            return None
        return reason

    def _retry_sinks(self, now: float) -> None:
        """Reincearca trimiterea catre sink-urile care au esuat data trecuta, fara sa cerem din nou Fulfilo."""
        for sink in self.sinks:
            if sink.enabled and sink.needs_retry(now):
                try:
                    sink.push(self.store.get_products())
                except Exception:
                    log.exception("Reincercarea sink-ului %s a esuat", sink.name)

    def push_sinks(self) -> None:
        """Trimite acum stocul salvat catre toate sink-urile active (folosit de butonul din pagina web)."""
        products = self.store.get_products()
        for sink in self.sinks:
            if sink.enabled:
                sink.push(products)

    def sink(self, name: str):
        return next((s for s in self.sinks if s.name == name), None)

    # --- control extern
    def request_refresh(self) -> bool:
        """Cerere manuala (buton). Ignorata daca ultimul refresh a fost acum mai putin de 10s."""
        last = float(self.store.get_meta("last_stock_sync") or 0)
        if self.clock() - last < 10:
            return False
        with self._manual_lock:
            self._manual = True
        self._wake.set()
        return True

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            wait = max(30, int(self.settings.order_poll_seconds))
            if not self.client.token:
                self._set_error("api_token lipseste din configurarea add-on-ului")
                wait = 60
            else:
                with self._manual_lock:
                    manual, self._manual = self._manual, False
                try:
                    self.tick(manual=manual)
                except RateLimited as err:
                    wait = max(wait, err.retry_after)
                except Exception:
                    log.exception("Eroare neasteptata in planificator")
            self._wake.wait(wait)
            self._wake.clear()

    def status(self) -> dict:
        get = self.store.get_meta
        return {
            "last_stock_sync": _iso(float(get("last_stock_sync") or 0)),
            "last_reason": get("last_reason"),
            "last_order_check": _iso(float(get("last_order_check") or 0)),
            "last_error": get("last_error") or None,
            "last_error_at": _iso(float(get("last_error_at") or 0)),
            "order_poll_seconds": self.settings.order_poll_seconds,
            "full_refresh_hours": self.settings.full_refresh_hours,
            "token_configured": bool(self.client.token),
            "recent_syncs": [
                {"at": _iso(s["ts"]), "reason": s["reason"], "products": s["products"]}
                for s in self.store.recent_syncs(10)
            ],
        }
