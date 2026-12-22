"""Decision cache: identical briefs within a TTL are answered from disk, not re-billed."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .sqlite_private import connect as private_connect

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
  key TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  body TEXT NOT NULL
);
"""


class DecisionCache:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._db(write=True) as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _db(self, *, write: bool = False):
        conn = private_connect(self.path, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
            if write:
                conn.commit()
        finally:
            conn.close()

    def get(self, key: str, ttl_s: float, now: float | None = None) -> dict | None:
        if ttl_s <= 0:
            return None
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
            row = conn.execute("SELECT ts, body FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        ts = float(row[0])
        if now < ts or now - ts > ttl_s:
            return None
        try:
            value = json.loads(row[1])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def put(self, key: str, value: dict, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        body = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with self._lock, self._db(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO cache (key, ts, body) VALUES (?, ?, ?)",
                         (key, now, body))

    def clear(self) -> int:
        with self._lock, self._db(write=True) as conn:
            count = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            conn.execute("DELETE FROM cache")
        return int(count)

    def prune(self, ttl_s: float, now: float | None = None) -> int:
        """Drop rows older than the TTL so the cache cannot grow without bound."""
        if ttl_s <= 0:
            return 0
        now = time.time() if now is None else float(now)
        with self._lock, self._db(write=True) as conn:
            cursor = conn.execute("DELETE FROM cache WHERE ts < ?", (now - float(ttl_s),))
            return int(cursor.rowcount or 0)

    def stats(self, now: float | None = None) -> dict:
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
            count, oldest, newest = conn.execute(
                "SELECT COUNT(*), MIN(ts), MAX(ts) FROM cache").fetchone()
        return {"entries": int(count),
                "oldest_age_s": None if oldest is None else int(now - float(oldest)),
                "newest_age_s": None if newest is None else int(now - float(newest))}
