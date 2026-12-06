"""Setari: citite din /data/options.json (add-on HA) cu posibilitate de suprascriere prin variabile de mediu."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    api_token: str = ""
    base_url: str = "https://api.fulfilo.tech/api"
    order_poll_seconds: int = 120
    full_refresh_hours: int = 24
    subtract_reserved: bool = True
    exclude_skus: list[str] = field(default_factory=list)
    hide_out_of_stock: bool = False
    emag_enabled: bool = False
    emag_dry_run: bool = True
    emag_base_url: str = "https://marketplace-api.emag.ro/api-3"
    emag_username: str = ""
    emag_password: str = ""
    emag_warehouse_id: int = 1
    emag_stock_buffer: int = 0
    emag_sku_overrides: dict = field(default_factory=dict)
    emag_zero_guard: int = 2
    fulfilo_shop_id: str = ""
    fulfilo_order_status: str = "pre-confirmed"
    orders_days: int = 2
    awb_weight_kg: float = 1.0
    awb_courier_account_id: int = 0
    awb_locker_courier_account_id: int = 0
    awb_genius_courier_account_id: int = 0
    awb_sender_address_id: str = ""
    awb_sender_name: str = ""
    awb_sender_contact: str = ""
    awb_sender_phone: str = ""
    awb_sender_locality_id: int = 0
    awb_sender_street: str = ""
    awb_sender_zipcode: str = ""
    emag_allowed_ip: str = ""
    ip_check_minutes: int = 10
    log_level: str = "info"
    data_dir: str = "/data"
    port: int = 8099


def load_settings() -> Settings:
    opts: dict = {}
    path = os.environ.get("OPTIONS_PATH", "/data/options.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            opts = json.load(fh)

    s = Settings()
    s.api_token = os.environ.get("FULFILO_TOKEN") or opts.get("api_token") or s.api_token
    s.base_url = (os.environ.get("FULFILO_BASE_URL") or opts.get("base_url") or s.base_url).rstrip("/")
    s.order_poll_seconds = int(opts.get("order_poll_seconds", s.order_poll_seconds))
    s.full_refresh_hours = int(opts.get("full_refresh_hours", s.full_refresh_hours))
    s.subtract_reserved = bool(opts.get("subtract_reserved", s.subtract_reserved))
    raw_skus = opts.get("exclude_skus") or []
    if isinstance(raw_skus, str):  # tolerant: "SKU1, SKU2"
        raw_skus = raw_skus.split(",")
    s.exclude_skus = [str(x).strip() for x in raw_skus if str(x).strip()]
    s.hide_out_of_stock = bool(opts.get("hide_out_of_stock", s.hide_out_of_stock))
    s.emag_enabled = bool(opts.get("emag_enabled", s.emag_enabled))
    s.emag_dry_run = bool(opts.get("emag_dry_run", s.emag_dry_run))
    s.emag_base_url = str(opts.get("emag_base_url") or s.emag_base_url).rstrip("/")
    s.emag_username = str(os.environ.get("EMAG_USERNAME") or opts.get("emag_username") or "")
    s.emag_password = str(os.environ.get("EMAG_PASSWORD") or opts.get("emag_password") or "")
    s.emag_warehouse_id = int(opts.get("emag_warehouse_id", s.emag_warehouse_id))
    s.emag_stock_buffer = max(0, int(opts.get("emag_stock_buffer", s.emag_stock_buffer)))
    overrides: dict[str, int] = {}
    for item in opts.get("emag_sku_overrides") or []:  # "SKU_FULFILO=ID_OFERTA_EMAG"
        sku, _, oid = str(item).partition("=")
        if sku.strip() and oid.strip().isdigit():
            overrides[sku.strip().casefold()] = int(oid.strip())
    s.emag_sku_overrides = overrides
    s.emag_zero_guard = max(1, int(opts.get("emag_zero_guard", s.emag_zero_guard)))
    s.fulfilo_shop_id = str(opts.get("fulfilo_shop_id") or "").strip()
    st = str(opts.get("fulfilo_order_status") or s.fulfilo_order_status).strip()
    s.fulfilo_order_status = st if st in ("confirmed", "pre-confirmed", "new") else "pre-confirmed"
    s.orders_days = max(1, min(30, int(opts.get("orders_days", s.orders_days))))
    s.awb_weight_kg = max(0.1, float(opts.get("awb_weight_kg", s.awb_weight_kg)))
    s.awb_courier_account_id = int(opts.get("awb_courier_account_id") or 0)
    s.awb_locker_courier_account_id = int(opts.get("awb_locker_courier_account_id") or 0)
    s.awb_genius_courier_account_id = int(opts.get("awb_genius_courier_account_id") or 0)
    for key in ("awb_sender_address_id", "awb_sender_name", "awb_sender_contact", "awb_sender_phone", "awb_sender_street", "awb_sender_zipcode"):
        setattr(s, key, str(opts.get(key) or "").strip())
    s.awb_sender_locality_id = int(opts.get("awb_sender_locality_id") or 0)
    s.emag_allowed_ip = str(opts.get("emag_allowed_ip") or "").strip()
    s.ip_check_minutes = max(1, int(opts.get("ip_check_minutes", s.ip_check_minutes)))
    s.log_level = str(opts.get("log_level", s.log_level)).lower()
    s.data_dir = os.environ.get("DATA_DIR", s.data_dir)
    s.port = int(os.environ.get("PORT", s.port))
    return s
