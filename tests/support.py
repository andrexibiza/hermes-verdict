"""Shared test helpers: fake transport, settings, ctx and a gate harness."""
from __future__ import annotations

import json
from dataclasses import dataclass

from verdict.breaker import Breaker
from verdict.cache import DecisionCache
from verdict.gate import Gate
from verdict.journal import Journal
from verdict.purse import Purse
from verdict.settings import Settings
from verdict.transport import Response


def ok(answers, model="jev-1.16", input_tokens=100, output_tokens=0, elapsed_ms=12):
    body = {"answers": answers, "model": model,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}}
    return Response(status=200, headers={}, body=json.dumps(body).encode(), elapsed_ms=elapsed_ms)


def http_error(status, text="nope"):
    return Response(status=status, headers={}, body=text.encode(), elapsed_ms=3)


class FakeTransport:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, payload, headers):
        self.calls.append({"url": url, "payload": payload, "headers": headers})
        if not self.responses:
            raise AssertionError("unexpected request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def settings(**overrides):
    base = {"provider": "opencode_go", "cache_ttl_s": 0, "retries": 0}
    base.update(overrides)
    return Settings.from_mapping(base)


@dataclass
class Harness:
    gate: Gate
    transport: FakeTransport
    clock: dict


def build_gate(tmp_path, responses=(), settings_obj=None, breaker_failures=3,
               cooldown_s=60.0, start=1_700_000_000.0, redact=None, secret="test-key",
               improver=None):
    clock = {"t": start}
    transport = FakeTransport(responses)
    if callable(secret):
        get_secret = secret
    else:
        get_secret = lambda name: secret or ""
    gate = Gate(
        settings_obj or settings(),
        transport=transport,
        purse=Purse(tmp_path / "purse.sqlite"),
        cache=DecisionCache(tmp_path / "cache.sqlite"),
        journal=Journal(tmp_path / "journal.jsonl"),
        breaker=Breaker(tmp_path / "breaker.json", failures=breaker_failures,
                        cooldown_s=cooldown_s, now=lambda: clock["t"]),
        get_secret=get_secret,
        redact=redact,
        version="0.8.6",
        now=lambda: clock["t"],
        improver=improver,
    )
    return Harness(gate=gate, transport=transport, clock=clock)


class FakeState:
    def __init__(self, initial=None):
        self.data = dict(initial or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class FakeCtx:
    def __init__(self, config=None, state=None):
        self.config = dict(config or {})
        self.state = state if state is not None else FakeState()
        self.calls = []

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def redact_text(self, text, *, force=False):
        return text.replace("sk-secret", "«redacted»")

    def __getattr__(self, name):
        if name.startswith("register_"):
            return lambda *a, **k: self.calls.append((name, a, k))
        raise AttributeError(name)


class FakeGate:
    """Records run/ask calls and returns a prepared Decision (or raises)."""

    def __init__(self, decision=None, exc=None):
        from verdict.gate import Decision
        self.decision = decision or Decision(recipe="manual", reading=None, outcome=None,
                                             route="opencode_go", model="jev-1.16", usd=0.0001,
                                             latency_ms=10, cached=False, decision_id="d-test")
        self.exc = exc
        self.calls = []

    def run(self, recipe, state, **kwargs):
        self.calls.append(("run", recipe, state, kwargs))
        if self.exc:
            raise self.exc
        return self.decision

    def ask(self, brief, **kwargs):
        self.calls.append(("ask", brief, kwargs))
        if self.exc:
            raise self.exc
        return self.decision
