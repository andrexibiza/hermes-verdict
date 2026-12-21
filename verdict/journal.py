"""Decision journal: an append-only record of every decision, plus operator outcomes.

Records carry the rule trace so `explain` can show why a verdict was reached, and can be
marked `upheld` or `overturned` so `stats` can report agreement. Writing never raises into
a gate.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import time
from pathlib import Path

logger = logging.getLogger(__name__)

OUTCOMES = ("upheld", "overturned")


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(line)


def _read(path: Path) -> list[dict]:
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


class Journal:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.outcomes_path = self.path.with_name("outcomes.jsonl")

    def record(self, row: dict) -> str:
        decision_id = "d-" + secrets.token_hex(4)
        try:
            _append(self.path, {"id": decision_id, "ts": time.time(), **row})
        except Exception as exc:  # journaling must never break a gate
            logger.debug("verdict journal: could not write: %s", exc)
        return decision_id

    def rows(self) -> list[dict]:
        return _read(self.path)

    def tail(self, limit: int = 20) -> list[dict]:
        return self.rows()[-max(1, int(limit)):]

    def find(self, decision_id: str) -> dict | None:
        for row in reversed(self.rows()):
            if row.get("id") == decision_id:
                return row
        return None

    def outcomes(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for row in _read(self.outcomes_path):
            if row.get("id") and row.get("outcome") in OUTCOMES:
                result[str(row["id"])] = str(row["outcome"])
        return result

    def mark(self, decision_id: str, outcome: str) -> bool:
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}")
        if self.find(decision_id) is None:
            return False
        try:
            _append(self.outcomes_path, {"id": decision_id, "outcome": outcome, "ts": time.time()})
        except Exception as exc:
            logger.debug("verdict journal: could not write outcome: %s", exc)
            return False
        return True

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
        return {
            "decisions": len(rows),
            "cached": cached,
            "usd_total": round(total_usd, 6),
            "by_verdict": verdicts,
            "by_rule": rules,
            "latency_p50_ms": _percentile(latencies, 0.50),
            "latency_p95_ms": _percentile(latencies, 0.95),
            "outcomes": {"upheld": upheld, "overturned": overturned},
            "uphold_rate": (upheld / graded) if graded else None,
        }
