from verdict.gate import Decision
from verdict.integrations import effort
from verdict.policy import Outcome
from support import FakeCtx, FakeGate


def decision(verdict="quick"):
    return Decision(recipe="effort", reading=None, outcome=Outcome(verdict, "r", "why", ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def request(level="medium", text="say hello"):
    return {"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": text}],
            "reasoning_effort": level}


def ctx(**overrides):
    config = {"effort_enabled": True, "effort_models": ["deepseek"]}
    config.update(overrides)
    return FakeCtx(config)


def test_find_carrier_shapes():
    assert effort.find_carrier({"reasoning_effort": "low"}) == ({"reasoning_effort": "low"}, "reasoning_effort")
    body = {"reasoning": {"effort": "high"}}
    assert effort.find_carrier(body) == (body["reasoning"], "effort")
    extra = {"extra_body": {"reasoning": {"effort": "low"}}}
    assert effort.find_carrier(extra) == (extra["extra_body"]["reasoning"], "effort")
    assert effort.find_carrier({"messages": []}) is None


def test_last_user_text_reads_strings_and_parts():
    assert effort.last_user_text([{"role": "user", "content": "hello"}]) == "hello"
    parts = [{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image"}]}]
    assert effort.last_user_text(parts) == "a"


def test_level_for_maps_verdicts():
    assert effort.level_for("quick", ("low", "medium", "high")) == "low"
    assert effort.level_for("standard", ("low", "medium", "high")) == "medium"
    assert effort.level_for("deep", ("low", "medium", "high")) == "high"
    assert effort.level_for("deep", ("minimal", "high")) == "high"
    assert effort.level_for("standard", ("only",)) == "only"


def test_middleware_rewrites_the_carrier_and_leaves_the_original_alone():
    gate = FakeGate(decision("quick"))
    middleware = effort.make_middleware(ctx(), gate_factory=lambda: gate)
    original = request("medium")
    result = middleware(request=original, model="deepseek-v4.1-flash")
    assert result["request"]["reasoning_effort"] == "low"
    assert result["source"] == "verdict"
    assert "medium->low" in result["reason"] and "quick" in result["reason"]
    assert original["reasoning_effort"] == "medium"
    assert gate.calls[0][1] == "effort"
    assert gate.calls[0][2] == {"request": "say hello"}


def test_middleware_returns_none_when_level_is_unchanged():
    gate = FakeGate(decision("standard"))
    middleware = effort.make_middleware(ctx(), gate_factory=lambda: gate)
    assert middleware(request=request("medium"), model="deepseek-v4.1-flash") is None


def test_middleware_skips_when_disabled_or_not_allowed():
    gate = FakeGate(decision("quick"))
    assert effort.make_middleware(ctx(effort_enabled=False), gate_factory=lambda: gate)(
        request=request(), model="deepseek-v4.1-flash") is None
    assert effort.make_middleware(ctx(), gate_factory=lambda: gate)(
        request=request(), model="gpt-4o") is None
    assert effort.make_middleware(ctx(), gate_factory=lambda: gate)(
        request={"messages": [{"role": "user", "content": "hi"}]}, model="deepseek-v4.1-flash") is None
    assert effort.make_middleware(ctx(), gate_factory=lambda: gate)(
        request=request("extreme"), model="deepseek-v4.1-flash") is None
    assert effort.make_middleware(ctx(), gate_factory=lambda: gate)(
        request=request(text="   "), model="deepseek-v4.1-flash") is None
    assert gate.calls == []


def test_middleware_fails_closed_to_the_deepest_level_on_errors():
    middleware = effort.make_middleware(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("boom")))
    original = request("medium")
    result = middleware(request=original, model="deepseek-v4.1-flash")
    assert result["request"]["reasoning_effort"] == "high"
    assert "medium->high" in result["reason"] and "fail closed" in result["reason"]
    assert original["reasoning_effort"] == "medium"


def test_middleware_fails_closed_when_the_verdict_is_unusable():
    from verdict.gate import Decision

    empty = Decision(recipe="effort", reading=None, outcome=None, route="opencode_go",
                     model="jev-1.16", usd=0.0, latency_ms=1, cached=False, decision_id="d")
    middleware = effort.make_middleware(ctx(), gate_factory=lambda: FakeGate(empty))
    result = middleware(request=request("low"), model="deepseek-v4.1-flash")
    assert result["request"]["reasoning_effort"] == "high"
    # Already at the deepest level: nothing to change.
    middleware = effort.make_middleware(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("boom")))
    assert middleware(request=request("high"), model="deepseek-v4.1-flash") is None
