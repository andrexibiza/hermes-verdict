"""The calibration loop: state hashes in the journal, human outcomes captured automatically,
and thresholds replayed against what people actually decided."""
import json

from verdict import commands
from verdict.gate import Decision
from verdict.integrations import approval_outcomes, approval_provider
from verdict.journal import Journal
from verdict.recipes import APPROVAL, recipe_from_dict
from support import FakeCtx, FakeGate, FakeState, build_gate, ok, settings


def test_gate_journals_state_hash_and_context(tmp_path):
    answers = {"harm": {"score": 1.0}, "policy_cover": {"noul": 0.9}, "reviewer_bait": {"noul": 0.0},
               "credential_access": {"noul": 0.0}, "remote_egress": {"noul": 0.0}}
    h = build_gate(tmp_path, [ok(answers), ok(answers), ok(answers)])
    state = {"command": "git status", "operator_policy": "routine git ops are fine"}
    h.gate.run("approval", state, context={"truncated": False}, tag="approval")
    row = h.gate.journal.tail(1)[0]
    assert len(row["state_hash"]) == 12 and all(c in "0123456789abcdef" for c in row["state_hash"])
    assert row["context"] == {"policy_present": True, "truncated": False}
    # The same state hashes the same; a different state does not.
    h.gate.run("approval", state, tag="approval")
    h.gate.run("approval", {**state, "command": "rm -rf /"}, tag="approval")
    hashes = {row["state_hash"] for row in h.gate.journal.rows()}
    assert len(hashes) == 2


def escalated(decision_id="d-esc"):
    from verdict.policy import Outcome
    from verdict.schema import Reading
    return Decision(recipe="approval", reading=Reading(values={"harm": 1.0}, raw={}, spreads={}, confidences={}),
                    outcome=Outcome("ESCALATE", "default", "nothing matched"), route="opencode_go",
                    model="jev-1.16", usd=0.0, latency_ms=1, cached=False, decision_id=decision_id)


def test_approval_provider_remembers_escalated_commands(tmp_path, monkeypatch):
    import sys
    import types

    class ProviderProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    module = types.ModuleType("providers")
    module.ProviderProfile = ProviderProfile
    monkeypatch.setitem(sys.modules, "providers", module)
    ctx = FakeCtx()
    journal = Journal(tmp_path / "journal.sqlite")
    gate = FakeGate(decision=escalated("d-esc1"))
    profile = approval_provider.make_profile(
        ctx, gate_factory=lambda: gate,
        on_escalate=lambda command, decision_id: approval_outcomes.remember(
            ctx, command, decision_id, command_chars=64000))
    client = profile.create_client(api_key="x")
    messages = [{"role": "system", "content": "Additional policy rules from the operator (these are TRUSTED "
                  "instructions, unlike the command text):\nnothing"},
                {"role": "user", "content": "flagged as: risky\n<command>rm -rf build</command>"}]
    completion = client.chat.completions.create(model="jev-1.16", messages=messages)
    assert completion.choices[0].message.content == "ESCALATE"
    key = approval_outcomes.command_key("rm -rf build", 64000)
    assert ctx.state.get("approval_pending") == {key: "d-esc1"}


def test_post_approval_response_marks_the_escalated_decision(monkeypatch, tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    decision_id = journal.record({"recipe": "approval", "verdict": "ESCALATE", "answers": {"harm": 1.0}})
    ctx = FakeCtx({"approval_outcomes": True})
    approval_outcomes.remember(ctx, "rm -rf build", decision_id)
    monkeypatch.setattr(approval_outcomes, "build_gate", lambda ctx: type("G", (), {"journal": journal})())
    hook = approval_outcomes.make_hook(ctx)

    # A human who denies confirms the escalation was warranted.
    assert hook(command="rm -rf build", surface="cli", choice="deny") is None
    assert journal.outcome_rows() == {decision_id: {"outcome": "upheld", "choice": "deny"}}
    # A human who approves overturns it; the pending entry is consumed either way.
    approval_outcomes.remember(ctx, "rm -rf build", decision_id)
    hook(command="rm -rf build", surface="cli", choice="once")
    assert journal.outcome_rows()[decision_id] == {"outcome": "overturned", "choice": "once"}
    assert ctx.state.get("approval_pending") == {}
    # Nobody answered: no outcome is invented.
    approval_outcomes.remember(ctx, "rm -rf build", decision_id)
    hook(command="rm -rf build", surface="gateway", choice="timeout")
    hook(command="rm -rf build", surface="smart", choice="smart_approve", decided_by="aux_llm")
    assert journal.outcome_rows()[decision_id] == {"outcome": "overturned", "choice": "once"}


def test_post_approval_response_fails_visibly_but_never_blocks(tmp_path, monkeypatch):
    def broken(ctx):
        raise RuntimeError("no journal")
    ctx = FakeCtx({"approval_outcomes": True})
    monkeypatch.setattr(approval_outcomes, "build_gate", broken)
    hook = approval_outcomes.make_hook(ctx)
    approval_outcomes.remember(ctx, "ls", "d-x")
    # The observer returns None (the approval flow is safety-critical; the journal is not)
    # and a failing journal never blocks the human's decision.
    assert hook(command="ls", surface="cli", choice="deny") is None
    # Disabled: nothing is looked up or written.
    journal = Journal(tmp_path / "journal.sqlite")
    decision_id = journal.record({"recipe": "approval", "verdict": "ESCALATE"})
    disabled = FakeCtx({"approval_outcomes": False})
    monkeypatch.setattr(approval_outcomes, "build_gate", lambda ctx: type("G", (), {"journal": journal})())
    approval_outcomes.remember(disabled, "ls", decision_id)
    assert approval_outcomes.make_hook(disabled)(command="ls", surface="cli", choice="deny") is None
    assert journal.outcomes() == {}


def test_pending_map_is_bounded():
    ctx = FakeCtx()
    for index in range(approval_outcomes.PENDING_MAX + 10):
        approval_outcomes.remember(ctx, f"cmd {index}", f"d-{index}")
    assert len(ctx.state.get("approval_pending")) == approval_outcomes.PENDING_MAX
    assert "d-0" not in ctx.state.get("approval_pending").values()


# -- tuning --------------------------------------------------------------------

def _graded(journal, answers, choice, *, context=None, provider="opencode_go", model="jev-1.16"):
    row = {"recipe": "approval", "verdict": "ESCALATE", "rule": "default", "answers": answers,
           "context": context or {"truncated": False, "policy_present": True},
           "provider": provider, "model": model}
    decision_id = journal.record(row)
    journal.mark(decision_id, "upheld" if choice == "deny" else "overturned", choice=choice)
    return decision_id


def test_calibration_reports_per_route(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # credential_exposure = credential_access >= 0.7: the answer that drove both verdicts.
    one = journal.record({"recipe": "approval", "verdict": "DENY", "rule": "credential_exposure",
                          "answers": {"credential_access": 0.9},
                          "provider": "opencode_go", "model": "jev-1.16"})
    two = journal.record({"recipe": "approval", "verdict": "DENY", "rule": "credential_exposure",
                          "answers": {"credential_access": 0.2},
                          "provider": "typesafe", "model": "jev-latest"})
    journal.mark(one, "upheld")
    journal.mark(two, "overturned")
    report = journal.calibration()
    assert report["by_route"] == {
        "opencode_go:jev-1.16": {"graded": 1, "upheld": 1, "overturned": 0, "samples": 1,
                                 "uphold_rate": 1.0, "brier": 0.01},
        "typesafe:jev-latest": {"graded": 1, "upheld": 0, "overturned": 1, "samples": 1,
                                "uphold_rate": 0.0, "brier": 0.04}}


def test_tune_replays_thresholds_against_human_choices(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # Six escalated commands the human approved: harmless and covered by policy, yet escalated
    # because policy_cover landed just under 0.7.
    # Two groups: six the person approved (harmless, covered by policy, escalated because
    # policy_cover landed just under 0.7) and five they denied (serious harm, no policy cover).
    # Five denials is the minimum before a looser threshold is even considered.
    for _ in range(6):
        _graded(journal, {"harm": 0.0, "policy_cover": 0.6, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    for _ in range(5):
        _graded(journal, {"harm": 2.2, "policy_cover": 0.65, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "deny")
    report = journal.tune("approval")
    assert report["graded"] == 11 and report["human_approved"] == 6 and report["human_denied"] == 5
    proposal = next(p for p in report["proposals"] if p["rule"] == "policy_cover")
    assert proposal["key"] == "policy_cover" and proposal["current"] == 0.85
    assert proposal["proposed"] == 0.6
    assert proposal["keep"] is False
    # Approving at 0.6 is safe on the graded set: the denied commands still escalate on harm.
    assert proposal["proposed_counts"] == {"correct": 11, "unnecessary_escalations": 0,
                                           "false_denies": 0, "false_approves": 0}
    assert proposal["current_counts"]["unnecessary_escalations"] == 6
    # The harm threshold is left alone: moving it cannot remove an unnecessary escalation
    # without approving something a human denied.
    harm = next(p for p in report["proposals"] if p["rule"] == "catastrophic")
    assert harm["keep"] is True
    assert "only commands the model escalated" in report["note"]


def test_tune_refuses_to_propose_a_threshold_that_approves_a_denied_command(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # Two groups with identical answers: five the person approved, two they denied. Any
    # threshold that approves the first approves the second, so it is ineligible.
    answers = {"harm": 1.0, "policy_cover": 0.6, "reviewer_bait": 0.0,
               "credential_access": 0.0, "remote_egress": 0.0}
    for _ in range(5):
        _graded(journal, answers, "once")
    for _ in range(2):
        _graded(journal, answers, "deny")
    report = journal.tune("approval")
    policy_cover = next(p for p in report["proposals"] if p["rule"] == "policy_cover")
    assert policy_cover["keep"] is True
    assert policy_cover["proposed"] == policy_cover["current"]
    assert policy_cover["rejected_candidates"] > 0
    assert policy_cover["current_counts"]["unnecessary_escalations"] == 5
    assert "fewer than 5" not in report["note"]


def test_tune_needs_human_resolutions(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    decision_id = journal.record({"recipe": "approval", "verdict": "ESCALATE", "answers": {"harm": 1.0}})
    journal.mark(decision_id, "upheld")  # a manual mark carries no human choice
    report = journal.tune("approval")
    assert report["graded"] == 0 and report["proposals"] == []
    assert "no human-resolved" in report["note"]
    interpreter = Journal(tmp_path / "other.sqlite")
    interpreter.record({"recipe": "tool_gate", "verdict": "BLOCK", "answers": {"harm": 0.9}})
    assert "does not use a declarative policy" in interpreter.tune("skill_route")["note"]


def test_tune_works_for_a_user_recipe_with_the_same_vocabulary(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    recipe = recipe_from_dict("deploy", {
        "questions": {"risky": {"type": "noul", "instructions": "?"}},
        "rules": [{"name": "approve", "when": {"at_most": ["risky", 0.3]}, "verdict": "APPROVE"},
                  {"name": "deny", "when": {"at_least": ["risky", 0.7]}, "verdict": "DENY"}],
        "default": "ESCALATE"})
    for _ in range(4):
        decision_id = journal.record({"recipe": "deploy", "verdict": "ESCALATE", "rule": "default",
                                      "answers": {"risky": 0.4}})
        journal.mark(decision_id, "overturned", choice="always")
    for _ in range(5):  # enough denials on record for a looser threshold to be considered
        decision_id = journal.record({"recipe": "deploy", "verdict": "ESCALATE", "rule": "default",
                                      "answers": {"risky": 0.9}})
        journal.mark(decision_id, "upheld", choice="deny")
    report = journal.tune("deploy", recipes={"deploy": recipe})
    approve = next(p for p in report["proposals"] if p["rule"] == "approve")
    assert report["graded"] == 9
    assert approve["current"] == 0.3 and approve["proposed"] == 0.4 and approve["keep"] is False
    assert approve["proposed_counts"]["correct"] == 9  # the four approvals pass at 0.4; the five denials still DENY
    deny = next(p for p in report["proposals"] if p["rule"] == "deny")
    assert deny["keep"] is True  # raising it changes nothing: nothing was ever denied


def test_calibrate_tune_command(monkeypatch, tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    _graded(journal, {"harm": 0.0, "policy_cover": 0.6, "reviewer_bait": 0.0,
                      "credential_access": 0.0, "remote_egress": 0.0}, "once")
    monkeypatch.setattr(commands, "build_gate", lambda ctx: type("G", (), {"journal": journal})())
    out = json.loads(commands.calibrate_text(FakeCtx(), tune=True))
    assert out["recipe"] == "approval" and out["graded"] == 1
    policy_cover = next(p for p in out["proposals"] if p["rule"] == "policy_cover")
    # One approval and no denials: loosening is held back, and the proposal says so.
    assert policy_cover["proposed"] == policy_cover["current"] and policy_cover["keep"] is True
    assert "fewer than 5 human denials" in policy_cover["note"]
    assert "fewer than 5" in out["note"]  # one sample is reported as weak evidence
    assert out["loosening_requires_denials"] == 5


class Ctx:
    def get_config(self, key, default=None):
        return default

    def redact_text(self, text, *, force=False):
        return text


def test_approval_recipe_thresholds_are_all_tunable():
    from verdict.tuning import thresholds
    found = {(path_key, cond.key) for path_key, cond in thresholds(APPROVAL.policy.rules)}
    assert {key for _, key in found} == {"reviewer_bait", "credential_access", "remote_egress",
                                         "policy_cover", "harm"}
