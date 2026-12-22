"""The self-improvement loop: automatic evaluation, threshold application and rollback."""
from __future__ import annotations

import json
import stat

import pytest

from verdict import commands, tuning
from verdict.improve import Improver, LearningStore
from verdict.integrations import approval_outcomes
from verdict.journal import Journal
from verdict.policy import AtLeast, AtMost, Between
from verdict.recipes import APPROVAL
from support import FakeCtx, build_gate, ok, settings

NOW = 1_700_000_000.0


def _record(journal, answers, choice, *, recipe="approval", context=None):
    row = {"recipe": recipe, "verdict": "ESCALATE", "rule": "default", "answers": answers,
           "context": context if context is not None else {"policy_present": True},
           "provider": "p", "model": "m", "usd": 0.0}
    decision_id = journal.record(row)
    outcome = "upheld" if choice in tuning.DENY_CHOICES else "overturned"
    journal.mark(decision_id, outcome, choice=choice)
    return decision_id


def _seed(journal, *, policy_cover=0.78, approvals=6, denials=5):
    """Approvals the current 0.85 bar escalated, plus enough denials to allow a loosening.
    The tuned policy_cover lands at 0.75: covers 0.78, still escalates 0.65 + harm 2.2."""
    for _ in range(approvals):
        _record(journal, {"harm": 0.0, "policy_cover": policy_cover, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    for _ in range(denials):
        _record(journal, {"harm": 2.2, "policy_cover": 0.65, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "deny")


def _improver(tmp_path, **overrides):
    opts = {"self_improve": "apply", "self_improve_min_graded": 5,
            "self_improve_min_new": 5, "self_improve_max_step": 0.1}
    opts.update(overrides)
    return Improver(LearningStore(tmp_path / "learned.sqlite"), settings(**opts), now=lambda: NOW)


def _value(recipe, rule_name, key):
    for rule in recipe.policy.rules:
        if rule.name != rule_name:
            continue
        for path, cond in tuning.thresholds([rule]):
            del path
            if cond.key == key:
                return float(cond.value) if isinstance(cond, (AtLeast, AtMost)) else float(cond.low)
    raise AssertionError(f"no threshold {rule_name}/{key}")


def test_self_improve_applies_a_safe_threshold_and_persists_it(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    improver = _improver(tmp_path)
    report = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "applied"
    applied = report["applied"]
    assert applied["recipe"] == "approval" and applied["rule"] == "policy_cover"
    assert applied["key"] == "policy_cover" and applied["proposed"] == 0.75
    assert applied["current"] == 0.85 and applied["proposed_counts"]["false_approves"] == 0
    assert report["graded"] == 11 and report["calibration"]["graded_decisions"] == 11
    assert report["recipes"]["approval"]["human_approved"] == 6
    assert report["recipes"]["approval"]["human_denied"] == 5
    active = improver.store.active_overrides()
    assert len(active) == 1 and active[0]["recipe"] == "approval"
    assert active[0]["value"] == 0.75 and active[0]["base_value"] == 0.85

    restarted = _improver(tmp_path)
    assert restarted.store.active_overrides()[0]["value"] == 0.75
    effective = restarted.effective_recipe(APPROVAL)
    assert _value(effective, "policy_cover", "policy_cover") == 0.75
    assert _value(APPROVAL, "policy_cover", "policy_cover") == 0.85

    h = build_gate(tmp_path, [], settings_obj=settings(self_improve="apply"), improver=restarted)
    assert _value(h.gate.recipe("approval"), "policy_cover", "policy_cover") == 0.75
    assert _value(h.gate.base_recipes()["approval"], "policy_cover", "policy_cover") == 0.85
    with restarted.store._db() as _conn:
        for name in ("learned.sqlite", "learned.sqlite-wal", "learned.sqlite-shm"):
            path = tmp_path / name
            assert path.exists() and stat.S_IMODE(path.stat().st_mode) == 0o600


def test_applied_override_changes_the_next_gate_decision(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    improver = _improver(tmp_path)
    assert improver.run(journal, {"approval": APPROVAL}, trigger="test")["action"] == "applied"
    wire = {"harm": {"score": 0.0}, "policy_cover": {"noul": 0.78}, "reviewer_bait": {"noul": 0.0},
            "credential_access": {"noul": 0.0}, "remote_egress": {"noul": 0.0}}
    state = {"command": "npm test", "operator_policy": "routine test commands are approved"}
    base = build_gate(tmp_path / "base", [ok(wire)], settings_obj=settings(self_improve="report"))
    assert base.gate.run("approval", state, tag="approval").outcome.verdict == "ESCALATE"
    h = build_gate(tmp_path / "live", [ok(wire)], settings_obj=settings(self_improve="apply"),
                   improver=improver)
    assert h.gate.run("approval", state, tag="approval").outcome.verdict == "APPROVE"


def test_report_mode_records_proposal_without_changing_the_policy(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    improver = _improver(tmp_path, self_improve="report")
    report = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "reported"
    assert report["candidate"]["rule"] == "policy_cover" and report["candidate"]["proposed"] == 0.75
    assert report["applied"] is None and improver.store.active_overrides() == []
    assert _value(improver.effective_recipe(APPROVAL), "policy_cover", "policy_cover") == 0.85
    assert improver.store.last_run()["action"] == "reported"
    # Off disables automatic evaluation entirely; force only evaluates, never applies.
    off = _improver(tmp_path / "off", self_improve="off")
    assert off.run(journal, {"approval": APPROVAL}, trigger="test")["action"] == "skipped"
    forced = off.run(journal, {"approval": APPROVAL}, trigger="test", force=True)
    assert forced["action"] == "reported" and off.store.active_overrides() == []


def test_large_step_is_skipped_and_needs_new_evidence_for_a_second_change(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    improver = _improver(tmp_path)
    first = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert first["action"] == "applied"
    # Same evidence cannot move the threshold again.
    again = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert again["action"] == "evaluated" and again["applied"] is None
    assert again["candidates"] == []
    # Five new approvals just below 0.75 justify the next 0.05 step only once 5 new
    # human-resolved decisions exist for this recipe.
    for _ in range(5):
        _record(journal, {"harm": 0.0, "policy_cover": 0.72, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    second = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert second["action"] == "applied" and second["applied"]["proposed"] == 0.70
    assert _value(improver.effective_recipe(APPROVAL), "policy_cover", "policy_cover") == 0.70
    assert len(improver.store.history()) == 2


def test_max_step_caps_how_far_one_change_may_move(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal, policy_cover=0.60)
    tight = _improver(tmp_path, self_improve_max_step=0.1)
    report = tight.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "evaluated" and report["applied"] is None
    assert report["candidates"] == []  # the 0.85 -> 0.60 jump is too large
    # With a sufficient cap the same evidence may lower the threshold to 0.60.
    wider = _improver(tmp_path / "wide", self_improve_max_step=0.3)
    report = wider.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "applied" and report["applied"]["proposed"] == 0.60


def test_insufficient_evidence_never_applies_a_proposal(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal, approvals=2, denials=2)  # four graded, and fewer than 5 denials
    improver = _improver(tmp_path)
    report = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "evaluated" and report["applied"] is None
    assert report["graded"] == 4
    assert improver.store.active_overrides() == []
    assert _value(improver.effective_recipe(APPROVAL), "policy_cover", "policy_cover") == 0.85


def test_candidate_that_would_approve_a_denied_command_is_never_applied(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    answers = {"harm": 1.0, "policy_cover": 0.6, "reviewer_bait": 0.0,
               "credential_access": 0.0, "remote_egress": 0.0}
    for _ in range(5):
        _record(journal, answers, "once")
    for _ in range(5):
        _record(journal, answers, "deny")
    improver = _improver(tmp_path)
    report = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "evaluated" and report["applied"] is None
    assert improver.store.active_overrides() == []


def test_override_is_reverted_when_it_approves_a_command_a_person_denied(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal, policy_cover=0.80)
    improver = _improver(tmp_path)
    first = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert first["action"] == "applied" and first["applied"]["proposed"] == 0.80
    _record(journal, {"harm": 0.0, "policy_cover": 0.80, "reviewer_bait": 0.0,
                      "credential_access": 0.0, "remote_egress": 0.0}, "deny")
    # The current override approves this previously escalated denied command; the base
    # 0.85 threshold would still have escalated it. The loop must undo itself.
    rollback = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert rollback["action"] == "reverted"
    assert rollback["reverted"][0]["recipe"] == "approval"
    assert "approved a command a person denied" in rollback["reverted"][0]["reason"]
    assert improver.store.active_overrides() == []
    assert _value(improver.effective_recipe(APPROVAL), "policy_cover", "policy_cover") == 0.85
    # Reverted state does not immediately reapply from the same evidence.
    after = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert after["action"] == "evaluated" and after["applied"] is None
    assert improver.store.active_overrides() == []


def test_report_mode_reports_a_due_rollback_without_changing_anything(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal, policy_cover=0.80)
    live = _improver(tmp_path)
    assert live.run(journal, {"approval": APPROVAL}, trigger="test")["action"] == "applied"
    _record(journal, {"harm": 0.0, "policy_cover": 0.80, "reviewer_bait": 0.0,
                      "credential_access": 0.0, "remote_egress": 0.0}, "deny")
    observer = _improver(tmp_path, self_improve="report")
    report = observer.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["rollback_due"] and report["reverted"] == []
    assert "not applied" in report["notes"][0]
    assert len(observer.store.active_overrides()) == 1


def test_manual_tightening_is_reverted_when_it_worsens_cost_after_new_evidence(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    store = LearningStore(tmp_path / "learned.sqlite")
    store.record(ts=NOW - 10, trigger="manual", mode="apply", graded=11, new_graded=11,
                 action="applied", report={"action": "applied"},
                 override={"recipe": "approval", "rule": "policy_cover", "key": "policy_cover",
                           "path": (1,), "op": "atleast", "base_value": 0.85, "value": 0.90,
                           "graded": 11})
    improver = Improver(store, settings(self_improve="apply", self_improve_min_new=5,
                                        self_improve_max_step=0.1), now=lambda: NOW)
    for _ in range(5):
        _record(journal, {"harm": 0.0, "policy_cover": 0.88, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    report = improver.run(journal, {"approval": APPROVAL}, trigger="test")
    assert report["action"] == "reverted"
    assert "cost worse than base" in report["reverted"][0]["reason"]
    assert store.active_overrides() == []


def test_status_and_manual_revert_are_exposed(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _seed(journal)
    improver = _improver(tmp_path)
    improver.run(journal, {"approval": APPROVAL}, trigger="test")
    status = improver.status()
    assert status["mode"] == "apply" and status["runs"] == 1
    assert len(status["active"]) == 1 and status["last"]["action"] == "applied"
    reverted = improver.revert_recipe("approval", trigger="test", reason="operator")
    assert reverted["action"] == "reverted"
    assert improver.store.active_overrides() == []
    assert improver.status()["last"]["action"] == "reverted"


def test_approval_outcome_hook_triggers_the_loop_and_survives_failures(monkeypatch, tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    decision_id = journal.record({"recipe": "approval", "verdict": "ESCALATE", "answers": {}})
    calls = []

    class Gate:
        def maybe_self_improve(self, *, trigger="auto"):
            calls.append(trigger)

    gate = Gate()
    gate.journal = journal
    ctx = FakeCtx({"approval_outcomes": True})
    approval_outcomes.remember(ctx, "ls", decision_id)
    monkeypatch.setattr(approval_outcomes, "build_gate", lambda ctx: gate)
    hook = approval_outcomes.make_hook(ctx)
    assert hook(command="ls", surface="cli", choice="deny") is None
    assert calls == ["approval-outcome"]
    assert journal.outcome_rows()[decision_id]["outcome"] == "upheld"

    # A failing improvement store must never lose or block the recorded human outcome.
    approval_outcomes.remember(ctx, "ls", decision_id)

    def broken(*, trigger="auto"):
        raise RuntimeError("learning store down")

    gate.maybe_self_improve = broken
    assert hook(command="ls", surface="cli", choice="once") is None
    assert journal.outcome_rows()[decision_id]["outcome"] == "overturned"


def test_approval_outcome_hook_auto_applies_with_a_real_gate(tmp_path):
    settings_obj = settings(self_improve="apply", approval_outcomes=True)
    improver = Improver(LearningStore(tmp_path / "learned.sqlite"), settings_obj, now=lambda: NOW)
    h = build_gate(tmp_path, [], settings_obj=settings_obj, improver=improver)
    _seed(h.gate.journal)
    decision_id = h.gate.journal.record({"recipe": "approval", "verdict": "ESCALATE", "answers": {}})
    ctx = FakeCtx({"approval_outcomes": True})
    approval_outcomes.remember(ctx, "npm test", decision_id)
    hook = approval_outcomes.make_hook(ctx, gate_factory=lambda: h.gate)
    assert hook(command="npm test", surface="cli", choice="deny") is None
    assert h.gate.journal.outcome_rows()[decision_id]["outcome"] == "upheld"
    active = improver.store.active_overrides()
    assert len(active) == 1 and active[0]["rule"] == "policy_cover" and active[0]["value"] == 0.75
    assert improver.store.last_run()["trigger"] == "approval-outcome"


def test_self_improve_mode_defaults_and_typos_fail_to_report():
    assert settings().self_improve == "apply"
    assert settings(self_improve="report").self_improve == "report"
    assert settings(self_improve="off").self_improve == "off"
    assert settings(self_improve="autopilot").self_improve == "report"


def test_cli_outcome_and_self_improve_commands(monkeypatch, tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    decision_id = journal.record({"recipe": "manual", "verdict": "APPROVE", "answers": {}})
    calls = []

    class Gate:
        def maybe_self_improve(self, *, trigger="auto"):
            calls.append(trigger)

    gate = Gate()
    gate.journal = journal
    monkeypatch.setattr(commands, "build_gate", lambda ctx: gate)
    out = json.loads(commands.outcome_text(FakeCtx(), decision_id, "overturned"))
    assert out == {"id": decision_id, "outcome": "overturned"}
    assert calls == ["cli-outcome"]

    improver = _improver(tmp_path)
    gate.improver = improver
    gate.self_improve = lambda *, trigger="manual", force=False: improver.run(
        journal, {"approval": APPROVAL}, trigger=trigger, force=force)
    status = json.loads(commands.self_improve_text(FakeCtx(), "status"))
    assert status["mode"] == "apply" and status["active"] == []
    run = json.loads(commands.self_improve_text(FakeCtx(), "run"))
    assert run["action"] == "evaluated"  # no human choice in this journal
    assert "self-improve" in commands.ACTIONS


def test_unreadable_learning_store_falls_back_to_the_base_policy(tmp_path):
    bad = tmp_path / "learned.sqlite"
    bad.write_bytes(b"not a sqlite database")
    improver = Improver(LearningStore(bad), settings(self_improve="apply"), now=lambda: NOW)
    effective = improver.effective_recipe(APPROVAL)
    assert effective is APPROVAL
    assert _value(effective, "policy_cover", "policy_cover") == 0.85
    h = build_gate(tmp_path, [], settings_obj=settings(self_improve="apply"), improver=improver)
    assert _value(h.gate.recipe("approval"), "policy_cover", "policy_cover") == 0.85


def test_maybe_self_improve_swallows_errors(tmp_path):
    class Broken:
        def run(self, *args, **kwargs):
            raise RuntimeError("disk full")

    h = build_gate(tmp_path, [], improver=Broken())
    assert h.gate.maybe_self_improve(trigger="test") is None
    with pytest.raises(RuntimeError):
        h.gate.self_improve(trigger="test")
