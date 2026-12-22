"""post_approval_response observer: turn the human's answer into a journal outcome.

When the approval reviewer escalates a command, Hermes asks the person. Their answer grades
the decision that escalated it: a denial upholds it (the concern was real), an approval
overturns it (the reviewer was over-cautious), and an unanswered prompt grades nothing.

The decision is found through a non-reversible key of the redacted command, which the
approval provider records when it escalates. The hook is an observer: it returns None and
never touches the approval flow, and a failing journal is logged, never raised.
"""
from __future__ import annotations

import hashlib
import logging

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)

PENDING_KEY = "approval_pending"
PENDING_MAX = 100
APPROVE_CHOICES = frozenset({"once", "session", "always", "approve", "approved", "yes", "allow"})
DENY_CHOICES = frozenset({"deny", "denied", "no", "block", "reject", "reject_once"})


def command_key(command: str, command_chars: int = 64000) -> str:
    """A stable key for a (redacted) command, cut at the same limit the reviewer saw."""
    text = str(command or "")[: max(1, int(command_chars))]
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _pending(ctx) -> dict:
    try:
        value = ctx.state.get(PENDING_KEY) if ctx.state is not None else None
    except Exception:
        return {}
    return dict(value) if isinstance(value, dict) else {}


def _store(ctx, pending: dict) -> None:
    try:
        if ctx.state is not None:
            ctx.state.set(PENDING_KEY, pending)
    except Exception as exc:
        logger.debug("verdict approval outcomes: could not store pending map: %s", exc)


def remember(ctx, command: str, decision_id: str, *, command_chars: int = 64000) -> None:
    """Record that *decision_id* escalated *command*, so a later human answer can find it."""
    pending = _pending(ctx)
    pending[command_key(command, command_chars)] = str(decision_id)
    # Oldest entries go first; the map stays small even in a long-running gateway.
    while len(pending) > PENDING_MAX:
        pending.pop(next(iter(pending)))
    _store(ctx, pending)


def outcome_for_choice(choice: str) -> str | None:
    """Upheld when the person denied (the escalation was warranted), overturned when they
    approved. Anything else — timeout, cancellation, an auxiliary model's own answer — is
    not a human judgment and grades nothing."""
    value = str(choice or "").strip().lower()
    if value.startswith("smart_"):
        return None  # an auxiliary model's own approve/deny is not a human outcome
    if value in DENY_CHOICES:
        return "upheld"
    if value in APPROVE_CHOICES:
        return "overturned"
    return None


def make_hook(ctx, *, gate_factory=None):
    def post_approval_response(command: str = "", choice: str = "", decided_by: str = "", **kwargs):
        try:
            if not Settings.from_ctx(ctx).approval_outcomes:
                return None
            if str(decided_by or "").strip() == "aux_llm":
                return None  # a model's own approve/deny is not a human outcome
            outcome = outcome_for_choice(choice)
            key = command_key(command, Settings.from_ctx(ctx).approval_command_chars)
            pending = _pending(ctx)
            decision_id = pending.pop(key, None)
            if decision_id is None or outcome is None:
                if decision_id is not None:
                    _store(ctx, pending)  # unanswered: drop the stale entry, grade nothing
                return None
            _store(ctx, pending)
            gate = gate_factory() if gate_factory else build_gate(ctx)
            if gate.journal.mark(decision_id, outcome, choice=str(choice)):
                logger.info("verdict approval outcome: %s %s (human choice %r)",
                            decision_id, outcome, choice)
        except Exception as exc:
            # The approval flow is safety-critical; this observer is not.
            logger.warning("verdict approval outcomes: could not record the human choice (%s: %s)",
                           type(exc).__name__, exc)
        return None
    return post_approval_response
