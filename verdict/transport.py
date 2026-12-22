"""HTTP transport: one POST, bounded retries on transient failures, never follows redirects."""
from __future__ import annotations

import random as _random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping

from .errors import TransportError

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
ERROR_BODY_BYTES = 300
_RETRY_STATUSES = {429, 500, 502, 503, 504}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes
    elapsed_ms: int


class HttpTransport:
    """A small synchronous transport. Injected into the gate so tests never touch the network."""

    def __init__(self, *, timeout: float = 3.0, retries: int = 1, backoff: float = 0.2,
                 max_wait: float = 2.0, max_bytes: int = MAX_RESPONSE_BYTES,
                 opener=None, sleep: Callable[[float], None] = time.sleep,
                 rand: Callable[[], float] = _random.random,
                 monotonic: Callable[[], float] = time.monotonic):
        self.timeout = float(timeout)
        self.retries = max(0, int(retries))
        self.backoff = float(backoff)
        self.max_wait = float(max_wait)
        self.max_bytes = int(max_bytes)
        self._opener = opener or urllib.request.build_opener(_NoRedirect)
        self._sleep = sleep
        self._rand = rand
        self._monotonic = monotonic

    def _delay(self, attempt: int) -> float:
        return min(self.max_wait, self.backoff * (2 ** attempt) * (0.5 + self._rand()))

    def _retry_after(self, headers: Mapping[str, str]) -> float | None:
        raw = headers.get("retry-after") if headers else None
        if raw is None:
            return None
        try:
            return min(self.max_wait, max(0.0, float(raw)))
        except (TypeError, ValueError):
            return None

    def _once(self, url: str, payload: bytes, headers: Mapping[str, str]):
        request = urllib.request.Request(url, data=payload, headers=dict(headers), method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return (response.status,
                        {k.lower(): v for k, v in response.headers.items()},
                        response.read(self.max_bytes + 1))
        except urllib.error.HTTPError as exc:
            try:
                return (exc.code,
                        {k.lower(): v for k, v in (exc.headers or {}).items()},
                        exc.read(min(self.max_bytes, ERROR_BODY_BYTES)))
            finally:
                try:
                    exc.close()
                except Exception:
                    pass

    def post(self, url: str, payload: bytes, headers: Mapping[str, str]) -> Response:
        attempts = 1 + self.retries
        last: TransportError | None = None
        for attempt in range(attempts):
            started = self._monotonic()
            try:
                status, response_headers, body = self._once(url, payload, headers)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = TransportError(f"network error: {type(exc).__name__}", retryable=True)
                if attempt + 1 < attempts:
                    self._sleep(self._delay(attempt))
                    continue
                raise last from None
            elapsed = int((self._monotonic() - started) * 1000)
            if status in _RETRY_STATUSES and attempt + 1 < attempts:
                wait = self._retry_after(response_headers)
                self._sleep(wait if wait is not None else self._delay(attempt))
                continue
            return Response(status=status, headers=response_headers, body=body, elapsed_ms=elapsed)
        raise last or TransportError("request failed", retryable=True)
