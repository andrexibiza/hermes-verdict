"""Automatic self-evaluation and self-improvement for policy thresholds.

After a human outcome is recorded (a person answers an escalated approval, or
``hermes verdict outcome`` marks one), the loop replays the journal through the current
effective policy, stores a calibration snapshot, and asks the threshold tuner for proposals.
With ``self_improve: apply`` it can land a proposal as a stored threshold override; there is
no model call and no change to questions, rules or prompts.

Guardrails:

- only human-resolved decisions with an approve/deny choice are labels; failed calls and
  unanswered prompts are never evidence;
- a candidate may not approve a command a person denied, may not increase false denies, must
  improve the tuning cost, and may move a threshold by at most ``self_improve_max_step``
  (score questions use their 0.25 grid, 2.5x);
- at most one active override per recipe and one change per cycle; another change needs
  ``self_improve_min_new`` new graded decisions for that recipe;
- an active override is reverted automatically if it starts approving a command a person
  denied, or (after enough new evidence) if its cost becomes worse than the base policy;
- ``report`` records evaluations/proposals without changing behavior; ``off`` disables the
  loop; unknown mode values fall back to ``report``.

Overrides live in ``learned.sqlite`` (private 0600 from creation, via ``sqlite_private``) and
are replayed into policies by ``Improver.effective_recipe``. A broken learning store never
breaks a decision: automatic callers catch and log failures.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import tuning
from .policy import AtLeast, AtMost, Between, Policy
from .settings import Settings
from .sqlite_private import connect as private_connect

logger = logging.getLogger(__name__)

MODES = ("off", "report", "apply")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe TEXT NOT NULL,
    rule TEXT NOT NULL,
    key TEXT NOT NULL,
    path TEXT NOT NULL,
    op TEXT NOT NULL,
    base_value REAL NOT NULL,
    value REAL NOT NULL,
    applied_at REAL NOT NULL,
    graded_at_apply INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS overrides_recipe_active ON overrides(recipe, active);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    trigger TEXT NOT NULL,
    mode TEXT NOT NULL,
    graded INTEGER NOT NULL,
    new_graded INTEGER NOT NULL,
    action TEXT NOT NULL,
    recipe TEXT NOT NULL DEFAULT '',
    report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recipe_state (
    recipe TEXT PRIMARY KEY,
    last_graded INTEGER NOT NULL,
    last_action TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _cost(counts: Mapping[str, Any]) -> int:
    return int(counts.get("false_denies", 0)) * 10 + int(counts.get("unnecessary_escalations", 0))


def _threshold_value(cond) -> float:
    if isinstance(cond, (AtLeast, AtMost)):
        return float(cond.value)
    if isinstance(cond, Between):
        return float(cond.low)
    raise TypeError(f"not a tunable threshold: {type(cond).__name__}")


def _matches(policy: Policy, rule_name: str, key: str, op: str,
             path: tuple | None = None) -> list[tuple[int, tuple, Any]]:
    found: list[tuple[int, tuple, Any]] = []
    for index, rule in enumerate(policy.rules):
        if rule.name != rule_name:
            continue
        for cond_path, cond in tuning.thresholds([rule]):
            if cond.key != key or type(cond).__name__.lower() != op:
                continue
            if path is not None and tuple(cond_path) != tuple(path):
                continue
            found.append((index, tuple(cond_path), cond))
    return found


class LearningStore:
    """Private SQLite store for active overrides, cycle reports and per-recipe state."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    @contextmanager
    def _db(self, *, immediate: bool = False):
        conn = private_connect(self.path, timeout=5.0, isolation_level=None)
        try:
            conn.row_factory = _row_factory()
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

    def active_overrides(self, recipe: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM overrides WHERE active = 1"
        args: tuple = ()
        if recipe is not None:
            sql += " AND recipe = ?"
            args = (recipe,)
        sql += " ORDER BY id"
        with self._db() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._override(dict(row)) for row in rows]

    def history(self, recipe: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM overrides"
        args: list[Any] = []
        if recipe is not None:
            sql += " WHERE recipe = ?"
            args.append(recipe)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._db() as conn:
            rows = conn.execute(sql, tuple(args)).fetchall()
        return [self._override(dict(row)) for row in rows]

    @staticmethod
    def _override(row: dict[str, Any]) -> dict[str, Any]:
        try:
            row["path"] = tuple(json.loads(row["path"]))
        except Exception:
            row["path"] = ()
        row["active"] = bool(row["active"])
        return row

    def state(self, recipe: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM recipe_state WHERE recipe = ?", (recipe,)).fetchone()
        return dict(row) if row is not None else None

    def last_run(self) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            item["report"] = json.loads(item["report"])
        except Exception:
            item["report"] = {}
        return item

    def run_count(self) -> int:
        with self._db() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])

    def record(self, *, ts: float, trigger: str, mode: str, graded: int, new_graded: int,
               action: str, report: Mapping[str, Any], recipe: str = "",
               override: Mapping[str, Any] | None = None,
               revert: list[dict[str, Any]] | None = None) -> int:
        """Atomically record a cycle and its override/revert changes; returns the run id."""
        body = json.dumps(report, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)
        with self._db(immediate=True) as conn:
            for item in revert or ():
                name = str(item["recipe"])
                conn.execute("UPDATE overrides SET active = 0 WHERE recipe = ? AND active = 1",
                             (name,))
                conn.execute(
                    "INSERT INTO recipe_state (recipe, last_graded, last_action, updated_at) "
                    "VALUES (?, ?, 'reverted', ?) ON CONFLICT(recipe) DO UPDATE SET "
                    "last_graded = excluded.last_graded, last_action = 'reverted', "
                    "updated_at = excluded.updated_at",
                    (name, int(item.get("graded", 0)), float(ts)))
            if override is not None:
                name = str(override["recipe"])
                conn.execute("UPDATE overrides SET active = 0 WHERE recipe = ? AND active = 1",
                             (name,))
                conn.execute(
                    "INSERT INTO overrides (recipe, rule, key, path, op, base_value, value, "
                    "applied_at, graded_at_apply, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (name, str(override["rule"]), str(override["key"]),
                     json.dumps(list(override["path"])), str(override["op"]),
                     float(override["base_value"]), float(override["value"]), float(ts),
                     int(override.get("graded", 0))))
                conn.execute(
                    "INSERT INTO recipe_state (recipe, last_graded, last_action, updated_at) "
                    "VALUES (?, ?, 'applied', ?) ON CONFLICT(recipe) DO UPDATE SET "
                    "last_graded = excluded.last_graded, last_action = 'applied', "
                    "updated_at = excluded.updated_at",
                    (name, int(override.get("graded", 0)), float(ts)))
            cur = conn.execute(
                "INSERT INTO runs (ts, trigger, mode, graded, new_graded, action, recipe, report) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (float(ts), str(trigger), str(mode), int(graded), int(new_graded), str(action),
                 str(recipe), body))
            run_id = cur.lastrowid
            return int(run_id) if run_id is not None else 0


def _row_factory():
    import sqlite3
    return sqlite3.Row


class Improver:
    """Evaluate policy thresholds against human outcomes and safely apply/rollback changes."""

    def __init__(self, store: LearningStore, settings: Settings, *,
                 now: Callable[[], float] | None = None):
        self.store = store
        self.settings = settings
        self.now = now or time.time

    @property
    def mode(self) -> str:
        mode = str(self.settings.self_improve or "").strip().lower()
        return mode if mode in MODES else "report"

    def effective_recipe(self, recipe):
        """Apply this recipe's active threshold overrides; stale/unknown overrides are skipped."""
        if recipe is None or getattr(recipe, "policy", None) is None:
            return recipe
        try:
            overrides = self.store.active_overrides(recipe.name)
        except Exception as exc:
            logger.warning("verdict self-improve: could not read overrides for %s (%s: %s); "
                           "using the base policy", recipe.name, type(exc).__name__, exc)
            return recipe
        if not overrides:
            return recipe
        policy = recipe.policy
        changed = False
        for item in overrides:
            matches = _matches(policy, str(item["rule"]), str(item["key"]), str(item["op"]),
                               tuple(item["path"]))
            if len(matches) != 1:
                logger.debug("verdict self-improve: stale override skipped for %s/%s/%s",
                             recipe.name, item["rule"], item["key"])
                continue
            rule_index, path, cond = matches[0]
            base = _threshold_value(cond)
            value = float(item["value"])
            if abs(base - float(item["base_value"])) > 1e-6:
                logger.debug("verdict self-improve: override base moved for %s/%s/%s",
                             recipe.name, item["rule"], item["key"])
                continue
            try:
                policy = tuning._with_threshold(policy, rule_index, path, value)
                changed = True
            except Exception as exc:
                logger.warning("verdict self-improve: could not apply override for %s: %s",
                               recipe.name, exc)
        return dataclasses.replace(recipe, policy=policy) if changed else recipe

    def effective_recipes(self, recipes: Mapping[str, Any]) -> dict[str, Any]:
        return {name: self.effective_recipe(recipe) for name, recipe in recipes.items()}

    def status(self) -> dict[str, Any]:
        last = self.store.last_run()
        active = self.store.active_overrides()
        summary = None
        if last is not None:
            summary = {key: last.get(key) for key in
                       ("id", "ts", "trigger", "mode", "graded", "new_graded", "action", "recipe")}
            report = last.get("report") or {}
            summary["reverted"] = report.get("reverted", [])
            summary["applied"] = report.get("applied")
        return {"mode": self.mode, "active": active, "runs": self.store.run_count(),
                "last": summary}

    def revert_recipe(self, recipe: str, *, trigger: str = "manual", reason: str = "manual",
                      journal=None) -> dict:
        state = self.store.state(recipe) or {"last_graded": 0}
        graded = int(state["last_graded"])
        if journal is not None:
            try:
                graded = len(tuning.graded_rows(journal, recipe))
            except Exception as exc:
                logger.warning("verdict self-improve: could not count graded rows for %s: %s",
                               recipe, exc)
        ts = float(self.now())
        report = {"trigger": trigger, "mode": self.mode, "action": "reverted",
                  "reverted": [{"recipe": recipe, "reason": reason, "graded": graded}],
                  "applied": None, "notes": ["manual revert"]}
        run_id = self.store.record(ts=ts, trigger=trigger, mode=self.mode,
                                   graded=graded, new_graded=0,
                                   action="reverted", recipe=recipe, report=report,
                                   revert=[{"recipe": recipe, "graded": graded}])
        report["run_id"] = run_id
        return report

    def run(self, journal, recipes: Mapping[str, Any], *, trigger: str = "manual",
            force: bool = False) -> dict[str, Any]:
        """Evaluate the effective policies on human outcomes; apply one safe change if due.

        ``recipes`` are base recipes (built-in + user); overrides are applied here. ``force``
        bypasses the minimum-graded/new-evidence checks (manual ``hermes verdict
        self-improve``), never the safety checks or the mode.
        """
        ts = float(self.now())
        mode = self.mode
        if mode == "off" and not force:
            return {"ran_at": _iso(ts), "ts": ts, "trigger": trigger, "mode": mode,
                    "action": "skipped", "note": "self_improve is off"}
        effective = self.effective_recipes(recipes)
        calibration = {}
        try:
            calibration = journal.calibration(recipes=effective)
        except Exception as exc:
            logger.warning("verdict self-improve: calibration failed: %s", exc)
            calibration = {"error": f"{type(exc).__name__}: {exc}"}
        outcome_rows = journal.outcome_rows()
        names = {str(row.get("recipe") or "manual") for row in journal.rows()
                 if str(row.get("id")) in outcome_rows}
        tune_reports: dict[str, dict[str, Any]] = {}
        base_reports: dict[str, dict[str, Any]] = {}
        for name in sorted(names):
            base = recipes.get(name)
            eff = effective.get(name)
            if base is None or eff is None or getattr(base, "policy", None) is None:
                continue
            try:
                tune_reports[name] = tuning.tune(journal, name, recipes={name: eff})
            except Exception as exc:
                logger.warning("verdict self-improve: tuning %s failed: %s", name, exc)
                continue
            try:
                base_reports[name] = tuning.tune(journal, name, recipes={name: base})
            except Exception as exc:
                logger.warning("verdict self-improve: tuning base %s failed: %s", name, exc)
        graded = sum(int(rep.get("graded", 0)) for rep in tune_reports.values())
        last_run = self.store.last_run()
        new_graded = max(0, graded - int((last_run or {}).get("graded", 0))) if last_run else graded

        report: dict[str, Any] = {
            "ran_at": _iso(ts), "ts": ts, "trigger": trigger, "mode": mode,
            "graded": graded, "new_graded": new_graded,
            "calibration": _calibration_summary(calibration),
            "recipes": {name: _recipe_summary(rep) for name, rep in sorted(tune_reports.items())},
            "reverted": [], "applied": None, "notes": [],
        }
        action = "evaluated"
        override = None

        # 1) Automatic rollback first: compare each active override with its base policy.
        reverts = self._rollbacks(journal, recipes, effective, tune_reports, mode)
        if reverts:
            if mode != "apply":
                report["rollback_due"] = reverts
                report["notes"].append(
                    f"self_improve is {mode}: a rollback is due but was not applied")
            else:
                action = "reverted"
                report["reverted"] = reverts
                report["notes"].append("automatic rollback: active override regressed against human outcomes")
                report["action"] = action
                run_id = self.store.record(ts=ts, trigger=trigger, mode=mode, graded=graded,
                                           new_graded=new_graded, action=action,
                                           report=report,
                                           revert=[{"recipe": item["recipe"], "graded": item["graded"]}
                                                   for item in reverts])
                report["run_id"] = run_id
                return report

        # 2) Rank eligible proposals under the guardrails.
        candidates = self._candidates(journal, tune_reports, base_reports, effective,
                                      recipes, force=force)
        report["candidates"] = candidates
        chosen = candidates[0] if candidates else None
        if chosen is not None:
            best = chosen
            if mode == "apply":
                override = {"recipe": best["recipe"], "rule": best["rule"], "key": best["key"],
                            "path": list(best["path"]), "op": best["op"],
                            "base_value": best["base_value"], "value": best["proposed"],
                            "graded": best["graded"]}
                report["applied"] = best
                action = "applied"
            else:
                action = "reported"
                report["candidate"] = best
                report["notes"].append(
                    "self_improve is report mode: proposal recorded, nothing applied"
                    if mode == "report" else "self_improve is off: proposal recorded, nothing applied")
        report["action"] = action
        run_id = self.store.record(ts=ts, trigger=trigger, mode=mode, graded=graded,
                                   new_graded=new_graded, action=action,
                                   recipe=chosen["recipe"] if chosen is not None else "",
                                   report=report, override=override)
        report["run_id"] = run_id
        return report

    def _rollbacks(self, journal, recipes: Mapping[str, Any], effective: Mapping[str, Any],
                   tune_reports: dict[str, dict[str, Any]], mode: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        min_new = self.settings.self_improve_min_new
        for item in self.store.active_overrides():
            name = str(item["recipe"])
            base = recipes.get(name)
            eff = effective.get(name)
            if base is None or eff is None:
                continue
            if name not in tune_reports:
                try:
                    tune_reports[name] = tuning.tune(journal, name, recipes={name: eff})
                except Exception:
                    continue
            eff_report = tune_reports.get(name) or {}
            graded = int(eff_report.get("graded", 0))
            if graded <= 0:
                continue
            try:
                base_report = tuning.tune(journal, name, recipes={name: base})
            except Exception:
                continue
            eff_counts = eff_report.get("current_counts") or {}
            base_counts = base_report.get("current_counts") or {}
            state = self.store.state(name) or {"last_graded": 0}
            new_for_recipe = max(0, graded - int(state["last_graded"]))
            extra_false = int(eff_counts.get("false_approves", 0)) > int(base_counts.get("false_approves", 0))
            worse_cost = (new_for_recipe >= min_new and
                          _cost(eff_counts) > _cost(base_counts))
            if not (extra_false or worse_cost):
                continue
            reason = ("override approved a command a person denied"
                      if extra_false else
                      f"override cost worse than base after {new_for_recipe} new graded outcomes")
            found.append({"recipe": name, "reason": reason, "graded": graded,
                          "new_graded": new_for_recipe,
                          "active_counts": eff_counts, "base_counts": base_counts})
        return found

    def _candidates(self, journal, tune_reports: Mapping[str, dict[str, Any]],
                    base_reports: Mapping[str, dict[str, Any]],
                    effective: Mapping[str, Any], base_recipes: Mapping[str, Any],
                    *, force: bool) -> list[dict[str, Any]]:
        min_graded = self.settings.self_improve_min_graded
        min_new = self.settings.self_improve_min_new
        max_step = float(self.settings.self_improve_max_step)
        max_drift = float(self.settings.self_improve_max_drift)
        candidates: list[dict[str, Any]] = []
        for name, rep in sorted(tune_reports.items()):
            recipe = effective.get(name)
            base_recipe = base_recipes.get(name)
            if recipe is None or base_recipe is None or getattr(recipe, "policy", None) is None:
                continue
            graded = int(rep.get("graded", 0))
            if graded <= 0:
                continue
            try:
                questions = recipe.ask({}) if recipe.build_questions is None else recipe.questions
                kinds = {qid: question.kind for qid, question in questions.items()}
            except Exception:
                kinds = {}
            for proposal in rep.get("proposals") or ():
                if proposal.get("keep"):
                    continue
                current = proposal.get("current_counts") or {}
                proposed = proposal.get("proposed_counts") or {}
                if int(proposed.get("false_approves", 0)) != 0:
                    continue
                if int(proposed.get("false_denies", 0)) > int(current.get("false_denies", 0)):
                    continue
                improvement = _cost(current) - _cost(proposed)
                if improvement <= 0:
                    continue
                if not force:
                    if graded < min_graded:
                        continue
                    state = self.store.state(name)
                    if state is not None and graded < int(state["last_graded"]) + min_new:
                        continue
                matches = _matches(recipe.policy, str(proposal["rule"]), str(proposal["key"]),
                                   str(proposal["op"]))
                if len(matches) != 1:
                    continue
                rule_index, path, cond = matches[0]
                current_value = _threshold_value(cond)
                proposed_value = float(proposal["proposed"])
                applied_value = float(proposal["current"])
                if abs(current_value - applied_value) > 1e-6:
                    continue  # report is stale relative to the effective policy
                kind = kinds.get(proposal["key"], "noul")
                step_limit = max_step * (2.5 if kind == "score" else 1.0)
                delta = proposed_value - current_value
                if step_limit <= 0 or abs(delta) > step_limit + 1e-9:
                    continue
                base_matches = _matches(base_recipe.policy, str(proposal["rule"]),
                                        str(proposal["key"]), str(proposal["op"]), path)
                if len(base_matches) != 1:
                    continue
                base_rule_index, base_path, base_cond = base_matches[0]
                base_value = _threshold_value(base_cond)
                drift_limit = max_drift * (2.5 if kind == "score" else 1.0)
                if drift_limit <= 0 or abs(proposed_value - base_value) > drift_limit + 1e-9:
                    continue
                # The store keeps at most one active override per recipe. Verify the policy
                # that would actually be active (base + this proposal alone), not the one it
                # was tuned against (base + existing override + this proposal).
                try:
                    final_policy = tuning._with_threshold(base_recipe.policy, base_rule_index,
                                                          base_path, proposed_value)
                    final_recipe = dataclasses.replace(base_recipe, policy=final_policy)
                    final_report = tuning.tune(journal, name, recipes={name: final_recipe})
                except Exception:
                    continue
                final_counts = final_report.get("current_counts") or {}
                base_counts = (base_reports.get(name) or {}).get("current_counts") or {}
                if int(final_counts.get("false_approves", 0)) != 0:
                    continue
                if int(final_counts.get("false_denies", 0)) > int(base_counts.get("false_denies", 0)):
                    continue
                base_improvement = _cost(base_counts) - _cost(final_counts)
                if base_improvement <= 0:
                    continue
                candidates.append({
                    "recipe": name, "rule": str(proposal["rule"]), "key": str(proposal["key"]),
                    "op": str(proposal["op"]), "path": path,
                    "current": round(current_value, 4), "proposed": round(proposed_value, 4),
                    "delta": round(delta, 4), "base_value": round(base_value, 4),
                    "graded": graded, "improvement": improvement,
                    "base_improvement": base_improvement,
                    "current_counts": current, "proposed_counts": final_counts,
                    "base_counts": base_counts,
                })
        candidates.sort(key=lambda item: (-int(item["improvement"]),
                                          0 if item["recipe"] == "approval" else 1,
                                          item["recipe"], item["rule"], item["key"]))
        return candidates


def _calibration_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(report, Mapping):
        return {}
    keep = ("graded_decisions", "samples", "brier", "per_recipe", "suggestions", "error")
    return {key: report[key] for key in keep if key in report}


def _recipe_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "graded": int(report.get("graded", 0)),
        "human_approved": int(report.get("human_approved", 0)),
        "human_denied": int(report.get("human_denied", 0)),
        "current_counts": report.get("current_counts"),
        "proposals": list(report.get("proposals") or ()),
        "note": report.get("note", ""),
    }


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
