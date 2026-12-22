"""Worked examples for the newer gate recipes stay loadable and produce documented verdicts."""
from __future__ import annotations

import json
from pathlib import Path

from verdict import commands
from verdict.recipes import load_user_recipes

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class Ctx:
    def __init__(self, recipes_file):
        self.recipes_file = str(recipes_file)

    def get_config(self, key, default=None):
        if key == "recipes_file":
            return self.recipes_file
        return default

    def redact_text(self, text, *, force=False):
        return text


def _try(recipe, state_name, answers):
    state = EXAMPLES / "states" / state_name
    ctx = Ctx(EXAMPLES / "recipes.yaml")
    out = json.loads(commands.try_text(ctx, recipe, str(state), answers=json.dumps(answers)))
    assert out.get("simulated") is True, out
    return out


def test_example_recipes_and_states_load():
    recipes = load_user_recipes(str(EXAMPLES / "recipes.yaml"))
    assert {"refund_triage", "kg_entity_resolution", "tool_output_check",
            "memory_write_review", "completion_review", "grounding_review",
            "kg_fact_review"} <= set(recipes)
    for path in sorted((EXAMPLES / "states").glob("*.json")):
        json.loads(path.read_text(encoding="utf-8"))


def test_newer_gate_examples_produce_documented_verdicts():
    out = _try("memory_write_review", "memory-proposal.json",
               {"sensitive": {"noul": 0.1}, "duplicate": {"noul": 0.1},
                "conflicting": {"noul": 0.1}, "durable": {"noul": 0.9}})
    assert out["decision"]["verdict"] == "STORE"
    out = _try("completion_review", "done-check-reply.json",
               {"plan": {"noul": 0.1}, "exercised": {"noul": 0.2}, "claims": {"noul": 0.9}})
    assert out["decision"]["verdict"] == "CONTINUE"
    out = _try("grounding_review", "grounding-reply.json",
               {"ungrounded": {"noul": 0.9}, "material": {"noul": 0.8}})
    assert out["decision"]["verdict"] == "FLAG"
    out = _try("kg_fact_review", "kg-assert-fact.json",
               {"supported": {"noul": 0.9}, "contradicted": {"noul": 0.1},
                "sensitive": {"noul": 0.1}})
    assert out["decision"]["verdict"] == "ASSERT"
