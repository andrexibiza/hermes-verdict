from verdict import plugin
from support import FakeCtx


def test_register_wires_every_surface():
    ctx = FakeCtx()
    plugin.register(ctx)
    names = [call[0] for call in ctx.calls]
    assert names.count("register_tool") == 1
    assert names.count("register_cli_command") == 1
    assert names.count("register_command") == 1
    assert names.count("register_middleware") == 1
    assert names.count("register_hook") == 9
    assert names.count("register_skill") == 1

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


def test_register_survives_a_missing_hermes_provider_module():
    ctx = FakeCtx()
    plugin.register(ctx)  # provider registration fails quietly; everything else is wired
    assert any(call[0] == "register_tool" for call in ctx.calls)
