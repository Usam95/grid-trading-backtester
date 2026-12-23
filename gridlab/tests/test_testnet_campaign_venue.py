from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_campaign_venue import (
    TestnetCampaignIO, TestnetCampaignPrivatePump, _CampaignPrivateConnection, _CancellationOnlyAdapter,
    _validate_campaign_route_authorization, _validate_preview_rule_evidence,
    _validate_profiles,
)
from gridlab.runtime.testnet_private_api import TestnetRestEvidence
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_transport import TestnetStreamTransportError
from gridlab.runtime.testnet_user_stream import TestnetStreamIdle, TestnetUserDataStreamConfig, TestnetUserDataStreamConnection
from gridlab.runtime.binance_public import (
    BinanceCaptureMetrics, BinanceGenerationClosed, BinanceHttpResponse, BinancePublicMarketDataConfig,
    BinancePublicMarketDataEnvironment,
    normalize_binance_public_message, parse_binance_public_klines_rest_page,
)
from gridlab.runtime.market_data import CaptureQuality, DepthDecision, MarketDataGeneration


def _at() -> DomainTime:
    return DomainTime(datetime(2026, 12, 12, tzinfo=timezone.utc))


def _profile(grid_id: str = "btc", symbol: str = "BTCUSDT", allocation: str = "btc-allocation"):
    return TestnetGridProfile(
        grid_id=grid_id, symbol=symbol, allocation_id=allocation,
        allocated_quote=ExactDecimal.parse("100", kind="quote_quantity"),
        level_count_including_bounds=5, spacing=Spacing.ARITHMETIC,
        principal_quote=ExactDecimal.parse("20", kind="quote_quantity"),
        fee_reserve_quote=ExactDecimal.parse("1", kind="quote_quantity"),
        local_max_open_buy_notional=ExactDecimal.parse("25", kind="quote_quantity"),
        candle_interval="1m",
    )


class _Rest:
    def __init__(self) -> None:
        self.calls: list[str] = []

    @staticmethod
    def _receipt(path: str, body: object) -> TestnetRestEvidence:
        return TestnetRestEvidence("GET", path, body, "{}", _at(), 200)

    def account(self):
        self.calls.append("account")
        return self._receipt("/api/v3/account", {
            "uid": 90210, "accountType": "SPOT", "updateTime": 100,
            "balances": [{"asset": "USDT", "free": "100.00000000", "locked": "0.00000000"}],
        })

    def open_orders(self):
        self.calls.append("openOrders")
        return self._receipt("/api/v3/openOrders", [])

    def exchange_info(self, *, symbol: str | None = None):
        self.calls.append(f"exchangeInfo:{symbol}" if symbol else "exchangeInfo")
        return self._receipt("/api/v3/exchangeInfo", {"symbols": [{
            "symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True,
            "orderTypes": ["LIMIT_MAKER"], "permissions": ["SPOT"],
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01", "minPrice": "0.01", "maxPrice": "0"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "0"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
            ],
        }]})

    def server_time(self):
        self.calls.append("time")
        return self._receipt("/api/v3/time", {"serverTime": int(_at().value.timestamp() * 1000)})

    def my_trades(self, *, symbol: str, **_kwargs):
        self.calls.append(f"myTrades:{symbol}")
        return self._receipt("/api/v3/myTrades", [])


class _Connection:
    def __init__(self) -> None:
        self.closed = threading.Event()

    def receive(self):
        if self.closed.wait(0.01):
            raise TestnetStreamTransportError("fake stream closed")
        raise TestnetStreamTransportError("fake stream interrupted")

    def close(self):
        self.closed.set()


class _PrivateClient:
    def connect(self):
        return _Connection()


def test_campaign_private_overload_preserves_prefix_before_terminal_failure(monkeypatch):
    from gridlab.runtime.testnet_campaign_venue import (
        TestnetUserDataStreamSupervisor, TestnetUserStreamInterrupted,
    )

    saturated = threading.Event()
    def frames(self):
        for index in range(1025):
            if index == 256:
                saturated.set()
            yield SimpleNamespace(received_at=_at(), event={"sequence": index})
        raise RuntimeError("interrupted fixture")

    monkeypatch.setattr(TestnetUserDataStreamSupervisor, "frames", frames)
    pump = TestnetCampaignPrivatePump(
        credential=object(), rest=object(), clock=_at, symbols=("BTCUSDT",),
        trade_cursors={"BTCUSDT": -1}, client_factory=lambda _credential: SimpleNamespace(),
    )
    try:
        assert saturated.wait(2)
        assert pump._queue.full()
        observed = []
        deadline = time.monotonic() + 5
        while len(observed) < 1024:
            while not pump._queue.full() and time.monotonic() < deadline:
                time.sleep(.005)
            assert pump._queue.full()
            batch = pump.drain()
            assert len(batch) == 256
            assert pump.gap_open
            observed.extend(item.event["sequence"] for item in batch)
        pump._thread.join(timeout=1)
        observed.extend(item.event["sequence"] for item in pump.drain())
        assert observed == list(range(1025))
        assert pump.gap_open
        with pytest.raises(TestnetUserStreamInterrupted):
            pump.drain()
    finally:
        pump.close()


@pytest.mark.parametrize("seal", [False, True])
def test_private_pump_close_does_not_reconnect_after_closing_blocked_receive(seal):
    class _BlockingConnection:
        def __init__(self) -> None:
            self.closed = threading.Event()
            self.receiving = threading.Event()

        def receive(self):
            self.receiving.set()
            self.closed.wait(2.0)
            raise TestnetStreamTransportError("connection closed")

        def close(self):
            self.closed.set()

    class _ReconnectCountingClient:
        def __init__(self) -> None:
            self.connections = []

        def connect(self):
            connection = _BlockingConnection()
            self.connections.append(connection)
            return connection

    client = _ReconnectCountingClient()
    pump = TestnetCampaignPrivatePump(
        credential=object(), rest=object(), clock=_at, symbols=("BTCUSDT",),
        trade_cursors={"BTCUSDT": -1}, client_factory=lambda _credential: client,
    )
    assert client.connections[0].receiving.wait(1.0)

    if seal:
        pump.seal_handoff()
        pump._thread.join(timeout=2)
        assert not pump._thread.is_alive()
        assert pump.drain() == ()
        assert not pump.pending_handoff
    pump.close()

    assert len(client.connections) == 1
    assert not pump._thread.is_alive()


def test_campaign_market_pump_allows_more_than_three_bounded_transient_reconnects(monkeypatch):
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, _TestnetMarketRecordPump
    import gridlab.runtime.binance_public as public_market

    observed = {}

    class _Connector:
        def __init__(self, _config, **_kwargs):
            pass

        def records(self, *, stop_event, max_reconnects):
            observed["max_reconnects"] = max_reconnects
            assert stop_event is not None
            return iter(())

    monkeypatch.setattr(public_market, "BinancePublicMarketDataConnector", _Connector)
    pump = _TestnetMarketRecordPump(TestnetApplicationConfig(symbol="BTCUSDT", base_asset="BTC"),
                                    max_reconnects=32)
    try:
        pump._thread.join(timeout=1.0)
        assert not pump._thread.is_alive()
        assert observed["max_reconnects"] == 32
    finally:
        pump.close()


def test_reconnect_budget_exhaustion_is_reported_and_does_not_retry_forever(monkeypatch):
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig, TestnetMarketPumpUnavailable, TestnetMarketReconnectExhausted,
        _TestnetMarketRecordPump,
    )
    import gridlab.runtime.binance_public as public_market

    class _Connector:
        def __init__(self, _config, **_kwargs):
            pass

        def records(self, *, stop_event, max_reconnects):
            assert max_reconnects == 2
            for index in range(max_reconnects + 1):
                generation = MarketDataGeneration(
                    schema_version="market-data-generation/v1", source_name="fixture",
                    endpoint="wss://fixture", subscriptions=("btcusdt@bookTicker",),
                    source_identity=f"generation-{index}",
                    predecessor_identity=f"generation-{index - 1}" if index else None,
                    continuity="gap" if index else "new", closure_reason="WEBSOCKET_CLOSED",
                    started_at=_at(), ended_at=_at(),
                )
                yield BinanceGenerationClosed(
                    generation, DepthDecision.FAIL, CaptureQuality.FAILED,
                    BinanceCaptureMetrics(0, 0, 0, 0, 0, 0, 0, 0),
                )

    monkeypatch.setattr(public_market, "BinancePublicMarketDataConnector", _Connector)
    pump = _TestnetMarketRecordPump(
        TestnetApplicationConfig(symbol="BTCUSDT", base_asset="BTC"), max_reconnects=2,
    )
    try:
        records = [pump.poll(timeout_seconds=1.0) for _ in range(3)]
        assert all(isinstance(record, BinanceGenerationClosed) for record in records)
        with pytest.raises(TestnetMarketPumpUnavailable, match="reconnect budget exhausted") as raised:
            pump.poll(timeout_seconds=1.0)
        assert isinstance(raised.value.__cause__, TestnetMarketReconnectExhausted)
        assert pump._thread is not None and not pump._thread.is_alive()
    finally:
        pump.close()


def test_campaign_grid_surfaces_reconnect_exhaustion_as_a_market_incident():
    from gridlab.runtime.testnet_application import TestnetMarketPumpUnavailable, TestnetMarketReconnectExhausted
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    exhausted = TestnetMarketReconnectExhausted("public market reconnect budget exhausted after 2 retries")

    class _ExhaustedPump:
        def poll(self, *, timeout_seconds):
            raise TestnetMarketPumpUnavailable(str(exhausted)) from exhausted

    events = []
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_ExhaustedPump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0, event_sink=lambda item: events.append(item) or True,
    )

    grid.poll()

    grid.poll()
    assert len(events) == 1
    assert grid.problem == "public_reconnect_budget_exhausted"
    assert grid.proposal_inputs(_at()).refusal_reason == "public_reconnect_budget_exhausted"
    assert events[-1].kind == "connector_incident"
    assert "2 retries" in events[-1].reason


def test_public_market_queue_backpressure_waits_then_delivers_without_loss():
    from gridlab.runtime.testnet_application import _TestnetMarketRecordPump

    pump = _TestnetMarketRecordPump.__new__(_TestnetMarketRecordPump)
    pump._stop = threading.Event()
    pump._monotonic = time.monotonic
    pump._readiness_trace = None
    pump._queue = queue.Queue(maxsize=1)
    pump._queue.put_nowait("first")
    assert pump.queue_capacity_frames == 1
    delivered = []
    producer = threading.Thread(target=lambda: delivered.append(pump._put("second")))
    producer.start()
    producer.join(timeout=0.05)
    assert producer.is_alive()  # bounded queue applies backpressure instead of dropping
    assert pump._queue.get_nowait() == "first"
    producer.join(timeout=1.0)
    assert not producer.is_alive()
    assert delivered == [True]
    assert pump._queue.get_nowait()[0] == "second"


def test_campaign_market_event_queue_overflow_fails_closed():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignIO, TestnetCampaignMarketEvent

    io = TestnetCampaignIO.__new__(TestnetCampaignIO)
    io._market_events = queue.Queue(maxsize=1)
    io._market_event_overflow = False
    event = TestnetCampaignMarketEvent("stream_candle", "BTCUSDT", _at())

    assert io._record_market_event(event)
    assert not io._record_market_event(event)
    assert io._market_event_overflow
    io._monotonic = lambda: 0.0
    io._clock_future = None
    io.clock_discipline = None
    io.grids = {}
    with pytest.raises(RuntimeError, match="market evidence queue overflowed"):
        io.poll()


def test_repeated_public_reconnects_require_fresh_snapshots_and_new_generations():
    from test_ticket108_binance_public import (
        _FakeDepthRestTransport, _FakeSession, _FakeWebSocketTransport, _RECEIVED, _depth,
    )
    from gridlab.runtime.binance_public import (
        BinanceGenerationStarted, BinancePublicMarketDataConfig, BinancePublicMarketDataConnector,
    )

    identities = iter(f"session-{i}" for i in range(6))
    rest = _FakeDepthRestTransport(100)
    waits = []
    config = BinancePublicMarketDataConfig(symbol="BTCUSDT", max_reconnects=5)
    connector = BinancePublicMarketDataConnector(
        config, websocket_transport=_FakeWebSocketTransport([
            _FakeSession([_depth(100, 101)]) for _ in range(6)
        ]), depth_rest_transport=rest, wall_clock=lambda: _RECEIVED, sleeper=waits.append,
        generation_identity_factory=lambda: next(identities),
    )
    starts = [event.generation for event in connector.records() if isinstance(event, BinanceGenerationStarted)]
    assert len(starts) == len(rest.requests) == 6
    assert len(waits) == 5 and max(waits) <= config.reconnect_max_seconds
    for previous, generation in zip(starts, starts[1:]):
        assert generation.source_identity != previous.source_identity
        assert generation.predecessor_identity == previous.source_identity
        assert generation.continuity == "gap"


def test_private_stream_liveness_requires_a_matched_pong_when_no_trades_arrive():
    acks = []
    observations = []
    now = 0.0

    def ping():
        acknowledgment = threading.Event()
        acks.append(acknowledgment)
        return acknowledgment

    def receive(timeout):
        raise TimeoutError

    connection = TestnetUserDataStreamConnection(
        SimpleNamespace(ping=ping, recv=receive), subscription_id=0,
        config=TestnetUserDataStreamConfig(), clock=_at,
    )
    observed = _CampaignPrivateConnection(connection, lambda: observations.append(now), monotonic=lambda: now)
    now = 10.0
    with pytest.raises(TestnetStreamIdle):
        observed.receive()
    assert len(acks) == 1 and not observations

    acks[0].set()
    now = 11.0
    with pytest.raises(TestnetStreamIdle):
        observed.receive()
    assert observations == [11.0]

    now = 20.0
    with pytest.raises(TestnetStreamIdle):
        observed.receive()
    now = 25.0
    with pytest.raises(TestnetStreamTransportError, match="was not acknowledged"):
        observed.receive()
    assert observations == [11.0]


class _Pump:
    def poll(self, *, timeout_seconds: float):
        return None

    def close(self):
        pass


def test_campaign_io_uses_one_shared_account_and_rules_read_without_per_symbol_time():
    credential = BinanceTestnetCredential("key", "secret", "test-version")
    rest = _Rest()
    io = TestnetCampaignIO(
        profiles=(_profile(),), credential=credential,
        rest_api_factory=lambda _: rest,
        market_pump_factory=lambda *_: _Pump(),
        private_stream_factory=lambda _: _PrivateClient(),
        private_max_reconnects=0,
    )
    try:
        assert io.account_uid == 90210
        assert io.generation.generation_id.startswith("sha256:")
        assert io.account_evidence.body["uid"] == 90210
        assert io.open_orders_evidence.body == []
        assert tuple(io.grids) == ("btc",)
        assert rest.calls == ["account", "openOrders", "exchangeInfo:BTCUSDT", "myTrades:BTCUSDT"]
        assert io.grids["btc"].rules.evidence.source.stream == "exchangeInfo:BTCUSDT"
        assert io.clock_evidence is None  # injected REST clients do not claim a calibration
        from unittest.mock import Mock

        recorder = Mock()
        io.bind_capture(recorder)
        recorder.record_safety.assert_called_once_with(
            io.exchange_info_evidence["BTCUSDT"], symbol="BTCUSDT"
        )
        assert io.grids["btc"].observe_input is recorder.record_input
        assert io.last_clock_samples == ()
        sample = (io.clock(), Mock())
        io._clock_observations.append(sample)
        io._drain_clock_observations()
        assert io.last_clock_samples == (sample,)
        assert not io._clock_observations
        recorder.record_safety.assert_called_with(sample[1], sent_at=sample[0])
        assert rest.calls == ["account", "openOrders", "exchangeInfo:BTCUSDT", "myTrades:BTCUSDT"]
    finally:
        io.close()


def test_campaign_profiles_reject_duplicate_symbols_and_allocations():
    with pytest.raises(ValueError, match="symbols must be unique"):
        _validate_profiles((_profile("one", "BTCUSDT", "a"), _profile("two", "BTCUSDT", "b")))
    with pytest.raises(ValueError, match="allocation IDs must be unique"):
        _validate_profiles((_profile("one", "BTCUSDT", "a"), _profile("two", "ETHUSDT", "a")))


def test_grid_proposal_inputs_refuse_until_continuous_candles_are_admitted():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap

    profile = _profile()
    rest = _Rest()
    exchange = rest.exchange_info()
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    venue_rules = venue_rules_from_exchange_info(
        exchange.body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"), observed_at=_at(),
    )
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, venue_rules), rest=rest, clock=_at,
        pump=_Pump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    proposal = grid.proposal_inputs(_at())
    assert proposal.candles is None
    assert proposal.best_bid_offer is None
    assert proposal.refusal_reason == "market_warmup"


def test_campaign_grid_accepts_fresh_book_ticker_without_exchange_timestamp():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_Pump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    event_time = DomainTime(_at().value - timedelta(milliseconds=400))
    payload = json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {"u": 17, "s": "BTCUSDT", "b": "100.00", "B": "1.25", "a": "100.01", "A": "2.5"},
    }, separators=(",", ":"))
    event = normalize_binance_public_message(
        payload,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=event_time, generation_identity="campaign-generation",
    )
    assert event is not None
    assert event.exchange_event_time_ms is None
    grid.generation = "campaign-generation"
    grid.last_quote_event = event

    quote = grid._validated_bbo(_at())

    assert quote is not None
    assert quote.symbol == "BTCUSDT"
    assert quote.event_time == event_time
    assert quote.received_time == event_time
    assert grid._validated_bbo(DomainTime(_at().value + timedelta(seconds=5))) is None


def test_campaign_grid_exposes_bounded_bbo_source_to_consumer_timing():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    event_time = DomainTime(_at().value - timedelta(milliseconds=400))
    payload = json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {"u": 19, "s": "BTCUSDT", "b": "100.00", "B": "1.25", "a": "100.01", "A": "2.5"},
    }, separators=(",", ":"))
    event = normalize_binance_public_message(
        payload,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=event_time, generation_identity="campaign-generation",
    )
    assert event is not None

    class _QueuedPump:
        last_handoff_ms = 275.0

        def __init__(self):
            self.records = [event]

        def poll(self, *, timeout_seconds):
            return self.records.pop(0) if self.records else None

        @property
        def queue_depth_frames(self):
            return 3

    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_QueuedPump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    grid.generation = "campaign-generation"

    grid.poll()

    diagnostic = grid.market_feed_diagnostic
    assert diagnostic == {
        "source": "btcusdt@bookTicker",
        "generation_identity": "campaign-generation",
        "source_sequence": 19,
        "source_received_at_utc": event_time.value.isoformat(),
        "consumer_observed_at_utc": _at().value.isoformat(),
        "source_to_consumer_age_ms": 400.0,
        "pump_queue_depth_frames": 3,
        "handoff_ms": 275.0,
    }
    assert grid.last_quote_event is event
    assert grid._validated_bbo(_at()) is not None


def test_campaign_grid_does_not_replace_a_new_quote_with_older_delayed_delivery():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )

    def quote(received_at, sequence):
        payload = json.dumps({
            "stream": "btcusdt@bookTicker",
            "data": {"u": sequence, "s": "BTCUSDT", "b": "100.00", "B": "1.25", "a": "100.01", "A": "2.5"},
        }, separators=(",", ":"))
        return normalize_binance_public_message(
            payload,
            config=BinancePublicMarketDataConfig(
                symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
            ),
            received_time=received_at, generation_identity="campaign-generation",
        )

    newer = quote(DomainTime(_at().value - timedelta(milliseconds=100)), 20)
    delayed_older = quote(DomainTime(_at().value - timedelta(milliseconds=300)), 19)
    assert newer is not None and delayed_older is not None

    class _QueuedPump:
        def __init__(self):
            self.records = [newer, delayed_older]

        def poll(self, *, timeout_seconds):
            return self.records.pop(0) if self.records else None

    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_QueuedPump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    grid.generation = "campaign-generation"

    consumed = []
    grid.observe_input = lambda *args: consumed.append(args)
    grid.poll()

    assert grid.last_quote_event is newer
    assert consumed == [
        ("BTCUSDT", "pump", newer, _at()),
        ("BTCUSDT", "pump", delayed_older, _at()),
    ]
    assert grid.market_feed_diagnostic["source_sequence"] == 20


def test_stale_rest_depth_fallback_cannot_replace_newer_stream_quote():
    from gridlab.runtime.testnet_bbo import testnet_rest_depth_quote
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    request_started = DomainTime(_at().value - timedelta(milliseconds=700))
    rest_received = DomainTime(_at().value - timedelta(milliseconds=400))
    rest_quote = testnet_rest_depth_quote(
        symbol="BTCUSDT", generation_identity="campaign-generation",
        request_started_at=request_started, response_received_at=rest_received,
        source_payload=json.dumps({
            "lastUpdateId": 100,
            "bids": [["99.00", "1.0"]], "asks": [["101.00", "1.0"]],
        }),
    )
    stream_payload = json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {"u": 101, "s": "BTCUSDT", "b": "100.00", "B": "1.0", "a": "100.01", "A": "1.0"},
    }, separators=(",", ":"))
    stream_quote = normalize_binance_public_message(
        stream_payload,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=DomainTime(_at().value - timedelta(milliseconds=100)),
        generation_identity="campaign-generation",
    )
    assert stream_quote is not None

    class _QueuedPump:
        def __init__(self):
            self.records = [stream_quote, rest_quote]

        def poll(self, *, timeout_seconds):
            return self.records.pop(0) if self.records else None

    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_QueuedPump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    grid.generation = "campaign-generation"

    grid.poll()

    assert grid.last_quote_event is stream_quote
    assert grid.market_feed_diagnostic["source"] == "btcusdt@bookTicker"


def test_quote_from_previous_generation_is_not_admitted():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    payload = json.dumps({
        "stream": "btcusdt@bookTicker",
        "data": {"u": 77, "s": "BTCUSDT", "b": "100.00", "B": "1.0", "a": "100.01", "A": "1.0"},
    }, separators=(",", ":"))
    old_generation_quote = normalize_binance_public_message(
        payload,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT", market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=_at(), generation_identity="old-generation",
    )
    assert old_generation_quote is not None

    class _QueuedPump:
        def poll(self, *, timeout_seconds):
            if hasattr(self, "record"):
                record, self.record = self.record, None
                return record
            return None

        record = old_generation_quote

    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_QueuedPump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0,
    )
    grid.generation = "new-generation"

    grid.poll()

    assert grid.last_quote_event is None
    assert grid._validated_bbo(_at()) is None


def test_identical_repeated_candle_conflict_stays_blocked_without_duplicate_events():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    events = []
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at, pump=_Pump(),
        bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0, event_sink=lambda item: events.append(item) or True,
    )
    valid = _rest_klines("BTCUSDT", "current-generation", _at())
    changed = _rest_klines("BTCUSDT", "current-generation", _at(), changed_volume=True)
    stream = _stream_copy(valid[-1], "current-generation", _at())
    grid.generation = "current-generation"
    grid._stream_candles = {stream.source_sequence: stream}

    grid._refresh_due = 9.0
    grid._admit_rows(changed)
    assert grid._refresh_due == 0.4 and grid.problem == "conflicting_closed_candle"
    grid._refresh_due = 10.0
    grid._admit_rows(changed)
    assert grid._refresh_due == 10.0

    assert grid.problem == "conflicting_closed_candle"
    assert [event.kind for event in events].count("candle_conflict") == 1
    conflict = next(event for event in events if event.kind == "candle_conflict")
    assert conflict.details["differing_fields"] == {"volume": {"prior": "2.0", "replacement": "2.1"}}


def test_stopped_route_uses_current_rule_evidence_but_refuses_any_new_order():
    saved_preview = SimpleNamespace(venue_rules_id="sha256:old-rule-receipt")
    current_rules = SimpleNamespace(evidence=SimpleNamespace(evidence_id="sha256:new-rule-receipt"))

    # A STOP-only route may use current allowed Spot filters even though their
    # receipt identity differs; ordinary placement remains exact-evidence bound.
    _validate_preview_rule_evidence(saved_preview, current_rules, cancel_only=True)
    with pytest.raises(ValueError, match="current venue rule evidence"):
        _validate_preview_rule_evidence(saved_preview, current_rules, cancel_only=False)

    class _Adapter:
        def dispatch(self, command, **_kwargs):
            assert _kwargs == dict(attempt_number=2, dispatched_at=at, follow_on_authorization=None)
            return command

    at = _at()
    recovery_route = _CancellationOnlyAdapter(_Adapter())
    with pytest.raises(PermissionError, match="cancellation only"):
        recovery_route.dispatch(SimpleNamespace(command_kind=SimpleNamespace(value="PLACE_ORDER")))
    cancel = SimpleNamespace(command_kind=SimpleNamespace(value="CANCEL_MANAGED_ORDER"))
    with pytest.raises(TypeError, match="durable attempt"):
        recovery_route.dispatch(cancel)
    assert recovery_route.dispatch(cancel, attempt_number=2, dispatched_at=at) is cancel


def test_expired_exact_campaign_authorization_remains_cancel_only():
    preview = SimpleNamespace(preview_digest="sha256:preview", venue_rules_id="sha256:old-rule")
    entry = SimpleNamespace(grid_id="btc", preview=preview)
    preview_set = SimpleNamespace(
        campaign_id="campaign", account_scope_id="account", account_generation_id="generation",
        manifest_id="manifest", preview_set_digest="sha256:set", grids=(entry,),
    )
    grid_authorization = SimpleNamespace(
        preview_digest="sha256:preview",
        covers_cancel=lambda *, generation_id: generation_id == "generation",
    )
    authorization = SimpleNamespace(
        campaign_id="campaign", account_scope_id="account", account_generation_id="generation",
        manifest_id="manifest", preview_set_digest="sha256:set",
        confirmed_at=DomainTime(_at().value - timedelta(days=1)),
        covers=lambda *_args, **_kwargs: False,
        grid_authorization=lambda _grid_id: grid_authorization,
    )

    _validate_campaign_route_authorization(
        authorization, preview_set, at=_at(), generation_id="generation", cancel_only=True,
    )
    with pytest.raises(ValueError, match="does not cover"):
        _validate_campaign_route_authorization(
            authorization, preview_set, at=_at(), generation_id="generation", cancel_only=False,
        )


def _rest_klines(
    symbol: str, generation: str, at: DomainTime, *, changed_last: bool = False, changed_volume: bool = False,
):
    elapsed_ms = int(at.value.timestamp() * 1000)
    last_open = (elapsed_ms // 60_000 - 1) * 60_000
    rows = []
    for offset in range(5, -1, -1):
        opened = last_open - offset * 60_000
        close = "100.75" if changed_last and offset == 0 else "100.50"
        volume = "2.1" if changed_volume and offset == 0 else "2.0"
        rows.append([
            opened, "100.00", "101.00", "99.00", close, volume, opened + 59_999,
            "200.0", 2, "1.0", "100.0", "0",
        ])
    return parse_binance_public_klines_rest_page(
        BinanceHttpResponse(200, {}, json.dumps(rows).encode()),
        config=BinancePublicMarketDataConfig(
            symbol=symbol, kline_1m_enabled=True,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ), received_time=at, venue_server_time_ms=elapsed_ms, generation_identity=generation,
    )


def _stream_copy(event, generation: str, received_at: DomainTime):
    bar = event.closed_kline
    payload = {
        "stream": f"{event.symbol.lower()}@kline_1m",
        "data": {
            "e": "kline", "E": int(received_at.value.timestamp() * 1000), "s": event.symbol,
            "k": {"t": bar.open_time_ms, "T": bar.close_time_ms, "s": event.symbol, "i": "1m",
                  "f": 1, "L": 2, "o": bar.open, "c": bar.close, "h": bar.high,
                  "l": bar.low, "v": bar.volume, "n": 2, "x": True,
                  "q": "1", "V": "1", "Q": "1", "B": "0"},
        },
    }
    return normalize_binance_public_message(
        json.dumps(payload, separators=(",", ":")),
        config=BinancePublicMarketDataConfig(
            symbol=event.symbol, kline_1m_enabled=True,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ), received_time=received_at, generation_identity=generation,
    )


def test_aged_candle_conflict_rebootstrap_requires_two_recent_exact_stream_overlaps():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    events = []
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_Pump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0, event_sink=lambda item: events.append(item) or True,
    )
    old = _rest_klines("BTCUSDT", "old-generation", DomainTime(_at().value - timedelta(hours=3)))[-1]
    fresh = _rest_klines("BTCUSDT", "new-generation", _at())
    first = _stream_copy(fresh[-2], "new-generation", _at())
    second = _stream_copy(fresh[-1], "new-generation", _at())
    grid.generation = "new-generation"
    grid.bars = (old,)
    grid._unresolved_conflict = old
    grid._stream_candles = {first.source_sequence: first}
    assert not grid._may_rebootstrap(fresh)
    grid._stream_candles[second.source_sequence] = second
    assert grid._recent_matching_stream_pair(fresh) is not None, (
        first.source_sequence, second.source_sequence,
        first.closed_kline.open_time_ms, second.closed_kline.open_time_ms,
    )

    grid._admit_rows(fresh)

    assert grid.problem is None, (grid.problem, [event.kind for event in events])
    assert grid.bars == fresh
    rebootstrap = next(event for event in events if event.kind == "kline_rebootstrap")
    assert rebootstrap.prior_event is old
    assert rebootstrap.source_record == (first, second)
    assert rebootstrap.cause == "aged_disputed_candle_superseded_by_two_independent_exact_ws_overlaps"


def test_stream_rest_conflict_retains_both_exact_rows_and_timing_cause():
    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO
    from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules
    from gridlab.runtime.testnet_application import TestnetApplicationConfig, TestnetKlineBootstrap
    from gridlab.runtime.testnet_rules import venue_rules_from_exchange_info
    from gridlab.canonical.events import EventSource

    profile, rest = _profile(), _Rest()
    rules = venue_rules_from_exchange_info(
        rest.exchange_info().body, symbol=profile.symbol, source=EventSource("binance-testnet", "fixture"),
        observed_at=_at(),
    )
    recorded = []
    grid = TestnetCampaignGridIO(
        profile, TestnetSymbolVenueRules(profile.symbol, rules), rest=rest, clock=_at,
        pump=_Pump(), bootstrap=TestnetKlineBootstrap(
            config=TestnetApplicationConfig(symbol=profile.symbol, base_asset="BTC"), receipt_clock=_at,
        ), monotonic=lambda: 0.0, event_sink=lambda item: recorded.append(item) or True,
    )
    good = _rest_klines("BTCUSDT", "current-generation", _at())
    changed = _rest_klines("BTCUSDT", "current-generation", _at(), changed_last=True)
    stream = _stream_copy(good[-1], "current-generation", _at())
    grid.generation = "current-generation"
    grid._stream_candles = {stream.source_sequence: stream}

    grid._admit_rows(changed)

    conflict = next(event for event in recorded if event.kind == "candle_conflict")
    assert grid.problem == "conflicting_closed_candle"
    assert conflict.prior_event is stream
    assert conflict.replacement_event is changed[-1]
    assert conflict.cause == "independent_stream_rest_overlap_conflict"
    assert conflict.details["prior_received_at"] == stream.received_time.identity_payload()
    assert conflict.details["replacement_received_at"] == changed[-1].received_time.identity_payload()
