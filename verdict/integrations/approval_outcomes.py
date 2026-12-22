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
from typing import Callable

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


def strip_shell_comments(command: str) -> str:
    """Hermes's own comment stripper when importable, else a plain unquoted-`#` fallback.

    Hermes strips shell comments before the smart-approval reviewer sees a command but keeps
    them in the prompt it shows the person, so both sides must agree on one stripped form
    before hashing or a commented command's answer never finds its decision.
    """
    try:
        from approval.smart import _strip_shell_comments  # type: ignore
        return str(_strip_shell_comments(command))
    except Exception:
        pass
    out, quote, i = [], "", 0
    while i < len(command):
        char = command[i]
        if quote:
            out.append(char)
            if char == quote and command[i - 1] != "\\":
                quote = ""
        elif char in "\"'" and (i == 0 or not command[i - 1].isalnum()):
            quote = char
            out.append(char)
        elif char == "#" and (i == 0 or command[i - 1] in " \t;\n"):
            while i < len(command) and command[i] != "\n":
                i += 1
            continue
        else:
            out.append(char)
        i += 1
    return "".join(out)


def candidate_keys(command: str, command_chars: int = 64000) -> set[str]:
    """Every key a later human answer might arrive under for this command."""
    text = str(command or "").strip()
    stripped = strip_shell_comments(text).strip()
    forms = {text, stripped} if stripped != text else {text}
    return {command_key(form, command_chars) for form in forms}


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


def remember(ctx, command: str, decision_id: str, *, command_chars: int = 64000,
             redact: Callable[[str], str] | None = None) -> None:
    """Record that *decision_id* escalated *command*, so a later human answer can find it.

    *command* is the redacted, comment-stripped text the reviewer saw. It is stored under
    every form the person's prompt may carry — with or without comments, before or after
    redaction — so the answer finds the decision however Hermes rendered it.
    """
    pending = _pending(ctx)
    keys = candidate_keys(command, command_chars)
    if redact is not None:
        try:
            keys |= candidate_keys(redact(command), command_chars)
        except Exception as exc:
            logging.getLogger(__name__).debug("verdict approval outcomes: redaction skipped: %s", exc)
    for key in keys:
        pending[key] = str(decision_id)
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
            chars = Settings.from_ctx(ctx).approval_command_chars
            # The person's prompt carries the command as Hermes displayed it: comments kept,
            # secrets redacted for display. Try every form of it against the remembered keys.
            keys = candidate_keys(command, chars)
            try:
                keys |= candidate_keys(ctx.redact_text(str(command or ""), force=True), chars)
            except Exception as exc:
                logger.debug("verdict approval outcomes: could not redact the prompt command (%s)", exc)
            pending = _pending(ctx)
            decision_id = None
            for key in keys:
                if key in pending:
                    decision_id = pending.pop(key)
                    break
            if decision_id is None or outcome is None:
                if decision_id is not None:
                    _store(ctx, pending)  # unanswered: drop the stale entry, grade nothing
                return None
            _store(ctx, pending)
            gate = gate_factory() if gate_factory else build_gate(ctx)
            if gate.journal.mark(decision_id, outcome, choice=str(choice)):
                logger.info("verdict approval outcome: %s %s (human choice %r)",
                            decision_id, outcome, choice)
                improve = getattr(gate, "maybe_self_improve", None)
                if callable(improve):
                    improve(trigger="approval-outcome")
        except Exception as exc:
            # The approval flow is safety-critical; this observer is not.
            logger.warning("verdict approval outcomes: could not record the human choice (%s: %s)",
                           type(exc).__name__, exc)
        return None
    return post_approval_response
