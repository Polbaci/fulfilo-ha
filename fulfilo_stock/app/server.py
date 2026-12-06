"""Server HTTP mic: interfata web (ingress) + API folosit de integrarea Home Assistant."""
from __future__ import annotations

import json
import logging
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .views import build_view, totals

log = logging.getLogger("server")
_WEB_DIR = os.path.join(os.path.dirname(__file__), "web")


def make_handler(service, store, settings, watcher=None, orders=None):
    with open(os.path.join(_WEB_DIR, "index.html"), "rb") as fh:
        index_html = fh.read()

    class Handler(BaseHTTPRequestHandler):
        server_version = "FulfiloStock/0.1"

        def log_message(self, fmt, *args):  # zgomot redus in jurnalul add-on-ului
            log.debug("%s - %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

        def _path(self) -> str:
            path = re.sub(r"/+", "/", urlparse(self.path).path)
            return path.rstrip("/") or "/"

        def _order_id(self) -> int:
            try:
                return int(parse_qs(urlparse(self.path).query).get("id", [""])[0])
            except ValueError:
                raise ValueError("id comanda invalid") from None

        def _orders(self, fn) -> None:
            if orders is None or not (settings.emag_username and settings.emag_password):
                self._json({"error": "Completeaza emag_username si emag_password in configurarea add-on-ului"}, 400)
                return
            try:
                self._json(fn())
            except ValueError as err:
                self._json({"error": str(err)}, 400)
            except Exception as err:  # noqa: BLE001 - eMAG/Fulfilo: mesajul ajunge la utilizator
                log.warning("Comenzi eMAG: %s", err)
                self._json({"error": str(err)}, 502)

        def do_GET(self):
            path = self._path()
            if path in ("/", "/index.html"):
                self._send(200, index_html, "text/html; charset=utf-8")
            elif path == "/api/health":
                self._json({"ok": True})
            elif path == "/api/stock":
                stored = store.get_products()
                view = build_view(
                    stored,
                    settings.subtract_reserved,
                    exclude_skus=settings.exclude_skus,
                    hide_out_of_stock=settings.hide_out_of_stock,
                )
                status = service.status()
                sink = service.sink("emag")
                if sink and sink.enabled:
                    st = sink.status().get("sku_status") or {}
                    view = [{**p, "emag": st.get(p["sku"])} for p in view]
                self._json(
                    {
                        "updated_at": status["last_stock_sync"],
                        "totals": totals(view, hidden=len(stored) - len(view)),
                        "products": view,
                        "status": status,
                    }
                )
            elif path == "/api/status":
                self._json(service.status())
            elif path == "/api/emag":
                sink = service.sink("emag")
                self._json(sink.status() if sink else {"enabled": False, "configured": False})
            elif path == "/api/orders":
                self._orders(lambda: orders.list_orders())
            elif path == "/api/orders/raw":
                self._orders(lambda: orders.raw(self._order_id()))
            elif path == "/api/awb/context":
                self._orders(lambda: orders.context())
            elif path == "/api/orders/preview":
                self._orders(lambda: orders.preview(self._order_id()))
            elif path == "/api/access":
                self._json(watcher.status() if watcher else {})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            path = self._path()
            if path == "/api/refresh":
                self._json({"accepted": service.request_refresh()})
            elif path == "/api/orders/import":
                q = parse_qs(urlparse(self.path).query)
                length = int(self.headers.get("Content-Length") or 0)
                pdf = self.rfile.read(length) if 0 < length <= 11 * 1024 * 1024 else None
                number = (q.get("awb_number", [""])[0] or "").strip()[:255]
                self._orders(lambda: orders.import_order(
                    self._order_id(), generate_awb="awb=1" in self.path, awb_number=number, awb_pdf=pdf,
                    replace="replace=1" in self.path))
            elif path == "/api/emag/sync":
                sink = service.sink("emag")
                if not sink or not sink.enabled:
                    self._json({"error": "sincronizarea eMAG este dezactivata sau neconfigurata"}, 400)
                else:
                    if "force=1" in self.path:
                        sink.allow_zero_once()
                    sink.reset_cache()  # reconciliaza toate SKU-urile cu stocul real din eMAG
                    service.push_sinks()
                    self._json(sink.status())
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(service, store, settings, watcher=None, orders=None) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("0.0.0.0", settings.port), make_handler(service, store, settings, watcher, orders))
    log.info("Server pornit pe portul %d", settings.port)
    return httpd
