"""A Hermes provider profile that answers smart-approval prompts with a verdict."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable
import logging

from ..runtime import build_gate
from ..settings import Settings
from . import approval_prompt

PROVIDER_NAME = "verdict"
MODELS = ("jev-1.16", "jev-1.14", "gemini-decision-2", "gemini-decision-1")
PLACEHOLDER = ("verdict-dispatch-placeholder", "verdict-dispatch")


def _completion(text: str, model: str, in_tok: int = 0, out_tok: int = 0):
    message = SimpleNamespace(role="assistant", content=text, tool_calls=None, reasoning=None,
                              reasoning_content=None, reasoning_details=None)
    return SimpleNamespace(
        id=PROVIDER_NAME, model=model, object="chat.completion",
        choices=[SimpleNamespace(index=0, message=message, finish_reason="stop",
                                 delta=None, logprobs=None)],
        usage=SimpleNamespace(prompt_tokens=in_tok, completion_tokens=out_tok,
                              total_tokens=in_tok + out_tok,
                              prompt_tokens_details=SimpleNamespace(cached_tokens=0)))


class VerdictApprovalClient:
    """chat.completions.create over Hermes's smart-approval prompt; no other task is served."""

    HERMES_SKIP_TRANSPORT_WRAP = True
    HERMES_SKIP_ASYNC_WRAP = True

    def __init__(self, *, gate_factory: Callable, redact: Callable[[str], str],
                 command_chars: int = 64000, on_escalate: Callable[[str, str], None] | None = None,
                 **_kwargs: Any):
        self._gate_factory = gate_factory
        self._redact = redact
        self._command_chars = int(command_chars or 64000)
        self._on_escalate = on_escalate
        self.api_key = PLACEHOLDER[0]
        self.base_url = ""
        self.is_closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def close(self) -> None:
        self.is_closed = True

    def _create(self, *, model: str = "", messages=None, stream: bool = False, **_kwargs: Any):
        if stream:
            raise RuntimeError("verdict: decision models return typed answers, not token streams")
        request = approval_prompt.extract_request(messages or [])
        if request is None:
            raise RuntimeError("verdict: this provider only serves Hermes's smart-approval prompt")
        command, description, policy = request
        state, truncated = approval_prompt.build_state(
            command, description, policy, redact=self._redact, command_chars=self._command_chars)
        model_id = (model or "").strip()
        if not model_id or model_id in ("auto", PROVIDER_NAME, "verdict-approval"):
            model_id = None
        extra = {"model": model_id} if model_id else {}
        decision = self._gate_factory().run("approval", state, tag="approval",
                                            context={"truncated": truncated}, **extra)
        outcome = decision.outcome
        verdict = outcome.verdict if outcome is not None else "ESCALATE"
        if verdict == "ESCALATE" and self._on_escalate is not None and decision.decision_id:
            # A person will now answer; remember the decision so their answer can grade it.
            try:
                self._on_escalate(state["command"], decision.decision_id)
            except Exception as exc:  # never let bookkeeping break an approval
                logging.getLogger(__name__).debug("verdict approval outcomes: %s", exc)
        return _completion(verdict, str(decision.model or model_id or ""),
                           int(decision.tokens_in), int(decision.tokens_out))


def make_profile(ctx, *, transport=None, gate_factory: Callable | None = None, command_chars=None,
                 on_escalate: Callable[[str, str], None] | None = None):
    """Build a ProviderProfile for auxiliary.approval (imports Hermes providers lazily)."""
    from providers import ProviderProfile

    def factory():
        if gate_factory is not None:
            return gate_factory()
        return build_gate(ctx, transport=transport)

    def redact(text: str) -> str:
        # No fallback to the original text: a redactor that fails must fail the approval
        # (Hermes then escalates), never hand an unredacted command to the reviewer.
        return ctx.redact_text(text, force=True)

    class VerdictProfile(ProviderProfile):
        def create_client(self, **client_kwargs: Any) -> Any:
            chars = command_chars
            if chars is None:
                try:
                    chars = Settings.from_ctx(ctx).approval_command_chars
                except Exception:
                    chars = 64000
            return VerdictApprovalClient(gate_factory=factory, redact=redact,
                                         command_chars=chars, on_escalate=on_escalate, **client_kwargs)

        def resolve_api_key_secret(self):
            return PLACEHOLDER

        def fetch_models(self, *, api_key=None, base_url=None, timeout=8.0, **_kwargs: Any) -> list[str] | None:
            return [str(model) for model in MODELS]

    return VerdictProfile(
        name=PROVIDER_NAME, aliases=(), display_name="Verdict decision models (smart approvals)",
        description="Decision model - for auxiliary.approval, not chat",
        env_vars=("VERDICT_DISPATCH_PLACEHOLDER",), base_url="",
        auth_type="api_key", supports_health_check=False, supports_model_listing=True,
        supports_vision=False, fallback_models=MODELS)
