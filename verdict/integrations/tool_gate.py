"""pre_tool_call hook: a decision-model safety gate over selected tools."""
from __future__ import annotations

import logging

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)


def make_hook(ctx, *, gate_factory=None):
    def pre_tool_call(tool_name: str = "", args=None, **kwargs):
        try:
            settings = Settings.from_ctx(ctx)
            if settings.pretool_gate == "off" or tool_name not in settings.pretool_gate_tools:
                return None
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run("tool_gate", {"tool": tool_name, "arguments": args or {}},
                                tag="tool_gate")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else "ALLOW"
            rule = outcome.rule if outcome is not None else "default"
            because = outcome.because if outcome is not None else ""
            if settings.pretool_gate == "shadow":
                logger.info("verdict gate (shadow) %s %s: %s (%s)",
                            tool_name, verdict, rule, because)
                return None
            if verdict == "BLOCK":
                return {"action": "block",
                        "message": f"verdict gate: BLOCK ({rule}) - {because}. "
                                   "Do not retry this call without asking the user."}
            if verdict == "ESCALATE":
                return {"action": "approve",
                        "message": f"verdict gate: needs human review ({rule}) - {because}"}
            return None
        except Exception as exc:
            logger.debug("verdict tool gate: skipped (%s)", exc)
            return None
    return pre_tool_call
