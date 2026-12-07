from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, TypeAlias

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationObservation
from gridlab.canonical.epoch_transition import EpochTransitionFacts, LateFillPosting, OldEpochOrder
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence, PlanAdmissionContext
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import SafetyEvaluation
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestObservation,
)
from gridlab.runtime.binance_safety_source import (
    BinanceExchangeInfoEvidenceV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.engineering_context import CanonicalOnlineOrderIntentV1
from gridlab.runtime.market_data import (
    BestBidOffer,
    DepthDerivedBBOObservation,
    DepthDiff,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketKline,
    MarketTrade,
)

UTC = timezone.utc


def _domain_time_milliseconds(value: DomainTime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    elapsed = value.value - epoch
    return (elapsed.days * 86_400 + elapsed.seconds) * 1_000 + elapsed.microseconds // 1_000


_RuntimeMarketDataEvent: TypeAlias = (
    MarketTrade
    | MarketAggregateTrade
    | MarketKline
    | BestBidOffer
    | DepthDiff
    | DepthDerivedBBOObservation
)


class BackpressureConsequence(str, Enum):
    ACCEPT = "ACCEPT"
    THROTTLE_NON_CRITICAL = "THROTTLE_NON_CRITICAL"
    DECLARE_GAP = "DECLARE_GAP"
    FREEZE_RUNTIME = "FREEZE_RUNTIME"


class IngressItemKind(str, Enum):
    ADAPTATION_OBSERVATION = "ADAPTATION_OBSERVATION"
    COMMAND_ACKNOWLEDGEMENT = "COMMAND_ACKNOWLEDGEMENT"
    MARKET_EVENT = "MARKET_EVENT"
    ALLOCATION_COMMITMENT = "ALLOCATION_COMMITMENT"
    BINANCE_SAFETY_SOURCE_EVIDENCE = "BINANCE_SAFETY_SOURCE_EVIDENCE"


class CommandIntentKind(str, Enum):
    BOOTSTRAP_BUY = "BOOTSTRAP_BUY"
    PLACE_RUNG_ORDER = "PLACE_RUNG_ORDER"
    CANCEL_MANAGED_ORDER = "CANCEL_MANAGED_ORDER"


class CommandAcknowledgement(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class VenueOrderState(str, Enum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class BackpressureSnapshot:
    schema_version: str
    pending_items: int
    pending_bytes: int
    oldest_age: timedelta
    persistence_latency: timedelta
    freshness: timedelta
    disk_headroom_bytes: int
    consequence: BackpressureConsequence

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-backpressure-snapshot/v1":
            raise ValueError("unsupported backpressure snapshot schema")
        if min(self.pending_items, self.pending_bytes, self.disk_headroom_bytes) < 0:
            raise ValueError("backpressure counts must be non-negative")
        for field_name in ("oldest_age", "persistence_latency", "freshness"):
            if getattr(self, field_name) < timedelta(0):
                raise ValueError(f"{field_name} cannot be negative")


@dataclass(frozen=True, slots=True)
class IngressAdmissionReceipt:
    schema_version: str
    admitted: bool
    duplicate: bool
    ingress_sequence: int | None
    item_id: str
    committed_at: DomainTime
    backpressure: BackpressureSnapshot

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-ingress-admission-receipt/v1":
            raise ValueError("unsupported ingress admission receipt schema")
        if not self.item_id.startswith("sha256:"):
            raise ValueError("ingress admission receipt requires a deterministic item identity")
        if self.duplicate and self.ingress_sequence is None:
            raise ValueError("duplicate receipts retain the original ingress sequence")
        if self.admitted and self.ingress_sequence is None:
            raise ValueError("admitted receipts require an ingress sequence")


@dataclass(frozen=True, slots=True)
class CommandDispatchObservation:
    schema_version: str
    command_id: str
    managed_order_id: str
    acknowledgement: CommandAcknowledgement
    venue_order_id: str | None
    venue_order_state: VenueOrderState
    observed_at: DomainTime
    reason: str
    attempt_number: int

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-command-dispatch-observation/v1":
            raise ValueError("unsupported dispatch observation schema")
        if not self.command_id.startswith("sha256:") or not self.managed_order_id.startswith(
            "sha256:"
        ):
            raise ValueError("dispatch observations require deterministic command identities")
        if not self.reason:
            raise ValueError("dispatch observations require a reason")
        if self.attempt_number <= 0:
            raise ValueError("dispatch observation attempt number must be positive")
        if self.acknowledgement is CommandAcknowledgement.ACCEPTED and not self.venue_order_id:
            raise ValueError("accepted dispatch observations require a venue order identity")
        if (
            self.acknowledgement is CommandAcknowledgement.REJECTED
            and self.venue_order_state is not VenueOrderState.REJECTED
        ):
            raise ValueError("rejected dispatch observations must report REJECTED venue state")

    @property
    def observation_id(self) -> str:
        return content_identity("runtime-command-dispatch-observation/v1", self)


@dataclass(frozen=True, slots=True)
class RuntimeIngressItem:
    schema_version: str
    kind: IngressItemKind
    event: CanonicalEvent
    adaptation_observation: AdaptationObservation | None = None
    command_observation: CommandDispatchObservation | None = None
    market_event: _RuntimeMarketDataEvent | None = None
    market_data_generation: MarketDataGeneration | None = None
    safety_source_evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1 | None = (
        None
    )
    aggregate_trade_observation: BinanceAggregateTradeObservationRecord | None = None

    def __post_init__(self) -> None:
        if (
            self.kind is not IngressItemKind.MARKET_EVENT
            and self.aggregate_trade_observation is not None
        ):
            raise ValueError("only market ingress may carry aggregate-trade REST provenance")
        if (
            self.kind is not IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE
            and self.safety_source_evidence is not None
        ):
            raise ValueError("only Binance safety ingress items may carry safety source evidence")
        if self.kind is IngressItemKind.MARKET_EVENT:
            if self.schema_version != "runtime-ingress-item/v2":
                raise ValueError("market ingress items require schema v2")
            if (
                self.adaptation_observation is not None
                or self.command_observation is not None
                or self.market_event is None
                or self.market_data_generation is None
            ):
                raise ValueError("market ingress items require one typed event and one generation")
            if isinstance(self.market_event, (MarketTrade, MarketAggregateTrade)):
                event_time = self.market_event.trade_time
            elif isinstance(self.market_event, MarketKline):
                event_time = self.market_event.event_time
            elif isinstance(
                self.market_event,
                (BestBidOffer, DepthDiff, DepthDerivedBBOObservation),
            ):
                event_time = self.market_event.event_time
            else:
                raise ValueError("unsupported market ingress event type")
            if self.event.source.system != self.market_data_generation.source_name:
                raise ValueError("market ingress source differs from its generation")
            if self.event.source_event_key != self.market_event.source_event_key:
                raise ValueError("market ingress source event key conflicts with typed event")
            if self.event.source_sequence != self.market_event.source_sequence:
                raise ValueError("market ingress source sequence conflicts with typed event")
            if self.event.event_time != event_time:
                raise ValueError("market ingress event time conflicts with typed event")
            if self.event.received_time != self.market_event.received_time:
                raise ValueError("market ingress receive time conflicts with typed event")
            if (
                isinstance(self.market_event, DepthDerivedBBOObservation)
                and self.market_event.transport_generation_identity
                != self.market_data_generation.source_identity
            ):
                raise ValueError(
                    "depth-derived BBO transport generation identity conflicts with "
                    "market-data generation"
                )
            if isinstance(self.market_event, MarketKline):
                _validate_kline_ingress(self)
            aggregate_record = self.aggregate_trade_observation
            if isinstance(self.market_event, MarketAggregateTrade):
                rest_claimed = (
                    self.event.schema == "binance-spot-aggregate-trade-rest/v1"
                    or self.event.source.stream == "aggTrades-rest"
                )
                if rest_claimed and not isinstance(
                    aggregate_record, BinanceAggregateTradeObservationRecord
                ):
                    raise ValueError("aggregate-trade ingress requires typed REST provenance")
                if aggregate_record is not None:
                    if not rest_claimed:
                        raise ValueError(
                            "REST provenance requires a REST-identified aggregate event"
                        )
                    observation = aggregate_record.observation
                    if (
                        aggregate_record.generation != self.market_data_generation
                        or aggregate_record.policy_identity
                        != self.event.payload.get("market_data_policy_identity")
                        or observation.aggregate_trade != self.market_event
                        or observation.request_identity
                        != self.event.payload.get("rest_request_identity")
                        or observation.page_identity != self.event.payload.get("rest_page_identity")
                        or observation.page_position != self.event.payload.get("rest_page_position")
                        or observation.source_row_payload
                        != self.event.payload.get("source_payload")
                        or observation.source_row_payload_sha256
                        != self.event.payload.get("source_payload_sha256")
                        or observation.page_source_payload_sha256
                        != self.event.payload.get("rest_page_payload_sha256")
                    ):
                        raise ValueError(
                            "aggregate-trade REST provenance conflicts with ingress event"
                        )
                    _validate_aggregate_trade_rest_observation(observation)
            elif aggregate_record is not None:
                raise ValueError("only aggregate-trade ingress may carry REST provenance")
            return
        if self.kind is IngressItemKind.ALLOCATION_COMMITMENT:
            if (
                self.schema_version != "runtime-ingress-item/v3"
                or self.event.schema != "engineering-paper-allocation-commitment/v1"
                or self.adaptation_observation is not None
                or self.command_observation is not None
                or self.market_event is not None
                or self.market_data_generation is not None
            ):
                raise ValueError("allocation commitment ingress requires one typed event")
            return
        if self.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
            evidence = self.safety_source_evidence
            if (
                self.schema_version != "runtime-ingress-item/v4"
                or not isinstance(
                    evidence, (BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1)
                )
                or self.market_data_generation is None
                or self.market_event is not None
                or self.adaptation_observation is not None
                or self.command_observation is not None
            ):
                raise ValueError(
                    "Binance safety ingress requires typed source evidence and run generation"
                )
            expected_stream = (
                "server-time"
                if isinstance(evidence, BinanceServerTimeEvidenceV1)
                else "exchange-info"
            )
            expected_time = (
                evidence.server_time
                if isinstance(evidence, BinanceServerTimeEvidenceV1)
                else evidence.received_at
            )
            if (
                self.event.schema != "binance-safety-source-evidence/v1"
                or self.event.source.system != "binance-public"
                or self.event.source.stream != expected_stream
                or self.event.source_event_key != evidence.identity
                or self.event.event_time != expected_time
                or self.event.received_time != evidence.received_at
                or self.market_data_generation.source_name != "binance-public"
                or self.market_data_generation.source_identity == ""
            ):
                raise ValueError("Binance safety ingress event does not match source evidence")
            return
        if self.schema_version != "runtime-ingress-item/v1":
            raise ValueError("unsupported runtime ingress item schema")
        if self.market_event is not None or self.market_data_generation is not None:
            raise ValueError("non-market ingress items cannot carry market data")
        if self.aggregate_trade_observation is not None:
            raise ValueError("non-market ingress items cannot carry aggregate-trade provenance")
        if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
            if self.adaptation_observation is None or self.command_observation is not None:
                raise ValueError(
                    "adaptation ingress items must carry exactly one adaptation observation"
                )
            if self.event.schema != self.adaptation_observation.schema_version:
                raise ValueError("adaptation ingress event schema conflicts with observation")
            if self.event.source != self.adaptation_observation.source:
                raise ValueError("adaptation event source differs from its canonical observation")
            generation_identity = self.event.payload.get("generation_identity")
            if generation_identity is not None:
                if (
                    not isinstance(generation_identity, str)
                    or len(generation_identity) != 71
                    or not generation_identity.startswith("sha256:")
                    or any(
                        character not in "0123456789abcdef" for character in generation_identity[7:]
                    )
                    or self.event.source.system != "binance-public"
                    or self.event.source.stream != f"kline_1m:{generation_identity}"
                    or self.event.payload.get("observation_id")
                    != self.adaptation_observation.observation_id
                    or self.event.source_sequence != self.adaptation_observation.sequence_end
                    or self.event.event_time != self.adaptation_observation.event_time
                ):
                    raise ValueError("adaptation observation generation provenance is invalid")
        elif self.command_observation is None or self.adaptation_observation is not None:
            raise ValueError(
                "command acknowledgement items must carry exactly one dispatch observation"
            )

    @property
    def item_id(self) -> str:
        if self.kind is IngressItemKind.ALLOCATION_COMMITMENT:
            return self.event.event_id
        if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
            assert self.adaptation_observation is not None
            return self.adaptation_observation.observation_id
        if self.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT:
            assert self.command_observation is not None
            return self.command_observation.observation_id
        if self.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
            assert self.safety_source_evidence is not None
            assert self.market_data_generation is not None
            return content_identity(
                "runtime-binance-safety-ingress/v1",
                {
                    "evidence_identity": self.safety_source_evidence.identity,
                    "generation_identity": self.market_data_generation.source_identity,
                },
            )
        assert self.market_event is not None
        assert self.market_data_generation is not None
        return content_identity(
            "runtime-market-data-ingress/v1",
            {
                "event_id": self.event.event_id,
                "market_event_identity": self.market_event.content_identity,
                "generation_identity": self.market_data_generation.source_identity,
            },
        )

    @property
    def source_generation_identity(self) -> str:
        if self.market_data_generation is None:
            if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
                value = self.event.payload.get("generation_identity")
                return value if isinstance(value, str) else ""
            return ""
        return self.market_data_generation.source_identity


@dataclass(frozen=True, slots=True)
class ManagedCommandIntent:
    schema_version: str
    environment: str
    command_kind: CommandIntentKind
    causation_id: str
    correlation_id: str
    active_epoch_id: str
    proposed_epoch_id: str | None
    managed_order_id: str
    side: str
    quantity: ExactDecimal
    price: ExactDecimal | None
    order_style: str
    strategy_intent_id: str | None = None
    online_order_intent: CanonicalOnlineOrderIntentV1 | None = None
    exact_order_intent: ExactOrderIntent | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {"runtime-command-intent/v1", "runtime-command-intent/v2"}:
            raise ValueError("unsupported runtime command intent schema")
        identities = (
            self.causation_id,
            self.correlation_id,
            self.active_epoch_id,
            self.managed_order_id,
        )
        if any(not value for value in identities):
            raise ValueError("runtime command intent identities are required")
        if not self.managed_order_id.startswith("sha256:"):
            raise ValueError("managed order identity must be deterministic")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("command intent side must be BUY or SELL")
        if self.quantity.kind != "base_quantity" or self.quantity.decimal <= 0:
            raise ValueError("command intent quantity must be a positive base quantity")
        if self.price is not None and (self.price.kind != "price" or self.price.decimal <= 0):
            raise ValueError("command intent price must be a positive exact price when present")
        if not self.order_style:
            raise ValueError("command intent order style is required")
        if self.schema_version == "runtime-command-intent/v1":
            if any((self.strategy_intent_id, self.online_order_intent, self.exact_order_intent)):
                raise ValueError("v1 command intent cannot carry canonical online order provenance")
            return
        online = self.online_order_intent
        exact = self.exact_order_intent
        if (
            self.environment != "ENGINEERING_PAPER"
            or self.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
        ):
            raise ValueError("v2 command intent is restricted to Engineering Paper rung placement")
        if (
            online is None
            or exact is None
            or not isinstance(self.strategy_intent_id, str)
            or not self.strategy_intent_id.startswith("sha256:")
        ):
            raise ValueError("v2 command intent requires canonical online order provenance")
        expected_order_id = content_identity(
            "managed-order-identity/v2",
            {
                "run_context_id": online.run_context_identity,
                "strategy_intent_id": self.strategy_intent_id,
            },
        )
        if self.managed_order_id != expected_order_id:
            raise ValueError("managed order identity does not match canonical strategy intent")
        if (
            self.managed_order_id != online.managed_order_id
            or self.active_epoch_id != online.grid_plan_epoch_id
            or self.proposed_epoch_id is not None
            or self.causation_id != online.causation_id
            or self.correlation_id != online.correlation_id
            or self.side != online.side
            or self.quantity != online.base_quantity
            or self.price != online.limit_price
            or self.order_style != "LIMIT"
        ):
            raise ValueError("command terms conflict with canonical online order intent")
        if (
            exact.strategy_intent_id != self.strategy_intent_id
            or exact.run_id != online.run_id
            or exact.allocation_id != online.allocation_id
            or exact.epoch_id != online.grid_plan_epoch_id
            or exact.rung_id != online.rung_id
            or exact.paired_rung_id != online.paired_rung_id
            or exact.side != online.side
            or exact.price != online.limit_price
            or exact.base_quantity != online.base_quantity
            or exact.fixed_quote_principal != online.fixed_quote_principal
            or exact.cause_id != online.causation_id
            or exact.origin_order_id != online.origin_order_id
            or exact.lot_id != online.inventory_lot_id
            or exact.paired_obligation_id != online.paired_obligation_id
            or exact.cycle_id != online.paired_cycle_id
        ):
            raise ValueError("canonical online order conflicts with exact strategy intent")

    @property
    def command_id(self) -> str:
        if self.schema_version == "runtime-command-intent/v1":
            return content_identity(
                "runtime-command-intent/v1",
                {
                    "schema_version": self.schema_version,
                    "environment": self.environment,
                    "command_kind": self.command_kind,
                    "causation_id": self.causation_id,
                    "correlation_id": self.correlation_id,
                    "active_epoch_id": self.active_epoch_id,
                    "proposed_epoch_id": self.proposed_epoch_id,
                    "managed_order_id": self.managed_order_id,
                    "side": self.side,
                    "quantity": self.quantity,
                    "price": self.price,
                    "order_style": self.order_style,
                },
            )
        return content_identity(self.schema_version, self)


@dataclass(frozen=True, slots=True)
class RuntimeSeed:
    schema_version: str
    run_id: str
    environment: str
    active_epoch: GridPlanEpoch
    active_epoch_started_at: DomainTime
    last_transition_completed_at: DomainTime | None
    transitions_in_current_day: int
    venue_rules: VenueRuleEvidence
    bootstrap_evidence: BootstrapEvidence
    admission_context: PlanAdmissionContext
    safety: SafetyEvaluation
    inventory_basis: InventoryBasis
    old_orders: tuple[OldEpochOrder, ...]
    late_fill_postings: tuple[LateFillPosting, ...]
    request_submitted: bool
    cancellation_submitted: bool
    reconciliation_complete: bool
    activation_committed: bool
    replacement_order_ids: tuple[str, ...] = ()
    grid_lifecycle: str = "ACTIVE"

    def __post_init__(self) -> None:
        object.__setattr__(self, "old_orders", tuple(self.old_orders))
        object.__setattr__(self, "late_fill_postings", tuple(self.late_fill_postings))
        object.__setattr__(self, "replacement_order_ids", tuple(sorted(self.replacement_order_ids)))
        if self.schema_version != "mode-isolated-runtime-seed/v1":
            raise ValueError("unsupported runtime seed schema")
        if not self.run_id.startswith("sha256:"):
            raise ValueError("runtime seed requires a deterministic run identity")
        if self.transitions_in_current_day < 0:
            raise ValueError("transition count must be non-negative")
        if not self.grid_lifecycle:
            raise ValueError("grid lifecycle is required")

    @property
    def seed_id(self) -> str:
        return content_identity("mode-isolated-runtime-seed/v1", self)

    def transition_facts(self, observation: AdaptationObservation) -> EpochTransitionFacts:
        return EpochTransitionFacts(
            schema_version="epoch-transition-facts/v1",
            decision_time=observation.event_time,
            active_epoch=self.active_epoch,
            active_epoch_started_at=self.active_epoch_started_at,
            last_transition_completed_at=self.last_transition_completed_at,
            transitions_in_current_day=self.transitions_in_current_day,
            observation=observation,
            derivation_causation_id=self.active_epoch.derivation_causation_id,
            venue_rules=self.venue_rules,
            bootstrap_evidence=self.bootstrap_evidence,
            admission_context=self.admission_context,
            safety=self.safety,
            inventory_basis=self.inventory_basis,
            old_orders=self.old_orders,
            late_fill_postings=self.late_fill_postings,
            request_submitted=self.request_submitted,
            cancellation_submitted=self.cancellation_submitted,
            reconciliation_complete=self.reconciliation_complete,
            activation_committed=self.activation_committed,
            replacement_order_ids=self.replacement_order_ids,
            operator_preempted=False,
            restart_boundaries=(),
            transition_requested_at=observation.event_time if self.request_submitted else None,
        )


@dataclass(frozen=True, slots=True)
class AdapterDispatchResult:
    schema_version: str
    command_id: str
    transmitted: bool
    ingress_item: RuntimeIngressItem | None
    reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-adapter-dispatch-result/v1":
            raise ValueError("unsupported adapter dispatch result schema")
        if not self.command_id.startswith("sha256:"):
            raise ValueError("adapter dispatch result requires a deterministic command identity")
        if not self.reason:
            raise ValueError("adapter dispatch result requires a reason")
        if not self.transmitted and self.ingress_item is not None:
            raise ValueError(
                "non-transmitted dispatch results cannot contain a transport acknowledgement"
            )


def make_adaptation_ingress_item(
    event: CanonicalEvent,
    observation: AdaptationObservation,
) -> RuntimeIngressItem:
    return RuntimeIngressItem(
        schema_version="runtime-ingress-item/v1",
        kind=IngressItemKind.ADAPTATION_OBSERVATION,
        event=event,
        adaptation_observation=observation,
    )


def make_market_data_ingress_item(
    *,
    event: CanonicalEvent,
    market_event: _RuntimeMarketDataEvent,
    generation: MarketDataGeneration,
    aggregate_trade_observation: BinanceAggregateTradeObservationRecord | None = None,
) -> RuntimeIngressItem:
    return RuntimeIngressItem(
        schema_version="runtime-ingress-item/v2",
        kind=IngressItemKind.MARKET_EVENT,
        event=event,
        market_event=market_event,
        market_data_generation=generation,
        aggregate_trade_observation=aggregate_trade_observation,
    )


def _validate_kline_ingress(item: RuntimeIngressItem) -> None:
    observation = item.market_event
    generation = item.market_data_generation
    if not isinstance(observation, MarketKline) or generation is None:
        raise ValueError("closed-kline ingress is incomplete")
    payload = item.event.payload
    source_payload = payload.get("source_payload")
    source_payload_sha256 = payload.get("source_payload_sha256")
    if not isinstance(source_payload, str) or not isinstance(source_payload_sha256, str):
        raise ValueError("closed-kline ingress must retain exact source payload evidence")
    if hashlib.sha256(source_payload.encode("utf-8")).hexdigest() != source_payload_sha256:
        raise ValueError("closed-kline source payload checksum is invalid")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("closed-kline source payload contains duplicate fields")
            result[key] = value
        return result

    try:
        source = json.loads(source_payload, object_pairs_hook=unique_object)
    except (TypeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("closed-kline source payload is invalid JSON") from exc
    if not isinstance(source, dict):
        raise ValueError("closed-kline source payload must be a JSON object")
    data = source.get("data")
    if not isinstance(data, dict):
        raise ValueError("closed-kline source payload lacks the event object")
    raw_kline = data.get("k")
    if not isinstance(raw_kline, dict):
        raise ValueError("closed-kline source payload lacks the kline object")
    expected_payload = {
        "interval": observation.interval,
        "open_time_ms": observation.open_time_ms,
        "close_time_ms": observation.close_time_ms,
        "event_time_ms": data.get("E"),
        "open": observation.open,
        "high": observation.high,
        "low": observation.low,
        "close": observation.close,
        "volume": observation.volume,
        "source_payload": source_payload,
        "source_payload_sha256": source_payload_sha256,
    }
    event_time_ms = _domain_time_milliseconds(observation.event_time)
    if (
        source.get("stream") != f"{observation.symbol.lower()}@kline_1m"
        or data.get("e") != "kline"
        or data.get("s") != observation.symbol
        or raw_kline.get("s") != observation.symbol
        or raw_kline.get("i") != "1m"
        or raw_kline.get("x") is not True
        or type(raw_kline.get("t")) is not int
        or type(raw_kline.get("T")) is not int
        or type(data.get("E")) is not int
        or raw_kline.get("t") != observation.open_time_ms
        or raw_kline.get("T") != observation.close_time_ms
        or data.get("E") != event_time_ms
        or any(
            raw_kline.get(field) != getattr(observation, field_name)
            for field, field_name in (
                ("o", "open"),
                ("h", "high"),
                ("l", "low"),
                ("c", "close"),
                ("v", "volume"),
            )
        )
        or item.event.schema != "market-kline/v1"
        or item.event.source.system != "binance-public"
        or item.event.source.stream != source.get("stream")
        or item.event.source_event_key != observation.source_event_key
        or item.event.source_sequence != observation.source_sequence
        or item.event.event_time != observation.event_time
        or item.event.received_time != observation.received_time
        or item.event.correlation_id != generation.source_identity
        or item.event.payload != expected_payload
        or generation.source_name != "binance-public"
    ):
        raise ValueError("closed-kline ingress differs from its source payload or generation")


def _validate_aggregate_trade_rest_observation(
    value: BinanceAggregateTradeRestObservation,
) -> None:
    trade = value.aggregate_trade
    expected_request = content_identity(
        "binance-aggregate-trade-rest-request/v1",
        {
            "endpoint": value.endpoint,
            "symbol": trade.symbol,
            "requested_from_id": value.requested_from_id,
            "limit": value.limit,
            "request_started_at": value.request_started_at,
        },
    )
    expected_page = content_identity(
        "binance-aggregate-trade-rest-page/v1",
        {
            "request_identity": expected_request,
            "response_received_at": value.response_received_at,
            "request_duration_seconds": value.request_duration_seconds,
            "source_payload_sha256": value.page_source_payload_sha256,
        },
    )
    try:
        row = json.loads(value.source_row_payload)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("aggregate-trade source row is not valid JSON") from exc
    if (
        not isinstance(row, dict)
        or set(row) != {"a", "p", "q", "f", "l", "T", "m", "M"}
        or type(row["a"]) is not int
        or type(row["f"]) is not int
        or type(row["l"]) is not int
        or type(row["T"]) is not int
        or type(row["m"]) is not bool
        or type(row["M"]) is not bool
        or str(row["a"]) != str(trade.aggregate_id)
        or str(row["f"]) != str(trade.first_trade_id)
        or str(row["l"]) != str(trade.last_trade_id)
        or str(row["p"]) != trade.price
        or str(row["q"]) != trade.quantity
        or row["m"] is not trade.buyer_is_maker
        or row["M"] is not trade.is_best_match
        or DomainTime(datetime.fromtimestamp(row["T"] / 1000, tz=UTC)) != trade.trade_time
        or value.request_identity != expected_request
        or value.page_identity != expected_page
    ):
        raise ValueError("aggregate-trade REST row or request/page identity is inconsistent")
