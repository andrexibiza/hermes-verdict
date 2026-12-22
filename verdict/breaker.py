"""Circuit breaker: a provider that keeps failing is skipped for a cooldown period.

States per route: closed (normal), open (skipped until ``until``), half-open (cooldown
elapsed: exactly one trial call is let through; success closes the breaker, failure
re-opens it immediately for another cooldown).

The route state lives in a JSON file; the single-trial lease lives in a small SQLite table
next to it, claimed with one atomic upsert, so every caller that shares the profile — in this
process or another one, each with its own ``Breaker`` instance — sees the same lease and a
cooled-down route gets exactly one trial, not a stampede. A lease a crashed caller never
released expires after ``lease_s``.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_SCHEMA = "CREATE TABLE IF NOT EXISTS leases (route TEXT PRIMARY KEY, until REAL NOT NULL)"


class Breaker:
    def __init__(self, path: str | Path, *, failures: int = 3, cooldown_s: float = 60.0,
                 now=time.time, lease_s: float = 30.0, lease_path: str | Path | None = None):
        self.path = Path(path)
        self.threshold = max(1, int(failures))
        self.cooldown_s = float(cooldown_s)
        self.lease_s = float(lease_s)
        self._now = now
        self._lock = threading.Lock()
        self._trial: set[str] = set()  # in-memory fallback when the lease table is unavailable
        self.lease_path = Path(lease_path) if lease_path is not None else self.path.with_suffix(".leases.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        # A unique temp file per writer: two processes never clobber each other's half-written state.
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                             prefix=self.path.name + ".", suffix=".tmp", delete=False) as handle:
                tmp = Path(handle.name)
                json.dump(data, handle, ensure_ascii=True, sort_keys=True)
            tmp.chmod(0o600)
            os.replace(tmp, self.path)
        except OSError as exc:  # the breaker must never break a call
            logger.debug("verdict breaker: could not save: %s", exc)
            if tmp is not None and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    @contextmanager
    def _leases(self):
        conn = sqlite3.connect(self.lease_path, timeout=5, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            yield conn
        finally:
            conn.close()

    def _claim_trial(self, name: str, now: float) -> bool:
        """Atomically take the half-open trial for *name*; False when another caller holds it."""
        try:
            with self._leases() as conn:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute(
                    "INSERT INTO leases (route, until) VALUES (?, ?) "
                    "ON CONFLICT(route) DO UPDATE SET until = excluded.until WHERE leases.until <= ?",
                    (name, now + self.lease_s, now))
                conn.execute("COMMIT")
                return int(cursor.rowcount or 0) == 1
        except Exception as exc:
            logger.warning("verdict breaker: trial lease unavailable, falling back to this process (%s)", exc)
            if name not in self._trial:
                self._trial.add(name)
                return True
            return False

    def _release_trial(self, name: str) -> None:
        self._trial.discard(name)
        try:
            with self._leases() as conn:
                conn.execute("DELETE FROM leases WHERE route = ?", (name,))
        except Exception as exc:
            logger.debug("verdict breaker: could not release the trial lease: %s", exc)

    def is_open(self, name: str) -> bool:
        """True when the route must be skipped. A cooled-down route admits one trial."""
        with self._lock:
            entry = self._load().get(name)
            if not isinstance(entry, dict):
                return False
            until = float(entry.get("until") or 0.0)
            if until <= 0.0:
                return False
            now = float(self._now())
            if until > now:
                return True
            # Cooldown elapsed (half-open): exactly one caller, across every process sharing
            # the profile, gets the trial call.
            return not self._claim_trial(name, now)

    def fail(self, name: str) -> None:
        with self._lock:
            self._release_trial(name)
            data = self._load()
            raw = data.get(name)
            entry = raw if isinstance(raw, dict) else {}
            until = float(entry.get("until") or 0.0)
            now = float(self._now())
            if until > 0.0:
                # A call failed while the breaker was open or half-open (a failed trial):
                # re-open immediately for another cooldown, whatever the failure count.
                data[name] = {"fails": 0, "until": now + self.cooldown_s}
                self._save(data)
                return
            fails = int(entry.get("fails") or 0) + 1
            if fails >= self.threshold:
                data[name] = {"fails": 0, "until": now + self.cooldown_s}
            else:
                data[name] = {"fails": fails, "until": 0.0}
            self._save(data)

    def success(self, name: str) -> None:
        with self._lock:
            self._release_trial(name)
            data = self._load()
            if name in data:
                del data[name]
                self._save(data)

    def snapshot(self) -> dict:
        with self._lock:
            data = self._load()
        now = float(self._now())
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
