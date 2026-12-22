from verdict.gate import Decision
from verdict.integrations import tool_gate
from verdict.policy import Outcome
from support import FakeCtx, FakeGate


def decision(verdict="BLOCK", rule="destructive", because="the call is destructive"):
    return Decision(recipe="tool_gate", reading=None, outcome=Outcome(verdict, rule, because, ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def ctx(**overrides):
    config = {"pretool_gate": "enforce"}
    config.update(overrides)
    return FakeCtx(config)


def test_enforce_blocks_and_escalates():
    gate = FakeGate(decision("BLOCK"))
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: gate)
    result = hook(tool_name="terminal", args={"command": "rm -rf /"})
    assert result["action"] == "block"
    assert "verdict gate: BLOCK (destructive)" in result["message"]
    assert "Do not retry" in result["message"]
    assert gate.calls[0][1] == "tool_gate"
    assert gate.calls[0][2] == {"tool": "terminal", "arguments": {"command": "rm -rf /"}}

    gate = FakeGate(decision("ESCALATE", "credential_exposure", "touches secrets"))
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: gate)
    result = hook(tool_name="terminal", args={"command": "cat .env"})
    assert result["action"] == "approve"
    assert "human review" in result["message"]


def test_allow_returns_none():
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("ALLOW", "default", "")))
    assert hook(tool_name="terminal", args={"command": "ls"}) is None


def test_shadow_never_blocks():
    gate = FakeGate(decision("BLOCK"))
    hook = tool_gate.make_hook(ctx(pretool_gate="shadow"), gate_factory=lambda: gate)
    assert hook(tool_name="terminal", args={"command": "rm -rf /"}) is None
    assert len(gate.calls) == 1


def test_off_and_other_tools_are_not_evaluated():
    gate = FakeGate(decision("BLOCK"))
    assert tool_gate.make_hook(ctx(pretool_gate="off"), gate_factory=lambda: gate)(
        tool_name="terminal", args={}) is None
    assert tool_gate.make_hook(ctx(), gate_factory=lambda: gate)(
        tool_name="read_file", args={}) is None
    assert gate.calls == []


def test_errors_fail_closed_in_enforce():
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    result = hook(tool_name="terminal", args={"command": "ls"})
    assert result["action"] == "block" and "could not review" in result["message"]


def test_errors_still_block_when_the_old_open_key_is_set():
    hook = tool_gate.make_hook(ctx(pretool_gate_fail="open"),
                              gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    result = hook(tool_name="terminal", args={"command": "ls"})
    assert result["action"] == "block" and "could not review" in result["message"]


def test_terminal_review_sends_the_command_and_the_fields_that_change_what_it_means():
    gate = FakeGate(decision("ALLOW", "default", ""))
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: gate)
    hook(tool_name="terminal", args={"command": "ls -la", "timeout": 30, "background": True,
                                    "workdir": "/srv/prod", "description": "list files"})
    assert gate.calls[0][2] == {"tool": "terminal", "arguments": {"command": "ls -la", "timeout": 30,
                                                                 "background": True, "workdir": "/srv/prod"}}


def test_other_tools_send_their_arguments_whole():
    gate = FakeGate(decision("ALLOW", "default", ""))
    hook = tool_gate.make_hook(ctx(), gate_factory=lambda: gate)
    args = {"path": "notes.md", "content": "hello"}
    hook(tool_name="write_file", args=args)
    assert gate.calls[0][2] == {"tool": "write_file", "arguments": args}
