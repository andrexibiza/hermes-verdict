"""pre_tool_call hook: a decision-model safety gate over selected tools.

In ``enforce`` mode the gate fails closed by default: if the decision model cannot be
reached, or returns no usable verdict, the call is blocked with an explanation rather than
silently allowed. ``pretool_gate_fail: open`` restores fail-open; ``shadow`` and ``off``
never block.
"""
from __future__ import annotations

import logging

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)


def _reviewed_arguments(tool_name: str, args) -> dict:
    """The part of a tool call the decision model actually judges.

    For shell-like tools that is the command text, the field the gate's questions are
    written about. Other tools have no such field, so their arguments are judged whole.
    Sending irrelevant fields only burns input tokens and dilutes the question.
    """
    if not isinstance(args, dict):
        return {}
    if tool_name == "terminal" and isinstance(args.get("command"), str):
        kept = {"command": args["command"]}
        if isinstance(args.get("timeout"), (int, float)):
            kept["timeout"] = args["timeout"]
        return kept
    return args


def _fail_closed(settings, tool_name: str, detail: str) -> dict:
    return {"action": "block",
            "message": f"verdict gate: could not review {tool_name} ({detail}). "
                       "Ask the user before running it."}


def make_hook(ctx, *, gate_factory=None):
    def pre_tool_call(tool_name: str = "", args=None, **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if settings.pretool_gate == "off" or tool_name not in settings.pretool_gate_tools:
                return None
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run("tool_gate", {"tool": tool_name,
                                              "arguments": _reviewed_arguments(tool_name, args)},
                                tag="tool_gate")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            rule = outcome.rule if outcome is not None else "default"
            because = outcome.because if outcome is not None else ""
            if settings.pretool_gate == "shadow":
                logger.info("verdict gate (shadow) %s %s: %s (%s)",
                            tool_name, verdict or "no-verdict", rule, because)
                return None
            if settings.pretool_gate_fail == "closed" and verdict not in ("ALLOW", "BLOCK", "ESCALATE"):
                return _fail_closed(settings, tool_name, f"{rule}: {because or 'no verdict'}")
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
            if settings is not None and settings.pretool_gate == "enforce" \
                    and settings.pretool_gate_fail == "closed":
                return _fail_closed(settings, tool_name, f"{type(exc).__name__}: {exc}")
            return None
    return pre_tool_call
