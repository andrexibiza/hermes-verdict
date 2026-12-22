"""pre_tool_call hook: gate writes to Hermes's built-in memory with the `memory_gate` recipe.

Opt-in (``memory_gate: shadow|block``). Every action is reviewed except a removal or a read —
a single ``remove``/``view`` or a batch whose operations all remove — because the gate guards
what enters memory, not what leaves it or is looked up. Anything else, including an action name
this plugin does not know, is a write and goes through the recipe; when no recognizable text
field is present the arguments themselves become the proposal.
``shadow`` only logs; ``block`` fails closed: only a ``STORE`` verdict lets the write through,
and every other verdict or any error blocks it with an explanation.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)
# Removals and reads are never gated; everything else — including an action name this plugin
# does not know — is treated as a write and reviewed.
_SKIP_ACTIONS = {"remove", "delete", "purge", "view", "read", "get", "list", "search", "show"}


def _memory_path(target: str) -> Path:
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except Exception:
        home = Path.home() / ".hermes"
    return home / "memories" / ("USER.md" if target == "user" else "MEMORY.md")


def _proposal(args: dict) -> str:
    operations = args.get("operations")
    if isinstance(operations, list):
        parts = []
        for op in operations:
            if isinstance(op, dict):
                text = op.get("content") or op.get("new_text") or op.get("old_text") or ""
                if text:
                    parts.append(str(text))
            elif op:
                parts.append(str(op))
        return "\n".join(parts)
    for key in ("content", "new_text", "old_text"):
        if args.get(key):
            return str(args[key])
    # An action or payload shape this plugin does not know is still a write: judge the
    # arguments as they are rather than waving the call through unreviewed.
    return json.dumps(args, ensure_ascii=False, default=str, sort_keys=True)


def _is_removal(args: dict) -> bool:
    operations = args.get("operations")
    if isinstance(operations, list) and operations:
        return all(isinstance(op, dict) and str(op.get("action") or "").lower() in _SKIP_ACTIONS
                   for op in operations)
    return str(args.get("action") or "").lower() in _SKIP_ACTIONS


def make_hook(ctx, *, gate_factory=None, memory_path=None):
    def pre_tool_call(tool_name: str = "", args=None, **kwargs):
        settings = None
        try:
            if tool_name != "memory":
                return None
            settings = Settings.from_ctx(ctx)
            mode = settings.memory_gate
            if mode == "off":
                return None
            args = args if isinstance(args, dict) else {}
            action = str(args.get("action") or "").lower()
            if _is_removal(args):
                return None  # removals and reads are never gated
            proposal = _proposal(args).strip()
            if not proposal:
                return None
            target = str(args.get("target") or "memory")
            limit = max(200, int(settings.memory_gate_chars))
            path = Path(memory_path(target)) if callable(memory_path) else _memory_path(target)
            try:
                existing = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                existing = ""
            # The model judges the whole proposal against the whole existing memory or not at
            # all: a STORE verdict on a cut-down text says nothing about the part it never saw.
            unread = []
            if len(proposal) > limit:
                unread.append(f"the proposal is {len(proposal)} characters, more than the {limit} the gate reviews")
            if len(existing) > limit:
                unread.append(f"the existing memory is {len(existing)} characters, more than the {limit} the gate reviews")
            if unread:
                reason = "; ".join(unread)
                if mode == "shadow":
                    logger.info("verdict memory gate (shadow): could not review this write fully — %s", reason)
                    return None
                return {"action": "block",
                        "message": f"verdict memory gate: could not review this write fully — {reason}. "
                                   "Store a shorter note, raise memory_gate_chars, or ask the user."}
            gate = gate_factory() if gate_factory else build_gate(ctx)
            state = {"action": action or "add", "target": target,
                     "proposal": proposal, "existing": existing}
            decision = gate.run("memory_gate", state, tag="memory_gate")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            because = outcome.because if outcome is not None else ""
            if verdict == "STORE":
                return None
            if mode == "shadow":
                logger.info("verdict memory gate (shadow): %s — %s",
                            verdict or "no verdict", because or "no usable verdict")
                return None
            return {"action": "block",
                    "message": f"verdict memory gate: {verdict or 'NO_VERDICT'} — "
                               f"{because or 'no usable verdict'}. Reconcile or leave this "
                               "out of memory."}
        except Exception as exc:
            logger.warning("verdict memory gate: failing closed (%s: %s)",
                           type(exc).__name__, exc)
            if settings is not None and settings.memory_gate != "block":
                return None
            return {"action": "block",
                    "message": f"verdict memory gate: could not review this write "
                               f"({type(exc).__name__}: {exc}). Ask the user before storing it."}
    return pre_tool_call
