import json

from verdict import commands, tool
from verdict.recipes import (KG_ASSERT, KG_CONFLICT, KG_INGEST, KG_MAINTAIN, KG_MERGE, KG_TYPE,
                             KG_TASKS)
from verdict.schema import Brief, Reading
from support import FakeCtx, build_gate, ok, settings


def decide(recipe, answers, state=None):
    state = state if state is not None else {"item": {"name": "x"}}
    brief = Brief.build(state, recipe.ask(state))
    return recipe.conclude(Reading.from_wire(brief, answers))


def noul(**values):
    return {key: {"noul": value} for key, value in values.items()}


def choice(selected, options, confidence=0.9):
    others = [option for option in options if option != selected]
    spread = {selected: confidence}
    for option in others:
        spread[option] = (1.0 - confidence) / len(others)
    return {"choice": selected, "probabilities": spread}


def test_kg_type_uses_supplied_ontology():
    state = {"kind": "entity", "item": {"name": "Waukesha"},
             "types": {"Place": "A location", "Person": "A human"}}
    questions = KG_TYPE.ask(state)
    keys = [key for key, _ in questions["type"].options]
    assert keys == ["Place", "Person", "new_type"]
    out = decide(KG_TYPE, {"type": choice("Place", keys)}, state)
    assert out.verdict == "Place" and out.rule == "typed"
    assert "Place" in out.because


def test_kg_type_flags_new_and_uncertain_types():
    state = {"types": ["Person", "Organization"]}
    keys = ["Person", "Organization", "new_type"]
    assert decide(KG_TYPE, {"type": choice("new_type", keys)}, state).verdict == "NEW_TYPE"
    uncertain = decide(KG_TYPE, {"type": choice("Person", keys, confidence=0.5)}, state)
    assert uncertain.verdict == "REVIEW" and uncertain.rule == "low_confidence"


def test_kg_type_defaults_by_kind():
    entity_keys = [key for key, _ in KG_TYPE.ask({"item": {}})["type"].options]
    relation_keys = [key for key, _ in KG_TYPE.ask({"kind": "relation"})["type"].options]
    assert "Person" in entity_keys and "new_type" in entity_keys
    assert "works_for" in relation_keys and "Person" not in relation_keys


def test_kg_ingest_policy():
    base = dict(in_scope=0.95, grounded=0.9, durable=0.9, duplicate=0.05, sensitive=0.0)
    assert decide(KG_INGEST, noul(**base)).verdict == "ADD"
    assert decide(KG_INGEST, noul(**{**base, "sensitive": 0.9})).verdict == "QUARANTINE"
    assert decide(KG_INGEST, noul(**{**base, "duplicate": 0.9})).verdict == "SKIP"
    assert decide(KG_INGEST, noul(**{**base, "in_scope": 0.1})).verdict == "SKIP"
    ungrounded = decide(KG_INGEST, noul(**{**base, "grounded": 0.2}))
    assert ungrounded.verdict == "REVIEW" and ungrounded.rule == "ungrounded"
    assert decide(KG_INGEST, noul(**{**base, "durable": 0.1})).verdict == "SKIP"
    mid = decide(KG_INGEST, noul(**{**base, "grounded": 0.6}))
    assert mid.verdict == "REVIEW" and mid.rule == "default"


def test_kg_assert_policy():
    base = dict(supported=0.9, contradicted=0.05, plausible=0.9, sensitive=0.0)
    assert decide(KG_ASSERT, noul(**base)).verdict == "ASSERT"
    assert decide(KG_ASSERT, noul(**{**base, "contradicted": 0.9})).verdict == "CONFLICT"
    assert decide(KG_ASSERT, noul(**{**base, "supported": 0.2})).verdict == "REJECT"
    assert decide(KG_ASSERT, noul(**{**base, "plausible": 0.1})).verdict == "REJECT"
    assert decide(KG_ASSERT, noul(**{**base, "sensitive": 0.8})).verdict == "REVIEW"
    assert decide(KG_ASSERT, noul(**{**base, "supported": 0.6})).verdict == "REVIEW"


def test_kg_merge_policy():
    base = dict(same_entity=0.95, type_compatible=0.9, conflicting=0.05, sensitive=0.0)
    merged = decide(KG_MERGE, noul(**base))
    assert merged.verdict == "MERGE" and merged.rule == "merge"
    assert decide(KG_MERGE, noul(**{**base, "type_compatible": 0.1})).verdict == "KEEP_SEPARATE"
    conflict = decide(KG_MERGE, noul(**{**base, "conflicting": 0.9}))
    assert conflict.verdict == "REVIEW" and conflict.rule == "conflict"
    possible = decide(KG_MERGE, noul(**{**base, "same_entity": 0.7}))
    assert possible.verdict == "REVIEW" and possible.rule == "possible"
    assert decide(KG_MERGE, noul(**{**base, "same_entity": 0.2})).verdict == "KEEP_SEPARATE"
    assert decide(KG_MERGE, noul(**{**base, "sensitive": 0.9})).verdict == "REVIEW"


def test_kg_conflict_policy():
    base = dict(same_scope=0.9, new_supported=0.9, new_quality=0.8, existing_quality=0.4,
                sensitive=0.0)
    assert decide(KG_CONFLICT, noul(**base)).verdict == "SUPERSEDE"
    assert decide(KG_CONFLICT, noul(**{**base, "same_scope": 0.1})).verdict == "KEEP_BOTH"
    keep = decide(KG_CONFLICT, noul(**{**base, "new_supported": 0.2, "new_quality": 0.2,
                                       "existing_quality": 0.9}))
    assert keep.verdict == "KEEP_EXISTING" and keep.rule == "keep_existing"
    assert decide(KG_CONFLICT, noul(**{**base, "new_supported": 0.6})).verdict == "REVIEW"
    assert decide(KG_CONFLICT, noul(**{**base, "sensitive": 0.8})).verdict == "REVIEW"


def test_kg_maintain_policy():
    base = dict(still_true=0.9, referenced=0.8, confidence=0.8, valuable=0.8, sensitive=0.0)
    assert decide(KG_MAINTAIN, noul(**base)).verdict == "KEEP"
    prune = decide(KG_MAINTAIN, noul(still_true=0.1, referenced=0.1, confidence=0.1,
                                     valuable=0.1, sensitive=0.0))
    assert prune.verdict == "PRUNE" and prune.rule == "prune"
    deprecate = decide(KG_MAINTAIN, noul(still_true=0.1, referenced=0.9, confidence=0.9,
                                         valuable=0.9, sensitive=0.0))
    assert deprecate.verdict == "DEPRECATE" and deprecate.rule == "deprecate"
    assert decide(KG_MAINTAIN, noul(**{**base, "referenced": 0.2, "confidence": 0.8})).verdict == "KEEP"
    assert decide(KG_MAINTAIN, noul(**{**base, "referenced": 0.2, "confidence": 0.5})).verdict == "REVIEW"
    assert decide(KG_MAINTAIN, noul(**{**base, "sensitive": 0.9})).verdict == "REVIEW"
    assert decide(KG_MAINTAIN, noul(**{**base, "still_true": 0.5})).verdict == "REVIEW"


MERGE_STATE = {"node_a": {"name": "Axl Ibiza", "type": "Person", "handles": ["andrexibiza"]},
               "node_b": {"name": "Axl Ibiza", "type": "Person", "handles": ["andrexibiza"]}}
MERGE_ANSWERS = {"same_entity": {"noul": 0.95}, "type_compatible": {"noul": 0.95},
                 "conflicting": {"noul": 0.05}, "sensitive": {"noul": 0.0}}


def test_graph_command_single_and_short(monkeypatch, tmp_path):
    path = tmp_path / "pair.json"
    path.write_text(json.dumps(MERGE_STATE), encoding="utf-8")
    h = build_gate(tmp_path, [ok(MERGE_ANSWERS)], settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.graph_text(Ctx(), f"merge {path}"))
    assert out["decision"]["verdict"] == "MERGE" and out["decision"]["rule"] == "merge"
    assert out["recipe"] == "kg_merge"
    body = json.loads(h.transport.calls[0]["payload"])
    assert body["state"]["node_a"]["name"] == "Axl Ibiza"

    h2 = build_gate(tmp_path, [ok(MERGE_ANSWERS)], settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h2.gate)
    short = json.loads(commands.graph_text(Ctx(), f"merge {path}", short=True))
    assert set(short) == {"verdict", "rule", "because"}
    assert short["verdict"] == "MERGE" and short["rule"] == "merge"
    assert "same entity" in short["because"]


def test_graph_command_batch_and_alias(monkeypatch, tmp_path):
    path = tmp_path / "pairs.json"
    path.write_text(json.dumps([MERGE_STATE, {**MERGE_STATE,
                                              "node_b": {"name": "Someone Else"}}]),
                    encoding="utf-8")
    answers = [ok(MERGE_ANSWERS),
               ok({"same_entity": {"noul": 0.05}, "type_compatible": {"noul": 0.95},
                   "conflicting": {"noul": 0.05}, "sensitive": {"noul": 0.0}})]
    h = build_gate(tmp_path, answers, settings_obj=settings(recipes_file=""))
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.graph_text(Ctx(), f"kg_merge {path}", short=True))
    assert out["recipe"] == "kg_merge" and out["count"] == 2
    assert out["results"][0]["decision"]["verdict"] == "MERGE"
    assert out["results"][1]["decision"]["verdict"] == "KEEP_SEPARATE"
    assert out["results"][1]["index"] == 1


def test_graph_command_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "build_gate", lambda ctx: None)
    assert "usage: hermes verdict graph" in commands.graph_text(Ctx(), "")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{nope", encoding="utf-8")
    assert "could not read state" in commands.graph_text(Ctx(), f"merge {bad_json}")
    assert "could not read state" in commands.graph_text(Ctx(), f"merge {tmp_path / 'missing.json'}")
    good = tmp_path / "state.json"
    good.write_text(json.dumps(MERGE_STATE), encoding="utf-8")
    unknown = json.loads(commands.graph_text(Ctx(), f"nope {good}"))
    assert "unknown graph task" in unknown["error"]
    assert set(KG_TASKS) == {"type", "ingest", "assert", "merge", "conflict", "maintain"}


def test_tool_runs_a_kg_recipe(tmp_path):
    h = build_gate(tmp_path, [ok(MERGE_ANSWERS)], settings_obj=settings(recipes_file=""))
    handler = tool.make_handler(FakeCtx(), gate_factory=lambda: h.gate)
    out = json.loads(handler({"state": MERGE_STATE, "recipe": "kg_merge"}))
    assert out["decision"]["verdict"] == "MERGE"


class Ctx:
    def __init__(self, **config):
        self.config = config

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def redact_text(self, text, *, force=False):
        return text
