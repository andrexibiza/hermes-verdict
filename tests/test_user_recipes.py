import json

import pytest

from verdict import recipes, tool
from verdict.errors import SpecError
from verdict.policy import (Policy, Rule, all_of, any_of, at_least, at_most, condition_from_dict,
                            condition_to_dict, equals, is_set, not_, policy_to_dict)
from verdict.recipes import Recipe, get, load_user_recipes, recipe_from_dict
from verdict.schema import Brief, Question, Reading
from support import FakeCtx, build_gate, ok, settings

SIMPLE = {
    "questions": {
        "angry": {"type": "noul", "instructions": "Does `message` sound angry?"},
        "team": {"type": "choice", "instructions": "Which team?",
                 "criteria": {"billing": "Payments", "technical": "Bugs"}},
    },
    "rules": [
        {"name": "anger", "when": {"at_least": ["angry", 0.7]}, "verdict": "ESCALATE",
         "because": "customer sounds angry ({detail})"},
        {"name": "billing", "when": {"all": [{"equals": ["team", "billing"]},
                                              {"not": {"is_set": "vip"}}]}, "verdict": "BILLING"},
    ],
    "default": "TRIAGE",
    "guards": [{"name": "vip_guard", "when": {"is_set": "vip"}, "verdict": "ESCALATE"}],
}


def test_condition_round_trip():
    cond = all_of(at_least("a", 0.5), any_of(at_most("b", 2), equals("c", "x")), not_(is_set("flag")))
    again = condition_from_dict(condition_to_dict(cond))
    assert condition_to_dict(again) == condition_to_dict(cond)


def test_policy_round_trip():
    policy = Policy("p", (Rule("r1", at_least("x", 0.5), "YES", "why"),), "NO",
                    (Rule("g", is_set("flag"), "GUARD", "guard"),))
    again = Policy.from_dict("p", policy_to_dict(policy))
    reading = type("R", (), {"values": {"x": 0.9}})()
    assert again.run(reading, {}).verdict == "YES"
    assert again.run(reading, {"flag": True}).verdict == "GUARD"


@pytest.mark.parametrize("bad", [
    None, [], {}, {"at_least": ["x"]}, {"at_least": ["x", "high"]}, {"at_least": ["", 1]},
    {"equals": ["x"]}, {"is_set": ""}, {"all": []}, {"any": "x"}, {"unknown": ["x", 1]},
    {"at_least": ["x", 0.5], "at_most": ["x", 1]},
])
def test_bad_conditions_are_rejected(bad):
    with pytest.raises(SpecError):
        condition_from_dict(bad)


def test_recipe_from_dict_validates():
    recipe = recipe_from_dict("triage", SIMPLE)
    assert recipe.name == "triage" and recipe.policy.default == "TRIAGE"
    assert set(recipe.questions) == {"angry", "team"}
    with pytest.raises(SpecError):
        recipe_from_dict("bad", {"questions": {}})
    with pytest.raises(SpecError):
        recipe_from_dict("bad", {"questions": SIMPLE["questions"]})  # no default
    with pytest.raises(SpecError):
        recipe_from_dict("bad", {"questions": SIMPLE["questions"], "default": "X",
                                 "rules": [{"name": "a", "when": {"at_least": ["x", 1]},
                                            "verdict": "Y"}, {"name": "a", "when": {"is_set": "z"},
                                                              "verdict": "Y"}]})


def test_load_user_recipes_json_and_yaml(tmp_path):
    json_file = tmp_path / "recipes.json"
    json_file.write_text(json.dumps({"recipes": {"triage": SIMPLE}}), encoding="utf-8")
    loaded = load_user_recipes(json_file)
    assert list(loaded) == ["triage"]
    assert loaded["triage"].policy.name == "triage-custom"

    yaml_file = tmp_path / "recipes.yaml"
    yaml_file.write_text(
        "recipes:\n  triage:\n    questions:\n      angry:\n        type: noul\n"
        "        instructions: Is it angry?\n    rules:\n      - name: anger\n"
        "        when: {at_least: [angry, 0.7]}\n        verdict: ESCALATE\n    default: OK\n",
        encoding="utf-8")
    loaded = load_user_recipes(yaml_file)
    assert loaded["triage"].policy.default == "OK"


def test_load_user_recipes_errors(tmp_path):
    assert load_user_recipes(tmp_path / "missing.yaml") == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(SpecError):
        load_user_recipes(broken)
    shadow = tmp_path / "shadow.json"
    shadow.write_text(json.dumps({"recipes": {"approval": SIMPLE}}), encoding="utf-8")
    with pytest.raises(SpecError):
        load_user_recipes(shadow)
    shape = tmp_path / "shape.json"
    shape.write_text(json.dumps({"recipes": []}), encoding="utf-8")
    with pytest.raises(SpecError):
        load_user_recipes(shape)


def test_builtin_recipes_ignore_a_broken_user_file(tmp_path):
    broken = tmp_path / "recipes.json"
    broken.write_text("{oops", encoding="utf-8")
    assert get("approval", path=broken) is recipes.APPROVAL
    with pytest.raises(SpecError):
        get("triage", path=broken)


def test_gate_runs_a_user_recipe(tmp_path):
    path = tmp_path / "recipes.json"
    path.write_text(json.dumps({"recipes": {"triage": SIMPLE}}), encoding="utf-8")
    answers = {"angry": {"noul": 0.9}, "team": {"choice": "billing"}}
    h = build_gate(tmp_path, [ok(answers)], settings_obj=settings(recipes_file=str(path)))
    decision = h.gate.run("triage", {"message": "this is unacceptable"})
    assert decision.outcome.verdict == "ESCALATE"
    assert decision.outcome.rule == "anger"
    assert "customer sounds angry" in decision.outcome.because
    body = json.loads(h.transport.calls[0]["payload"])
    assert body["questions"]["angry"]["type"] == "noul"


def test_gate_user_recipe_guard_and_unknown(tmp_path):
    path = tmp_path / "recipes.json"
    path.write_text(json.dumps({"recipes": {"triage": SIMPLE}}), encoding="utf-8")
    answers = {"angry": {"noul": 0.1}, "team": {"choice": "technical"}}
    h = build_gate(tmp_path, [ok(answers)], settings_obj=settings(recipes_file=str(path)))
    decision = h.gate.run("triage", {"message": "help"})
    assert decision.outcome.verdict == "TRIAGE"
    with pytest.raises(SpecError):
        h.gate.run("nope", {"x": 1})


def test_tool_runs_a_user_recipe(tmp_path):
    path = tmp_path / "recipes.json"
    path.write_text(json.dumps({"recipes": {"triage": SIMPLE}}), encoding="utf-8")
    h = build_gate(tmp_path, [ok({"angry": {"noul": 0.9}, "team": {"choice": "billing"}})],
                   settings_obj=settings(recipes_file=str(path)))
    handler = tool.make_handler(FakeCtx(), gate_factory=lambda: h.gate)
    out = json.loads(handler({"state": {"message": "unacceptable"}, "recipe": "triage"}))
    assert out["decision"]["verdict"] == "ESCALATE"


def test_shipped_examples_load_and_validate():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    loaded = load_user_recipes(root / "examples" / "recipes.yaml")
    assert set(loaded) == {"refund_triage", "kg_entity_resolution", "tool_output_check",
                           "memory_write_review", "completion_review", "grounding_review",
                           "kg_fact_review"}
    for recipe in loaded.values():
        assert recipe.policy is not None and recipe.questions
    resolution = loaded["kg_entity_resolution"]
    brief = Brief.build({"node_a": {}, "node_b": {}}, resolution.ask({"node_a": {}, "node_b": {}}))
    reading = Reading.from_wire(brief, {"same_entity": {"noul": 0.95}, "same_domain": {"noul": 0.9},
                                        "conflict": {"noul": 0.05}})
    assert resolution.conclude(reading).verdict == "MERGE"
