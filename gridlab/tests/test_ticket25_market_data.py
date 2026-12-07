from __future__ import annotations

from datetime import datetime, timezone

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.runtime import (
    CaptureQuality,
    DepthDecision,
    MarketCapturePolicy,
    MarketDataCaptureEngine,
    MarketDataGeneration,
    normalize_market_event,
)


class FakeMarketSource:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self._events = events

    def stream(self) -> list[dict[str, object]]:
        return list(self._events)


def _event(
    seq: int,
    kind: str,
    payload: dict[str, object],
    *,
    update_id: int | None = None,
    first_update_id: int | None = None,
) -> dict[str, object]:
    schema_version = {
        "TRADE": "market-trade/v1",
        "AGGREGATE_TRADE": "market-aggregate-trade/v1",
        "BBO": "market-bbo/v1",
        "DEPTH_DIFF": "market-depth-diff/v1",
    }[kind]
    raw = {
        "schema_version": schema_version,
        "kind": kind,
        "source_event_key": f"{kind.lower()}-{seq}",
        "source_sequence": seq,
        "symbol": "BTCEUR",
        "event_time": datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc),
        "received_time": "2026-08-25T07:00:01Z",
        "correlation_id": f"corr-{seq}",
        "payload": payload,
    }
    if update_id is not None:
        raw["payload"] = {**payload, "update_id": update_id}
    if first_update_id is not None:
        raw["payload"]["first_update_id"] = first_update_id
    return raw


def test_normalization_and_generation_metadata():
    event = normalize_market_event(
        _event(1, "TRADE", {"price": 1, "quantity": 2, "side": "BUY"}),
        EventSource(system="binance-public", stream="trade"),
    )
    assert event.schema == "market-trade/v1"
    assert event.payload["side"] == "BUY"
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://example",
        subscriptions=("btceur@trade",),
        source_identity="sha256:gen-1",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)),
        ended_at=None,
    )
    assert generation.source_identity == "sha256:gen-1"


def test_aggregate_and_raw_trade_sequences_remain_stream_scoped() -> None:
    aggregate = _event(
        101,
        "AGGREGATE_TRADE",
        {
            "aggregate_id": 101,
            "first_trade_id": 300,
            "last_trade_id": 303,
            "price": "0.00100",
            "quantity": "2.00",
            "buyer_is_maker": True,
            "is_best_match": True,
        },
    )
    raw_trade = _event(
        17,
        "TRADE",
        {"price": "0.00100", "quantity": "1.00", "side": "BUY"},
    )
    engine = MarketDataCaptureEngine(
        policy=MarketCapturePolicy(
            schema_version="market-capture-policy/v1",
            max_incidents=2,
            max_depth_ring=2,
            max_queue_age_seconds=10,
            max_disk_growth_bytes=10000,
        )
    )

    result = engine.capture(
        source=FakeMarketSource([aggregate, raw_trade]),
        source_name="binance-public",
        endpoint="wss://example",
        subscriptions=("btceur@aggTrade", "btceur@trade"),
        source_identity="sha256:aggregate-streams",
        predecessor_identity=None,
        started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)),
    )

    assert [trade.aggregate_id for trade in result.snapshot.aggregate_trades] == [101]
    assert [trade.source_sequence for trade in result.snapshot.trades] == [17]
    assert not any(incident.kind == "OUT_OF_ORDER" for incident in result.incidents)


def test_capture_rotation_and_anomalies_and_bbo_retention():
    source = FakeMarketSource([
        _event(1, "TRADE", {"price": 1, "quantity": 2, "side": "BUY"}),
        _event(2, "BBO", {"bid_price": 1, "bid_quantity": 2, "ask_price": 3, "ask_quantity": 4}),
        _event(1, "TRADE", {"price": 5, "quantity": 6, "side": "SELL"}),
        _event(3, "DEPTH_DIFF", {"bids": ((1, 2),), "asks": ((3, 4),)}, update_id=10, first_update_id=10),
        _event(4, "DEPTH_DIFF", {"bids": ((1, 2),), "asks": ((3, 4),)}, update_id=9, first_update_id=9),
    ])
    engine = MarketDataCaptureEngine(policy=MarketCapturePolicy(schema_version="market-capture-policy/v1", max_incidents=2, max_depth_ring=2, max_queue_age_seconds=10, max_disk_growth_bytes=10000))
    result = engine.capture(source=source, source_name="binance-public", endpoint="wss://example", subscriptions=("btceur@trade",), source_identity="sha256:gen-1", predecessor_identity="sha256:gen-0", started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)))
    assert result.generation.predecessor_identity == "sha256:gen-0"
    assert result.generation.continuity == "proven"
    assert result.quality is CaptureQuality.DEGRADED
    assert result.depth_decision is DepthDecision.ACCEPT
    assert len(result.snapshot.trades) == 1
    assert len(result.snapshot.bbo) == 1
    assert any(item.kind == "OUT_OF_ORDER" for item in result.incidents)
    assert any(item.kind == "CONTRADICTORY_DEPTH" for item in result.incidents)


def test_capture_metrics_and_bounded_incident_ring():
    source = FakeMarketSource([
        _event(1, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=1, first_update_id=1),
        _event(2, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=2, first_update_id=2),
        _event(3, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=2, first_update_id=2),
    ])
    engine = MarketDataCaptureEngine(policy=MarketCapturePolicy(schema_version="market-capture-policy/v1", max_incidents=1, max_depth_ring=1, max_queue_age_seconds=10, max_disk_growth_bytes=10000))
    result = engine.capture(source=source, source_name="binance-public", endpoint="wss://example", subscriptions=("btceur@depth",), source_identity="sha256:gen-2", predecessor_identity=None, started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)))
    assert result.metrics.observed == 3
    assert result.metrics.anomalies == 1
    assert result.metrics.fidelity_score < 100
    assert result.quality is CaptureQuality.DEGRADED


def test_rotation_proves_continuity_before_retiring_predecessor():
    predecessor = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://example",
        subscriptions=("btceur@trade",),
        source_identity="sha256:old",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(datetime(2026, 8, 25, 6, 59, tzinfo=timezone.utc)),
        ended_at=None,
    )
    engine = MarketDataCaptureEngine(policy=MarketCapturePolicy(schema_version="market-capture-policy/v1", max_incidents=2, max_depth_ring=2, max_queue_age_seconds=10, max_disk_growth_bytes=10000))
    successor = FakeMarketSource([
        _event(9, "TRADE", {"price": 1, "quantity": 1, "side": "BUY"}),
        _event(10, "TRADE", {"price": 2, "quantity": 1, "side": "SELL"}),
    ])
    result = engine.rotate(
        predecessor=predecessor,
        successor_source=successor,
        source_name="binance-public",
        endpoint="wss://example-2",
        subscriptions=("btceur@trade",),
        source_identity="sha256:new",
        started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)),
        accepted_deadline=DomainTime(datetime(2026, 8, 25, 7, 0, 30, tzinfo=timezone.utc)),
    )
    assert result.generation.predecessor_identity == "sha256:old"
    assert result.generation.continuity == "proven"
    assert result.generation.closure_reason is None


def test_depth_bridge_missing_fails_when_required_and_bursty_metrics_stay_bounded():
    burst = [
        _event(1, "TRADE", {"price": 1, "quantity": 2, "side": "BUY"}),
        _event(2, "TRADE", {"price": 2, "quantity": 2, "side": "BUY"}),
        _event(2, "TRADE", {"price": 3, "quantity": 2, "side": "BUY"}),
        _event(3, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=11, first_update_id=20),
        _event(4, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=12, first_update_id=21),
    ]
    engine = MarketDataCaptureEngine(policy=MarketCapturePolicy(schema_version="market-capture-policy/v1", max_incidents=2, max_depth_ring=1, max_queue_age_seconds=10, max_disk_growth_bytes=10000, depth_required=True))
    result = engine.capture(source=FakeMarketSource(burst), source_name="binance-public", endpoint="wss://example", subscriptions=("btceur@trade",), source_identity="sha256:burst", predecessor_identity=None, started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)))
    assert result.depth_decision is DepthDecision.FAIL
    assert len(engine._incident_ring) <= 2
    assert result.metrics.observed == len(burst)
    assert result.metrics.retained + result.metrics.anomalies >= result.metrics.observed
    assert result.metrics.queue_age_seconds <= 10
    assert result.metrics.disk_growth_bytes <= 10000
    assert result.metrics.fidelity_score < 100
    assert [event.source_sequence for event in result.events] == sorted(event.source_sequence for event in result.events)
