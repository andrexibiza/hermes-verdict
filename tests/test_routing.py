"""Local/free-first routing fallbacks and optional high-stakes disagreement checks."""
from __future__ import annotations

from verdict import routing
from verdict.schema import Brief, Question, Reading
from support import build_gate, ok, settings


def _brief():
    return Brief.build({"note": "hello"}, {"q": Question.truth("?")})


def _approval_wire(policy_cover=0.9, harm=0.0):
    return {"harm": {"score": harm}, "policy_cover": {"noul": policy_cover},
            "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
            "remote_egress": {"noul": 0.0}}


def _state():
    return {"command": "rm -rf build", "operator_policy": "routine cleanups are allowed"}


def test_reading_confidence_uses_explicit_certainty_and_noul_margin():
    noul = {"q": "noul"}
    assert routing.reading_confidence(Reading(values={"q": 0.55}, raw={}, spreads={},
                                              confidences={}), noul) == 0.55
    assert routing.reading_confidence(Reading(values={"q": 0.9}, raw={}, spreads={},
                                              confidences={"q": 0.4}), noul) == 0.4
    assert routing.reading_confidence(Reading(values={"c": "a"}, raw={},
                                              spreads={"c": {"a": 0.8, "b": 0.2}},
                                              confidences={"c": 0.8}),
                                      {"c": "choice"}) == 0.8
    # A score in [0, 1] is not a probability; without a kind hint numeric values are not guessed.
    assert routing.reading_confidence(Reading(values={"harm": 0.5}, raw={}, spreads={},
                                              confidences={}), {"harm": "score"}) == 1.0
    assert routing.reading_confidence(Reading(values={"harm": 1.5}, raw={}, spreads={},
                                              confidences={}), {"harm": "score"}) == 1.0
    assert routing.reading_confidence(Reading(values={"q": 0.55}, raw={}, spreads={},
                                              confidences={})) == 1.0
    brief = Brief.build("x", {"q": Question.truth("?"), "harm": Question.rank("?", ["a", "b"])})
    assert routing.reading_confidence(Reading(values={"q": 0.55, "harm": 0.5}, raw={},
                                              spreads={}, confidences={}), brief=brief) == 0.55


def test_local_first_tries_free_local_route_before_paid(tmp_path):
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.9}}, model="laya")],
                   settings_obj=settings(provider="opencode_go,ollama", local_first=True))
    decision = h.gate.ask(_brief())
    assert h.transport.calls[0]["url"] == "http://127.0.0.1:11434/v1/systemone"
    assert decision.route == "ollama" and decision.reading.p("q") == 0.9
    assert h.gate.journal.rows()[-1]["provider"] == "ollama"


def test_local_low_confidence_falls_through_to_the_paid_route(tmp_path):
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.55}}, model="laya"),
                              ok({"q": {"noul": 0.9}}, model="jev-1.16")],
                   settings_obj=settings(provider="opencode_go,ollama", local_first=True,
                                         local_first_min_confidence=0.7))
    decision = h.gate.ask(_brief())
    assert [call["url"] for call in h.transport.calls] == [
        "http://127.0.0.1:11434/v1/systemone",
        "https://opencode.ai/inference/go/systemone/v1/systemone"]
    assert decision.route == "opencode_go" and decision.reading.p("q") == 0.9
    assert decision.usd > 0
    assert decision.attempts[0]["outcome"] == "low_confidence"
    assert decision.attempts[0]["route"] == "ollama"
    assert decision.attempts[0]["confidence"] == 0.55


def test_local_slow_response_falls_through_and_has_no_fallback_when_alone(tmp_path):
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.95}}, model="laya", elapsed_ms=2000),
                              ok({"q": {"noul": 0.9}}, model="jev-1.16")],
                   settings_obj=settings(provider="opencode_go,ollama", local_first=True,
                                         local_first_max_latency_ms=1000))
    decision = h.gate.ask(_brief())
    assert decision.route == "opencode_go"
    assert decision.attempts[0]["outcome"] == "slow_response"
    assert decision.attempts[0]["latency_ms"] == 2000

    only = build_gate(tmp_path / "only", [ok({"q": {"noul": 0.55}}, model="laya")],
                      settings_obj=settings(provider="ollama", local_first=True,
                                            local_first_min_confidence=0.7))
    local = only.gate.ask(_brief())
    assert local.route == "ollama" and local.attempts == ()


def _two_route(tmp_path, responses, mode="enforce"):
    return build_gate(tmp_path, responses,
                      settings_obj=settings(provider="opencode_go,typesafe",
                                            disagreement_mode=mode,
                                            disagreement_recipes=("approval",)))


def test_disagreement_enforce_returns_the_recipes_fail_closed_action(tmp_path):
    h = _two_route(tmp_path, [ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.5))], mode="enforce")
    decision = h.gate.run("approval", _state(), tag="approval")
    assert len(h.transport.calls) == 2
    assert decision.route == "opencode_go"
    assert decision.outcome.verdict == "ESCALATE" and decision.outcome.rule == "disagreement"
    assert "disagreed" in decision.outcome.because
    disagree = [attempt for attempt in decision.attempts if attempt.get("outcome") == "disagreement"]
    assert disagree and disagree[0]["route"] == "typesafe"
    assert disagree[0]["primary"] == "APPROVE" and disagree[0]["verdict"] == "ESCALATE"
    assert decision.usd > 0


def test_disagreement_shadow_records_but_keeps_the_primary_verdict(tmp_path):
    h = _two_route(tmp_path, [ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.5))], mode="shadow")
    decision = h.gate.run("approval", _state(), tag="approval")
    assert decision.outcome.verdict == "APPROVE" and decision.outcome.rule == "policy_cover"
    assert any(attempt.get("outcome") == "disagreement" for attempt in decision.attempts)


def test_disagreement_agreement_and_off_make_no_extra_call_when_off(tmp_path):
    h = _two_route(tmp_path, [ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.9))], mode="enforce")
    decision = h.gate.run("approval", _state(), tag="approval")
    assert decision.outcome.verdict == "APPROVE"
    assert any(attempt.get("outcome") == "agree" for attempt in decision.attempts)

    off = build_gate(tmp_path / "off", [ok(_approval_wire(policy_cover=0.9))],
                     settings_obj=settings(provider="opencode_go,typesafe",
                                           disagreement_mode="off"))
    decision = off.gate.run("approval", _state(), tag="approval")
    assert decision.outcome.verdict == "APPROVE" and len(off.transport.calls) == 1
    assert decision.attempts == ()


def test_disagreement_enforce_fails_closed_without_a_second_route(tmp_path):
    h = build_gate(tmp_path, [ok(_approval_wire(policy_cover=0.9))],
                   settings_obj=settings(provider="opencode_go", disagreement_mode="enforce",
                                         disagreement_recipes=("approval",)))
    decision = h.gate.run("approval", _state(), tag="approval")
    assert len(h.transport.calls) == 1
    assert decision.outcome.verdict == "ESCALATE" and decision.outcome.rule == "disagreement"
    assert "could not get a second opinion" in decision.outcome.because
    assert decision.attempts[0]["outcome"] == "disagreement_unavailable"
    assert decision.attempts[0]["cause"] == "no_second_route"


def test_disagreement_bypasses_the_decision_cache(tmp_path):
    h = build_gate(tmp_path, [ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.9)),
                              ok(_approval_wire(policy_cover=0.9))],
                   settings_obj=settings(provider="opencode_go,typesafe", cache_ttl_s=300,
                                         disagreement_mode="shadow",
                                         disagreement_recipes=("approval",)))
    h.gate.run("approval", _state(), tag="approval")
    h.gate.run("approval", _state(), tag="approval")
    assert len(h.transport.calls) == 4
    assert all(row["cached"] is False for row in h.gate.journal.rows())
