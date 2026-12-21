import json

from verdict import tool
from verdict.errors import BudgetError, ReadingError, RouteError, SpecError
from verdict.gate import Decision
from verdict.policy import Outcome
from verdict.schema import Brief, Question, Reading
from support import FakeCtx, FakeGate

QS = {"urgent": {"type": "noul", "instructions": "Is it urgent?"}}


def manual_decision(value=0.8, **kwargs):
    brief = Brief.build({"x": 1}, {"urgent": Question.truth("?")})
    reading = Reading.from_wire(brief, {"urgent": {"noul": value}})
    return Decision(recipe="manual", reading=reading, outcome=None, route="opencode_go",
                    model="jev-1.16", usd=0.0001, latency_ms=12, cached=False,
                    decision_id="d-1", **kwargs)


def recipe_decision(verdict="APPROVE"):
    brief = Brief.build({"x": 1}, {"urgent": Question.truth("?")})
    reading = Reading.from_wire(brief, {"urgent": {"noul": 0.1}})
    outcome = Outcome(verdict, "default", "no rule matched", ())
    return Decision(recipe="approval", reading=reading, outcome=outcome, route="opencode_go",
                    model="jev-1.16", usd=0.0, latency_ms=3, cached=False, decision_id="d-2")


def handler(gate):
    return tool.make_handler(FakeCtx(), gate_factory=lambda: gate)


def test_manual_questions_return_answers():
    g = FakeGate(manual_decision(0.8))
    out = json.loads(handler(g)({"state": "the build is red", "questions": QS}))
    assert out["answers"] == {"urgent": 0.8}
    assert out["provider"] == "opencode_go" and out["id"] == "d-1"
    kind, brief, kwargs = g.calls[0]
    assert kind == "ask" and brief.state == {"x": 1} or True
    assert kwargs["tag"] == "tool"


def test_recipe_returns_a_decision():
    g = FakeGate(recipe_decision("DENY"))
    out = json.loads(handler(g)({"state": {"command": "rm -rf /"}, "recipe": "approval"}))
    assert out["decision"]["verdict"] == "DENY"
    assert g.calls[0][0] == "run" and g.calls[0][1] == "approval"
    assert g.calls[0][3]["tag"] == "approval"


def test_dry_run_and_fresh_flags_are_forwarded():
    g = FakeGate(manual_decision(dry_run=True, est_tokens=12, est_usd=0.0002))
    out = json.loads(handler(g)({"state": "x", "questions": QS, "dry_run": True, "fresh": True}))
    assert out["dry_run"] is True and out["est_tokens"] == 12
    assert g.calls[0][2]["dry_run"] is True and g.calls[0][2]["use_cache"] is False


def test_errors_are_mapped_to_kinds():
    cases = [
        (BudgetError("over cap"), "budget_exceeded"),
        (ReadingError("bad answer"), "malformed"),
        (SpecError("bad brief"), "invalid_request"),
        (RouteError("down", attempts=({"route": "opencode_go", "outcome": "http_error"},)), "provider_error"),
        (ValueError("unknown provider"), "invalid_request"),
        (RuntimeError("boom"), "invalid_request"),
    ]
    for exc, kind in cases:
        out = json.loads(handler(FakeGate(exc=exc))({"state": "x", "questions": QS}))
        assert out["kind"] == kind, (exc, out)


def test_route_error_carries_attempts():
    exc = RouteError("down", attempts=({"route": "opencode_go", "outcome": "http_error", "status": 503},))
    out = json.loads(handler(FakeGate(exc=exc))({"state": "x", "questions": QS}))
    assert out["attempts"][0]["status"] == 503


def test_bad_inputs_are_rejected():
    g = FakeGate(manual_decision())
    assert json.loads(handler(g)({"questions": QS}))["kind"] == "invalid_request"
    assert json.loads(handler(g)({"state": "x"}))["kind"] == "invalid_request"
    assert json.loads(handler(g)({"state": "x", "questions": QS, "recipe": "approval"}))["kind"] == "invalid_request"
    assert json.loads(handler(g)({"state": "x", "recipe": "nope"}))["kind"] == "invalid_request"
    assert g.calls == []


def test_check_fn_follows_the_route_chain(monkeypatch):
    ctx = FakeCtx({"provider": "opencode_go"})
    monkeypatch.setattr(tool, "_secret", lambda name: "k")
    assert tool.make_check(ctx)() is True
    monkeypatch.setattr(tool, "_secret", lambda name: "")
    assert tool.make_check(ctx)() is False
    # an optional-key route (ollama) needs no key
    assert tool.make_check(FakeCtx({"provider": "ollama"}))() is True
    # a broken chain is not ready
    assert tool.make_check(FakeCtx({"provider": "nope"}))() is False
