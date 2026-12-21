import io
import urllib.error

import pytest

from verdict.errors import TransportError
from verdict.transport import HttpTransport


class FakeResponse:
    def __init__(self, status, body=b"{}", headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    def read(self, n):
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ScriptedOpener:
    def __init__(self, items):
        self.items = list(items)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError("https://example.com", code, "err", headers or {}, io.BytesIO(body))


def make(items, **kwargs):
    sleeps = []
    opener = ScriptedOpener(items)
    transport = HttpTransport(opener=opener, sleep=sleeps.append, rand=lambda: 0.0,
                              monotonic=iter(range(1000)).__next__, **kwargs)
    return transport, opener, sleeps


def test_success_first_try():
    transport, opener, sleeps = make([FakeResponse(200, b'{"ok":1}')])
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 200 and response.body == b'{"ok":1}'
    assert len(opener.requests) == 1 and sleeps == []


def test_retries_on_503_then_succeeds():
    transport, opener, sleeps = make([FakeResponse(503), FakeResponse(200)], retries=1)
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 200
    assert len(opener.requests) == 2
    assert sleeps == [pytest.approx(0.1)]


def test_retry_after_header_is_honoured():
    transport, opener, sleeps = make(
        [FakeResponse(429, headers={"Retry-After": "1.5"}), FakeResponse(200)], retries=1)
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 200 and sleeps == [1.5]


def test_client_errors_are_not_retried():
    transport, opener, sleeps = make([FakeResponse(400)])
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 400 and len(opener.requests) == 1 and sleeps == []


def test_http_error_object_becomes_a_response():
    transport, opener, sleeps = make([http_error(401, b"denied")])
    response = transport.post("https://example.com", b"{}", {})
    assert response.status == 401 and response.body == b"denied"


def test_network_error_retries_then_succeeds():
    transport, opener, sleeps = make([urllib.error.URLError("boom"), FakeResponse(200)], retries=1)
    assert transport.post("https://example.com", b"{}", {}).status == 200
    assert len(sleeps) == 1


def test_network_error_without_retries_raises():
    transport, opener, sleeps = make([urllib.error.URLError("boom")], retries=0)
    with pytest.raises(TransportError) as info:
        transport.post("https://example.com", b"{}", {})
    assert info.value.retryable is True


def test_retries_exhausted_returns_last_5xx():
    transport, opener, sleeps = make([FakeResponse(500), FakeResponse(500)], retries=1)
    assert transport.post("https://example.com", b"{}", {}).status == 500
