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

    def prune(self, keep: int) -> int:
        """Rewrite the journal keeping the newest *keep* rows (0 = disabled).

        The file is replaced atomically (0600) and a ``.1`` backup of the old file is
        kept, so pruning never loses the history in one step.
        """
        if keep is None or int(keep) <= 0:
            return 0
        rows = self.rows()
        keep = int(keep)
        if len(rows) <= keep:
            return 0
        kept = rows[-keep:]
        body = "".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in kept)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.replace(self.path, self.path.with_suffix(".jsonl.1"))
        os.replace(tmp, self.path)
        return len(rows) - len(kept)

    def calibration(self) -> dict:
        """Score each noul answer against the operator outcome (Brier, reliability, advice).

        Only decisions with a recorded ``upheld``/``overturned`` outcome count. A DENY or
        BLOCK that was upheld means the risk question was right (answer 1); an overturned
        one means it was wrong (answer 0). Reports overall and per-question reliability bins,
        per-recipe accuracy, and advisory suggestions drawn from the graded history.
        """
        outcomes = self.outcomes()
        samples: list[tuple[str, float, float]] = []
        recipes: dict[str, dict] = {}
        graded_ids: set[str] = set()
        for row in self.rows():
            decision_id = row.get("id")
            outcome = outcomes.get(str(decision_id))
            if outcome not in OUTCOMES:
                continue
            graded_ids.add(str(decision_id))
            truth = 1.0 if outcome == "upheld" else 0.0
            recipe = str(row.get("recipe") or "manual")
            entry = recipes.setdefault(recipe, {"graded": 0, "upheld": 0, "overturned": 0,
                                                "samples": 0, "brier_sum": 0.0})
            entry["graded"] += 1
            entry[outcome] += 1
            for qid, value in (row.get("answers") or {}).items():
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if not 0.0 <= float(value) <= 1.0:
                    continue
                samples.append((str(qid), float(value), truth))
                entry["samples"] += 1
                entry["brier_sum"] += (float(value) - truth) ** 2
        for entry in recipes.values():
            entry["uphold_rate"] = (round(entry["upheld"] / entry["graded"], 3)
                                    if entry["graded"] else None)
            entry["brier"] = (round(entry["brier_sum"] / entry["samples"], 4)
                              if entry["samples"] else None)
            entry.pop("brier_sum")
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
        for recipe, entry in sorted(recipes.items()):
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
                "per_recipe": dict(sorted(recipes.items())),
                "per_question": dict(sorted(per_question.items())),
                "reliability": reliability,
                "suggestions": suggestions[:12]}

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
