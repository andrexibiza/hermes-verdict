"""transform_tool_result hook: flag tool results that look like failures (opt-in).

Runs after a tool returns, asks the `tool_result` recipe whether the output looks like a
failure, and (in `hint` mode) appends one `[verdict]` line so the model notices a loop
before retrying blindly. Fail-closed: when the review cannot run, or returns no usable
verdict, the result is marked unverified instead of passing as reviewed. `shadow` only logs.
"""
from __future__ import annotations

import logging

from ..runtime import build_gate
from ..settings import Settings
from ..text import window

logger = logging.getLogger(__name__)
_SKIP_TOOLS = {"decide"}


def _unverified(result: str, detail: str) -> str:
    return (result + f"\n\n[verdict] Post-tool review could not run ({detail}); "
            "treat this result as unverified.")


def make_hook(ctx, *, gate_factory=None):
    def transform_tool_result(tool_name: str = "", args=None, result=None, status=None,
                              error_type=None, error_message=None, **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if settings.posttool_review == "off" or tool_name in _SKIP_TOOLS:
                return None
            if settings.posttool_review_tools and tool_name not in settings.posttool_review_tools:
                return None
            if not isinstance(result, str) or not result.strip():
                return None
        except Exception as exc:
            logger.warning("verdict post-tool review: failing closed (%s: %s)",
                           type(exc).__name__, exc)
            if isinstance(result, str) and result.strip():
                return _unverified(result, f"{type(exc).__name__}: {exc}")
            return None
        try:
            gate = gate_factory() if gate_factory else build_gate(ctx)
            # Errors at the end of a long output matter most; keep the head and the tail.
            shown, truncated = window(result, settings.posttool_review_chars)
            state = {
                "tool": tool_name,
                "arguments": args or {},
                "status": status or "",
                "error_type": error_type or "",
                "error_message": error_message or "",
                "result": shown,
                "result_truncated": truncated,
            }
            decision = gate.run("tool_result", state, tag="tool_result")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            because = outcome.because if outcome is not None else ""
            if verdict == "ok":
                return None
            if verdict == "flag":
                if settings.posttool_review == "shadow":
                    logger.info("verdict post-tool (shadow) %s: %s", tool_name, because)
                    return None
                transient = (decision.reading.p("transient")
                             if decision.reading is not None else 0.0)
                advice = ("consider retrying or adjusting the call" if transient >= 0.6
                          else "consider a different approach before retrying")
                return (result + f"\n\n[verdict] This tool result looks like a failure "
                        f"({because}). Check it before continuing; {advice}.")
            if settings.posttool_review == "shadow":
                logger.info("verdict post-tool (shadow) %s: %s (%s)", tool_name,
                            verdict or "no verdict", because or "no usable verdict")
                return None
            return (result + f"\n\n[verdict] Post-tool review returned no usable verdict "
                    f"({verdict or 'none'}); treat this result as unverified.")
        except Exception as exc:
            logger.warning("verdict post-tool review: failing closed (%s: %s)",
                           type(exc).__name__, exc)
            if settings is not None and settings.posttool_review == "shadow":
                return None
            return _unverified(result, f"{type(exc).__name__}: {exc}")
    return transform_tool_result
