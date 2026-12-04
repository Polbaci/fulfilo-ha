"""Calcule afisate: stoc disponibil, alerte de stoc mic, excluderi, totaluri."""
from __future__ import annotations

from typing import Iterable


def build_view(
    products: list[dict],
    subtract_reserved: bool = True,
    exclude_skus: Iterable[str] = (),
    hide_out_of_stock: bool = False,
) -> list[dict]:
    """Produsele afisate in UI, senzori si totaluri.

    - `exclude_skus`: SKU-uri ascunse complet (ex. ambalaje); comparatie fara diferenta intre litere mari/mici.
    - `hide_out_of_stock`: ascunde produsele cu stoc disponibil 0.
    Excluderea se aplica la afisare, nu la sincronizare, deci o schimbare de optiuni are efect imediat.
    """
    excluded = {s.strip().casefold() for s in exclude_skus if s and s.strip()}
    out = []
    for p in products:
        if (p.get("sku") or "").strip().casefold() in excluded:
            continue
        stock = p.get("stock", 0)
        reserved = p.get("reserved", 0)
        available = max(stock - reserved, 0) if subtract_reserved else stock
        alert = p.get("stock_alert", 0)
        out_of_stock = available <= 0
        if hide_out_of_stock and out_of_stock:
            continue
        low = (not out_of_stock) and alert > 0 and available <= alert
        out.append({**p, "available": available, "low_stock": low, "out_of_stock": out_of_stock})
    out.sort(key=lambda x: (x.get("name") or "").lower())
    return out


def totals(view: list[dict], hidden: int = 0) -> dict:
    return {
        "products": len(view),
        "total_stock": sum(p["stock"] for p in view),
        "total_available": sum(p["available"] for p in view),
        "low_stock": sum(1 for p in view if p["low_stock"]),
        "out_of_stock": sum(1 for p in view if p["out_of_stock"]),
        "hidden": hidden,
    }
