"""The `decide` tool: ask typed questions, or run a built-in recipe, from any workflow."""
from __future__ import annotations

import json
from typing import Any, Callable

from .endpoints import resolve_chain
from .errors import (BudgetError, ReadingError, RouteError, SpecError, UnsupportedBrief)
from .recipes import TOOL_RECIPES
from .runtime import build_gate
from .schema import Brief
from .settings import Settings

SCHEMA = {
    "name": "decide",
    "description": (
        "Ask a System One decision model typed questions about a state and get calibrated "
        "probabilities back (no generated text). Use for classification, routing, yes/no gates "
        "and scoring: e.g. 'which team owns this ticket?', 'is this message urgent?'. Question "
        "types: noul (probability a statement is true), choice (one option from criteria), score "
        "(ordered levels). Make judgments here; decide actions in code or reasoning. Pass either "
        "`questions` or a named `recipe` (`approval`, `tool_gate`). Every call is budget-checked, "
        "cached briefly and journaled."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "state": {
                "description": "What the questions are about: a string, or a JSON object with "
                               "descriptive keys that questions reference by path in backticks "
                               "(e.g. `ticket.body`).",
            },
            "questions": {
                "type": "object",
                "description": "Map of question id -> question, e.g. "
                               "{\"urgent\": {\"type\": \"noul\", \"instructions\": \"Does `message` convey urgency?\"}, "
                               "\"team\": {\"type\": \"choice\", \"instructions\": \"Which team should handle `message`?\", "
                               "\"criteria\": {\"billing\": \"Payments, refunds\", \"technical\": \"Bugs, outages\"}}}",
                "additionalProperties": {"type": "object"},
            },
            "recipe": {"type": "string", "enum": list(TOOL_RECIPES),
                       "description": "Optional named recipe with built-in questions and policy."},
            "tag": {"type": "string", "description": "Optional label recorded in the journal."},
            "dry_run": {"type": "boolean", "description": "Only estimate tokens and cost; send nothing."},
            "fresh": {"type": "boolean", "description": "Skip the decision cache for this call."},
        },
        "required": ["state"],
    },
}


def _secret(name: str) -> str:
    from .runtime import get_secret
    return get_secret(name)


def make_check(ctx):
    def check() -> bool:
        try:
            settings = Settings.from_ctx(ctx)
            routes = resolve_chain(settings.provider, model=settings.model,
                                   base_url=settings.base_url, usd_per_mtok=settings.usd_per_mtok)
            return any(route.key_optional or bool(_secret(route.key_env)) for route in routes)
        except Exception:
            return False
    return check


def _error(message: str, kind: str, status: int | None = None, extra: dict | None = None) -> str:
    out: dict[str, Any] = {"error": message, "kind": kind}
    if status is not None:
        out["status"] = status
    if extra:
        out.update(extra)
    return json.dumps(out, ensure_ascii=False)


def make_handler(ctx, *, gate_factory: Callable | None = None):
    def handler(args: dict, **kwargs) -> str:
        try:
            if not isinstance(args, dict) or args.get("state") is None:
                return _error("state is required", "invalid_request")
            recipe_name = str(args.get("recipe") or "").strip().lower()
            questions = args.get("questions")
            if recipe_name and questions:
                return _error("pass either questions or recipe, not both", "invalid_request")
            if recipe_name and recipe_name not in TOOL_RECIPES:
                return _error(f"unknown recipe {recipe_name!r}; choose one of {TOOL_RECIPES}",
                              "invalid_request")
            gate = gate_factory() if gate_factory is not None else build_gate(ctx)
            dry_run = bool(args.get("dry_run"))
            use_cache = not bool(args.get("fresh"))
            tag = str(args.get("tag") or "")
            if recipe_name:
                decision = gate.run(recipe_name, args["state"], tag=tag or recipe_name,
                                    dry_run=dry_run, use_cache=use_cache)
            else:
                if not isinstance(questions, dict):
                    return _error("questions is required (or pass a recipe)", "invalid_request")
                brief = Brief.build(args["state"], questions)
                decision = gate.ask(brief, tag=tag or "tool", dry_run=dry_run, use_cache=use_cache)
            return json.dumps(decision.as_dict(), ensure_ascii=False)
        except BudgetError as exc:
            return _error(str(exc), "budget_exceeded")
        except UnsupportedBrief as exc:
            return _error(str(exc), "unsupported")
        except ReadingError as exc:
            return _error(str(exc), "malformed")
        except RouteError as exc:
            return _error(str(exc), "provider_error", extra={"attempts": [dict(a) for a in exc.attempts]})
        except SpecError as exc:
            return _error(str(exc), "invalid_request")
        except ValueError as exc:
            return _error(str(exc), "invalid_request")
        except Exception as exc:  # never crash the agent loop
            return _error(f"{type(exc).__name__}: {exc}", "invalid_request")

    return handler
