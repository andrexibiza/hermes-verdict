import sys
import types

import pytest

from verdict import plugin
from support import FakeCtx


@pytest.fixture(autouse=True)
def fake_providers(monkeypatch):
    module = types.ModuleType("providers")

    class ProviderProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    module.ProviderProfile = ProviderProfile
    module.registered = []
    module.list_providers = lambda: []
    module.register_provider = lambda profile: module.registered.append(profile)
    monkeypatch.setitem(sys.modules, "providers", module)
    return module


def test_register_wires_every_surface(fake_providers):
    ctx = FakeCtx()
    plugin.register(ctx)
    names = [call[0] for call in ctx.calls]
    assert names.count("register_tool") == 1
    assert names.count("register_cli_command") == 1
    assert names.count("register_command") == 1
    assert names.count("register_middleware") == 1
    assert names.count("register_hook") == 9
    assert names.count("register_skill") == 1
    assert len(fake_providers.registered) == 1

    tool_call = next(call for call in ctx.calls if call[0] == "register_tool")
    assert tool_call[2]["name"] == "decide"
    assert tool_call[2]["toolset"] == "decide"
    assert callable(tool_call[2]["handler"]) and callable(tool_call[2]["check_fn"])

    hooks = [call[1][0] for call in ctx.calls if call[0] == "register_hook"]
    # Counts per hook name, not a set: a second callback on a hook must not pass silently.
    assert hooks.count("pre_tool_call") == 2
    assert hooks.count("transform_tool_result") == 2
    assert sorted(hooks) == sorted([
        "pre_tool_call", "pre_tool_call", "pre_llm_call", "transform_tool_result",
        "transform_tool_result", "transform_llm_output", "post_approval_response",
        "pre_verify", "pre_gateway_dispatch"])
    middleware = next(call for call in ctx.calls if call[0] == "register_middleware")
    assert middleware[1][0] == "llm_request"
    cli = next(call for call in ctx.calls if call[0] == "register_cli_command")
    assert cli[1][0] == "verdict"
    skill = next(call for call in ctx.calls if call[0] == "register_skill")
    assert skill[1][0] == "verdict"


def test_register_propagates_a_provider_registration_failure(monkeypatch):
    module = types.ModuleType("providers")

    class ProviderProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    module.ProviderProfile = ProviderProfile
    module.list_providers = lambda: []

    def broken(_profile):
        raise RuntimeError("provider registry down")

    module.register_provider = broken
    monkeypatch.setitem(sys.modules, "providers", module)
    with pytest.raises(RuntimeError, match="provider registry down"):
        plugin.register(FakeCtx())
