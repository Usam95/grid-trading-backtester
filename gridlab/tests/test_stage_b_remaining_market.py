from __future__ import annotations

from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
import json
import threading
import time

import pytest

from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import (
    BinanceCaptureMetrics,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinanceHttpResponse,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataEnvironment,
    normalize_binance_public_message,
    parse_binance_public_klines_rest_page,
)
from gridlab.runtime.market_data import CaptureQuality, DepthDecision, MarketDataGeneration
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignIO
from gridlab.runtime.testnet_private_api import TestnetRestEvidence
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_transport import TestnetStreamTransportError


def _at() -> DomainTime:
    return DomainTime(datetime(2026, 12, 12, tzinfo=timezone.utc))


class _Rest:
    @staticmethod
    def _receipt(path: str, body: object) -> TestnetRestEvidence:
        return TestnetRestEvidence("GET", path, body, "{}", _at(), 200)

    def account(self):
        return self._receipt("/api/v3/account", {
            "uid": 90210, "accountType": "SPOT", "updateTime": 100,
            "balances": [{"asset": "USDT", "free": "100.00000000", "locked": "0.00000000"}],
        })

    def open_orders(self):
        return self._receipt("/api/v3/openOrders", [])

    def exchange_info(self, *, symbol: str | None = None):
        return self._receipt("/api/v3/exchangeInfo", {"symbols": [{
            "symbol": symbol or "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True,
            "orderTypes": ["LIMIT_MAKER"], "permissions": ["SPOT"],
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01", "minPrice": "0.01", "maxPrice": "0"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "0"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
            ],
        }]})

    def server_time(self):
        return self._receipt("/api/v3/time", {"serverTime": int(_at().value.timestamp() * 1000)})

    def my_trades(self, *, symbol: str, **_kwargs):
        return self._receipt("/api/v3/myTrades", [])


class _BlockingConnection:
    def __init__(self) -> None:
        self.closed = threading.Event()

    def receive(self):
        if self.closed.wait(2.0):
            raise TestnetStreamTransportError("fixture closed")
        raise TimeoutError

    def close(self):
        self.closed.set()


class _PrivateClient:
    def connect(self):
        return _BlockingConnection()


def _profile() -> TestnetGridProfile:
    return TestnetGridProfile(
        grid_id="btc", symbol="BTCUSDT", allocation_id="btc-allocation",
        allocated_quote=ExactDecimal.parse("100", kind="quote_quantity"),
        level_count_including_bounds=5, spacing=Spacing.ARITHMETIC,
        principal_quote=ExactDecimal.parse("20", kind="quote_quantity"),
        fee_reserve_quote=ExactDecimal.parse("1", kind="quote_quantity"),
        local_max_open_buy_notional=ExactDecimal.parse("25", kind="quote_quantity"),
        candle_interval="1m",
    )


def _generation(index: int, predecessor: str | None = None, *, reason: str | None = None):
    return MarketDataGeneration(
        schema_version="market-data-generation/v1", source_name="fixture",
        endpoint="wss://fixture", subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=f"fixture-generation-{index}", predecessor_identity=predecessor,
        continuity="new" if predecessor is None else "gap", closure_reason=reason,
        started_at=_at(), ended_at=_at() if reason is not None else None,
    )


def _quote(generation: str, *, received_at: DomainTime, sequence: int):
    payload = json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {"u": sequence, "s": "BTCUSDT", "b": "100.00", "B": "1.0", "a": "100.01", "A": "1.0"},
    }, separators=(",", ":"))
    event = normalize_binance_public_message(
        payload,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=received_at, generation_identity=generation,
    )
    assert event is not None
    return event


def _close_record(generation: MarketDataGeneration):
    return BinanceGenerationClosed(
        generation, DepthDecision.FAIL, CaptureQuality.FAILED,
        BinanceCaptureMetrics(0, 0, 0, 0, 0, 0, 0, 0),
    )


def _open_io(monkeypatch, records, *, wait_after_records: bool = False, complete_reads: bool = False):
    import gridlab.runtime.binance_public as public_market
    import gridlab.runtime.testnet_campaign_venue as venue

    class _Connector:
        def __init__(self, _config, **_kwargs):
            pass

        def records(self, *, stop_event, max_reconnects):
            yield from records
            if wait_after_records:
                stop_event.wait(3.0)

    monkeypatch.setattr(public_market, "BinancePublicMarketDataConnector", _Connector)

    def start_read(work):
        future = Future()
        if complete_reads:
            try:
                future.set_result(work())
            except Exception as error:
                future.set_exception(error)
        return future

    monkeypatch.setattr(venue, "_start_testnet_read_task", start_read)
    return TestnetCampaignIO(
        profiles=(_profile(),), credential=BinanceTestnetCredential("key", "secret", "test-version"),
        rest_api_factory=lambda _credential: _Rest(), private_stream_factory=lambda _credential: _PrivateClient(),
        private_max_reconnects=0,
    )


def _rest_window(generation: str):
    cutoff_ms = int(_at().value.timestamp() * 1000)
    last_open = (cutoff_ms // 60_000 - 1) * 60_000
    rows = []
    for offset in range(5, -1, -1):
        opened = last_open - offset * 60_000
        rows.append([
            opened, "100.00", "101.00", "99.00", "100.50", "2.0", opened + 59_999,
            "200.0", 2, "1.0", "100.0", "0",
        ])
    config = BinancePublicMarketDataConfig(
        symbol="BTCUSDT", kline_1m_enabled=True,
        market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
    )
    return parse_binance_public_klines_rest_page(
        BinanceHttpResponse(200, {}, json.dumps(rows).encode()),
        config=config, received_time=_at(), venue_server_time_ms=cutoff_ms,
        generation_identity=generation,
    )


def test_campaign_io_routes_real_pump_handoff_and_isolates_delayed_old_generation(monkeypatch):
    first = _generation(0)
    second = _generation(1, first.source_identity)
    delayed_old = _quote(
        first.source_identity, received_at=DomainTime(_at().value + timedelta(milliseconds=100)), sequence=99,
    )
    current = _quote(
        second.source_identity, received_at=DomainTime(_at().value - timedelta(milliseconds=100)), sequence=1,
    )
    records = (
        BinanceGenerationStarted(first),
        _quote(first.source_identity, received_at=_at(), sequence=2),
        _close_record(_generation(0, reason="WEBSOCKET_CLOSED")),
        BinanceGenerationStarted(second),
        delayed_old,
        current,
    )
    io = _open_io(monkeypatch, records, wait_after_records=True)
    try:
        pump = io.grids["btc"]._pump
        deadline = time.monotonic() + 1.0
        while pump.queue_depth_frames < len(records) and time.monotonic() < deadline:
            time.sleep(.005)
        assert pump.queue_depth_frames == len(records)

        io.poll()

        grid = io.grids["btc"]
        assert grid.generation == second.source_identity
        assert grid.last_quote_event is current
        assert grid.market_feed_diagnostic["generation_identity"] == second.source_identity
        assert grid.market_feed_diagnostic["source_sequence"] == 1
        events = io.drain_market_events(maximum=32)
        assert [event.kind for event in events].count("generation_started") == 2
        assert [event.kind for event in events].count("generation_closed") == 1
    finally:
        io.close()


def test_campaign_io_recovers_market_inputs_after_transient_generation_closure(monkeypatch):
    from gridlab.runtime.testnet_application import TestnetKlineBootstrap

    first = _generation(0)
    second = _generation(1, first.source_identity)
    records = (
        BinanceGenerationStarted(first),
        _close_record(_generation(0, reason="WEBSOCKET_CLOSED")),
        BinanceGenerationStarted(second),
        _quote(second.source_identity, received_at=_at(), sequence=2),
    )
    monkeypatch.setattr(
        TestnetKlineBootstrap, "fetch_initial_window",
        lambda _self, *, generation_identity, received_at, venue_server_time_ms: _rest_window(generation_identity),
    )
    io = _open_io(monkeypatch, records, wait_after_records=True, complete_reads=True)
    try:
        pump = io.grids["btc"]._pump
        deadline = time.monotonic() + 1.0
        while pump.queue_depth_frames < len(records) and time.monotonic() < deadline:
            time.sleep(.005)
        assert pump.queue_depth_frames == len(records)

        io.poll()
        assert io.grids["btc"].generation == second.source_identity
        assert io.grids["btc"].last_quote_event is not None
        io.poll()

        proposal = io.grids["btc"].proposal_inputs(_at())
        assert proposal.refusal_reason is None
        assert proposal.candles is not None
        assert proposal.candles.generation_identity == second.source_identity
        assert proposal.best_bid_offer is not None
        events = io.drain_market_events(maximum=32)
        assert any(event.kind == "generation_closed" for event in events)
        assert any(event.kind == "kline_window_admitted" for event in events)
    finally:
        io.close()


def test_campaign_io_recovers_through_repeated_generations_then_reports_exhaustion(monkeypatch):
    records = []
    prior = None
    for index in range(33):
        generation = _generation(index, prior)
        records.extend((BinanceGenerationStarted(generation), _close_record(
            _generation(index, prior, reason="WEBSOCKET_CLOSED")
        )))
        prior = generation.source_identity
    io = _open_io(monkeypatch, tuple(records))
    try:
        pump = io.grids["btc"]._pump
        pump._thread.join(timeout=2.0)
        assert not pump._thread.is_alive()

        for _ in range(4):
            io.poll()

        grid = io.grids["btc"]
        assert grid.problem == "public_reconnect_budget_exhausted"
        assert grid.generation == ""
        assert grid.proposal_inputs(_at()).best_bid_offer is None
        events = io.drain_market_events(maximum=256)
        started = [event for event in events if event.kind == "generation_started"]
        closed = [event for event in events if event.kind == "generation_closed"]
        incidents = [event for event in events if event.kind == "connector_incident"]
        assert len(started) == len(closed) == 33
        assert len({event.generation_identity for event in started}) == 33
        assert len(incidents) == 1
        assert "32 retries (limit 32)" in incidents[0].reason
    finally:
        io.close()


def test_campaign_io_market_event_overflow_is_fatal_and_never_resumes(monkeypatch):
    first, second = _generation(0), _generation(1)
    records = (BinanceGenerationStarted(first), BinanceGenerationStarted(second))
    io = _open_io(monkeypatch, records, wait_after_records=True)
    try:
        io._market_events.maxsize = 1
        pump = io.grids["btc"]._pump
        deadline = time.monotonic() + 1.0
        while pump.queue_depth_frames < len(records) and time.monotonic() < deadline:
            time.sleep(.005)
        assert pump.queue_depth_frames == len(records)

        with pytest.raises(RuntimeError, match="market evidence queue overflowed"):
            io.poll()

        grid = io.grids["btc"]
        assert grid.problem == "market_evidence_backpressure"
        assert io._market_event_overflow
        with pytest.raises(RuntimeError, match="market evidence queue overflowed"):
            io.poll()
    finally:
        io.close()


def test_real_market_pump_stop_interrupts_producer_blocked_by_full_handoff(monkeypatch):
    import gridlab.runtime.binance_public as public_market
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, _TestnetMarketRecordPump

    class _Connector:
        def __init__(self, _config, **_kwargs):
            pass

        def records(self, *, stop_event, max_reconnects):
            yield from range(1000)

    monkeypatch.setattr(public_market, "BinancePublicMarketDataConnector", _Connector)
    pump = _TestnetMarketRecordPump(TestnetApplicationConfig(symbol="BTCUSDT", base_asset="BTC"))
    try:
        deadline = time.monotonic() + 2.0
        while pump.queue_depth_frames < 256 and time.monotonic() < deadline:
            time.sleep(.005)
        assert pump.queue_depth_frames == 256
        assert pump._thread.is_alive()  # producer is blocked by finite backpressure

        started = time.monotonic()
        pump.close()

        assert time.monotonic() - started < 1.0
        assert not pump._thread.is_alive()
        retained = [pump._queue.get_nowait()[0] for _ in range(pump.queue_depth_frames)]
        assert retained == list(range(256))
    finally:
        if pump._thread.is_alive():
            pump.close()
