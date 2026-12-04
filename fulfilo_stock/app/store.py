"""Stocare locala SQLite: produse, comenzi deja vazute, meta si jurnal de sincronizari."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (sku TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen_orders (id TEXT PRIMARY KEY, seen_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, reason TEXT NOT NULL, products INTEGER NOT NULL
);
"""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)

    # --- produse
    def replace_products(self, items: list[dict]) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM products")
            self._db.executemany(
                "INSERT OR REPLACE INTO products (sku, data) VALUES (?, ?)",
                [(p["sku"] or str(p.get("id")), json.dumps(p)) for p in items],
            )

    def get_products(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM products").fetchall()
        return [json.loads(r[0]) for r in rows]

    # --- meta
    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))

    # --- comenzi vazute
    def seen_order_ids(self) -> set[str]:
        with self._lock:
            rows = self._db.execute("SELECT id FROM seen_orders").fetchall()
        return {r[0] for r in rows}

    def add_seen_orders(self, ids, keep: int = 2000) -> None:
        now = time.time()
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR IGNORE INTO seen_orders (id, seen_at) VALUES (?, ?)", [(str(i), now) for i in ids]
            )
            self._db.execute(
                "DELETE FROM seen_orders WHERE rowid NOT IN "
                "(SELECT rowid FROM seen_orders ORDER BY rowid DESC LIMIT ?)",
                (keep,),
            )

    # --- jurnal
    def log_sync(self, ts: float, reason: str, products: int, keep: int = 100) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO sync_log (ts, reason, products) VALUES (?, ?, ?)", (ts, reason, products))
            self._db.execute(
                "DELETE FROM sync_log WHERE id NOT IN (SELECT id FROM sync_log ORDER BY id DESC LIMIT ?)", (keep,)
            )

    def recent_syncs(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, reason, products FROM sync_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{"ts": r[0], "reason": r[1], "products": r[2]} for r in rows]
