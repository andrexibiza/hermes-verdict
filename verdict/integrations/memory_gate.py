"""pre_tool_call hook: gate writes to Hermes's built-in memory with the `memory_gate` recipe.

Opt-in (``memory_gate: shadow|block``). Only writes are reviewed — additions, replacements and
batches — never removals or reads. ``shadow`` only logs; ``block`` fails closed: only a
``STORE`` verdict lets the write through, and every other verdict or any error blocks it with
an explanation.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..runtime import build_gate
from ..settings import Settings

logger = logging.getLogger(__name__)
_WRITE_ACTIONS = {"add", "replace", "patch", "batch", "set", ""}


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
    return ""


def _is_removal(args: dict) -> bool:
    operations = args.get("operations")
    if isinstance(operations, list) and operations:
        return all(isinstance(op, dict) and str(op.get("action") or "").lower() == "remove"
                   for op in operations)
    return str(args.get("action") or "").lower() == "remove"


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
            if action not in _WRITE_ACTIONS or _is_removal(args):
                return None
            proposal = _proposal(args).strip()
            if not proposal:
                return None
            target = str(args.get("target") or "memory")
            limit = max(200, int(settings.memory_gate_chars))
            path = Path(memory_path(target)) if callable(memory_path) else _memory_path(target)
            try:
                existing = Path(path).read_text(encoding="utf-8", errors="replace")[:limit]
            except OSError:
                existing = ""
            gate = gate_factory() if gate_factory else build_gate(ctx)
            state = {"action": action or "add", "target": target,
                     "proposal": proposal[:limit], "existing": existing}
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
