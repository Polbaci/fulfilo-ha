"""Calcule afisate: stoc disponibil, alerte de stoc mic, totaluri."""
from __future__ import annotations


def build_view(products: list[dict], subtract_reserved: bool = True) -> list[dict]:
    out = []
    for p in products:
        stock = p.get("stock", 0)
        reserved = p.get("reserved", 0)
        available = max(stock - reserved, 0) if subtract_reserved else stock
        alert = p.get("stock_alert", 0)
        out_of_stock = available <= 0
        low = (not out_of_stock) and alert > 0 and available <= alert
        out.append({**p, "available": available, "low_stock": low, "out_of_stock": out_of_stock})
    out.sort(key=lambda x: (x.get("name") or "").lower())
    return out


def totals(view: list[dict]) -> dict:
    return {
        "products": len(view),
        "total_stock": sum(p["stock"] for p in view),
        "total_available": sum(p["available"] for p in view),
        "low_stock": sum(1 for p in view if p["low_stock"]),
        "out_of_stock": sum(1 for p in view if p["out_of_stock"]),
    }
