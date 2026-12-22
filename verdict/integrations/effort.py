"""llm_request middleware: pick the reasoning effort for the turn with a decision model.

Fail-closed: when routing applies to a turn (enabled, model allowlisted, carrier present)
but the decision cannot be made, the request is raised to the deepest configured effort
level instead of being left at a possibly-too-low default.
"""
from __future__ import annotations

import copy
import logging

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)


def find_carrier(request: dict):
    """Return (container, key) for an existing effort carrier, or None."""
    if isinstance(request.get("reasoning_effort"), str):
        return request, "reasoning_effort"
    reasoning = request.get("reasoning")
    if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str):
        return reasoning, "effort"
    extra = request.get("extra_body")
    if isinstance(extra, dict) and isinstance(extra.get("reasoning"), dict) \
            and isinstance(extra["reasoning"].get("effort"), str):
        return extra["reasoning"], "effort"
    return None


def last_user_text(messages) -> str:
    for message in reversed(messages or []):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [part.get("text", "") for part in content
                     if isinstance(part, dict) and part.get("type") == "text"]
            return "\n".join(part for part in parts if part)
    return ""


def level_for(verdict: str, levels) -> str:
    """Map a depth verdict (quick|standard|deep) onto the configured effort levels."""
    options = list(levels)
    if not options:
        return verdict
    if verdict == "quick":
        return options[0]
    if verdict == "deep":
        return options[-1]
    return options[min(1, len(options) - 1)]


def _retarget(request, chosen: str, why: str):
    new_request = copy.deepcopy(request)
    new_carrier = find_carrier(new_request)
    if new_carrier is None:  # pragma: no cover - same shape as the original
        return None
    container, key = new_carrier
    current = container[key]
    if chosen == current:
        return None
    container[key] = chosen
    return {"request": new_request, "source": "verdict",
            "reason": f"effort {current}->{chosen} ({why})"}


def make_middleware(ctx, *, gate_factory=None):
    def middleware(request=None, **kwargs):
        settings = None
        routing = False
        try:
            settings = Settings.from_ctx(ctx)
            if not settings.effort_enabled:
                return None
            model = str(kwargs.get("model") or "")
            if not any(model.startswith(prefix) for prefix in settings.effort_models):
                logger.debug("verdict effort: model %s not in effort_models", model)
                return None
            carrier = find_carrier(request or {})
            if carrier is None:
                logger.debug("verdict effort: no reasoning carrier on model %s", model)
                return None
            container, key = carrier
            current = container[key]
            if current not in settings.effort_levels:
                logger.debug("verdict effort: carrier level %r not in %s", current, settings.effort_levels)
                return None
            text = last_user_text((request or {}).get("messages") or [])
            if not text.strip():
                return None
            routing = True
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run("effort", {"request": text[:4000]}, tag="effort")
            if decision.outcome is None:
                raise RuntimeError("no usable verdict")
            verdict = decision.outcome.verdict
            return _retarget(request, level_for(verdict, settings.effort_levels), verdict)
        except Exception as exc:
            logger.warning("verdict effort: failing closed (%s: %s)", type(exc).__name__, exc)
            if routing and settings is not None and settings.effort_levels:
                try:
                    return _retarget(request, settings.effort_levels[-1], "fail closed")
                except Exception:
                    return None
            return None
    return middleware
