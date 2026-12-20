from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest

from gridlab.runtime.testnet_transport import (
    RecordedExchange,
    RecordedStreamTransport,
    RecordedTestnetTransport,
    TestnetHttpResponse,
    TestnetTransportError,
    UrllibTestnetRestTransport,
)


def test_testnet_http_response_normalizes_headers_and_reads_rate_limits():
    response = TestnetHttpResponse(
        status_code=200,
        headers={"X-MBX-USED-WEIGHT-1M": "12", "Retry-After": "5", "Content-Type": "application/json"},
        json_body={"ok": True},
        raw='{"ok": true}',
    )
    assert response.headers == {
        "x-mbx-used-weight-1m": "12",
        "retry-after": "5",
        "content-type": "application/json",
    }
    assert response.used_weight == 12
    assert response.retry_after_seconds == 5
    empty = TestnetHttpResponse(status_code=204, headers={}, json_body=None, raw="")
    assert empty.used_weight is None
    assert empty.retry_after_seconds is None


def test_recorded_transport_replays_responses_in_order_and_records_calls():
    transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/time", response=TestnetHttpResponse(200, {}, {"serverTime": 1}, '{"serverTime":1}')),
            RecordedExchange("POST", "/api/v3/order", response=TestnetHttpResponse(200, {}, {"orderId": 9}, '{"orderId":9}')),
        ]
    )

    first = transport.request("GET", "/api/v3/time", query="recvWindow=5000")
    second = transport.request("POST", "/api/v3/order", query="symbol=BTCUSDT")

    assert first.json_body == {"serverTime": 1}
    assert second.json_body == {"orderId": 9}
    assert transport.calls == [
        ("GET", "/api/v3/time", "recvWindow=5000"),
        ("POST", "/api/v3/order", "symbol=BTCUSDT"),
    ]


def test_recorded_transport_rejects_mismatch_and_empty_queue():
    transport = RecordedTestnetTransport([RecordedExchange("GET", "/api/v3/time", response=TestnetHttpResponse(200, {}, None, ""))])
    with pytest.raises(AssertionError):
        transport.request("POST", "/api/v3/time")

    empty = RecordedTestnetTransport([])
    with pytest.raises(AssertionError, match="unexpected transport call"):
        empty.request("GET", "/api/v3/time")


def test_recorded_transport_raises_queued_error():
    transport = RecordedTestnetTransport(
        [RecordedExchange("GET", "/api/v3/time", error=TestnetTransportError("boom"))]
    )
    with pytest.raises(TestnetTransportError) as excinfo:
        transport.request("GET", "/api/v3/time")
    assert excinfo.value.reason == "boom"


def test_recorded_stream_transport_yields_fresh_iterators():
    messages = [{"stream": "btcusdt@trade", "data": 1}, {"stream": "btcusdt@depth", "data": 2}]
    transport = RecordedStreamTransport(messages)

    first = transport.messages()
    second = transport.messages()

    assert first is not second
    assert list(first) == messages
    assert list(second) == messages


def test_urllib_testnet_rest_transport_parses_success_errors_and_http_error(monkeypatch: pytest.MonkeyPatch):
    transport = UrllibTestnetRestTransport()

    class FakeResponse:
        def __init__(self, status: int, headers: Message | dict[str, str], payload: bytes):
            self.status = status
            self.headers = headers
            self._payload = io.BytesIO(payload)

        def read(self, size: int = -1) -> bytes:
            return self._payload.read(size)

        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

    seen_requests: list[urllib.request.Request] = []

    def fake_success(request: urllib.request.Request, timeout: float):
        seen_requests.append(request)
        return FakeResponse(
            200,
            {"X-MBX-USED-WEIGHT": "7", "Retry-After": "3", "Content-Type": "application/json"},
            b'{"ok": true, "items": [1, 2]}',
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_success)
    response = transport.request("get", "/api/v3/time", query="symbol=BTCUSDT", api_key="k", timeout_seconds=1.5)
    assert seen_requests and seen_requests[0].full_url == "https://testnet.binance.vision/api/v3/time?symbol=BTCUSDT"
    assert response.status_code == 200
    assert response.headers == {
        "x-mbx-used-weight": "7",
        "retry-after": "3",
        "content-type": "application/json",
    }
    assert response.json_body == {"ok": True, "items": [1, 2]}
    assert response.used_weight == 7
    assert response.retry_after_seconds == 3

    def fake_url_error(request: urllib.request.Request, timeout: float):
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(urllib.request, "urlopen", fake_url_error)
    with pytest.raises(TestnetTransportError) as excinfo:
        transport.request("GET", "/api/v3/time")
    # Raw transport details can include signed request data.
    assert excinfo.value.reason == "testnet REST transport failed"
    assert "boom" not in str(excinfo.value)

    def fake_http_error(request: urllib.request.Request, timeout: float):
        body = io.BytesIO(json.dumps({"code": -1003, "msg": "Too many requests"}).encode("utf-8"))
        headers = {"Retry-After": "2", "Content-Type": "application/json"}
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", headers, body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_http_error)
    response = transport.request("GET", "/api/v3/time")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "2"
    assert response.json_body == {"code": -1003, "msg": "Too many requests"}
    assert response.retry_after_seconds == 2
