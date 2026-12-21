"""Purse: spend caps with pre-authorization holds and rolling windows.

Before a request is sent the gate reserves its estimated cost as a hold. When the real
usage comes back the hold is settled into an entry with the actual cost; a failed request
releases its hold. Cap checks and the hold insert happen inside one ``BEGIN IMMEDIATE``
transaction, so concurrent callers -- in this process or another one sharing the same
database file -- cannot race past a cap. Holds carry a timestamp and can be reaped when
a caller died between reserve and release.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping

from .errors import BudgetError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  recipe TEXT NOT NULL DEFAULT '',
  usd REAL NOT NULL DEFAULT 0,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  ok INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS entries_ts ON entries(ts);
CREATE TABLE IF NOT EXISTS holds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS holds_ts ON holds(ts);
"""

WINDOWS = ("hourly", "daily", "monthly", "total")
DEFAULT_HOLD_TTL_S = 300.0


def _tz(offset_hours: int) -> timezone:
    return timezone(timedelta(hours=int(offset_hours)))


def day_start(now: float, utc_offset_hours: int = 0) -> float:
    tz = _tz(utc_offset_hours)
    moment = datetime.fromtimestamp(now, tz)
    return datetime(moment.year, moment.month, moment.day, tzinfo=tz).timestamp()


def month_start(now: float, utc_offset_hours: int = 0) -> float:
    tz = _tz(utc_offset_hours)
    moment = datetime.fromtimestamp(now, tz)
    return datetime(moment.year, moment.month, 1, tzinfo=tz).timestamp()


class Purse:
    def __init__(self, path: str | Path, *, hold_ttl_s: float = DEFAULT_HOLD_TTL_S):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.hold_ttl_s = float(hold_ttl_s)
        self._lock = threading.Lock()
        with self._db() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _db(self, *, immediate: bool = False):
        is_new = not self.path.exists()
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        if is_new:
            # Spend data stays private to the profile user.
            self.path.chmod(0o600)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            if immediate:
                # One writer at a time across every connection and process: the cap
                # check and the hold insert become a single atomic step.
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if immediate:
                conn.execute("COMMIT")
        except BaseException:
            if immediate and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @staticmethod
    def _sum(conn, since: float | None = None) -> float:
        where = " WHERE ts >= ?" if since is not None else ""
        args = (since,) if since is not None else ()
        entries = conn.execute(f"SELECT COALESCE(SUM(usd), 0) FROM entries{where}", args).fetchone()[0]
        holds = conn.execute(f"SELECT COALESCE(SUM(usd), 0) FROM holds{where}", args).fetchone()[0]
        return float(entries) + float(holds)

    def reserve(self, estimate_usd: float, *, caps: Mapping[str, float],
                utc_offset_hours: int = 0, now: float | None = None) -> int:
        """Check every enabled cap, then record a hold. Returns the hold id."""
        estimate = max(0.0, float(estimate_usd))
        per_call = float(caps.get("per_call", -1))
        if per_call >= 0 and estimate > per_call:
            raise BudgetError(f"estimated ${estimate:.6f} exceeds the per-call cap ${per_call:.6f}")
        now = time.time() if now is None else float(now)
        starts = {"hourly": now - 3600.0, "daily": day_start(now, utc_offset_hours),
                  "monthly": month_start(now, utc_offset_hours), "total": None}
        labels = {"hourly": "this hour", "daily": "today", "monthly": "this month", "total": "all time"}
        with self._lock, self._db(immediate=True) as conn:
            for window in WINDOWS:
                cap = float(caps.get(window, -1))
                if cap < 0:
                    continue
                spent = self._sum(conn, starts[window])
                if spent + estimate > cap:
                    raise BudgetError(
                        f"${spent + estimate:.4f} would exceed the {window} cap ${cap:.4f} ({labels[window]})")
            cursor = conn.execute("INSERT INTO holds (ts, usd) VALUES (?, ?)", (now, estimate))
            hold_id = cursor.lastrowid
            if hold_id is None:  # pragma: no cover - sqlite always sets it for INSERT
                raise BudgetError("could not record a spend hold")
            return int(hold_id)

    def settle(self, hold_id: int, *, provider: str, model: str, recipe: str, usd: float,
               tokens_in: int = 0, tokens_out: int = 0, latency_ms: int = 0,
               ok: bool = True, now: float | None = None) -> None:
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
            conn.execute("DELETE FROM holds WHERE id = ?", (int(hold_id),))
            conn.execute(
                "INSERT INTO entries (ts, provider, model, recipe, usd, tokens_in, tokens_out, latency_ms, ok) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (now, provider, model, recipe, float(usd), int(tokens_in or 0), int(tokens_out or 0),
                 int(latency_ms or 0), 1 if ok else 0))

    def release(self, hold_id: int) -> None:
        with self._lock, self._db() as conn:
            conn.execute("DELETE FROM holds WHERE id = ?", (int(hold_id),))

    def reap(self, *, now: float | None = None, older_than_s: float | None = None) -> int:
        """Delete holds older than the TTL (a caller died before settle/release)."""
        now = time.time() if now is None else float(now)
        age = self.hold_ttl_s if older_than_s is None else float(older_than_s)
        with self._lock, self._db() as conn:
            cursor = conn.execute("DELETE FROM holds WHERE ts < ?", (now - age,))
            return int(cursor.rowcount or 0)

    def spend(self, *, now: float | None = None, utc_offset_hours: int = 0) -> dict:
        now = time.time() if now is None else float(now)
        with self._lock, self._db() as conn:
            calls = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            holds = conn.execute("SELECT COUNT(*) FROM holds").fetchone()[0]
            return {
                "hour_usd": self._sum(conn, now - 3600.0),
                "today_usd": self._sum(conn, day_start(now, utc_offset_hours)),
                "month_usd": self._sum(conn, month_start(now, utc_offset_hours)),
                "total_usd": self._sum(conn),
                "calls": int(calls),
                "open_holds": int(holds),
            }

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock, self._db() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM entries ORDER BY ts DESC, id DESC LIMIT ?",
                                (int(limit),)).fetchall()
        return [dict(row) for row in rows]
