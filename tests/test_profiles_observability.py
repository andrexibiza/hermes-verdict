"""Activation profiles, observability overview/status, trends and generic outcome marking."""
from __future__ import annotations

import json
import time

from verdict import commands, profiles
from verdict.journal import Journal
from verdict.settings import DEFAULTS, Settings
from support import FakeCtx, build_gate, settings

NOW = 1_700_000_000.0


def _shift_decision(journal, decision_id, ts):
    with journal._db() as conn:
        conn.execute("UPDATE decisions SET ts = ? WHERE id = ?", (ts, decision_id))
        conn.execute("UPDATE outcomes SET ts = ? WHERE id = ?", (ts, decision_id))


def test_profiles_use_only_real_settings_and_valid_modes():
    assert profiles.names() == ["observe", "guarded", "strict"]
    listed = profiles.profile_list()
    assert listed["config_root"] == "plugins.entries.verdict.settings"
    assert len(listed["profiles"]) == 3
    recommended = [item["name"] for item in listed["profiles"] if item["recommended"]]
    assert recommended == ["guarded"]
    for name in profiles.names():
        profile = profiles.get_profile(name)
        assert set(profile["settings"]) <= set(DEFAULTS)
        assert profile["notes"]
        parsed = Settings.from_mapping({**DEFAULTS, **profile["settings"]})
        for key, value in profile["settings"].items():
            assert getattr(parsed, key) == value, (name, key)
    assert profiles.get_profile("production")["name"] == "guarded"
    assert profiles.get_profile("shadow")["name"] == "observe"
    assert profiles.get_profile("lockdown")["name"] == "strict"
    assert profiles.get_profile("guarded")["settings"]["pretool_gate"] == "enforce"
    assert profiles.get_profile("guarded")["settings"]["inbound_triage"] == "shadow"
    assert profiles.get_profile("strict")["settings"]["inbound_triage"] == "enforce"

    text = json.loads(commands.profile_text(None, ""))
    assert text["config_root"] == "plugins.entries.verdict.settings"
    guarded = json.loads(commands.profile_text(None, "production"))
    assert guarded["name"] == "guarded" and guarded["recommended"] is True
    assert "unknown profile" in json.loads(commands.profile_text(None, "nope"))["error"]


def test_overview_counts_gates_spend_and_recent_accuracy(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    now = time.time() + 10
    new_approval = journal.record({"recipe": "approval", "tag": "approval", "verdict": "ESCALATE",
                                   "rule": "default", "usd": 0.01})
    new_gate = journal.record({"recipe": "tool_gate", "tag": "tool_gate", "verdict": "BLOCK",
                               "rule": "destructive", "usd": 0.002})
    old_approval = journal.record({"recipe": "approval", "tag": "approval", "verdict": "APPROVE",
                                   "rule": "policy_cover", "usd": 0.005})
    journal.mark(new_approval, "upheld", choice="deny")
    journal.mark(new_gate, "overturned", choice="once")
    journal.mark(old_approval, "upheld", choice="deny")
    _shift_decision(journal, old_approval, now - 48 * 3600)

    report = journal.overview(hours=24, now=now)
    assert report["decisions"] == 3 and report["decisions_window"] == 2
    assert report["usd_total"] == 0.017 and report["usd_window"] == 0.012
    assert report["by_recipe"]["approval"]["decisions"] == 2
    assert report["by_recipe"]["approval"]["window"] == 1
    assert report["by_tag"]["approval"]["window"] == 1
    assert report["by_tag"]["tool_gate"]["window"] == 1
    assert report["by_tag"]["tool_gate"]["window_verdicts"] == {"BLOCK": 1}
    assert report["window_verdicts"] == {"BLOCK": 1, "ESCALATE": 1}
    assert report["outcomes"]["graded"] == 3 and report["outcomes"]["upheld"] == 2
    assert report["outcomes"]["uphold_rate"] == 0.6667
    assert report["outcomes_window"]["graded"] == 2
    assert report["outcomes_window"]["upheld"] == 1
    assert report["outcomes_window"]["uphold_rate"] == 0.5
    assert "fired (24h):" in commands._fired_summary(report)
    assert "approval 1" in commands._fired_summary(report)
    assert "accuracy: 24h 1/2 upheld (50.0%)" in commands._accuracy_summary(report)


def test_status_shows_gate_modes_fired_activity_and_accuracy(tmp_path, monkeypatch):
    h = build_gate(tmp_path, [], settings_obj=settings(pretool_gate="enforce", memory_gate="block"))
    decision = h.gate.journal.record({"recipe": "approval", "tag": "approval", "verdict": "ESCALATE",
                                      "rule": "default", "usd": 0.01})
    h.gate.journal.mark(decision, "upheld", choice="deny")
    # Diagnostic tags must not be reported as production gates.
    h.gate.journal.record({"recipe": "approval", "tag": "eval:case", "verdict": "APPROVE"})
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    ctx = FakeCtx({"pretool_gate": "enforce", "memory_gate": "block"})
    text = commands.status_text(ctx)
    assert "gates: pre-tool=enforce" in text and "memory=block" in text
    assert "activity (24h):" in text
    assert "fired (24h):" in text and "approval 1 (ESCALATE=1)" in text
    assert "eval:case" not in text
    assert "accuracy: 24h 1/1 upheld (100.0%)" in text
    assert "spend: hour" in text
    stats = json.loads(commands.stats_text(ctx))
    assert stats["overview"]["decisions_window"] == 2


def test_trends_buckets_decisions_spend_and_outcomes_by_utc_day(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite")
    today = journal.record({"recipe": "approval", "verdict": "ESCALATE", "usd": 0.01})
    yesterday = journal.record({"recipe": "tool_gate", "verdict": "BLOCK", "usd": 0.002,
                                "cached": True})
    old = journal.record({"recipe": "approval", "verdict": "APPROVE", "usd": 0.005})
    journal.mark(today, "upheld", choice="deny")
    journal.mark(yesterday, "overturned", choice="once")
    journal.mark(old, "upheld", choice="deny")
    _shift_decision(journal, today, NOW)
    _shift_decision(journal, yesterday, NOW - 86400)
    _shift_decision(journal, old, NOW - 5 * 86400)

    report = journal.trends(days=3, now=NOW + 3600)
    assert report["days"] == 3 and report["timezone"] == "UTC"
    assert [bucket["date"] for bucket in report["series"]] == [
        "2023-11-12", "2023-11-13", "2023-11-14"]
    day2, day1, day0 = report["series"]
    assert day2 == {"date": "2023-11-12", "decisions": 0, "cached": 0, "usd": 0.0,
                    "upheld": 0, "overturned": 0, "graded": 0, "uphold_rate": None}
    assert day1["decisions"] == 1 and day1["cached"] == 1 and day1["usd"] == 0.002
    assert day1["overturned"] == 1 and day1["graded"] == 1 and day1["uphold_rate"] == 0.0
    assert day0["decisions"] == 1 and day0["upheld"] == 1 and day0["uphold_rate"] == 1.0
    assert report["totals"] == {"decisions": 2, "cached": 1, "usd": 0.012,
                                "upheld": 1, "overturned": 1, "graded": 2, "uphold_rate": 0.5}


def test_trends_text_reads_the_gate_journal(tmp_path, monkeypatch):
    h = build_gate(tmp_path, [])
    h.gate.journal.record({"recipe": "approval", "verdict": "ESCALATE", "usd": 0.01})
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.trends_text(FakeCtx(), 7))
    assert out["days"] == 7 and len(out["series"]) == 7
    assert out["totals"]["decisions"] == 1


def test_cli_dispatches_profile_and_trends_with_days(tmp_path, monkeypatch, capsys):
    h = build_gate(tmp_path, [])
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    import argparse
    parser = argparse.ArgumentParser()
    commands.setup_cli(parser)
    assert commands.make_cli(FakeCtx())(parser.parse_args(["profile", "guarded"])) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "guarded"
    assert commands.make_cli(FakeCtx())(parser.parse_args(["trends", "2"])) == 0
    assert json.loads(capsys.readouterr().out)["days"] == 2


def test_outcome_cli_records_a_choice_for_tuning(tmp_path, monkeypatch):
    h = build_gate(tmp_path, [])
    decision = h.gate.journal.record({"recipe": "approval", "verdict": "ESCALATE", "answers": {}})
    monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
    out = json.loads(commands.outcome_text(FakeCtx(), decision, "upheld", choice="deny"))
    assert out == {"id": decision, "outcome": "upheld", "choice": "deny"}
    assert h.gate.journal.outcome_rows()[decision] == {"outcome": "upheld", "choice": "deny"}
    # No choice keeps the old two-field reply and still marks calibration outcomes.
    other = h.gate.journal.record({"recipe": "approval", "verdict": "APPROVE", "answers": {}})
    assert json.loads(commands.outcome_text(FakeCtx(), other, "overturned")) == {
        "id": other, "outcome": "overturned"}
