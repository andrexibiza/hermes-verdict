"""New judgment points: the completion check (pre_verify), inbound triage
(pre_gateway_dispatch), reply grounding (transform_llm_output) and model routing."""
import json

from verdict.gate import Decision
from verdict.integrations import (effort, inbound_triage, reply_grounding, verify_gate)
from verdict.policy import Outcome
from verdict.recipes import DONE_CHECK, GROUNDING, INBOUND_TRIAGE
from support import FakeCtx, FakeGate, FakeState


def decision(verdict, rule="r", because="because", reading_values=None):
    from verdict.schema import Reading
    reading = Reading(values=reading_values or {}, raw={}, spreads={}, confidences={})
    return Decision(recipe="x", reading=reading, outcome=Outcome(verdict, rule, because, ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d-1")


def ctx(**overrides):
    config = {"verify_gate": "enforce", "inbound_triage": "enforce", "grounding": "mark"}
    config.update(overrides)
    return FakeCtx(config)


# -- done check (pre_verify) ------------------------------------------------------

def test_done_check_recipe_nudges_plans_and_unverified_claims():
    assert DONE_CHECK.policy.name == "done-check-v1"
    base = {"describes_plan": 0.0, "exercised": 0.9, "claims_result": 0.9}
    assert verify_gate.conclude(base).verdict == "FINISH"
    plan = verify_gate.conclude({**base, "describes_plan": 0.9})
    assert plan.verdict == "CONTINUE" and plan.rule == "plan"
    unverified = verify_gate.conclude({**base, "exercised": 0.1})
    assert unverified.verdict == "CONTINUE" and unverified.rule == "unverified"
    # No claim of success: nothing to verify.
    assert verify_gate.conclude({"describes_plan": 0.1, "exercised": 0.1, "claims_result": 0.1}).verdict == "FINISH"


def test_pre_verify_continues_when_the_turn_is_unverified():
    gate = FakeGate(decision("CONTINUE", "unverified", "claims a result without running it"))
    hook = verify_gate.make_hook(ctx(), gate_factory=lambda: gate)
    result = hook(session_id="s", platform="cli", model="m", coding=True, attempt=0,
                  final_response="I updated the parser; it now handles edge cases.",
                  changed_paths=["src/parser.py"])
    assert result["action"] == "continue"
    assert "claims a result without running it" in result["message"]
    assert "Run or test" in result["message"]
    state = gate.calls[0][2]
    assert state["changed_paths"] == ["src/parser.py"] and state["attempt"] == 0
    assert "parser" in state["response"]


def test_pre_verify_finishes_when_the_turn_ran_the_change():
    gate = FakeGate(decision("FINISH"))
    hook = verify_gate.make_hook(ctx(), gate_factory=lambda: gate)
    assert hook(final_response="Tests pass (12 passed).", changed_paths=["x.py"], attempt=1) is None


def test_pre_verify_fails_closed_to_a_nudge_in_enforce_mode():
    hook = verify_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("provider down")))
    result = hook(final_response="Done.", changed_paths=["x.py"], attempt=0)
    assert result["action"] == "continue" and "could not run" in result["message"]
    unusable = verify_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("", "", "")))
    assert unusable(final_response="Done.", changed_paths=["x.py"])["action"] == "continue"
    # Shadow only observes; off does nothing; nothing edited, nothing to verify.
    shadow = verify_gate.make_hook(ctx(verify_gate="shadow"), gate_factory=lambda: FakeGate(decision("CONTINUE")))
    assert shadow(final_response="Done.", changed_paths=["x.py"]) is None
    off = verify_gate.make_hook(ctx(verify_gate="off"), gate_factory=lambda: FakeGate(decision("CONTINUE")))
    assert off(final_response="Done.", changed_paths=["x.py"]) is None
    gate = FakeGate(decision("CONTINUE"))
    assert verify_gate.make_hook(ctx(), gate_factory=lambda: gate)(final_response="Done.", changed_paths=[]) is None
    assert gate.calls == []


# -- inbound triage (pre_gateway_dispatch) ---------------------------------------

class Source:
    def __init__(self, chat_type="dm", is_bot=False, platform="telegram", chat_id="c1"):
        self.chat_type, self.is_bot, self.platform, self.chat_id = chat_type, is_bot, platform, chat_id


class Event:
    def __init__(self, text, source=None, internal=False, reply_to_is_own_message=False, media_urls=None):
        self.text = text
        self.source = source or Source()
        self.internal = internal
        self.reply_to_is_own_message = reply_to_is_own_message
        self.media_urls = media_urls or []


def test_inbound_triage_recipe_skips_spam_and_unaddressed_chatter():
    assert INBOUND_TRIAGE.policy.name == "inbound-triage-v1"
    base = {"addressed": 0.9, "spam": 0.0}
    assert inbound_triage.conclude(base, "dm") == "RESPOND"
    assert inbound_triage.conclude({**base, "spam": 0.95}, "dm") == "SKIP"
    assert inbound_triage.conclude({"addressed": 0.1, "spam": 0.0}, "group") == "SKIP"
    # Group chatter that is addressed is answered; a direct message is always addressed enough.
    assert inbound_triage.conclude({"addressed": 0.6, "spam": 0.0}, "group") == "RESPOND"
    assert inbound_triage.conclude({"addressed": 0.1, "spam": 0.0}, "dm") == "RESPOND"


def test_pre_gateway_dispatch_skips_what_the_recipe_skips():
    gate = FakeGate(decision("SKIP", "spam", "looks like an advertisement"))
    hook = inbound_triage.make_hook(ctx(), gate_factory=lambda: gate)
    event = Event("Buy cheap followers now!!!", source=Source("group"), media_urls=["http://x/y.png"])
    result = hook(event=event, gateway=None, session_store=None)
    assert result == {"action": "skip", "reason": "verdict inbound triage: looks like an advertisement"}
    state = gate.calls[0][2]
    assert state["chat_type"] == "group" and state["has_media"] is True and state["sender_is_bot"] is False
    assert "cheap followers" in state["message"]


def test_pre_gateway_dispatch_never_drops_a_message_it_cannot_judge():
    hook = inbound_triage.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("timeout")))
    assert hook(event=Event("hello?"), gateway=None, session_store=None) is None
    hook = inbound_triage.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("WHAT")))
    assert hook(event=Event("hello?"), gateway=None, session_store=None) is None
    # RESPOND passes; shadow only logs; off does nothing; internal events are not judged.
    respond = FakeGate(decision("RESPOND"))
    assert inbound_triage.make_hook(ctx(), gate_factory=lambda: respond)(event=Event("hi"), gateway=None) is None
    shadow = FakeGate(decision("SKIP", "spam", "x"))
    assert inbound_triage.make_hook(ctx(inbound_triage="shadow"), gate_factory=lambda: shadow)(
        event=Event("hi"), gateway=None) is None
    off = FakeGate(decision("SKIP"))
    assert inbound_triage.make_hook(ctx(inbound_triage="off"), gate_factory=lambda: off)(
        event=Event("hi"), gateway=None) is None
    assert off.calls == []
    internal = FakeGate(decision("SKIP"))
    assert inbound_triage.make_hook(ctx(), gate_factory=lambda: internal)(
        event=Event("sys", internal=True), gateway=None) is None
    assert internal.calls == []


# -- grounding (transform_llm_output over this turn's tool results) ---------------

def test_grounding_recipe_flags_unbacked_results():
    assert GROUNDING.policy.name == "grounding-v1"
    assert reply_grounding.conclude({"ungrounded": 0.2}) == "OK"
    assert reply_grounding.conclude({"ungrounded": 0.85}) == "FLAG"


def test_tool_results_are_buffered_per_turn_and_ground_the_reply(monkeypatch):
    monkeypatch.setattr(reply_grounding, "_buffer", reply_grounding.TurnResults())
    gate = FakeGate(decision("FLAG", "ungrounded", "states results absent from the tool output"))
    ctx_ = ctx()
    record = reply_grounding.make_tool_hook(ctx_)
    assert record(tool_name="terminal", args={"command": "ls"}, result="a.txt\nb.txt", status="ok",
                  turn_id="t1", session_id="s1") is None
    record(tool_name="read_file", args={"path": "a.txt"}, result="contents", status="ok",
           turn_id="t1", session_id="s1")
    hook = reply_grounding.make_hook(ctx_, gate_factory=lambda: gate)
    out = hook(response_text="The build produced dist/app.bin and 14 tests passed.",
               session_id="s1", model="m", platform="cli", turn_id="t1")
    assert out.startswith("The build produced dist/app.bin and 14 tests passed.")
    assert "[verdict]" in out and "states results absent from the tool output" in out
    state = gate.calls[0][2]
    assert [item["tool"] for item in state["tool_results"]] == ["terminal", "read_file"]
    assert state["tool_results"][0]["result"] == "a.txt\nb.txt"


def test_grounding_marks_the_reply_unverified_when_the_check_cannot_run(monkeypatch):
    monkeypatch.setattr(reply_grounding, "_buffer", reply_grounding.TurnResults())
    reply_grounding._buffer.add("t1", "terminal", "output")
    hook = reply_grounding.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    out = hook(response_text="All 14 tests passed.", turn_id="t1")
    assert "could not run" in out and "unverified" in out
    # Shadow logs; off does nothing; a turn with no tool results has nothing to ground against.
    assert reply_grounding.make_hook(ctx(grounding="shadow"), gate_factory=lambda: FakeGate(exc=RuntimeError()))(
        response_text="x", turn_id="t1") is None
    assert reply_grounding.make_hook(ctx(grounding="off"), gate_factory=lambda: FakeGate())(
        response_text="x", turn_id="t1") is None
    assert reply_grounding.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("FLAG")))(
        response_text="Hello!", turn_id="no-tools") is None
    assert reply_grounding.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("FLAG")))(
        response_text="", turn_id="t1") is None


def test_turn_buffer_is_bounded_and_expires():
    buffer = reply_grounding.TurnResults(max_turns=2, max_results=3, ttl_s=100.0, now=lambda: 1000.0)
    for turn in ("a", "b", "c"):
        for index in range(5):
            buffer.add(turn, "terminal", f"r{index}")
    assert buffer.get("c") and len(buffer.get("c")) == 3  # newest 3 results kept
    assert buffer.get("a") == []  # oldest turn evicted
    late = reply_grounding.TurnResults(ttl_s=10.0, now=lambda: 1000.0)
    late.add("t", "terminal", "x")
    late._now = lambda: 2000.0
    assert late.get("t") == []


# -- model routing (llm_request middleware, one decision with effort) -------------

def route_ctx(**overrides):
    config = {"model_route_enabled": True, "model_route_models": ["deepseek"],
              "model_route_quick": "deepseek-v4.1-flash", "model_route_deep": "deepseek-v4.1-pro"}
    config.update(overrides)
    return FakeCtx(config)


def test_middleware_routes_the_model_from_the_depth_verdict():
    gate = FakeGate(decision("deep"))
    middleware = effort.make_middleware(route_ctx(), gate_factory=lambda: gate)
    original = {"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "design a cache"}]}
    result = middleware(request=original, model="deepseek-v4.1-flash")
    assert result["request"]["model"] == "deepseek-v4.1-pro"
    assert "model deepseek-v4.1-flash->deepseek-v4.1-pro (deep)" in result["reason"]
    assert original["model"] == "deepseek-v4.1-flash"  # the original request is never mutated
    quick = effort.make_middleware(route_ctx(), gate_factory=lambda: FakeGate(decision("quick")))
    assert quick(request=original, model="deepseek-v4.1-flash") is None  # already the quick model


def test_middleware_routes_model_and_effort_from_one_decision():
    gate = FakeGate(decision("deep"))
    config = {"effort_enabled": True, "effort_models": ["deepseek"], "model_route_enabled": True,
              "model_route_models": ["deepseek"], "model_route_quick": "deepseek-v4.1-flash",
              "model_route_deep": "deepseek-v4.1-pro"}
    middleware = effort.make_middleware(FakeCtx(config), gate_factory=lambda: gate)
    original = {"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hard"}],
                "reasoning_effort": "low"}
    result = middleware(request=original, model="deepseek-v4.1-flash")
    assert result["request"]["model"] == "deepseek-v4.1-pro"
    assert result["request"]["reasoning_effort"] == "high"
    assert len(gate.calls) == 1
    assert "effort low->high" in result["reason"] and "model " in result["reason"]


def test_model_routing_fails_closed_to_the_deep_model_and_refuses_without_one():
    middleware = effort.make_middleware(route_ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("x")))
    result = middleware(request={"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "q"}]},
                        model="deepseek-v4.1-flash")
    assert result["request"]["model"] == "deepseek-v4.1-pro" and "fail closed" in result["reason"]
    # No deep model configured: routing cannot engage at all (no conservative target).
    gate = FakeGate(decision("deep"))
    blind = effort.make_middleware(route_ctx(model_route_deep=""), gate_factory=lambda: gate)
    assert blind(request={"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "q"}]},
                 model="deepseek-v4.1-flash") is None
    assert gate.calls == []
    # Not an eligible model, or disabled.
    assert effort.make_middleware(route_ctx(), gate_factory=lambda: gate)(
        request={"model": "gpt-4o", "messages": [{"role": "user", "content": "q"}]}, model="gpt-4o") is None
    assert effort.make_middleware(route_ctx(model_route_enabled=False), gate_factory=lambda: gate)(
        request={"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "q"}]},
        model="deepseek-v4.1-flash") is None
    assert gate.calls == []
