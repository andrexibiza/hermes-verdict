"""Purse: spend caps with pre-authorization holds and rolling windows.

Before a request is sent the gate reserves its estimated cost as a hold. When the real
usage comes back the hold is settled into an entry with the actual cost; a failed request
releases its hold. Cap checks and the hold insert happen inside one ``BEGIN IMMEDIATE``
transaction, so concurrent callers -- in this process or another one sharing the same
database file -- cannot race past a cap. Holds carry a timestamp and can be reaped when
a caller died between reserve and release.

Every entry and hold carries the call's tag, so a cap can be scoped to one kind of call
(``daily:sweep``) while the global windows keep applying to everything.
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
from .sqlite_private import connect as private_connect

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
  ok INTEGER NOT NULL DEFAULT 1,
  tag TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS entries_ts ON entries(ts);
CREATE TABLE IF NOT EXISTS holds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  usd REAL NOT NULL,
  tag TEXT NOT NULL DEFAULT ''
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
            # Databases created before tags existed gain the column in place.
            for table in ("entries", "holds"):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "tag" not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN tag TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS entries_tag_ts ON entries(tag, ts)")
            conn.execute("CREATE INDEX IF NOT EXISTS holds_tag_ts ON holds(tag, ts)")

    @contextmanager
    def _db(self, *, immediate: bool = False):
        conn = private_connect(self.path, timeout=10, isolation_level=None)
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
    def _sum(conn, since: float | None = None, tag: str = "") -> float:
        clauses, args = [], []
        if since is not None:
            clauses.append("ts >= ?")
            args.append(since)
        if tag:
            clauses.append("tag = ?")
            args.append(tag)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        entries = conn.execute(f"SELECT COALESCE(SUM(usd), 0) FROM entries{where}", args).fetchone()[0]
        holds = conn.execute(f"SELECT COALESCE(SUM(usd), 0) FROM holds{where}", args).fetchone()[0]
        return float(entries) + float(holds)

    def reserve(self, estimate_usd: float, *, caps: Mapping[str, float],
                utc_offset_hours: int = 0, now: float | None = None, tag: str = "") -> int:
        """Check every enabled cap, then record a hold. Returns the hold id.

        Cap keys are a window (``per_call``, ``hourly``, ``daily``, ``monthly``, ``total``) or
        ``<window>:<tag>`` for a cap that applies only to calls with that tag.
        """
        estimate = max(0.0, float(estimate_usd))
        tag = str(tag or "")
        per_call = float(caps.get("per_call", -1))
        if per_call >= 0 and estimate > per_call:
            raise BudgetError(f"estimated ${estimate:.6f} exceeds the per-call cap ${per_call:.6f}")
        now = time.time() if now is None else float(now)
        starts = {"hourly": now - 3600.0, "daily": day_start(now, utc_offset_hours),
                  "monthly": month_start(now, utc_offset_hours), "total": None}
        labels = {"hourly": "this hour", "daily": "today", "monthly": "this month", "total": "all time"}
        checks: list[tuple[str, float, str]] = [(window, float(caps.get(window, -1)), "") for window in WINDOWS]
        for key, value in caps.items():
            window, _, cap_tag = str(key).partition(":")
            if cap_tag and cap_tag == tag and window in starts:
                checks.append((window, float(value), tag))
        with self._lock, self._db(immediate=True) as conn:
            # A caller that died between reserve and settle/release must not hold its
            # estimate against the caps forever: reap stale holds first, in the same
            # transaction as the cap check.
            conn.execute("DELETE FROM holds WHERE ts < ?", (now - self.hold_ttl_s,))
            for window, cap, cap_tag in checks:
                if cap < 0:
                    continue
                spent = self._sum(conn, starts[window], cap_tag)
                if spent + estimate > cap:
                    scope = f" for tag {cap_tag}" if cap_tag else ""
                    raise BudgetError(
                        f"${spent + estimate:.4f} would exceed the {window} cap ${cap:.4f} "
                        f"({labels[window]}){scope}")
            cursor = conn.execute("INSERT INTO holds (ts, usd, tag) VALUES (?, ?, ?)", (now, estimate, tag))
            hold_id = cursor.lastrowid
            if hold_id is None:  # pragma: no cover - sqlite always sets it for INSERT
                raise BudgetError("could not record a spend hold")
            return int(hold_id)

    def settle(self, hold_id: int, *, provider: str, model: str, recipe: str, usd: float,
               tokens_in: int = 0, tokens_out: int = 0, latency_ms: int = 0,
               ok: bool = True, now: float | None = None, tag: str = "") -> None:
        now = time.time() if now is None else float(now)
        with self._lock, self._db(immediate=True) as conn:
            # One transaction: a concurrent reserve between the two writes would undercount
            # spend, and a crash between them would drop the entry while the hold is gone.
            conn.execute("DELETE FROM holds WHERE id = ?", (int(hold_id),))
            conn.execute(
                "INSERT INTO entries (ts, provider, model, recipe, usd, tokens_in, tokens_out, latency_ms, ok, tag) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (now, provider, model, recipe, float(usd), int(tokens_in or 0), int(tokens_out or 0),
                 int(latency_ms or 0), 1 if ok else 0, str(tag or "")))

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
