"""pre_verify hook: keep the agent going when an edited turn was never exercised.

After a turn that edited files, Hermes asks ``pre_verify`` whether the work is done. The
``done_check`` recipe judges the final reply: does it describe a plan, or claim a result
without reporting that the change was run or tested? ``CONTINUE`` keeps the agent going
with a message; ``FINISH`` lets the turn end.

Modes: ``off`` does nothing, ``shadow`` only logs, ``enforce`` acts and fails closed to a
nudge - a turn the gate could not judge is treated as unverified, never as finished. Hermes
bounds the number of nudges per turn (``max_verify_nudges``).
"""
from __future__ import annotations

import logging

from ..recipes import DONE_CHECK
from ..runtime import build_gate
from ..settings import Settings
from ..text import window

logger = logging.getLogger(__name__)


def conclude(answers):
    """Run the done-check policy on plain answers (tests, `try`)."""
    from ..schema import Reading
    return DONE_CHECK.policy.run(Reading(values=dict(answers), raw={}, spreads={}, confidences={}), {})


def _nudge(because: str) -> dict:
    return {"action": "continue",
            "message": f"[verdict] {because}. Run or test the change and report the actual "
                       "output before finishing."}


def make_hook(ctx, *, gate_factory=None):
    def pre_verify(final_response: str = "", changed_paths=None, attempt: int = 0, **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if settings.verify_gate == "off":
                return None
            if not str(final_response or "").strip() or not changed_paths:
                return None  # nothing edited and claimed: nothing to verify
            gate = gate_factory() if gate_factory else build_gate(ctx)
            # The verification evidence — a test run, a check — usually closes the reply;
            # keep the head and the tail so a closing "12 passed" is never cut off.
            shown, truncated = window(final_response, settings.verify_gate_chars)
            decision = gate.run("done_check", {
                "response": shown,
                "response_truncated": truncated,
                "changed_paths": [str(path) for path in list(changed_paths)[:50]],
                "attempt": int(attempt or 0),
            }, tag="verify_gate")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            because = outcome.because if outcome is not None else ""
            if settings.verify_gate == "shadow":
                logger.info("verdict verify gate (shadow): %s (%s)", verdict or "no-verdict", because)
                return None
            if verdict == "FINISH":
                return None
            if verdict == "CONTINUE":
                return _nudge(because)
            logger.warning("verdict verify gate: unusable verdict %r; failing closed", verdict)
            return _nudge(f"the completion check returned no usable verdict ({verdict or 'none'})")
        except Exception as exc:
            if settings is not None and settings.verify_gate in ("off", "shadow"):
                logger.debug("verdict verify gate: skipped (%s)", exc)
                return None
            logger.warning("verdict verify gate: failing closed (%s: %s)", type(exc).__name__, exc)
            return _nudge(f"the completion check could not run ({type(exc).__name__}: {exc}); "
                          "the edit is unverified")
    return pre_verify
