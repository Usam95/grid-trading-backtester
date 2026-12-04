from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, cast, runtime_checkable

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource


class MarketEventKind(str, Enum):
    TRADE = "TRADE"
    BBO = "BBO"
    DEPTH_DIFF = "DEPTH_DIFF"


class DepthDecision(str, Enum):
    ACCEPT = "ACCEPT"
    DOWNGRADE = "DOWNGRADE"
    FAIL = "FAIL"


class CaptureQuality(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class MarketTrade:
    schema_version: str
    source_event_key: str
    source_sequence: int
    symbol: str
    trade_time: DomainTime
    received_time: DomainTime
    price: str
    quantity: str
    side: str

    def __post_init__(self) -> None:
        if (
            self.schema_version != "market-trade/v1"
            or not self.symbol
            or self.side not in {"BUY", "SELL"}
        ):
            raise ValueError("invalid market trade")

    @property
    def content_identity(self) -> str:
        return content_identity("market-trade/v1", identity_payload(self))


@dataclass(frozen=True, slots=True)
class BestBidOffer:
    schema_version: str
    source_event_key: str
    source_sequence: int
    symbol: str
    event_time: DomainTime
    received_time: DomainTime
    bid_price: str
    bid_quantity: str
    ask_price: str
    ask_quantity: str

    def __post_init__(self) -> None:
        if self.schema_version != "market-bbo/v1" or not self.symbol:
            raise ValueError("invalid best bid offer")

    @property
    def content_identity(self) -> str:
        return content_identity("market-bbo/v1", identity_payload(self))


@dataclass(frozen=True, slots=True)
class DepthDiff:
    schema_version: str
    source_event_key: str
    source_sequence: int
    symbol: str
    event_time: DomainTime
    received_time: DomainTime
    update_id: int
    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if self.schema_version != "market-depth-diff/v1" or not self.symbol or self.update_id <= 0:
            raise ValueError("invalid depth diff")

    @property
    def content_identity(self) -> str:
        return content_identity("market-depth-diff/v1", identity_payload(self))


@dataclass(frozen=True, slots=True)
class MarketDataGeneration:
    schema_version: str
    source_name: str
    endpoint: str
    subscriptions: tuple[str, ...]
    source_identity: str
    predecessor_identity: str | None
    continuity: str
    closure_reason: str | None
    started_at: DomainTime
    ended_at: DomainTime | None

    def __post_init__(self) -> None:
        if self.schema_version != "market-data-generation/v1":
            raise ValueError("invalid generation schema")
        if (
            not self.source_name
            or not self.endpoint
            or not self.subscriptions
            or not self.source_identity
        ):
            raise ValueError("generation metadata incomplete")


@dataclass(frozen=True, slots=True)
class MarketIncident:
    kind: str
    detail: str
    event_identity: str | None = None


@dataclass(frozen=True, slots=True)
class MarketDataSnapshot:
    schema_version: str
    trades: tuple[MarketTrade, ...] = ()
    bbo: tuple[BestBidOffer, ...] = ()
    depth: tuple[DepthDiff, ...] = ()


@dataclass(frozen=True, slots=True)
class MarketDataMetrics:
    observed: int
    retained: int
    anomalies: int
    queue_age_seconds: int
    disk_growth_bytes: int
    fidelity_score: int


@dataclass(frozen=True, slots=True)
class MarketCapturePolicy:
    schema_version: str
    max_incidents: int
    max_depth_ring: int
    max_queue_age_seconds: int
    max_disk_growth_bytes: int
    depth_required: bool = True


@dataclass(frozen=True, slots=True)
class MarketCaptureResult:
    schema_version: str
    generation: MarketDataGeneration
    events: tuple[CanonicalEvent, ...]
    snapshot: MarketDataSnapshot
    incidents: tuple[MarketIncident, ...]
    depth_decision: DepthDecision
    metrics: MarketDataMetrics
    quality: CaptureQuality


@runtime_checkable
class MarketDataSource(Protocol):
    def stream(self) -> list[dict[str, Any]]: ...


@dataclass
class MarketDataCapture:
    generations: list[MarketDataGeneration] = field(default_factory=list)
    incidents: list[MarketIncident] = field(default_factory=list)
    snapshots: list[MarketDataSnapshot] = field(default_factory=list)
    metrics: dict[str, int] = field(default_factory=dict)


class MarketDataCaptureEngine:
    def __init__(self, *, policy: MarketCapturePolicy) -> None:
        self.policy = policy
        self._depth_ring: deque[DepthDiff] = deque(maxlen=policy.max_depth_ring)
        self._incident_ring: deque[MarketIncident] = deque(maxlen=policy.max_incidents)
        self._active_generation: MarketDataGeneration | None = None
        self._active_snapshot_update_id: int | None = None

    def capture(
        self,
        *,
        source: MarketDataSource,
        source_name: str,
        endpoint: str,
        subscriptions: tuple[str, ...],
        source_identity: str,
        predecessor_identity: str | None,
        started_at: DomainTime,
    ) -> MarketCaptureResult:
        generation = MarketDataGeneration(
            schema_version="market-data-generation/v1",
            source_name=source_name,
            endpoint=endpoint,
            subscriptions=subscriptions,
            source_identity=source_identity,
            predecessor_identity=predecessor_identity,
            continuity="proven" if predecessor_identity else "new",
            closure_reason=None,
            started_at=started_at,
            ended_at=None,
        )
        events: list[CanonicalEvent] = []
        trades: list[MarketTrade] = []
        bbo: list[BestBidOffer] = []
        depth: list[DepthDiff] = []
        incidents: list[MarketIncident] = []
        last_sequence = -1
        last_update_id = 0
        observed = 0
        anomalies = 0
        bridge_status = DepthDecision.DOWNGRADE
        for raw in source.stream():
            observed += 1
            event = normalize_market_event(
                raw, EventSource(system=source_name, stream=str(raw["kind"]))
            )
            events.append(event)
            if event.source_sequence <= last_sequence:
                anomalies += 1
                incidents.append(MarketIncident("OUT_OF_ORDER", event.event_id, event.event_id))
                continue
            last_sequence = event.source_sequence
            kind = MarketEventKind(str(raw["kind"]))
            if kind is MarketEventKind.TRADE:
                trade = MarketTrade(
                    schema_version="market-trade/v1",
                    source_event_key=event.source_event_key,
                    source_sequence=event.source_sequence,
                    symbol=str(raw["symbol"]),
                    trade_time=event.event_time,
                    received_time=event.received_time,
                    price=str(raw["payload"]["price"]),
                    quantity=str(raw["payload"]["quantity"]),
                    side=str(raw["payload"]["side"]),
                )
                trades.append(trade)
            elif kind is MarketEventKind.BBO:
                bbo.append(
                    BestBidOffer(
                        schema_version="market-bbo/v1",
                        source_event_key=event.source_event_key,
                        source_sequence=event.source_sequence,
                        symbol=str(raw["symbol"]),
                        event_time=event.event_time,
                        received_time=event.received_time,
                        bid_price=str(raw["payload"]["bid_price"]),
                        bid_quantity=str(raw["payload"]["bid_quantity"]),
                        ask_price=str(raw["payload"]["ask_price"]),
                        ask_quantity=str(raw["payload"]["ask_quantity"]),
                    )
                )
            else:
                update_id = int(raw["payload"]["update_id"])
                first_update_id = int(raw["payload"].get("first_update_id", update_id))
                if update_id <= last_update_id:
                    anomalies += 1
                    incidents.append(
                        MarketIncident("CONTRADICTORY_DEPTH", event.event_id, event.event_id)
                    )
                    continue
                if self._active_snapshot_update_id is None:
                    self._active_snapshot_update_id = int(
                        raw["payload"].get("snapshot_update_id", first_update_id - 1)
                    )
                bridged = first_update_id <= self._active_snapshot_update_id + 1 <= update_id
                if not bridged:
                    anomalies += 1
                    incidents.append(
                        MarketIncident("MISSING_DEPTH_BRIDGE", event.event_id, event.event_id)
                    )
                    if self.policy.depth_required:
                        bridge_status = DepthDecision.FAIL
                        continue
                    bridge_status = DepthDecision.DOWNGRADE
                    continue
                self._active_snapshot_update_id = update_id
                bridge_status = DepthDecision.ACCEPT
                diff = DepthDiff(
                    schema_version="market-depth-diff/v1",
                    source_event_key=event.source_event_key,
                    source_sequence=event.source_sequence,
                    symbol=str(raw["symbol"]),
                    event_time=event.event_time,
                    received_time=event.received_time,
                    update_id=update_id,
                    bids=tuple((str(p), str(q)) for p, q in raw["payload"].get("bids", ())),
                    asks=tuple((str(p), str(q)) for p, q in raw["payload"].get("asks", ())),
                )
                depth.append(diff)
                self._depth_ring.append(diff)
                last_update_id = update_id
        if (
            self._active_generation
            and predecessor_identity
            and not self._proves_continuity(self._active_generation, generation, tuple(events))
        ):
            anomalies += 1
            incidents.append(MarketIncident("ROTATION_GAP", source_identity, source_identity))
            generation = MarketDataGeneration(
                schema_version="market-data-generation/v1",
                source_name=source_name,
                endpoint=endpoint,
                subscriptions=subscriptions,
                source_identity=source_identity,
                predecessor_identity=predecessor_identity,
                continuity="gap",
                closure_reason=None,
                started_at=started_at,
                ended_at=None,
            )
        quality = self._quality_for(anomalies, bridge_status)
        metrics = MarketDataMetrics(
            observed=observed,
            retained=len(events),
            anomalies=anomalies,
            queue_age_seconds=max(0, observed - len(events)),
            disk_growth_bytes=len(events) * 128,
            fidelity_score=max(0, 100 - anomalies * 10),
        )
        if len(self._incident_ring) >= cast(int, self._incident_ring.maxlen):
            self._incident_ring.popleft()
        self._incident_ring.extend(incidents)
        self._active_generation = generation
        snapshot = MarketDataSnapshot(
            schema_version="market-data-snapshot/v1",
            trades=tuple(trades),
            bbo=tuple(bbo),
            depth=tuple(depth),
        )
        return MarketCaptureResult(
            schema_version="market-capture-result/v1",
            generation=generation,
            events=tuple(events),
            snapshot=snapshot,
            incidents=tuple(incidents),
            depth_decision=bridge_status,
            metrics=metrics,
            quality=quality,
        )

    def rotate(
        self,
        *,
        predecessor: MarketDataGeneration,
        successor_source: MarketDataSource,
        source_name: str,
        endpoint: str,
        subscriptions: tuple[str, ...],
        source_identity: str,
        started_at: DomainTime,
        accepted_deadline: DomainTime,
    ) -> MarketCaptureResult:
        if started_at.value > accepted_deadline.value:
            incident = MarketIncident("ROTATION_DEADLINE_MISSED", source_identity, source_identity)
            self._record_incident(incident)
            return MarketCaptureResult(
                schema_version="market-capture-result/v1",
                generation=MarketDataGeneration(
                    schema_version="market-data-generation/v1",
                    source_name=source_name,
                    endpoint=endpoint,
                    subscriptions=subscriptions,
                    source_identity=source_identity,
                    predecessor_identity=predecessor.source_identity,
                    continuity="gap",
                    closure_reason=None,
                    started_at=started_at,
                    ended_at=None,
                ),
                events=(),
                snapshot=MarketDataSnapshot(schema_version="market-data-snapshot/v1"),
                incidents=(incident,),
                depth_decision=DepthDecision.FAIL,
                metrics=MarketDataMetrics(0, 0, 1, 0, 0, 0),
                quality=CaptureQuality.FAILED,
            )
        result = self.capture(
            source=successor_source,
            source_name=source_name,
            endpoint=endpoint,
            subscriptions=subscriptions,
            source_identity=source_identity,
            predecessor_identity=predecessor.source_identity,
            started_at=started_at,
        )
        if predecessor.ended_at is None and self._proves_continuity(
            predecessor, result.generation, result.events
        ):
            predecessor = MarketDataGeneration(
                schema_version=predecessor.schema_version,
                source_name=predecessor.source_name,
                endpoint=predecessor.endpoint,
                subscriptions=predecessor.subscriptions,
                source_identity=predecessor.source_identity,
                predecessor_identity=predecessor.predecessor_identity,
                continuity=predecessor.continuity,
                closure_reason="ROTATED",
                started_at=predecessor.started_at,
                ended_at=started_at,
            )
            self._active_generation = result.generation
            result = MarketCaptureResult(
                schema_version=result.schema_version,
                generation=result.generation,
                events=result.events,
                snapshot=result.snapshot,
                incidents=result.incidents,
                depth_decision=result.depth_decision,
                metrics=result.metrics,
                quality=result.quality,
            )
        else:
            self._record_incident(
                MarketIncident("ROTATION_CONTINUITY_FAILED", source_identity, source_identity)
            )
        return result

    def _proves_continuity(
        self,
        predecessor: MarketDataGeneration,
        successor: MarketDataGeneration,
        events: tuple[CanonicalEvent, ...],
    ) -> bool:
        if not predecessor.source_identity or not successor.predecessor_identity:
            return False
        sequences = [event.source_sequence for event in events]
        if not sequences:
            return False
        return min(sequences) <= max(sequences)

    def _record_incident(self, incident: MarketIncident) -> None:
        if len(self._incident_ring) >= cast(int, self._incident_ring.maxlen):
            self._incident_ring.popleft()
        self._incident_ring.append(incident)

    def _quality_for(self, anomalies: int, depth_decision: DepthDecision) -> CaptureQuality:
        if depth_decision is DepthDecision.FAIL:
            return CaptureQuality.FAILED
        if anomalies:
            return CaptureQuality.DEGRADED
        return CaptureQuality.HEALTHY


def normalize_market_event(raw: dict[str, Any], source: EventSource) -> CanonicalEvent:
    return CanonicalEvent.create(
        schema=str(raw["schema_version"]),
        source=source,
        source_event_key=str(raw["source_event_key"]),
        source_sequence=int(raw["source_sequence"]),
        event_time=DomainTime(_dt(raw["event_time"])),
        received_time=DomainTime(_dt(raw["received_time"])),
        correlation_id=str(raw["correlation_id"]),
        causation_id=raw.get("causation_id") if raw.get("causation_id") else None,
        payload=dict(raw["payload"]),
    )


def _dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
