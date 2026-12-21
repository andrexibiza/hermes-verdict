"""transform_tool_result hook: flag tool results that look like failures (opt-in).

Runs after a tool returns, asks the `tool_result` recipe whether the output looks like a
failure, and (in `hint` mode) appends one `[verdict]` line so the model notices a loop
before retrying blindly. Fail-open; `shadow` only logs.
"""
from __future__ import annotations

import logging

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)
_SKIP_TOOLS = {"decide"}


def make_hook(ctx, *, gate_factory=None):
    def transform_tool_result(tool_name: str = "", args=None, result=None, status=None,
                              error_type=None, error_message=None, **kwargs):
        try:
            settings = Settings.from_ctx(ctx)
            if settings.posttool_review == "off" or tool_name in _SKIP_TOOLS:
                return None
            if settings.posttool_review_tools and tool_name not in settings.posttool_review_tools:
                return None
            if not isinstance(result, str) or not result.strip():
                return None
            gate = gate_factory() if gate_factory else build_gate(ctx)
            state = {
                "tool": tool_name,
                "arguments": args or {},
                "status": status or "",
                "error_type": error_type or "",
                "error_message": error_message or "",
                "result": result[: max(200, int(settings.posttool_review_chars))],
            }
            decision = gate.run("tool_result", state, tag="tool_result")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else "ok"
            if verdict != "flag":
                return None
            because = outcome.because if outcome is not None else ""
            if settings.posttool_review == "shadow":
                logger.info("verdict post-tool (shadow) %s: %s", tool_name, because)
                return None
            transient = decision.reading.p("transient") if decision.reading is not None else 0.0
            advice = ("consider retrying or adjusting the call" if transient >= 0.6
                      else "consider a different approach before retrying")
            return (result + f"\n\n[verdict] This tool result looks like a failure ({because}). "
                    f"Check it before continuing; {advice}.")
        except Exception as exc:
            logger.debug("verdict post-tool review: skipped (%s)", exc)
            return None
    return transform_tool_result
