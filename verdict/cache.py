"""Decision cache: identical briefs within a TTL are answered from disk, not re-billed."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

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
        with self._db() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _db(self):
        is_new = not self.path.exists()
        conn = sqlite3.connect(self.path, timeout=10)
        if is_new:
            # The cache holds prompt-derived answers; keep it private to the profile user.
            self.path.chmod(0o600)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def get(self, key: str, ttl_s: float, now: float | None = None) -> dict | None:
        if ttl_s <= 0:
            return None
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
            row = conn.execute("SELECT ts, body FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None or now - float(row[0]) > ttl_s:
            return None
        try:
            value = json.loads(row[1])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def put(self, key: str, value: dict, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        body = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self._lock, self._db() as conn:
            conn.execute("INSERT OR REPLACE INTO cache (key, ts, body) VALUES (?, ?, ?)",
                         (key, now, body))

    def clear(self) -> int:
        with self._lock, self._db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            conn.execute("DELETE FROM cache")
        return int(count)

    def prune(self, ttl_s: float, now: float | None = None) -> int:
        """Drop rows older than the TTL so the cache cannot grow without bound."""
        if ttl_s <= 0:
            return 0
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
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
