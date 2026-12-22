"""pre_gateway_dispatch hook: decide whether an inbound message is worth a turn at all.

Every message a gateway receives costs a model turn. The ``inbound_triage`` recipe judges
the message text with a few facts about its origin (chat type, whether it replies to the
assistant, whether the sender is a bot): ``SKIP`` drops it, anything else is dispatched
normally.

Modes: ``off`` does nothing, ``shadow`` only logs, ``enforce`` returns the skip directive.
The guarded action here is the drop: a message the gate cannot judge is dispatched, never
silently discarded, and the failure is logged at WARNING. The callback runs inline on the
gateway's event loop, so its transport is bounded tightly: per-attempt
``inbound_triage_timeout_s`` (never above ``timeout_s``) and
``inbound_triage_retries`` (default 0). Keep the provider chain short for gateway use.
"""
from __future__ import annotations

import dataclasses
import logging

from ..recipes import INBOUND_TRIAGE
from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)


def conclude(answers, chat_type):
    """Run the triage policy on plain answers (tests, `try`)."""
    from ..schema import Reading
    return INBOUND_TRIAGE.policy.run(Reading(values=dict(answers), raw={}, spreads={}, confidences={}),
                                     {"chat_type": chat_type}).verdict


def _state(event, limit: int) -> tuple[dict, str]:
    source = getattr(event, "source", None)
    chat_type = str(getattr(source, "chat_type", "") or "dm")
    text = str(getattr(event, "text", "") or "")
    state = {
        "message": text[:limit],
        "chat_type": chat_type,
        "reply_to_assistant": bool(getattr(event, "reply_to_is_own_message", False)),
        "has_media": bool(getattr(event, "media_urls", None)),
        "sender_is_bot": bool(getattr(source, "is_bot", False)),
    }
    return state, chat_type


def make_hook(ctx, *, gate_factory=None):
    def pre_gateway_dispatch(event=None, gateway=None, session_store=None, **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if settings.inbound_triage == "off" or event is None:
                return None
            if bool(getattr(event, "internal", False)):
                return None  # internal events are not people talking to the assistant
            text = str(getattr(event, "text", "") or "").strip()
            if not text:
                return None
            if gate_factory:
                gate = gate_factory()
            else:
                triage_settings = dataclasses.replace(
                    settings,
                    timeout_s=min(settings.timeout_s, settings.inbound_triage_timeout_s),
                    retries=settings.inbound_triage_retries,
                )
                gate = build_gate(ctx, settings_override=triage_settings)
            state, chat_type = _state(event, max(200, settings.inbound_triage_chars))
            decision = gate.run("inbound_triage", state, context={"chat_type": chat_type},
                                tag="inbound_triage")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            because = outcome.because if outcome is not None else ""
            if verdict != "SKIP":
                return None
            if settings.inbound_triage == "shadow":
                logger.info("verdict inbound triage (shadow): would skip (%s)", because)
                return None
            logger.info("verdict inbound triage: skipping inbound message (%s)", because)
            return {"action": "skip", "reason": f"verdict inbound triage: {because}"}
        except Exception as exc:
            # Cannot decide: the message is dispatched. Dropping a person's message is the
            # action this gate guards, and it is never taken on a failure.
            logger.warning("verdict inbound triage: could not judge the message, dispatching (%s: %s)",
                           type(exc).__name__, exc)
            return None
    return pre_gateway_dispatch
