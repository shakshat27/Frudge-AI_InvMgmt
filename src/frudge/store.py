"""SQLite persistence. One connection per Store; safe to share across threads with the lock."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .reconcile import Event, Item

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  location TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  images TEXT NOT NULL,
  detections TEXT NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER
);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL,
  location TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'gone')),
  quantity REAL NOT NULL,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  stage TEXT NOT NULL,
  category TEXT NOT NULL,
  history TEXT NOT NULL,
  misses INTEGER NOT NULL,
  sightings INTEGER NOT NULL,
  UNIQUE (key, location)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scan_id INTEGER REFERENCES scans(id) ON DELETE SET NULL,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  key TEXT NOT NULL,
  location TEXT NOT NULL,
  detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS par (
  key TEXT PRIMARY KEY,
  quantity REAL NOT NULL CHECK (quantity > 0)
);
"""


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Autocommit mode: transactions are opened explicitly in tx().
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.lock = threading.RLock()  # held for each database step
        self.scan_lock = threading.Lock()  # held for a whole scan, model call included

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    # ---------------------------------------------------------------- items

    @staticmethod
    def _item(r: sqlite3.Row) -> Item:
        return Item(
            id=r["id"],
            key=r["key"],
            location=r["location"],
            status=r["status"],
            quantity=r["quantity"],
            first_seen=_dt(r["first_seen"]),
            last_seen=_dt(r["last_seen"]),
            expires_at=_dt(r["expires_at"]),
            stage=r["stage"],
            category=r["category"],
            history=json.loads(r["history"]),
            misses=r["misses"],
            sightings=r["sightings"],
        )

    def items(self, location: str | None = None, include_gone: bool = True) -> list[Item]:
        sql = "SELECT * FROM items WHERE 1=1"
        args: list = []
        if location:
            sql += " AND location = ?"
            args.append(location)
        if not include_gone:
            sql += " AND status != 'gone'"
        with self.lock:
            return [self._item(r) for r in self.conn.execute(sql + " ORDER BY expires_at", args)]

    def get_item(self, item_id: int) -> Item | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return self._item(r) if r else None

    def _upsert(self, c: sqlite3.Connection, i: Item) -> None:
        values = (
            i.key, i.location, i.status, i.quantity, i.first_seen.isoformat(), i.last_seen.isoformat(),
            i.expires_at.isoformat(), i.stage, i.category, json.dumps(i.history), i.misses, i.sightings,
        )
        c.execute(
            """INSERT INTO items (key, location, status, quantity, first_seen, last_seen, expires_at, stage,
                                  category, history, misses, sightings)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (key, location) DO UPDATE SET
                 status = excluded.status, quantity = excluded.quantity, first_seen = excluded.first_seen,
                 last_seen = excluded.last_seen, expires_at = excluded.expires_at, stage = excluded.stage,
                 category = excluded.category, history = excluded.history, misses = excluded.misses,
                 sightings = excluded.sightings""",
            values,
        )

    def record_scan(
        self,
        at: datetime,
        location: str,
        provider: str,
        model: str,
        images: list[str],
        detections: list[dict],
        kept: list[Item],
        events: list[Event],
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> int:
        """Store the scan, the new item state for its location and the events, atomically."""
        with self.tx() as c:
            scan_id = c.execute(
                "INSERT INTO scans (at, location, provider, model, images, detections, input_tokens, output_tokens)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (at.isoformat(), location, provider, model, json.dumps(images), json.dumps(detections),
                 input_tokens, output_tokens),
            ).lastrowid
            keep = {i.key for i in kept if i.location == location}
            for r in c.execute("SELECT key FROM items WHERE location = ?", (location,)).fetchall():
                if r["key"] not in keep:
                    c.execute("DELETE FROM items WHERE key = ? AND location = ?", (r["key"], location))
            for i in kept:
                if i.location == location:
                    self._upsert(c, i)
            for e in events:
                c.execute(
                    "INSERT INTO events (scan_id, at, kind, key, location, detail) VALUES (?, ?, ?, ?, ?, ?)",
                    (scan_id, at.isoformat(), e.kind, e.key, e.location, e.detail),
                )
        return int(scan_id)

    def correct_item(self, item: Item, at: datetime, detail: str) -> None:
        """A manual correction by the user. Overrides what the scans said."""
        with self.tx() as c:
            self._upsert(c, item)
            c.execute(
                "INSERT INTO events (scan_id, at, kind, key, location, detail) VALUES (NULL, ?, 'manual', ?, ?, ?)",
                (at.isoformat(), item.key, item.location, detail),
            )

    # ---------------------------------------------------------------- scans, events, par

    def scans(self, limit: int = 20) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [
            {**dict(r), "images": json.loads(r["images"]), "detections": json.loads(r["detections"])} for r in rows
        ]

    def events(self, limit: int = 50) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def last_event_id(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    def edited_since(self, event_id: int, location: str) -> set[str]:
        """Foods the user changed by hand after the given event."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT DISTINCT key FROM events WHERE id > ? AND kind = 'manual' AND location = ?", (event_id, location)
            ).fetchall()
        return {r["key"] for r in rows}

    def par(self) -> dict[str, float]:
        with self.lock:
            return {r["key"]: r["quantity"] for r in self.conn.execute("SELECT * FROM par ORDER BY key")}

    def set_par(self, levels: dict[str, float]) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM par")
            for k, q in levels.items():
                c.execute("INSERT INTO par (key, quantity) VALUES (?, ?)", (k, q))
