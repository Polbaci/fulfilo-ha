"""Sincronizare stoc Fulfilo -> eMAG Marketplace, dupa SKU.

Cum functioneaza
- Ofertele se citesc din eMAG (/product_offer/read). Un produs Fulfilo se potriveste cu oferta eMAG al
  carei `part_number` este egal cu SKU-ul Fulfilo (fara diferenta intre litere mari/mici), sau cu id-ul
  dat explicit in `emag_sku_overrides` ("SKU=ID_OFERTA").
- Produsele care nu au pereche in eMAG sunt ignorate (nu se creeaza oferte) si apar in lista „fara pereche".
- Cantitatea trimisa = stoc disponibil din Fulfilo (cu aceleasi reguli ca in pagina: scade rezervatul daca
  `subtract_reserved`, SKU-urile excluse nu se trimit) minus `emag_stock_buffer`, limitata la 0..65535.
- Se trimite doar ce s-a schimbat: valoarea dorita difera de ultima valoare trimisa de noi. Daca nu avem
  inca o valoare trimisa pentru SKU, se compara cu stocul citit din eMAG. Astfel o comanda primita pe eMAG
  (care scade stocul acolo) nu este suprascrisa cu un stoc Fulfilo inca neactualizat.
- `emag_dry_run` (implicit true): doar calculeaza si arata planul, nu scrie nimic in eMAG.
- Protectie la zero: daca mai mult de `emag_zero_guard` produse ar trece deodata pe 0 din stoc pozitiv, zerourile
  nu se trimit (se raporteaza in `blocked_zero` si alerta); restul modificarilor se trimit normal. Butonul
  „Sincronizeaza tot" (cu confirmare) le poate trimite totusi.
- Esec (retea, 429, eroare eMAG): starea retine eroarea si se reincearca la ~10 minute.
"""
from __future__ import annotations

import json
import logging
import threading
import time

from ..emag_client import BATCH_SIZE, EmagClient, EmagError, EmagRateLimited
from ..views import build_view
from .base import StockSink

log = logging.getLogger("emag")

RETRY_SECONDS = 600
MAX_QTY = 65535


def _current_stock(offer: dict):
    """Stocul curent al ofertei, daca raspunsul eMAG il contine; altfel None."""
    stock = offer.get("stock")
    if isinstance(stock, list):
        vals = [s.get("value") for s in stock if isinstance(s, dict) and isinstance(s.get("value"), (int, float))]
        if vals:
            return int(sum(vals))
    elif isinstance(stock, (int, float)):
        return int(stock)
    general = offer.get("general_stock")
    if isinstance(general, (int, float)):
        return int(general)
    return None


class EmagSink(StockSink):
    name = "emag"

    def __init__(self, settings, store, client=None, clock=time.time):
        self.settings = settings
        self.store = store
        self.clock = clock
        self._client = client
        self._lock = threading.RLock()
        # True la pornire: prima verificare dupa restart ruleaza sincronizarea chiar daca stocul din Fulfilo
        # e deja proaspat (altfel, dupa activare, planul ar aparea abia la urmatoarea comanda sau zilnic)
        self._retry = True
        self._last_attempt = 0.0
        self._allow_zero = False  # o singura rulare: permite punerea pe 0 a mai multor produse (buton manual)

    # --- stare
    @property
    def enabled(self) -> bool:  # type: ignore[override]
        s = self.settings
        return bool(s.emag_enabled and s.emag_username and s.emag_password)

    def needs_retry(self, now: float) -> bool:
        return self._retry and now - self._last_attempt >= RETRY_SECONDS

    def client(self) -> EmagClient:
        if self._client is None:
            s = self.settings
            self._client = EmagClient(s.emag_base_url, s.emag_username, s.emag_password)
        return self._client

    def status(self) -> dict:
        raw = self.store.get_meta("emag_state")
        state = json.loads(raw) if raw else {}
        s = self.settings
        return {
            "enabled": self.enabled,
            "configured": bool(s.emag_username and s.emag_password),
            "dry_run": bool(s.emag_dry_run),
            "warehouse_id": s.emag_warehouse_id,
            "stock_buffer": s.emag_stock_buffer,
            **state,
        }

    def allow_zero_once(self) -> None:
        """Urmatoarea sincronizare ocoleste protectia la zero (confirmata de utilizator)."""
        self._allow_zero = True

    def reset_cache(self) -> None:
        """Uita ultimele valori trimise: urmatoarea rulare reconciliaza toate SKU-urile cu stocul din eMAG."""
        self.store.set_meta("emag_last_pushed", "{}")

    # --- sincronizare
    def push(self, products: list[dict]) -> None:
        with self._lock:
            self._last_attempt = self.clock()
            try:
                state = self._sync(products)
            except EmagError as err:
                log.warning("Sincronizarea eMAG a esuat: %s", err)
                self._save_state({"at": self.clock(), "error": str(err), "changes": [], "unmatched": [], "pushed": 0})
                self._retry = True
                return
            self._retry = bool(state.get("error"))
            self._save_state(state)

    def _save_state(self, state: dict) -> None:
        self.store.set_meta("emag_state", json.dumps(state))

    def _last_pushed(self) -> dict:
        raw = self.store.get_meta("emag_last_pushed")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _sync(self, products: list[dict]) -> dict:
        s = self.settings
        # fara hide_out_of_stock: un produs epuizat trebuie trimis ca 0, nu ignorat
        view = build_view(products, s.subtract_reserved, exclude_skus=s.exclude_skus)
        offers = self.client().read_offers()

        by_part: dict[str, dict] = {}
        by_id: dict[int, dict] = {}
        for o in offers:
            if isinstance(o.get("id"), int):
                by_id[o["id"]] = o
            pn = str(o.get("part_number") or "").strip().casefold()
            if pn:
                by_part.setdefault(pn, o)

        last = self._last_pushed()
        changes: list[dict] = []
        in_sync: list[tuple] = []  # (sku, id oferta, valoare) deja egale cu eMAG
        unmatched: list[str] = []
        ended: list[str] = []
        used_ids: set[int] = set()
        matched = 0
        for p in view:
            sku = p["sku"]
            if not sku:
                continue
            key = sku.strip().casefold()
            offer = by_id.get(s.emag_sku_overrides[key]) if key in s.emag_sku_overrides else by_part.get(key)
            if offer is None or not isinstance(offer.get("id"), int):
                unmatched.append(sku)
                continue
            used_ids.add(offer["id"])
            if offer.get("status") == 2:  # End of Life: nu mai are rost sa-i schimbam stocul
                ended.append(sku)
                continue
            matched += 1
            want = max(0, min(MAX_QTY, int(p["available"]) - s.emag_stock_buffer))
            prev = last.get(sku)
            if isinstance(prev, dict) and prev.get("id") == offer["id"]:
                ref = prev.get("v")
            else:
                ref = _current_stock(offer)
            if ref is None or ref != want:
                changes.append({"sku": sku, "name": p.get("name") or "", "id": offer["id"], "from": ref, "to": want})
            else:
                in_sync.append((sku, offer["id"], want))

        # Protectie la zero: daca mai mult de `emag_zero_guard` produse ar trece deodata pe 0 din stoc pozitiv,
        # cel mai probabil e o problema (Fulfilo gol/eroare), nu vanzari reale: nu trimitem zerourile, le raportam.
        zero = [c for c in changes if c["to"] == 0 and (c["from"] is None or c["from"] > 0)]
        blocked: list[dict] = []
        if len(zero) > s.emag_zero_guard and not self._allow_zero:
            blocked = zero
            changes = [c for c in changes if c not in zero]
            log.warning("Protectie la zero: %d produse ar fi trecut pe 0; nu se trimit", len(blocked))
        self._allow_zero = False

        state = {
            "blocked_zero": blocked,
            # stare per SKU: synced (egal cu eMAG) / pending (de trimis) / blocked (protectie la zero) / ended / unmatched
            "sku_status": {
                **{k: "unmatched" for k in unmatched},
                **{k: "ended" for k in ended},
                **{sku: "synced" for sku, _, _ in in_sync},
                **{c["sku"]: "pending" for c in changes},
                **{c["sku"]: "blocked" for c in blocked},
            },
            "at": self.clock(),
            "dry_run": bool(s.emag_dry_run),
            "offers_in_emag": len(offers),
            "matched": matched,
            "unmatched": unmatched,
            # oferte eMAG pe care nu le-a revendicat niciun SKU Fulfilo: ajuta la legarea manuala (emag_sku_overrides)
            "unmatched_offers": [
                {"id": o.get("id"), "part_number": o.get("part_number") or "", "name": o.get("name") or ""}
                for o in offers
                if o.get("id") not in used_ids
            ][:200],
            "ended": ended,
            "changes": changes,
            "pushed": 0,
            "failed": [],
            "error": None,
        }
        if s.emag_dry_run:
            return state

        # Valoarea de referinta pentru SKU-urile deja egale cu eMAG: fara ea, o scadere de stoc facuta pe eMAG
        # (comanda primita acolo) ar parea „diferenta" si am suprascrie-o cu valoarea veche din Fulfilo.
        for sku, oid, value in in_sync:
            last[sku] = {"id": oid, "v": value}
        if not changes:
            self.store.set_meta("emag_last_pushed", json.dumps(last))
            return state

        errors: list[str] = []
        pushed = 0
        for i in range(0, len(changes), BATCH_SIZE):
            batch = changes[i : i + BATCH_SIZE]
            done, failed, stop = self._push_batch(batch, errors)
            for c in done:
                last[c["sku"]] = {"id": c["id"], "v": c["to"]}
            pushed += len(done)
            for c in done:
                state["sku_status"][c["sku"]] = "synced"
            state["failed"].extend(f"{c['sku']}" for c in failed)
            if stop:
                break
        self.store.set_meta("emag_last_pushed", json.dumps(last))
        state["pushed"] = pushed
        state["error"] = "; ".join(dict.fromkeys(errors)) or None
        log.info("eMAG: %d trimise, %d esuate, %d fara pereche", pushed, len(state["failed"]), len(unmatched))
        return state

    def _payload(self, c: dict) -> dict:
        return {"id": c["id"], "stock": [{"warehouse_id": self.settings.emag_warehouse_id, "value": c["to"]}]}

    def _push_batch(self, batch: list[dict], errors: list[str]):
        """Trimite un lot; daca lotul esueaza, incearca fiecare oferta separat ca una gresita sa nu le blocheze pe celelalte."""
        try:
            self.client().save_stock([self._payload(c) for c in batch])
            return batch, [], False
        except EmagRateLimited as err:
            errors.append(str(err))
            return [], batch, True
        except EmagError as err:
            if len(batch) == 1:
                errors.append(f"{batch[0]['sku']}: {err}")
                return [], batch, False
        done: list[dict] = []
        failed: list[dict] = []
        for c in batch:
            try:
                self.client().save_stock([self._payload(c)])
                done.append(c)
            except EmagRateLimited as err:
                errors.append(str(err))
                failed.extend(x for x in batch if x not in done)
                return done, failed, True
            except EmagError as err:
                errors.append(f"{c['sku']}: {err}")
                failed.append(c)
        return done, failed, False
