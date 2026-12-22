"""Calibration scores the answers the policy acted on, against the outcome of that action.

`upheld -> every answer should have been 1.0` was wrong three ways: an upheld ALLOW with low
harm scored as a miss, sibling questions that did not drive the verdict were penalized, and
score answers were mixed in as probabilities. A sample now exists only for a noul answer in
the matched rule's condition, and its target follows from the direction the rule acted on.
"""
import json

import pytest

from verdict import commands
from verdict.journal import Journal
from verdict.recipes import APPROVAL, TOOL_RESULT, recipe_from_dict

APPROVAL_ANSWERS = {"harm": 0.5, "policy_cover": 0.1, "reviewer_bait": 0.0,
                    "credential_access": 0.9, "remote_egress": 0.8}


def graded(journal, rule, answers, outcome, *, verdict=None, recipe="approval", choice=None):
    row = {"recipe": recipe, "verdict": verdict or "DENY", "rule": rule, "answers": answers,
           "trace": [], "provider": "p", "model": "m"}
    decision_id = journal.record(row)
    journal.mark(decision_id, outcome, choice=choice)
    return decision_id


def test_only_the_answers_that_drove_the_verdict_are_scored(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # exfiltration = credential_access >= 0.7 and remote_egress >= 0.7: both answers were high
    # and the block was upheld, so both should have been 1.0. The sibling questions (reviewer_bait,
    # policy_cover) and the score answer (harm) did not drive the verdict and are not scored.
    graded(journal, "exfiltration", APPROVAL_ANSWERS, "upheld")
    report = journal.calibration()
    assert set(report["per_question"]) == {"credential_access", "remote_egress"}
    assert report["samples"] == 2
    assert report["per_question"]["credential_access"]["observed"] == 1.0
    assert report["per_question"]["credential_access"]["brier"] == 0.01  # (0.9 - 1)^2
    assert report["per_question"]["remote_egress"]["brier"] == 0.04
    assert report["brier"] == 0.025


def test_an_overturned_verdict_inverts_the_target(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # The same answers, but the person overturned the block: those high answers were wrong.
    graded(journal, "exfiltration", APPROVAL_ANSWERS, "overturned", choice="once")
    report = journal.calibration()
    assert report["per_question"]["credential_access"]["observed"] == 0.0
    assert report["per_question"]["credential_access"]["brier"] == 0.81  # (0.9 - 0)^2
    assert report["by_route"]["p:m"]["brier"] == pytest.approx((0.81 + 0.64) / 2)


def test_the_target_follows_the_direction_the_rule_acted_on(tmp_path):
    # at_least fired: the answer was high. Upheld -> high was right; overturned -> wrong.
    journal = Journal(tmp_path / "journal.sqlite")
    answers = {"policy_cover": 0.9, "harm": 0.2, "reviewer_bait": 0.0, "credential_access": 0.0,
               "remote_egress": 0.0}
    graded(journal, "policy_cover", answers, "upheld", verdict="APPROVE", choice="deny")
    cover = journal.calibration()["per_question"]["policy_cover"]
    assert cover["observed"] == 1.0 and cover["brier"] == 0.01
    # harm is a score question: even though it is in the rule, it is not a probability to score.
    assert "harm" not in journal.calibration()["per_question"]
    # at_most fired (memory_gate "transient": durable <= 0.3 -> SKIP): the answer was low.
    journal = Journal(tmp_path / "other.sqlite")
    graded(journal, "transient", {"durable": 0.1, "duplicate": 0.0, "conflicts": 0.0, "sensitive": 0.0},
           "upheld", recipe="memory_gate", verdict="SKIP")
    low = journal.calibration()["per_question"]["durable"]
    assert low["observed"] == 0.0 and low["brier"] == 0.01
    graded(journal, "transient", {"durable": 0.1, "duplicate": 0.0, "conflicts": 0.0, "sensitive": 0.0},
           "overturned", recipe="memory_gate", verdict="SKIP")
    assert journal.calibration()["per_question"]["durable"]["observed"] == 0.5  # 0 then 1


def test_default_verdicts_and_unknown_recipes_score_nothing(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    graded(journal, "default", APPROVAL_ANSWERS, "upheld", verdict="ESCALATE")  # no rule acted
    graded(journal, "exfiltration", {"credential_access": 0.9}, "upheld", recipe="manual")
    graded(journal, "exfiltration", {"credential_access": 0.9}, "upheld", recipe="no_such_recipe")
    report = journal.calibration()
    assert report["samples"] == 0 and report["per_question"] == {}
    assert report["graded_decisions"] == 3  # graded, but with nothing to score against


def test_any_of_branches_are_ambiguous_and_not_scored(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    # destructive = harm >= 0.7 or severity >= 2.0: which branch fired is unknown.
    graded(journal, "destructive", {"harm": 0.9, "severity": 0.0, "credential_access": 0.0,
                                    "remote_egress": 0.0}, "upheld", recipe="tool_gate", verdict="BLOCK")
    assert journal.calibration()["samples"] == 0
    # credential_exposure = credential_access >= 0.7: a single leaf, scored.
    graded(journal, "credential_exposure", {"harm": 0.1, "severity": 0.0, "credential_access": 0.8,
                                            "remote_egress": 0.0}, "upheld", recipe="tool_gate",
           verdict="ESCALATE")
    report = journal.calibration()
    assert report["samples"] == 1 and report["per_question"]["credential_access"]["brier"] == 0.04


def test_a_user_recipe_is_scored_the_same_way(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    recipe = recipe_from_dict("deploy", {
        "questions": {"risky": {"type": "noul", "instructions": "?"}},
        "rules": [{"name": "deny", "when": {"at_least": ["risky", 0.7]}, "verdict": "DENY"}],
        "default": "ESCALATE"})
    graded(journal, "deny", {"risky": 0.8}, "upheld", recipe="deploy")
    # Not registered in this process: nothing to look the rule up in.
    assert journal.calibration()["samples"] == 0
    # Supplied explicitly (the CLI passes the user recipes file): scored like a built-in.
    out = journal.calibration(recipes={"deploy": recipe})
    assert out["per_question"]["risky"]["brier"] == 0.04


def test_svg_command_still_renders_with_driven_samples(tmp_path, monkeypatch):
    from types import SimpleNamespace
    journal = Journal(tmp_path / "journal.sqlite")
    graded(journal, "exfiltration", APPROVAL_ANSWERS, "upheld")
    monkeypatch.setattr(commands, "build_gate", lambda ctx: SimpleNamespace(journal=journal))
    target = tmp_path / "cal.svg"
    out = json.loads(commands.calibrate_text(Ctx(), svg_path=str(target)))
    assert out["samples"] == 2 and "Reliability" in target.read_text(encoding="utf-8")
    assert "scored the answers that drove the verdict" in out["note"]


class Ctx:
    def get_config(self, key, default=None):
        return default

    def redact_text(self, text, *, force=False):
        return text
