"""Uncertainty is a policy input: confidence, margin and bands are addressable keys."""
import pytest

from verdict.errors import SpecError
from verdict.policy import (Policy, Rule, at_least, at_most, between, condition_from_dict,
                            condition_to_dict, is_set)
from verdict.recipes import KG_TYPE, recipe_from_dict
from verdict.schema import Brief, Question, Reading

QUESTIONS = {"team": Question.pick("Which team?", {"billing": "Payments", "technical": "Bugs"}),
             "sure": Question.truth("Is it sure?")}


def reading(answers):
    questions = {qid: QUESTIONS[qid] for qid in answers}
    return Reading.from_wire(Brief.build({}, questions), answers)


def choice(selected, confidence, keys=("billing", "technical")):
    others = [key for key in keys if key != selected]
    spread = {selected: confidence}
    for key in others:
        spread[key] = (1.0 - confidence) / len(others)
    return {"choice": selected, "probabilities": spread}


def test_margin_is_the_gap_between_the_top_two_options():
    close = reading({"team": choice("billing", 0.6)})
    clear = reading({"team": choice("billing", 0.95)})
    policy = Policy("p", (Rule("close", at_most("margin:team", 0.3), "REVIEW",
                               "too close to call ({detail})"),), default="ROUTE")
    out = policy.run(close)
    assert out.verdict == "REVIEW" and out.rule == "close"
    assert "margin:team 0.20 <= 0.3" in out.because
    clear_out = policy.run(clear)
    assert clear_out.verdict == "ROUTE" and clear_out.trace[0]["matched"] is False


def test_confidence_key_reads_choice_spread_and_explicit_confidence():
    r = reading({"team": choice("billing", 0.95), "sure": {"noul": 0.5, "confidence": 0.9}})
    team = Policy("p", (Rule("weak", at_most("confidence:team", 0.9), "REVIEW"),), default="ROUTE")
    assert team.run(r).verdict == "ROUTE"
    sure = Policy("p", (Rule("trusted", at_least("confidence:sure", 0.8), "TRUSTED"),), default="REVIEW")
    assert sure.run(r).verdict == "TRUSTED"


def test_missing_confidence_or_margin_is_not_a_number():
    r = reading({"team": {"choice": "billing"}, "sure": {"noul": 0.5}})
    policy = Policy("p", (Rule("weak", at_most("confidence:team", 0.99), "REVIEW"),), default="ROUTE")
    out = policy.run(r)
    # Absent uncertainty must not look like certainty: the condition does not match and says why.
    assert out.verdict == "ROUTE"
    assert out.trace[0]["detail"] == "confidence:team is not a number"
    margin_policy = Policy("p", (Rule("close", at_most("margin:team", 0.99), "REVIEW"),), default="ROUTE")
    assert margin_policy.run(r).trace[0]["detail"] == "margin:team is not a number"


def test_context_overrides_a_derived_key():
    r = reading({"team": choice("billing", 0.6)})
    policy = Policy("p", (Rule("close", at_most("margin:team", 0.3), "REVIEW"),), default="ROUTE")
    assert policy.run(r, {"margin:team": 1.0}).verdict == "ROUTE"


def test_between_is_inclusive_and_round_trips():
    cond = condition_from_dict({"between": ["confidence:team", 0.3, 0.7]})
    assert condition_to_dict(cond) == {"between": ["confidence:team", 0.3, 0.7]}
    ok, detail = cond.check(reading({"team": choice("billing", 0.55)}), {})
    assert ok and "0.55" in detail and "0.3" in detail and "0.7" in detail
    inside_edge = cond.check(reading({"team": choice("billing", 0.7)}), {})
    outside = cond.check(reading({"team": choice("billing", 0.9)}), {})
    assert inside_edge[0] and not outside[0]
    assert between("confidence:team", 0.3, 0.7).check(reading({"team": choice("billing", 0.6)}), {})[0]


@pytest.mark.parametrize("bad", [
    {"between": ["team", 0.3]},
    {"between": ["team", 0.7, 0.3]},
    {"between": ["team", "low", 0.3]},
    {"between": [0.3, "team", 0.7]},
])
def test_between_rejects_bad_shapes(bad):
    with pytest.raises(SpecError):
        condition_from_dict(bad)


def test_dynamic_verdict_returns_the_answer_value():
    policy = Policy("p", (Rule("route", is_set("team"), "=team", "routed to {team}"),), default="REVIEW")
    out = policy.run(reading({"team": choice("billing", 0.9)}))
    assert out.verdict == "billing" and out.because == "routed to billing"


def test_user_recipe_expresses_an_abstain_band_and_routing():
    recipe = recipe_from_dict("triage", {
        "questions": {"team": {"type": "choice", "instructions": "Which team?",
                               "criteria": {"billing": "Payments", "technical": "Bugs"}}},
        "rules": [
            {"name": "uncertain", "when": {"between": ["confidence:team", 0.0, 0.7]},
             "verdict": "REVIEW", "because": "not settled ({detail})"},
            {"name": "route", "when": {"is_set": "team"}, "verdict": "=team",
             "because": "routed to {team}"},
        ],
        "default": "REVIEW"})
    brief = Brief.build({}, recipe.questions)
    settled = recipe.conclude(Reading.from_wire(brief, {"team": choice("billing", 0.92)}))
    assert settled.verdict == "billing" and settled.because == "routed to billing"
    unsettled = recipe.conclude(Reading.from_wire(brief, {"team": choice("billing", 0.6)}))
    assert unsettled.verdict == "REVIEW" and unsettled.rule == "uncertain"


def test_kg_type_is_a_policy_not_an_interpreter():
    assert KG_TYPE.interpret is None and KG_TYPE.policy is not None
    assert KG_TYPE.policy.name == "kg-type-v1"
    state = {"types": ["Person", "Organization"], "item": {"name": "x"}}
    keys = [key for key, _ in KG_TYPE.ask(state)["type"].options]
    brief = Brief.build(state, KG_TYPE.ask(state))
    typed = KG_TYPE.conclude(Reading.from_wire(brief, {"type": choice("Person", 0.9, keys)}))
    assert typed.verdict == "Person" and typed.rule == "typed" and "Person" in typed.because
    review = KG_TYPE.conclude(Reading.from_wire(brief, {"type": choice("Person", 0.5, keys)}))
    assert review.verdict == "REVIEW" and review.rule == "low_confidence"
    new_type = KG_TYPE.conclude(Reading.from_wire(brief, {"type": choice("new_type", 0.9, keys)}))
    assert new_type.verdict == "NEW_TYPE" and new_type.rule == "new_type"
    # Without a spread the type is still assigned: a missing confidence is not a low one.
    bare = KG_TYPE.conclude(Reading.from_wire(brief, {"type": {"choice": "Person"}}))
    assert bare.verdict == "Person"
