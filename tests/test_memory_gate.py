import json

from verdict.gate import Decision
from verdict.integrations import memory_gate
from verdict.policy import Outcome
from verdict.recipes import MEMORY_GATE
from verdict.schema import Brief, Reading
from support import FakeCtx, FakeGate


def decide(answers):
    state = {"proposal": "The user lives in Waukesha", "existing": ""}
    brief = Brief.build(state, MEMORY_GATE.ask(state))
    return MEMORY_GATE.conclude(Reading.from_wire(brief, answers))


def noul(**values):
    return {key: {"noul": value} for key, value in values.items()}


def test_memory_gate_policy():
    base = dict(durable=0.9, duplicate=0.05, conflicts=0.05, sensitive=0.0)
    store = decide(noul(**base))
    assert store.verdict == "STORE" and store.rule == "store"
    assert decide(noul(**{**base, "duplicate": 0.9})).verdict == "SKIP"
    assert decide(noul(**{**base, "durable": 0.2})).verdict == "SKIP"
    blocked = decide(noul(**{**base, "sensitive": 0.9}))
    assert blocked.verdict == "BLOCK" and blocked.rule == "sensitive"
    conflict = decide(noul(**{**base, "conflicts": 0.9}))
    assert conflict.verdict == "CONFLICT" and conflict.rule == "conflict"
    assert decide(noul(**{**base, "durable": 0.5})).verdict == "REVIEW"


def decision(verdict, because="because"):
    return Decision(recipe="memory_gate", reading=None, outcome=Outcome(verdict, "r", because, ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def ctx(**overrides):
    config = {"memory_gate": "block"}
    config.update(overrides)
    return FakeCtx(config)


def memory_file(tmp_path, text="Existing memory entry."):
    folder = tmp_path / "memories"
    folder.mkdir()
    (folder / "MEMORY.md").write_text(text, encoding="utf-8")
    (folder / "USER.md").write_text("User profile entry.", encoding="utf-8")
    return lambda target: folder / ("USER.md" if target == "user" else "MEMORY.md")


def test_off_does_not_call_the_gate():
    gate = FakeGate(decision("BLOCK"))
    hook = memory_gate.make_hook(ctx(memory_gate="off"), gate_factory=lambda: gate)
    assert hook(tool_name="memory", args={"action": "add", "content": "x"}) is None
    assert gate.calls == []


def test_block_mode_stops_sensitive_and_conflicting_writes(tmp_path):
    gate = FakeGate(decision("BLOCK", "sensitive material"))
    hook = memory_gate.make_hook(ctx(), gate_factory=lambda: gate,
                                 memory_path=memory_file(tmp_path))
    out = hook(tool_name="memory", args={"action": "add", "target": "memory",
                                         "content": "API key is sk-secret"})
    assert out["action"] == "block"
    assert "verdict memory gate: BLOCK" in out["message"]
    assert "sensitive material" in out["message"]
    kind, recipe, state, _ = gate.calls[0]
    assert kind == "run" and recipe == "memory_gate"
    assert state["proposal"] == "API key is sk-secret"
    assert state["existing"] == "Existing memory entry."
    assert state["target"] == "memory"

    conflict = memory_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("CONFLICT")))
    out = conflict(tool_name="memory", args={"action": "add", "content": "moved to Chicago"})
    assert out["action"] == "block" and "CONFLICT" in out["message"]


def test_only_store_passes_in_block_mode(tmp_path):
    store = memory_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision("STORE")))
    assert store(tool_name="memory", args={"action": "add", "content": "x"}) is None
    for verdict in ("SKIP", "REVIEW", "BLOCK", "CONFLICT", "WEIRD", ""):
        hook = memory_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(decision(verdict)))
        result = hook(tool_name="memory", args={"action": "add", "content": "x"})
        assert result["action"] == "block", verdict
        assert "verdict memory gate:" in result["message"]


def test_shadow_logs_skip_and_review_too(tmp_path):
    gate = FakeGate(decision("SKIP"))
    hook = memory_gate.make_hook(ctx(memory_gate="shadow"), gate_factory=lambda: gate)
    assert hook(tool_name="memory", args={"action": "add", "content": "x"}) is None
    assert len(gate.calls) == 1


def test_shadow_logs_and_allows(tmp_path):
    gate = FakeGate(decision("BLOCK"))
    hook = memory_gate.make_hook(ctx(memory_gate="shadow"), gate_factory=lambda: gate)
    assert hook(tool_name="memory", args={"action": "add", "content": "x"}) is None
    assert len(gate.calls) == 1


def test_only_writes_are_reviewed(tmp_path):
    gate = FakeGate(decision("BLOCK"))
    hook = memory_gate.make_hook(ctx(), gate_factory=lambda: gate)
    assert hook(tool_name="terminal", args={"command": "ls"}) is None
    assert hook(tool_name="memory", args={"action": "remove", "old_text": "x"}) is None
    assert hook(tool_name="memory", args={"action": "view"}) is None
    assert hook(tool_name="memory", args={"action": "batch", "operations": [
        {"action": "remove", "old_text": "a"}]}) is None
    assert hook(tool_name="memory", args={"action": "add", "content": "   "}) is None
    assert gate.calls == []


def test_batch_proposals_are_joined(tmp_path):
    gate = FakeGate(decision("STORE"))
    hook = memory_gate.make_hook(ctx(), gate_factory=lambda: gate)
    hook(tool_name="memory", args={"action": "batch", "target": "user", "operations": [
        {"action": "add", "content": "Prefers Chicago"},
        {"action": "replace", "old_text": "Waukesha", "new_text": "lives in Chicago"}]})
    state = gate.calls[0][2]
    assert state["proposal"] == "Prefers Chicago\nlives in Chicago"
    assert state["target"] == "user"


def test_target_user_reads_user_profile(tmp_path):
    gate = FakeGate(decision("STORE"))
    hook = memory_gate.make_hook(ctx(), gate_factory=lambda: gate,
                                 memory_path=memory_file(tmp_path))
    hook(tool_name="memory", args={"action": "add", "target": "user", "content": "Lives in Chicago"})
    assert gate.calls[0][2]["existing"] == "User profile entry."


def test_oversized_text_is_blocked_not_cut(tmp_path):
    # The gate reviews the whole proposal or none of it: a STORE verdict on a cut-down text
    # would say nothing about the part the model never saw.
    gate = FakeGate(decision("STORE"))
    hook = memory_gate.make_hook(ctx(memory_gate_chars=200), gate_factory=lambda: gate)
    result = hook(tool_name="memory", args={"action": "add", "content": "x" * 900})
    assert result["action"] == "block" and "could not review this write fully" in result["message"]
    assert gate.calls == []


def test_errors_fail_closed_in_block_mode(tmp_path):
    hook = memory_gate.make_hook(ctx(), gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    result = hook(tool_name="memory", args={"action": "add", "content": "x"})
    assert result["action"] == "block" and "could not review" in result["message"]
    shadow = memory_gate.make_hook(ctx(memory_gate="shadow"),
                                   gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    assert shadow(tool_name="memory", args={"action": "add", "content": "x"}) is None
