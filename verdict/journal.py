"""Decision journal: an append-only record of every decision, plus operator outcomes.

Records carry the rule trace so `explain` can show why a verdict was reached, and can be
marked `upheld` or `overturned` so `stats` can report agreement. Writing never raises into
a gate.

Storage is one SQLite file (mode 0600) with indexes on time and on `state_hash`, so
`explain`, lookups by state hash and the aggregates stay fast as the journal grows. A
legacy `journal.jsonl` / `outcomes.jsonl` pair is imported once on first open.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .policy import AllOf, AnyOf, AtLeast, AtMost, Not
from .sqlite_private import connect as private_connect

logger = logging.getLogger(__name__)

OUTCOMES = ("upheld", "overturned")

_COLUMNS = ("id", "ts", "recipe", "tag", "verdict", "rule", "because", "trace", "answers",
            "repairs", "context", "state_hash", "provider", "model", "usd", "latency_ms",
            "cached", "state_chars", "attempts")
_JSON_COLUMNS = ("trace", "answers", "repairs", "context", "attempts")
_OBJECT_COLUMNS = ("answers", "context")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  recipe TEXT NOT NULL DEFAULT '',
  tag TEXT NOT NULL DEFAULT '',
  verdict TEXT NOT NULL DEFAULT '',
  rule TEXT NOT NULL DEFAULT '',
  because TEXT NOT NULL DEFAULT '',
  trace TEXT NOT NULL DEFAULT '[]',
  answers TEXT NOT NULL DEFAULT '{}',
  repairs TEXT NOT NULL DEFAULT '[]',
  context TEXT NOT NULL DEFAULT '{}',
  state_hash TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  usd REAL NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  cached INTEGER NOT NULL DEFAULT 0,
  state_chars INTEGER NOT NULL DEFAULT 0,
  attempts TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS decisions_ts ON decisions(ts);
CREATE INDEX IF NOT EXISTS decisions_state_hash ON decisions(state_hash);
CREATE TABLE IF NOT EXISTS outcomes (
  rowid INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL,
  outcome TEXT NOT NULL,
  choice TEXT,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS outcomes_id ON outcomes(id);
"""


def _dump(value, fallback: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return fallback


def _load(text, fallback):
    try:
        value = json.loads(text) if text else fallback
    except ValueError:
        return fallback
    return value if value is not None else fallback


def _row_from_sqlite(row: sqlite3.Row) -> dict:
    out = {key: row[key] for key in _COLUMNS}
    for key in _JSON_COLUMNS:
        out[key] = _load(out[key], {} if key in _OBJECT_COLUMNS else [])
    out["cached"] = bool(out["cached"])
    return out


def _read_jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, int(round(fraction * (len(sorted_values) - 1)))))
    return float(sorted_values[index])


def _driver_sides(cond, matched: bool = True) -> list[tuple[str, str]]:
    """(key, 'high' | 'low') for every numeric leaf the matched condition actually acted on.

    An ``at_least`` that matched acted on a high answer; an ``at_most`` on a low one. A
    ``not`` inverts the side, an ``all`` means every leaf matched, and an ``any`` with several
    branches does not say which one fired, so it contributes nothing.
    """
    if isinstance(cond, AtLeast):
        return [(cond.key, "high" if matched else "low")]
    if isinstance(cond, AtMost):
        return [(cond.key, "low" if matched else "high")]
    if isinstance(cond, AllOf):
        return [side for part in cond.parts for side in _driver_sides(part, matched)]
    if isinstance(cond, AnyOf):
        return _driver_sides(cond.parts[0], matched) if len(cond.parts) == 1 else []
    if isinstance(cond, Not):
        return _driver_sides(cond.part, not matched)
    return []


def _targets(recipe, row: dict, upheld: bool) -> dict[str, float]:
    """What each noul answer that drove the verdict should have been, given the outcome.

    Only the rule the journal names as having fired is consulted; a default verdict had no
    rule, so nothing drove it. The side that fired was right when the decision was upheld
    and wrong when it was overturned.
    """
    if recipe is None or recipe.policy is None:
        return {}
    rule_name = str(row.get("rule") or "")
    if not rule_name or rule_name == "default":
        return {}
    rule = next((item for item in (*recipe.policy.rules, *recipe.policy.guards) if item.name == rule_name),
                None)
    if rule is None:
        return {}
    questions = recipe.questions
    targets: dict[str, float] = {}
    for key, side in _driver_sides(rule.when):
        question = questions.get(key)
        if question is None or question.kind != "noul":
            continue  # a score or choice answer is not a probability to calibrate
        targets[key] = 1.0 if (side == "high") == upheld else 0.0
    return targets


class Journal:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db_path = self.path if self.path.suffix == ".sqlite" else self.path.with_suffix(".sqlite")
        self._lock = threading.Lock()
        self._migrate_legacy()
        with self._db() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _db(self):
        conn = private_connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
        finally:
            conn.close()

    def _migrate_legacy(self) -> None:
        """Import a pre-SQLite journal.jsonl / outcomes.jsonl pair once, then set them aside.

        The pair is looked up next to the database (the runtime opens ``journal.sqlite``;
        the legacy files sit in the same directory), or at ``self.path`` itself when a
        caller constructs the journal on the legacy file.
        """
        legacy = self.path if self.path.suffix == ".jsonl" else self.db_path.with_name("journal.jsonl")
        if not legacy.exists():
            return
        rows = _read_jsonl(legacy)
        outcomes = _read_jsonl(legacy.with_name("outcomes.jsonl"))
        try:
            with self._db() as conn:
                conn.executescript(_SCHEMA)
                if conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]:
                    return  # an earlier open already imported it
                for row in rows:
                    decision_id = str(row.get("id") or "d-" + secrets.token_hex(4))
                    self._insert(conn, decision_id, row)
                for row in outcomes:
                    if row.get("id") and row.get("outcome") in OUTCOMES:
                        conn.execute("INSERT INTO outcomes (id, outcome, choice, ts) VALUES (?, ?, ?, ?)",
                                     (str(row["id"]), str(row["outcome"]), None, float(row.get("ts") or 0.0)))
        except Exception as exc:  # a broken legacy file must not block the journal
            logger.warning("verdict journal: legacy import skipped: %s", exc)
            return
        for name in (legacy, legacy.with_name("outcomes.jsonl")):
            if name.exists():
                try:
                    name.replace(name.with_name(name.name + ".migrated"))
                except OSError as exc:
                    logger.debug("verdict journal: could not set aside %s: %s", name, exc)

    @staticmethod
    def _insert(conn, decision_id: str, row: dict, *, replace: bool = True) -> None:
        record = {key: row.get(key) for key in _COLUMNS}
        record["id"] = decision_id
        record["ts"] = float(record.get("ts") or time.time())
        for key in _JSON_COLUMNS:
            record[key] = _dump(record[key], "{}" if key in _OBJECT_COLUMNS else "[]")
        record["cached"] = 1 if record.get("cached") else 0
        record["usd"] = float(record.get("usd") or 0.0)
        record["latency_ms"] = int(record.get("latency_ms") or 0)
        record["state_chars"] = int(record.get("state_chars") or 0)
        for key in ("recipe", "tag", "verdict", "rule", "because", "state_hash", "provider", "model"):
            record[key] = "" if record.get(key) is None else str(record[key])
        columns = ", ".join(_COLUMNS)
        marks = ", ".join("?" for _ in _COLUMNS)
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        conn.execute(f"{verb} INTO decisions ({columns}) VALUES ({marks})",
                     tuple(record[key] for key in _COLUMNS))

    def record(self, row: dict) -> str:
        """Append a decision under a fresh id; a colliding id is regenerated, never replaced."""
        for _ in range(5):
            decision_id = "d-" + secrets.token_hex(8)
            try:
                with self._lock, self._db() as conn:
                    self._insert(conn, decision_id, {**row, "ts": time.time()}, replace=False)
                return decision_id
            except sqlite3.IntegrityError:
                continue  # 64-bit id already taken: draw again
            except Exception as exc:  # journaling must never break a gate
                logger.debug("verdict journal: could not write: %s", exc)
                return decision_id
        logger.warning("verdict journal: could not find a free decision id; row not written")
        return ""

    def rows(self) -> list[dict]:
        with self._db() as conn:
            return [_row_from_sqlite(row) for row in
                    conn.execute("SELECT * FROM decisions ORDER BY ts, rowid").fetchall()]

    def tail(self, limit: int = 20) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM decisions ORDER BY ts DESC, rowid DESC LIMIT ?",
                                (max(1, int(limit)),)).fetchall()
        return [_row_from_sqlite(row) for row in reversed(rows)]

    def find(self, decision_id: str) -> dict | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM decisions WHERE id = ?", (str(decision_id),)).fetchone()
        return _row_from_sqlite(row) if row is not None else None

    def find_by_state_hash(self, state_hash: str) -> dict | None:
        """The newest decision for a state hash (the gate hashes the redacted state)."""
        key = str(state_hash or "").strip()
        if not key:
            return None
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM decisions WHERE state_hash = ? ORDER BY ts DESC, rowid DESC LIMIT 1",
                (key,)).fetchone()
        return _row_from_sqlite(row) if row is not None else None

    def outcomes(self) -> dict[str, str]:
        return {decision_id: entry["outcome"] for decision_id, entry in self.outcome_rows().items()}

    def outcome_rows(self) -> dict[str, dict]:
        """Latest outcome per decision: {id: {"outcome": ..., "choice": ...}} (last write wins)."""
        result: dict[str, dict] = {}
        with self._db() as conn:
            rows = conn.execute(
                "SELECT o.id, o.outcome, o.choice FROM outcomes o JOIN "
                "(SELECT id, MAX(rowid) AS last FROM outcomes GROUP BY id) m ON o.rowid = m.last").fetchall()
        for row in rows:
            if row["outcome"] in OUTCOMES:
                choice = None if row["choice"] is None else str(row["choice"])
                result[str(row["id"])] = {"outcome": str(row["outcome"]), "choice": choice}
        return result

    def mark(self, decision_id: str, outcome: str, *, choice: str | None = None) -> bool:
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}")
        if self.find(decision_id) is None:
            return False
        try:
            with self._lock, self._db() as conn:
                conn.execute("INSERT INTO outcomes (id, outcome, choice, ts) VALUES (?, ?, ?, ?)",
                             (str(decision_id), outcome, choice, time.time()))
        except Exception as exc:
            logger.debug("verdict journal: could not write outcome: %s", exc)
            return False
        return True

    def prune(self, keep: int) -> int:
        """Keep the newest *keep* rows (0 = disabled); removed rows are archived first.

        The removed rows are appended to ``<name>.pruned.jsonl`` (mode 0600) next to the
        database before the delete, so pruning never loses the history in one step. If the
        archive cannot be written nothing is deleted.
        """
        if keep is None or int(keep) <= 0:
            return 0
        keep = int(keep)
        with self._lock, self._db() as conn:
            doomed = [row["id"] for row in conn.execute(
                "SELECT id FROM decisions ORDER BY ts DESC, rowid DESC LIMIT -1 OFFSET ?", (keep,)).fetchall()]
            if not doomed:
                return 0
            marks = ",".join("?" for _ in doomed)
            removed = [_row_from_sqlite(row) for row in conn.execute(
                f"SELECT * FROM decisions WHERE id IN ({marks}) ORDER BY ts, rowid", doomed).fetchall()]
            # The human outcomes of the removed decisions are archived with them: they are the
            # scarcest data in the journal and calibration over the archive needs them.
            graded = [dict(row) for row in conn.execute(
                f"SELECT id, outcome, choice, ts FROM outcomes WHERE id IN ({marks}) ORDER BY rowid", doomed).fetchall()]
            archive = self.db_path.with_name(self.db_path.stem + ".pruned.jsonl")
            try:
                fd = os.open(archive, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as handle:
                    for row in removed:
                        handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                    for row in graded:
                        handle.write(json.dumps({"kind": "outcome", **row}, ensure_ascii=False, default=str) + "\n")
            except OSError as exc:
                # No archive, no delete: the rows and their outcomes stay in the database.
                logger.warning("verdict journal: prune skipped, could not archive: %s", exc)
                return 0
            conn.execute(f"DELETE FROM decisions WHERE id IN ({marks})", doomed)
            conn.execute(f"DELETE FROM outcomes WHERE id IN ({marks})", doomed)
            return len(doomed)

    def calibration(self, recipes: dict | None = None) -> dict:
        """Score the answers that drove each verdict against the outcome of that verdict.

        Only decisions with a recorded ``upheld``/``overturned`` outcome count, and only the
        noul answers in the matched rule's condition are scored: the rule fired because those
        answers were on one side of a threshold, so an upheld decision means that side was
        right and an overturned one means it was wrong. Sibling questions, score answers and
        default verdicts did not drive anything and are not scored. ``recipes`` supplies
        user-defined recipes by name (the CLI passes the recipes file); built-ins are found
        by name. Reports overall and per-question reliability bins, per-recipe and per-route
        accuracy, and advisory suggestions drawn from the graded history.
        """
        from .recipes import get as get_recipe
        outcomes = self.outcomes()
        known: dict[str, object] = {}

        def _recipe(name: str):
            if name not in known:
                found = (recipes or {}).get(name)
                known[name] = found if found is not None else get_recipe(name)
            return known[name]

        samples: list[tuple[str, float, float]] = []
        recipes_table: dict[str, dict] = {}
        routes: dict[str, dict] = {}
        graded_ids: set[str] = set()
        for row in self.rows():
            decision_id = row.get("id")
            outcome = outcomes.get(str(decision_id))
            if outcome not in OUTCOMES:
                continue
            graded_ids.add(str(decision_id))
            recipe_name = str(row.get("recipe") or "manual")
            targets = _targets(_recipe(recipe_name), row, outcome == "upheld")
            entry = recipes_table.setdefault(recipe_name, {"graded": 0, "upheld": 0, "overturned": 0,
                                                           "samples": 0, "brier_sum": 0.0})
            entry["graded"] += 1
            entry[outcome] += 1
            route = f"{row.get('provider') or '-'}:{row.get('model') or '-'}"
            route_entry = routes.setdefault(route, {"graded": 0, "upheld": 0, "overturned": 0,
                                                    "samples": 0, "brier_sum": 0.0})
            route_entry["graded"] += 1
            route_entry[outcome] += 1
            for qid, value in (row.get("answers") or {}).items():
                target = targets.get(qid)
                if target is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if not 0.0 <= float(value) <= 1.0:
                    continue
                samples.append((str(qid), float(value), float(target)))
                entry["samples"] += 1
                entry["brier_sum"] += (float(value) - target) ** 2
                route_entry["samples"] += 1
                route_entry["brier_sum"] += (float(value) - target) ** 2

        def _finish(table: dict[str, dict]) -> None:
            for item in table.values():
                item["uphold_rate"] = (round(item["upheld"] / item["graded"], 3)
                                       if item["graded"] else None)
                item["brier"] = (round(item["brier_sum"] / item["samples"], 4)
                                 if item["samples"] else None)
                item.pop("brier_sum", None)

        _finish(recipes_table)
        _finish(routes)
        per_question: dict[str, dict] = {}
        bins = {f"{low / 10:.1f}-{(low + 1) / 10:.1f}": {"n": 0, "sum_p": 0.0, "sum_y": 0.0}
                for low in range(10)}
        for qid, p, y in samples:
            entry = per_question.setdefault(qid, {"n": 0, "brier_sum": 0.0, "sum_p": 0.0,
                                                  "sum_y": 0.0, "p_upheld": [], "p_overturned": [],
                                                  "bins": {}})
            entry["n"] += 1
            entry["brier_sum"] += (p - y) ** 2
            entry["sum_p"] += p
            entry["sum_y"] += y
            entry["p_upheld" if y else "p_overturned"].append(p)
            name = f"{min(9, int(p * 10)) / 10:.1f}-{(min(9, int(p * 10)) + 1) / 10:.1f}"
            bucket = bins[name]
            bucket["n"] += 1
            bucket["sum_p"] += p
            bucket["sum_y"] += y
            qbin = entry["bins"].setdefault(name, {"n": 0, "sum_p": 0.0, "sum_y": 0.0})
            qbin["n"] += 1
            qbin["sum_p"] += p
            qbin["sum_y"] += y
        for entry in per_question.values():
            n = entry["n"]
            up, down = entry.pop("p_upheld"), entry.pop("p_overturned")
            qbins = entry.pop("bins")
            entry["brier"] = round(entry.pop("brier_sum") / n, 4)
            entry["mean_p"] = round(entry["sum_p"] / n, 3)
            entry["observed"] = round(entry["sum_y"] / n, 3)
            entry["mean_p_upheld"] = round(sum(up) / len(up), 3) if up else None
            entry["mean_p_overturned"] = round(sum(down) / len(down), 3) if down else None
            entry.pop("sum_p")
            entry.pop("sum_y")
            entry["reliability"] = {
                name: {"n": b["n"],
                       "mean_p": round(b["sum_p"] / b["n"], 3),
                       "observed": round(b["sum_y"] / b["n"], 3)}
                for name, b in qbins.items() if b["n"]}
        reliability = {name: {"n": b["n"],
                              "mean_p": round(b["sum_p"] / b["n"], 3) if b["n"] else None,
                              "observed": round(b["sum_y"] / b["n"], 3) if b["n"] else None}
                       for name, b in bins.items() if b["n"]}
        suggestions: list[str] = []
        for qid, entry in sorted(per_question.items()):
            n = entry["n"]
            if n >= 4 and abs(entry["mean_p"] - entry["observed"]) >= 0.2:
                direction = "overconfident" if entry["mean_p"] > entry["observed"] else "underconfident"
                suggestions.append(
                    f"{qid}: mean answer {entry['mean_p']:.2f} vs observed {entry['observed']:.2f} "
                    f"over {n} graded decisions ({direction})")
            up, down = entry["mean_p_upheld"], entry["mean_p_overturned"]
            if n >= 4 and up is not None and down is not None:
                if down >= 0.7 and down - up >= 0.2:
                    suggestions.append(
                        f"{qid}: overturned decisions scored higher ({down:.2f}) than upheld "
                        f"({up:.2f}); check whether the rule using it fires late")
                elif up <= 0.3 and up + 0.2 <= down:
                    suggestions.append(
                        f"{qid}: upheld decisions scored lower ({up:.2f}) than overturned "
                        f"({down:.2f}); check whether the rule using it fires early")
        for recipe, entry in sorted(recipes_table.items()):
            if (entry["graded"] >= 4 and entry["uphold_rate"] is not None
                    and entry["uphold_rate"] < 0.6):
                suggestions.append(
                    f"{recipe}: {entry['upheld']}/{entry['graded']} graded decisions upheld "
                    f"({entry['uphold_rate']:.0%}); review its thresholds")
        total = sum(e["brier"] * e["n"] for e in per_question.values())
        count = sum(e["n"] for e in per_question.values())
        return {"graded_decisions": len(graded_ids),
                "samples": count,
                "brier": round(total / count, 4) if count else None,
                "note": ("scored the answers that drove the verdict (the matched rule's noul "
                         "conditions); other answers, score questions and default verdicts are "
                         "not scored"),
                "per_recipe": dict(sorted(recipes_table.items())),
                "per_question": dict(sorted(per_question.items())),
                "by_route": dict(sorted(routes.items())),
                "reliability": reliability,
                "suggestions": suggestions[:12]}

    def tune(self, recipe_name: str = "approval", *, recipes: dict | None = None) -> dict:
        """Replay a recipe's thresholds over its human-resolved decisions (see `tuning`)."""
        from .tuning import tune
        return tune(self, recipe_name, recipes=recipes)

    def stats(self) -> dict:
        rows = self.rows()
        verdicts: dict[str, int] = {}
        rules: dict[str, int] = {}
        cached = 0
        total_usd = 0.0
        latencies: list[float] = []
        for row in rows:
            verdict = row.get("verdict")
            if verdict:
                verdicts[str(verdict)] = verdicts.get(str(verdict), 0) + 1
            rule = row.get("rule")
            if rule:
                rules[str(rule)] = rules.get(str(rule), 0) + 1
            if row.get("cached"):
                cached += 1
            total_usd += float(row.get("usd") or 0.0)
            latencies.append(float(row.get("latency_ms") or 0.0))
        latencies.sort()
        outcomes = self.outcomes()
        upheld = sum(1 for value in outcomes.values() if value == "upheld")
        overturned = sum(1 for value in outcomes.values() if value == "overturned")
        graded = upheld + overturned
        by_verdict_outcome: dict[str, dict[str, int]] = {}
        for row in rows:
            decision_id = row.get("id")
            verdict = row.get("verdict")
            if not decision_id or not verdict or decision_id not in outcomes:
                continue
            bucket = by_verdict_outcome.setdefault(str(verdict), {"upheld": 0, "overturned": 0})
            bucket[outcomes[decision_id]] += 1
        return {
            "decisions": len(rows),
            "cached": cached,
            "usd_total": round(total_usd, 6),
            "by_verdict": verdicts,
            "by_rule": rules,
            "latency_p50_ms": _percentile(latencies, 0.50),
            "latency_p95_ms": _percentile(latencies, 0.95),
            "outcomes": {"upheld": upheld, "overturned": overturned},
            "outcome_by_verdict": by_verdict_outcome,
            "uphold_rate": (upheld / graded) if graded else None,
        }

    def _outcome_records(self) -> list[dict]:
        """Latest outcome per decision with its timestamp (for recent/trend views)."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT o.id, o.outcome, o.choice, o.ts FROM outcomes o JOIN "
                "(SELECT id, MAX(rowid) AS last FROM outcomes GROUP BY id) m ON o.rowid = m.last"
            ).fetchall()
        return [
            {"id": str(row["id"]), "outcome": str(row["outcome"]),
             "choice": None if row["choice"] is None else str(row["choice"]),
             "ts": float(row["ts"] or 0.0)}
            for row in rows if row["outcome"] in OUTCOMES
        ]

    def overview(self, *, hours: float = 24.0, now: float | None = None) -> dict:
        """Recent activity for status/dashboard views: per gate/recipe counts, spend and
        outcome accuracy. ``hours`` defaults to the last day; outcomes use their mark time."""
        now = time.time() if now is None else float(now)
        window_hours = max(0.0, float(hours))
        cutoff = now - window_hours * 3600.0
        rows = self.rows()
        by_recipe: dict[str, dict] = {}
        by_tag: dict[str, dict] = {}
        window_verdicts: dict[str, int] = {}
        recent_decisions = 0
        recent_cached = 0
        recent_usd = 0.0
        total_usd = 0.0
        for row in rows:
            ts = float(row.get("ts") or 0.0)
            usd = float(row.get("usd") or 0.0)
            total_usd += usd
            recipe = str(row.get("recipe") or "manual")
            tag = str(row.get("tag") or recipe)
            verdict = str(row.get("verdict") or "")
            in_window = ts >= cutoff
            recipe_entry = by_recipe.setdefault(
                recipe, {"decisions": 0, "window": 0, "cached_window": 0,
                         "usd_window": 0.0, "window_verdicts": {}, "last_ts": 0.0})
            tag_entry = by_tag.setdefault(
                tag, {"decisions": 0, "window": 0, "window_verdicts": {}})
            recipe_entry["decisions"] += 1
            tag_entry["decisions"] += 1
            if ts > recipe_entry["last_ts"]:
                recipe_entry["last_ts"] = ts
            if not in_window:
                continue
            recent_decisions += 1
            recipe_entry["window"] += 1
            tag_entry["window"] += 1
            recipe_entry["usd_window"] += usd
            recent_usd += usd
            if row.get("cached"):
                recent_cached += 1
                recipe_entry["cached_window"] += 1
            if verdict:
                window_verdicts[verdict] = window_verdicts.get(verdict, 0) + 1
                recipe_entry["window_verdicts"][verdict] = recipe_entry["window_verdicts"].get(verdict, 0) + 1
                tag_entry["window_verdicts"][verdict] = tag_entry["window_verdicts"].get(verdict, 0) + 1

        outcomes = self._outcome_records()
        all_out = {"upheld": 0, "overturned": 0}
        win_out = {"upheld": 0, "overturned": 0}
        for record in outcomes:
            if record["outcome"] in all_out:
                all_out[record["outcome"]] += 1
                if record["ts"] >= cutoff:
                    win_out[record["outcome"]] += 1

        def _finish(bucket: dict) -> dict:
            graded = bucket["upheld"] + bucket["overturned"]
            return {**bucket, "graded": graded,
                    "uphold_rate": round(bucket["upheld"] / graded, 4) if graded else None}

        for entry in by_recipe.values():
            entry["usd_window"] = round(entry["usd_window"], 6)
            entry["window_verdicts"] = dict(sorted(entry["window_verdicts"].items()))
        for entry in by_tag.values():
            entry["window_verdicts"] = dict(sorted(entry["window_verdicts"].items()))
        return {
            "window_hours": window_hours,
            "decisions": len(rows),
            "decisions_window": recent_decisions,
            "cached_window": recent_cached,
            "usd_total": round(total_usd, 6),
            "usd_window": round(recent_usd, 6),
            "window_verdicts": dict(sorted(window_verdicts.items())),
            "by_recipe": dict(sorted(by_recipe.items())),
            "by_tag": dict(sorted(by_tag.items())),
            "outcomes": _finish(all_out),
            "outcomes_window": _finish(win_out),
        }

    def trends(self, *, days: int = 14, now: float | None = None) -> dict:
        """Daily UTC buckets for decisions, spend and human outcomes (for trend views/exports)."""
        days = max(1, min(366, int(days)))
        now = time.time() if now is None else float(now)
        today = datetime.fromtimestamp(now, tz=timezone.utc).date()
        dates = [(today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]
        buckets = {date: {"date": date, "decisions": 0, "cached": 0, "usd": 0.0,
                          "upheld": 0, "overturned": 0} for date in dates}
        for row in self.rows():
            ts = float(row.get("ts") or 0.0)
            date = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
            bucket = buckets.get(date)
            if bucket is None:
                continue
            bucket["decisions"] += 1
            bucket["usd"] += float(row.get("usd") or 0.0)
            if row.get("cached"):
                bucket["cached"] += 1
        for record in self._outcome_records():
            date = datetime.fromtimestamp(record["ts"], tz=timezone.utc).date().isoformat()
            bucket = buckets.get(date)
            if bucket is not None and record["outcome"] in ("upheld", "overturned"):
                bucket[record["outcome"]] += 1
        series = []
        totals = {"decisions": 0, "cached": 0, "usd": 0.0, "upheld": 0, "overturned": 0}
        for date in dates:
            bucket = buckets[date]
            bucket["usd"] = round(bucket["usd"], 6)
            graded = bucket["upheld"] + bucket["overturned"]
            bucket["graded"] = graded
            bucket["uphold_rate"] = round(bucket["upheld"] / graded, 4) if graded else None
            for key in totals:
                totals[key] += bucket[key]
            series.append(bucket)
        totals["usd"] = round(totals["usd"], 6)
        graded = totals["upheld"] + totals["overturned"]
        totals["graded"] = graded
        totals["uphold_rate"] = round(totals["upheld"] / graded, 4) if graded else None
        return {
            "days": days,
            "timezone": "UTC",
            "generated_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            "series": series,
            "totals": totals,
        }
