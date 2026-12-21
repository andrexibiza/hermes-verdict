import sys
import types

import pytest

from verdict.gate import Decision
from verdict.integrations import approval_provider as provider
from verdict.integrations import approval_prompt as ap
from verdict.policy import Outcome
from verdict.schema import Brief, Question, Reading
from support import FakeCtx, FakeGate


def messages(command, policy=""):
    system = "You are an approval reviewer."
    if policy:
        system += "\n\n" + ap.POLICY_MARKER + policy
    user = f"Run this.\nflagged as: diagnostic\n\n<command>\n{command}\n</command>"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def approval_decision(verdict="APPROVE", model="jev-1.16", tokens_in=42):
    brief = Brief.build({"command": "ls"}, {"harm": Question.rank("?", ["a", "b"])})
    reading = Reading.from_wire(brief, {"harm": {"score": 0.0}})
    return Decision(recipe="approval", reading=reading,
                    outcome=Outcome(verdict, "default", "no rule matched", ()),
                    route="opencode_go", model=model, usd=0.000001, latency_ms=5, cached=False,
                    decision_id="d-x", tokens_in=tokens_in, tokens_out=0)


def client(gate, **kwargs):
    return provider.VerdictApprovalClient(gate_factory=lambda: gate, redact=lambda text: text, **kwargs)


def test_create_returns_a_completion_with_the_verdict():
    gate = FakeGate(approval_decision("DENY"))
    result = client(gate).chat.completions.create(model="", messages=messages("rm -rf /"))
    assert result.choices[0].message.content == "DENY"
    assert result.model == "jev-1.16"
    assert result.usage.prompt_tokens == 42
    kind, recipe, state, kwargs = gate.calls[0]
    assert kind == "run" and recipe == "approval"
    assert state["command"] == "rm -rf /" and "operator_policy" not in state
    assert kwargs["context"] == {"truncated": False} and kwargs["tag"] == "approval"
    assert "model" not in kwargs


def test_policy_is_forwarded_in_state():
    gate = FakeGate(approval_decision())
    client(gate).chat.completions.create(model="", messages=messages("ls", "ls is allowed"))
    assert gate.calls[0][2]["operator_policy"] == "ls is allowed"


def test_model_name_is_forwarded_unless_placeholder():
    for given, expected in (("jev-1.14", "jev-1.14"), ("auto", None), ("verdict", None),
                            ("verdict-approval", None), ("", None)):
        gate = FakeGate(approval_decision())
        client(gate).chat.completions.create(model=given, messages=messages("ls"))
        kwargs = gate.calls[0][3]
        assert kwargs.get("model") == expected, given


def test_truncation_is_reported_to_the_policy():
    gate = FakeGate(approval_decision("ESCALATE"))
    client(gate, command_chars=4).chat.completions.create(model="", messages=messages("rm -rf /"))
    state = gate.calls[0][2]
    assert state["command"] == "rm -" and gate.calls[0][3]["context"]["truncated"] is True


def test_streaming_and_foreign_prompts_are_refused():
    c = client(FakeGate(approval_decision()))
    with pytest.raises(RuntimeError):
        c.chat.completions.create(stream=True, messages=messages("ls"))
    with pytest.raises(RuntimeError):
        c.chat.completions.create(messages=[{"role": "user", "content": "write a poem"}])
    c.close()
    assert c.is_closed is True


def test_make_profile_registers_with_hermes(monkeypatch):
    captured = {}

    class ProviderProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            captured.update(kwargs)

    module = types.ModuleType("providers")
    module.ProviderProfile = ProviderProfile
    monkeypatch.setitem(sys.modules, "providers", module)

    profile = provider.make_profile(FakeCtx(), gate_factory=lambda: FakeGate(approval_decision()))
    assert profile.name == "verdict"
    assert profile.supports_health_check is False
    assert profile.fetch_models() == list(provider.MODELS)
    assert profile.resolve_api_key_secret() == provider.PLACEHOLDER
    inner = profile.create_client()
    assert hasattr(inner.chat.completions, "create")
    assert captured["env_vars"] == ("VERDICT_DISPATCH_PLACEHOLDER",)
