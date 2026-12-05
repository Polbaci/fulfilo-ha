"""Interfata pentru destinatii de stoc (ex. eMAG). SyncService apeleaza push() dupa fiecare refresh reusit."""
from __future__ import annotations


class StockSink:
    name = "sink"
    enabled = False

    def push(self, products: list[dict]) -> None:
        """Trimite lista normalizata de produse (sku, stock, reserved, ...) catre destinatie."""
        raise NotImplementedError

    def needs_retry(self, now: float) -> bool:
        """True daca ultima trimitere a esuat si a trecut destul timp pentru o noua incercare."""
        return False
