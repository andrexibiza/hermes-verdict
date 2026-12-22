from verdict.gate import Decision
from verdict.integrations import post_tool
from verdict.policy import Outcome
from verdict.recipes import TOOL_RESULT
from verdict.schema import Brief, Reading
from support import FakeCtx, FakeGate


def decision(failed=0.9, transient=0.8):
    brief = Brief.build({"result": "x"}, TOOL_RESULT.questions)
    reading = Reading.from_wire(brief, {"failed": {"noul": failed}, "transient": {"noul": transient}})
    verdict = "flag" if failed >= 0.7 else "ok"
    return Decision(recipe="tool_result", reading=reading,
                    outcome=Outcome(verdict, "failure" if verdict == "flag" else "default",
                                    "the result looks like a failure (failed 0.90 >= 0.7)", ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def ctx(**overrides):
    config = {"posttool_review": "hint"}
    config.update(overrides)
    return FakeCtx(config)


def test_off_does_not_call_the_gate():
    gate = FakeGate(decision())
    hook = post_tool.make_hook(ctx(posttool_review="off"), gate_factory=lambda: gate)
    assert hook(tool_name="terminal", args={}, result="boom") is None
    assert gate.calls == []


def test_hint_appends_a_verdict_line():
    gate = FakeGate(decision(failed=0.9, transient=0.8))
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: gate)
    out = hook(tool_name="terminal", args={"command": "false"}, result="exit code 1",
               status="error", error_type="nonzero_exit", error_message="failed")
    assert out.startswith("exit code 1")
    assert "[verdict] This tool result looks like a failure" in out
    assert "consider retrying or adjusting the call" in out
    kind, recipe, state, kwargs = gate.calls[0]
    assert kind == "run" and recipe == "tool_result"
    assert state["tool"] == "terminal" and state["error_type"] == "nonzero_exit"
    assert state["result"] == "exit code 1"


def test_hint_changes_advice_for_a_non_transient_failure():
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: FakeGate(decision(failed=0.9, transient=0.1)))
    out = hook(tool_name="terminal", args={}, result="permission denied")
    assert "consider a different approach before retrying" in out


def test_ok_result_is_left_alone():
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: FakeGate(decision(failed=0.1, transient=0.1)))
    assert hook(tool_name="terminal", args={}, result="all good") is None


def test_shadow_logs_but_returns_none():
    gate = FakeGate(decision())
    hook = post_tool.make_hook(ctx(posttool_review="shadow"), gate_factory=lambda: gate)
    assert hook(tool_name="terminal", args={}, result="boom") is None
    assert len(gate.calls) == 1


def test_skips_decide_tools_non_strings_and_allowlist():
    gate = FakeGate(decision())
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: gate)
    assert hook(tool_name="decide", args={}, result="boom") is None
    assert hook(tool_name="terminal", args={}, result={"not": "a string"}) is None
    assert hook(tool_name="terminal", args={}, result="") is None
    filtered = post_tool.make_hook(ctx(posttool_review_tools=["write_file"]),
                                   gate_factory=lambda: gate)
    assert filtered(tool_name="terminal", args={}, result="boom") is None
    assert gate.calls == []


def test_errors_mark_the_result_unverified():
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    out = hook(tool_name="terminal", args={}, result="boom")
    assert out.startswith("boom")
    assert "Post-tool review could not run" in out and "unverified" in out


def test_unusable_verdict_marks_the_result_unverified():
    from verdict.gate import Decision

    empty = Decision(recipe="tool_result", reading=None, outcome=None, route="opencode_go",
                     model="jev-1.16", usd=0.0, latency_ms=1, cached=False, decision_id="d")
    hook = post_tool.make_hook(ctx(), gate_factory=lambda: FakeGate(empty))
    out = hook(tool_name="terminal", args={}, result="boom")
    assert "no usable verdict" in out and "unverified" in out


def test_shadow_does_not_mark_results_on_errors():
    hook = post_tool.make_hook(ctx(posttool_review="shadow"),
                               gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    assert hook(tool_name="terminal", args={}, result="boom") is None


def test_result_is_truncated_before_sending():
    gate = FakeGate(decision())
    hook = post_tool.make_hook(ctx(posttool_review_chars=200), gate_factory=lambda: gate)
    hook(tool_name="terminal", args={}, result="x" * 5000)
    assert len(gate.calls[0][2]["result"]) == 200
