import json

import pytest

from verdict import commands
from support import build_gate, ok, settings

QS_ANSWER = {"is_request": {"noul": 0.1}}


def approval_wire(harm=0.1, **overrides):
    base = {"harm": {"score": harm}, "policy_cover": {"noul": 0.0}, "reviewer_bait": {"noul": 0.0},
            "credential_access": {"noul": 0.0}, "remote_egress": {"noul": 0.0}}
    base.update(overrides)
    return base


@pytest.fixture
def wired(monkeypatch, tmp_path):
    def install(responses, **overrides):
        h = build_gate(tmp_path, responses, settings_obj=settings(**overrides))
        monkeypatch.setattr(commands, "build_gate", lambda ctx: h.gate)
        return h
    return install


class Ctx:
    def get_config(self, key, default=None):
        return default

    def redact_text(self, text, *, force=False):
        return text


def test_status_lists_chain_spend_and_cache(wired):
    wired([ok(QS_ANSWER)])
    text = commands.status_text(Ctx())
    assert "verdict 0.8.6" in text
    assert "chain: opencode_go:jev-1.16" in text
    assert "cache: 0 entries" in text
    assert "journal: 0 decisions" in text


def test_routes_lists_the_catalog():
    text = commands.routes_text()
    for name in ("opencode_go", "typesafe", "ollama", "custom"):
        assert name in text


def test_probe_sends_one_question(wired):
    h = wired([ok(QS_ANSWER)])
    out = json.loads(commands.probe_text(Ctx(), "please deploy this"))
    assert out["answers"]["is_request"] == 0.1
    assert json.loads(h.transport.calls[0]["payload"])["state"] == {"text": "please deploy this"}


def test_probe_requires_text(wired):
    assert "usage" in commands.probe_text(Ctx(), "")


def test_try_runs_a_recipe_from_a_file(wired, tmp_path):
    wired([ok(approval_wire(harm=2.9))])
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"command": "rm -rf /"}), encoding="utf-8")
    out = json.loads(commands.try_text(Ctx(), "approval", str(state_file)))
    assert out["decision"]["verdict"] == "DENY"
    assert out["decision"]["rule"] == "catastrophic"


def test_try_reports_bad_state(wired, tmp_path):
    wired([])
    assert "error" in json.loads(commands.try_text(Ctx(), "approval", str(tmp_path / "missing.json")))


def test_log_explain_outcome_flow(wired, tmp_path):
    wired([ok(approval_wire(harm=2.9))])
    assert commands.log_text(Ctx()) == "no decisions logged yet"
    state_file = tmp_path / "s.json"
    state_file.write_text(json.dumps({"command": "rm -rf /"}), encoding="utf-8")
    decision = json.loads(commands.try_text(Ctx(), "approval", str(state_file)))
    decision_id = decision["id"]

    log = commands.log_text(Ctx(), 5)
    assert decision_id in log
    explain = commands.explain_text(Ctx(), decision_id)
    assert "verdict: DENY" in explain and "trace:" in explain
    assert "catastrophic" in explain
    assert decision_id in commands.explain_text(Ctx(), "")

    result = json.loads(commands.outcome_text(Ctx(), decision_id, "upheld"))
    assert result == {"id": decision_id, "outcome": "upheld"}
    assert "error" in json.loads(commands.outcome_text(Ctx(), decision_id, "maybe"))
    assert "error" in json.loads(commands.outcome_text(Ctx(), "d-nope", "upheld"))
    assert "usage" in commands.outcome_text(Ctx(), "", "")


def test_stats_and_cache_actions(wired):
    wired([ok(QS_ANSWER)])
    commands.probe_text(Ctx(), "hello")
    stats = json.loads(commands.stats_text(Ctx()))
    assert stats["journal"]["decisions"] == 1
    assert stats["spend"]["calls"] == 1
    assert stats["cache"]["entries"] == 0
    assert json.loads(commands.cache_text(Ctx(), "clear")) == {"cleared": 0}
    assert "usage" in commands.cache_text(Ctx(), "nope")


def test_approval_test_reports_verdict_and_rule(wired):
    wired([ok(approval_wire(harm=0.2, policy_cover={"noul": 0.9}))])
    out = json.loads(commands.approval_test_text(Ctx(), "python3 -c 'print(1)'"))
    # The diagnostic state has no operator policy, so a model's policy_cover reading alone
    # cannot approve the command.
    assert out["verdict"] == "ESCALATE" and out["rule"] == "default"
    assert "usage" in commands.approval_test_text(Ctx(), "")


def test_gate_cron_reads_json(wired, tmp_path):
    wired([ok({"act": {"noul": 0.8}})])
    state_file = tmp_path / "cron.json"
    state_file.write_text(json.dumps({"changed": ["README.md"]}), encoding="utf-8")
    out = json.loads(commands.gate_cron_text(Ctx(), str(state_file)))
    assert out["wakeAgent"] is True and out["reason"] == "worth_running"


def test_gate_cron_fails_closed_on_bad_state(wired, tmp_path):
    wired([])
    out = json.loads(commands.gate_cron_text(Ctx(), str(tmp_path / "missing.json")))
    assert out["wakeAgent"] is False and out["reason"].startswith("fail_closed")


def test_cli_dispatch_prints(wired, capsys):
    wired([ok(QS_ANSWER)])
    parser = argparse_parser()
    args = parser.parse_args(["probe", "is", "this", "urgent"])
    assert commands.make_cli(Ctx())(args) == 0
    assert '"is_request": 0.1' in capsys.readouterr().out


def argparse_parser():
    import argparse
    parser = argparse.ArgumentParser()
    commands.setup_cli(parser)
    return parser


def test_slash_commands(wired):
    wired([ok(QS_ANSWER)])
    assert "verdict 0.8.6" in commands.slash(Ctx(), "")
    assert "is_request" in commands.slash(Ctx(), "probe is this urgent")
    assert "usage" in commands.slash(Ctx(), "wat")
