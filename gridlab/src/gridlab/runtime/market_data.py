from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Protocol, cast, runtime_checkable

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.candle_simulation import CandleBar
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.values import ExactDecimal


class MarketEventKind(str, Enum):
    TRADE = "TRADE"
    AGGREGATE_TRADE = "AGGREGATE_TRADE"
    KLINE = "KLINE"
    BBO = "BBO"
    DEPTH_DIFF = "DEPTH_DIFF"
    DEPTH_DERIVED_BBO = "DEPTH_DERIVED_BBO"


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
class MarketAggregateTrade:
    schema_version: str
    source_event_key: str
    source_sequence: int
    symbol: str
    aggregate_id: int
    first_trade_id: int
    last_trade_id: int
    trade_time: DomainTime
    received_time: DomainTime
    price: str
    quantity: str
    buyer_is_maker: bool
    is_best_match: bool

    def __post_init__(self) -> None:
        if (
            self.schema_version != "market-aggregate-trade/v1"
            or type(self.source_event_key) is not str
            or not self.source_event_key
            or type(self.source_sequence) is not int
            or type(self.symbol) is not str
            or not self.symbol
            or type(self.aggregate_id) is not int
            or self.aggregate_id < 0
            or self.source_sequence != self.aggregate_id
            or type(self.first_trade_id) is not int
            or self.first_trade_id < 0
            or type(self.last_trade_id) is not int
            or self.last_trade_id < self.first_trade_id
            or type(self.price) is not str
            or not self.price
            or type(self.quantity) is not str
            or not self.quantity
            or type(self.buyer_is_maker) is not bool
            or type(self.is_best_match) is not bool
        ):
            raise ValueError("invalid market aggregate trade")

    @property
    def side(self) -> str:
        return "SELL" if self.buyer_is_maker else "BUY"

    @property
    def content_identity(self) -> str:
        return self.normalized_content_identity

    @property
    def normalized_content_identity(self) -> str:
        return content_identity(
            "market-aggregate-trade-content/v1",
            {
                "schema_version": self.schema_version,
                "source_event_key": self.source_event_key,
                "source_sequence": self.source_sequence,
                "symbol": self.symbol,
                "aggregate_id": self.aggregate_id,
                "first_trade_id": self.first_trade_id,
                "last_trade_id": self.last_trade_id,
                "trade_time": self.trade_time,
                "price": self.price,
                "quantity": self.quantity,
                "buyer_is_maker": self.buyer_is_maker,
                "is_best_match": self.is_best_match,
            },
        )


@dataclass(frozen=True, slots=True)
class MarketKline:
    """One fully closed Binance Spot 1m candle with exact source decimals."""

    schema_version: str
    source_event_key: str
    source_sequence: int
    symbol: str
    interval: str
    open_time_ms: int
    close_time_ms: int
    event_time: DomainTime
    received_time: DomainTime
    open: str
    high: str
    low: str
    close: str
    volume: str

    def __post_init__(self) -> None:
        if (
            self.schema_version != "market-kline/v1"
            or type(self.source_event_key) is not str
            or type(self.source_sequence) is not int
            or type(self.symbol) is not str
            or not self.symbol
            or type(self.interval) is not str
            or self.interval != "1m"
            or type(self.open_time_ms) is not int
            or self.open_time_ms <= 0
            or self.open_time_ms % 60_000 != 0
            or type(self.close_time_ms) is not int
            or self.close_time_ms != self.open_time_ms + 59_999
            or self.source_sequence != self.open_time_ms
            or self.source_event_key
            != f"binance-spot:{self.symbol}:kline:{self.interval}:{self.open_time_ms}"
            or not isinstance(self.event_time, DomainTime)
            or not isinstance(self.received_time, DomainTime)
            or any(
                type(value) is not str
                for value in (self.open, self.high, self.low, self.close, self.volume)
            )
        ):
            raise ValueError("invalid closed Spot kline identity or timestamps")
        try:
            prices = tuple(Decimal(value) for value in (self.open, self.high, self.low, self.close))
            volume = Decimal(self.volume)
        except (InvalidOperation, TypeError) as exc:
            raise ValueError("closed Spot kline values must be decimal strings") from exc
        if (
            any(not value.is_finite() or value <= 0 for value in prices)
            or not volume.is_finite()
            or volume < 0
        ):
            raise ValueError("closed Spot kline prices must be positive and volume non-negative")
        open_price, high_price, low_price, close_price = prices
        if low_price > min(open_price, close_price) or high_price < max(open_price, close_price):
            raise ValueError("closed Spot kline high and low are inconsistent with open and close")

    @property
    def candle_bar(self) -> CandleBar:
        """Adapt to the canonical candle input without losing decimal precision."""
        return CandleBar(
            sequence=self.open_time_ms // 60_000,
            closed_at=DomainTime(
                datetime(1970, 1, 1, tzinfo=timezone.utc)
                + timedelta(milliseconds=self.close_time_ms)
            ),
            open=ExactDecimal.parse(self.open, kind="price"),
            high=ExactDecimal.parse(self.high, kind="price"),
            low=ExactDecimal.parse(self.low, kind="price"),
            close=ExactDecimal.parse(self.close, kind="price"),
            volume=ExactDecimal.parse(self.volume, kind="base_quantity"),
            complete=True,
        )

    @property
    def content_identity(self) -> str:
        return content_identity("market-kline/v1", identity_payload(self))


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
class DepthDerivedBBOObservation:
    schema_version: str
    source_event_key: str
    source_sequence_scope: str
    source_sequence: int
    symbol: str
    depth_generation_identity: str
    transport_generation_identity: str
    snapshot_identity: str
    snapshot_last_update_id: int
    snapshot_limit: int
    first_update_id: int
    final_update_id: int
    event_time: DomainTime
    received_time: DomainTime
    bid_price: str
    bid_quantity: str
    ask_price: str
    ask_quantity: str
    bid_coverage_bound: str
    ask_coverage_bound: str
    coverage_status: str
    derivation_rule_version: str
    source_payload_identity: str

    def __post_init__(self) -> None:
        if self.schema_version != "market-depth-derived-bbo/v1":
            raise ValueError("invalid depth-derived BBO schema")
        if (
            type(self.source_event_key) is not str
            or not self.source_event_key
            or type(self.source_sequence_scope) is not str
            or not self.source_sequence_scope
            or type(self.symbol) is not str
            or not self.symbol
            or not _is_sha256_identity(self.depth_generation_identity)
            or type(self.transport_generation_identity) is not str
            or not self.transport_generation_identity
            or not _is_sha256_identity(self.snapshot_identity)
            or type(self.source_sequence) is not int
            or self.source_sequence <= 0
            or type(self.snapshot_last_update_id) is not int
            or type(self.snapshot_limit) is not int
            or type(self.first_update_id) is not int
            or type(self.final_update_id) is not int
            or self.snapshot_last_update_id <= 0
            or not 1 <= self.snapshot_limit <= 1000
            or self.first_update_id <= 0
            or self.final_update_id < self.first_update_id
            or self.final_update_id <= self.snapshot_last_update_id
            or self.source_sequence != self.final_update_id
            or not isinstance(self.event_time, DomainTime)
            or not isinstance(self.received_time, DomainTime)
            or any(
                type(value) is not str or not value
                for value in (
                    self.bid_price,
                    self.bid_quantity,
                    self.ask_price,
                    self.ask_quantity,
                    self.bid_coverage_bound,
                    self.ask_coverage_bound,
                )
            )
            or self.coverage_status != "WITHIN_INITIAL_SNAPSHOT"
            or self.derivation_rule_version != "binance-depth-derived-bbo/v1"
            or len(self.source_payload_identity) != 64
            or any(
                character not in "0123456789abcdef" for character in self.source_payload_identity
            )
        ):
            raise ValueError("invalid depth-derived BBO observation")
        expected_key = (
            f"binance-depth-derived-bbo:{self.symbol}:"
            f"{self.depth_generation_identity}:{self.final_update_id}"
        )
        if (
            self.source_event_key != expected_key
            or self.source_sequence_scope != f"depth-derived:{self.depth_generation_identity}"
        ):
            raise ValueError("depth-derived BBO source identity fields must agree")
        try:
            bid_price = Decimal(self.bid_price)
            bid_quantity = Decimal(self.bid_quantity)
            ask_price = Decimal(self.ask_price)
            ask_quantity = Decimal(self.ask_quantity)
            bid_coverage_bound = Decimal(self.bid_coverage_bound)
            ask_coverage_bound = Decimal(self.ask_coverage_bound)
        except InvalidOperation as exc:
            raise ValueError("depth-derived BBO levels must be decimal strings") from exc
        levels = (
            bid_price,
            bid_quantity,
            ask_price,
            ask_quantity,
            bid_coverage_bound,
            ask_coverage_bound,
        )
        if any(not level.is_finite() or level <= 0 for level in levels):
            raise ValueError("depth-derived BBO prices and quantities must be positive")
        if (
            bid_price < bid_coverage_bound
            or ask_price > ask_coverage_bound
            or bid_price >= ask_price
        ):
            raise ValueError("depth-derived BBO quote is outside known coverage")

    @property
    def content_identity(self) -> str:
        return content_identity("market-depth-derived-bbo/v1", identity_payload(self))


def _is_sha256_identity(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in value[7:])
    )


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
    aggregate_trades: tuple[MarketAggregateTrade, ...] = ()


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
        aggregate_trades: list[MarketAggregateTrade] = []
        bbo: list[BestBidOffer] = []
        depth: list[DepthDiff] = []
        incidents: list[MarketIncident] = []
        last_sequence_by_stream: dict[str, int] = {}
        last_update_id = 0
        observed = 0
        anomalies = 0
        bridge_status = DepthDecision.DOWNGRADE
        for raw in source.stream():
            observed += 1
            kind = MarketEventKind(str(raw["kind"]))
            event = normalize_market_event(
                raw, EventSource(system=source_name, stream=str(raw["kind"]))
            )
            events.append(event)
            last_sequence = last_sequence_by_stream.get(kind.value)
            if last_sequence is not None and event.source_sequence <= last_sequence:
                anomalies += 1
                incidents.append(MarketIncident("OUT_OF_ORDER", event.event_id, event.event_id))
                continue
            last_sequence_by_stream[kind.value] = event.source_sequence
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
            elif kind is MarketEventKind.AGGREGATE_TRADE:
                aggregate = MarketAggregateTrade(
                    schema_version="market-aggregate-trade/v1",
                    source_event_key=event.source_event_key,
                    source_sequence=event.source_sequence,
                    symbol=raw["symbol"],
                    aggregate_id=raw["payload"]["aggregate_id"],
                    first_trade_id=raw["payload"]["first_trade_id"],
                    last_trade_id=raw["payload"]["last_trade_id"],
                    trade_time=event.event_time,
                    received_time=event.received_time,
                    price=raw["payload"]["price"],
                    quantity=raw["payload"]["quantity"],
                    buyer_is_maker=raw["payload"]["buyer_is_maker"],
                    is_best_match=raw["payload"]["is_best_match"],
                )
                aggregate_trades.append(aggregate)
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
            elif kind is MarketEventKind.DEPTH_DIFF:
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
            else:
                raise ValueError(f"unsupported market event kind {kind!r}")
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
            aggregate_trades=tuple(aggregate_trades),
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
