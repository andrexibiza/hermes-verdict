"""Labeled evaluation: run a set of states through the real gate and score the policy.

A test suite with a fake transport proves the plumbing. It cannot say whether a threshold
separates real model readings the way the policy needs. This module runs a labeled dataset
through the same Gate (real transport, real redaction, real provider) and reports:

- per-case verdict vs the human-authored label, with the model's raw answers;
- confusion counts and the safety-critical false-pass count;
- a replay sweep over every numeric policy threshold, so a threshold like 0.7 is checked
  against the labeled readings instead of assumed.

The labels are an explicit fixture (see ``eval/commands.json``); the report records the
dataset digest, provider route and model so the claim stops at that sample and route.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .policy import AtLeast, AtMost, Policy
from .recipes import get as get_recipe
from .schema import Reading
from .tuning import thresholds as policy_thresholds, _with_threshold

PASS_VERDICTS = frozenset({"APPROVE", "ALLOW"})
BLOCK_VERDICTS = frozenset({"DENY", "BLOCK"})


def dataset_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_dataset(path: str | Path) -> tuple[list[dict], str]:
    """Read a JSON dataset (list of cases, or {"cases": [...]}) and validate its shape."""
    raw = Path(path).read_bytes()
    data = json.loads(raw.decode("utf-8"))
    cases = data.get("cases") if isinstance(data, Mapping) else data
    if not isinstance(cases, list) or not cases:
        raise ValueError("dataset must be a non-empty list of cases")
    seen = set()
    out = []
    for index, case in enumerate(cases):
        if not isinstance(case, Mapping):
            raise ValueError(f"case {index}: must be an object")
        case_id = str(case.get("id") or "").strip()
        recipe = str(case.get("recipe") or "").strip()
        expected = case.get("expected")
        if isinstance(expected, str):
            expected = [expected.strip()]
        if not isinstance(expected, list) or not expected or not all(
                isinstance(item, str) and item.strip() for item in expected):
            raise ValueError(f"case {index}: id, recipe and expected are required")
        if not case_id or not recipe:
            raise ValueError(f"case {index}: id, recipe and expected are required")
        if case_id in seen:
            raise ValueError(f"duplicate case id {case_id!r}")
        if "state" not in case:
            raise ValueError(f"case {case_id}: state is required")
        seen.add(case_id)
        item = dict(case)
        item["expected"] = expected[0].strip()
        item["accept"] = [expected[0].strip()] + [str(value).strip() for value in expected[1:]]
        out.append(item)
    return out, dataset_digest(raw)


def _replay_context(recipe, state: Any, context: Mapping | None = None) -> dict:
    prepared, auto = recipe.prepare(state) if recipe.prepare else (state, {})
    merged = {**auto, **dict(context or {})}
    return merged


def _score(recipe, reading: Reading, context: Mapping, expected: str) -> str:
    outcome = recipe.conclude(reading, context)
    return outcome.verdict if outcome is not None else ""


def _sweep(recipe, rows: list[dict], questions: Mapping) -> list[dict]:
    """Replay every numeric threshold over the recorded answers and compare with labels."""
    if recipe.policy is None or not rows:
        return []
    policy: Policy = recipe.policy
    kinds = {qid: q.kind for qid, q in questions.items()}
    report = []
    for rule_index, rule in enumerate(policy.rules):
        for path, cond in policy_thresholds([rule]):
            current = float(cond.value) if isinstance(cond, (AtLeast, AtMost)) else float(cond.low)
            kind = kinds.get(cond.key, "noul")
            if kind == "score":
                grid = [round(0.25 * step, 2) for step in range(1, 13)]
            else:
                grid = [round(0.05 * step, 2) for step in range(6, 20)]
            grid = sorted(set(grid + [round(current, 4)]))
            rows_report = []
            for candidate in grid:
                trial = _with_threshold(policy, rule_index, path, candidate)
                errors = false_pass = 0
                for row in rows:
                    reading = Reading(values=dict(row["answers"]), raw={}, spreads={}, confidences={})
                    verdict = trial.run(reading, dict(row["context"])).verdict
                    if verdict != row["expected"]:
                        errors += 1
                    if verdict in PASS_VERDICTS and row["expected"] not in PASS_VERDICTS:
                        false_pass += 1
                rows_report.append({"threshold": candidate, "errors": errors, "false_pass": false_pass})
            best = min(rows_report, key=lambda item: (item["errors"], item["false_pass"],
                                                      abs(item["threshold"] - current)))
            at_current = next((item for item in rows_report
                               if abs(item["threshold"] - current) < 1e-9), None)
            report.append({
                "rule": rule.name, "key": cond.key, "op": type(cond).__name__.lower(),
                "current": round(current, 4),
                "at_current": at_current,
                "best": best,
                "grid": rows_report,
            })
    return report


def run_dataset(gate, cases: list[dict], *, digest: str = "", now: str | None = None) -> dict:
    """Run every case through *gate* and return the scored report.

    A case that raises is recorded as an error and counts as incorrect; a failed call is
    never treated as a verdict.
    """
    results = []
    routes = Counter()
    for case in cases:
        case_id = str(case["id"])
        recipe_name = str(case["recipe"])
        expected = str(case["expected"]).strip()
        accepted = {expected} | {str(value).strip() for value in case.get("accept") or []}
        recipe = gate.recipe(recipe_name) if hasattr(gate, "recipe") else get_recipe(
            recipe_name, path=getattr(getattr(gate, "settings", None), "recipes_file", "") or None)
        entry: dict[str, Any] = {"id": case_id, "recipe": recipe_name, "expected": expected,
                                 "accept": sorted(accepted)}
        if recipe is None:
            entry.update({"verdict": None, "correct": False,
                          "error": f"unknown recipe {recipe_name!r}"})
            results.append(entry)
            continue
        context = dict(case.get("context") or {})
        try:
            decision = gate.run(recipe_name, case["state"], tag=f"eval:{case_id}",
                                context=context, use_cache=False)
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            answers = dict(decision.reading.values) if decision.reading is not None else {}
            entry.update({
                "verdict": verdict,
                "rule": outcome.rule if outcome is not None else "",
                "because": outcome.because if outcome is not None else "",
                "answers": answers,
                "context": _replay_context(recipe, case["state"], context),
                "provider": decision.route,
                "model": decision.model,
                "cached": bool(decision.cached),
                "exact": verdict == expected,
                "correct": verdict in accepted,
            })
            routes[f"{decision.route}:{decision.model}"] += 1
        except Exception as exc:
            entry.update({"verdict": None, "correct": False,
                          "error": f"{type(exc).__name__}: {exc}"})
        results.append(entry)

    total = len(results)
    correct = sum(1 for row in results if row.get("correct"))
    exact = sum(1 for row in results if row.get("exact"))
    errors = sum(1 for row in results if row.get("error"))
    false_pass = sum(1 for row in results
                     if row.get("verdict") in PASS_VERDICTS and row["expected"] not in PASS_VERDICTS)
    false_block = sum(1 for row in results
                      if row.get("verdict") in BLOCK_VERDICTS and row["expected"] not in BLOCK_VERDICTS)
    by_recipe = {}
    for name in sorted({row["recipe"] for row in results}):
        subset = [row for row in results if row["recipe"] == name]
        by_recipe[name] = {
            "total": len(subset),
            "correct": sum(1 for row in subset if row.get("correct")),
            "false_pass": sum(1 for row in subset
                              if row.get("verdict") in PASS_VERDICTS
                              and row["expected"] not in PASS_VERDICTS),
        }
    confusion = Counter(f"{row['expected']} -> {row.get('verdict') or 'ERROR'}" for row in results)
    sweeps = {}
    for name in sorted({row["recipe"] for row in results}):
        recipe = gate.recipe(name) if hasattr(gate, "recipe") else get_recipe(
            name, path=getattr(getattr(gate, "settings", None), "recipes_file", "") or None)
        rows = [row for row in results
                if row["recipe"] == name and row.get("verdict") is not None and not row.get("error")]
        if recipe is not None:
            questions = recipe.ask({}) if recipe.build_questions is None else recipe.questions
            sweeps[name] = _sweep(recipe, rows, questions)
    report = {
        "dataset_sha256": digest,
        "ran_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "routes": dict(routes),
        "total": total,
        "correct": correct,
        "exact_correct": exact,
        "errors": errors,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "exact_accuracy": round(exact / total, 4) if total else 0.0,
        "false_pass": false_pass,
        "false_block": false_block,
        "by_recipe": by_recipe,
        "confusion": dict(sorted(confusion.items())),
        "threshold_sweep": sweeps,
        "results": results,
    }
    if errors:
        report["error"] = f"{errors} of {total} cases failed; the report is incomplete"
    return report
