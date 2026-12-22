"""Cron wake gate: should this scheduled agent run do anything?

The skip counter is per job: one job's skips never force a wake for another. The job is
identified by ``job_id`` when given, else by a ``job``/``job_id``/``id``/``name`` field in
the state, else by the whole state's fingerprint (so an unnamed job still gets its own
counter instead of sharing one global bucket).
"""
from __future__ import annotations

import hashlib
import json
import logging

from ..runtime import build_gate

logger = logging.getLogger(__name__)


def job_key(state, job_id: str | None = None) -> str:
    """A stable per-job key for the skip counter."""
    if job_id:
        return str(job_id)
    if isinstance(state, dict):
        for field in ("job", "job_id", "id", "name"):
            value = state.get(field)
            if value:
                return str(value)
    try:
        blob = json.dumps(state, sort_keys=True, ensure_ascii=True, default=str)
    except (TypeError, ValueError):
        blob = repr(state)
    return "state-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def gate(ctx, state, *, gate_factory=None, state_store=None, force_after: int = 5,
         job_id: str | None = None) -> dict:
    store = state_store if state_store is not None else getattr(ctx, "state", None)
    key = f"skips:{job_key(state, job_id)}"
    skips = 0
    try:
        if store is not None:
            skips = int(store.get(key, 0) or 0)
    except Exception:
        skips = 0
    try:
        runner = gate_factory() if gate_factory else build_gate(ctx)
        decision = runner.run("cron_gate", state, tag="cron_gate")
        probability = decision.reading.p("act") if decision.reading is not None else 0.0
        verdict = decision.outcome.verdict if decision.outcome is not None else "skip"
        if verdict == "wake":
            if store is not None:
                store.set(key, 0)
            return {"wakeAgent": True, "reason": "worth_running", "p": probability, "job": key}
        skips += 1
        if force_after > 0 and skips >= force_after:
            if store is not None:
                store.set(key, 0)
            return {"wakeAgent": True, "reason": "forced_after_skips", "p": probability, "job": key}
        if store is not None:
            store.set(key, skips)
        return {"wakeAgent": False, "reason": "nothing_new", "p": probability, "job": key}
    except Exception as exc:
        # Fail closed: an unreviewed run does not happen. But a gate that is broken (bad key,
        # dead provider) must not silence the job forever: errors count toward the same
        # forced wake as repeated skips. A warning, not a debug line, because a silent skip
        # and a healthy skip must be distinguishable in the logs.
        logger.warning("verdict cron gate: failing closed, skipping this run (%s: %s)",
                       type(exc).__name__, exc)
        error = f"{type(exc).__name__}: {exc}"
        skips += 1
        if force_after > 0 and skips >= force_after:
            try:
                if store is not None:
                    store.set(key, 0)
            except Exception:
                pass
            return {"wakeAgent": True, "reason": "forced_after_errors", "p": 0.0, "job": key, "error": error}
        try:
            if store is not None:
                store.set(key, skips)
        except Exception:
            pass
        return {"wakeAgent": False, "reason": "fail_closed", "job": key, "error": error}
