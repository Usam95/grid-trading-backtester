from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from queue import Empty, Queue
import threading
import time
import urllib.error
import urllib.request

import pytest

import gridlab.runtime.binance_public as binance_public
from gridlab.runtime.paired_capture import capture_records, verify_capture
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeReconciliationPolicy,
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestPollDisposition,
    BinanceAggregateTradeRestPoller,
    BinanceAggregateTradeReconciler,
    BinanceCaptureMetrics,
    BinanceDepthDerivedBBOBook,
    BinanceDepthDerivedBBOState,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceDepthSnapshot,
    BinanceAggregateTradeRestObservation,
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceDepthSnapshotRecord,
    BinanceHttpResponse,
    BinancePublicMarketDataConnector,
    BinancePublicMarketDataConfig,
    BinancePublicMarketEvent,
    BinancePublicProtocolError,
    BinancePublicTransportError,
    BinanceConnectorIncident,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    _BinanceGenerationObservationPipeline,
    _GenerationMarketEvent,
    _WORKER_DONE,
    _FrameBuffer,
    _FrameQueueError,
    _ReceivedFrame,
    UrllibBinancePublicAggregateTradesRestTransport,
    UrllibBinancePublicDepthRestTransport,
    UrllibBinancePublicKlineRestTransport,
    WebsocketsBinancePublicTransport,
    normalize_binance_public_message,
    parse_binance_aggregate_trade_rest_page,
)
from gridlab.runtime.market_data import (
    CaptureQuality,
    DepthDecision,
    DepthDerivedBBOObservation,
    MarketDataGeneration,
    MarketEventKind,
)


def _aggregate_trade_policy() -> BinanceAggregateTradeReconciliationPolicy:
    return BinanceAggregateTradeReconciliationPolicy(
        max_aggregate_event_age_seconds=2.0,
        max_websocket_receive_age_seconds=1.0,
        max_rest_response_duration_seconds=2.0,
        max_rest_latest_trade_age_seconds=2.0,
        max_last_reconciled_aggregate_age_seconds=2.0,
        reconciliation_deadline_seconds=3.0,
        max_depth_event_age_seconds=2.0,
        max_depth_receive_age_seconds=1.0,
        max_aggregate_depth_event_skew_seconds=0.5,
        max_exchange_future_skew_seconds=0.25,
        rest_poll_interval_seconds=1.0,
        rest_weight_budget_per_minute=1200,
        max_pending_aggregate_events=256,
    )


@pytest.mark.parametrize(
    ("read", "path", "endpoint_terms"),
    [
        (UrllibBinancePublicDepthRestTransport().get_depth_snapshot, "depth", {}),
        (
            UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades,
            "aggTrades",
            {"from_id": 41},
        ),
        (
            UrllibBinancePublicKlineRestTransport().get_klines,
            "klines",
            {"interval": "1m"},
        ),
    ],
)
@pytest.mark.parametrize("response_kind", ["throttle", "offline", "wrong_origin", "ok"])
def test_public_rest_transports_preserve_response_and_route_boundary(
    monkeypatch, read, path, endpoint_terms, response_kind
):
    class FixtureResponse(BytesIO):
        status = 200
        headers = {"Content-Type": "application/json"}

        def geturl(self):
            return self.url

    def open_request(request, *, timeout):
        assert timeout == 2
        assert request.get_method() == "GET"
        assert request.full_url.startswith(f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/{path}?")
        payload = b'{"value":1}'
        if response_kind == "offline":
            raise urllib.error.URLError("fixture offline")
        if response_kind == "throttle":
            raise urllib.error.HTTPError(
                request.full_url, 429, "limited", {"Retry-After": "9"}, BytesIO(payload)
            )
        response = FixtureResponse(payload)
        response.url = (
            "https://example.invalid" if response_kind == "wrong_origin" else request.full_url
        )
        return response

    class FixtureOpener:
        def open(self, request, *, timeout):
            return open_request(request, timeout=timeout)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_handlers: FixtureOpener())
    arguments = dict(
        symbol="BTCUSDT", limit=3, timeout_seconds=2, max_response_bytes=4, **endpoint_terms
    )
    if response_kind in {"offline", "wrong_origin"}:
        with pytest.raises(BinancePublicTransportError):
            read(**arguments)
    else:
        response = read(**arguments)
        assert response.body == b'{"val'
        if response_kind == "throttle":
            assert response.status_code == 429
            assert response.headers["retry-after"] == "9"
        else:
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    ("read", "endpoint_terms", "changes", "reason"),
    [
        (UrllibBinancePublicDepthRestTransport().get_depth_snapshot, {}, {"symbol": "btc"}, "uppercase"),
        (UrllibBinancePublicDepthRestTransport().get_depth_snapshot, {}, {"limit": 1001}, "limit"),
        (UrllibBinancePublicDepthRestTransport().get_depth_snapshot, {}, {"timeout_seconds": 0}, "positive"),
        (UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades, {"from_id": None}, {"symbol": "btc"}, "uppercase"),
        (UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades, {"from_id": None}, {"from_id": -1}, "fromId"),
        (UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades, {"from_id": None}, {"limit": 1001}, "limit"),
        (UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades, {"from_id": None}, {"timeout_seconds": float("inf")}, "timeout"),
        (UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades, {"from_id": None}, {"max_response_bytes": 0}, "byte limit"),
        (UrllibBinancePublicKlineRestTransport().get_klines, {"interval": "1m"}, {"symbol": "btc"}, "uppercase"),
        (UrllibBinancePublicKlineRestTransport().get_klines, {"interval": "1m"}, {"interval": "1h"}, "1m Klines"),
        (UrllibBinancePublicKlineRestTransport().get_klines, {"interval": "1m"}, {"limit": 1001}, "limit"),
        (UrllibBinancePublicKlineRestTransport().get_klines, {"interval": "1m"}, {"timeout_seconds": float("inf")}, "timeout"),
        (UrllibBinancePublicKlineRestTransport().get_klines, {"interval": "1m"}, {"max_response_bytes": 0}, "byte limit"),
    ],
)
def test_public_rest_transports_refuse_unbounded_or_unsupported_requests(
    monkeypatch, read, endpoint_terms, changes, reason
):
    def network_forbidden(*_):
        pytest.fail("A refused request must never reach the network")

    monkeypatch.setattr(urllib.request, "build_opener", network_forbidden)
    arguments = dict(
        symbol="BTCUSDT", limit=3, timeout_seconds=2, max_response_bytes=4, **endpoint_terms
    )
    with pytest.raises(ValueError, match=reason):
        read(**(arguments | changes))


def _depth_book(
    *,
    policy: BinanceAggregateTradeReconciliationPolicy | None = None,
    max_dedupe_entries: int = 8,
) -> BinanceDepthDerivedBBOBook:
    return BinanceDepthDerivedBBOBook(
        policy=policy or _aggregate_trade_policy(),
        max_dedupe_entries=max_dedupe_entries,
    )


def test_public_connector_uses_one_fixed_spot_symbol_and_market_only_streams() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")

    assert config.stream_names == (
        "btcusdt@trade",
        "btcusdt@bookTicker",
        "btcusdt@depth@100ms",
    )
    assert config.websocket_url == (
        "wss://data-stream.binance.vision/stream?streams="
        "btcusdt@trade/btcusdt@bookTicker/btcusdt@depth@100ms"
    )

    with pytest.raises(ValueError, match="symbol"):
        BinancePublicMarketDataConfig(symbol="BTCUSDT@trade")


def test_public_connector_can_omit_unused_raw_trade_stream() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        raw_trade_stream_enabled=False,
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=_aggregate_trade_policy(),
        kline_1m_enabled=True,
    )

    assert config.stream_names == (
        "btcusdt@bookTicker",
        "btcusdt@depth@100ms",
        "btcusdt@aggTrade",
        "btcusdt@kline_1m",
    )


def _kline(
    *,
    opened_at_ms: int = 1796166000000,
    event_time_ms: int = 1796166060000,
    closed: bool = True,
    interval: str = "1m",
    close: str = "0.10500",
) -> str:
    return json.dumps(
        {
            "stream": "btcusdt@kline_1m",
            "data": {
                "e": "kline",
                "E": event_time_ms,
                "s": "BTCUSDT",
                "k": {
                    "t": opened_at_ms,
                    "T": opened_at_ms + 59999,
                    "s": "BTCUSDT",
                    "i": interval,
                    "f": 10,
                    "L": 12,
                    "o": "0.10000",
                    "c": close,
                    "h": "0.11000",
                    "l": "0.09000",
                    "v": "3.2500",
                    "n": 3,
                    "x": closed,
                    "q": "0.325000",
                    "V": "1.0000",
                    "Q": "0.100000",
                    "B": "0",
                },
            },
        },
        separators=(",", ":"),
    )


def test_closed_kline_normalizes_exact_bar_identity_times_and_generation() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT", kline_1m_enabled=True)
    raw = _kline()
    received = DomainTime(datetime(2026, 12, 1, 23, 1, 0, 500_000, tzinfo=timezone.utc))

    event = normalize_binance_public_message(
        raw,
        config=config,
        received_time=received,
        generation_identity="generation-kline",
    )

    assert event is not None
    assert event.kind is MarketEventKind.KLINE
    assert event.source_event_key == "binance-spot:BTCUSDT:kline:1m:1796166000000"
    assert event.source_sequence_scope == "btcusdt@kline_1m"
    assert event.source_sequence == 1796166000000
    assert event.exchange_event_time_ms == 1796166060000
    assert event.exchange_trade_time_ms is None
    assert event.received_time == received
    assert event.generation_identity == "generation-kline"
    assert event.source_payload == raw
    assert event.canonical_event is not None
    assert event.canonical_event.payload["source_payload"] == raw
    assert event.closed_kline is not None
    candle = event.closed_kline.candle_bar
    assert candle.sequence == 1796166000000 // 60_000
    assert candle.closed_at.value == datetime(2026, 12, 1, 23, 0, 59, 999000, tzinfo=timezone.utc)
    assert str(candle.open.decimal) == "0.10000"
    assert str(candle.high.decimal) == "0.11000"
    assert str(candle.low.decimal) == "0.09000"
    assert str(candle.close.decimal) == "0.10500"
    assert str(candle.volume.decimal) == "3.2500"
    assert candle.complete is True


def test_open_kline_update_is_not_adaptation_evidence() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT", kline_1m_enabled=True)
    received = DomainTime(datetime(2026, 12, 1, 23, 1, 0, 500_000, tzinfo=timezone.utc))

    event = normalize_binance_public_message(
        _kline(closed=False, close="0.10100"),
        config=config,
        received_time=received,
        generation_identity="generation-kline",
    )

    assert event is None


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (_kline(interval="5m"), "1m"),
        (_kline(close="0.20000"), "high"),
        (_kline(event_time_ms=1796165990000), "E.*stale"),
        (_kline(event_time_ms=1796166070000), "E.*ahead"),
    ],
)
def test_closed_kline_rejects_wrong_interval_bad_ohlc_and_bad_event_time(
    raw: str,
    reason: str,
) -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        kline_1m_enabled=True,
        max_exchange_event_age_seconds=2.0,
        max_exchange_future_skew_seconds=0.25,
    )
    received = DomainTime(datetime(2026, 12, 1, 23, 1, 0, 500_000, tzinfo=timezone.utc))

    with pytest.raises(BinancePublicProtocolError, match=reason):
        normalize_binance_public_message(
            raw,
            config=config,
            received_time=received,
            generation_identity="generation-kline",
        )


def test_public_streams_normalize_source_ids_times_and_exact_payloads() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received = DomainTime(datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))
    trade_raw = (
        '{"stream":"btcusdt@trade","data":{"e":"trade","E":1796166000123,'
        '"s":"BTCUSDT","t":17,"p":"0.00100","q":"2.00","T":1796166000000,'
        '"m":true,"M":true}}'
    )
    bbo_raw = (
        '{"stream":"btcusdt@bookTicker","data":{"u":42,"s":"BTCUSDT",'
        '"b":"0.1000","B":"3.00","a":"0.2000","A":"4.00"}}'
    )
    depth_raw = (
        '{"stream":"btcusdt@depth@100ms","data":{"e":"depthUpdate",'
        '"E":1796166000456,"s":"BTCUSDT","U":100,"u":103,'
        '"b":[["0.1000","3.00"]],"a":[["0.2000","0"]]}}'
    )

    trade = normalize_binance_public_message(
        trade_raw,
        config=config,
        received_time=received,
        generation_identity="generation-1",
    )
    bbo = normalize_binance_public_message(
        bbo_raw,
        config=config,
        received_time=received,
        generation_identity="generation-1",
    )
    depth = normalize_binance_public_message(
        depth_raw,
        config=config,
        received_time=received,
        generation_identity="generation-1",
    )

    assert trade.kind is MarketEventKind.TRADE
    assert trade.source_sequence_scope == "btcusdt@trade"
    assert trade.source_sequence == 17
    assert trade.exchange_event_time_ms == 1796166000123
    assert trade.exchange_trade_time_ms == 1796166000000
    assert trade.trade is not None
    assert trade.trade.side == "SELL"
    assert trade.trade.price == "0.00100"
    assert trade.trade.quantity == "2.00"
    assert trade.source_payload == trade_raw
    assert trade.canonical_event is not None
    assert trade.canonical_event.payload["source_payload"] == trade_raw
    assert trade.canonical_event.event_time == trade.trade.trade_time
    assert trade.canonical_event.payload["event_time_ms"] == 1796166000123
    assert trade.canonical_event.payload["trade_time_ms"] == 1796166000000

    assert bbo.kind is MarketEventKind.BBO
    assert bbo.source_sequence_scope == "btcusdt@bookTicker"
    assert bbo.source_sequence == 42
    assert bbo.exchange_event_time_ms is None
    assert bbo.book_ticker is not None
    assert bbo.book_ticker.bid_price == "0.1000"
    assert bbo.book_ticker.ask_quantity == "4.00"
    assert bbo.source_payload == bbo_raw
    assert bbo.canonical_event is None

    assert depth.kind is MarketEventKind.DEPTH_DIFF
    assert depth.source_sequence_scope == "btcusdt@depth@100ms"
    assert depth.source_sequence == 103
    assert depth.depth_update_range == (100, 103)
    assert depth.depth_diff is not None
    assert depth.depth_diff.bids == (("0.1000", "3.00"),)
    assert depth.depth_diff.asks == (("0.2000", "0"),)
    assert depth.source_payload == depth_raw
    assert depth.canonical_event is not None


def _combined(stream: str, data: dict[str, object]) -> str:
    return json.dumps({"stream": stream, "data": data}, separators=(",", ":"))


def _aggregate_rest_row(
    aggregate_id: int,
    *,
    trade_time_ms: int = 1796166000000,
    price: str = "0.00100",
) -> dict[str, object]:
    return {
        "a": aggregate_id,
        "p": price,
        "q": "2.00",
        "f": aggregate_id * 2,
        "l": aggregate_id * 2 + 1,
        "T": trade_time_ms,
        "m": True,
        "M": True,
    }


def _aggregate_event(
    aggregate_id: int,
    *,
    received_time: DomainTime,
    generation_identity: str,
) -> BinancePublicMarketEvent:
    row = _aggregate_rest_row(aggregate_id)
    return normalize_binance_public_message(
        _combined(
            "btcusdt@aggTrade",
            {
                "e": "aggTrade",
                "E": 1796166000123,
                "s": "BTCUSDT",
                **row,
            },
        ),
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            aggregate_trade_stream_enabled=True,
            aggregate_trade_reconciliation_policy=_aggregate_trade_policy(),
        ),
        received_time=received_time,
        generation_identity=generation_identity,
    )


def _aggregate_rest_page(
    rows: list[dict[str, object]],
    *,
    requested_from_id: int | None,
    response_received_at: DomainTime,
    limit: int = 1000,
    max_response_bytes: int = 4096,
):
    raw_payload = json.dumps(rows, separators=(",", ":"))
    return parse_binance_aggregate_trade_rest_page(
        BinanceHttpResponse(
            status_code=200,
            headers={},
            body=raw_payload.encode("utf-8"),
        ),
        symbol="BTCUSDT",
        requested_from_id=requested_from_id,
        limit=limit,
        request_started_at=DomainTime(response_received_at.value - timedelta(milliseconds=125)),
        response_received_at=response_received_at,
        request_duration_seconds=0.125,
        max_response_bytes=max_response_bytes,
    )


class _FakeAggregateTradesRestTransport:
    def __init__(
        self,
        responses: list[BinanceHttpResponse],
        *,
        delay_seconds: float = 0,
        started_event: threading.Event | None = None,
        release_event: threading.Event | None = None,
    ) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []
        self.delay_seconds = delay_seconds
        self.started_event = started_event
        self.release_event = release_event

    def get_aggregate_trades(
        self,
        *,
        symbol: str,
        from_id: int | None,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        self.calls.append(
            {
                "symbol": symbol,
                "from_id": from_id,
                "limit": limit,
                "timeout_seconds": timeout_seconds,
                "max_response_bytes": max_response_bytes,
            }
        )
        if self.started_event is not None:
            self.started_event.set()
        if self.release_event is not None:
            if not self.release_event.wait(timeout_seconds):
                raise BinancePublicTransportError("fake aggregate-trade request timed out")
        elif self.delay_seconds:
            time.sleep(self.delay_seconds)
        return self.responses.pop(0)


def test_aggregate_pipeline_uses_frame_receive_monotonic_for_pending_event() -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint=config.websocket_endpoint,
        subscriptions=config.stream_names,
        source_identity="generation-delayed-observe",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    now = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            rest_executor=executor,
            wall_clock=lambda: now,
            monotonic_clock=lambda: 3.0,
        )
        pipeline._reconciler.apply_rest_page(
            _aggregate_rest_page(
                [_aggregate_rest_row(100)],
                requested_from_id=None,
                response_received_at=_RECEIVED,
            ),
            now=_RECEIVED,
            monotonic_now=1.5,
        )

        pipeline.observe_event(
            _aggregate_event(
                101,
                received_time=now,
                generation_identity=generation.source_identity,
            ),
            received_monotonic=2.0,
        )
        reconciled = pipeline._reconciler.apply_rest_page(
            _aggregate_rest_page(
                [_aggregate_rest_row(100), _aggregate_rest_row(101)],
                requested_from_id=100,
                response_received_at=DomainTime(_RECEIVED.value + timedelta(milliseconds=250)),
            ),
            now=DomainTime(_RECEIVED.value + timedelta(milliseconds=250)),
            monotonic_now=2.5,
        )
        pipeline._check_aggregate_snapshot(reconciled.snapshot)

        assert reconciled.snapshot.locally_ready
        assert not pipeline.failed


@pytest.mark.parametrize(
    ("replacement_snapshot_id", "replacement_bridges"),
    [(103, True), (100, False)],
    ids=["fresh-snapshot-bridges", "stale-snapshot-fails-closed"],
)
def test_observation_pipeline_resnapshots_after_depth_coverage_exhaustion(
    replacement_snapshot_id: int,
    replacement_bridges: bool,
    tmp_path,
) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
        max_depth_snapshot_recoveries=1,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint=config.websocket_endpoint,
        subscriptions=config.stream_names,
        source_identity="generation-depth-resnapshot",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    now = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    depth_rest = _FakeDepthRestTransport(replacement_snapshot_id)
    diagnostics: list[dict[str, int | str]] = []
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            depth_rest_transport=depth_rest,
            rest_executor=executor,
            wall_clock=lambda: now,
            monotonic_clock=lambda: 3.0,
            diagnostic_observer=lambda event: diagnostics.append(dict(event)),
        )
        initial_snapshot = _depth_snapshot_record(
            generation_identity=generation.source_identity,
            limit=2,
        )
        pipeline.install_depth_snapshot(initial_snapshot)
        initial = normalize_binance_public_message(
            _depth(100, 101),
            config=config,
            received_time=now,
            generation_identity=generation.source_identity,
        )
        initial_records = pipeline.observe_event(initial, received_monotonic=1.0)
        initial_observation = next(
            item.observation
            for item in initial_records
            if isinstance(item, BinanceDepthDerivedBBOObservationRecord)
        )

        exhausted = normalize_binance_public_message(
            _combined(
                "btcusdt@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166000200,
                    "s": "BTCUSDT",
                    "U": 102,
                    "u": 102,
                    "b": [["0.1000", "0"], ["0.0900", "0"]],
                    "a": [],
                },
            ),
            config=config,
            received_time=now,
            generation_identity=generation.source_identity,
        )
        recovery_records = pipeline.observe_event(exhausted, received_monotonic=1.1)

        assert depth_rest.requests == [("BTCUSDT", 500, 10.0, 2 * 1024 * 1024)]

        if not replacement_bridges:
            failed_snapshot = next(
                item for item in recovery_records
                if isinstance(item, BinanceDepthSnapshotRecord)
            )
            failure = next(
                item for item in recovery_records
                if isinstance(item, binance_public.BinanceConnectorIncident)
            )
            assert failed_snapshot.bridge_status is DepthDecision.FAIL
            assert failure.incident.kind == "DEPTH_RESNAPSHOT_BRIDGE_INVALID"
            assert pipeline.failed
            return

        assert not pipeline.failed
        assert recovery_records == ()
        assert not any(isinstance(item, BinanceDepthDerivedBBOObservationRecord)
                       for item in recovery_records)

        bridge = normalize_binance_public_message(
            _depth(104, 104),
            config=config,
            received_time=now,
            generation_identity=generation.source_identity,
        )
        bridged_records = pipeline.observe_event(bridge, received_monotonic=1.2)

    snapshot_records = [
        item for item in bridged_records if isinstance(item, BinanceDepthSnapshotRecord)
    ]
    observations = [
        item for item in bridged_records
        if isinstance(item, BinanceDepthDerivedBBOObservationRecord)
    ]
    assert len(snapshot_records) == 1
    assert len(observations) == 1
    assert snapshot_records[0].bridge_status is DepthDecision.ACCEPT
    assert snapshot_records[0].snapshot.last_update_id == replacement_snapshot_id
    assert observations[0].observation.snapshot_identity != initial_observation.snapshot_identity
    assert observations[0].observation.transport_generation_identity == generation.source_identity
    assert observations[0].observation.depth_generation_identity != initial_observation.depth_generation_identity
    assert observations[0].observation.final_update_id == 104
    assert not pipeline.failed
    invalidation = next(item for item in diagnostics if item["event"] == "depth_book_invalidated")
    assert invalidation["snapshot_last_update_id"] == 100
    assert invalidation["diff_first_update_id"] == 102
    assert invalidation["diff_final_update_id"] == 102
    assert invalidation["affected_side"] == "bid"
    assert invalidation["bid_level_count"] == 0
    assert invalidation["bid_level_count_before"] == 2
    assert any(item["event"] == "depth_resnapshot_received" for item in diagnostics)

    exhausted_again = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 105,
                "u": 105,
                "b": [["0.1000", "0"]],
                "a": [],
            },
        ),
        config=config,
        received_time=now,
        generation_identity=generation.source_identity,
    )
    failed_records = pipeline.observe_event(exhausted_again, received_monotonic=1.3)
    assert pipeline.failed
    assert any(
        isinstance(item, binance_public.BinanceConnectorIncident)
        and item.incident.kind == "DEPTH_RESNAPSHOT_RETRY_EXHAUSTED"
        for item in failed_records
    )

    closed_generation = replace(
        generation,
        closure_reason="STOP_REQUESTED",
        ended_at=now,
    )
    capture_path = tmp_path / "depth-resnapshot.jsonl"
    capture_records(
        capture_path,
        config.market_data_environment,
        "BTCUSDT",
        (
            BinanceGenerationStarted(generation),
            initial_snapshot,
            initial,
            exhausted,
            snapshot_records[0],
            bridge,
            observations[0],
            BinanceGenerationClosed(
                generation=closed_generation,
                depth_decision=DepthDecision.ACCEPT,
                quality=CaptureQuality.HEALTHY,
                metrics=BinanceCaptureMetrics(
                    observed_frames=3,
                    retained_events=3,
                    deduplicated_events=0,
                    anomalies=0,
                    source_bytes_retained=0,
                    maximum_buffered_frames=1,
                    maximum_buffered_bytes=0,
                    maximum_queue_age_milliseconds=0,
                ),
            ),
        ),
    )
    capture_report = verify_capture(capture_path)
    assert "depth diff sequence gap" not in capture_report["issues"]


@pytest.mark.parametrize(
    ("closure_reason", "check_depth_freshness"),
    [("STOP_REQUESTED", False), ("WEBSOCKET_CLOSED", True)],
)
def test_connector_checks_freshness_after_receive_without_draining_rest_again(
    monkeypatch,
    closure_reason: str,
    check_depth_freshness: bool,
) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision/stream",
        subscriptions=config.stream_names,
        source_identity="generation-rest-before-event",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    closed_generation = replace(
        generation,
        continuity="gap",
        closure_reason=closure_reason,
        ended_at=DomainTime(_RECEIVED.value + timedelta(seconds=1)),
    )
    event = _aggregate_event(
        101,
        received_time=DomainTime(_RECEIVED.value + timedelta(milliseconds=300)),
        generation_identity=generation.source_identity,
    )
    closed = BinanceGenerationClosed(
        generation=closed_generation,
        depth_decision=DepthDecision.FAIL,
        quality=CaptureQuality.FAILED,
        metrics=BinanceCaptureMetrics(
            observed_frames=1,
            retained_events=1,
            deduplicated_events=0,
            anomalies=0,
            source_bytes_retained=0,
            maximum_buffered_frames=1,
            maximum_buffered_bytes=0,
            maximum_queue_age_milliseconds=0,
        ),
    )

    class ScriptedWorker:
        incoming_continuity = "new"

        def __init__(self) -> None:
            self.rotation_armed = threading.Event()
            self.market_event_delivered = False
            self.items = iter(
                [
                    BinanceGenerationStarted(generation),
                    _GenerationMarketEvent(event, 1, 2.8),
                    closed,
                    _WORKER_DONE,
                ]
            )

        def receive(self, timeout: float):
            item = next(self.items)
            if isinstance(item, _GenerationMarketEvent):
                self.market_event_delivered = True
            return item

        def cancel(self) -> None:
            return None

        def abandon(self) -> None:
            return None

        def join(self, *, timeout: float) -> None:
            return None

        def ensure_stopped(self) -> None:
            return None

    worker = ScriptedWorker()
    connector = BinancePublicMarketDataConnector(config)
    monkeypatch.setattr(connector, "_new_generation_worker", lambda **kwargs: worker)
    tick_states: list[bool] = []
    tick_freshness_checks: list[bool] = []
    tick_drain_checks: list[bool] = []
    finish_freshness_checks: list[bool] = []

    def tick_spy(
        self,
        *,
        check_depth_freshness: bool = True,
        drain_reconciled: bool = True,
    ):
        tick_states.append(worker.market_event_delivered)
        tick_freshness_checks.append(check_depth_freshness)
        tick_drain_checks.append(drain_reconciled)
        return ()

    def observe_spy(self, observed_event, *, received_monotonic: float):
        assert tick_states[-2:] == [False, True]
        return ()

    def finish_spy(self, *, check_depth_freshness: bool = True):
        finish_freshness_checks.append(check_depth_freshness)
        return ()

    monkeypatch.setattr(_BinanceGenerationObservationPipeline, "tick", tick_spy)
    monkeypatch.setattr(_BinanceGenerationObservationPipeline, "observe_event", observe_spy)
    monkeypatch.setattr(_BinanceGenerationObservationPipeline, "finish", finish_spy)

    stop_event = threading.Event()
    if closure_reason == "STOP_REQUESTED":
        stop_event.set()
    records = list(connector.records(stop_event=stop_event, max_reconnects=0))

    assert any(isinstance(record, BinancePublicMarketEvent) for record in records)
    assert tick_freshness_checks
    assert set(tick_freshness_checks) == {check_depth_freshness}
    assert tick_drain_checks[:2] == [True, False]
    assert finish_freshness_checks == [check_depth_freshness]


@pytest.mark.parametrize("check_depth_freshness", [False, True])
def test_observation_pipeline_finish_preserves_explicit_depth_freshness_policy(
    monkeypatch,
    check_depth_freshness: bool,
) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision/stream",
        subscriptions=config.stream_names,
        source_identity="generation-finish-depth-freshness",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    now = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    checks: list[bool] = []
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            rest_executor=executor,
            wall_clock=lambda: now,
            monotonic_clock=lambda: 3.0,
        )
        pipeline._reconciler.apply_rest_page(
            _aggregate_rest_page(
                [_aggregate_rest_row(100)],
                requested_from_id=None,
                response_received_at=_RECEIVED,
            ),
            now=_RECEIVED,
            monotonic_now=1.0,
        )
        pipeline.observe_event(
            _aggregate_event(
                101,
                received_time=now,
                generation_identity=generation.source_identity,
            ),
            received_monotonic=2.0,
        )
        pipeline._reconciler.apply_rest_page(
            _aggregate_rest_page(
                [_aggregate_rest_row(100), _aggregate_rest_row(101)],
                requested_from_id=100,
                response_received_at=DomainTime(_RECEIVED.value + timedelta(milliseconds=250)),
            ),
            now=DomainTime(_RECEIVED.value + timedelta(milliseconds=250)),
            monotonic_now=2.5,
        )
        monkeypatch.setattr(
            pipeline,
            "_check_depth_freshness",
            lambda: checks.append(True),
        )

        records = pipeline.finish(check_depth_freshness=check_depth_freshness)

    assert records == ()
    assert checks == ([True] if check_depth_freshness else [])
    assert not pipeline.failed


def test_observation_pipeline_stop_tick_skips_only_depth_freshness(monkeypatch) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision/stream",
        subscriptions=config.stream_names,
        source_identity="generation-stop-tick-freshness",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    aggregate_checks: list[bool] = []
    depth_checks: list[bool] = []
    now = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            rest_executor=executor,
            wall_clock=lambda: now,
            monotonic_clock=lambda: 3.0,
        )
        pipeline._next_poll_monotonic = 100.0
        monkeypatch.setattr(
            pipeline,
            "_check_aggregate_freshness",
            lambda: aggregate_checks.append(True),
        )
        monkeypatch.setattr(
            pipeline,
            "_check_depth_freshness",
            lambda: depth_checks.append(True),
        )

        records = pipeline.tick(check_depth_freshness=False)

        previous_quiet_notice = object()
        recovered_trade = object()
        monkeypatch.setattr(pipeline, "_quiet_notice", previous_quiet_notice)
        monkeypatch.setattr(
            pipeline, "_complete_rest_request", lambda *, wait: (recovered_trade,)
        )
        assert pipeline.tick(check_depth_freshness=False) == (
            previous_quiet_notice,
            recovered_trade,
        )

    assert records == ()
    assert aggregate_checks == [True, True]
    assert depth_checks == []
    assert not pipeline.failed


def test_observation_pipeline_slices_rest_bursts_around_market_events(monkeypatch) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint=config.websocket_endpoint,
        subscriptions=config.stream_names,
        source_identity="generation-rest-burst-slices",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    page = _aggregate_rest_page(
        [_aggregate_rest_row(aggregate_id) for aggregate_id in range(100, 150)],
        requested_from_id=None,
        response_received_at=_RECEIVED,
        max_response_bytes=16384,
    )
    rest_records = tuple(
        BinanceAggregateTradeObservationRecord(
            generation=generation,
            policy_identity=policy.identity,
            observation=observation,
        )
        for observation in page.observations
    )
    completed = False
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            rest_executor=executor,
            wall_clock=lambda: _RECEIVED,
            monotonic_clock=lambda: 1.0,
        )
        pipeline._next_poll_monotonic = 0.0

        def complete_request(*, wait: bool):
            nonlocal completed
            if completed:
                return ()
            completed = True
            return rest_records

        monkeypatch.setattr(pipeline, "_complete_rest_request", complete_request)
        monkeypatch.setattr(pipeline, "_check_aggregate_freshness", lambda: None)
        monkeypatch.setattr(pipeline, "_check_depth_freshness", lambda: None)

        first = pipeline.tick(check_depth_freshness=False)
        assert pipeline._rest_future is None
        during_market_event = pipeline.tick(
            check_depth_freshness=False,
            drain_reconciled=False,
        )
        assert pipeline._rest_future is None
        second = pipeline.tick(check_depth_freshness=False)
        assert pipeline._rest_future is None
        pipeline._next_poll_monotonic = 100.0
        final = pipeline.tick(check_depth_freshness=False)

    def aggregate_ids(records):
        return [record.observation.aggregate_trade.aggregate_id for record in records]

    assert aggregate_ids(first) == list(range(100, 124))
    assert during_market_event == ()
    assert aggregate_ids(second) == list(range(124, 148))
    assert aggregate_ids(final) == [148, 149]


def test_observation_pipeline_withholds_records_when_same_tick_fails_freshness(monkeypatch) -> None:
    policy = _aggregate_trade_policy()
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision/stream",
        subscriptions=config.stream_names,
        source_identity="generation-withheld-stale-page",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_RECEIVED,
        ended_at=None,
    )
    marker = object()
    with ThreadPoolExecutor(max_workers=1) as executor:
        pipeline = _BinanceGenerationObservationPipeline(
            generation=generation,
            config=config,
            rest_transport=_FakeAggregateTradesRestTransport([]),
            rest_executor=executor,
            wall_clock=lambda: _RECEIVED,
            monotonic_clock=lambda: 1.0,
        )
        monkeypatch.setattr(
            pipeline,
            "_complete_rest_request",
            lambda *, wait: (marker,),
        )
        monkeypatch.setattr(
            pipeline,
            "_check_aggregate_freshness",
            lambda: pipeline._fail("AGGREGATE_RECONCILIATION_STALE", "stale source"),
        )

        records = pipeline.tick()

    assert len(records) == 1
    assert isinstance(records[0], BinanceConnectorIncident)
    assert records[0].incident.kind == "AGGREGATE_RECONCILIATION_STALE"
    assert marker not in records


def test_aggregate_trade_keeps_distinct_grouped_fact_identity_across_generations() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=_aggregate_trade_policy(),
    )
    raw = _combined(
        "btcusdt@aggTrade",
        {
            "e": "aggTrade",
            "E": 1796166000123,
            "s": "BTCUSDT",
            "a": 17,
            "p": "0.00100",
            "q": "2.00",
            "f": 55,
            "l": 58,
            "T": 1796166000000,
            "m": True,
            "M": True,
        },
    )

    first = normalize_binance_public_message(
        raw,
        config=config,
        received_time=_RECEIVED,
        generation_identity="generation-1",
    )
    reconnected = normalize_binance_public_message(
        raw,
        config=config,
        received_time=_RECEIVED,
        generation_identity="generation-2",
    )

    assert first.kind is MarketEventKind.AGGREGATE_TRADE
    assert first.trade is None
    assert first.aggregate_trade is not None
    assert first.aggregate_trade.aggregate_id == 17
    assert first.aggregate_trade.first_trade_id == 55
    assert first.aggregate_trade.last_trade_id == 58
    assert first.aggregate_trade.price == "0.00100"
    assert first.aggregate_trade.quantity == "2.00"
    assert first.aggregate_trade.side == "SELL"
    assert first.aggregate_trade.trade_time == DomainTime(
        datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
    )
    assert first.source_event_key == reconnected.source_event_key
    assert first.source_sequence_scope == "btcusdt@aggTrade"
    assert first.source_sequence == 17
    assert first.source_payload == raw
    assert first.canonical_event is not None
    assert first.canonical_event.payload["source_payload"] == raw


def test_aggregate_trade_reconciliation_verifies_anchor_and_matches_across_generations() -> None:
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    initial = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=None,
            response_received_at=_RECEIVED,
        ),
        now=_RECEIVED,
        monotonic_now=1.0,
    )
    reconciliation_identity = initial.snapshot.reconciliation_identity
    observed_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    pending = reconciler.observe_websocket(
        _aggregate_event(
            101,
            received_time=observed_at,
            generation_identity="generation-1",
        ),
        now=observed_at,
        monotonic_now=1.1,
    )

    assert initial.snapshot.locally_ready is False
    assert initial.snapshot.cursor == 100
    assert initial.snapshot.next_from_id == 100
    assert pending.snapshot.pending_aggregate_ids == (101,)
    assert pending.snapshot.locally_ready is False
    assert pending.snapshot.next_from_id == 100

    overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    overlap = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=100,
            response_received_at=overlap_at,
        ),
        now=overlap_at,
        monotonic_now=1.2,
    )
    assert overlap.snapshot.locally_ready is False
    assert overlap.snapshot.pending_aggregate_ids == (101,)
    assert overlap.snapshot.next_from_id == 101

    reconciled_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    reconciled = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(101)],
            requested_from_id=101,
            response_received_at=reconciled_at,
        ),
        now=reconciled_at,
        monotonic_now=1.3,
    )

    assert reconciled.snapshot.state == "CROSS_SOURCE_MATCHED"
    assert reconciled.snapshot.locally_ready is True
    assert reconciled.snapshot.reconciliation_identity == reconciliation_identity
    assert reconciled.snapshot.cursor == 101
    assert reconciled.snapshot.next_from_id == 102
    assert [
        observation.aggregate_trade.aggregate_id for observation in reconciled.newly_reconciled
    ] == [101]

    duplicate = reconciler.observe_websocket(
        _aggregate_event(
            101,
            received_time=reconciled_at,
            generation_identity="generation-2",
        ),
        now=reconciled_at,
        monotonic_now=1.4,
    )
    assert duplicate.snapshot.locally_ready is True
    assert duplicate.newly_reconciled == ()


def _reconciler_after_rest_overlap_evicted_trade(
    monkeypatch: pytest.MonkeyPatch,
) -> BinanceAggregateTradeReconciler:
    monkeypatch.setattr(binance_public, "BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE", 2)
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    for requested_from_id, rows, at in (
        (None, [_aggregate_rest_row(100)], 0),
        (100, [_aggregate_rest_row(100)], 100),
        (101, [_aggregate_rest_row(101), _aggregate_rest_row(102)], 200),
        (103, [_aggregate_rest_row(103), _aggregate_rest_row(104)], 300),
        (105, [_aggregate_rest_row(105), _aggregate_rest_row(106)], 400),
    ):
        observed_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=at))
        reconciler.apply_rest_page(
            _aggregate_rest_page(
                rows,
                requested_from_id=requested_from_id,
                response_received_at=observed_at,
                limit=2,
            ),
            now=observed_at,
            monotonic_now=1.0 + at / 1000,
        )
    return reconciler


def test_delayed_websocket_trade_is_rechecked_after_rest_overlap_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reconciler = _reconciler_after_rest_overlap_evicted_trade(monkeypatch)
    assert reconciler.snapshot(now=_RECEIVED, monotonic_now=2.0).cursor == 106
    assert 101 not in reconciler._rest_records

    observed_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=400))
    delayed = reconciler.observe_websocket(
        _aggregate_event(101, received_time=observed_at, generation_identity="generation-delayed"),
        now=observed_at,
        monotonic_now=2.4,
    )

    assert delayed.snapshot.state == "OBSERVED"
    assert delayed.snapshot.pending_aggregate_ids == (101,)
    assert delayed.snapshot.next_from_id == 101

    verified_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=500))
    transport = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps([_aggregate_rest_row(101)], separators=(",", ":")).encode(),
            )
        ]
    )
    poller = BinanceAggregateTradeRestPoller(
        reconciler=reconciler,
        transport=transport,
        max_response_bytes=4096,
        wall_clock=lambda: verified_at,
        monotonic_clock=lambda: 2.5,
    )
    outcome = poller.poll_once()
    assert outcome.reconciliation is not None
    verified = outcome.reconciliation

    assert transport.calls[0]["from_id"] == 101
    assert verified.snapshot.locally_ready is True
    assert verified.snapshot.state == "CROSS_SOURCE_MATCHED"
    assert verified.snapshot.cursor == 106
    assert verified.snapshot.pending_aggregate_ids == ()
    assert verified.snapshot.next_from_id == 107
    assert verified.newly_reconciled == ()


@pytest.mark.parametrize(
    ("rest_rows", "expected_state"),
    [
        ([_aggregate_rest_row(101, price="0.00101")], "CONFLICT"),
        ([], "UNRECOVERABLE"),
    ],
)
def test_delayed_websocket_trade_requires_exact_rest_evidence(
    monkeypatch: pytest.MonkeyPatch,
    rest_rows: list[dict[str, object]],
    expected_state: str,
) -> None:
    reconciler = _reconciler_after_rest_overlap_evicted_trade(monkeypatch)
    observed_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=400))
    reconciler.observe_websocket(
        _aggregate_event(101, received_time=observed_at, generation_identity="generation-delayed"),
        now=observed_at,
        monotonic_now=2.4,
    )

    verified_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=500))
    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            rest_rows,
            requested_from_id=101,
            response_received_at=verified_at,
            limit=2,
        ),
        now=verified_at,
        monotonic_now=2.5,
    )

    assert result.snapshot.state == expected_state
    assert result.snapshot.cursor == 106
    assert not result.snapshot.locally_ready


def test_aggregate_trade_rest_conflict_cannot_partially_advance_the_cursor() -> None:
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=None,
            response_received_at=_RECEIVED,
        ),
        now=_RECEIVED,
        monotonic_now=1.0,
    )
    overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=100,
            response_received_at=overlap_at,
        ),
        now=overlap_at,
        monotonic_now=1.1,
    )
    observed_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    reconciler.observe_websocket(
        _aggregate_event(
            102,
            received_time=observed_at,
            generation_identity="generation-1",
        ),
        now=observed_at,
        monotonic_now=1.2,
    )

    conflict_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(101), _aggregate_rest_row(102, price="0.00101")],
            requested_from_id=101,
            response_received_at=conflict_at,
        ),
        now=conflict_at,
        monotonic_now=1.3,
    )

    assert result.snapshot.state == "CONFLICT"
    assert result.snapshot.cursor == 100
    assert result.newly_reconciled == ()


def test_aggregate_trade_recovery_rejects_a_stale_committed_anchor() -> None:
    event = _aggregate_event(
        100,
        received_time=_RECEIVED,
        generation_identity="generation-before-recovery",
    )
    assert event.aggregate_trade is not None
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )

    snapshot = reconciler.begin_recovery(
        event.aggregate_trade,
        now=DomainTime(_RECEIVED.value + timedelta(seconds=3)),
        monotonic_now=5.0,
    )

    assert snapshot.state == "STALE"
    assert snapshot.locally_ready is False
    assert snapshot.cursor == 100
    assert snapshot.next_from_id == 100


def test_paper_quiet_trade_cursor_waits_for_fresh_inclusive_reconciliation():
    policy = replace(
        _aggregate_trade_policy(),
        pause_on_quiet_source=True,
        max_last_reconciled_aggregate_age_seconds=3,
    )
    reconciler = BinanceAggregateTradeReconciler(symbol="BTCUSDT", policy=policy)
    for from_id in (None, 100):
        reconciler.apply_rest_page(
            _aggregate_rest_page(
                [_aggregate_rest_row(100)],
                requested_from_id=from_id,
                response_received_at=_RECEIVED,
            ),
            now=_RECEIVED,
            monotonic_now=1.0,
        )
    later = DomainTime(_RECEIVED.value + timedelta(seconds=4))
    empty = reconciler.apply_rest_page(
        _aggregate_rest_page([], requested_from_id=101, response_received_at=later),
        now=later,
        monotonic_now=5.0,
    )
    assert empty.snapshot.state == "QUIET"
    assert not empty.snapshot.locally_ready
    assert empty.snapshot.cursor == 100
    assert empty.snapshot.next_from_id == 101
    assert empty.newly_reconciled == ()

    next_trade = _aggregate_rest_row(101, trade_time_ms=int(later.value.timestamp() * 1000))
    fresh = reconciler.apply_rest_page(
        _aggregate_rest_page([next_trade], requested_from_id=101, response_received_at=later),
        now=later,
        monotonic_now=5.1,
    )
    assert fresh.snapshot.locally_ready
    assert fresh.snapshot.cursor == 101
    assert [row.aggregate_trade.aggregate_id for row in fresh.newly_reconciled] == [101]


def test_stale_rest_bootstrap_retains_signed_trade_age_and_clock_bounds():
    policy = _aggregate_trade_policy()
    reconciler = BinanceAggregateTradeReconciler(symbol="BTCUSDT", policy=policy)
    response_received_at = _RECEIVED
    trade_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=400))
    page = _aggregate_rest_page(
        [
            _aggregate_rest_row(
                100,
                trade_time_ms=int(trade_time.value.timestamp() * 1000),
            )
        ],
        requested_from_id=None,
        response_received_at=response_received_at,
    )

    result = reconciler.apply_rest_page(
        page,
        now=response_received_at,
        monotonic_now=1.0,
    )

    assert result.snapshot.state == "STALE"
    assert "signed_age_seconds=-0.400000" in result.snapshot.detail
    assert f"trade_time={trade_time.value.isoformat()}" in result.snapshot.detail
    assert (
        f"response_received_at={response_received_at.value.isoformat()}" in result.snapshot.detail
    )
    assert f"observed_at={response_received_at.value.isoformat()}" in result.snapshot.detail
    assert "maximum_future_skew_seconds=0.250000" in result.snapshot.detail


def test_paper_buffers_one_rest_page_and_refuses_overflow():
    from gridlab.runtime.paper_launch import _market_policy

    reconciler = BinanceAggregateTradeReconciler(symbol="BTCUSDT", policy=_market_policy())
    for i in range(1001):
        if i == 1000:
            page = reconciler.snapshot(now=_RECEIVED, monotonic_now=1.0)
            assert page.pending_aggregate_ids == tuple(range(101, 1101))
            assert not page.locally_ready
        event = _aggregate_event(
            101 + i, received_time=_RECEIVED, generation_identity="generation-1"
        )
        reconciler.observe_websocket(event, now=_RECEIVED, monotonic_now=1.0)
    overflow = reconciler.snapshot(now=_RECEIVED, monotonic_now=1.0)
    assert overflow.state == "UNVERIFIED"
    assert not overflow.locally_ready


def test_unreconciled_websocket_aggregate_expires_by_source_age() -> None:
    event = _aggregate_event(
        101,
        received_time=_RECEIVED,
        generation_identity="generation-1",
    )
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    reconciler.observe_websocket(
        event,
        now=_RECEIVED,
        monotonic_now=1.0,
    )

    snapshot = reconciler.snapshot(
        now=DomainTime(_RECEIVED.value + timedelta(seconds=2.1)),
        monotonic_now=1.5,
    )

    assert snapshot.state == "STALE"
    assert snapshot.locally_ready is False
    assert snapshot.pending_aggregate_ids == (101,)


def test_unreconciled_websocket_aggregate_expires_by_deadline() -> None:
    event = _aggregate_event(
        101,
        received_time=_RECEIVED,
        generation_identity="generation-1",
    )
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    reconciler.observe_websocket(
        event,
        now=_RECEIVED,
        monotonic_now=1.0,
    )

    snapshot = reconciler.snapshot(
        now=DomainTime(_RECEIVED.value + timedelta(milliseconds=500)),
        monotonic_now=4.0,
    )

    assert snapshot.state == "UNVERIFIED"
    assert snapshot.locally_ready is False
    assert snapshot.pending_aggregate_ids == (101,)


def test_empty_rest_page_keeps_pending_aggregate_and_inclusive_cursor() -> None:
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=None,
            response_received_at=_RECEIVED,
        ),
        now=_RECEIVED,
        monotonic_now=1.0,
    )
    pending_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    reconciler.observe_websocket(
        _aggregate_event(
            101,
            received_time=pending_at,
            generation_identity="generation-1",
        ),
        now=pending_at,
        monotonic_now=1.1,
    )
    overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=100,
            response_received_at=overlap_at,
        ),
        now=overlap_at,
        monotonic_now=1.2,
    )

    empty_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [],
            requested_from_id=101,
            response_received_at=empty_at,
        ),
        now=empty_at,
        monotonic_now=1.3,
    )

    assert result.snapshot.state == "OBSERVED"
    assert result.snapshot.locally_ready is False
    assert result.snapshot.cursor == 100
    assert result.snapshot.next_from_id == 101
    assert result.snapshot.pending_aggregate_ids == (101,)
    assert result.newly_reconciled == ()


def test_stale_latest_rest_trade_does_not_establish_a_bootstrap_anchor() -> None:
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    stale_at = DomainTime(_RECEIVED.value + timedelta(seconds=3))

    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=None,
            response_received_at=stale_at,
        ),
        now=stale_at,
        monotonic_now=1.0,
    )

    assert result.snapshot.state == "STALE"
    assert result.snapshot.locally_ready is False
    assert result.snapshot.cursor is None
    assert result.snapshot.next_from_id is None


@pytest.mark.parametrize(
    ("trade_age_seconds", "expected_state"),
    [(4.843, "OBSERVED"), (5.0, "OBSERVED"), (5.001, "STALE")],
)
def test_paper_latest_rest_trade_uses_five_second_freshness_boundary(
    trade_age_seconds: float, expected_state: str
) -> None:
    from gridlab.runtime.paper_launch import _market_policy

    now = DomainTime(_RECEIVED.value + timedelta(seconds=trade_age_seconds))
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_market_policy(),
    )

    bootstrap = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [
                _aggregate_rest_row(
                    100,
                    trade_time_ms=int(_RECEIVED.value.timestamp() * 1000),
                )
            ],
            requested_from_id=None,
            response_received_at=_RECEIVED,
        ),
        now=_RECEIVED,
        monotonic_now=1.0,
    )
    assert bootstrap.snapshot.detail == "waiting for inclusive REST bootstrap overlap"

    overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    overlap = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [
                _aggregate_rest_row(
                    100,
                    trade_time_ms=int(_RECEIVED.value.timestamp() * 1000),
                ),
                _aggregate_rest_row(
                    101,
                    trade_time_ms=int(_RECEIVED.value.timestamp() * 1000),
                ),
            ],
            requested_from_id=100,
            response_received_at=overlap_at,
        ),
        now=overlap_at,
        monotonic_now=1.1,
    )
    assert overlap.snapshot.locally_ready

    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [
                _aggregate_rest_row(
                    102,
                    trade_time_ms=int(_RECEIVED.value.timestamp() * 1000),
                )
            ],
            requested_from_id=102,
            response_received_at=now,
        ),
        now=now,
        monotonic_now=2.0 + trade_age_seconds,
    )

    assert result.snapshot.state == expected_state
    assert result.snapshot.locally_ready is (expected_state == "OBSERVED")


def test_recovery_verifies_inclusive_anchor_before_reconciling_later_rows() -> None:
    event = _aggregate_event(
        100,
        received_time=_RECEIVED,
        generation_identity="generation-before-recovery",
    )
    assert event.aggregate_trade is not None
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    recovery_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    recovery = reconciler.begin_recovery(
        event.aggregate_trade,
        now=recovery_at,
        monotonic_now=1.0,
    )
    assert recovery.locally_ready is False
    assert recovery.next_from_id == 100

    response_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100), _aggregate_rest_row(101)],
            requested_from_id=100,
            response_received_at=response_at,
        ),
        now=response_at,
        monotonic_now=1.1,
    )

    assert result.snapshot.state == "OBSERVED"
    assert result.snapshot.locally_ready is True
    assert result.snapshot.cursor == 101
    assert result.snapshot.next_from_id == 102
    assert [
        observation.aggregate_trade.aggregate_id for observation in result.newly_reconciled
    ] == [101]


def test_recovery_after_reconnect_rechecks_last_commit_without_changing_identity() -> None:
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100)],
            requested_from_id=None,
            response_received_at=_RECEIVED,
        ),
        now=_RECEIVED,
        monotonic_now=1.0,
    )
    first_overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    first_run = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(100), _aggregate_rest_row(101)],
            requested_from_id=100,
            response_received_at=first_overlap_at,
        ),
        now=first_overlap_at,
        monotonic_now=1.1,
    )
    assert first_run.snapshot.locally_ready is True
    assert first_run.newly_reconciled[-1].aggregate_trade.aggregate_id == 101
    identity = first_run.snapshot.reconciliation_identity

    recovery_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    recovered = reconciler.begin_recovery(
        first_run.newly_reconciled[-1].aggregate_trade,
        now=recovery_at,
        monotonic_now=1.2,
    )

    assert recovered.reconciliation_identity == identity
    assert recovered.locally_ready is False
    assert recovered.cursor == 101
    assert recovered.next_from_id == 101

    second_overlap_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    second_run = reconciler.apply_rest_page(
        _aggregate_rest_page(
            [_aggregate_rest_row(101), _aggregate_rest_row(102)],
            requested_from_id=101,
            response_received_at=second_overlap_at,
        ),
        now=second_overlap_at,
        monotonic_now=1.3,
    )

    assert second_run.snapshot.locally_ready is True
    assert second_run.snapshot.reconciliation_identity == identity
    assert second_run.snapshot.cursor == 102
    assert [
        observation.aggregate_trade.aggregate_id for observation in second_run.newly_reconciled
    ] == [102]


@pytest.mark.parametrize(
    ("rows", "expected_state"),
    [
        ([_aggregate_rest_row(101)], "UNRECOVERABLE"),
        ([_aggregate_rest_row(100, price="0.00101")], "CONFLICT"),
    ],
)
def test_recovery_rejects_missing_or_contradictory_inclusive_anchor(
    rows: list[dict[str, object]],
    expected_state: str,
) -> None:
    event = _aggregate_event(
        100,
        received_time=_RECEIVED,
        generation_identity="generation-before-recovery",
    )
    assert event.aggregate_trade is not None
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    recovery_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=100))
    reconciler.begin_recovery(
        event.aggregate_trade,
        now=recovery_at,
        monotonic_now=1.0,
    )

    response_at = DomainTime(_RECEIVED.value + timedelta(milliseconds=200))
    result = reconciler.apply_rest_page(
        _aggregate_rest_page(
            rows,
            requested_from_id=100,
            response_received_at=response_at,
        ),
        now=response_at,
        monotonic_now=1.1,
    )

    assert result.snapshot.state == expected_state
    assert result.snapshot.locally_ready is False
    assert result.snapshot.cursor == 100
    assert result.newly_reconciled == ()


def test_aggregate_trade_rejects_inverted_underlying_trade_id_range() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=_aggregate_trade_policy(),
    )
    raw = _combined(
        "btcusdt@aggTrade",
        {
            "e": "aggTrade",
            "E": 1796166000123,
            "s": "BTCUSDT",
            "a": 17,
            "p": "0.00100",
            "q": "2.00",
            "f": 59,
            "l": 58,
            "T": 1796166000000,
            "m": True,
            "M": True,
        },
    )

    with pytest.raises(BinancePublicProtocolError, match="aggregate trade ID range is inverted"):
        normalize_binance_public_message(
            raw,
            config=config,
            received_time=_RECEIVED,
            generation_identity="generation-invalid-range",
        )


def test_aggregate_trade_stream_requires_and_binds_an_explicit_policy() -> None:
    with pytest.raises(ValueError, match="requires an explicit reconciliation policy"):
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            aggregate_trade_stream_enabled=True,
        )

    policy = _aggregate_trade_policy()
    changed = replace(
        policy,
        max_aggregate_event_age_seconds=policy.max_aggregate_event_age_seconds + 0.1,
    )
    assert policy.identity.startswith("sha256:")
    assert _aggregate_trade_policy().identity == policy.identity
    assert changed.identity != policy.identity


def test_aggregate_trade_normalization_uses_explicit_event_age_policy() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=replace(
            _aggregate_trade_policy(),
            max_aggregate_event_age_seconds=0.5,
        ),
    )
    raw = _combined(
        "btcusdt@aggTrade",
        {
            "e": "aggTrade",
            "E": 1796166000123,
            "s": "BTCUSDT",
            "a": 17,
            "p": "0.00100",
            "q": "2.00",
            "f": 55,
            "l": 58,
            "T": 1796165999000,
            "m": True,
            "M": True,
        },
    )

    with pytest.raises(BinancePublicProtocolError, match="T exchange timestamp is stale"):
        normalize_binance_public_message(
            raw,
            config=config,
            received_time=_RECEIVED,
            generation_identity="generation-stale-aggregate",
        )


def test_depth_normalization_uses_explicit_event_age_policy() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=replace(
            _aggregate_trade_policy(),
            max_depth_event_age_seconds=0.05,
        ),
    )
    raw = _combined(
        "btcusdt@depth@100ms",
        {
            "e": "depthUpdate",
            "E": 1796165999900,
            "s": "BTCUSDT",
            "U": 100,
            "u": 103,
            "b": [["0.1000", "3.00"]],
            "a": [["0.2000", "4.00"]],
        },
    )

    with pytest.raises(BinancePublicProtocolError, match="E exchange timestamp is stale"):
        normalize_binance_public_message(
            raw,
            config=config,
            received_time=_RECEIVED,
            generation_identity="generation-stale-depth",
        )


def test_aggregate_trade_rest_page_preserves_provenance_and_allows_id_gaps() -> None:
    payload = [
        {
            "a": 100,
            "p": "0.00100",
            "q": "2.00",
            "f": 200,
            "l": 201,
            "T": 1796166000000,
            "m": True,
            "M": True,
        },
        {
            "a": 102,
            "p": "0.00110",
            "q": "1.50",
            "f": 204,
            "l": 204,
            "T": 1796166001000,
            "m": False,
            "M": True,
        },
    ]
    raw_payload = json.dumps(payload, separators=(",", ":"))
    request_started_at = DomainTime(datetime(2026, 12, 1, 22, 59, 59, tzinfo=timezone.utc))
    page = parse_binance_aggregate_trade_rest_page(
        BinanceHttpResponse(
            status_code=200,
            headers={"X-MBX-USED-WEIGHT-1M": "4"},
            body=raw_payload.encode("utf-8"),
        ),
        symbol="BTCUSDT",
        requested_from_id=100,
        limit=1000,
        request_started_at=request_started_at,
        response_received_at=_RECEIVED,
        request_duration_seconds=0.125,
        max_response_bytes=4096,
    )

    assert page.endpoint == f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/aggTrades"
    assert page.requested_from_id == 100
    assert page.limit == 1000
    assert page.request_started_at == request_started_at
    assert page.response_received_at == _RECEIVED
    assert page.request_duration_seconds == 0.125
    assert page.source_payload == raw_payload
    assert page.source_payload_sha256 == hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()
    assert page.next_from_id == 103
    assert [observation.page_position for observation in page.observations] == [0, 1]
    assert [observation.aggregate_trade.aggregate_id for observation in page.observations] == [
        100,
        102,
    ]
    first = page.observations[0].aggregate_trade
    assert first.source_event_key == "binance-spot:BTCUSDT:aggregate:100"
    assert first.price == "0.00100"
    assert first.quantity == "2.00"
    assert first.is_best_match is True
    assert first.trade_time == DomainTime(datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))
    assert first.received_time == _RECEIVED


def test_aggregate_trade_rest_page_deduplicates_identical_ids_without_inventing_gaps() -> None:
    row = {
        "a": 100,
        "p": "0.00100",
        "q": "2.00",
        "f": 200,
        "l": 201,
        "T": 1796166000000,
        "m": True,
        "M": True,
    }
    raw_payload = json.dumps(
        [row, dict(row), {**row, "a": 103, "f": 204, "l": 204}],
        separators=(",", ":"),
    )
    page = parse_binance_aggregate_trade_rest_page(
        BinanceHttpResponse(status_code=200, headers={}, body=raw_payload.encode("utf-8")),
        symbol="BTCUSDT",
        requested_from_id=100,
        limit=1000,
        request_started_at=DomainTime(datetime(2026, 12, 1, 22, 59, 59, tzinfo=timezone.utc)),
        response_received_at=_RECEIVED,
        request_duration_seconds=0.125,
        max_response_bytes=4096,
    )

    assert [observation.aggregate_trade.aggregate_id for observation in page.observations] == [
        100,
        103,
    ]
    assert [observation.page_position for observation in page.observations] == [0, 2]
    assert page.next_from_id == 104


def test_aggregate_trade_rest_page_rejects_cursor_misses_regressions_and_conflicts() -> None:
    row = {
        "a": 100,
        "p": "0.00100",
        "q": "2.00",
        "f": 200,
        "l": 201,
        "T": 1796166000000,
        "m": True,
        "M": True,
    }
    cases = (
        ([row], 101, "below requested fromId"),
        ([{**row, "a": 101}, row], None, "IDs regress"),
        ([row, {**row, "p": "0.00101"}], 100, "conflicting normalized content"),
    )
    for rows, requested_from_id, message in cases:
        raw_payload = json.dumps(rows, separators=(",", ":"))
        with pytest.raises(BinancePublicProtocolError, match=message):
            parse_binance_aggregate_trade_rest_page(
                BinanceHttpResponse(
                    status_code=200,
                    headers={},
                    body=raw_payload.encode("utf-8"),
                ),
                symbol="BTCUSDT",
                requested_from_id=requested_from_id,
                limit=1000,
                request_started_at=DomainTime(
                    datetime(2026, 12, 1, 22, 59, 59, tzinfo=timezone.utc)
                ),
                response_received_at=_RECEIVED,
                request_duration_seconds=0.125,
                max_response_bytes=4096,
            )


def test_aggregate_trade_rest_page_preserves_rate_limit_response() -> None:
    with pytest.raises(BinancePublicTransportError) as error:
        parse_binance_aggregate_trade_rest_page(
            BinanceHttpResponse(
                status_code=429,
                headers={"Retry-After": "37"},
                body=b'{"code":-1003,"msg":"Too many requests"}',
            ),
            symbol="BTCUSDT",
            requested_from_id=100,
            limit=1000,
            request_started_at=DomainTime(datetime(2026, 12, 1, 22, 59, 59, tzinfo=timezone.utc)),
            response_received_at=_RECEIVED,
            request_duration_seconds=0.125,
            max_response_bytes=4096,
        )

    assert error.value.status_code == 429
    assert error.value.retry_after == "37"
    assert "Retry-After=37" in str(error.value)


class _FakeSession:
    def __init__(self, messages: list[str], *, idle_delay_seconds: float = 0) -> None:
        self.messages = iter(messages)
        self.closed = False
        self.idle_delay_seconds = idle_delay_seconds
        self.idle_waited = False

    def recv(self, timeout: float) -> str | None:
        if self.closed:
            return None
        try:
            return next(self.messages)
        except StopIteration:
            if self.idle_delay_seconds and not self.idle_waited:
                self.idle_waited = True
                time.sleep(self.idle_delay_seconds)
            return None

    def close(self) -> None:
        self.closed = True


class _IdleSession:
    def __init__(self) -> None:
        self._closed = threading.Event()

    def recv(self, timeout: float) -> str | None:
        if self._closed.wait(timeout):
            return None
        raise TimeoutError

    def close(self) -> None:
        self._closed.set()


class _CloseFailureIdleSession(_IdleSession):
    def close(self) -> None:
        super().close()
        raise RuntimeError("synthetic socket-close failure")


class _FakeWebSocketTransport:
    def __init__(self, sessions: list[_FakeSession]) -> None:
        self.sessions = iter(sessions)
        self.urls: list[str] = []

    def connect(self, url: str, *, config: BinancePublicMarketDataConfig) -> _FakeSession:
        self.urls.append(url)
        return next(self.sessions)


class _OverlapSession:
    def __init__(
        self,
        initial_messages: list[str],
        *,
        overlap_gate: threading.Event | None = None,
        overlap_messages: list[str] | None = None,
        close_after_seconds: float | None = None,
    ) -> None:
        self._initial = iter(initial_messages)
        self._overlap_gate = overlap_gate
        self._overlap = iter(overlap_messages or [])
        self._close_after_seconds = close_after_seconds
        self._started = time.monotonic()
        self._closed = threading.Event()
        self._lock = threading.Lock()

    def recv(self, timeout: float) -> str | None:
        if self._closed.is_set():
            return None
        with self._lock:
            try:
                return next(self._initial)
            except StopIteration:
                pass
        if self._overlap_gate is not None and not self._overlap_gate.wait(timeout):
            raise TimeoutError
        with self._lock:
            try:
                return next(self._overlap)
            except StopIteration:
                pass
        if (
            self._close_after_seconds is not None
            and time.monotonic() - self._started >= self._close_after_seconds
        ):
            return None
        if self._closed.wait(timeout):
            return None
        raise TimeoutError

    def close(self) -> None:
        self._closed.set()


class _RotationWebSocketTransport:
    def __init__(
        self,
        sessions: list[_OverlapSession],
        *,
        successor_connected: threading.Event | None = None,
        connection_gates: dict[int, threading.Event] | None = None,
    ) -> None:
        self.sessions = iter(sessions)
        self.urls: list[str] = []
        self.successor_connected = successor_connected or threading.Event()
        self.connection_gates = connection_gates or {}

    def connect(self, url: str, *, config: BinancePublicMarketDataConfig) -> _OverlapSession:
        self.urls.append(url)
        session = next(self.sessions)
        if len(self.urls) == 2:
            threading.Timer(0.05, self.successor_connected.set).start()
        connection_gate = self.connection_gates.get(len(self.urls))
        if connection_gate is not None:
            threading.Timer(0.05, connection_gate.set).start()
        return session


class _FakeDepthRestTransport:
    def __init__(self, last_update_id: int | list[int], *, delay_seconds: float = 0) -> None:
        self.last_update_ids = (
            last_update_id if isinstance(last_update_id, list) else [last_update_id]
        )
        self.delay_seconds = delay_seconds
        self.requests: list[tuple[str, int, float, int]] = []

    def get_depth_snapshot(
        self,
        *,
        symbol: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        self.requests.append((symbol, limit, timeout_seconds, max_response_bytes))
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        last_update_id = self.last_update_ids[
            min(len(self.requests) - 1, len(self.last_update_ids) - 1)
        ]
        payload = json.dumps(
            {
                "lastUpdateId": last_update_id,
                "bids": [["0.1000", "2.00"]],
                "asks": [["0.2000", "3.00"]],
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return BinanceHttpResponse(status_code=200, headers={}, body=payload)


_RECEIVED = DomainTime(datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))


def _trade(trade_id: int, *, price: str = "0.101") -> str:
    return _combined(
        "btcusdt@trade",
        {
            "e": "trade",
            "E": 1796166000123,
            "s": "BTCUSDT",
            "t": trade_id,
            "p": price,
            "q": "1.00",
            "T": 1796166000000,
            "m": False,
        },
    )


def _depth(first_update_id: int, final_update_id: int) -> str:
    return _combined(
        "btcusdt@depth@100ms",
        {
            "e": "depthUpdate",
            "E": 1796166000200,
            "s": "BTCUSDT",
            "U": first_update_id,
            "u": final_update_id,
            "b": [["0.1000", "2.00"]],
            "a": [],
        },
    )


def _bbo(update_id: int, *, bid_price: str = "0.1000") -> str:
    return _combined(
        "btcusdt@bookTicker",
        {
            "u": update_id,
            "s": "BTCUSDT",
            "b": bid_price,
            "B": "2.00",
            "a": "0.2000",
            "A": "3.00",
        },
    )


def _depth_snapshot_record(
    *,
    generation_identity: str = "depth-generation-1",
    last_update_id: int = 100,
    limit: int = 2,
    bids: tuple[tuple[str, str], ...] = (("0.1000", "2.00"), ("0.0900", "4.00")),
    asks: tuple[tuple[str, str], ...] = (("0.2000", "3.00"), ("0.2100", "5.00")),
    received_time: DomainTime = _RECEIVED,
    bridge_status: DepthDecision = DepthDecision.ACCEPT,
) -> BinanceDepthSnapshotRecord:
    source_payload = json.dumps(
        {
            "lastUpdateId": last_update_id,
            "bids": bids,
            "asks": asks,
        },
        separators=(",", ":"),
    )
    snapshot = BinanceDepthSnapshot(
        schema_version="binance-depth-snapshot/v1",
        symbol="BTCUSDT",
        limit=limit,
        last_update_id=last_update_id,
        bids=bids,
        asks=asks,
        received_time=received_time,
        source_payload=source_payload,
        source_payload_sha256=hashlib.sha256(source_payload.encode("utf-8")).hexdigest(),
    )
    return BinanceDepthSnapshotRecord(
        generation_identity=generation_identity,
        snapshot=snapshot,
        bridge_status=bridge_status,
    )


def test_fresh_trade_preserves_distinct_exchange_and_trade_times() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_exchange_event_age_seconds=0.6,
        max_exchange_future_skew_seconds=0.5,
    )
    received = DomainTime(datetime(2026, 12, 1, 23, 0, 0, 500_000, tzinfo=timezone.utc))
    event = normalize_binance_public_message(
        _trade(17),
        config=config,
        received_time=received,
        generation_identity="generation-fresh",
    )

    assert event.exchange_event_time_ms == 1796166000123
    assert event.exchange_trade_time_ms == 1796166000000
    assert event.exchange_event_time_ms != event.exchange_trade_time_ms
    assert event.canonical_event is not None
    assert event.trade is not None
    assert event.canonical_event.event_time == event.trade.trade_time
    assert event.canonical_event.payload["event_time_ms"] == 1796166000123
    assert event.canonical_event.payload["trade_time_ms"] == 1796166000000


@pytest.mark.parametrize(
    ("raw", "max_age", "stale_field"),
    [
        (
            _trade(17).replace('"E":1796166000123', '"E":1796165990000'),
            1.0,
            "E",
        ),
        (_trade(17), 0.4, "T"),
    ],
)
def test_trade_exchange_timestamps_fail_when_either_is_stale(
    raw: str,
    max_age: float,
    stale_field: str,
) -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_exchange_event_age_seconds=max_age,
        max_exchange_future_skew_seconds=0.5,
    )
    received = DomainTime(datetime(2026, 12, 1, 23, 0, 0, 500_000, tzinfo=timezone.utc))

    with pytest.raises(BinancePublicProtocolError, match=f"{stale_field}.*stale"):
        normalize_binance_public_message(
            raw,
            config=config,
            received_time=received,
            generation_identity="generation-stale",
        )


def _capture(
    messages: list[str],
    *,
    config: BinancePublicMarketDataConfig | None = None,
    snapshot_id: int = 100,
    rest: _FakeDepthRestTransport | None = None,
    received_time: DomainTime = _RECEIVED,
) -> list[object]:
    config = config or BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=0)
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=_FakeWebSocketTransport([_FakeSession(messages)]),
        depth_rest_transport=rest or _FakeDepthRestTransport(snapshot_id),
        wall_clock=lambda: received_time,
        generation_identity_factory=lambda: "generation-test",
    )
    return list(connector.records(max_reconnects=0))


def test_connector_emits_closed_kline_with_generation_and_rejects_repeated_identity() -> None:
    raw = _kline()
    conflicting = _kline(close="0.10400")
    records = _capture(
        [
            _combined(
                "btcusdt@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166060100,
                    "s": "BTCUSDT",
                    "U": 101,
                    "u": 101,
                    "b": [],
                    "a": [],
                },
            ),
            _kline(closed=False, close="0.10100"),
            raw,
            raw,
            conflicting,
        ],
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", kline_1m_enabled=True, max_reconnects=0
        ),
        received_time=DomainTime(datetime(2026, 12, 1, 23, 1, 0, 500_000, tzinfo=timezone.utc)),
    )

    events = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent) and record.kind is MarketEventKind.KLINE
    ]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert len(events) == 1, [(item.incident.kind, item.incident.detail) for item in incidents]
    assert events[0].generation_identity == "generation-test"
    assert events[0].closed_kline is not None
    assert any(item.incident.kind == "DUPLICATE_SOURCE_EVENT" for item in incidents)
    assert any(item.incident.kind == "CONFLICTING_SOURCE_EVENT" for item in incidents)


def test_closed_kline_during_depth_bootstrap_follows_snapshot_record() -> None:
    records = _capture(
        [_kline(event_time_ms=1796166000100), _depth(101, 101)],
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            kline_1m_enabled=True,
            max_reconnects=0,
        ),
    )

    snapshot_index = next(
        index
        for index, record in enumerate(records)
        if isinstance(record, BinanceDepthSnapshotRecord)
    )
    kline_index = next(
        index
        for index, record in enumerate(records)
        if isinstance(record, BinancePublicMarketEvent) and record.kind is MarketEventKind.KLINE
    )

    assert snapshot_index < kline_index


def test_snapshot_bridge_is_stream_scoped_and_rejects_no_sequence_comparison() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=0)
    received = DomainTime(datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))
    session = _FakeSession(
        [
            _combined(
                "btcusdt@trade",
                {
                    "e": "trade",
                    "E": 1796166000123,
                    "s": "BTCUSDT",
                    "t": 90000,
                    "p": "0.101",
                    "q": "1.00",
                    "T": 1796166000000,
                    "m": False,
                },
            ),
            _combined(
                "btcusdt@bookTicker",
                {
                    "u": 3,
                    "s": "BTCUSDT",
                    "b": "0.1000",
                    "B": "2.00",
                    "a": "0.2000",
                    "A": "3.00",
                },
            ),
            _combined(
                "btcusdt@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166000200,
                    "s": "BTCUSDT",
                    "U": 90,
                    "u": 99,
                    "b": [],
                    "a": [],
                },
            ),
            _combined(
                "btcusdt@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166000300,
                    "s": "BTCUSDT",
                    "U": 98,
                    "u": 102,
                    "b": [["0.1000", "2.00"]],
                    "a": [],
                },
            ),
            _combined(
                "btcusdt@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166000400,
                    "s": "BTCUSDT",
                    "U": 103,
                    "u": 105,
                    "b": [],
                    "a": [["0.2000", "3.00"]],
                },
            ),
        ]
    )
    websocket = _FakeWebSocketTransport([session])
    rest = _FakeDepthRestTransport(last_update_id=100)
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=websocket,
        depth_rest_transport=rest,
        wall_clock=lambda: received,
        generation_identity_factory=lambda: "generation-1",
    )

    records = list(connector.records(max_reconnects=0))

    snapshot = next(record for record in records if isinstance(record, BinanceDepthSnapshotRecord))
    events = [record for record in records if isinstance(record, BinancePublicMarketEvent)]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    assert snapshot.snapshot.last_update_id == 100
    assert snapshot.bridge_status is DepthDecision.ACCEPT
    expected_snapshot_payload = (
        '{"lastUpdateId":100,"bids":[["0.1000","2.00"]],"asks":[["0.2000","3.00"]]}'
    )
    assert snapshot.snapshot.source_payload == expected_snapshot_payload
    assert (
        snapshot.snapshot.source_payload_sha256
        == hashlib.sha256(expected_snapshot_payload.encode("utf-8")).hexdigest()
    )
    assert [(event.kind, event.source_sequence) for event in events] == [
        (MarketEventKind.TRADE, 90000),
        (MarketEventKind.BBO, 3),
        (MarketEventKind.DEPTH_DIFF, 102),
        (MarketEventKind.DEPTH_DIFF, 105),
    ]
    assert all(event.source_sequence_scope == event.stream_name for event in events)
    assert not any(item.incident.kind == "STALE_DEPTH_BEFORE_SNAPSHOT" for item in incidents)
    assert closed.metrics.snapshot_covered_depth_frames == 1
    assert rest.requests[0][0:2] == ("BTCUSDT", config.depth_snapshot_limit)
    assert websocket.urls == [config.websocket_url]
    assert closed.generation.continuity == "gap"
    assert closed.generation.closure_reason == "WEBSOCKET_DISCONNECTED"
    assert closed.depth_decision is DepthDecision.FAIL


@pytest.mark.parametrize(
    ("tail", "expected_reason", "expected_trades", "expected_fatal"),
    [
        ([_trade(7), _trade(7)], "WEBSOCKET_DISCONNECTED", 1, False),
        (
            [_trade(7), _trade(7, price="0.102")],
            "CONFLICTING_SOURCE_EVENT",
            1,
            True,
        ),
        (
            [_trade(8), _trade(7)],
            "OUT_OF_ORDER_SOURCE_EVENT",
            1,
            True,
        ),
    ],
)
def test_stream_scoped_duplicates_conflicts_and_ordering_are_explicit(
    tail: list[str],
    expected_reason: str,
    expected_trades: int,
    expected_fatal: bool,
) -> None:
    records = _capture([_depth(100, 101), *tail])
    trades = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent) and record.kind is MarketEventKind.TRADE
    ]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))

    assert len(trades) == expected_trades
    assert closed.generation.closure_reason == expected_reason
    if expected_reason != "WEBSOCKET_DISCONNECTED":
        assert closed.depth_decision is DepthDecision.FAIL
    assert any(item.fatal is expected_fatal for item in incidents)
    if expected_reason == "WEBSOCKET_DISCONNECTED":
        assert any(item.incident.kind == "DUPLICATE_SOURCE_EVENT" for item in incidents)


def test_depth_gap_invalidates_generation_instead_of_splicing_updates() -> None:
    records = _capture([_depth(100, 101), _depth(103, 104)])
    depth_events = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent)
        and record.kind is MarketEventKind.DEPTH_DIFF
    ]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))

    assert [event.source_sequence for event in depth_events] == [101]
    assert closed.generation.closure_reason == "DEPTH_SEQUENCE_GAP"
    assert closed.depth_decision is DepthDecision.FAIL
    assert any(
        incident.incident.kind == "DEPTH_SEQUENCE_GAP" and incident.fatal for incident in incidents
    )


def test_snapshot_is_refetched_when_first_depth_update_is_ahead_of_it() -> None:
    rest = _FakeDepthRestTransport([100, 101])
    records = _capture([_depth(102, 103)], rest=rest)
    snapshot = next(record for record in records if isinstance(record, BinanceDepthSnapshotRecord))
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))

    assert len(rest.requests) == 2
    assert snapshot.snapshot.last_update_id == 101
    assert snapshot.bridge_status is DepthDecision.ACCEPT
    assert closed.metrics.retained_events == 1


def test_first_depth_delta_starting_at_snapshot_plus_one_bridges_snapshot() -> None:
    records = _capture([_depth(101, 101)], snapshot_id=100)
    snapshot = next(record for record in records if isinstance(record, BinanceDepthSnapshotRecord))
    depth_events = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent)
        and record.kind is MarketEventKind.DEPTH_DIFF
    ]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))

    assert snapshot.snapshot.last_update_id == 100
    assert snapshot.bridge_status is DepthDecision.ACCEPT
    assert [event.depth_update_range for event in depth_events] == [(101, 101)]
    assert closed.generation.closure_reason == "WEBSOCKET_DISCONNECTED"


def test_depth_book_emits_distinct_bbo_from_bridged_diff_with_exact_levels() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": [["0.1000", "0"], ["0.0950", "1.20"]],
                "a": [],
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()

    snapshot_state = book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )
    result = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert snapshot_state.state is BinanceDepthDerivedBBOState.AWAITING_BRIDGE
    assert snapshot_state.observation is None
    assert result.state is BinanceDepthDerivedBBOState.READY
    assert isinstance(result.observation, DepthDerivedBBOObservation)
    observation = result.observation
    assert observation.source_sequence == 101
    assert observation.symbol == "BTCUSDT"
    assert observation.depth_generation_identity.startswith("sha256:")
    assert observation.transport_generation_identity == generation_identity
    assert observation.snapshot_last_update_id == 100
    assert observation.snapshot_limit == 2
    assert observation.snapshot_identity.startswith("sha256:")
    assert observation.first_update_id == 100
    assert observation.final_update_id == 101
    assert observation.bid_price == "0.0950"
    assert observation.bid_quantity == "1.20"
    assert observation.ask_price == "0.2000"
    assert observation.ask_quantity == "3.00"
    assert observation.bid_coverage_bound == "0.0900"
    assert observation.ask_coverage_bound == "0.2100"
    assert observation.coverage_status == "WITHIN_INITIAL_SNAPSHOT"
    assert observation.derivation_rule_version == "binance-depth-derived-bbo/v1"
    assert observation.source_payload_identity == diff.source_payload_sha256
    assert observation.source_sequence_scope == (
        f"depth-derived:{observation.depth_generation_identity}"
    )
    assert observation.event_time == DomainTime(
        datetime(2026, 12, 1, 23, 0, 0, 200_000, tzinfo=timezone.utc)
    )
    assert observation.received_time == received_time
    assert (
        observation.source_event_key
        != normalize_binance_public_message(
            _bbo(101),
            config=config,
            received_time=received_time,
            generation_identity=generation_identity,
        ).source_event_key
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("bid_price", "NaN"),
        ("bid_quantity", "0"),
        ("bid_price", "0.0800"),
        ("ask_price", "0.2200"),
        ("bid_price", "0.2000"),
    ],
    ids=[
        "non-finite-price",
        "zero-quantity",
        "bid-outside-coverage",
        "ask-outside-coverage",
        "crossed",
    ],
)
def test_depth_derived_bbo_observation_rejects_invalid_quote_levels(
    field: str,
    value: str,
) -> None:
    generation_identity = f"sha256:{'a' * 64}"
    observation = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:BTCUSDT:{generation_identity}:101",
        source_sequence_scope=f"depth-derived:{generation_identity}",
        source_sequence=101,
        symbol="BTCUSDT",
        depth_generation_identity=generation_identity,
        transport_generation_identity="transport-generation-1",
        snapshot_identity=f"sha256:{'b' * 64}",
        snapshot_last_update_id=100,
        snapshot_limit=2,
        first_update_id=100,
        final_update_id=101,
        event_time=DomainTime(_RECEIVED.value),
        received_time=DomainTime(_RECEIVED.value + timedelta(milliseconds=100)),
        bid_price="0.1000",
        bid_quantity="2.00",
        ask_price="0.2000",
        ask_quantity="3.00",
        bid_coverage_bound="0.0900",
        ask_coverage_bound="0.2100",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity="c" * 64,
    )

    with pytest.raises(ValueError):
        replace(observation, **{field: value})


def test_depth_book_deduplicates_an_exact_replayed_diff() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    second_received_time = DomainTime(received_time.value + timedelta(milliseconds=10))
    duplicate_received_time = DomainTime(received_time.value + timedelta(milliseconds=20))
    diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    second_diff = normalize_binance_public_message(
        _depth(101, 102),
        config=config,
        received_time=second_received_time,
        generation_identity=generation_identity,
    )
    duplicate_diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=duplicate_received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    applied = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )
    second = book.apply_diff(
        second_diff,
        now=DomainTime(second_received_time.value + timedelta(milliseconds=100)),
    )
    duplicate = book.apply_diff(
        duplicate_diff,
        now=DomainTime(duplicate_received_time.value + timedelta(milliseconds=100)),
    )

    assert applied.observation is not None
    assert second.observation is not None
    assert duplicate.state is BinanceDepthDerivedBBOState.READY
    assert duplicate.observation is None
    assert duplicate.deduplicated


def test_depth_book_accepts_first_diff_starting_at_snapshot_successor() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    diff = normalize_binance_public_message(
        _depth(101, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.READY
    assert outcome.observation is not None
    assert outcome.observation.first_update_id == 101
    assert outcome.observation.final_update_id == 101


def test_depth_book_fails_closed_for_duplicates_older_than_its_bounded_history() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    first_received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    second_received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=400))
    first = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=first_received_time,
        generation_identity=generation_identity,
    )
    second = normalize_binance_public_message(
        _depth(101, 102),
        config=config,
        received_time=second_received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book(max_dedupe_entries=1)
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=first_received_time,
    )
    book.apply_diff(
        first,
        now=DomainTime(first_received_time.value + timedelta(milliseconds=100)),
    )
    book.apply_diff(
        second,
        now=DomainTime(second_received_time.value + timedelta(milliseconds=100)),
    )

    outcome = book.apply_diff(
        first,
        now=DomainTime(second_received_time.value + timedelta(milliseconds=200)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None
    assert not outcome.deduplicated


def test_depth_book_invalidates_an_unrecognized_stale_diff() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )
    covering_diff = normalize_binance_public_message(
        _depth(100, 102),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book.apply_diff(
        covering_diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )
    unrecognized_stale_diff = normalize_binance_public_message(
        _depth(101, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )

    outcome = book.apply_diff(
        unrecognized_stale_diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


@pytest.mark.parametrize("tamper", ["payload", "source-key", "receive-time"])
def test_depth_book_rejects_mismatched_diff_provenance(tamper: str) -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    parsed = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    if tamper == "payload":
        malformed = replace(parsed, source_payload=f"{parsed.source_payload} ")
    elif tamper == "source-key":
        source_event_key = f"{parsed.stream_name}:update:999"
        malformed_depth = replace(
            parsed.depth_diff,
            source_event_key=source_event_key,
        )
        malformed = replace(
            parsed,
            source_event_key=source_event_key,
            depth_diff=malformed_depth,
        )
    else:
        malformed = replace(
            parsed,
            depth_diff=replace(
                parsed.depth_diff,
                received_time=DomainTime(received_time.value + timedelta(seconds=1)),
            ),
        )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        malformed,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


def test_depth_book_invalidates_a_nonpositive_depth_sequence_range() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    parsed = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    malformed = replace(parsed, depth_update_range=(0, 101))
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        malformed,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


def test_depth_book_invalidates_on_conflicting_reuse_of_an_applied_update_id() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    now = DomainTime(received_time.value + timedelta(milliseconds=100))
    diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    conflicting_diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": [["0.1000", "9.00"]],
                "a": [],
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )
    assert book.apply_diff(diff, now=now).observation is not None

    conflict = book.apply_diff(conflicting_diff, now=now)
    later_diff = normalize_binance_public_message(
        _depth(102, 102),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    after_conflict = book.apply_diff(later_diff, now=now)

    assert conflict.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert conflict.observation is None
    assert after_conflict.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert after_conflict.observation is None


def test_depth_book_emits_after_each_contiguous_diff_when_best_quote_is_unchanged() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    first_received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    second_received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=400))
    first_now = DomainTime(first_received_time.value + timedelta(milliseconds=100))
    second_now = DomainTime(second_received_time.value + timedelta(milliseconds=100))
    first_diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=first_received_time,
        generation_identity=generation_identity,
    )
    second_diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000300,
                "s": "BTCUSDT",
                "U": 101,
                "u": 102,
                "b": [["0.0900", "7.00"]],
                "a": [],
            },
        ),
        config=config,
        received_time=second_received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=first_received_time,
    )

    first = book.apply_diff(first_diff, now=first_now)
    second = book.apply_diff(second_diff, now=second_now)

    assert first.observation is not None
    assert second.observation is not None
    assert first.observation.final_update_id == 101
    assert second.observation.final_update_id == 102
    assert second.observation.bid_price == first.observation.bid_price == "0.1000"
    assert second.observation.bid_quantity == first.observation.bid_quantity == "2.00"
    assert second.observation.ask_price == first.observation.ask_price == "0.2000"
    assert second.observation.ask_quantity == first.observation.ask_quantity == "3.00"
    assert second.observation.event_time == DomainTime(
        datetime(2026, 12, 1, 23, 0, 0, 300_000, tzinfo=timezone.utc)
    )


def test_depth_book_gap_requires_a_new_snapshot_and_bridge() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    now = DomainTime(received_time.value + timedelta(milliseconds=100))
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )
    initial = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    assert book.apply_diff(initial, now=now).observation is not None

    gap = normalize_binance_public_message(
        _depth(103, 103),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    invalidated = book.apply_diff(gap, now=now)
    delayed = normalize_binance_public_message(
        _depth(102, 102),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    after_gap = book.apply_diff(delayed, now=now)
    book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            last_update_id=200,
            received_time=received_time,
        ),
        now=received_time,
    )
    bridge = normalize_binance_public_message(
        _depth(200, 201),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    recovered = book.apply_diff(bridge, now=now)

    assert invalidated.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert invalidated.observation is None
    assert after_gap.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert after_gap.observation is None
    assert recovered.state is BinanceDepthDerivedBBOState.READY
    assert recovered.observation is not None
    assert recovered.observation.final_update_id == 201


def test_depth_book_discards_only_diffs_covered_by_the_snapshot() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    now = DomainTime(received_time.value + timedelta(milliseconds=100))
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )
    first = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    covered = normalize_binance_public_message(
        _depth(99, 100),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    next_diff = normalize_binance_public_message(
        _depth(101, 102),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book.apply_diff(first, now=now)

    snapshot_covered = book.apply_diff(covered, now=now)
    next_result = book.apply_diff(next_diff, now=now)

    assert snapshot_covered.state is BinanceDepthDerivedBBOState.READY
    assert snapshot_covered.observation is None
    assert snapshot_covered.snapshot_covered
    assert next_result.observation is not None
    assert next_result.observation.final_update_id == 102


@pytest.mark.parametrize(
    ("bids", "asks"),
    [
        (
            [["0.1000", "0"], ["0.0900", "0"], ["0.0800", "1.00"]],
            [],
        ),
        (
            [],
            [["0.2000", "0"], ["0.2100", "0"], ["0.2200", "1.00"]],
        ),
        ([["0.1000", "0"], ["0.0900", "0"]], []),
        ([], [["0.2000", "0"], ["0.2100", "0"]]),
    ],
    ids=["bid-crosses-coverage", "ask-crosses-coverage", "bid-exhausted", "ask-exhausted"],
)
def test_depth_book_invalidates_when_known_coverage_is_exhausted(
    bids: list[list[str]],
    asks: list[list[str]],
) -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": bids,
                "a": asks,
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


def test_depth_book_tracks_new_levels_within_an_explicit_fixed_bound(monkeypatch) -> None:
    monkeypatch.setattr(binance_public, "BINANCE_DEPTH_MAX_TRACKED_LEVELS", 3)
    generation_identity = "depth-generation-bounded-levels"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            limit=2,
        ),
        now=_RECEIVED,
    )

    first = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 101,
                "u": 101,
                "b": [["0.1005", "1.00"]],
                "a": [["0.1995", "1.00"]],
            },
        ),
        config=config,
        received_time=DomainTime(_RECEIVED.value + timedelta(milliseconds=300)),
        generation_identity=generation_identity,
    )
    within_bound = book.apply_diff(
        first,
        now=DomainTime(_RECEIVED.value + timedelta(milliseconds=400)),
    )

    second = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000300,
                "s": "BTCUSDT",
                "U": 102,
                "u": 102,
                "b": [["0.1006", "1.00"]],
                "a": [["0.1994", "1.00"]],
            },
        ),
        config=config,
        received_time=DomainTime(_RECEIVED.value + timedelta(milliseconds=400)),
        generation_identity=generation_identity,
    )
    over_bound = book.apply_diff(
        second,
        now=DomainTime(_RECEIVED.value + timedelta(milliseconds=500)),
    )

    assert within_bound.state is BinanceDepthDerivedBBOState.READY
    assert within_bound.observation is not None
    assert within_bound.observation.bid_price == "0.1005"
    assert within_bound.observation.ask_price == "0.1995"
    assert over_bound.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert over_bound.observation is None
    assert over_bound.detail == "depth book exceeded the supported tracked-level bound"


@pytest.mark.parametrize(
    ("policy_changes", "event_time_ms", "receive_offset_ms", "now_offset_ms"),
    [
        ({"max_depth_event_age_seconds": 0.05}, 1796166000200, 300, 400),
        ({"max_depth_receive_age_seconds": 0.05}, 1796166000200, 300, 400),
        ({"max_exchange_future_skew_seconds": 0.05}, 1796166000500, 300, 400),
        ({"max_exchange_future_skew_seconds": 0.05}, 1796166000200, 500, 400),
    ],
    ids=["stale-event-time", "stale-receive-time", "future-event-time", "future-receive-time"],
)
def test_depth_book_rejects_stale_or_future_depth_times(
    policy_changes: dict[str, float],
    event_time_ms: int,
    receive_offset_ms: int,
    now_offset_ms: int,
) -> None:
    generation_identity = "depth-generation-1"
    base_time = _RECEIVED.value
    received_time = DomainTime(base_time + timedelta(milliseconds=receive_offset_ms))
    now = DomainTime(base_time + timedelta(milliseconds=now_offset_ms))
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": event_time_ms,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": [["0.1000", "2.00"]],
                "a": [],
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    policy = replace(_aggregate_trade_policy(), **policy_changes)
    book = _depth_book(policy=policy)
    book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            received_time=received_time,
        ),
        now=received_time,
    )

    outcome = book.apply_diff(diff, now=now)

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


@pytest.mark.parametrize(
    "policy_changes",
    [
        {"max_depth_event_age_seconds": 0.15},
        {"max_depth_receive_age_seconds": 0.05},
    ],
    ids=["event-age-expiry", "receive-age-expiry"],
)
def test_depth_book_freshness_expires_without_a_new_diff(
    policy_changes: dict[str, float],
) -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    initial_now = DomainTime(received_time.value + timedelta(milliseconds=20))
    later_now = DomainTime(received_time.value + timedelta(milliseconds=100))
    diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book(policy=replace(_aggregate_trade_policy(), **policy_changes))
    book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            received_time=received_time,
        ),
        now=received_time,
    )
    assert book.apply_diff(diff, now=initial_now).state is BinanceDepthDerivedBBOState.READY

    expired = book.check_freshness(now=later_now)

    assert expired.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert expired.observation is None


@pytest.mark.parametrize(
    ("snapshot_receive_offset_ms", "now_offset_ms"),
    [(0, 100), (100, 0)],
    ids=["stale-snapshot", "future-snapshot-receive-time"],
)
def test_depth_book_rejects_stale_or_future_snapshot_receive_time(
    snapshot_receive_offset_ms: int,
    now_offset_ms: int,
) -> None:
    generation_identity = "depth-generation-1"
    base_time = _RECEIVED.value
    snapshot_received_time = DomainTime(
        base_time + timedelta(milliseconds=snapshot_receive_offset_ms)
    )
    now = DomainTime(base_time + timedelta(milliseconds=now_offset_ms))
    policy = replace(_aggregate_trade_policy(), max_depth_receive_age_seconds=0.05)
    book = _depth_book(policy=policy)

    outcome = book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            received_time=snapshot_received_time,
        ),
        now=now,
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


@pytest.mark.parametrize(
    "malformed_bids",
    [
        (("0.1000", "NaN"),),
        (("0.1000", "1.00"), ("0.10", "2.00")),
        (("0.1000",),),
    ],
    ids=["non-finite-quantity", "duplicate-price", "malformed-pair"],
)
def test_depth_book_invalidates_on_malformed_depth_levels(
    malformed_bids: tuple[tuple[str, ...], ...],
) -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    parsed = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    malformed = replace(
        parsed,
        depth_diff=replace(parsed.depth_diff, bids=malformed_bids),
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        malformed,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


@pytest.mark.parametrize(
    ("bids", "asks", "limit"),
    [
        (
            (("0.1000", "2.00"), ("0.10", "3.00")),
            (("0.2000", "3.00"), ("0.2100", "5.00")),
            2,
        ),
        (
            (("0.1000", "2.00"), ("0.0900", "0")),
            (("0.2000", "3.00"), ("0.2100", "5.00")),
            2,
        ),
        (
            (("0.1000", "2.00"), ("0.0900", "4.00")),
            (("0.2000", "3.00"), ("0.2100", "5.00")),
            1,
        ),
    ],
    ids=["duplicate-snapshot-price", "zero-snapshot-quantity", "exceeds-requested-limit"],
)
def test_depth_book_rejects_malformed_snapshot_levels(
    bids: tuple[tuple[str, str], ...],
    asks: tuple[tuple[str, str], ...],
    limit: int,
) -> None:
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    book = _depth_book()

    outcome = book.install_snapshot(
        _depth_snapshot_record(
            limit=limit,
            bids=bids,
            asks=asks,
            received_time=received_time,
        ),
        now=received_time,
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


@pytest.mark.parametrize(
    ("additional_levels", "expected_state"),
    [
        (binance_public.BINANCE_DEPTH_MAX_TRACKED_LEVELS - 1, BinanceDepthDerivedBBOState.READY),
        (binance_public.BINANCE_DEPTH_MAX_TRACKED_LEVELS, BinanceDepthDerivedBBOState.INVALIDATED),
    ],
    ids=["exactly-at-bound", "one-over-bound"],
)
def test_depth_book_enforces_the_tracked_level_bound(
    additional_levels: int,
    expected_state: BinanceDepthDerivedBBOState,
) -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    added_levels = [[f"0.{10000 + index:05d}", "1.00"] for index in range(1, additional_levels + 1)]
    diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": added_levels,
                "a": [],
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(
            generation_identity=generation_identity,
            limit=1,
            bids=(("0.1000", "2.00"),),
            asks=(("0.2000", "3.00"),),
            received_time=received_time,
        ),
        now=received_time,
    )

    outcome = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is expected_state
    if expected_state is BinanceDepthDerivedBBOState.INVALIDATED:
        assert outcome.observation is None
        assert outcome.detail == "depth book exceeded the supported tracked-level bound"
    else:
        assert outcome.observation is not None
        assert outcome.observation.bid_price == added_levels[-1][0]


def test_depth_generation_identity_binds_the_freshness_policy() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    now = DomainTime(received_time.value + timedelta(milliseconds=100))
    diff = normalize_binance_public_message(
        _depth(100, 101),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    policy = _aggregate_trade_policy()

    def observe(
        selected_policy: BinanceAggregateTradeReconciliationPolicy,
    ) -> DepthDerivedBBOObservation:
        book = _depth_book(policy=selected_policy)
        book.install_snapshot(
            _depth_snapshot_record(
                generation_identity=generation_identity,
                received_time=received_time,
            ),
            now=received_time,
        )
        observation = book.apply_diff(diff, now=now).observation
        assert observation is not None
        return observation

    first = observe(policy)
    repeat = observe(policy)
    changed = observe(replace(policy, max_depth_event_age_seconds=1.5))

    assert first.depth_generation_identity == repeat.depth_generation_identity
    assert changed.depth_generation_identity != first.depth_generation_identity
    assert changed.source_event_key != first.source_event_key


def test_depth_book_invalidates_a_crossed_or_locked_best_quote() -> None:
    generation_identity = "depth-generation-1"
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT")
    received_time = DomainTime(_RECEIVED.value + timedelta(milliseconds=300))
    diff = normalize_binance_public_message(
        _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": 100,
                "u": 101,
                "b": [["0.2000", "1.00"]],
                "a": [],
            },
        ),
        config=config,
        received_time=received_time,
        generation_identity=generation_identity,
    )
    book = _depth_book()
    book.install_snapshot(
        _depth_snapshot_record(generation_identity=generation_identity),
        now=received_time,
    )

    outcome = book.apply_diff(
        diff,
        now=DomainTime(received_time.value + timedelta(milliseconds=100)),
    )

    assert outcome.state is BinanceDepthDerivedBBOState.INVALIDATED
    assert outcome.observation is None


def test_missing_snapshot_bridge_times_out_and_fails_depth_generation() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        depth_bridge_timeout_seconds=0.01,
        receive_poll_seconds=0.002,
        max_snapshot_attempts=1,
        max_reconnects=0,
    )
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=_FakeWebSocketTransport([_IdleSession()]),  # type: ignore[list-item]
        depth_rest_transport=_FakeDepthRestTransport(100),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-timeout",
    )

    records = list(connector.records(max_reconnects=0))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))

    assert closed.generation.closure_reason == "DEPTH_BRIDGE_TIMEOUT"
    assert closed.depth_decision is DepthDecision.FAIL
    assert any(item.incident.kind == "DEPTH_BRIDGE_TIMEOUT" and item.fatal for item in incidents)


def test_stale_queued_source_frames_fail_closed() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_event_age_seconds=0.005,
        max_reconnects=0,
    )
    records = _capture(
        [_depth(100, 101)],
        config=config,
        rest=_FakeDepthRestTransport(100, delay_seconds=0.03),
    )
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert closed.generation.closure_reason == "STALE_EVENT"
    assert closed.metrics.maximum_queue_age_milliseconds >= 5
    stale = next(
        item for item in incidents
        if item.incident.kind == "STALE_MARKET_EVENT" and item.fatal
    )
    details = dict(part.split("=", 1) for part in stale.incident.detail.split("; "))
    assert float(details["queue_age_ms"]) >= 5
    assert details["limit_ms"] == "5.000"
    assert details["clock_domain"] == "monotonic"
    assert details["phase"] == "depth_snapshot_bridge"
    assert details["stream"] == config.depth_stream_name
    assert stale.incident.event_identity is not None
    assert len(stale.incident.event_identity) == 64
    assert all(character in "0123456789abcdef" for character in stale.incident.event_identity)


def test_stale_snapshot_covered_depth_frame_cannot_establish_a_bridge() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_event_age_seconds=0.005,
        max_reconnects=0,
    )
    records = _capture(
        [_depth(90, 99)],
        config=config,
        rest=_FakeDepthRestTransport(100, delay_seconds=0.03),
    )
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert closed.generation.closure_reason == "DEPTH_BRIDGE_UNAVAILABLE"
    assert closed.metrics.snapshot_covered_depth_frames == 0
    assert any(item.incident.kind == "DEPTH_BRIDGE_UNAVAILABLE" and item.fatal for item in incidents)
    assert not any(isinstance(item, BinancePublicMarketEvent) for item in records)


def test_bounded_frame_queue_reports_backpressure_without_dropping_silently() -> None:
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_buffered_frames=1,
        max_reconnects=0,
    )
    raw_messages = (_trade(1), _trade(2))
    frames = tuple(
        _ReceivedFrame(
            raw_message=raw,
            received_time=_RECEIVED,
            received_monotonic=float(index),
            arrival_order=index,
            byte_count=len(raw.encode("utf-8")),
            payload_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        )
        for index, raw in enumerate(raw_messages, start=1)
    )
    buffer = _FrameBuffer(
        max_frames=config.max_buffered_frames,
        max_bytes=config.max_buffered_bytes,
        max_message_bytes=config.max_message_bytes,
    )

    assert buffer.append(frames[0])
    assert buffer.pop(0, hold_for_replay=True) == frames[0]
    assert not buffer.append(frames[1])
    with pytest.raises(_FrameQueueError) as overflow:
        buffer.snapshot()
    assert overflow.value.failure.kind == "BACKPRESSURE_OVERFLOW"
    assert "held_frames=1" in overflow.value.failure.detail

    observed_frames, maximum_frames, maximum_bytes, queued_bytes, buffered_frames = buffer.stats()
    assert observed_frames == 2
    assert maximum_frames == 1
    assert maximum_bytes == frames[0].byte_count <= config.max_buffered_bytes
    assert queued_bytes == 0
    assert buffered_frames == 1


def test_depth_bootstrap_backpressure_preserves_interleaved_market_events() -> None:
    snapshot_started = threading.Event()

    class PacedSession(_FakeSession):
        def recv(self, timeout: float) -> str | None:
            if not snapshot_started.wait(timeout):
                raise TimeoutError
            time.sleep(0.005)
            return super().recv(timeout)

    class DelayedSnapshotTransport(_FakeDepthRestTransport):
        def get_depth_snapshot(self, **kwargs: object) -> BinanceHttpResponse:
            snapshot_started.set()
            return super().get_depth_snapshot(**kwargs)  # type: ignore[arg-type]

    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        max_buffered_frames=2,
        max_buffered_bytes=256 * 1024,
        receive_poll_seconds=0.002,
        max_reconnects=0,
    )
    non_depth_messages = [
        _trade(1),
        _bbo(1),
        _trade(2),
        _bbo(2),
        _trade(3),
        _bbo(3),
    ]
    messages = [
        non_depth_messages[0],
        non_depth_messages[1],
        non_depth_messages[2],
        _depth(100, 101),
        *non_depth_messages[3:],
    ]
    rest = DelayedSnapshotTransport(100, delay_seconds=0.05)
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=_FakeWebSocketTransport([PacedSession(messages)]),  # type: ignore[list-item]
        depth_rest_transport=rest,  # type: ignore[arg-type]
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-test",
    )
    records = list(connector.records(max_reconnects=0))

    events = [record for record in records if isinstance(record, BinancePublicMarketEvent)]
    delivered_non_depth = [
        (event.kind, event.source_sequence)
        for event in events
        if event.kind in {MarketEventKind.TRADE, MarketEventKind.BBO}
    ]
    depth_events = [event for event in events if event.kind is MarketEventKind.DEPTH_DIFF]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    expected_non_depth = [
        (MarketEventKind.TRADE, 1),
        (MarketEventKind.BBO, 1),
        (MarketEventKind.TRADE, 2),
        (MarketEventKind.BBO, 2),
        (MarketEventKind.TRADE, 3),
        (MarketEventKind.BBO, 3),
    ]
    assert delivered_non_depth == expected_non_depth
    assert len(depth_events) == 1
    assert depth_events[0].depth_update_range == (100, 101)
    assert closed.metrics.maximum_buffered_frames <= config.max_buffered_frames
    assert closed.metrics.maximum_buffered_bytes <= config.max_buffered_bytes
    assert closed.generation.closure_reason != "BACKPRESSURE_OVERFLOW"
    assert not any(item.incident.kind == "BACKPRESSURE_OVERFLOW" for item in incidents)


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("not-json", "MALFORMED_FRAME"),
        (
            _combined(
                "!serverShutdown",
                {"e": "serverShutdown", "E": 1796166000200, "T": 1796166000300},
            ),
            "SERVER_SHUTDOWN",
        ),
    ],
)
def test_malformed_and_server_shutdown_frames_close_the_generation(
    message: str,
    reason: str,
) -> None:
    records = _capture([message])
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert closed.generation.closure_reason == reason
    assert closed.depth_decision is DepthDecision.FAIL
    assert any(item.incident.kind == reason and item.fatal for item in incidents)


def test_socket_close_failure_is_reported_without_masking_original_failure() -> None:
    class CloseFailingSession(_FakeSession):
        def close(self) -> None:
            raise OSError("fixture close failure")

    session = CloseFailingSession(
        [
            _combined(
                "!serverShutdown",
                {"e": "serverShutdown", "E": 1796166000200, "T": 1796166000300},
            )
        ]
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=0),
        websocket_transport=_FakeWebSocketTransport([session]),
        depth_rest_transport=_FakeDepthRestTransport(100),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-close-failure",
    )

    records = list(connector.records(max_reconnects=0))
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert closed.generation.closure_reason == "SERVER_SHUTDOWN"
    assert any(item.incident.kind == "SOCKET_CLOSE_FAILED" and item.fatal for item in incidents)


def test_reader_thread_shutdown_timeout_is_reported() -> None:
    class StuckReaderSession:
        def __init__(self) -> None:
            self.messages = iter([_depth(100, 101)])
            self.blocked = threading.Event()
            self.release = threading.Event()
            self.finished = threading.Event()

        def recv(self, timeout: float) -> str | None:
            try:
                try:
                    return next(self.messages)
                except StopIteration:
                    self.blocked.set()
                    self.release.wait()
                    raise TimeoutError
            finally:
                self.finished.set()

        def close(self) -> None:
            return None

    session = StuckReaderSession()
    stop_event = threading.Event()
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            close_timeout_seconds=0.005,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=_FakeWebSocketTransport([session]),  # type: ignore[list-item]
        depth_rest_transport=_FakeDepthRestTransport(100),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-reader-timeout",
    )
    records: list[object] = []
    runner = threading.Thread(
        target=lambda: records.extend(connector.records(stop_event=stop_event, max_reconnects=0))
    )

    runner.start()
    assert session.blocked.wait(timeout=1)
    stop_event.set()
    runner.join(timeout=1)
    session.release.set()
    assert session.finished.wait(timeout=1)

    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert not runner.is_alive()
    assert closed.generation.closure_reason == "READER_SHUTDOWN_TIMEOUT"
    assert any(item.incident.kind == "READER_SHUTDOWN_TIMEOUT" and item.fatal for item in incidents)


def test_closing_records_early_stops_generation_worker_and_reader() -> None:
    session = _IdleSession()
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            depth_bridge_timeout_seconds=5,
            connection_timeout_seconds=0.1,
            receive_poll_seconds=0.01,
            close_timeout_seconds=0.05,
            max_reconnects=0,
        ),
        websocket_transport=_FakeWebSocketTransport([session]),  # type: ignore[list-item]
        depth_rest_transport=_FakeDepthRestTransport(100),
        generation_identity_factory=lambda: "generation-early-close",
    )
    existing_threads = set(threading.enumerate())
    records = connector.records(max_reconnects=0)

    assert isinstance(next(records), BinanceGenerationStarted)
    records.close()

    deadline = time.monotonic() + 0.7
    while time.monotonic() < deadline:
        remaining = [
            thread
            for thread in threading.enumerate()
            if thread not in existing_threads
            and thread.is_alive()
            and (
                thread.name.startswith("binance-public-generation-worker-")
                or thread.name == "binance-public-BTCUSDT"
            )
        ]
        if not remaining and session._closed.is_set():
            break
        time.sleep(0.01)

    assert session._closed.is_set()
    assert not remaining


def test_closing_records_early_surfaces_socket_close_failure() -> None:
    session = _CloseFailureIdleSession()
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            depth_bridge_timeout_seconds=5,
            connection_timeout_seconds=0.1,
            receive_poll_seconds=0.01,
            close_timeout_seconds=0.05,
            max_reconnects=0,
        ),
        websocket_transport=_FakeWebSocketTransport([session]),  # type: ignore[list-item]
        depth_rest_transport=_FakeDepthRestTransport(100),
        generation_identity_factory=lambda: "generation-early-close-failure",
    )
    records = connector.records(max_reconnects=0)

    assert isinstance(next(records), BinanceGenerationStarted)
    with pytest.raises(RuntimeError, match="SOCKET_CLOSE_FAILED"):
        records.close()

    assert session._closed.is_set()


def test_planned_rotation_proves_stream_scoped_overlap_before_handoff() -> None:
    overlap_gate = threading.Event()
    next_overlap_gate = threading.Event()
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [_depth(100, 101), _trade(1), _bbo(1)],
                overlap_gate=overlap_gate,
                overlap_messages=[_trade(2), _bbo(2), _depth(102, 102)],
            ),
            _OverlapSession(
                [_trade(2), _bbo(2), _depth(102, 102)],
                overlap_gate=next_overlap_gate,
                overlap_messages=[_trade(3), _bbo(3), _depth(103, 103)],
            ),
            _OverlapSession([_trade(3), _bbo(3), _depth(103, 103)]),
        ],
        successor_connected=overlap_gate,
        connection_gates={3: next_overlap_gate},
    )
    rest = _FakeDepthRestTransport([100, 101, 102])
    delays: list[float] = []
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            connection_lifetime_seconds=0.05,
            rotation_overlap_timeout_seconds=0.1,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=rest,
        wall_clock=lambda: _RECEIVED,
        sleeper=delays.append,
        generation_identity_factory=iter(("generation-1", "generation-2", "generation-3")).__next__,
    )

    stop_event = threading.Event()
    records = []
    for record in connector.records(stop_event=stop_event):
        records.append(record)
        if (
            isinstance(record, BinanceGenerationStarted)
            and record.generation.source_identity == "generation-3"
        ):
            stop_event.set()
    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    snapshots = [record for record in records if isinstance(record, BinanceDepthSnapshotRecord)]
    closed = [record for record in records if isinstance(record, BinanceGenerationClosed)]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert [record.generation.source_identity for record in starts] == [
        "generation-1",
        "generation-2",
        "generation-3",
    ]
    assert [record.generation.continuity for record in starts] == [
        "new",
        "proven",
        "proven",
    ]
    assert [record.generation.closure_reason for record in closed] == [
        "PLANNED_ROTATED",
        "PLANNED_ROTATED",
        "STOP_REQUESTED",
    ]
    assert [record.generation.continuity for record in closed] == [
        "new",
        "proven",
        "proven",
    ]
    assert [
        (record.generation_identity, record.snapshot.last_update_id) for record in snapshots
    ] == [
        ("generation-1", 100),
        ("generation-2", 101),
        ("generation-3", 102),
    ]
    assert all(record.bridge_status is DepthDecision.ACCEPT for record in snapshots)
    assert len(incidents) == 2
    assert all(item.incident.kind == "ROTATION_OVERLAP_DEDUPLICATED" for item in incidents)
    assert len(websocket.urls) == 3
    assert delays == []


@pytest.mark.parametrize(
    ("late_trade", "expected_incident", "expected_fatal"),
    [
        (_trade(3), "ROTATION_LATE_DUPLICATE_SUPPRESSED", False),
        (
            _trade(3, price="0.999"),
            "ROTATION_LATE_EVENT_CONTRADICTION",
            True,
        ),
    ],
)
def test_planned_rotation_handles_late_successor_trade_evidence(
    late_trade: str,
    expected_incident: str,
    expected_fatal: bool,
) -> None:
    predecessor_overlap_gate = threading.Event()
    successor_late_gate = threading.Event()
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [_depth(100, 101), _trade(1), _bbo(1)],
                overlap_gate=predecessor_overlap_gate,
                overlap_messages=[
                    _trade(2),
                    _trade(3),
                    _bbo(2),
                    _depth(102, 102),
                ],
            ),
            _OverlapSession(
                [_trade(2), _bbo(2), _depth(102, 102)],
                overlap_gate=successor_late_gate,
                overlap_messages=[late_trade],
            ),
        ],
        successor_connected=predecessor_overlap_gate,
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            connection_lifetime_seconds=0.05,
            rotation_overlap_timeout_seconds=0.2,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport([100, 101]),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=iter(("generation-old", "generation-new")).__next__,
    )
    stop_event = threading.Event()
    records: list[object] = []
    for record in connector.records(stop_event=stop_event, max_reconnects=0):
        records.append(record)
        if (
            isinstance(record, BinanceGenerationClosed)
            and record.generation.source_identity == "generation-old"
        ):
            successor_late_gate.set()
        if (
            isinstance(record, BinanceConnectorIncident)
            and record.incident.kind == expected_incident
        ):
            stop_event.set()
        if (
            isinstance(record, BinancePublicMarketEvent)
            and record.generation_identity == "generation-new"
            and record.kind is MarketEventKind.TRADE
            and record.source_sequence == 3
        ):
            stop_event.set()

    incidents = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == expected_incident
    ]
    assert len(incidents) == 1
    assert incidents[0].fatal is expected_fatal
    assert incidents[0].generation_identity == "generation-new"
    if expected_fatal:
        assert late_trade in incidents[0].incident.detail

    trade_three_events = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent)
        and record.kind is MarketEventKind.TRADE
        and record.source_sequence == 3
    ]
    assert [
        (
            event.generation_identity,
            event.source_event_key,
            event.source_payload,
        )
        for event in trade_three_events
    ] == [
        (
            "generation-old",
            "btcusdt@trade:trade:3",
            _trade(3),
        )
    ]


def test_planned_rotation_fails_closed_for_duplicate_after_overlap_retention_expires() -> None:
    predecessor_overlap_gate = threading.Event()
    successor_late_gate = threading.Event()
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [_depth(100, 101), _trade(1), _bbo(1)],
                overlap_gate=predecessor_overlap_gate,
                overlap_messages=[_trade(2), _trade(3), _bbo(2), _depth(102, 102)],
            ),
            _OverlapSession(
                [_trade(2), _bbo(2), _depth(102, 102)],
                overlap_gate=successor_late_gate,
                overlap_messages=[_trade(3)],
            ),
        ],
        successor_connected=predecessor_overlap_gate,
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            connection_lifetime_seconds=0.5,
            rotation_overlap_timeout_seconds=0.08,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport([100, 101]),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=iter(("generation-old", "generation-new")).__next__,
    )
    stop_event = threading.Event()
    late_gate_timer: threading.Timer | None = None
    records: list[object] = []
    try:
        for record in connector.records(stop_event=stop_event, max_reconnects=0):
            records.append(record)
            if (
                isinstance(record, BinanceGenerationStarted)
                and record.generation.source_identity == "generation-new"
                and late_gate_timer is None
            ):
                late_gate_timer = threading.Timer(0.2, successor_late_gate.set)
                late_gate_timer.daemon = True
                late_gate_timer.start()
            if isinstance(record, BinanceConnectorIncident) and record.incident.kind.startswith(
                "ROTATION_LATE_"
            ):
                stop_event.set()
    finally:
        if late_gate_timer is not None:
            late_gate_timer.cancel()
            late_gate_timer.join(timeout=1)

    expired_duplicate = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == "ROTATION_LATE_EVENT_OUT_OF_ORDER"
    ]
    assert len(expired_duplicate) == 1, [
        record.incident.kind
        if isinstance(record, BinanceConnectorIncident)
        else record.generation.closure_reason
        for record in records
        if isinstance(record, (BinanceConnectorIncident, BinanceGenerationClosed))
    ]
    assert expired_duplicate[0].fatal
    assert _trade(3) in expired_duplicate[0].incident.detail


@pytest.mark.parametrize(
    ("successor_trade", "successor_bbo", "expected_incident"),
    [
        (_trade(2), _bbo(3), "PLANNED_ROTATION_OVERLAP_MISSING"),
        (_trade(2, price="0.999"), _bbo(2), "PLANNED_ROTATION_OVERLAP_CONTRADICTION"),
    ],
)
def test_planned_rotation_fails_closed_without_exact_overlap(
    successor_trade: str,
    successor_bbo: str,
    expected_incident: str,
) -> None:
    overlap_gate = threading.Event()
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [_depth(100, 101), _trade(1), _bbo(1)],
                overlap_gate=overlap_gate,
                overlap_messages=[_trade(2), _bbo(2), _depth(102, 102)],
            ),
            _OverlapSession(
                [successor_trade, successor_bbo, _depth(102, 102)],
                close_after_seconds=0.5,
            ),
        ],
        successor_connected=overlap_gate,
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            connection_lifetime_seconds=0.05,
            rotation_overlap_timeout_seconds=0.08,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport([100, 101]),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=iter(("generation-old", "generation-new")).__next__,
    )

    records = list(connector.records(max_reconnects=0))
    closed = [record for record in records if isinstance(record, BinanceGenerationClosed)]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert {
        record.generation.source_identity: record.generation.closure_reason for record in closed
    } == {
        "generation-old": "PLANNED_ROTATION_FAILED",
        "generation-new": "STOP_REQUESTED",
    }
    assert any(item.incident.kind == expected_incident for item in incidents)
    if expected_incident == "PLANNED_ROTATION_OVERLAP_MISSING":
        assert any("btcusdt@bookTicker" in item.incident.detail for item in incidents)


def test_planned_rotation_does_not_count_preconnection_duplicates_as_overlap() -> None:
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [
                    _depth(100, 101),
                    _trade(1),
                    _bbo(1),
                    _trade(2),
                    _bbo(2),
                    _depth(102, 102),
                ]
            ),
            _OverlapSession([_trade(2), _bbo(2), _depth(102, 102)]),
        ]
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            connection_lifetime_seconds=0.05,
            rotation_overlap_timeout_seconds=0.1,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport([100, 101]),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=iter(("generation-old", "generation-new")).__next__,
    )

    records = list(connector.records())
    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    closed = [record for record in records if isinstance(record, BinanceGenerationClosed)]
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert [record.generation.continuity for record in starts] == ["new", "gap"]
    assert {
        record.generation.source_identity: record.generation.closure_reason for record in closed
    } == {
        "generation-old": "PLANNED_ROTATION_FAILED",
        "generation-new": "STOP_REQUESTED",
    }
    assert any(
        item.incident.kind == "PLANNED_ROTATION_OVERLAP_MISSING"
        and "missing stream scopes:" in item.incident.detail
        for item in incidents
    )


def test_reconnect_starts_a_new_identity_and_requires_a_new_depth_snapshot() -> None:
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=1)
    websocket = _FakeWebSocketTransport(
        [_FakeSession([_depth(100, 101)]), _FakeSession([_depth(100, 101)])]
    )
    rest = _FakeDepthRestTransport(100)
    identities = iter(("generation-1", "generation-2"))
    delays: list[float] = []
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=websocket,
        depth_rest_transport=rest,
        wall_clock=lambda: _RECEIVED,
        sleeper=delays.append,
        generation_identity_factory=lambda: next(identities),
    )

    records = list(connector.records())
    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    snapshots = [record for record in records if isinstance(record, BinanceDepthSnapshotRecord)]
    closed = [record for record in records if isinstance(record, BinanceGenerationClosed)]

    assert [record.generation.source_identity for record in starts] == [
        "generation-1",
        "generation-2",
    ]
    assert starts[1].generation.predecessor_identity == "generation-1"
    assert starts[1].generation.continuity == "gap"
    assert len(snapshots) == len(rest.requests) == 2
    assert [record.snapshot.last_update_id for record in snapshots] == [100, 100]
    assert all(record.generation.continuity == "gap" for record in closed)
    assert delays == [config.reconnect_initial_seconds]


class _FakeHttpResponse:
    def __init__(self, *, url: str, payload: bytes) -> None:
        self.status = 200
        self.headers = {"Content-Type": "application/json"}
        self._url = url
        self._payload = payload

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int) -> bytes:
        return self._payload[:size]

    def geturl(self) -> str:
        return self._url


def test_rest_transport_constructs_only_fixed_public_depth_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b'{"lastUpdateId":100,"bids":[],"asks":[]}'
    resolved_url = f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/depth?symbol=BTCUSDT&limit=100"
    calls: list[tuple[urllib.request.Request, float]] = []

    class FakeOpener:
        def open(self, request: urllib.request.Request, *, timeout: float) -> _FakeHttpResponse:
            calls.append((request, timeout))
            return _FakeHttpResponse(url=resolved_url, payload=payload)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("the default redirect-following opener was used"),
    )
    response = UrllibBinancePublicDepthRestTransport().get_depth_snapshot(
        symbol="BTCUSDT",
        limit=100,
        timeout_seconds=2,
        max_response_bytes=1024,
    )

    request, timeout = calls[0]
    header_names = {name.lower() for name, _ in request.header_items()}
    assert response.status_code == 200
    assert request.full_url == resolved_url
    assert request.get_method() == "GET"
    assert request.data is None
    assert timeout == 2
    assert "accept" in header_names
    assert "authorization" not in header_names
    assert "x-mbx-apikey" not in header_names
    assert "/order" not in request.full_url


def test_aggregate_trades_rest_transport_constructs_fixed_public_get(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"[]"
    resolved_url = (
        f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/aggTrades?symbol=BTCUSDT&fromId=100&limit=1000"
    )
    calls: list[tuple[urllib.request.Request, float]] = []

    class FakeOpener:
        def open(self, request: urllib.request.Request, *, timeout: float) -> _FakeHttpResponse:
            calls.append((request, timeout))
            return _FakeHttpResponse(url=resolved_url, payload=payload)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("the default redirect-following opener was used"),
    )
    response = UrllibBinancePublicAggregateTradesRestTransport().get_aggregate_trades(
        symbol="BTCUSDT",
        from_id=100,
        limit=1000,
        timeout_seconds=2,
        max_response_bytes=1024,
    )

    request, timeout = calls[0]
    header_names = {name.lower() for name, _ in request.header_items()}
    assert response.status_code == 200
    assert request.full_url == resolved_url
    assert request.get_method() == "GET"
    assert request.data is None
    assert timeout == 2
    assert "accept" in header_names
    assert "authorization" not in header_names
    assert "x-mbx-apikey" not in header_names
    assert "/order" not in request.full_url


def test_aggregate_trade_poller_obeys_interval_and_uses_reconciliation_cursor() -> None:
    payload = json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode()
    transport = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(status_code=200, headers={}, body=payload),
            BinanceHttpResponse(status_code=200, headers={}, body=payload),
        ]
    )
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    wall = [_RECEIVED]
    monotonic = [1.0]
    poller = BinanceAggregateTradeRestPoller(
        reconciler=reconciler,
        transport=transport,
        max_response_bytes=4096,
        wall_clock=lambda: wall[0],
        monotonic_clock=lambda: monotonic[0],
    )

    first = poller.poll_once()
    assert first.disposition is BinanceAggregateTradeRestPollDisposition.POLLED
    assert first.rest_page is not None
    assert first.rest_page.source_payload == payload.decode("utf-8")
    assert first.reconciliation is not None
    assert first.reconciliation.snapshot.locally_ready is False
    assert first.reconciliation.snapshot.next_from_id == 100
    assert transport.calls == [
        {
            "symbol": "BTCUSDT",
            "from_id": None,
            "limit": 1000,
            "timeout_seconds": 2.0,
            "max_response_bytes": 4096,
        }
    ]

    monotonic[0] = 1.5
    wall[0] = DomainTime(_RECEIVED.value + timedelta(milliseconds=500))
    deferred = poller.poll_once()
    assert deferred.disposition is BinanceAggregateTradeRestPollDisposition.INTERVAL_NOT_ELAPSED
    assert deferred.reconciliation is None
    assert deferred.next_eligible_monotonic == 2.0
    assert len(transport.calls) == 1

    monotonic[0] = 2.0
    wall[0] = DomainTime(_RECEIVED.value + timedelta(seconds=1))
    overlap = poller.poll_once()
    assert overlap.disposition is BinanceAggregateTradeRestPollDisposition.POLLED
    assert overlap.rest_page is not None
    assert overlap.reconciliation is not None
    assert overlap.reconciliation.snapshot.locally_ready is True
    assert [call["from_id"] for call in transport.calls] == [None, 100]


def test_connector_record_loop_reconciles_aggregate_and_derives_depth_bbo() -> None:
    policy = replace(_aggregate_trade_policy(), rest_poll_interval_seconds=0.005)
    aggregate_responses = [
        BinanceHttpResponse(
            status_code=200,
            headers={},
            body=json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode(),
        ),
        BinanceHttpResponse(
            status_code=200,
            headers={},
            body=json.dumps(
                [_aggregate_rest_row(100), _aggregate_rest_row(101)],
                separators=(",", ":"),
            ).encode(),
        ),
    ]
    aggregate_rest = _FakeAggregateTradesRestTransport(
        aggregate_responses,
        delay_seconds=0.01,
    )
    config = BinancePublicMarketDataConfig(
        symbol="BTCEUR",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
        max_reconnects=0,
    )
    websocket = _FakeWebSocketTransport(
        [
            _FakeSession(
                [
                    _combined(
                        "btceur@depth@100ms",
                        {
                            "e": "depthUpdate",
                            "E": 1796166000200,
                            "s": "BTCEUR",
                            "U": 100,
                            "u": 101,
                            "b": [["0.1000", "2.00"]],
                            "a": [["0.2000", "3.00"]],
                        },
                    ),
                    _combined(
                        "btceur@aggTrade",
                        {
                            "e": "aggTrade",
                            "E": 1796166000123,
                            "s": "BTCEUR",
                            "a": 101,
                            "p": "0.00100",
                            "q": "2.00",
                            "f": 202,
                            "l": 203,
                            "T": 1796166000000,
                            "m": True,
                            "M": True,
                        },
                    ),
                ],
                idle_delay_seconds=0.05,
            )
        ]
    )
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport(100),
        aggregate_trade_rest_transport=aggregate_rest,
        wall_clock=lambda: _RECEIVED,
        monotonic_clock=time.monotonic,
        generation_identity_factory=lambda: "generation-record-loop",
    )

    records = list(connector.records(max_reconnects=0))
    aggregate_observations = [
        record
        for record in records
        if isinstance(
            getattr(record, "observation", None),
            BinanceAggregateTradeRestObservation,
        )
    ]
    depth_observations = [
        record
        for record in records
        if isinstance(getattr(record, "observation", None), DepthDerivedBBOObservation)
    ]

    assert len(aggregate_observations) == 1
    assert aggregate_observations[0].observation.aggregate_trade.aggregate_id == 101
    assert aggregate_observations[0].policy_identity == policy.identity
    assert aggregate_observations[0].generation.source_identity == "generation-record-loop"
    assert len(depth_observations) == 1
    assert depth_observations[0].observation.transport_generation_identity == (
        "generation-record-loop"
    )
    assert depth_observations[0].policy_identity == policy.identity
    assert [call["from_id"] for call in aggregate_rest.calls[:2]] == [None, 100]


def test_connector_emits_bounded_depth_resnapshot_before_bridge_diff() -> None:
    policy = replace(_aggregate_trade_policy(), rest_poll_interval_seconds=0.005)
    aggregate_rest = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode(),
            ),
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    [_aggregate_rest_row(100), _aggregate_rest_row(101)],
                    separators=(",", ":"),
                ).encode(),
            ),
        ],
        delay_seconds=0.01,
    )
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        aggregate_trade_stream_enabled=True,
        aggregate_trade_reconciliation_policy=policy,
        max_depth_snapshot_recoveries=1,
        max_reconnects=0,
    )

    def depth(first: int, final: int, bids: list[list[str]], asks: list[list[str]]) -> str:
        return _combined(
            "btcusdt@depth@100ms",
            {
                "e": "depthUpdate",
                "E": 1796166000200,
                "s": "BTCUSDT",
                "U": first,
                "u": final,
                "b": bids,
                "a": asks,
            },
        )

    messages = [
        depth(100, 101, [["0.1000", "2.00"]], [["0.2000", "3.00"]]),
        depth(102, 102, [["0.1000", "0"]], []),
        _combined(
            "btcusdt@aggTrade",
            {
                "e": "aggTrade",
                "E": 1796166000123,
                "s": "BTCUSDT",
                "a": 101,
                "p": "0.00100",
                "q": "2.00",
                "f": 202,
                "l": 203,
                "T": 1796166000000,
                "m": True,
                "M": True,
            },
        ),
        depth(104, 104, [["0.1000", "2.00"]], []),
    ]
    depth_rest = _FakeDepthRestTransport([100, 103])
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=_FakeWebSocketTransport(
            [_FakeSession(messages, idle_delay_seconds=0.05)]
        ),
        depth_rest_transport=depth_rest,
        aggregate_trade_rest_transport=aggregate_rest,
        wall_clock=lambda: _RECEIVED,
        monotonic_clock=time.monotonic,
        generation_identity_factory=lambda: "generation-depth-resnapshot-record-loop",
    )

    records = list(connector.records(max_reconnects=0))
    snapshots = [item for item in records if isinstance(item, BinanceDepthSnapshotRecord)]
    depth_observations = [
        item
        for item in records
        if isinstance(item, BinanceDepthDerivedBBOObservationRecord)
    ]
    aggregate_observations = [
        item
        for item in records
        if isinstance(
            getattr(item, "observation", None),
            BinanceAggregateTradeRestObservation,
        )
    ]
    bridge_event = next(
        item
        for item in records
        if isinstance(item, BinancePublicMarketEvent)
        and item.source_event_key == "btcusdt@depth@100ms:update:104"
    )
    closed = next(item for item in records if isinstance(item, BinanceGenerationClosed))

    assert [item.snapshot.last_update_id for item in snapshots] == [100, 103]
    assert len(depth_observations) == 2
    assert len(aggregate_observations) == 1
    assert aggregate_observations[0].observation.aggregate_trade.aggregate_id == 101
    assert snapshots[1] is not snapshots[0]
    assert records.index(snapshots[1]) < records.index(bridge_event)
    assert depth_observations[0].observation.depth_generation_identity != (
        depth_observations[1].observation.depth_generation_identity
    )
    assert depth_rest.requests == [
        ("BTCUSDT", 500, 10.0, 2 * 1024 * 1024),
        ("BTCUSDT", 500, 10.0, 2 * 1024 * 1024),
    ]
    assert [call["from_id"] for call in aggregate_rest.calls[:2]] == [None, 100]
    expected_source_bytes = sum(
        len(item.snapshot.source_payload.encode("utf-8")) for item in snapshots
    ) + sum(
        len(item.source_payload.encode("utf-8"))
        for item in records
        if isinstance(item, BinancePublicMarketEvent)
    )
    assert closed.metrics.source_bytes_retained == expected_source_bytes


def test_connector_emits_depth_records_while_aggregate_rest_is_blocked() -> None:
    policy = replace(_aggregate_trade_policy(), rest_poll_interval_seconds=0.005)
    rest_started = threading.Event()
    release_rest = threading.Event()
    stop_event = threading.Event()
    aggregate_rest = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode(),
            ),
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    [_aggregate_rest_row(100), _aggregate_rest_row(101)],
                    separators=(",", ":"),
                ).encode(),
            ),
        ],
        started_event=rest_started,
        release_event=release_rest,
    )
    session = _FakeSession(
        [
            _combined(
                "btceur@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": 1796166000200,
                    "s": "BTCEUR",
                    "U": 100,
                    "u": 101,
                    "b": [["0.1000", "2.00"]],
                    "a": [["0.2000", "3.00"]],
                },
            ),
            _combined(
                "btceur@aggTrade",
                {
                    "e": "aggTrade",
                    "E": 1796166000123,
                    "s": "BTCEUR",
                    **_aggregate_rest_row(101),
                },
            ),
        ],
        idle_delay_seconds=0.1,
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCEUR",
            aggregate_trade_stream_enabled=True,
            aggregate_trade_reconciliation_policy=policy,
            max_reconnects=0,
        ),
        websocket_transport=_FakeWebSocketTransport([session]),
        depth_rest_transport=_FakeDepthRestTransport(100),
        aggregate_trade_rest_transport=aggregate_rest,
        wall_clock=lambda: _RECEIVED,
        monotonic_clock=time.monotonic,
        generation_identity_factory=lambda: "generation-blocked-rest",
    )
    delivered: Queue[object] = Queue()

    def collect_records() -> None:
        try:
            for record in connector.records(
                stop_event=stop_event,
                max_reconnects=0,
            ):
                delivered.put(record)
        except Exception as exc:
            delivered.put(exc)

    reader = threading.Thread(target=collect_records, daemon=True)
    reader.start()
    observed: list[object] = []
    try:
        assert rest_started.wait(timeout=1.0)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                record = delivered.get(timeout=max(0.01, deadline - time.monotonic()))
            except Empty:
                break
            if isinstance(record, Exception):
                raise record
            observed.append(record)
            if isinstance(record, BinanceDepthDerivedBBOObservationRecord):
                break
        assert any(
            isinstance(record, BinancePublicMarketEvent)
            and record.kind is MarketEventKind.DEPTH_DIFF
            for record in observed
        )
        assert any(
            isinstance(record, BinanceDepthDerivedBBOObservationRecord) for record in observed
        )
        assert not release_rest.is_set()
    finally:
        release_rest.set()
        stop_event.set()
        session.close()
        reader.join(timeout=3.0)
    assert not reader.is_alive()


def test_aggregate_reconciliation_fails_closed_before_planned_rotation() -> None:
    policy = replace(_aggregate_trade_policy(), rest_poll_interval_seconds=0.15)
    aggregate_rest = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode(),
            ),
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode(),
            ),
            BinanceHttpResponse(
                status_code=200,
                headers={},
                body=b"[]",
            ),
        ]
    )
    websocket = _RotationWebSocketTransport(
        [
            _OverlapSession(
                [_depth(100, 101), _trade(1), _bbo(1)],
                overlap_gate=threading.Event(),
            )
        ]
    )
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            aggregate_trade_stream_enabled=True,
            aggregate_trade_reconciliation_policy=policy,
            connection_lifetime_seconds=0.4,
            rotation_overlap_timeout_seconds=0.1,
            receive_poll_seconds=0.002,
            max_reconnects=0,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport(100),
        aggregate_trade_rest_transport=aggregate_rest,
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-aggregate-rotation",
    )

    records = list(connector.records(max_reconnects=0))
    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    incidents = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident) and record.fatal
    ]

    assert len(starts) == 1
    assert len(websocket.urls) == 1
    assert [call["from_id"] for call in aggregate_rest.calls[:2]] == [None, 100]
    assert [incident.incident.kind for incident in incidents] == [
        "AGGREGATE_RECONCILIATION_ROTATION_UNSUPPORTED",
    ]


def test_aggregate_reconciliation_fails_closed_on_transport_reconnect() -> None:
    policy = replace(_aggregate_trade_policy(), rest_poll_interval_seconds=0.05)
    anchor = _aggregate_rest_row(100)

    class ReadyAggregateRestTransport:
        def get_aggregate_trades(
            self,
            *,
            symbol: str,
            from_id: int | None,
            limit: int,
            timeout_seconds: float,
            max_response_bytes: int,
        ) -> BinanceHttpResponse:
            rows = [anchor] if from_id in {None, 100} else []
            return BinanceHttpResponse(
                status_code=200,
                headers={},
                body=json.dumps(rows, separators=(",", ":")).encode(),
            )

    market_messages = [
        _depth(100, 101),
        _trade(1),
        *(
            _combined(
                "btcusdt@bookTicker",
                {
                    "u": sequence,
                    "s": "BTCUSDT",
                    "b": "0.1000",
                    "B": "3.00",
                    "a": "0.2000",
                    "A": "4.00",
                },
            )
            for sequence in range(1, 21)
        ),
    ]
    websocket = _FakeWebSocketTransport(
        [
            _FakeSession(market_messages, idle_delay_seconds=0.2),
            _FakeSession([], idle_delay_seconds=0.2),
        ]
    )
    generation_ids = iter(("generation-aggregate-first", "generation-aggregate-second"))
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            aggregate_trade_stream_enabled=True,
            aggregate_trade_reconciliation_policy=policy,
            connection_lifetime_seconds=1.0,
            receive_poll_seconds=0.002,
            reconnect_initial_seconds=0.001,
            reconnect_max_seconds=0.001,
            max_reconnects=1,
        ),
        websocket_transport=websocket,
        depth_rest_transport=_FakeDepthRestTransport(100),
        aggregate_trade_rest_transport=ReadyAggregateRestTransport(),
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=generation_ids.__next__,
    )

    records = list(connector.records(max_reconnects=1))
    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    incidents = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident) and record.fatal
    ]

    assert [record.generation.source_identity for record in starts] == [
        "generation-aggregate-first",
        "generation-aggregate-second",
    ]
    assert "AGGREGATE_RECONCILIATION_RECONNECT_UNSUPPORTED" in {
        incident.incident.kind for incident in incidents
    }


def test_aggregate_trade_poller_enforces_weight_budget_without_retrying() -> None:
    policy = replace(_aggregate_trade_policy(), rest_weight_budget_per_minute=4)
    payload = json.dumps([_aggregate_rest_row(100)], separators=(",", ":")).encode()
    transport = _FakeAggregateTradesRestTransport(
        [BinanceHttpResponse(status_code=200, headers={}, body=payload)]
    )
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=policy,
    )
    wall = [_RECEIVED]
    monotonic = [1.0]
    poller = BinanceAggregateTradeRestPoller(
        reconciler=reconciler,
        transport=transport,
        max_response_bytes=4096,
        wall_clock=lambda: wall[0],
        monotonic_clock=lambda: monotonic[0],
    )

    first = poller.poll_once()
    assert first.disposition is BinanceAggregateTradeRestPollDisposition.POLLED
    monotonic[0] = 2.0
    wall[0] = DomainTime(_RECEIVED.value + timedelta(seconds=1))
    deferred = poller.poll_once()

    assert deferred.disposition is BinanceAggregateTradeRestPollDisposition.WEIGHT_BUDGET_EXHAUSTED
    assert deferred.reconciliation is None
    assert deferred.next_eligible_monotonic == 61.0
    assert len(transport.calls) == 1


def test_aggregate_trade_poller_does_not_retry_rate_limited_responses() -> None:
    transport = _FakeAggregateTradesRestTransport(
        [
            BinanceHttpResponse(
                status_code=429,
                headers={"Retry-After": "17"},
                body=b'{"code":-1003,"msg":"Too many requests"}',
            )
        ]
    )
    reconciler = BinanceAggregateTradeReconciler(
        symbol="BTCUSDT",
        policy=_aggregate_trade_policy(),
    )
    monotonic = [1.0]
    poller = BinanceAggregateTradeRestPoller(
        reconciler=reconciler,
        transport=transport,
        max_response_bytes=4096,
        wall_clock=lambda: _RECEIVED,
        monotonic_clock=lambda: monotonic[0],
    )

    with pytest.raises(BinancePublicTransportError, match="Retry-After=17"):
        poller.poll_once()

    monotonic[0] = 20.0
    with pytest.raises(BinancePublicTransportError, match="Retry-After=17"):
        poller.poll_once()

    assert len(transport.calls) == 1


def test_rest_transport_rejects_same_host_redirect_before_following_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target_url = f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/depth?symbol=ETHUSDT&limit=100"
    contacted: list[str] = []

    class RedirectingOpener:
        def __init__(self, handler: urllib.request.HTTPRedirectHandler) -> None:
            self.handler = handler

        def open(self, request: urllib.request.Request, *, timeout: float) -> object:
            contacted.append(request.full_url)
            redirected = self.handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {"Location": target_url},
                target_url,
            )
            if redirected is not None:
                contacted.append(redirected.full_url)
                raise AssertionError("redirect target should not be contacted")
            raise AssertionError("redirect should be refused explicitly")

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *handlers: RedirectingOpener(handlers[0]),
    )
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("the default redirect-following opener was used"),
    )

    with pytest.raises(BinancePublicTransportError, match="redirect"):
        UrllibBinancePublicDepthRestTransport().get_depth_snapshot(
            symbol="BTCUSDT",
            limit=100,
            timeout_seconds=2,
            max_response_bytes=1024,
        )
    assert contacted == [f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/depth?symbol=BTCUSDT&limit=100"]
    assert target_url not in contacted


@pytest.mark.parametrize(("status_code", "reason"), [(418, "ban"), (429, "rate limit")])
def test_websocket_transport_preserves_handshake_throttle_response(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    reason: str,
) -> None:
    import websockets.sync.client as websocket_client

    retry_after = "37"

    class Response:
        def __init__(self) -> None:
            self.status_code = status_code
            self.headers = {"Retry-After": retry_after}

    class HandshakeFailure(Exception):
        def __init__(self, message: str) -> None:
            super().__init__(message)
            self.response = Response()

    monkeypatch.setattr(
        websocket_client,
        "connect",
        lambda *args, **kwargs: (_ for _ in ()).throw(HandshakeFailure(reason)),
    )

    with pytest.raises(BinancePublicTransportError) as error:
        WebsocketsBinancePublicTransport().connect(
            "wss://data-stream.binance.vision/stream?streams=btcusdt%40trade",
            config=BinancePublicMarketDataConfig(symbol="BTCUSDT"),
        )

    assert error.value.status_code == status_code
    assert error.value.retry_after == retry_after
    assert "Retry-After=37" in str(error.value)


@pytest.mark.parametrize(
    ("status_code", "expected_reason"),
    [(418, "WEBSOCKET_BAN"), (429, "WEBSOCKET_RATE_LIMIT")],
)
def test_websocket_handshake_throttle_does_not_trigger_reconnect(
    status_code: int,
    expected_reason: str,
) -> None:
    class RateLimitedWebSocket:
        calls = 0

        def connect(self, url: str, *, config: BinancePublicMarketDataConfig) -> _FakeSession:
            self.calls += 1
            raise BinancePublicTransportError(
                f"WebSocket handshake HTTP {status_code}; Retry-After=37 seconds",
                status_code=status_code,
                retry_after="37",
            )

    websocket = RateLimitedWebSocket()
    delays: list[float] = []
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=3),
        websocket_transport=websocket,  # type: ignore[arg-type]
        depth_rest_transport=_FakeDepthRestTransport(100),
        wall_clock=lambda: _RECEIVED,
        sleeper=delays.append,
        generation_identity_factory=lambda: "generation-throttled",
    )

    records = list(connector.records())
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert websocket.calls == 1
    assert delays == []
    assert closed.generation.closure_reason == expected_reason
    assert any("Retry-After=37" in record.incident.detail for record in incidents)


def test_rate_limited_public_depth_request_does_not_trigger_reconnect_storm() -> None:
    class RateLimitedRest:
        requests = 0

        def get_depth_snapshot(self, **kwargs: object) -> BinanceHttpResponse:
            self.requests += 1
            return BinanceHttpResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                body=b'{"code":-1003,"msg":"Too many requests"}',
            )

    rest = RateLimitedRest()
    websocket = _FakeWebSocketTransport([_IdleSession()])  # type: ignore[list-item]
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=3),
        websocket_transport=websocket,
        depth_rest_transport=rest,  # type: ignore[arg-type]
        wall_clock=lambda: _RECEIVED,
        generation_identity_factory=lambda: "generation-limited",
    )

    records = list(connector.records())
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [record for record in records if isinstance(record, BinanceConnectorIncident)]

    assert rest.requests == 1
    assert len(websocket.urls) == 1
    assert closed.generation.closure_reason == "DEPTH_REST_RATE_LIMIT"
    assert closed.depth_decision is DepthDecision.FAIL
    assert any("Retry-After=60 seconds" in item.incident.detail for item in incidents)
