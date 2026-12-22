"""register(ctx): wire the tool, commands, provider, middleware and hooks."""
from __future__ import annotations

import logging
from pathlib import Path

from .settings import Settings

logger = logging.getLogger(__name__)
PLUGIN_ID = "verdict"
_SKILL = Path(__file__).resolve().parent.parent / "skills" / "verdict" / "SKILL.md"


def _register_provider(ctx) -> None:
    # Registration failure is not advisory: a missing approval provider would silently
    # leave smart approvals unrouted. Let the plugin load fail visibly instead.
    from providers import list_providers, register_provider
    from .integrations import approval_outcomes
    from .integrations.approval_provider import make_profile
    list_providers()  # force provider discovery so the runtime registration mirrors into auth

    def on_escalate(command: str, decision_id: str) -> None:
        chars = Settings.from_ctx(ctx).approval_command_chars
        approval_outcomes.remember(ctx, command, decision_id, command_chars=chars)

    register_provider(make_profile(ctx, on_escalate=on_escalate))
    logger.info("verdict: approval provider registered")


def _register_tool(ctx) -> None:
    from . import tool
    from .runtime import build_gate
    ctx.register_tool(name="decide", toolset="decide", schema=tool.SCHEMA,
                      handler=tool.make_handler(ctx, gate_factory=lambda: build_gate(ctx)),
                      check_fn=tool.make_check(ctx),
                      description="Ask a decision model typed questions", emoji="⚖️")


def _register_commands(ctx) -> None:
    from . import commands
    ctx.register_cli_command("verdict", "Decision models: status, probe, try, explain, stats",
                             commands.setup_cli, commands.make_cli(ctx))
    ctx.register_command("verdict", lambda raw="", **kw: commands.slash(ctx, raw),
                         description="Decision-model status, probe, stats or explain",
                         args_hint="[status|probe <text>|log|stats|explain <id>]")
    if _SKILL.exists():
        ctx.register_skill("verdict", _SKILL)


def _register_integrations(ctx) -> None:
    from .integrations import (approval_outcomes, effort, inbound_triage, memory_gate, post_tool,
                               reply_grounding, skill_router, tool_gate, verify_gate)
    ctx.register_middleware("llm_request", effort.make_middleware(ctx))
    ctx.register_hook("pre_tool_call", tool_gate.make_hook(ctx))
    ctx.register_hook("pre_tool_call", memory_gate.make_hook(ctx))
    ctx.register_hook("pre_llm_call", skill_router.make_hook(ctx))
    ctx.register_hook("transform_tool_result", post_tool.make_hook(ctx))
    ctx.register_hook("transform_tool_result", reply_grounding.make_tool_hook(ctx))
    ctx.register_hook("transform_llm_output", reply_grounding.make_hook(ctx))
    ctx.register_hook("post_approval_response", approval_outcomes.make_hook(ctx))
    ctx.register_hook("pre_verify", verify_gate.make_hook(ctx))
    ctx.register_hook("pre_gateway_dispatch", inbound_triage.make_hook(ctx))


def register(ctx) -> None:
    _register_provider(ctx)
    _register_tool(ctx)
    _register_commands(ctx)
    _register_integrations(ctx)
