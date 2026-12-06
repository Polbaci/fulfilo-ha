"""Supraveghere IP public fata de IP-ul permis in eMAG (fara cereri catre eMAG). Publica starea in Home Assistant.

Entitati create prin Supervisor API (au nevoie de `homeassistant_api: true`):
- binary_sensor.fulfilo_emag_problem : on cand eMAG refuza accesul sau IP-ul nu mai e cel permis
- sensor.fulfilo_public_ip           : IP-ul public curent
Problema = IP-ul public difera de `emag_allowed_ip` (sau, daca nu e setat, de primul IP vazut).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request

log = logging.getLogger("watch")

IP_SOURCES = ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com")
_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
SUPERVISOR_STATES = "http://supervisor/core/api/states/"


def fetch_public_ip(opener=urllib.request.urlopen, sources=IP_SOURCES) -> str | None:
    for url in sources:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fulfilo-ha-addon"})
            with opener(req, timeout=10) as resp:
                text = resp.read().decode("utf-8", "replace").strip()
            if _IPV4.match(text):
                return text
        except Exception as err:  # noqa: BLE001 - o sursa cazuta nu trebuie sa opreasca verificarea
            log.debug("IP public indisponibil de la %s: %s", url, err)
    return None


class AccessWatcher:
    def __init__(self, settings, store, ip_fetcher=fetch_public_ip, publisher=None, clock=time.time):
        self.settings = settings
        self.store = store
        self._ip_fetcher = ip_fetcher
        self._publisher = publisher if publisher is not None else self._publish_to_ha
        self.clock = clock
        self._token = os.environ.get("SUPERVISOR_TOKEN", "")
        self._opener = urllib.request.urlopen


    # --- verificare (doar IP; nu se face nicio cerere catre eMAG)
    def check(self) -> dict:
        s = self.settings
        ip = self._ip_fetcher()
        prev = self._state()
        if ip is None:  # nu s-a putut afla IP-ul: pastram starea anterioara, nu alertam degeaba
            state = dict(prev) if prev else {"ip": None, "allowed_ip": s.emag_allowed_ip or None, "problem": False, "detail": "", "ip_changed": False, "last_ok_ip": None, "access": "unknown"}
            state["at"] = self.clock()
            state["detail"] = state.get("detail") or ""
            self.store.set_meta("access_state", json.dumps(state))
            return state
        # IP-ul de referinta: cel permis in eMAG (setat de tine) sau, daca nu e setat, primul IP vazut
        ref = s.emag_allowed_ip or prev.get("baseline_ip") or ip
        problem = ip != ref
        detail = f"IP-ul public este {ip}, dar in eMAG e permis {ref}. Adauga {ip} in eMAG (Contul meu > Detalii tehnice > Adauga IP nou)." if problem else ""
        state = {
            "at": self.clock(),
            "ip": ip,
            "allowed_ip": s.emag_allowed_ip or None,
            "baseline_ip": None if s.emag_allowed_ip else ref,
            "last_ok_ip": ref,
            "ip_changed": problem,
            "access": "denied" if problem else "ok",
            "problem": problem,
            "detail": detail,
        }
        self.store.set_meta("access_state", json.dumps(state))
        return state

    def _state(self) -> dict:
        raw = self.store.get_meta("access_state")
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {}

    def status(self) -> dict:
        return self._state()

    # --- publicare in Home Assistant
    def publish(self, state: dict) -> None:
        try:
            self._publisher(state)
        except Exception as err:  # noqa: BLE001
            log.debug("Nu pot publica in Home Assistant: %s", err)

    def _publish_to_ha(self, state: dict) -> None:
        if not self._token:
            return
        problem = {
            "state": "on" if state["problem"] else "off",
            "attributes": {
                "friendly_name": "eMAG: problema de acces",
                "device_class": "problem",
                "icon": "mdi:alert-octagon" if state["problem"] else "mdi:shield-check",
                "public_ip": state["ip"],
                "allowed_ip": state["allowed_ip"],
                "last_ok_ip": state["last_ok_ip"],
                "ip_changed": state["ip_changed"],
                "access": state["access"],
                "detail": state["detail"],
            },
        }
        ip = {
            "state": state["ip"] or "unknown",
            "attributes": {"friendly_name": "IP public (Fulfilo Stock)", "icon": "mdi:ip-network"},
        }
        blocked = self._blocked_zero()
        zero = {
            "state": "on" if blocked else "off",
            "attributes": {
                "friendly_name": "eMAG: protectie la zero activa",
                "device_class": "problem",
                "icon": "mdi:shield-alert" if blocked else "mdi:shield-check",
                "blocked_count": len(blocked),
                "blocked": [f"{b.get('sku')} ({b.get('from')} -> 0)" for b in blocked][:30],
            },
        }
        for entity, body in (
            ("binary_sensor.fulfilo_emag_problem", problem),
            ("sensor.fulfilo_public_ip", ip),
            ("binary_sensor.fulfilo_emag_zero_guard", zero),
        ):
            req = urllib.request.Request(
                SUPERVISOR_STATES + entity,
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            )
            self._opener(req, timeout=10).read()

    def _blocked_zero(self) -> list:
        raw = self.store.get_meta("emag_state")
        try:
            return (json.loads(raw) if raw else {}).get("blocked_zero") or []
        except ValueError:
            return []

    # --- bucla
    def run_forever(self, stop: threading.Event) -> None:
        every = max(60, int(self.settings.ip_check_minutes) * 60)
        state, next_check = None, 0.0
        while not stop.is_set():
            try:
                if state is None or self.clock() >= next_check:
                    state = self.check()
                    next_check = self.clock() + every
                    if state["problem"]:
                        log.warning("Acces eMAG: PROBLEMA - %s", state["detail"])
                self.publish(state)  # reimprospatat la 60s: entitatile din API-ul de stari dispar la restart HA
            except Exception:  # noqa: BLE001
                log.exception("Eroare in supravegherea accesului eMAG")
            stop.wait(60)
