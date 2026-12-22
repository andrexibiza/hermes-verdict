"""transform_llm_output hook: check a reply's stated results against this turn's tool output.

Tool results are buffered per turn as they return (a ``transform_tool_result`` observer that
never rewrites anything). When the final reply is about to be published, the ``grounding``
recipe judges whether it states results - outputs, counts, paths, contents - that appear
nowhere in those tool results. A reply in a turn with no tool calls has nothing to ground
against and is not checked.

Modes: ``off`` does nothing, ``shadow`` journals and logs a flagged reply, ``mark`` appends a
``[verdict]`` note to a flagged reply and fails closed - when the check cannot run, the reply
is marked unverified rather than passing as checked.
"""
from __future__ import annotations

import logging
import threading
import time

from ..recipes import GROUNDING
from ..runtime import build_gate
from ..settings import Settings
from ..text import window

logger = logging.getLogger(__name__)


def conclude(answers):
    """Run the grounding policy on plain answers (tests, `try`)."""
    from ..schema import Reading
    return GROUNDING.policy.run(Reading(values=dict(answers), raw={}, spreads={}, confidences={}), {}).verdict


class TurnResults:
    """A small in-memory buffer of this process's tool results, keyed by turn."""

    def __init__(self, *, max_turns: int = 50, max_results: int = 20, ttl_s: float = 1800.0,
                 now=time.monotonic):
        self.max_turns = int(max_turns)
        self.max_results = int(max_results)
        self.ttl_s = float(ttl_s)
        self._now = now
        self._lock = threading.Lock()
        self._turns: dict[str, list[dict]] = {}
        self._stamps: dict[str, float] = {}

    def add(self, turn_id: str, tool_name: str, result: str, limit: int = 1500) -> None:
        key = str(turn_id or "")
        if not key:
            return
        with self._lock:
            self._expire()
            bucket = self._turns.setdefault(key, [])
            shown, _ = window(str(result or ""), max(100, limit))
            bucket.append({"tool": str(tool_name or ""), "result": shown})
            if len(bucket) > self.max_results:
                del bucket[:-self.max_results]
            self._stamps[key] = self._now()
            while len(self._turns) > self.max_turns:
                oldest = min(self._turns, key=lambda name: self._stamps.get(name, 0.0))
                self._turns.pop(oldest, None)
                self._stamps.pop(oldest, None)

    def get(self, turn_id: str) -> list[dict]:
        key = str(turn_id or "")
        with self._lock:
            self._expire()
            return list(self._turns.get(key, []))

    def pop(self, turn_id: str) -> list[dict]:
        """Return and clear a turn's results so later replies cannot reuse stale output."""
        key = str(turn_id or "")
        with self._lock:
            self._expire()
            self._stamps.pop(key, None)
            return list(self._turns.pop(key, []))

    def _expire(self) -> None:
        cutoff = self._now() - self.ttl_s
        for key in [name for name, stamp in self._stamps.items() if stamp < cutoff]:
            self._turns.pop(key, None)
            self._stamps.pop(key, None)


_buffer = TurnResults()


def make_tool_hook(ctx, *, buffer=None):
    """A transform_tool_result observer: record the result for the turn, never rewrite it."""
    store = buffer if buffer is not None else _buffer

    def transform_tool_result(tool_name: str = "", result="", turn_id: str = "", session_id: str = "",
                              **kwargs):
        try:
            settings = Settings.from_ctx(ctx)
            if settings.grounding == "off":
                return None
            store.add(turn_id or session_id, tool_name, str(result or ""),
                      limit=settings.grounding_result_chars)
        except Exception as exc:
            logger.debug("verdict grounding: could not buffer a tool result: %s", exc)
        return None
    return transform_tool_result


def make_hook(ctx, *, gate_factory=None, buffer=None):
    store = buffer if buffer is not None else _buffer

    def transform_llm_output(response_text: str = "", session_id: str = "", model: str = "",
                             platform: str = "", turn_id: str = "", **kwargs):
        settings = None
        try:
            settings = Settings.from_ctx(ctx)
            if settings.grounding == "off" or not str(response_text or "").strip():
                return None
            results = store.pop(turn_id or session_id)
            if not results:
                return None  # no tool results this turn: nothing to ground the reply against
            gate = gate_factory() if gate_factory else build_gate(ctx)
            decision = gate.run("grounding", {
                "response": window(str(response_text), max(200, settings.grounding_chars))[0],
                "tool_results": results,
            }, tag="grounding")
            outcome = decision.outcome
            verdict = outcome.verdict if outcome is not None else ""
            because = outcome.because if outcome is not None else ""
            if verdict != "FLAG":
                return None
            if settings.grounding == "shadow":
                logger.warning("verdict grounding (shadow): reply states unbacked results (%s)", because)
                return None
            return f"{response_text}\n\n> [verdict] This reply {because}. Verify them before relying on them."
        except Exception as exc:
            if settings is not None and settings.grounding in ("off", "shadow"):
                logger.debug("verdict grounding: skipped (%s)", exc)
                return None
            logger.warning("verdict grounding: failing closed (%s: %s)", type(exc).__name__, exc)
            return (f"{response_text}\n\n> [verdict] The grounding check could not run "
                    f"({type(exc).__name__}); results stated in this reply are unverified.")
    return transform_llm_output
