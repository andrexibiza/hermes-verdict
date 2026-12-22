"""Regression tests for the 0.7.0 review: fail-open leaks, verified logic bugs, boundary gaps."""
import inspect
import json
import logging
import math
import sys
import types

import pytest

from verdict import commands, settings as settings_module
from verdict.breaker import Breaker
from verdict.errors import ReadingError, SpecError
from verdict.gate import Gate, redact_state
from verdict.integrations import approval_provider, memory_gate, tool_gate
from verdict.policy import Policy, Rule, at_least
from verdict.purse import Purse
from verdict.schema import Brief, Question, Reading
from verdict.settings import Settings
from support import FakeCtx, FakeGate, build_gate, ok, settings

NOW = 1_700_000_000.0


# -- High: approval provider must not fall back to unredacted text --------------------

def test_approval_provider_redaction_failure_is_not_swallowed(tmp_path, monkeypatch):
    class ProviderProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    module = types.ModuleType("providers")
    module.ProviderProfile = ProviderProfile
    monkeypatch.setitem(sys.modules, "providers", module)

    class BrokenRedactor(FakeCtx):
        def redact_text(self, text, *, force=False):
            raise RuntimeError("redactor down")

    profile = approval_provider.make_profile(BrokenRedactor(), gate_factory=lambda: FakeGate())
    client = profile.create_client(api_key="x")
    messages = [{"role": "user", "content": "flagged as: x\n<command>cat secrets</command>"}]
    # The exception propagates: Hermes's smart-approval path escalates on any error.
    with pytest.raises(RuntimeError, match="redactor down"):
        client.chat.completions.create(model="jev-1.16", messages=messages)


# -- High: breaker half-open ------------------------------------------------------------------

def test_failed_trial_reopens_the_breaker_at_any_threshold(tmp_path):
    clock = {"t": NOW}
    breaker = Breaker(tmp_path / "breaker.json", failures=3, cooldown_s=30, now=lambda: clock["t"])
    for _ in range(3):
        breaker.fail("p")
    assert breaker.is_open("p") is True
    clock["t"] += 31
    assert breaker.is_open("p") is False  # the trial
    breaker.fail("p")                     # the trial failed: must re-open, not close
    assert breaker.is_open("p") is True
    assert breaker.snapshot()["p"]["open"] is True
    assert breaker.snapshot()["p"]["open_for_s"] == 30


def test_trial_lease_is_shared_between_instances_and_expires(tmp_path):
    clock = {"t": NOW}
    path = tmp_path / "breaker.json"
    first = Breaker(path, failures=1, cooldown_s=30, now=lambda: clock["t"])
    first.fail("p")
    clock["t"] += 31
    # A fresh instance (what build_gate creates on every call) must still see the lease.
    assert first.is_open("p") is False
    second = Breaker(path, failures=1, cooldown_s=30, now=lambda: clock["t"])
    assert second.is_open("p") is True, "a second caller must not stampede the backend"
    # The trial resolved: the lease is released and the state reflects the outcome.
    second.success("p")
    assert "p" not in second.snapshot()
    # A crashed trialist never released: the lease expires after lease_s.
    third = Breaker(path, failures=1, cooldown_s=30, lease_s=10.0, now=lambda: clock["t"])
    third.fail("p")
    clock["t"] += 31
    assert third.is_open("p") is False
    orphan = Breaker(path, failures=1, cooldown_s=30, lease_s=10.0, now=lambda: clock["t"])
    assert orphan.is_open("p") is True
    clock["t"] += 11
    assert orphan.is_open("p") is False  # lease expired: a new trial is admitted


# -- High: NaN / Inf are not numbers -----------------------------------------------------------

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), "nan", "inf"])
def test_non_finite_answers_are_rejected(bad):
    brief = Brief.build({}, {"q": Question.truth("Is it?"),
                             "team": Question.pick("Which?", {"a": "A", "b": "B"}),
                             "sev": Question.rank("How bad?", ("low", "high"))})
    with pytest.raises(ReadingError):
        Reading.from_wire(brief, {"q": {"noul": bad}, "team": {"choice": "a"}, "sev": {"score": 0.0}})
    with pytest.raises(ReadingError):
        Reading.from_wire(brief, {"q": {"noul": 0.5}, "sev": {"score": 0.0},
                                  "team": {"choice": "a", "probabilities": {"a": bad, "b": 1.0}}})
    with pytest.raises(ReadingError):
        Reading.from_wire(brief, {"q": {"noul": 0.5, "confidence": bad}, "team": {"choice": "a"},
                                  "sev": {"score": 0.0}})
    with pytest.raises(ReadingError):
        Reading.from_wire(brief, {"q": {"noul": 0.5}, "team": {"choice": "a"}, "sev": {"score": bad}})


def test_non_finite_policy_values_are_not_numbers():
    reading = Reading.from_wire(Brief.build({}, {"q": Question.truth("?")}), {"q": {"noul": 0.5}})
    policy = Policy("p", (Rule("r", at_least("x", 0.5), "YES"),), default="NO")
    for bad in (float("nan"), float("inf")):
        out = policy.run(reading, {"x": bad})
        assert out.verdict == "NO" and out.trace[0]["detail"] == "x is not a number"
    with pytest.raises(SpecError):
        from verdict.policy import condition_from_dict
        condition_from_dict({"at_least": ["x", float("nan")]})


# -- Medium: purse atomicity, stale holds, key before reserve ----------------------------------

def test_settle_runs_in_one_transaction(tmp_path, monkeypatch):
    purse = Purse(tmp_path / "purse.sqlite")
    original = Purse._db
    modes = []

    def recording(self, *, immediate=False):
        modes.append(immediate)
        return original(self, immediate=immediate)

    monkeypatch.setattr(Purse, "_db", recording)
    hold = purse.reserve(0.01, caps={"per_call": -1}, now=NOW)
    purse.settle(hold, provider="p", model="m", recipe="r", usd=0.01, now=NOW)
    assert modes[-1] is True, "settle must delete the hold and insert the entry atomically"


def test_reserve_reaps_stale_holds(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite", hold_ttl_s=60)
    orphaned = purse.reserve(0.4, caps={"per_call": -1, "total": 1.0}, now=NOW - 120)
    fresh = purse.reserve(0.1, caps={"per_call": -1, "total": 1.0}, now=NOW)
    # A caller that died mid-request must not consume the cap forever.
    purse.reserve(0.5, caps={"per_call": -1, "total": 1.0}, now=NOW)
    assert purse.spend(now=NOW)["open_holds"] == 2  # fresh + the new one; the orphan is gone
    purse.release(fresh)
    purse.release(orphaned)  # releasing an already-reaped hold is a no-op


def test_missing_key_is_checked_before_a_budget_hold(tmp_path, monkeypatch):
    h = build_gate(tmp_path, [], settings_obj=settings(), secret="")
    calls = []
    original = h.gate.purse.reserve
    monkeypatch.setattr(h.gate.purse, "reserve", lambda *a, **k: (calls.append(a), original(*a, **k))[1])
    with pytest.raises(Exception):
        h.gate.ask(Brief.build("x", {"q": Question.truth("?")}))
    assert calls == [], "an unconfigured route must not touch the spend ledger"


# -- Medium: redaction covers keys and questions ----------------------------------------------

def test_redact_state_redacts_mapping_keys():
    out = redact_state({"sk-secret-key": {"sk-secret": ["sk-secret", 1]}}, lambda t: t.replace("sk-secret", "«r»"))
    assert out == {"«r»-key": {"«r»": ["«r»", 1]}}


def test_gate_redacts_question_instructions_and_criteria(tmp_path):
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.5}, "team": {"choice": "a"}})],
                   settings_obj=settings(redact=None), redact=lambda t: t.replace("sk-secret", "«r»"))
    brief = Brief.build({"note": "sk-secret in state"}, {
        "q": Question.truth("Is `note` about sk-secret?"),
        "team": Question.pick("Which sk-secret team?", {"a": "the sk-secret option", "b": "other"})})
    h.gate.ask(brief)
    payload = json.loads(h.transport.calls[0]["payload"])
    assert "sk-secret" not in h.transport.calls[0]["payload"].decode()
    assert payload["questions"]["q"]["instructions"] == "Is `note` about «r»?"
    assert payload["questions"]["team"]["criteria"]["a"] == "the «r» option"


# -- High: misconfigured modes never silently disable a gate; memory gate reviews the unknown ----

def test_unknown_mode_strings_resolve_to_the_strictest_mode_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="verdict.settings"):
        s = Settings.from_mapping({"memory_gate": "enforce", "pretool_gate": "banana",
                                   "posttool_review": "banana", "grounding": "banana",
                                   "verify_gate": "banana", "inbound_triage": "banana"})
    assert s.memory_gate == "block" and s.pretool_gate == "enforce"
    assert s.posttool_review == "hint" and s.grounding == "mark"
    assert s.verify_gate == "enforce" and s.inbound_triage == "enforce"
    assert caplog.text.count("not a mode") == 6
    off = Settings.from_mapping({"memory_gate": "off", "pretool_gate": "", "grounding": "OFF"})
    assert off.memory_gate == "off" and off.pretool_gate == "off" and off.grounding == "off"


def _memory_hook(tmp_path, action_args, gate):
    return memory_gate.make_hook(FakeCtx({"memory_gate": "block"}), gate_factory=lambda: gate,
                                 memory_path=lambda target: tmp_path / "MEMORY.md")


def _store_gate():
    from verdict.gate import Decision
    from verdict.policy import Outcome
    from verdict.schema import Reading
    store = Decision(recipe="memory_gate", reading=Reading(values={"durable": 0.9}, raw={}, spreads={}, confidences={}),
                     outcome=Outcome("STORE", "store", "durable and new"), route="opencode_go", model="jev-1.16",
                     usd=0.0, latency_ms=1, cached=False, decision_id="d-store")
    return FakeGate(decision=store)


def test_memory_gate_reviews_unknown_actions_and_only_skips_removals(tmp_path):
    gate = _store_gate()
    hook = _memory_hook(tmp_path, {}, gate)
    # An action Hermes might add later is reviewed, not waved through.
    assert hook(tool_name="memory", args={"action": "append", "target": "memory", "content": "new fact"}) is None
    assert gate.calls[-1][2]["action"] == "append" and "new fact" in gate.calls[-1][2]["proposal"]
    # No recognizable text field: the arguments themselves become the proposal.
    hook(tool_name="memory", args={"action": "upsert", "target": "memory", "entry": {"k": "sk"}})
    assert "upsert" in gate.calls[-1][2]["proposal"]
    # Removals and reads are never gated: single, and a batch that only removes.
    before = len(gate.calls)
    assert hook(tool_name="memory", args={"action": "remove", "target": "memory", "old_text": "x"}) is None
    assert hook(tool_name="memory", args={"action": "view", "target": "memory"}) is None
    assert hook(tool_name="memory", args={"action": "batch", "target": "memory", "operations": [
        {"action": "remove", "old_text": "a"}, {"action": "remove", "old_text": "b"}]}) is None
    assert len(gate.calls) == before
    # In block mode an unknown action with no usable verdict is blocked, never passed.
    blocking = _memory_hook(tmp_path, {}, FakeGate())
    assert blocking(tool_name="memory", args={"action": "upsert", "target": "memory"})["action"] == "block"


# -- Low ----------------------------------------------------------------------------------------

def test_recursive_sweep_skips_files_inside_hidden_directories(tmp_path, monkeypatch):
    (tmp_path / "data" / ".git" / "objects").mkdir(parents=True)
    (tmp_path / "data" / ".hidden").mkdir()
    (tmp_path / "data" / "visible").mkdir()
    for path in ("data/.git/objects/pack.bin", "data/.hidden/secret.bin", "data/visible/report.bin"):
        (tmp_path / path).write_bytes(b"x" * 10)
    import time
    old = time.time() - 40 * 86400
    for path in (tmp_path / "data").rglob("*.bin"):
        import os
        os.utime(path, (old, old))
    from verdict.commands import _sweep_candidates
    names = [p.name for p in _sweep_candidates(tmp_path / "data", limit=10, min_age_days=30, recursive=True)]
    assert names == ["report.bin"]


def test_tool_gate_never_reviews_the_decide_tool_itself():
    gate = FakeGate()
    hook = tool_gate.make_hook(FakeCtx({"pretool_gate": "enforce", "pretool_gate_tools": ["decide"]}),
                               gate_factory=lambda: gate)
    assert hook(tool_name="decide", args={"state": "x", "recipe": "tool_gate"}) is None
    assert gate.calls == []


def test_reliability_svg_escapes_recipe_names():
    report = {"reliability": {}, "samples": 1, "brier": 0.1,
              "per_recipe": {"a&b<c": {"graded": 1, "upheld": 1, "brier": 0.1}}}
    svg = commands._reliability_svg(report)
    assert "a&amp;b&lt;c" in svg and "a&b<c" not in svg


def test_gate_default_version_matches_the_runtime_version():
    from verdict.runtime import VERSION
    assert inspect.signature(Gate.__init__).parameters["version"].default == VERSION


def test_state_chars_is_the_state_size_on_hits_and_misses(tmp_path):
    answers = {"q": {"noul": 0.5}}
    h = build_gate(tmp_path, [ok(answers), ok(answers)], settings_obj=settings(cache_ttl_s=300))
    brief = Brief.build({"note": "hello"}, {"q": Question.truth("?")})
    h.gate.ask(brief)
    h.gate.ask(brief)
    rows = h.gate.journal.rows()
    assert [row["cached"] for row in rows] == [False, True]
    assert {row["state_chars"] for row in rows} == {len(json.dumps({"note": "hello"}))}


def test_cache_key_ignores_policy_context_and_price_but_not_the_model(tmp_path):
    base = dict(provider="custom", model_name="m", usd_per_mtok=1.0, cache_ttl_s=300,
                base_url="https://one.example/v1/systemone")
    h = build_gate(tmp_path, [ok({"q": {"noul": 0.5}})], settings_obj=settings(**base))
    brief = Brief.build("x", {"q": Question.truth("?")})
    assert h.gate.ask(brief, tag="a").cached is False
    # Same brief, different policy context and price: the raw answers are still valid.
    repriced = Gate(settings(**{**base, "usd_per_mtok": 2.0}), transport=h.transport, purse=h.gate.purse,
                    cache=h.gate.cache, journal=h.gate.journal, get_secret=lambda n: "k", now=lambda: NOW)
    assert repriced.ask(brief, tag="b").cached is True
    assert len(h.transport.calls) == 1


def test_breaker_writes_state_into_its_sqlite_database(tmp_path):
    breaker = Breaker(tmp_path / "breaker.json", failures=1, now=lambda: NOW)
    breaker.fail("p")
    assert not (tmp_path / "breaker.json").exists()
    assert breaker.lease_path.exists()
    import sqlite3
    conn = sqlite3.connect(breaker.lease_path)
    fails, until = conn.execute("SELECT fails, until FROM state WHERE route = 'p'").fetchone()
    conn.close()
    assert until == NOW + 60.0 and fails == 0
