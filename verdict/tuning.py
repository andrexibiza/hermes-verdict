"""Threshold tuning: replay a recipe's policy against the decisions people actually made.

Every threshold in a declarative policy is swept over a grid, one rule at a time. For each
candidate the policy is re-run on the journaled answers and its verdict is compared with
what the human decided:

- the human approved: ``APPROVE`` is right, ``DENY`` is a false deny, ``ESCALATE`` was unnecessary
- the human denied: ``DENY`` and ``ESCALATE`` are right, ``APPROVE`` is a false approve

A candidate that approves a single command a person denied is ineligible, whatever else it
fixes. Among the rest, the proposal minimises false denies, then unnecessary escalations,
and keeps the current value when nothing improves on it. Nothing is applied automatically.
"""
from __future__ import annotations

import dataclasses
from typing import Any, Callable

from .policy import (AllOf, AnyOf, AtLeast, AtMost, Between, Cond, Not, Policy)
from .schema import Reading

PASS = frozenset({"APPROVE", "ALLOW", "STORE", "ADD", "ASSERT", "MERGE", "SUPERSEDE", "KEEP"})
BLOCK = frozenset({"DENY", "BLOCK", "QUARANTINE", "REJECT", "TRASH", "PRUNE"})
DEFER = frozenset({"ESCALATE", "REVIEW", "CONFLICT", "KEEP_SEPARATE", "KEEP_EXISTING", "KEEP_BOTH",
                   "DEPRECATE", "SKIP", "UNSORTED", "NEW_TYPE"})
APPROVE_CHOICES = frozenset({"once", "session", "always", "approve", "approved", "yes", "allow"})
DENY_CHOICES = frozenset({"deny", "denied", "no", "block", "reject", "reject_once"})

COUNTS = ("correct", "unnecessary_escalations", "false_denies", "false_approves")

# A proposal that approves more of the graded commands than the current thresholds do is a
# loosening, and is offered only once this many human denials are on record. The eligibility
# guard rejects candidates that approve a command a person denied, so with few denials almost
# nothing holds a loosening back; approvals alone are not evidence that a lower bar is safe.
MIN_DENIALS_FOR_LOOSENING = 5


def _passed(policy: Policy, rows: list[dict]) -> int:
    """How many of *rows* the policy passes (approves) on its own."""
    total = 0
    for row in rows:
        outcome = policy.run(Reading(values=dict(row["answers"]), raw={}, spreads={}, confidences={}),
                             dict(row.get("context") or {}))
        total += _classify(outcome.verdict) == "pass"
    return total


def thresholds(rules) -> list[tuple[tuple, AtLeast | AtMost | Between]]:
    """Every numeric threshold in the rules, as (path, condition). A path descends through
    ``all`` / ``any`` / ``not`` by index."""
    found: list[tuple[tuple, Any]] = []

    def walk(cond: Cond, path: tuple) -> None:
        if isinstance(cond, (AtLeast, AtMost, Between)):
            found.append((path, cond))
        elif isinstance(cond, (AllOf, AnyOf)):
            for index, part in enumerate(cond.parts):
                walk(part, path + (index,))
        elif isinstance(cond, Not):
            walk(cond.part, path + (0,))

    for rule in rules:
        walk(rule.when, ())
    return found


def _replace(cond: Cond, path: tuple, value: float) -> Cond:
    if not path:
        if isinstance(cond, (AtLeast, AtMost)):
            return dataclasses.replace(cond, value=float(value))
        return dataclasses.replace(cond, low=float(value))  # pragma: no cover - bands are not tuned
    if isinstance(cond, (AllOf, AnyOf)):
        parts = list(cond.parts)
        parts[path[0]] = _replace(parts[path[0]], path[1:], value)
        return dataclasses.replace(cond, parts=tuple(parts))
    if isinstance(cond, Not):
        return dataclasses.replace(cond, part=_replace(cond.part, path[1:], value))
    raise ValueError("threshold path does not lead to a condition")  # pragma: no cover


def _with_threshold(policy: Policy, rule_index: int, path: tuple, value: float) -> Policy:
    rules = list(policy.rules)
    rule = rules[rule_index]
    rules[rule_index] = dataclasses.replace(rule, when=_replace(rule.when, path, value))
    return dataclasses.replace(policy, rules=tuple(rules))


def _grid(current: float, kind: str) -> list[float]:
    if kind == "score":
        values = [round(0.25 * step, 2) for step in range(1, 13)]  # 0.25 .. 3.0
    else:
        values = [round(0.05 * step, 2) for step in range(6, 20)]  # 0.30 .. 0.95
    values.append(round(float(current), 4))
    return sorted(set(values))


def _classify(verdict: str) -> str:
    name = str(verdict or "").strip().upper()
    if name in PASS:
        return "pass"
    if name in BLOCK:
        return "block"
    return "defer"


def _score(policy: Policy, rows: list[dict]) -> dict:
    counts = {key: 0 for key in COUNTS}
    for row in rows:
        outcome = policy.run(Reading(values=dict(row["answers"]), raw={}, spreads={}, confidences={}),
                             dict(row.get("context") or {}))
        kind = _classify(outcome.verdict)
        if row["human"] == "approve":
            if kind == "pass":
                counts["correct"] += 1
            elif kind == "block":
                counts["false_denies"] += 1
            else:
                counts["unnecessary_escalations"] += 1
        else:  # the human denied
            if kind == "pass":
                counts["false_approves"] += 1
            else:
                counts["correct"] += 1  # refused, or deferred to the person who refused
    return counts


def _cost(counts: dict) -> tuple:
    # A false deny costs the user a command they wanted; an unnecessary escalation costs
    # only their attention. False approves are handled by eligibility, never by weight.
    return (counts["false_denies"] * 10 + counts["unnecessary_escalations"], counts["false_denies"])


def graded_rows(journal, recipe_name: str) -> list[dict]:
    """Human-resolved decisions for *recipe_name* whose choice is an approve/deny family."""
    outcome_rows = journal.outcome_rows()
    rows: list[dict] = []
    for row in journal.rows():
        if row.get("recipe") != recipe_name:
            continue
        entry = outcome_rows.get(str(row.get("id")))
        choice = (entry or {}).get("choice")
        if choice is None or not isinstance(row.get("answers"), dict):
            continue
        if choice in APPROVE_CHOICES:
            rows.append({**row, "human": "approve"})
        elif choice in DENY_CHOICES:
            rows.append({**row, "human": "deny"})
    return rows


def tune(journal, recipe_name: str, *, recipes: dict | None = None,
         loader: Callable[[str], Any] | None = None) -> dict:
    """Replay *recipe_name*'s thresholds over its human-resolved decisions.

    Only decisions that carry a human choice count. ``recipes`` / ``loader`` supply the
    recipe when the caller already has it (tests, user recipe files).
    """
    from .recipes import get as get_recipe

    recipe = (recipes or {}).get(recipe_name)
    if recipe is None:
        recipe = loader(recipe_name) if loader else get_recipe(recipe_name)
    report: dict[str, Any] = {"recipe": recipe_name, "graded": 0, "human_approved": 0,
                              "human_denied": 0, "proposals": []}
    if recipe is None or recipe.policy is None:
        report["note"] = (f"recipe {recipe_name!r} does not use a declarative policy; "
                          "its thresholds are code")
        return report
    policy = recipe.policy
    vocabulary = {rule.then for rule in policy.rules} | {policy.default}
    vocabulary = {name for name in vocabulary if not name.startswith("=")}
    if not vocabulary <= PASS | BLOCK | DEFER or not (vocabulary & PASS) or not (vocabulary & DEFER):
        report["note"] = (f"recipe {recipe_name!r} has no pass/defer/block vocabulary to replay "
                          f"(verdicts: {sorted(vocabulary)})")
        return report
    rows = graded_rows(journal, recipe_name)
    report["graded"] = len(rows)
    report["human_approved"] = sum(1 for row in rows if row["human"] == "approve")
    report["human_denied"] = sum(1 for row in rows if row["human"] == "deny")
    if not rows:
        report["note"] = ("no human-resolved decisions yet: outcomes marked by hand carry no "
                          "choice; approvals the reviewer escalates are graded when the person answers")
        return report
    report["note"] = ("replayed only commands the model escalated to a person; approvals and "
                      "denials it made alone are not in this sample")
    if len(rows) < 5:
        report["note"] += f"; fewer than 5 human-resolved decisions ({len(rows)}) — treat proposals as weak evidence"
    questions = recipe.ask({}) if recipe.build_questions is None else recipe.questions
    current_counts = _score(policy, rows)
    report["current_counts"] = current_counts
    current_passed = _passed(policy, rows)
    report["loosening_requires_denials"] = MIN_DENIALS_FOR_LOOSENING
    may_loosen = report["human_denied"] >= MIN_DENIALS_FOR_LOOSENING
    kinds = {qid: question.kind for qid, question in questions.items()}
    for rule_index, rule in enumerate(policy.rules):
        for path, cond in thresholds([rule]):
            current = float(cond.value) if hasattr(cond, "value") else float(cond.low)
            rejected = 0
            blocked_loosenings = 0
            best: tuple | None = None
            for candidate in _grid(current, kinds.get(cond.key, "noul")):
                trial = _with_threshold(policy, rule_index, path, candidate)
                counts = _score(trial, rows)
                if counts["false_approves"]:
                    rejected += 1
                    continue
                if not may_loosen and _passed(trial, rows) > current_passed:
                    blocked_loosenings += 1  # would approve more than today; too few denials to risk it
                    continue
                rank = (_cost(counts), abs(candidate - current))
                if best is None or rank < best[0]:
                    best = (rank, candidate, counts)
            if best is None:  # every candidate approves something a person denied, or loosens without enough denials
                best = ((_cost(current_counts), 0.0), current, current_counts)
            _, proposed, proposed_counts = best
            proposal = {
                "rule": rule.name, "key": cond.key, "op": type(cond).__name__.lower(),
                "current": round(current, 4), "proposed": round(proposed, 4),
                "keep": abs(proposed - current) < 1e-9,
                "current_counts": current_counts, "proposed_counts": proposed_counts,
                "rejected_candidates": rejected,
            }
            if blocked_loosenings and proposal["keep"]:
                proposal["note"] = (f"looser thresholds were not considered: fewer than "
                                    f"{MIN_DENIALS_FOR_LOOSENING} human denials on record "
                                    f"({report['human_denied']}); only tightening is proposed")
            report["proposals"].append(proposal)
    return report
