from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceHttpResponse,
    BinancePublicProtocolError,
    BinancePublicTransportError,
)
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
    UrllibBinanceSafetyRestTransport,
)


NOW = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))


class FakeTransport:
    def __init__(self, *bodies: bytes) -> None:
        self.bodies = list(bodies)
        self.calls: list[tuple[str, float, int]] = []

    def get(
        self, *, path: str, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse:
        self.calls.append((path, timeout_seconds, max_response_bytes))
        return BinanceHttpResponse(200, {}, self.bodies.pop(0))


class FakeClock:
    def __init__(self, *values: DomainTime) -> None:
        self.values = list(values)

    def __call__(self) -> DomainTime:
        return self.values.pop(0)


def collector(
    transport: FakeTransport,
    *,
    skew: timedelta = timedelta(seconds=2),
    clock: FakeClock | None = None,
) -> BinanceSafetySourceCollector:
    return BinanceSafetySourceCollector(
        transport=transport,
        policy=BinanceSafetySourcePolicyV1(
            timeout_seconds=1.5,
            max_response_bytes=4096,
            max_clock_skew=skew,
            max_observation_age=timedelta(seconds=5),
        ),
        clock=clock or FakeClock(NOW, NOW),
    )


def test_server_time_evidence_preserves_payload_and_binds_explicit_timing_policy() -> None:
    timestamp_ms = int(NOW.value.timestamp() * 1000)
    raw = f'{{"serverTime":{timestamp_ms}}}'.encode()
    transport = FakeTransport(raw)
    source = collector(
        transport,
        clock=FakeClock(
            DomainTime(NOW.value - timedelta(milliseconds=50)),
            DomainTime(NOW.value + timedelta(milliseconds=50)),
        ),
    )
    result = source.collect_server_time()
    assert result.raw_payload == raw
    assert result.payload_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.server_time == NOW
    assert result.measured_clock_skew == timedelta(0)
    assert result.endpoint == "https://api.binance.com/api/v3/time"
    decision_time = DomainTime(NOW.value + timedelta(milliseconds=60))
    assert result.is_fresh_at(decision_time, policy=source.policy)
    expired_time = DomainTime(decision_time.value + timedelta(seconds=6))
    assert not result.is_fresh_at(expired_time, policy=source.policy)
    relaxed_policy = BinanceSafetySourcePolicyV1(
        1.5, 4096, timedelta(seconds=2), timedelta(hours=1)
    )
    assert not result.is_fresh_at(expired_time, policy=relaxed_policy)
    assert result.policy_identity.startswith("sha256:")
    assert transport.calls == [("/api/v3/time", 1.5, 4096)]


def test_server_time_rejects_bad_time_and_skew() -> None:
    bad = collector(FakeTransport(b'{"serverTime":true}'))
    with pytest.raises(BinancePublicProtocolError, match="positive JSON integer"):
        bad.collect_server_time()
    skewed = collector(
        FakeTransport(b'{"serverTime":1796385601000}'),
        skew=timedelta(milliseconds=10),
        clock=FakeClock(NOW, NOW),
    )
    with pytest.raises(BinancePublicProtocolError, match="skew policy"):
        skewed.collect_server_time()


def test_exchange_info_is_symbol_scoped_and_exact_payload_is_identity_bound() -> None:
    raw = (
        b'{"symbols":[{"symbol":"ETHUSDT","status":"TRADING",'
        b'"baseAsset":"ETH","quoteAsset":"USDT","filters":['
        b'{"filterType":"PRICE_FILTER","tickSize":"0.01"},'
        b'{"filterType":"LOT_SIZE","stepSize":"0.001"}]}]}'
    )
    transport = FakeTransport(raw)
    source = collector(transport)
    result = source.collect_exchange_info(symbol="ETHUSDT")
    assert transport.calls == [("/api/v3/exchangeInfo?symbol=ETHUSDT", 1.5, 4096)]
    assert result.raw_payload == raw
    assert result.payload_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.symbol == "ETHUSDT"
    assert (result.base_asset, result.quote_asset, result.symbol_status) == (
        "ETH",
        "USDT",
        "TRADING",
    )
    assert result.filter_types == ("PRICE_FILTER", "LOT_SIZE")
    assert result.identity.startswith("sha256:")
    assert result.endpoint == ("https://data-api.binance.vision/api/v3/exchangeInfo?symbol=ETHUSDT")
    assert result.is_fresh_at(DomainTime(NOW.value + timedelta(seconds=1)), policy=source.policy)
    assert not result.is_fresh_at(
        DomainTime(NOW.value + timedelta(seconds=6)), policy=source.policy
    )
    assert not result.is_fresh_at(
        DomainTime(NOW.value + timedelta(seconds=1)),
        policy=BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=2), timedelta(hours=1)),
    )


def test_urllib_safety_transport_keeps_symbol_query_on_fixed_binance_route(monkeypatch) -> None:
    requests: list[tuple[str, float]] = []

    class Response:
        status = 200
        headers: dict[str, str] = {}

        def __init__(self, url: str) -> None:
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def geturl(self) -> str:
            return self.url

        def read(self, limit: int) -> bytes:
            assert limit == 4097
            return b"{}"

    class Opener:
        def open(self, request, *, timeout: float):
            requests.append((request.full_url, timeout))
            return Response(request.full_url)

    monkeypatch.setattr(
        "gridlab.runtime.binance_safety_source.urllib.request.build_opener",
        lambda *_handlers: Opener(),
    )
    response = UrllibBinanceSafetyRestTransport().get(
        path="/api/v3/exchangeInfo?symbol=BTCUSDT",
        timeout_seconds=1.5,
        max_response_bytes=4096,
    )

    assert response.body == b"{}"
    assert requests == [("https://data-api.binance.vision/api/v3/exchangeInfo?symbol=BTCUSDT", 1.5)]


def test_urllib_safety_transport_uses_only_public_time_route_for_clock(monkeypatch) -> None:
    requests: list[str] = []

    class Response:
        status = 200
        headers: dict[str, str] = {}

        def __init__(self, url: str) -> None:
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def geturl(self) -> str:
            return self.url

        def read(self, limit: int) -> bytes:
            assert limit == 4097
            return b'{"serverTime":1796385600000}'

    class Opener:
        def open(self, request, *, timeout: float):
            requests.append(request.full_url)
            return Response(request.full_url)

    monkeypatch.setattr(
        "gridlab.runtime.binance_safety_source.urllib.request.build_opener",
        lambda *_handlers: Opener(),
    )
    response = UrllibBinanceSafetyRestTransport().get(
        path="/api/v3/time",
        timeout_seconds=1.5,
        max_response_bytes=4096,
    )

    assert response.body == b'{"serverTime":1796385600000}'
    assert requests == ["https://api.binance.com/api/v3/time"]


def test_urllib_safety_transport_rejects_clock_response_from_another_host(monkeypatch) -> None:
    class Response:
        status = 200
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def geturl(self) -> str:
            return "https://data-api.binance.vision/api/v3/time"

        def read(self, limit: int) -> bytes:
            return b'{"serverTime":1796385600000}'

    class Opener:
        def open(self, request, *, timeout: float):
            assert request.full_url == "https://api.binance.com/api/v3/time"
            return Response()

    monkeypatch.setattr(
        "gridlab.runtime.binance_safety_source.urllib.request.build_opener",
        lambda *_handlers: Opener(),
    )
    with pytest.raises(BinancePublicTransportError, match="escaped the fixed Binance route"):
        UrllibBinanceSafetyRestTransport().get(
            path="/api/v3/time",
            timeout_seconds=1.5,
            max_response_bytes=4096,
        )


@pytest.mark.parametrize(
    "path",
    [
        "/api/v3/exchangeInfo",
        "/api/v3/exchangeInfo?symbol=BTCUSDT&symbol=ETHUSDT",
        "/api/v3/time?symbol=BTCUSDT",
        "https://example.invalid/api/v3/exchangeInfo?symbol=BTCUSDT",
    ],
)
def test_urllib_safety_transport_rejects_unbounded_or_untrusted_routes(path: str) -> None:
    with pytest.raises(ValueError, match="unsupported public safety endpoint"):
        UrllibBinanceSafetyRestTransport().get(
            path=path,
            timeout_seconds=1.5,
            max_response_bytes=4096,
        )


@pytest.mark.parametrize(
    "body",
    [
        b'{"symbols":[]}',
        b'{"symbols":[{"symbol":"ETHUSDT","status":"TRADING","baseAsset":"ETH","quoteAsset":"USDT","filters":[]}]}',
        b'{"symbols":[{"symbol":"ETHUSDT","status":"TRADING","baseAsset":"ETH","quoteAsset":"USDT","filters":[{"filterType":"PRICE_FILTER"},{"filterType":"PRICE_FILTER"}]}]}',
        b'{"symbols":[{"symbol":"ETHUSDT","status":"TRADING","baseAsset":"ETH","quoteAsset":"USDT","filters":[{"filterType":"PRICE_FILTER"}]}],"symbols":[]}',
    ],
)
def test_exchange_info_rejects_missing_duplicate_or_malformed_symbol_evidence(body: bytes) -> None:
    with pytest.raises(BinancePublicProtocolError):
        collector(FakeTransport(body)).collect_exchange_info(symbol="ETHUSDT")


def test_policy_values_have_distinct_identities() -> None:
    transport = FakeTransport(b'{"serverTime":1796385600000}')
    first = collector(transport)
    second = BinanceSafetySourceCollector(
        transport=transport,
        policy=BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=1), timedelta(seconds=5)),
    )
    assert first.policy.identity != second.policy.identity
