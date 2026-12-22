"""The pre-tool gate fails closed in enforce mode.

Hermes's own bounded ``pre_tool_call`` hooks fail closed with a block directive when a
callback errors or times out. An enforce-mode gate that silently disappears when the
provider is down would be weaker than no gate: the operator believes calls are reviewed.
"""
from verdict.gate import Decision
from verdict.integrations import tool_gate
from verdict.policy import Outcome
from support import FakeCtx, FakeGate


def ctx(**overrides):
    config = {"pretool_gate": "enforce"}
    config.update(overrides)
    return FakeCtx(config)


def test_enforce_blocks_when_the_gate_errors():
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("provider down")))
    result = hook(tool_name="terminal", args={"command": "rm -rf /"})
    assert result["action"] == "block"
    assert "could not review" in result["message"]


def test_enforce_has_no_fail_open_override():
    # The old `pretool_gate_fail: open` escape hatch is gone: enforce always blocks on error.
    hook = tool_gate.make_hook(ctx(pretool_gate_fail="open"),
                              gate_factory=lambda: FakeGate(exc=RuntimeError("provider down")))
    assert hook(tool_name="terminal", args={"command": "ls"})["action"] == "block"


def test_shadow_and_off_do_not_enforce():
    hook = tool_gate.make_hook(ctx(pretool_gate="shadow"),
                              gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    assert hook(tool_name="terminal", args={"command": "ls"}) is None
    hook = tool_gate.make_hook(ctx(pretool_gate="off"),
                              gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    assert hook(tool_name="terminal", args={"command": "ls"}) is None


def test_enforce_blocks_when_the_decision_is_unusable():
    decision = Decision(recipe="tool_gate", reading=None, outcome=None, route="opencode_go",
                        model="jev-1.16", usd=0.0, latency_ms=1, cached=False, decision_id="d")
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision))
    assert hook(tool_name="terminal", args={"command": "ls"})["action"] == "block"
