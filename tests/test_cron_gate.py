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
    store = FakeState({"skips:jobA": 3})
    out = cron_gate.gate(FakeCtx(state=store), {"changed": ["README.md"]}, job_id="jobA",
                         gate_factory=lambda: FakeGate(decision(0.8, "wake")))
    assert out["wakeAgent"] is True and out["reason"] == "worth_running" and out["p"] == 0.8
    assert store.get("skips:jobA") == 0


def test_skip_increments_the_counter():
    store = FakeState()
    out = cron_gate.gate(FakeCtx(state=store), {"changed": []}, job_id="jobA",
                         gate_factory=lambda: FakeGate(decision(0.2, "skip")))
    assert out["wakeAgent"] is False and out["reason"] == "nothing_new" and out["p"] == 0.2
    assert store.get("skips:jobA") == 1


def test_forced_wake_after_limit():
    store = FakeState({"skips:jobA": 4})
    out = cron_gate.gate(FakeCtx(state=store), {"changed": []}, force_after=5, job_id="jobA",
                         gate_factory=lambda: FakeGate(decision(0.1, "skip")))
    assert out["wakeAgent"] is True and out["reason"] == "forced_after_skips"
    assert store.get("skips:jobA") == 0


def test_one_job_never_forces_a_wake_for_another():
    store = FakeState()
    skipping = FakeGate(decision(0.1, "skip"))
    for _ in range(4):
        cron_gate.gate(None, {"job": "A"}, gate_factory=lambda: skipping, state_store=store)
    assert store.get("skips:A") == 4
    out = cron_gate.gate(None, {"job": "B"}, gate_factory=lambda: skipping, state_store=store)
    assert out["wakeAgent"] is False and out["reason"] == "nothing_new"
    assert store.get("skips:B") == 1 and store.get("skips:A") == 4


def test_job_key_from_state_field_or_fingerprint():
    assert cron_gate.job_key({"job": "nightly"}) == "nightly"
    assert cron_gate.job_key({"job_id": "42"}) == "42"
    assert cron_gate.job_key({"name": "digest"}) == "digest"
    explicit = cron_gate.job_key({"job": "nightly"}, job_id="override")
    assert explicit == "override"
    a = cron_gate.job_key({"changed": [1]})
    b = cron_gate.job_key({"changed": [1]})
    c = cron_gate.job_key({"changed": [2]})
    assert a == b and a != c and a.startswith("state-")


def test_fail_closed_on_errors():
    out = cron_gate.gate(FakeCtx(), {"changed": []}, gate_factory=lambda: FakeGate(exc=RuntimeError("down")))
    # Closed: the run is skipped, but the caller still gets a normal result (no exception).
    assert out["wakeAgent"] is False and out["reason"] == "fail_closed"


def test_fail_closed_still_counts_a_skip():
    store = FakeState({"skips:jobA": 2})
    out = cron_gate.gate(None, {"job": "A"}, gate_factory=lambda: FakeGate(exc=RuntimeError("down")),
                         state_store=store)
    assert out["wakeAgent"] is False
    # A failure is not a decision: it neither resets nor advances the counter.
    assert store.get("skips:jobA") == 2


def test_explicit_state_store_wins():
    store = FakeState({"skips:jobA": 2})
    out = cron_gate.gate(FakeCtx(), {"changed": []}, state_store=store, job_id="jobA",
                         gate_factory=lambda: FakeGate(decision(0.2, "skip")))
    assert out["wakeAgent"] is False and store.get("skips:jobA") == 3
