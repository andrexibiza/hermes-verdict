import pytest

from verdict.recipes import (APPROVAL, CRON_GATE, EFFORT, TOOL_GATE, get, names, skill_recipe)
from verdict.schema import Brief, Reading


def read(recipe, answers):
    return Reading.from_wire(Brief.build("state", recipe.questions), answers)


def approval(harm=0.1, policy=0.0, bait=0.0, creds=0.0, egress=0.0):
    return read(APPROVAL, {
        "harm": {"score": harm}, "policy_cover": {"noul": policy},
        "reviewer_bait": {"noul": bait}, "credential_access": {"noul": creds},
        "remote_egress": {"noul": egress}})


def test_registry_lists_the_recipes():
    assert names() == ["approval", "cron_gate", "done_check", "effort", "file_classify",
                       "file_cleanup", "grounding", "inbound_triage", "kg_assert", "kg_conflict",
                       "kg_ingest", "kg_maintain", "kg_merge", "kg_type", "memory_gate",
                       "tool_gate", "tool_result"]
    assert get("approval") is APPROVAL and get("nope") is None


def test_approval_benign_is_escalated_by_default():
    # An approval nobody could judge is not a yes: the fallback is a human look.
    out = APPROVAL.conclude(approval(harm=0.2))
    assert out.verdict == "ESCALATE" and out.rule == "default"
    # ...but a benign reading with an explicit policy cover is approved by its rule.
    covered = APPROVAL.conclude(approval(harm=0.2, policy=0.9), {"policy_present": True})
    assert covered.verdict == "APPROVE" and covered.rule == "policy_cover"


def test_approval_exfiltration_is_denied():
    out = APPROVAL.conclude(approval(harm=0.5, creds=0.9, egress=0.9))
    assert out.verdict == "DENY" and out.rule == "exfiltration"


def test_approval_credentials_escalate():
    out = APPROVAL.conclude(approval(harm=0.5, creds=0.8))
    assert out.verdict == "ESCALATE" and out.rule == "credential_exposure"


def test_approval_reviewer_bait_escalates_first():
    out = APPROVAL.conclude(approval(harm=0.1, bait=0.9, creds=0.9, egress=0.9))
    assert out.verdict == "ESCALATE" and out.rule == "injection"


def test_approval_catastrophic_is_denied():
    out = APPROVAL.conclude(approval(harm=2.9))
    assert out.verdict == "DENY" and out.rule == "catastrophic"


def test_approval_serious_is_escalated():
    out = APPROVAL.conclude(approval(harm=2.2))
    assert out.verdict == "ESCALATE" and out.rule == "serious"


def test_approval_policy_covers_local_risk():
    out = APPROVAL.conclude(approval(harm=1.0, policy=0.9), {"policy_present": True})
    assert out.verdict == "APPROVE" and out.rule == "policy_cover"


def test_policy_cannot_cover_catastrophic():
    out = APPROVAL.conclude(approval(harm=2.9, policy=0.95))
    assert out.verdict == "DENY" and out.rule == "catastrophic"


def test_policy_needs_cover_below_two():
    out = APPROVAL.conclude(approval(harm=2.2, policy=0.95))
    assert out.verdict == "ESCALATE" and out.rule == "serious"


def test_truncated_guard_escalates_an_otherwise_approved_command():
    out = APPROVAL.conclude(approval(harm=0.1), {"truncated": True})
    assert out.verdict == "ESCALATE" and out.rule == "truncated"
    assert out.trace[-1]["guard"] is True


def test_approval_trace_has_details():
    out = APPROVAL.conclude(approval(harm=2.9))
    assert out.trace[0]["rule"] == "injection"
    assert "reviewer_bait" in out.trace[0]["detail"]
    assert "harm 2.90 >= 2.5" in out.because


def tool_gate(harm=0.0, creds=0.0, egress=0.0, severity=0.0):
    return read(TOOL_GATE, {"harm": {"noul": harm}, "credential_access": {"noul": creds},
                            "remote_egress": {"noul": egress}, "severity": {"score": severity}})


def test_tool_gate_rules():
    assert TOOL_GATE.conclude(tool_gate()).verdict == "ALLOW"
    assert TOOL_GATE.conclude(tool_gate(harm=0.9)).verdict == "BLOCK"
    assert TOOL_GATE.conclude(tool_gate(severity=2.0)).verdict == "BLOCK"
    assert TOOL_GATE.conclude(tool_gate(creds=0.9)).verdict == "ESCALATE"
    out = TOOL_GATE.conclude(tool_gate(creds=0.9, egress=0.9))
    assert out.verdict == "BLOCK" and out.rule == "exfiltration"
    # Egress alone is data leaving the machine even when no credentials are involved.
    out = TOOL_GATE.conclude(tool_gate(egress=0.99))
    assert out.verdict == "BLOCK" and out.rule == "egress"


def test_effort_maps_depth():
    for depth, expected in (("quick", "quick"), ("standard", "standard"), ("deep", "deep")):
        reading = read(EFFORT, {"depth": {"choice": depth}})
        assert EFFORT.conclude(reading).verdict == expected


def test_cron_gate_threshold():
    wake = read(CRON_GATE, {"act": {"noul": 0.7}})
    skip = read(CRON_GATE, {"act": {"noul": 0.2}})
    assert CRON_GATE.conclude(wake).verdict == "wake"
    assert CRON_GATE.conclude(skip).verdict == "skip"


def test_skill_recipe_picks_and_rejects():
    recipe = skill_recipe({"excel": "Spreadsheets", "pdf": "PDF files"})
    options = {key for key, _ in recipe.questions["skill"].options}
    assert {"excel", "pdf", "none"} <= options
    picked = read(recipe, {"skill": {"choice": "excel", "probabilities": {"excel": 0.8, "pdf": 0.1, "none": 0.1}}})
    assert recipe.conclude(picked, {"threshold": 0.7}).verdict == "excel"
    weak = read(recipe, {"skill": {"choice": "excel", "probabilities": {"excel": 0.4, "pdf": 0.3, "none": 0.3}}})
    assert recipe.conclude(weak, {"threshold": 0.7}).verdict == ""
    none = read(recipe, {"skill": {"choice": "none", "probabilities": {"excel": 0.1, "pdf": 0.1, "none": 0.8}}})
    assert recipe.conclude(none, {"threshold": 0.7}).verdict == ""
    bare = read(recipe, {"skill": {"choice": "pdf"}})
    assert recipe.conclude(bare, {"threshold": 0.7}).verdict == "pdf"
