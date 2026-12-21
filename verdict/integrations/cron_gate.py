"""Cron wake gate: should this scheduled agent run do anything?"""
from __future__ import annotations

import logging

from ..runtime import build_gate

logger = logging.getLogger(__name__)


def gate(ctx, state, *, gate_factory=None, state_store=None, force_after: int = 5) -> dict:
    store = state_store if state_store is not None else getattr(ctx, "state", None)
    skips = 0
    try:
        if store is not None:
            skips = int(store.get("skips", 0) or 0)
    except Exception:
        skips = 0
    try:
        runner = gate_factory() if gate_factory else build_gate(ctx)
        decision = runner.run("cron_gate", state, tag="cron_gate")
        probability = decision.reading.p("act") if decision.reading is not None else 0.0
        verdict = decision.outcome.verdict if decision.outcome is not None else "skip"
        if verdict == "wake":
            if store is not None:
                store.set("skips", 0)
            return {"wakeAgent": True, "reason": "worth_running", "p": probability}
        skips += 1
        if force_after > 0 and skips >= force_after:
            if store is not None:
                store.set("skips", 0)
            return {"wakeAgent": True, "reason": "forced_after_skips", "p": probability}
        if store is not None:
            store.set("skips", skips)
        return {"wakeAgent": False, "reason": "nothing_new", "p": probability}
    except Exception as exc:
        logger.debug("verdict cron gate: fail-open (%s)", exc)
        return {"wakeAgent": True, "reason": "fail_open"}
