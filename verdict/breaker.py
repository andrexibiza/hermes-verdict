"""Circuit breaker: a provider that keeps failing is skipped for a cooldown period.

States per route: closed (normal), open (skipped until ``until``), half-open (cooldown
elapsed: exactly one trial call is let through; success closes the breaker, failure
re-opens it immediately for another cooldown).

All state — failure counts, ``until`` and the single-trial lease — lives in one small
SQLite database next to the breaker path, mutated in ``BEGIN IMMEDIATE`` transactions.
Every caller sharing the profile (in this process or another, each with its own
``Breaker``) therefore sees the same state and cannot lose failure updates or stampede
a half-open route. A lease a crashed caller never released expires after ``lease_s``.
A pre-SQLite ``breaker.json`` is imported once and set aside.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .sqlite_private import connect as private_connect

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS leases (
  route TEXT PRIMARY KEY,
  until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
  route TEXT PRIMARY KEY,
  fails INTEGER NOT NULL DEFAULT 0,
  until REAL NOT NULL DEFAULT 0
);
"""


class Breaker:
    def __init__(self, path: str | Path, *, failures: int = 3, cooldown_s: float = 60.0,
                 now=time.time, lease_s: float = 30.0, lease_path: str | Path | None = None):
        self.path = Path(path)
        self.threshold = max(1, int(failures))
        self.cooldown_s = float(cooldown_s)
        self.lease_s = float(lease_s)
        self._now = now
        self._lock = threading.Lock()
        self._trial: set[str] = set()   # in-memory fallback when the database is unavailable
        self._memory: dict[str, dict] = {}  # in-memory fallback state for the same case
        self.lease_path = Path(lease_path) if lease_path is not None else self.path.with_suffix(".leases.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate_legacy()

    @contextmanager
    def _db(self, *, immediate: bool = False):
        conn = private_connect(self.lease_path, timeout=5, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            if immediate:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if immediate and conn.in_transaction:
                conn.execute("COMMIT")
        except BaseException:
            if immediate and conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            raise
        finally:
            conn.close()

    def _migrate_legacy(self) -> None:
        """Import a pre-SQLite breaker.json once, then set it aside; corrupt files are ignored."""
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        try:
            with self._db(immediate=True) as conn:
                if conn.execute("SELECT COUNT(*) FROM state").fetchone()[0] == 0:
                    for name, entry in data.items():
                        if not isinstance(entry, dict):
                            continue
                        try:
                            fails = max(0, int(entry.get("fails") or 0))
                            until = float(entry.get("until") or 0.0)
                        except (TypeError, ValueError):
                            continue
                        if not math.isfinite(until):
                            continue
                        if fails or until:
                            conn.execute(
                                "INSERT OR REPLACE INTO state (route, fails, until) VALUES (?, ?, ?)",
                                (str(name), fails, until))
        except Exception as exc:
            logger.warning("verdict breaker: legacy state import skipped: %s", exc)
            return
        try:
            self.path.replace(self.path.with_name(self.path.name + ".migrated"))
        except OSError as exc:
            logger.debug("verdict breaker: could not set aside %s: %s", self.path, exc)

    def _fallback_open(self, name: str, now: float) -> bool:
        entry = self._memory.get(name)
        if not isinstance(entry, dict):
            return False
        until = float(entry.get("until") or 0.0)
        if until <= 0.0:
            return False
        if until > now:
            return True
        if name not in self._trial:
            self._trial.add(name)
            return False
        return True

    def _fallback_fail(self, name: str, now: float) -> None:
        entry = self._memory.get(name) if isinstance(self._memory.get(name), dict) else {}
        until = float(entry.get("until") or 0.0)
        fails = int(entry.get("fails") or 0)
        if until > 0.0:
            self._memory[name] = {"fails": 0, "until": now + self.cooldown_s}
            return
        fails += 1
        if fails >= self.threshold:
            self._memory[name] = {"fails": 0, "until": now + self.cooldown_s}
        else:
            self._memory[name] = {"fails": fails, "until": 0.0}

    def is_open(self, name: str) -> bool:
        """True when the route must be skipped. A cooled-down route admits one trial."""
        now = float(self._now())
        with self._lock:
            try:
                with self._db(immediate=True) as conn:
                    row = conn.execute(
                        "SELECT fails, until FROM state WHERE route = ?", (name,)).fetchone()
                    if row is None:
                        return False
                    until = float(row[1] or 0.0)
                    if until <= 0.0:
                        return False
                    if until > now:
                        return True
                    # Cooldown elapsed (half-open): exactly one caller, across every process
                    # sharing the profile, gets the trial call.
                    cursor = conn.execute(
                        "INSERT INTO leases (route, until) VALUES (?, ?) "
                        "ON CONFLICT(route) DO UPDATE SET until = excluded.until "
                        "WHERE leases.until <= ?",
                        (name, now + self.lease_s, now))
                    return int(cursor.rowcount or 0) != 1
            except Exception as exc:
                logger.warning("verdict breaker: state database unavailable, falling back to this process (%s)", exc)
                return self._fallback_open(name, now)

    def fail(self, name: str) -> None:
        now = float(self._now())
        with self._lock:
            self._trial.discard(name)
            try:
                with self._db(immediate=True) as conn:
                    conn.execute("DELETE FROM leases WHERE route = ?", (name,))
                    row = conn.execute(
                        "SELECT fails, until FROM state WHERE route = ?", (name,)).fetchone()
                    fails = int(row[0] or 0) if row is not None else 0
                    until = float(row[1] or 0.0) if row is not None else 0.0
                    if until > 0.0:
                        # A call failed while the breaker was open or half-open (a failed
                        # trial): re-open immediately for another cooldown.
                        fails, until = 0, now + self.cooldown_s
                    else:
                        fails += 1
                        if fails >= self.threshold:
                            fails, until = 0, now + self.cooldown_s
                        else:
                            until = 0.0
                    conn.execute(
                        "INSERT INTO state (route, fails, until) VALUES (?, ?, ?) "
                        "ON CONFLICT(route) DO UPDATE SET fails = excluded.fails, until = excluded.until",
                        (name, fails, until))
                self._memory.pop(name, None)
            except Exception as exc:
                logger.warning("verdict breaker: state database unavailable, keeping state in this process (%s)", exc)
                self._fallback_fail(name, now)

    def success(self, name: str) -> None:
        with self._lock:
            self._trial.discard(name)
            try:
                with self._db(immediate=True) as conn:
                    conn.execute("DELETE FROM leases WHERE route = ?", (name,))
                    conn.execute("DELETE FROM state WHERE route = ?", (name,))
                self._memory.pop(name, None)
            except Exception as exc:
                logger.warning("verdict breaker: state database unavailable, keeping state in this process (%s)", exc)
                self._memory.pop(name, None)

    def snapshot(self) -> dict:
        now = float(self._now())
        with self._lock:
            try:
                with self._db() as conn:
                    rows = conn.execute("SELECT route, fails, until FROM state").fetchall()
                data = {str(name): {"fails": int(fails or 0), "until": float(until or 0.0)}
                        for name, fails, until in rows}
            except Exception as exc:
                logger.warning("verdict breaker: state database unavailable, using this process state (%s)", exc)
                data = dict(self._memory)
        out = {}
        for name, entry in data.items():
            if not isinstance(entry, dict):
                continue
            until = float(entry.get("until") or 0.0)
            out[name] = {"fails": int(entry.get("fails") or 0),
                         "open": until > now,
                         "half_open": 0.0 < until <= now,
                         "open_for_s": max(0, int(until - now))}
        return out
