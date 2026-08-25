from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.runtime import (
    CaptureQuality,
    DepthDecision,
    MarketCapturePolicy,
    MarketDataCaptureEngine,
    MarketDataSource,
    MarketEventKind,
    MarketIncident,
    MarketDataGeneration,
    normalize_market_event,
)


class FakeMarketSource:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self._events = events

    def stream(self) -> list[dict[str, object]]:
        return list(self._events)


def _event(seq: int, kind: str, payload: dict[str, object], *, update_id: int | None = None) -> dict[str, object]:
    raw = {
        "schema_version": "market-trade/v1" if kind == "TRADE" else "market-bbo/v1" if kind == "BBO" else "market-depth-diff/v1",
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


def test_capture_rotation_and_anomalies_and_bbo_retention():
    source = FakeMarketSource([
        _event(1, "TRADE", {"price": 1, "quantity": 2, "side": "BUY"}),
        _event(2, "BBO", {"bid_price": 1, "bid_quantity": 2, "ask_price": 3, "ask_quantity": 4}),
        _event(2, "TRADE", {"price": 5, "quantity": 6, "side": "SELL"}),
        _event(3, "DEPTH_DIFF", {"bids": ((1, 2),), "asks": ((3, 4),)}, update_id=10),
        _event(4, "DEPTH_DIFF", {"bids": ((1, 2),), "asks": ((3, 4),)}, update_id=9),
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
        _event(1, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=1),
        _event(2, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=2),
        _event(3, "DEPTH_DIFF", {"bids": (), "asks": ()}, update_id=2),
    ])
    engine = MarketDataCaptureEngine(policy=MarketCapturePolicy(schema_version="market-capture-policy/v1", max_incidents=1, max_depth_ring=1, max_queue_age_seconds=10, max_disk_growth_bytes=10000))
    result = engine.capture(source=source, source_name="binance-public", endpoint="wss://example", subscriptions=("btceur@depth",), source_identity="sha256:gen-2", predecessor_identity=None, started_at=DomainTime(datetime(2026, 8, 25, 7, 0, tzinfo=timezone.utc)))
    assert result.metrics.observed == 3
    assert result.metrics.anomalies == 1
    assert result.metrics.fidelity_score < 100
    assert result.quality is CaptureQuality.DEGRADED
