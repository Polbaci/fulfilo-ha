"""Loc rezervat pentru sincronizarea stocului Fulfilo -> eMAG Marketplace.

Neimplementat intentionat. De facut cand va fi nevoie:
  1. mapare SKU Fulfilo -> identificatorul ofertei eMAG (tabel in SQLite sau fisier de config);
  2. credentiale eMAG in optiunile add-on-ului (nu in cod);
  3. apel catre endpoint-urile de actualizare stoc din API-ul eMAG Marketplace, in loturi;
  4. activarea prin `enabled = True` si inregistrarea sink-ului in main.py.

Inainte de asta merita verificat daca Fulfilo nu sincronizeaza deja stocul spre magazin:
ShopResource are campul `sync_stock`, iar ProductResource are `sync_stock`.
"""
from __future__ import annotations

from .base import StockSink


class EmagSink(StockSink):
    name = "emag"
    enabled = False

    def push(self, products: list[dict]) -> None:
        raise NotImplementedError("Sincronizarea eMAG nu este implementata inca")
