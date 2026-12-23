import http.client
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import paper_campaign_safety as safety
from gridlab.runtime.binance_public import BinancePublicProtocolError, BinancePublicTransportError
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
)


class Response:
    status = 200
    will_close = False

    def __init__(self, body=b'{"serverTime":1}'):
        self.body = body
        self.closed = False

    def read(self, size):
        return self.body[:size]

    def getheaders(self):
        return [("Content-Type", "application/json")]

    def close(self):
        self.closed = True


class Connection:
    sock = None

    def __init__(self, host, *, timeout):
        self.host = host
        self.timeout = timeout
        self.requests = []
        self.responses = []
        self.closed = False

    def request(self, method, path, *, headers):
        self.requests.append((method, path, headers))

    def getresponse(self):
        response = Response()
        self.responses.append(response)
        return response

    def close(self):
        self.closed = True


def test_time_connection_is_scoped_and_fixed_route(monkeypatch):
    connections = []

    def connect(*args, **kwargs):
        connection = Connection(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(safety.http.client, "HTTPSConnection", connect)
    with safety.campaign_safety_transport() as transport:
        for _ in range(2):
            result = transport.get(path="/api/v3/time", timeout_seconds=2, max_response_bytes=100)
            assert result.body == b'{"serverTime":1}'
        with pytest.raises(ValueError, match="unsupported"):
            transport.get(
                path="https://example.com/api/v3/time", timeout_seconds=2, max_response_bytes=100
            )
    assert len(connections) == 1
    connection = connections[0]
    assert connection.host == "api.binance.com"
    assert [r[:2] for r in connection.requests] == [("GET", "/api/v3/time")] * 2
    assert connection.closed and all(response.closed for response in connection.responses)
    with pytest.raises(RuntimeError, match="closed"):
        transport.get(path="/api/v3/time", timeout_seconds=2, max_response_bytes=100)


def test_transport_does_not_retry_failure_or_skew(monkeypatch):
    connections = []

    def connect(*args, **kwargs):
        connection = Connection(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(safety.http.client, "HTTPSConnection", connect)
    now = DomainTime(datetime(2026, 12, 23, tzinfo=timezone.utc))
    policy = BinanceSafetySourcePolicyV1(2, 100, timedelta(seconds=1), timedelta(seconds=5))
    with safety.campaign_safety_transport() as transport:
        collector = BinanceSafetySourceCollector(
            transport=transport, policy=policy, clock=lambda: now
        )
        with pytest.raises(BinancePublicProtocolError, match="skew"):
            collector.collect_server_time()
        assert len(connections[0].requests) == 1

        def fail(*args, **kwargs):
            raise http.client.RemoteDisconnected()

        monkeypatch.setattr(connections[0], "request", fail)
        with pytest.raises(BinancePublicTransportError, match="request failed"):
            collector.collect_server_time()
        assert len(connections) == 1
        assert connections[0].closed


def test_oversized_and_redirect_responses_do_not_reuse_connection(monkeypatch):
    connection = Connection("api.binance.com", timeout=2)
    monkeypatch.setattr(safety.http.client, "HTTPSConnection", lambda *a, **k: connection)
    with safety.campaign_safety_transport() as transport:
        result = transport.get(path="/api/v3/time", timeout_seconds=2, max_response_bytes=2)
        assert len(result.body) == 3 and connection.closed
    connection = Connection("api.binance.com", timeout=2)
    response = Response()
    response.status = 302
    monkeypatch.setattr(connection, "getresponse", lambda: response)
    with safety.campaign_safety_transport() as transport:
        assert (
            transport.get(
                path="/api/v3/time", timeout_seconds=2, max_response_bytes=100
            ).status_code
            == 302
        )
    assert connection.closed and response.closed
