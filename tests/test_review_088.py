"""Regression tests for the 0.8.8 review: self-improve replay, routing/accounting edges and hooks."""
from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from verdict import routing, tuning
from verdict.errors import RouteError
from verdict.gate import Decision
from verdict.improve import Improver, LearningStore, _matches
from verdict.integrations import effort, inbound_triage, reply_grounding
from verdict.journal import Journal
from verdict.policy import AtLeast, Outcome, Policy, Rule
from verdict.recipes import APPROVAL, Recipe
from verdict.schema import Brief, Question, Reading
from verdict.settings import Settings
from verdict.transport import Response
from support import FakeCtx, FakeGate, build_gate, http_error, ok, settings

NOW = 1_700_000_000.0


def _record(journal, answers, choice, *, recipe="approval"):
    row = {"recipe": recipe, "verdict": "ESCALATE", "rule": "default", "answers": answers,
           "context": {"policy_present": True}, "provider": "p", "model": "m", "usd": 0.0}
    decision_id = journal.record(row)
    journal.mark(decision_id, "upheld" if choice in tuning.DENY_CHOICES else "overturned",
                 choice=choice)
    return decision_id


def _seed_approval(journal, *, policy_cover=0.78, approvals=6, denials=5):
    for _ in range(approvals):
        _record(journal, {"harm": 0.0, "policy_cover": policy_cover, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    for _ in range(denials):
        _record(journal, {"harm": 2.2, "policy_cover": 0.65, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "deny")


def _improver(tmp_path, **overrides):
    opts = {"self_improve": "apply", "self_improve_min_graded": 5,
            "self_improve_min_new": 5, "self_improve_max_step": 0.1}
    opts.update(overrides)
    return Improver(LearningStore(tmp_path / "learned.sqlite"), settings(**opts), now=lambda: NOW)


def _decision(verdict, recipe="x"):
    return Decision(recipe=recipe, reading=Reading(values={}, raw={}, spreads={}, confidences={}),
                    outcome=Outcome(verdict, "r", "r", ()), route="opencode_go",
                    model="jev-1.16", usd=0.0, latency_ms=1, cached=False, decision_id="d")


# -- self-improve: final-policy replay, drift bound, revert grade count -----------

def test_self_improve_replays_the_final_policy_that_would_be_activated(tmp_path):
    """A proposal tuned under base+O1 that is unsafe once O1 is replaced must be rejected."""
    recipe = Recipe(
        name="custom",
        questions={"a": Question.truth("a?"), "b": Question.truth("b?")},
        policy=Policy(name="custom",
                      rules=(Rule("a", AtLeast("a", 0.8), "APPROVE"),
                             Rule("b", AtLeast("b", 0.8), "APPROVE")),
                      default="ESCALATE"),
    )
    journal = Journal(tmp_path / "journal.sqlite")
    for _ in range(6):
        _record(journal, {"a": 0.1, "b": 0.72}, "once", recipe="custom")
    for _ in range(5):
        _record(journal, {"a": 0.1, "b": 0.1}, "deny", recipe="custom")
    # Base rule "a" would approve this denied command; the active override raises it.
    _record(journal, {"a": 0.85, "b": 0.1}, "deny", recipe="custom")
    store = LearningStore(tmp_path / "learned.sqlite")
    path = _matches(recipe.policy, "a", "a", "atleast")[0][1]
    store.record(ts=NOW - 10, trigger="manual", mode="apply", graded=11, new_graded=11,
                 action="applied", report={"action": "applied"},
                 override={"recipe": "custom", "rule": "a", "key": "a", "path": list(path),
                           "op": "atleast", "base_value": 0.8, "value": 0.95, "graded": 11})
    improver = Improver(store, settings(self_improve="apply", self_improve_min_graded=5,
                                        self_improve_min_new=5, self_improve_max_step=0.1),
                        now=lambda: NOW)
    report = improver.run(journal, {"custom": recipe}, trigger="test", force=True)
    # The b-only proposal passes under base+O1 but the final base+P2 approves the denied a=.85.
    assert report["action"] != "applied"
    assert report["candidates"] == []
    assert [item["value"] for item in store.active_overrides()] == [0.95]


def test_self_improve_cumulative_drift_from_base_is_bounded(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed_approval(journal, policy_cover=0.78)
    improver = _improver(tmp_path, self_improve_max_drift=0.12)
    assert improver.run(journal, {"approval": APPROVAL}, trigger="test")["applied"]["proposed"] == 0.75
    for _ in range(5):
        _record(journal, {"harm": 0.0, "policy_cover": 0.72, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    second = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert second["action"] == "evaluated" and second["applied"] is None
    assert second["candidates"] == []  # 0.85 -> 0.70 is 0.15 drift, beyond 0.12


def test_manual_revert_records_the_journals_current_graded_count(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed_approval(journal, policy_cover=0.78)
    improver = _improver(tmp_path)
    assert improver.run(journal, {"approval": APPROVAL}, trigger="test")["action"] == "applied"
    for _ in range(5):
        _record(journal, {"harm": 0.0, "policy_cover": 0.72, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    reverted = improver.revert_recipe("approval", trigger="test", reason="operator",
                                      journal=journal)
    assert reverted["reverted"][0]["graded"] == 16
    assert improver.store.state("approval")["last_graded"] == 16
    # No new evidence since the revert: it must not immediately re-apply on the next run.
    after = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert after["action"] == "evaluated" and after["applied"] is None
    assert after["candidates"] == []


# -- routing / accounting edge cases -------------------------------------------------

def _brief():
    return Brief.build({"note": "hello"}, {"q": Question.truth("?")})


def test_score_in_zero_to_one_is_not_a_noul_confidence(tmp_path):
    brief = Brief.build({"note": "hello"}, {"harm": Question.rank("?", ["a", "b", "c", "d"])})
    h = build_gate(tmp_path, [ok({"harm": {"score": 0.5}}, model="laya")],
                   settings_obj=settings(provider="opencode_go,ollama", local_first=True,
                                         local_first_min_confidence=0.7))
    decision = h.gate.ask(brief)
    assert decision.route == "ollama" and len(h.transport.calls) == 1
    assert decision.attempts == ()


def test_local_first_keeps_the_local_answer_when_no_alternative_is_usable(tmp_path):
    def secret(name):
        return "" if name == "TYPESAFE_API_KEY" else "key"
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.95}}, model="laya", elapsed_ms=2000)],
                   settings_obj=settings(provider="typesafe,ollama", local_first=True,
                                         local_first_max_latency_ms=1000),
                   secret=secret)
    decision = h.gate.ask(_brief())
    assert decision.route == "ollama" and len(h.transport.calls) == 1
    assert decision.attempts == ()

    # Same result when the only paid route is behind an open breaker.
    broken = build_gate(tmp_path / "open", [ok({"q": {"noul": 0.95}}, model="laya",
                                               elapsed_ms=2000)],
                        settings_obj=settings(provider="typesafe,ollama", local_first=True,
                                              local_first_max_latency_ms=1000),
                        breaker_failures=1)
    broken.gate.breaker.fail("typesafe")
    decision = broken.gate.ask(_brief())
    assert decision.route == "ollama" and len(broken.transport.calls) == 1


def test_local_first_retains_a_rejected_local_reading_when_the_paid_route_fails(tmp_path):
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.95}}, model="laya", elapsed_ms=2000),
                              http_error(500)],
                   settings_obj=settings(provider="opencode_go,ollama", local_first=True,
                                         local_first_max_latency_ms=1000))
    decision = h.gate.ask(_brief())
    assert decision.route == "ollama" and decision.reading.p("q") == 0.95
    assert [attempt["outcome"] for attempt in decision.attempts] == ["slow_response", "http_error"]
    assert len(h.transport.calls) == 2


def _approval_wire(policy_cover):
    return {"harm": {"score": 0.0}, "policy_cover": {"noul": policy_cover},
            "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
            "remote_egress": {"noul": 0.0}}


def _state():
    return {"command": "rm -rf build", "operator_policy": "routine cleanups are allowed"}


def test_disagreement_supports_two_models_of_the_same_provider(tmp_path):
    h = build_gate(tmp_path, [ok(_approval_wire(0.9), model="jev-1.16"),
                              ok(_approval_wire(0.5), model="gemini-decision-2")],
                   settings_obj=settings(provider="opencode_go:jev-1.16,opencode_go:gemini-decision-2",
                                         disagreement_mode="enforce",
                                         disagreement_recipes=("approval",)))
    decision = h.gate.run("approval", _state(), tag="approval")
    assert len(h.transport.calls) == 2
    assert decision.outcome.verdict == "ESCALATE" and decision.outcome.rule == "disagreement"
    secondary = [a for a in decision.attempts if a.get("outcome") == "disagreement"]
    assert secondary and secondary[0]["route"] == "opencode_go"
    assert secondary[0]["model"] == "gemini-decision-2"


def test_disagreement_tries_later_candidates_after_a_failed_second_route(tmp_path):
    h = build_gate(tmp_path, [ok(_approval_wire(0.9)),
                              http_error(500),
                              ok(_approval_wire(0.9), model="laya")],
                   settings_obj=settings(provider="opencode_go,typesafe,ollama",
                                         disagreement_mode="shadow",
                                         disagreement_recipes=("approval",)))
    decision = h.gate.run("approval", _state(), tag="approval")
    assert len(h.transport.calls) == 3
    assert decision.outcome.verdict == "APPROVE"
    outcomes = [(a.get("route"), a.get("outcome")) for a in decision.attempts]
    assert ("typesafe", "http_error") in outcomes
    assert ("ollama", "agree") in outcomes


def test_approval_reserve_applies_to_untagged_calls(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(approval_reserve_usd=0.2,
                                                       daily_cap_usd=0.5))
    assert h.gate._caps("")["daily"] == pytest.approx(0.3)
    assert h.gate._caps("approval")["daily"] == pytest.approx(0.5)
    assert h.gate._caps("sweep")["daily"] == pytest.approx(0.3)


@pytest.mark.parametrize("response_body", [b"{}", b"x" * 100_000])
def test_unreadable_200_is_billed_on_request_tokens_not_response_size(tmp_path, response_body):
    h = build_gate(tmp_path, [Response(200, {}, response_body, 7)])
    state = {"text": "a" * 4000}
    brief = Brief.build(state, {"q": Question.truth("?")})
    with pytest.raises(RouteError):
        h.gate.ask(brief)
    spent = h.gate.purse.recent(1)[0]
    sent = json.loads(h.transport.calls[0]["payload"])
    # The fake transport receives JSON bytes; compute from the actual encoded body length.
    assert spent["tokens_in"] == max(1, len(h.transport.calls[0]["payload"]) // 4)
    assert spent["tokens_in"] > 100  # not the tiny/empty response body's token count
    assert sent["questions"]


# -- grounding, effort, inbound triage ---------------------------------------------

def test_grounding_pops_the_bucket_after_use_and_skips_buffering_when_off():
    buffer = reply_grounding.TurnResults()
    record_off = reply_grounding.make_tool_hook(FakeCtx({"grounding": "off"}), buffer=buffer)
    record_off(tool_name="terminal", result="secret output", session_id="s1")
    assert buffer.get("s1") == []

    buffer.add("s1", "terminal", "output from this turn")
    gate = FakeGate(_decision("FLAG", "grounding"))
    hook = reply_grounding.make_hook(FakeCtx({"grounding": "mark"}), buffer=buffer,
                                     gate_factory=lambda: gate)
    first = hook(response_text="It passed 12 tests.", session_id="s1")
    assert first and "[verdict]" in first
    assert len(gate.calls) == 1
    assert buffer.get("s1") == []
    assert hook(response_text="A later reply with no tools.", session_id="s1") is None
    assert len(gate.calls) == 1


def test_grounding_keeps_the_tail_of_a_long_reply():
    buffer = reply_grounding.TurnResults()
    buffer.add("t1", "terminal", "tools ran")
    gate = FakeGate(_decision("OK", "grounding"))
    hook = reply_grounding.make_hook(FakeCtx({"grounding": "mark", "grounding_chars": 300}),
                                     buffer=buffer, gate_factory=lambda: gate)
    hook(response_text=("x" * 1000) + " THE FINAL CLAIM", turn_id="t1")
    state = gate.calls[0][2]
    assert "THE FINAL CLAIM" in state["response"]
    assert len(state["response"]) < 1100


def test_effort_and_model_routing_strip_effort_when_target_rejects_it():
    config = {"effort_enabled": True, "effort_models": ["reasoner"],
              "model_route_enabled": True, "model_route_models": ["reasoner"],
              "model_route_quick": "fast-chat", "model_route_deep": "reasoner-pro"}
    middleware = effort.make_middleware(
        FakeCtx(config), gate_factory=lambda: FakeGate(_decision("quick", "effort")))
    request = {"model": "reasoner-v1", "messages": [{"role": "user", "content": "hi"}],
               "reasoning_effort": "low"}
    result = middleware(request=request, model="reasoner-v1")
    assert result["request"]["model"] == "fast-chat"
    assert "reasoning_effort" not in result["request"]
    assert "effort stripped" in result["reason"]
    assert request["reasoning_effort"] == "low"  # original not mutated

    nested = {"model": "reasoner-v1", "messages": [{"role": "user", "content": "hi"}],
              "reasoning": {"effort": "low", "other": 1}}
    result = middleware(request=nested, model="reasoner-v1")
    assert result["request"]["model"] == "fast-chat"
    assert result["request"]["reasoning"] == {"other": 1}


@dataclass
class _Source:
    chat_type: str = ""


def test_inbound_triage_uses_tight_transport_settings_and_defaults_chat_type(monkeypatch):
    seen = {}

    def fake_build(ctx, *, settings_override=None):
        seen["settings"] = settings_override
        return FakeGate(_decision("RESPOND", "inbound_triage"))

    payload = type("E", (), {"source": _Source(), "text": "hello", "internal": False})()
    hook = inbound_triage.make_hook(
        FakeCtx({"inbound_triage": "enforce", "timeout_s": 3.0,
                 "inbound_triage_timeout_s": 0.75, "inbound_triage_retries": 0}))
    monkeypatch.setattr(inbound_triage, "build_gate", fake_build)
    assert hook(event=payload, gateway=None) is None
    assert seen["settings"].timeout_s == 0.75
    assert seen["settings"].retries == 0
    state, chat_type = inbound_triage._state(payload, 100)
    assert chat_type == "dm" and state["chat_type"] == "dm"
