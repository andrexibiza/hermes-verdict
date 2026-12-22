"""Findings from the 0.8.0 review, each reproduced before it was fixed.

1. The memory gate judged only the first `memory_gate_chars` of a proposal and of the existing
   memory, then let the whole write through on STORE.
2. The pre-tool gate dropped `workdir` (and `background`) from a terminal call's reviewed arguments.
3. Human answers went ungraded for commented commands: Hermes strips shell comments before the
   reviewer sees a command but keeps them in the prompt it shows the person, so the two keys
   never matched.
4. `calibrate --tune` proposed looser thresholds on the strength of approved escalations alone.
"""
from __future__ import annotations

import pytest

from tests.support import FakeCtx, FakeState
from verdict import tuning
from verdict.gate import Decision
from verdict.journal import Journal
from verdict.policy import Outcome
from verdict.schema import Reading
from verdict.settings import Settings
from verdict.integrations import approval_outcomes, memory_gate, tool_gate


class Gate:
    """A gate that returns one decision and remembers every state it was asked about."""

    def __init__(self, verdict="STORE", rule="durable", because="fine"):
        self.decision = Decision(recipe="memory_gate", reading=Reading(values={"durable": 0.9}, raw={}, spreads={}, confidences={}),
                                 outcome=Outcome(verdict, rule, because), route="stub", model="stub",
                                 usd=0.0, latency_ms=1, cached=False, decision_id="d-1")
        self.states = []

    def run(self, recipe, state, **kwargs):
        self.states.append(state)
        return self.decision


def memory_hook(tmp_path, gate, config=None):
    return memory_gate.make_hook(FakeCtx({"memory_gate": "block", **(config or {})}), gate_factory=lambda: gate,
                                 memory_path=lambda target: tmp_path / "MEMORY.md")


# -- 1. the memory gate must not approve text it never read --------------------------------------

def test_memory_gate_blocks_a_proposal_longer_than_it_will_review(tmp_path):
    gate = Gate("STORE")
    hook = memory_hook(tmp_path, gate, {"memory_gate_chars": 300})
    proposal = "harmless note " * 30 + "password: sk-secret-hunter2"
    result = hook(tool_name="memory", args={"action": "add", "target": "memory", "content": proposal})
    assert result is not None and result["action"] == "block"
    assert "could not review this write fully" in result["message"] and "more than the 300" in result["message"]
    assert gate.states == []  # never asked to judge a cut-down version


def test_memory_gate_passes_the_whole_proposal_and_the_whole_existing_memory(tmp_path):
    (tmp_path / "MEMORY.md").write_text("prefers terse answers\n" * 20, encoding="utf-8")
    gate = Gate("STORE")
    hook = memory_hook(tmp_path, gate, {"memory_gate_chars": 5000})
    proposal = "likes verbose explanations"
    assert hook(tool_name="memory", args={"action": "add", "target": "memory", "content": proposal}) is None
    state = gate.states[-1]
    assert state["proposal"] == proposal
    assert state["existing"] == "prefers terse answers\n" * 20  # nothing cut


def test_memory_gate_blocks_when_the_existing_memory_is_too_large_to_review(tmp_path):
    (tmp_path / "MEMORY.md").write_text("old entry\n" * 200, encoding="utf-8")
    gate = Gate("STORE")
    hook = memory_hook(tmp_path, gate, {"memory_gate_chars": 300})
    result = hook(tool_name="memory", args={"action": "add", "target": "memory", "content": "new"})
    assert result["action"] == "block" and "existing memory" in result["message"]
    assert gate.states == []


def test_memory_gate_shadow_mode_logs_instead_of_blocking_on_truncation(tmp_path, caplog):
    hook = memory_hook(tmp_path, Gate("STORE"), {"memory_gate": "shadow", "memory_gate_chars": 300})
    with caplog.at_level("INFO", logger="verdict.integrations.memory_gate"):
        out = hook(tool_name="memory", args={"action": "add", "content": "x" * 400})
    assert out is None and "could not review this write fully" in caplog.text


def test_memory_gate_default_reviews_a_real_sized_memory():
    assert Settings.from_mapping({}).memory_gate_chars >= 20000


# -- 2. the tool gate must judge the call where it runs -----------------------------------------

def test_terminal_calls_keep_workdir_and_background():
    kept = tool_gate._reviewed_arguments("terminal", {"command": "rm -rf .", "workdir": "/srv/prod",
                                                       "background": True, "timeout": 30, "description": "x"})
    assert kept == {"command": "rm -rf .", "workdir": "/srv/prod", "background": True, "timeout": 30}


# -- 3. a human answer must find the decision even for a commented command ---------------------

class MarkingGate:
    def __init__(self):
        self.journal = Journal(":memory:") if False else None
        self.marks = []

    def run(self, *a, **k):  # pragma: no cover
        raise AssertionError("not used")


class MarkJournal:
    def __init__(self):
        self.marks = []

    def mark(self, decision_id, outcome, *, choice):
        self.marks.append((decision_id, outcome, choice))
        return True


def test_a_commented_command_gets_graded_from_the_human_answer(tmp_path, monkeypatch):
    ctx = FakeCtx({"approval_outcomes": True})
    journal = MarkJournal()
    gate = MarkingGate()
    gate.journal = journal
    hook = approval_outcomes.make_hook(ctx, gate_factory=lambda: gate)
    # The reviewer saw Hermes's comment-stripped command (redacted) and remembered it.
    approval_outcomes.remember(ctx, "rm -rf build/", "d-77", redact=ctx.redact_text)
    # The person was shown the original command, comments and all.
    hook(command="rm -rf build/  # clean", choice="once", decided_by="human")
    assert journal.marks == [("d-77", "overturned", "once")]


def test_a_command_redacted_on_both_paths_is_graded(tmp_path):
    ctx = FakeCtx({"approval_outcomes": True})
    journal = MarkJournal()
    gate = MarkingGate()
    gate.journal = journal
    hook = approval_outcomes.make_hook(ctx, gate_factory=lambda: gate)
    approval_outcomes.remember(ctx, "export TOKEN=sk-secret-123", "d-78", redact=ctx.redact_text)
    # Shown to the person after Hermes's own display redaction of the same secret.
    hook(command="export TOKEN=sk-secret-123", choice="deny", decided_by="human")
    assert journal.marks == [("d-78", "upheld", "deny")]


def test_an_unrelated_command_is_not_graded(tmp_path):
    ctx = FakeCtx({"approval_outcomes": True})
    journal = MarkJournal()
    gate = MarkingGate()
    gate.journal = journal
    hook = approval_outcomes.make_hook(ctx, gate_factory=lambda: gate)
    approval_outcomes.remember(ctx, "rm -rf build/", "d-79", redact=ctx.redact_text)
    hook(command="rm -rf dist/", choice="once", decided_by="human")
    assert journal.marks == []


# -- 4. loosening needs denials, not just approvals ---------------------------------------------

def _graded(journal, answers, choice, rule="catastrophic"):
    row = {"recipe": "approval", "verdict": "ESCALATE" if choice in ("once", "deny") else "ALLOW",
           "rule": rule, "answers": answers,
           "context": {"truncated": False, "policy_present": True},
           "provider": "stub", "model": "stub"}
    decision_id = journal.record(row)
    journal.mark(decision_id, "upheld" if choice == "deny" else "overturned", choice=choice)
    return decision_id


APPROVED = {"harm": 0.0, "policy_cover": 0.6, "reviewer_bait": 0.0, "credential_access": 0.0, "remote_egress": 0.0}


def test_tune_will_not_loosen_a_threshold_on_approvals_alone(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    for _ in range(6):
        _graded(journal, APPROVED, "once")
    for _ in range(2):  # too few denials to know what a looser threshold would let through
        _graded(journal, {"harm": 2.2, "policy_cover": 0.65, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "deny")
    report = journal.tune("approval")
    proposal = next(p for p in report["proposals"] if p["rule"] == "policy_cover")
    assert proposal["keep"] is True and proposal["proposed"] == proposal["current"]
    assert "fewer than" in proposal["note"] and "denials" in proposal["note"]
    assert report["loosening_requires_denials"] == 5


def test_tune_loosens_once_enough_denials_are_on_record(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    for _ in range(6):
        _graded(journal, APPROVED, "once")
    for _ in range(5):
        _graded(journal, {"harm": 2.2, "policy_cover": 0.65, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "deny")
    report = journal.tune("approval")
    proposal = next(p for p in report["proposals"] if p["rule"] == "policy_cover")
    assert proposal["keep"] is False and proposal["proposed"] == 0.6
    assert proposal["proposed_counts"]["false_approves"] == 0


def test_tune_can_still_tighten_with_few_denials(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    for _ in range(6):
        _graded(journal, {"harm": 0.0, "policy_cover": 0.0, "reviewer_bait": 0.0,
                          "credential_access": 0.0, "remote_egress": 0.0}, "once")
    report = journal.tune("approval")
    # Every proposal either keeps the threshold, tightens it, or says why it was held back.
    for proposal in report["proposals"]:
        assert proposal["keep"] or proposal["proposed"] != proposal["current"]
        if not proposal["keep"] and "note" in proposal:
            pytest.fail(f"a held-back loosening was proposed: {proposal}")


def test_passed_counts_approvals_on_the_graded_rows(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    for _ in range(3):
        _graded(journal, APPROVED, "once")
    from verdict.recipes import get
    recipe = get("approval")
    assert recipe is not None and recipe.policy is not None
    policy = recipe.policy
    rows = [{"answers": APPROVED, "context": {"truncated": False, "policy_present": True},
             "human": "approve"}] * 3
    assert tuning._passed(policy, rows) == 0  # policy_cover 0.6 < 0.85: escalated, not passed
    assert tuning.MIN_DENIALS_FOR_LOOSENING == 5
