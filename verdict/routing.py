"""Route intelligence: local/free preference, confidence/latency fallback, and disagreement.

All of this is opt-in: without ``local_first`` or ``disagreement_mode`` configured the route
chain behaves exactly as before. Helpers stay small and deterministic so routing decisions can
be tested without a network.
"""
from __future__ import annotations

from typing import Any, Mapping

from .policy import Outcome


def is_preferred(route) -> bool:
    """A local or free route: loopback/ollama, or any route priced at zero."""
    if bool(getattr(route, "local", False)):
        return True
    return float(getattr(route, "price_per_token", 1.0)) <= 0.0


def order_routes(routes, *, local_first: bool) -> list:
    """Stable partition: preferred routes first when *local_first* is on."""
    routes = list(routes)
    if not local_first:
        return routes
    return [route for route in routes if is_preferred(route)] + [
        route for route in routes if not is_preferred(route)]


def _kind_map(source) -> Mapping[str, str]:
    if source is None:
        return {}
    if isinstance(source, Mapping):
        return source
    try:
        return {qid: question.kind for qid, question in source.items}
    except Exception:
        try:
            return {qid: question.kind for qid, question in source.questions.items()}
        except Exception:
            return {}


def reading_confidence(reading, kinds: Mapping[str, str] | None = None, *,
                       brief=None) -> float:
    """How settled the model's answers are, in 0..1.

    An explicit ``confidence`` on any answer is used as given. A ``noul`` probability (checked
    against the brief's question kinds, never guessed from the numeric value) contributes
    ``max(p, 1-p)`` (0.5 is a coin flip, 1.0 is certain), and a choice-spread probability
    contributes its chosen option's probability. Scores in [0, 1] are not probabilities. With
    nothing to measure, returns 1.0 so a route is not rejected for lack of a confidence field.
    """
    if reading is None:
        return 1.0
    kinds = _kind_map(brief if brief is not None else kinds)
    scores: list[float] = []
    values = getattr(reading, "values", {}) or {}
    confidences = getattr(reading, "confidences", {}) or {}
    spreads = getattr(reading, "spreads", {}) or {}
    for qid, value in values.items():
        if qid in confidences:
            scores.append(float(confidences[qid]))
        elif (kinds.get(qid) == "noul" and isinstance(value, (int, float))
              and not isinstance(value, bool) and 0.0 <= float(value) <= 1.0):
            scores.append(max(float(value), 1.0 - float(value)))
        elif isinstance(value, str) and qid in spreads and value in spreads[qid]:
            scores.append(float(spreads[qid][value]))
    return min(scores) if scores else 1.0


def local_fallback_reason(route, reading, latency_ms: int, settings: Any,
                          *, has_alternative: bool,
                          kinds: Mapping[str, str] | None = None,
                          brief=None) -> str | None:
    """Why a preferred route should not be accepted on this call, or None to accept it."""
    if not bool(getattr(settings, "local_first", False)):
        return None
    if not has_alternative or not is_preferred(route):
        return None
    minimum = float(getattr(settings, "local_first_min_confidence", 0.0) or 0.0)
    if minimum > 0.0 and reading_confidence(reading, kinds, brief=brief) < minimum:
        return "low_confidence"
    ceiling = float(getattr(settings, "local_first_max_latency_ms", 0.0) or 0.0)
    if ceiling > 0.0 and float(latency_ms) > ceiling:
        return "slow_response"
    return None


def disagreement_enabled(settings: Any, recipe_name: str) -> bool:
    mode = str(getattr(settings, "disagreement_mode", "off") or "off").strip().lower()
    if mode == "off":
        return False
    recipes = getattr(settings, "disagreement_recipes", ()) or ()
    return str(recipe_name) in {str(name) for name in recipes}


# The action a disagreement takes, per build-in recipe. These are the guarded actions from
# the recipes themselves: human look, block, keep working, mark, flag, or dispatch.
_DISAGREEMENT_FALLBACK = {
    "approval": ("ESCALATE", "a person should decide"),
    "tool_gate": ("BLOCK", "block the high-stakes tool call"),
    "memory_gate": ("BLOCK", "block the memory write"),
    "done_check": ("CONTINUE", "keep the agent working until the result is clearer"),
    "verify_gate": ("CONTINUE", "keep the agent working until the result is clearer"),
    "inbound_triage": ("RESPOND", "dispatch rather than risk dropping a message"),
    "grounding": ("FLAG", "mark the reply unverified"),
    "tool_result": ("flag", "flag the result for a closer look"),
}


def disagreement_outcome(recipe_name: str, primary_verdict: str, secondary_verdict: str,
                         primary_route: str, secondary_route: str) -> Outcome:
    """A fail-closed Outcome describing the disagreement between two routes."""
    fallback, why = _DISAGREEMENT_FALLBACK.get(
        str(recipe_name), ("ESCALATE", "escalate to a person"))
    return Outcome(str(fallback), "disagreement",
                   f"decision routes disagreed ({primary_route}: {primary_verdict or '-'} vs "
                   f"{secondary_route}: {secondary_verdict or '-'}); {why}")


def disagreement_unavailable_outcome(recipe_name: str, primary_verdict: str,
                                     reason: str) -> Outcome:
    """A fail-closed Outcome when enforce mode cannot obtain the second opinion."""
    fallback, why = _DISAGREEMENT_FALLBACK.get(
        str(recipe_name), ("ESCALATE", "escalate to a person"))
    return Outcome(str(fallback), "disagreement",
                   f"could not get a second opinion to confirm {primary_verdict or '-'} "
                   f"({reason}); {why}")
