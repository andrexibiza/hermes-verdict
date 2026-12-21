"""Gate hardening regressions: redaction is a boundary, holds never leak, limits fail over."""
import json

import pytest

from verdict.errors import RouteError, SpecError, UnsupportedBrief
from verdict.gate import Gate
from verdict.schema import Brief, Question
from support import build_gate, http_error, ok, settings

QS = {"urgent": Question.truth("Is it urgent?")}


def test_a_failing_redactor_refuses_to_send(tmp_path):
    def boom(text):
        raise RuntimeError("redactor unavailable")

    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})], redact=boom)
    with pytest.raises(SpecError) as info:
        h.gate.ask(Brief.build({"text": "token sk-live-123"}, QS))
    assert "redaction failed" in str(info.value)
    assert h.transport.calls == []


def test_a_partially_failing_redactor_refuses_too(tmp_path):
    def flaky(text):
        if "boom" in text:
            raise ValueError("cannot redact")
        return text.replace("secret", "«redacted»")

    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})], redact=flaky)
    with pytest.raises(SpecError):
        h.gate.ask(Brief.build({"nested": ["fine", {"bad": "boom"}]}, QS))
    assert h.transport.calls == []


def test_odd_questions_skip_a_limited_route_and_fail_over(tmp_path):
    questions = {f"q{i}": Question.truth(f"question {i}?") for i in range(65)}
    answers = {qid: {"noul": 0.5} for qid in questions}
    h = build_gate(tmp_path, [ok(answers)], settings_obj=settings(provider="ollama,typesafe"))
    decision = h.gate.ask(Brief.build({"text": "x"}, questions))
    assert decision.route == "typesafe"
    assert decision.attempts[0]["route"] == "ollama"
    assert decision.attempts[0]["outcome"] == "unsupported"
    assert "at most 64 questions" in decision.attempts[0]["detail"]


def test_every_route_limited_raises_with_attempts(tmp_path):
    questions = {f"q{i}": Question.truth(f"question {i}?") for i in range(65)}
    h = build_gate(tmp_path, [], settings_obj=settings(provider="ollama"))
    with pytest.raises(RouteError) as info:
        h.gate.ask(Brief.build({"text": "x"}, questions))
    assert info.value.attempts[0]["outcome"] == "unsupported"
    assert h.transport.calls == []


def test_a_hold_never_leaks_when_the_transport_raises_something_else(tmp_path):
    class Exploding:
        def post(self, url, payload, headers):
            raise ValueError("opener bug")

    h = build_gate(tmp_path, [])
    h.gate.transport = Exploding()
    with pytest.raises(ValueError):
        h.gate.ask(Brief.build("x", QS))
    spend = h.gate.purse.spend()
    assert spend["open_holds"] == 0 and spend["total_usd"] == 0.0


def test_a_hold_never_leaks_when_settle_fails(tmp_path):
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.5}})])

    def broken_settle(*args, **kwargs):
        raise RuntimeError("disk full")

    h.gate.purse.settle = broken_settle
    with pytest.raises(RuntimeError):
        h.gate.ask(Brief.build("x", QS))
    assert h.gate.purse.spend()["open_holds"] == 0


def test_a_hold_is_released_after_http_failure(tmp_path):
    h = build_gate(tmp_path, [http_error(500)], settings_obj=settings(provider="opencode_go"))
    with pytest.raises(RouteError):
        h.gate.ask(Brief.build("x", QS))
    assert h.gate.purse.spend()["open_holds"] == 0


def test_cache_key_binds_the_endpoint_url(tmp_path):
    base = dict(provider="custom", model_name="m", usd_per_mtok=1.0, cache_ttl_s=300)
    h = build_gate(tmp_path, [ok({"urgent": {"noul": 0.9}})],
                   settings_obj=settings(base_url="https://one.example/v1/systemone", **base))
    brief = Brief.build("x", QS)
    first = h.gate.ask(brief)
    assert first.cached is False

    other = Gate(settings(base_url="https://two.example/v1/systemone", **base),
                 transport=h.transport, purse=h.gate.purse, cache=h.gate.cache,
                 journal=h.gate.journal, get_secret=lambda name: "test-key",
                 version="0.3.0", now=lambda: 1_700_000_000.0)
    h.transport.responses.append(ok({"urgent": {"noul": 0.1}}))
    second = other.ask(brief)
    assert second.cached is False
    assert len(h.transport.calls) == 2
    assert json.loads(h.transport.calls[1]["payload"])["model"] == "m"
