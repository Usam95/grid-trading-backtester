from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

import gridlab.runtime.binance_public as binance_public
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceConnectorIncident,
    BinanceDepthSnapshotRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinanceHttpResponse,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataConnector,
    BinancePublicMarketDataEnvironment,
    BinancePublicMarketEvent,
)
from gridlab.runtime.market_data import CaptureQuality, DepthDecision, MarketEventKind


_NOW = DomainTime(datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc))


class _ControlledMonotonic:
    def __init__(self) -> None:
        self._value = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._value

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._value += seconds


class _RecordedWebSocketSession:
    def __init__(self, messages: tuple[str, ...]) -> None:
        self._messages = iter(messages)

    def recv(self, _timeout: float) -> str | None:
        try:
            return next(self._messages)
        except StopIteration:
            return None

    def close(self) -> None:
        return None


class _OpenAfterMessagesWebSocketSession:
    def __init__(
        self,
        messages: tuple[str, ...],
        *,
        monotonic: _ControlledMonotonic,
    ) -> None:
        self._messages = iter(messages)
        self._monotonic = monotonic
        self._next_bbo_update_id = 7

    def recv(self, timeout: float) -> str:
        try:
            return next(self._messages)
        except StopIteration:
            time.sleep(timeout)
            self._monotonic.advance(timeout)
            self._next_bbo_update_id += 1
            return _bbo_message(self._next_bbo_update_id)

    def close(self) -> None:
        return None


class _RecordedWebSocketTransport:
    def __init__(self, sessions: tuple[_RecordedWebSocketSession, ...]) -> None:
        self._sessions = iter(sessions)
        self.urls: list[str] = []

    def connect(self, url: str, *, config: BinancePublicMarketDataConfig):
        assert config.market_data_environment is BinancePublicMarketDataEnvironment.TESTNET
        self.urls.append(url)
        return next(self._sessions)


class _BufferedDepthTracker:
    def __init__(self) -> None:
        self.depth_frames = 0
        self._condition = threading.Condition()

    def record(self) -> None:
        with self._condition:
            self.depth_frames += 1
            self._condition.notify_all()

    def wait_for(self, count: int) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: self.depth_frames >= count, timeout=2.0)


class _RecordedDepthRestTransport:
    def __init__(
        self,
        *,
        tracker: _BufferedDepthTracker,
        monotonic: _ControlledMonotonic,
        advances_by_request: tuple[float, ...] = (),
    ) -> None:
        self._tracker = tracker
        self._monotonic = monotonic
        self._advances = advances_by_request
        self.requests = 0

    def get_depth_snapshot(
        self,
        *,
        symbol: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        assert symbol == "BTCUSDT"
        assert limit > 0
        assert timeout_seconds > 0
        assert max_response_bytes > 0
        self.requests += 1
        assert self._tracker.wait_for(self.requests), "recorded depth event was not buffered"
        if self.requests <= len(self._advances):
            self._monotonic.advance(self._advances[self.requests - 1])
        return BinanceHttpResponse(
            status_code=200,
            headers={},
            body=b'{"lastUpdateId":100,"bids":[["100.00","1.00"]],"asks":[["101.00","1.00"]]}',
        )


def _depth_message(first_update_id: int = 101, final_update_id: int = 101) -> str:
    return json.dumps(
        {
            "stream": "btcusdt@depth@100ms",
            "data": {
                "e": "depthUpdate",
                "E": int(_NOW.value.timestamp() * 1000) + 200,
                "s": "BTCUSDT",
                "U": first_update_id,
                "u": final_update_id,
                "b": [["100.00", "1.00"]],
                "a": [],
            },
        },
        separators=(",", ":"),
    )


def _bbo_message(update_id: int) -> str:
    return json.dumps(
        {
            "stream": "btcusdt@bookTicker",
            "data": {
                "u": update_id,
                "s": "BTCUSDT",
                "b": "100.00",
                "B": "1.00",
                "a": "101.00",
                "A": "1.00",
            },
        },
        separators=(",", ":"),
    )


def _kline_message(*, closed: bool = True, interval: str = "1m") -> str:
    now_ms = int(_NOW.value.timestamp() * 1000)
    return json.dumps({
        "stream": "btcusdt@kline_1m",
        "data": {"e": "kline", "s": "BTCUSDT", "E": now_ms,
                 "k": {"s": "BTCUSDT", "i": interval, "x": closed,
                       "t": now_ms - 60_000, "T": now_ms - 1,
                       "o": "100", "h": "101", "l": "99", "c": "100", "v": "1"}},
    })


def _connector(
    *,
    sessions: tuple[_RecordedWebSocketSession, ...],
    monotonic: _ControlledMonotonic,
    wall_clock=lambda: _NOW,
    advances_by_request: tuple[float, ...] = (),
    generation_ids: tuple[str, ...] = ("generation-1",),
    max_reconnects: int = 0,
    sleeper=lambda _seconds: None,
    tracker: _BufferedDepthTracker | None = None,
    depth_bridge_timeout_seconds: float = 0.5,
    diagnostic_observer=None,
    market_config=None,
    on_pop=None,
) -> tuple[
    BinancePublicMarketDataConnector,
    _RecordedDepthRestTransport,
    _RecordedWebSocketTransport,
]:
    tracker = tracker or _BufferedDepthTracker()
    config = market_config or BinancePublicMarketDataConfig(
        symbol="BTCUSDT",
        raw_trade_stream_enabled=False,
        max_event_age_seconds=2.0,
        connection_timeout_seconds=1.0,
        receive_poll_seconds=0.005,
        depth_bridge_timeout_seconds=depth_bridge_timeout_seconds,
        close_timeout_seconds=0.5,
        max_reconnects=max_reconnects,
        market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
    )
    websocket = _RecordedWebSocketTransport(sessions)
    rest = _RecordedDepthRestTransport(
        tracker=tracker,
        monotonic=monotonic,
        advances_by_request=advances_by_request,
    )
    original_buffer = binance_public._FrameBuffer

    class _TrackingFrameBuffer(original_buffer):
        def append(self, frame):
            appended = super().append(frame)
            if appended and "btcusdt@depth@100ms" in frame.raw_message:
                tracker.record()
            return appended

        def pop(self, *args, **kwargs):
            frame = super().pop(*args, **kwargs)
            if frame is not None and on_pop is not None:
                on_pop(frame)
            return frame

    # Tie the synthetic REST response to a frame that has actually entered
    # the connector's bounded receive buffer.
    binance_public._FrameBuffer = _TrackingFrameBuffer
    connector = BinancePublicMarketDataConnector(
        config,
        websocket_transport=websocket,
        depth_rest_transport=rest,
        wall_clock=wall_clock,
        monotonic_clock=monotonic,
        sleeper=sleeper,
        generation_identity_factory=iter(generation_ids).__next__,
        diagnostic_observer=diagnostic_observer,
    )
    connector._test_restore_frame_buffer = original_buffer
    return connector, rest, websocket


def _restore_frame_buffer(
    connector: BinancePublicMarketDataConnector,
) -> None:
    binance_public._FrameBuffer = connector._test_restore_frame_buffer
    del connector._test_restore_frame_buffer


@pytest.mark.parametrize("phase", ["delivery", "deferred"])
@pytest.mark.parametrize("age,legacy,accepted", [
    (4.875, True, False), (4.875, False, True),
    (14.999, False, True), (15.000, False, True), (15.001, False, False),
])
def test_testnet_kline_delivery_queue_limit(phase, age, legacy, accepted):
    from gridlab.runtime.testnet_application import TestnetApplicationConfig

    monotonic = _ControlledMonotonic()
    diagnostics = []
    received = threading.Event()
    def observe(sample):
        diagnostics.append(sample)
        if sample["event"] == "raw_frame_received" and sample["stream"] == "btcusdt@kline_1m":
            received.set()

    config = replace(
        TestnetApplicationConfig(symbol="BTCUSDT").market_data_config(),
        receive_poll_seconds=0.005, depth_bridge_timeout_seconds=0.5,
    )
    if legacy:
        config = BinancePublicMarketDataConfig(
            symbol="BTCUSDT", raw_trade_stream_enabled=False, kline_1m_enabled=True,
            receive_poll_seconds=0.005, depth_bridge_timeout_seconds=0.5,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        )
    kline = _kline_message()
    frames = (kline, _depth_message()) if phase == "deferred" else (_depth_message(), kline)
    connector, _, _ = _connector(
        sessions=(_RecordedWebSocketSession(frames),), monotonic=monotonic,
        diagnostic_observer=observe, market_config=config,
    )
    records = connector._records_one_generation(
        predecessor=None, stop_event=None, cancel_event=threading.Event(),
        rotation_control=binance_public._RotationHandoff(), rotation_armed=threading.Event(),
    )
    try:
        for record in records:
            if phase == "deferred" and isinstance(record, BinanceDepthSnapshotRecord):
                break
            if phase == "delivery" and isinstance(record, binance_public._GenerationMarketEvent):
                assert record.event.depth_diff is not None
                break
        else:
            pytest.fail("connector did not reach the queue-age fixture")
        assert received.wait(2.0)
        monotonic.advance(age)
        result = next(records)
        if accepted:
            assert isinstance(result, binance_public._GenerationMarketEvent)
            assert result.event.closed_kline is not None
            assert result.received_monotonic == 0
            assert result.event.received_time == _NOW
            assert result.event.closed_kline.close_time_ms == int(_NOW.value.timestamp() * 1000) - 1
        else:
            assert isinstance(result, BinanceConnectorIncident)
            assert result.incident.kind == "STALE_MARKET_EVENT"
            assert f"queue_age_ms={age * 1000:.3f}" in result.incident.detail
            assert f"limit_ms={2000 if legacy else 15000}.000" in result.incident.detail
        if not legacy:
            target = [item for item in diagnostics if item["event"] == "raw_frame_delivered"
                      and item["stream"] == "btcusdt@kline_1m"][-1]
            assert target["queue_age_limit_ms"] == 15000
    finally:
        records.close()
        _restore_frame_buffer(connector)


def test_frame_at_two_second_monotonic_queue_boundary_is_admitted() -> None:
    monotonic = _ControlledMonotonic()
    connector, rest, websocket = _connector(
        sessions=(_RecordedWebSocketSession((_depth_message(),)),),
        monotonic=monotonic,
        advances_by_request=(2.0,),
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    events = [record for record in records if isinstance(record, BinancePublicMarketEvent)]
    snapshots = [record for record in records if isinstance(record, BinanceDepthSnapshotRecord)]
    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    stale = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == "STALE_MARKET_EVENT"
    ]

    assert rest.requests == 1
    assert len(snapshots) == 1
    assert any(event.kind is MarketEventKind.DEPTH_DIFF for event in events)
    assert stale == []
    assert closed.metrics.maximum_queue_age_milliseconds == 2000
    assert websocket.urls and "testnet.binance.vision" in websocket.urls[0]


@pytest.mark.parametrize("age,expected_stream,expected_limit", [
    (4.875, "btcusdt@depth@100ms", 2000),
    (15.000, "btcusdt@depth@100ms", 2000),
    (15.001, "btcusdt@kline_1m", 15000),
])
def test_testnet_kline_queue_limit_while_waiting_for_depth_snapshot(age, expected_stream, expected_limit):
    from gridlab.runtime.testnet_application import TestnetApplicationConfig

    monotonic = _ControlledMonotonic()
    diagnostics = []
    tracker = _BufferedDepthTracker()

    def age_first_kline(frame):
        if frame.raw_message == _kline_message():
            assert tracker.wait_for(1)
            monotonic.advance(age)

    connector, _, _ = _connector(
        sessions=(_RecordedWebSocketSession((_kline_message(), _depth_message())),),
        monotonic=monotonic, diagnostic_observer=diagnostics.append,
        tracker=tracker, on_pop=age_first_kline,
        market_config=replace(
            TestnetApplicationConfig(symbol="BTCUSDT").market_data_config(),
            depth_bridge_timeout_seconds=0.5, connection_timeout_seconds=60.0,
        ),
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)
    failure = next(record for record in records if isinstance(record, BinanceConnectorIncident) and record.fatal)
    assert failure.incident.kind == "STALE_MARKET_EVENT"
    assert f"stream={expected_stream}" in failure.incident.detail
    assert f"limit_ms={expected_limit}.000" in failure.incident.detail
    kline = next(sample for sample in diagnostics if sample["event"] == "raw_frame_delivered"
                 and sample["stream"] == "btcusdt@kline_1m")
    assert kline["queue_age_limit_ms"] == 15_000
    assert kline["stale"] == int(age > 15.0)


@pytest.mark.parametrize("message,limit", [
    (_kline_message(closed=False), 15.0),
    (_kline_message(interval="5m"), 2.0),
    (_bbo_message(7), 2.0),
    (_depth_message(), 2.0),
])
def test_kline_allowance_requires_validated_testnet_stream_identity(message, limit):
    from gridlab.runtime.testnet_application import TestnetApplicationConfig

    config = TestnetApplicationConfig(symbol="BTCUSDT").market_data_config()
    assert binance_public._frame_queue_age_limit(message, config) == limit


def test_testnet_open_kline_remains_transport_only_with_queue_allowance():
    from gridlab.runtime.testnet_application import TestnetApplicationConfig

    assert binance_public.normalize_binance_public_message(
        _kline_message(closed=False),
        config=TestnetApplicationConfig(symbol="BTCUSDT").market_data_config(),
        received_time=_NOW, generation_identity="generation-1",
    ) is None


def test_optional_diagnostics_report_bounded_queue_and_bridge_facts() -> None:
    monotonic = _ControlledMonotonic()
    diagnostics = []
    connector, _rest, _websocket = _connector(
        sessions=(_RecordedWebSocketSession((_depth_message(),)),),
        monotonic=monotonic,
        diagnostic_observer=diagnostics.append,
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    labels = [event["event"] for event in diagnostics]
    assert labels.count("raw_frame_received") == 1
    assert "raw_frame_delivered" in labels
    assert "depth_snapshot_complete" in labels
    assert "depth_bridge_complete" in labels
    received = next(event for event in diagnostics if event["event"] == "raw_frame_received")
    delivered = next(event for event in diagnostics if event["event"] == "raw_frame_delivered")
    assert received["stream"] == "btcusdt@depth@100ms"
    assert received["raw_queue_peak_frames"] >= 1
    assert delivered["residence_ms"] >= 0
    assert delivered["stale"] == 0
    assert all(
        set(event) <= {
            "event", "stream", "observed_frames", "raw_queue_depth_frames",
            "raw_queue_peak_frames", "raw_queue_peak_bytes", "raw_queue_bytes",
            "residence_ms", "queue_age_limit_ms", "stale", "attempt", "snapshot_request_ms",
            "reader_observed_frames", "buffered_depth_frames", "bridge_elapsed_ms",
            "valid_depth_ranges",
        }
        for event in diagnostics
    )
    assert all(isinstance(record, (BinanceGenerationStarted, BinanceGenerationClosed, BinanceDepthSnapshotRecord,
                                   BinancePublicMarketEvent, BinanceConnectorIncident)) for record in records)


def test_stale_depth_already_covered_by_snapshot_does_not_block_fresh_bridge() -> None:
    monotonic = _ControlledMonotonic()

    class _CoveredThenFresh(_RecordedWebSocketSession):
        def recv(self, timeout: float) -> str | None:
            if not getattr(self, "_covered_delivered", False):
                self._covered_delivered = True
                return _depth_message(94, 100)
            deadline = time.monotonic() + 2
            while monotonic() < 2.094 and time.monotonic() < deadline:
                time.sleep(min(timeout, 0.001))
            assert monotonic() >= 2.094
            return super().recv(timeout)

    connector, rest, _websocket = _connector(
        sessions=(_CoveredThenFresh((_depth_message(),)),),
        monotonic=monotonic,
        advances_by_request=(2.094,),
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    assert rest.requests == 1
    assert not any(
        item.incident.kind == "STALE_MARKET_EVENT"
        for item in records if isinstance(item, BinanceConnectorIncident)
    )
    depth_updates = [
        item.source_sequence
        for item in records
        if isinstance(item, BinancePublicMarketEvent) and item.kind is MarketEventKind.DEPTH_DIFF
    ]
    assert depth_updates == [101]
    closed = next(item for item in records if isinstance(item, BinanceGenerationClosed))
    assert closed.metrics.snapshot_covered_depth_frames == 1


def test_stale_depth_bridge_incident_reports_bounded_timing_and_sequence_evidence() -> None:
    monotonic = _ControlledMonotonic()
    tracker = _BufferedDepthTracker()
    connector, rest, _websocket = _connector(
        sessions=(_RecordedWebSocketSession((_depth_message(),)),),
        monotonic=monotonic,
        advances_by_request=(2.25,),
        generation_ids=("generation-slow-snapshot",),
        max_reconnects=0,
        sleeper=lambda _seconds: None,
        tracker=tracker,
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    stale = next(
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == "STALE_MARKET_EVENT"
    )
    details = dict(part.split("=", 1) for part in stale.incident.detail.split("; "))
    assert rest.requests == 1
    assert abs(float(details["queue_age_ms"]) - 2250) <= 1
    assert details["limit_ms"] == "2000.000"
    assert details["phase"] == "depth_snapshot_bridge"
    assert int(details["snapshot_request_ms"]) == 2250
    assert details["snapshot_attempt"] == "1"
    assert "snapshot_last_update_id" in details
    assert "frame_first_update_id" in details and "frame_final_update_id" in details
    assert details["covered_by_snapshot"] in {"true", "false"}
    assert details["buffered_depth_frame_count"] == "1"
    assert details["queue_capacity_frames"].isdigit()
    assert _depth_message() not in stale.incident.detail


def test_stale_queued_frame_closes_generation_before_fresh_reconnect_data() -> None:
    monotonic = _ControlledMonotonic()
    tracker = _BufferedDepthTracker()
    connector, rest, _websocket = _connector(
        sessions=(
            _RecordedWebSocketSession((_depth_message(),)),
            _RecordedWebSocketSession((_depth_message(), _bbo_message(7))),
        ),
        monotonic=monotonic,
        advances_by_request=(2.001,),
        generation_ids=("generation-old", "generation-current"),
        max_reconnects=1,
        sleeper=lambda _seconds: None,
        tracker=tracker,
    )
    try:
        records = list(connector.records(max_reconnects=1))
    finally:
        _restore_frame_buffer(connector)

    starts = [record for record in records if isinstance(record, BinanceGenerationStarted)]
    closed = [record for record in records if isinstance(record, BinanceGenerationClosed)]
    stale = next(
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == "STALE_MARKET_EVENT"
    )
    bbo_events = [
        record
        for record in records
        if isinstance(record, BinancePublicMarketEvent)
        and record.kind is MarketEventKind.BBO
    ]

    assert rest.requests == 2
    assert len(starts) == 2
    assert starts[0].generation.source_identity == "generation-old"
    assert starts[1].generation.source_identity == "generation-current"
    assert starts[1].generation.predecessor_identity == "generation-old"
    assert starts[1].generation.continuity == "gap"
    assert closed[0].generation.source_identity == "generation-old"
    assert closed[0].generation.closure_reason == "STALE_EVENT"
    assert closed[0].quality is CaptureQuality.FAILED
    assert closed[0].depth_decision is DepthDecision.FAIL
    assert closed[0].generation.continuity == "gap"
    assert len(bbo_events) == 1
    assert bbo_events[0].generation_identity == "generation-current"
    assert "queue_age_ms=" in stale.incident.detail
    assert float(stale.incident.detail.split("queue_age_ms=", 1)[1].split(";", 1)[0]) > 2000
    assert "limit_ms=2000.000" in stale.incident.detail
    assert "clock_domain=monotonic" in stale.incident.detail
    assert "phase=depth_snapshot_bridge" in stale.incident.detail
    assert "stream=btcusdt@depth@100ms" in stale.incident.detail
    assert stale.incident.event_identity is not None
    assert _depth_message() not in stale.incident.detail


def test_stale_exchange_timestamp_is_rejected_without_queue_delay() -> None:
    monotonic = _ControlledMonotonic()
    later_wall_time = DomainTime(_NOW.value + timedelta(seconds=10))
    connector, rest, _websocket = _connector(
        sessions=(_RecordedWebSocketSession((_depth_message(),)),),
        monotonic=monotonic,
        wall_clock=lambda: later_wall_time,
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    incidents = [
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident) and record.fatal
    ]

    assert rest.requests == 1
    assert closed.generation.closure_reason == "STALE_EXCHANGE_TIME"
    assert closed.metrics.maximum_queue_age_milliseconds == 0
    assert any(record.incident.kind == "STALE_EXCHANGE_TIME" for record in incidents)
    assert not any(record.incident.kind == "STALE_MARKET_EVENT" for record in incidents)


def test_testnet_application_profile_waits_for_the_first_depth_event_of_a_quiet_book() -> None:
    from gridlab.runtime.testnet_application import TestnetApplicationConfig

    # Preview 5: the Testnet depth stream is event-driven and can stay silent
    # for longer than the 5 s Paper default; the bridge itself is unchanged.
    assert TestnetApplicationConfig().market_data_config().depth_bridge_timeout_seconds == 30.0


class _ImmediateTracker(_BufferedDepthTracker):
    def wait_for(self, count: int) -> bool:
        return True


class _QuietBookSession:
    """Quiet book: one-second polls with no depth event until the Nth poll."""

    def __init__(self, *, depth_after_polls: int, monotonic: _ControlledMonotonic) -> None:
        self._polls = 0
        self._depth_after_polls = depth_after_polls
        self._monotonic = monotonic
        self._depth_sent = False

    def recv(self, _timeout: float) -> str | None:
        time.sleep(0.002)
        self._monotonic.advance(1.0)
        self._polls += 1
        if self._polls >= self._depth_after_polls and not self._depth_sent:
            self._depth_sent = True
            return _depth_message()
        return _bbo_message(1000 + self._polls)

    def close(self) -> None:
        return None


def test_quiet_book_bridges_when_first_depth_event_arrives_inside_extended_deadline() -> None:
    monotonic = _ControlledMonotonic()
    connector, rest, _websocket = _connector(
        sessions=(_QuietBookSession(depth_after_polls=12, monotonic=monotonic),),
        monotonic=monotonic,
        depth_bridge_timeout_seconds=30.0,
        tracker=_ImmediateTracker(),
    )
    try:
        records = []
        for record in connector.records(max_reconnects=0):
            records.append(record)
            if any(isinstance(item, BinanceDepthSnapshotRecord) for item in records) and len(records) > 12:
                break
    finally:
        _restore_frame_buffer(connector)

    assert rest.requests == 1
    fatal_incidents = [
        (item.incident.kind, item.incident.detail)
        for item in records
        if isinstance(item, BinanceConnectorIncident) and item.fatal
    ]
    assert fatal_incidents == []
    assert any(isinstance(item, BinanceDepthSnapshotRecord) for item in records)


def test_depth_bridge_timeout_records_bounded_frame_and_range_diagnostics() -> None:
    monotonic = _ControlledMonotonic()
    diagnostics = []
    session = _OpenAfterMessagesWebSocketSession(
        (_depth_message(first_update_id=100, final_update_id=100),),
        monotonic=monotonic,
    )
    connector, rest, _websocket = _connector(
        sessions=(session,),
        monotonic=monotonic,
        diagnostic_observer=diagnostics.append,
    )
    try:
        records = list(connector.records(max_reconnects=0))
    finally:
        _restore_frame_buffer(connector)

    closed = next(record for record in records if isinstance(record, BinanceGenerationClosed))
    timeout = next(
        record
        for record in records
        if isinstance(record, BinanceConnectorIncident)
        and record.incident.kind == "DEPTH_BRIDGE_TIMEOUT"
    )

    assert rest.requests == 1
    assert closed.generation.closure_reason == "DEPTH_BRIDGE_TIMEOUT"
    assert "depth_stream=btcusdt@depth@100ms" in timeout.incident.detail
    assert "bridge_timeout_ms=500" in timeout.incident.detail
    assert "snapshot_last_update_id=100" in timeout.incident.detail
    assert "next_expected_update_id=101" in timeout.incident.detail
    assert "buffered_depth_frame_count=1" in timeout.incident.detail
    assert "deferred_stream_frame_count=" in timeout.incident.detail
    assert "valid_depth_range_count=1" in timeout.incident.detail
    assert "observed_update_ranges=[100-100]" in timeout.incident.detail
    assert "malformed_depth_frame_count=0" in timeout.incident.detail
    assert _depth_message(first_update_id=100, final_update_id=100) not in timeout.incident.detail
    timeout_diagnostic = next(
        event for event in diagnostics if event["event"] == "depth_bridge_timeout"
    )
    assert timeout_diagnostic["bridge_elapsed_ms"] == 500
    assert timeout_diagnostic["buffered_depth_frames"] == 1
