from verdict.gate import Decision
from verdict.integrations import cron_gate
from verdict.policy import Outcome
from verdict.recipes import CRON_GATE
from verdict.schema import Brief, Reading
from support import FakeCtx, FakeGate, FakeState


def decision(probability, verdict):
    brief = Brief.build("state", CRON_GATE.questions)
    reading = Reading.from_wire(brief, {"act": {"noul": probability}})
    return Decision(recipe="cron_gate", reading=reading,
                    outcome=Outcome(verdict, "worth_running" if verdict == "wake" else "default", "why", ()),
                    route="opencode_go", model="jev-1.16", usd=0.0, latency_ms=1, cached=False,
                    decision_id="d")


def test_wake_resets_the_skip_counter():
    store = FakeState({"skips": 3})
    out = cron_gate.gate(FakeCtx(state=store), {"changed": ["README.md"]},
                         gate_factory=lambda: FakeGate(decision(0.8, "wake")))
    assert out == {"wakeAgent": True, "reason": "worth_running", "p": 0.8}
    assert store.get("skips") == 0


def test_skip_increments_the_counter():
    store = FakeState()
    out = cron_gate.gate(FakeCtx(state=store), {"changed": []},
                         gate_factory=lambda: FakeGate(decision(0.2, "skip")))
    assert out == {"wakeAgent": False, "reason": "nothing_new", "p": 0.2}
    assert store.get("skips") == 1


def test_forced_wake_after_limit():
    store = FakeState({"skips": 4})
    out = cron_gate.gate(FakeCtx(state=store), {"changed": []}, force_after=5,
                         gate_factory=lambda: FakeGate(decision(0.1, "skip")))
    assert out["wakeAgent"] is True and out["reason"] == "forced_after_skips"
    assert store.get("skips") == 0


def test_fail_open_on_errors():
    out = cron_gate.gate(FakeCtx(), {"changed": []}, gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    assert out == {"wakeAgent": True, "reason": "fail_open"}


def test_explicit_state_store_wins():
    store = FakeState({"skips": 2})
    out = cron_gate.gate(FakeCtx(), {"changed": []}, state_store=store,
                         gate_factory=lambda: FakeGate(decision(0.2, "skip")))
    assert out["wakeAgent"] is False and store.get("skips") == 3
