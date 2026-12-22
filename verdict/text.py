"""Head-and-tail windows for text a decision model must judge.

A plain prefix loses whatever sits at the end of a long output — a traceback under a long
log, a test summary under a long reply, the final line of a tool result. `window` keeps the
beginning and the end, marks the cut in the text so the model knows the middle is missing,
and reports whether anything was cut so the caller can record it.
"""
from __future__ import annotations

MARKER = "[… {n} characters omitted …]"
MIN_LIMIT = 200


def window(text: str, limit: int, *, tail_share: float = 0.5) -> tuple[str, bool]:
    """(text, truncated): *text* when it fits, else its head and tail with the cut marked."""
    text = str(text or "")
    limit = max(MIN_LIMIT, int(limit))
    if len(text) <= limit:
        return text, False
    marker = MARKER.format(n=len(text))
    budget = limit - len(marker) - 2
    tail = max(1, int(budget * tail_share))
    head = max(1, budget - tail)
    marker = MARKER.format(n=len(text) - head - tail)
    return f"{text[:head]}\n{marker}\n{text[-tail:]}", True
