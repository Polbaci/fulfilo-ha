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
    s.log_level = str(opts.get("log_level", s.log_level)).lower()
    s.data_dir = os.environ.get("DATA_DIR", s.data_dir)
    s.port = int(os.environ.get("PORT", s.port))
    return s
