import json
import stat

import pytest

from verdict.errors import BudgetError, RouteError, UnsupportedBrief
from verdict.schema import Brief, Question
from support import build_gate, http_error, ok, settings

QS = {"urgent": Question.truth("Is it urgent?")}


def approval_answers(harm=0.1, policy=0.0, bait=0.0, creds=0.0, egress=0.0):
    return {
        "harm": {"score": harm},
        "policy_cover": {"noul": policy},
        "reviewer_bait": {"noul": bait},
        "credential_access": {"noul": creds},
        "remote_egress": {"noul": egress},
    }


def test_ask_success_records_everything(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.8}}, input_tokens=200)])
    decision = h.gate.ask(Brief.build({"text": "help"}, QS), tag="t")
    assert decision.reading.p("urgent") == 0.8
    assert decision.route == "opencode_go" and decision.model == "jev-1.16"
    assert decision.usd == pytest.approx(200 * 0.021 / 1_000_000)
    assert decision.decision_id.startswith("d-")
    body = json.loads(h.transport.calls[0]["payload"])
    assert body["model"] == "jev-1.16" and body["state"] == {"text": "help"}
    assert h.transport.calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert "hermes-verdict/0.8.5" in h.transport.calls[0]["headers"]["User-Agent"]
    rows = h.gate.journal.tail(5)
    assert rows[-1]["answers"] == {"urgent": 0.8}
    assert rows[-1]["verdict"] == ""
    assert h.gate.purse.spend()["calls"] == 1


def test_run_recipe_applies_the_policy(tmp_path):
    h = build_gate(tmp_path, [ok(approval_answers(harm=2.9))])
    decision = h.gate.run("approval", {"command": "rm -rf /"})
    assert decision.outcome.verdict == "DENY"
    assert decision.outcome.rule == "catastrophic"
    assert decision.recipe == "approval"
    assert decision.reading.rank("harm") == 2.9
    row = h.gate.journal.tail(1)[0]
    assert row["verdict"] == "DENY" and row["rule"] == "catastrophic"
    assert [step["rule"] for step in row["trace"]][-1] == "catastrophic"


def test_failover_on_network_error(tmp_path):
    from verdict.errors import TransportError
    h = build_gate(tmp_path, [TransportError("down"), ok({"urgent": {"noul": 0.5}})],
                   settings_obj=settings(provider="opencode_go,typesafe"))
    decision = h.gate.ask(Brief.build("x", QS))
    assert decision.route == "typesafe"
    assert [a["route"] for a in decision.attempts] == ["opencode_go"]
    assert decision.attempts[0]["outcome"] == "network_error"
    assert h.gate.breaker.snapshot()["opencode_go"]["fails"] == 1
    assert h.transport.calls[1]["url"].startswith("https://api.typesafe.ai")


def test_failover_on_http_error(tmp_path):
    h = build_gate(tmp_path, [http_error(503), ok({"urgent": {"noul": 0.5}})],
                   settings_obj=settings(provider="opencode_go,typesafe"))
    decision = h.gate.ask(Brief.build("x", QS))
    assert decision.route == "typesafe"
    assert decision.attempts[0] == {"route": "opencode_go", "outcome": "http_error", "status": 503}


def test_malformed_answers_fail_over(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 2.0}}), ok({"urgent": {"noul": 0.3}})],
                   settings_obj=settings(provider="opencode_go,typesafe"))
    decision = h.gate.ask(Brief.build("x", QS))
    assert decision.route == "typesafe"
    assert decision.reading.p("urgent") == 0.3
    assert decision.attempts[0]["outcome"] == "malformed_answers"


def test_missing_key_moves_on_and_then_raises(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(provider="opencode_go,typesafe"), secret="")
    with pytest.raises(RouteError) as info:
        h.gate.ask(Brief.build("x", QS))
    assert [a["outcome"] for a in info.value.attempts] == ["missing_key", "missing_key"]
    assert h.transport.calls == []


def test_keyed_route_after_unkeyed_one(tmp_path):
    keys = {"OPENCODE_GO_API_KEY": "", "TYPESAFE_API_KEY": "ts-key"}
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})],
                   settings_obj=settings(provider="opencode_go,typesafe"),
                   secret=lambda name: keys.get(name, ""))
    decision = h.gate.ask(Brief.build("x", QS))
    assert decision.route == "typesafe"
    assert h.transport.calls[0]["headers"]["Authorization"] == "Bearer ts-key"


def test_open_breaker_skips_a_route(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})],
                   settings_obj=settings(provider="opencode_go,typesafe"), breaker_failures=1)
    h.gate.breaker.fail("opencode_go")
    decision = h.gate.ask(Brief.build("x", QS))
    assert decision.route == "typesafe"
    assert decision.attempts == ({"route": "opencode_go", "outcome": "skipped", "reason": "breaker open"},)


def test_all_routes_fail_raises_with_attempts(tmp_path):
    h = build_gate(tmp_path, [http_error(500), http_error(500)],
                   settings_obj=settings(provider="opencode_go,typesafe"))
    with pytest.raises(RouteError) as info:
        h.gate.ask(Brief.build("x", QS))
    assert len(info.value.attempts) == 2
    assert h.gate.purse.spend()["open_holds"] == 0


def test_budget_error_aborts_before_any_request(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(per_call_cap_usd=0.0))
    with pytest.raises(BudgetError):
        h.gate.ask(Brief.build("x", QS))
    assert h.transport.calls == []


def test_daily_cap_aborts(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(daily_cap_usd=0.001))
    h.gate.purse.settle(1, provider="p", model="m", recipe="r", usd=0.01, now=1_700_000_000.0)
    with pytest.raises(BudgetError):
        h.gate.ask(Brief.build("x", QS))


def test_dry_run_estimates_without_sending(tmp_path):
    h = build_gate(tmp_path, [])
    decision = h.gate.ask(Brief.build({"text": "hello"}, QS), dry_run=True)
    assert decision.dry_run is True and decision.est_tokens > 0 and decision.est_usd > 0
    assert h.transport.calls == []
    assert decision.as_dict()["dry_run"] is True


def test_cache_hit_is_free_and_journaled(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.8}}, input_tokens=100)],
                   settings_obj=settings(cache_ttl_s=300))
    brief = Brief.build({"text": "same"}, QS)
    first = h.gate.ask(brief)
    second = h.gate.ask(brief)
    assert first.cached is False and second.cached is True
    assert second.usd == 0.0 and second.reading.p("urgent") == 0.8
    assert len(h.transport.calls) == 1
    assert h.gate.purse.spend()["calls"] == 1
    rows = h.gate.journal.tail(2)
    assert rows[-1]["cached"] is True and rows[-1]["verdict"] == ""


def test_cache_disabled_when_ttl_is_zero(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.8}}), ok({"urgent": {"noul": 0.9}})])
    brief = Brief.build({"text": "same"}, QS)
    h.gate.ask(brief)
    second = h.gate.ask(brief)
    assert second.cached is False and second.reading.p("urgent") == 0.9


def test_cache_round_trips_through_policy(tmp_path):
    h = build_gate(tmp_path, [ok(approval_answers(harm=2.9))], settings_obj=settings(cache_ttl_s=300))
    first = h.gate.run("approval", {"command": "rm -rf /"})
    second = h.gate.run("approval", {"command": "rm -rf /"})
    assert first.outcome.verdict == second.outcome.verdict == "DENY"
    assert second.cached is True and len(h.transport.calls) == 1


def test_redaction_happens_before_sending(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})],
                   redact=lambda text: text.replace("secret", "«redacted»"))
    h.gate.ask(Brief.build({"text": "the secret is out"}, QS))
    body = json.loads(h.transport.calls[0]["payload"])
    assert body["state"] == {"text": "the «redacted» is out"}


def test_max_state_chars_refuses(tmp_path):
    h = build_gate(tmp_path, [], settings_obj=settings(max_state_chars=10))
    with pytest.raises(UnsupportedBrief):
        h.gate.ask(Brief.build({"text": "way too long for this limit"}, QS))


def test_payload_log_is_opt_in_and_0600(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})])
    log = tmp_path / "payloads.jsonl"
    h.gate.payload_path = log
    h.gate.ask(Brief.build({"text": "logged"}, QS))
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    row = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert row["state"] == {"text": "logged"}
    assert row["answers"] == {"urgent": {"noul": 0.5}}


def test_unknown_recipe_is_a_spec_error(tmp_path):
    from verdict.errors import SpecError
    h = build_gate(tmp_path, [])
    with pytest.raises(SpecError):
        h.gate.run("nope", {"x": 1})


def test_custom_route_uses_base_url(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})],
                   settings_obj=settings(provider="custom", base_url="https://decide.example/v1/systemone",
                                         model_name="m", usd_per_mtok=2.0))
    h.gate.ask(Brief.build("x", QS))
    assert h.transport.calls[0]["url"] == "https://decide.example/v1/systemone"
    assert json.loads(h.transport.calls[0]["payload"])["model"] == "m"
