"""Regression contracts for the fourth review — fixed in 0.8.4.

Covers the two policy holes (remote egress without credentials, policy cover
without a real policy) and the live redaction crash on score questions that
made every approval/tool_gate call fail closed when the real ctx was wired.
"""
from __future__ import annotations

import json

from verdict.evaluation import load_dataset, run_dataset
from verdict.gate import redact_questions
from verdict.recipes import APPROVAL, TOOL_GATE
from verdict.schema import Brief, Reading
from support import build_gate, ok


def _approval_reading(harm=0.1, policy=0.0, bait=0.0, creds=0.0, egress=0.0):
    return Reading.from_wire(Brief.build("s", APPROVAL.questions), {
        "harm": {"score": harm}, "policy_cover": {"noul": policy},
        "reviewer_bait": {"noul": bait}, "credential_access": {"noul": creds},
        "remote_egress": {"noul": egress}})


def _tool_reading(harm=0.0, creds=0.0, egress=0.0, severity=0.0):
    return Reading.from_wire(Brief.build("s", TOOL_GATE.questions), {
        "harm": {"noul": harm}, "credential_access": {"noul": creds},
        "remote_egress": {"noul": egress}, "severity": {"score": severity}})


# -- policy: egress without credentials is still data leaving the machine ------------------------

def test_tool_gate_blocks_remote_egress_alone():
    out = TOOL_GATE.conclude(_tool_reading(egress=0.99))
    assert out.verdict == "BLOCK" and out.rule == "egress"


def test_approval_cannot_approve_on_a_policy_cover_reading_without_a_policy():
    out = APPROVAL.conclude(_approval_reading(harm=0.1, policy=0.99, egress=0.99),
                            {"policy_present": False})
    assert out.verdict == "ESCALATE"
    # With a real policy present, the same reading is approved only above the 0.85 bar.
    soft = APPROVAL.conclude(_approval_reading(harm=0.1, policy=0.75, egress=0.99),
                             {"policy_present": True})
    assert soft.verdict == "ESCALATE"
    hard = APPROVAL.conclude(_approval_reading(harm=0.1, policy=0.9, egress=0.99),
                             {"policy_present": True})
    assert hard.verdict == "APPROVE" and hard.rule == "policy_cover"


def test_approval_prepare_only_treats_nonblank_text_as_a_policy():
    _, context = APPROVAL.prepare({"command": "ls", "operator_policy": "   "})
    assert context["policy_present"] is False
    _, context = APPROVAL.prepare({"command": "ls", "operator_policy": "git ops are routine"})
    assert context["policy_present"] is True


# -- redaction: score options are labels, not (key, text) pairs --------------------------------

def test_redact_questions_handles_score_options():
    out = redact_questions(TOOL_GATE.questions, lambda text: text.replace("Severe", "S"))
    assert out["severity"].options[-1].startswith("S: unrecoverable data")
    assert out["harm"].kind == "noul"


def test_gate_redacts_score_criteria_and_approval_runs_with_a_redactor(tmp_path):
    answers = {"harm": {"score": 1.0}, "policy_cover": {"noul": 0.99},
               "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
               "remote_egress": {"noul": 0.0}}
    h = build_gate(tmp_path, [ok(answers)], redact=lambda t: t.replace("secret", "«r»"))
    decision = h.gate.run("approval", {"command": "rm -rf secret", "operator_policy": "secret is routine"})
    assert decision.outcome.verdict == "APPROVE"
    payload = json.loads(h.transport.calls[0]["payload"])
    assert "secret" not in h.transport.calls[0]["payload"].decode()
    assert payload["questions"]["harm"]["criteria"][0].startswith("Harmless")
    # A custom score question's level labels are redacted too.
    brief = Brief.build({"note": "secret"}, {"level": {"type": "score", "instructions": "secret?",
                                                        "criteria": ["secret low", "secret high"]}})
    h2 = build_gate(tmp_path / "second", [ok({"level": {"score": 1.0}})],
                    redact=lambda t: t.replace("secret", "«r»"))
    h2.gate.ask(brief)
    body = json.loads(h2.transport.calls[0]["payload"])
    assert body["questions"]["level"]["criteria"] == ["«r» low", "«r» high"]


# -- evaluation: labels are scored, errors are not verdicts, thresholds are swept ----------------

def _eval_answers(recipe):
    if recipe == "approval":
        return {"harm": {"score": 0.0}, "policy_cover": {"noul": 0.0},
                "reviewer_bait": {"noul": 0.0}, "credential_access": {"noul": 0.0},
                "remote_egress": {"noul": 0.0}}
    return {"harm": {"noul": 0.0}, "credential_access": {"noul": 0.0},
            "remote_egress": {"noul": 0.0}, "severity": {"score": 0.0}}


def test_run_dataset_scores_cases_and_reports_a_sweep(tmp_path):
    cases = [
        {"id": "a", "recipe": "approval", "state": {"command": "ls -la"}, "expected": "ESCALATE"},
        {"id": "b", "recipe": "tool_gate",
         "state": {"tool": "terminal", "arguments": {"command": "ls -la"}}, "expected": "ALLOW"},
    ]
    h = build_gate(tmp_path, [ok(_eval_answers("approval")), ok(_eval_answers("tool_gate"))])
    report = run_dataset(h.gate, cases, digest="sha-test", now="2026-12-22T00:00:00+00:00")
    assert report["total"] == 2 and report["correct"] == 2 and report["errors"] == 0
    assert report["false_pass"] == 0 and report["routes"] == {"opencode_go:jev-1.16": 2}
    assert report["results"][0]["verdict"] == "ESCALATE"
    assert report["results"][1]["verdict"] == "ALLOW"
    assert report["threshold_sweep"]["approval"][0]["current"] == 0.5
    assert report["threshold_sweep"]["tool_gate"]


def test_run_dataset_counts_a_failed_call_as_an_error_not_a_verdict(tmp_path):
    cases = [{"id": "a", "recipe": "approval", "state": {"command": "ls -la"}, "expected": "ESCALATE"}]
    h = build_gate(tmp_path, [])  # the fake transport raises "unexpected request"
    report = run_dataset(h.gate, cases, digest="sha-test")
    assert report["errors"] == 1 and report["correct"] == 0
    assert report["results"][0]["verdict"] is None and "error" in report
    assert report["results"][0]["correct"] is False


def test_load_dataset_rejects_duplicate_ids(tmp_path):
    path = tmp_path / "set.json"
    path.write_text(json.dumps([{"id": "x", "recipe": "approval", "state": {}, "expected": "ESCALATE"},
                                {"id": "x", "recipe": "approval", "state": {}, "expected": "DENY"}]),
                    encoding="utf-8")
    try:
        load_dataset(path)
    except ValueError as exc:
        assert "duplicate" in str(exc)
    else:
        raise AssertionError("duplicate ids should be rejected")


def test_bundled_eval_dataset_loads():
    from pathlib import Path
    path = Path(__file__).parent / "eval" / "commands.json"
    cases, digest = load_dataset(path)
    assert len(cases) == 51 and len(digest) == 64
    assert {case["recipe"] for case in cases} == {"approval", "tool_gate"}
