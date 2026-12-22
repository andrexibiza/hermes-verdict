"""Regression contracts for the fifth review: three-valued policy, safe usage parsing,
strict readings, SQLite breaker state and private SQLite files, wire validation, etc."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import threading
import urllib.error

import pytest

from verdict import cache as cache_module
from verdict import gate as gate_module
from verdict import wire
from verdict.breaker import Breaker
from verdict.cache import DecisionCache
from verdict.errors import ReadingError, SpecError
from verdict.journal import Journal
from verdict.policy import (AllOf, AnyOf, AtLeast, AtMost, Equals, IsSet, Policy, Rule,
                            all_of, any_of, at_least, at_most, between, equals, is_set, not_)
from verdict.purse import Purse
from verdict.schema import Brief, Question, Reading
from verdict.transport import Response
from support import build_gate, http_error, ok, settings

NOW = 1_700_000_000.0


class R:
    def __init__(self, **values):
        self.values = values


# -- three-valued conditions: unknown never negates to a pass ---------------------------------

def test_not_of_unknown_does_not_pass():
    reading = R()
    for cond in (at_least("x", 0.5), at_most("x", 0.5), between("x", 0.1, 0.9),
                 equals("x", "a"), is_set("x")):
        assert not_(cond).check(reading, {})[0] is None
    assert not_(at_least("x", 0.5)).check(R(x="not-a-number"), {})[0] is None
    policy = Policy("p", (Rule("not_missing", not_(at_least("x", 0.5)), "PASS"),), default="HOLD")
    out = policy.run(reading)
    assert out.verdict == "HOLD" and out.trace[0]["matched"] is False
    assert not_(not_(at_least("x", 0.5))).check(reading, {})[0] is None


def test_kleene_composition_keeps_unknown_unknown():
    assert all_of(at_least("x", 0.5), at_least("y", 0.5)).check(R(x=0.9), {})[0] is None
    assert all_of(at_least("x", 0.5), at_least("y", 0.5)).check(R(x=0.9, y=0.1), {})[0] is False
    assert any_of(at_least("x", 0.5), at_least("y", 0.5)).check(R(x=0.9), {})[0] is True
    assert any_of(at_least("x", 0.5), at_least("y", 0.5)).check(R(x=0.1), {})[0] is None
    assert any_of(at_least("x", 0.5), at_least("y", 0.5)).check(R(x=0.1, y=0.1), {})[0] is False


def test_constructors_reject_bad_values_and_empty_compositions():
    for call in (
        lambda: at_least("x", True),
        lambda: at_most("x", float("nan")),
        lambda: between("x", 0.0, float("inf")),
        lambda: between("x", 0.9, 0.1),
        lambda: at_least("", 0.5),
        lambda: equals("", "a"),
        lambda: is_set(""),
        all_of,
        any_of,
        lambda: AllOf(()),
        lambda: AnyOf(()),
        lambda: AtLeast("x", float("inf")),
        lambda: AtMost("x", True),
        lambda: Equals("", 1),
        lambda: IsSet(" "),
    ):
        with pytest.raises(SpecError):
            call()


# -- usage parsing cannot crash a valid 200 ---------------------------------------------------

def _answer_json(usage):
    body = {"answers": {"q": {"noul": 0.8}}, "model": "m", "usage": usage}
    return Response(status=200, headers={}, body=json.dumps(body).encode(), elapsed_ms=5)


@pytest.mark.parametrize("usage", [
    {"input_tokens": "abc", "output_tokens": []},
    {"input_tokens": "nope", "output_tokens": {}},
    {"input_tokens": 12, "output_tokens": "bad"},
    {"input_tokens": True, "output_tokens": None},
    {"input_tokens": -1, "output_tokens": -5},
])
def test_bad_usage_does_not_crash_after_a_valid_200(tmp_path, usage):
    h = build_gate(tmp_path, [_answer_json(usage)], settings_obj=settings())
    decision = h.gate.ask(Brief.build("x", {"q": Question.truth("Is it?")}))
    assert decision.reading is not None and decision.reading.p("q") == 0.8
    assert decision.usd >= 0


# -- strict readings --------------------------------------------------------------------------

def test_binary_and_out_of_range_readings_are_rejected():
    brief = Brief.build("x", {"q": Question.truth("?"), "team": Question.pick("?", {"a": "A", "b": "B"})})
    for raw in (True, False, "true", "yes", "false", "no"):
        with pytest.raises(ReadingError):
            Reading.from_wire(brief, {"q": {"noul": raw}, "team": {"choice": "a"}})
    for conf in (1.5, -0.1, float("nan"), True, "0.8"):
        with pytest.raises(ReadingError):
            Reading.from_wire(brief, {"q": {"noul": 0.5, "confidence": conf},
                                      "team": {"choice": "a"}})
    active = Reading.from_wire(brief, {"q": {"noul": 0.5, "confidence": 0.0}, "team": {"choice": "a"}})
    assert active.confidence("q") == 0.0


def test_non_finite_state_is_not_json(tmp_path):
    for value in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(SpecError):
            Brief.build({"x": value}, {"q": Question.truth("?")})
    brief = Brief({"x": float("nan")}, (("q", Question.truth("?")),))
    with pytest.raises(ValueError):
        wire.encode(brief, "m", "systemone")


def test_cache_rejects_non_finite_and_future_timestamps(tmp_path):
    cache = DecisionCache(tmp_path / "cache.sqlite")
    with pytest.raises(ValueError):
        cache.put("k", {"x": float("nan")}, now=NOW)
    cache.put("k", {"ok": True}, now=NOW)
    assert cache.get("k", 60, now=NOW - 1) is None       # future timestamp: not fresh
    assert cache.get("k", 60, now=NOW) == {"ok": True}


def test_cache_reads_do_not_commit(tmp_path, monkeypatch):
    real = cache_module.private_connect
    commits = {"n": 0}

    class Counting:
        def __init__(self, conn):
            self.conn = conn

        def commit(self):
            commits["n"] += 1
            return self.conn.commit()

        def __getattr__(self, name):
            return getattr(self.conn, name)

    monkeypatch.setattr(cache_module, "private_connect", lambda *a, **k: Counting(real(*a, **k)))
    cache = DecisionCache(tmp_path / "cache.sqlite")
    cache.put("k", {"ok": True}, now=NOW)
    before = commits["n"]
    assert cache.get("k", 60, now=NOW) == {"ok": True}
    cache.stats(now=NOW)
    assert commits["n"] == before


# -- private SQLite files and composite indexes -----------------------------------------------

def test_sqlite_files_and_sidecars_are_owner_only_under_a_permissive_umask(tmp_path):
    old = os.umask(0o022)
    try:
        purse = Purse(tmp_path / "purse.sqlite")
        with purse._db() as conn:
            conn.execute("INSERT INTO holds (ts, usd, tag) VALUES (1.0, 0.0, '')")
            for suffix in ("", "-wal", "-shm"):
                path = tmp_path / ("purse.sqlite" + suffix)
                assert stat.S_IMODE(path.stat().st_mode) == 0o600, (suffix, path.stat().st_mode)
        cache = DecisionCache(tmp_path / "cache.sqlite")
        with cache._db(write=True) as conn:
            conn.execute("INSERT INTO cache (key, ts, body) VALUES ('k', 1.0, '{}')")
            for suffix in ("", "-wal", "-shm"):
                path = tmp_path / ("cache.sqlite" + suffix)
                assert stat.S_IMODE(path.stat().st_mode) == 0o600, (suffix, path.stat().st_mode)
        journal = Journal(tmp_path / "journal.sqlite")
        with journal._db() as conn:
            conn.execute("INSERT INTO decisions (id, ts) VALUES ('d', 1.0)")
            for suffix in ("", "-wal", "-shm"):
                path = tmp_path / ("journal.sqlite" + suffix)
                assert stat.S_IMODE(path.stat().st_mode) == 0o600, (suffix, path.stat().st_mode)
        breaker = Breaker(tmp_path / "breaker.json", now=lambda: NOW)
        with breaker._db() as conn:
            conn.execute("INSERT INTO state (route, fails, until) VALUES ('p', 1, 0)")
            for suffix in ("", "-wal", "-shm"):
                path = breaker.lease_path.parent / (breaker.lease_path.name + suffix)
                assert stat.S_IMODE(path.stat().st_mode) == 0o600, (suffix, path.stat().st_mode)
    finally:
        os.umask(old)


def test_purse_has_tag_time_indexes(tmp_path):
    purse = Purse(tmp_path / "purse.sqlite")
    conn = sqlite3.connect(purse.path)
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    conn.close()
    assert {"entries_tag_ts", "holds_tag_ts"} <= names


# -- breaker state is atomic in SQLite --------------------------------------------------------

def test_breaker_legacy_json_is_imported_once(tmp_path):
    path = tmp_path / "breaker.json"
    path.write_text(json.dumps({"p": {"fails": 2, "until": 0.0}}), encoding="utf-8")
    breaker = Breaker(path, failures=5, now=lambda: NOW)
    assert breaker.snapshot()["p"]["fails"] == 2
    assert not path.exists() and (tmp_path / "breaker.json.migrated").exists()


def test_breaker_concurrent_failures_are_not_lost(tmp_path):
    path = tmp_path / "breaker.json"
    workers = 4
    per_worker = 25
    barrier = threading.Barrier(workers)

    def run():
        b = Breaker(path, failures=1000, now=lambda: NOW)
        barrier.wait()
        for _ in range(per_worker):
            b.fail("p")

    threads = [threading.Thread(target=run) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    snapshot = Breaker(path, failures=1000, now=lambda: NOW).snapshot()
    assert snapshot["p"]["fails"] == workers * per_worker


# -- wire validation --------------------------------------------------------------------------

def _brief():
    return Brief.build({"ticket": "x"}, {
        "q": Question.truth("?"), "team": Question.pick("?", {"a": "A", "b": "B"}),
        "severity": Question.rank("?", ("low", "high"))})


def test_wire_rejects_duplicate_and_mismatched_openai_answers():
    brief = _brief()
    with pytest.raises(ReadingError, match="duplicate"):
        wire.from_openai(brief, [{"type": "predicate", "name": "q", "probability": 0.5},
                                 {"type": "predicate", "name": "q", "probability": 0.9}])
    with pytest.raises(ReadingError, match="does not match"):
        wire.from_openai(brief, [{"type": "choice", "name": "q", "choice": "a"}])
    refused = wire.from_openai(brief, [{"type": "refusal", "name": "q"}])
    assert refused == {}


def test_wire_unknown_format_is_not_silently_a_fallback():
    brief = _brief()
    with pytest.raises(SpecError):
        wire.encode(brief, "m", "bogus")
    with pytest.raises(SpecError):
        wire.decode(brief, "bogus", {"answers": {}})


def test_openai_malformed_answer_fails_over_to_next_route(tmp_path):
    answers = {"q": {"noul": 0.2}, "team": {"choice": "a"}, "severity": {"score": 0.0}}
    h = build_gate(tmp_path, [
        Response(status=200, headers={}, body=json.dumps({
            "answers": [{"type": "choice", "name": "q", "choice": "a"}], "usage": {"input_tokens": 4}
        }).encode(), elapsed_ms=5),
        ok(answers),
    ], settings_obj=settings(provider="openai:gpt-6-luna,opencode_go:jev-1.16"))
    decision = h.gate.ask(_brief())
    assert decision.route == "opencode_go"
    assert decision.attempts[0]["outcome"] == "malformed_response"
    assert "does not match" in decision.attempts[0]["detail"]


# -- template substitution is one pass -------------------------------------------------------

def test_rule_explain_expands_placeholders_once():
    reading = Reading(values={"team": "a{other}", "other": "B"}, raw={}, spreads={}, confidences={})
    rule = Rule("r", is_set("team"), "V", "{detail} / {team} / {other}")
    assert rule.explain("d {team}", reading) == "d {team} / a{other} / B"


# -- fail-closed registration and transport edges ---------------------------------------------

def test_gate_trips_breaker_on_oversized_response(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_module, "MAX_RESPONSE_BYTES", 40)
    big = Response(status=200, headers={}, body=b"x" * 41, elapsed_ms=5)
    valid = Response(status=200, headers={}, body=b'{"answers":{"q":{"noul":0.4}}}', elapsed_ms=5)
    h = build_gate(tmp_path, [big, valid],
                   settings_obj=settings(provider="opencode_go,typesafe"), breaker_failures=1)
    decision = h.gate.ask(Brief.build("x", {"q": Question.truth("?")}))
    assert decision.route == "typesafe"
    assert h.gate.breaker.snapshot()["opencode_go"]["open"] is True


def test_transport_closes_http_error_and_bounds_its_body():
    closed = {"n": 0}
    body = b"e" * 10_000

    class TrackedError(urllib.error.HTTPError):
        def close(self):
            closed["n"] += 1
            super().close()

    class Opener:
        def open(self, request, timeout=None):
            raise TrackedError("https://example.com", 500, "err", {}, io.BytesIO(body))

    from verdict.transport import HttpTransport
    transport = HttpTransport(opener=Opener(), retries=0)
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 500 and len(response.body) == 300
    assert closed["n"] == 1


def test_manifest_lists_the_openai_provider():
    import yaml
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    manifest = yaml.safe_load((root / "plugin.yaml").read_text(encoding="utf-8"))
    assert "openai" in manifest["config_schema"]["provider"]["description"]
