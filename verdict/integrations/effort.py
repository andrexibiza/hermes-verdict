"""llm_request middleware: pick the reasoning effort and the model for the turn.

One depth decision (``quick`` / ``standard`` / ``deep``) drives two optional rewrites of the
request: the effort level (``effort_enabled``) and the model (``model_route_enabled``).
Both act only on allowlisted models, and effort only where the route already carries an
effort field - the middleware never adds a carrier or invents a level.

Fail-closed: when a rewrite applies to a turn but the decision cannot be made, the request
is raised to the deepest configured effort level and/or the configured deep model instead of
being left at a possibly-too-low default. Model routing without a deep model cannot engage
at all: there would be no conservative target to fail to.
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


def model_for(verdict: str, settings: Settings) -> str:
    """The model a depth verdict routes to; empty means keep the configured model."""
    if verdict == "quick":
        return settings.model_route_quick
    if verdict == "deep":
        return settings.model_route_deep
    return ""


def _model_takes_effort(settings: Settings, model: str) -> bool:
    return any(str(model or "").startswith(prefix) for prefix in settings.effort_models)


def _strip_carrier(request: dict) -> bool:
    """Remove an existing effort carrier when rerouting to a model that rejects it."""
    carrier = find_carrier(request)
    if carrier is None:
        return False
    container, key = carrier
    container.pop(key, None)
    if container is not request and not container:
        if request.get("reasoning") is container:
            request.pop("reasoning", None)
        else:
            extra = request.get("extra_body")
            if isinstance(extra, dict) and extra.get("reasoning") is container:
                extra.pop("reasoning", None)
                if not extra:
                    request.pop("extra_body", None)
    return True


def _applies(settings: Settings, model: str, request: dict) -> tuple[bool, bool]:
    """(effort routing applies, model routing applies) for this request."""
    effort_on = False
    if settings.effort_enabled and any(model.startswith(prefix) for prefix in settings.effort_models):
        carrier = find_carrier(request)
        if carrier is not None and carrier[0][carrier[1]] in settings.effort_levels:
            effort_on = True
    route_on = bool(
        settings.model_route_enabled and settings.model_route_deep
        and any(model.startswith(prefix) for prefix in settings.model_route_models)
        and isinstance(request.get("model"), str) and request.get("model"))
    return effort_on, route_on


def _fail_closed(request: dict, settings: Settings | None, effort_on: bool, route_on: bool):
    """The conservative rewrite for a turn whose decision could not be made."""
    if settings is None:
        return None
    new_request = copy.deepcopy(request)
    reasons = []
    target = settings.model_route_deep if route_on and settings.model_route_deep else ""
    if effort_on and settings.effort_levels:
        if target and not _model_takes_effort(settings, target):
            if _strip_carrier(new_request):
                reasons.append(f"effort stripped for model {target}")
        else:
            carrier = find_carrier(new_request)
            if carrier is not None:
                container, key = carrier
                deepest = settings.effort_levels[-1]
                if container[key] != deepest:
                    reasons.append(f"effort {container[key]}->{deepest}")
                    container[key] = deepest
    if target:
        current = str(new_request.get("model") or "")
        if current != target:
            reasons.append(f"model {current}->{target}")
            new_request["model"] = target
    if not reasons:
        return None
    return {"request": new_request, "source": "verdict", "reason": f"{', '.join(reasons)} (fail closed)"}


def make_middleware(ctx, *, gate_factory=None):
    def middleware(request=None, **kwargs):
        settings = None
        effort_on = route_on = False
        try:
            settings = Settings.from_ctx(ctx)
            request = request or {}
            model = str(kwargs.get("model") or "")
            effort_on, route_on = _applies(settings, model, request)
            if not effort_on and not route_on:
                logger.debug("verdict effort: no routing applies to model %s", model)
                return None
            text = last_user_text(request.get("messages") or [])
            if not text.strip():
                return None
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run("effort", {"request": text[:4000]}, tag="effort")
            if decision.outcome is None:
                raise RuntimeError("no usable verdict")
            verdict = decision.outcome.verdict
            new_request = copy.deepcopy(request)
            reasons = []
            target = model_for(verdict, settings) if route_on else ""
            rerouting = bool(target and target != new_request.get("model"))
            if effort_on:
                if rerouting and not _model_takes_effort(settings, target):
                    if _strip_carrier(new_request):
                        reasons.append(f"effort stripped for model {target}")
                else:
                    carrier = find_carrier(new_request)
                    if carrier is not None:
                        container, key = carrier
                        chosen = level_for(verdict, settings.effort_levels)
                        if container[key] != chosen:
                            reasons.append(f"effort {container[key]}->{chosen}")
                            container[key] = chosen
            if rerouting:
                reasons.append(f"model {new_request.get('model')}->{target}")
                new_request["model"] = target
            if not reasons:
                return None
            return {"request": new_request, "source": "verdict",
                    "reason": f"{', '.join(reasons)} ({verdict})"}
        except Exception as exc:
            logger.warning("verdict effort: failing closed (%s: %s)", type(exc).__name__, exc)
            try:
                return _fail_closed(request or {}, settings, effort_on, route_on)
            except Exception:
                return None
    return middleware
