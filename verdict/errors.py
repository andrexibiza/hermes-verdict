"""Exception hierarchy for verdict. Every failure maps to a stable `kind` string."""
from __future__ import annotations


class VerdictError(RuntimeError):
    """Base class. `kind` is what the decide tool and CLI report to callers."""

    kind = "error"

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


class SpecError(VerdictError):
    """The caller's question set or state is not a valid brief."""

    kind = "invalid_request"


class ReadingError(VerdictError):
    """The provider answered, but the answers do not satisfy the brief."""

    kind = "malformed"


class UnsupportedBrief(VerdictError):
    """A valid brief that cannot be sent (too large, unsupported kind, limits)."""

    kind = "unsupported"


class TransportError(VerdictError):
    """Network-level failure talking to an endpoint."""

    kind = "provider_error"

    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None):
        super().__init__(message, status=status)
        self.retryable = retryable


class RouteError(VerdictError):
    """No route could answer the brief."""

    kind = "provider_error"

    def __init__(self, message: str, *, attempts: tuple = (), status: int | None = None):
        super().__init__(message, status=status)
        self.attempts = attempts


class BudgetError(VerdictError):
    """A spend cap would be exceeded."""

    kind = "budget_exceeded"
