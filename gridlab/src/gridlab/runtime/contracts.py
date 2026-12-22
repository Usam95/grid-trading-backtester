from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from functools import cached_property
from typing import Any, Literal, TypeAlias

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.adaptation import AdaptationObservation
from gridlab.canonical.epoch_transition import EpochTransitionFacts, LateFillPosting, OldEpochOrder
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence, PlanAdmissionContext
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition, LossFacts, SafetyEvaluation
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
from gridlab.runtime.testnet_clock_policy import TESTNET_CLOCK_POLICY, evaluate_clock_policy

from gridlab.runtime.testnet_identity import TestnetAccountMarker, TestnetGeneration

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
    TESTNET_AUTHENTICATED_OBSERVATION = "TESTNET_AUTHENTICATED_OBSERVATION"
    TESTNET_PLAN_ADMISSION = "TESTNET_PLAN_ADMISSION"
    TESTNET_CANCEL_REQUEST = "TESTNET_CANCEL_REQUEST"
    TESTNET_FILL_REACTION_ADMISSION = "TESTNET_FILL_REACTION_ADMISSION"


class CommandIntentKind(str, Enum):
    BOOTSTRAP_BUY = "BOOTSTRAP_BUY"
    PLACE_RUNG_ORDER = "PLACE_RUNG_ORDER"
    DIAGNOSTIC_LIMIT_ORDER = "DIAGNOSTIC_LIMIT_ORDER"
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


_TESTNET_ORDER_UPDATE_SCHEMA = "testnet-order-update/v1"
_TESTNET_EXECUTION_SCHEMA = "testnet-execution/v1"
_TESTNET_ACCOUNT_STATE_SCHEMA = "testnet-account-state/v1"
_TESTNET_ASSET_BALANCE_SCHEMA = "testnet-asset-balance/v1"
_TESTNET_INGRESS_SCHEMA = "runtime-ingress-item/v5"


def _require_sha256(value: str, *, name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 71
        or not value.startswith("sha256:")
        or any(character not in "0123456789abcdef" for character in value[7:])
    ):
        raise ValueError(f"{name} must be a canonical sha256 identity")


def _validate_testnet_scope(
    *,
    environment: str,
    account_scope_id: str,
    generation_id: str,
    symbol: str,
    source_channel: str,
    source_event_identity: str,
    source_payload_sha256: str,
) -> None:
    if environment != "testnet":
        raise ValueError("authenticated event environment must be testnet")
    if any(not isinstance(value, str) or not value for value in (account_scope_id, generation_id)):
        raise ValueError("authenticated event account scope and generation are required")
    if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
        raise ValueError("authenticated event symbol must be uppercase")
    if not isinstance(source_channel, str) or not source_channel:
        raise ValueError("authenticated event source channel is required")
    if not isinstance(source_event_identity, str) or not source_event_identity:
        raise ValueError("authenticated event provenance identity is required")
    _require_sha256(source_payload_sha256, name="source payload digest")


def _validate_testnet_amount(
    value: ExactDecimal,
    *,
    name: str,
    positive: bool = False,
    kind: str = "native_asset_quantity",
) -> None:
    if (
        not isinstance(value, ExactDecimal)
        or value.kind != kind
        or value.decimal < 0
        or (positive and value.decimal <= 0)
    ):
        qualifier = "positive" if positive else "non-negative"
        raise ValueError(f"{name} must be a {qualifier} {kind.replace('_', ' ')}")


@dataclass(frozen=True, slots=True)
class TestnetOrderUpdate:
    __test__ = False

    schema_version: str
    environment: str
    account_scope_id: str
    generation_id: str
    symbol: str
    client_order_id: str
    venue_order_id: str
    execution_type: str | None
    order_status: str
    original_base_quantity: ExactDecimal
    cumulative_base_quantity: ExactDecimal
    cumulative_quote_quantity: ExactDecimal
    exchange_update_time: DomainTime
    received_time: DomainTime
    source_channel: str
    source_event_identity: str
    source_payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != _TESTNET_ORDER_UPDATE_SCHEMA:
            raise ValueError("unsupported Testnet order update schema")
        _validate_testnet_scope(
            environment=self.environment,
            account_scope_id=self.account_scope_id,
            generation_id=self.generation_id,
            symbol=self.symbol,
            source_channel=self.source_channel,
            source_event_identity=self.source_event_identity,
            source_payload_sha256=self.source_payload_sha256,
        )
        if any(
            not isinstance(value, str) or not value
            for value in (self.client_order_id, self.venue_order_id, self.order_status)
        ):
            raise ValueError("Testnet order updates require client, venue, and status identities")
        if self.execution_type is not None and (
            not isinstance(self.execution_type, str) or not self.execution_type
        ):
            raise ValueError("Testnet execution type must be null or a non-empty string")
        for name in (
            "original_base_quantity",
            "cumulative_base_quantity",
            "cumulative_quote_quantity",
        ):
            _validate_testnet_amount(
                getattr(self, name),
                name=name,
                positive=name == "original_base_quantity",
            )
        if self.cumulative_base_quantity.decimal > self.original_base_quantity.decimal:
            raise ValueError("Testnet cumulative base quantity exceeds original order quantity")
        if (self.cumulative_base_quantity.decimal == 0) != (
            self.cumulative_quote_quantity.decimal == 0
        ):
            raise ValueError(
                "Testnet cumulative base and quote quantities must become positive together"
            )
        if not isinstance(self.exchange_update_time, DomainTime) or not isinstance(
            self.received_time, DomainTime
        ):
            raise TypeError("Testnet order update times must be DomainTime values")

    @property
    def update_identity(self) -> str:
        return content_identity(
            "binance-testnet-order-update/v1",
            {
                "environment": self.environment,
                "account_scope_id": self.account_scope_id,
                "generation_id": self.generation_id,
                "symbol": self.symbol,
                "client_order_id": self.client_order_id,
                "venue_order_id": self.venue_order_id,
                "execution_type": self.execution_type,
                "order_status": self.order_status,
                "original_base_quantity": self.original_base_quantity,
                "cumulative_base_quantity": self.cumulative_base_quantity,
                "cumulative_quote_quantity": self.cumulative_quote_quantity,
                "exchange_update_time": self.exchange_update_time,
            },
        )


@dataclass(frozen=True, slots=True)
class TestnetExecution:
    __test__ = False

    schema_version: str
    environment: str
    account_scope_id: str
    generation_id: str
    symbol: str
    client_order_id: str | None
    venue_order_id: str
    trade_id: int
    side: str
    last_base_quantity: ExactDecimal
    last_quote_quantity: ExactDecimal
    last_price: ExactDecimal
    commission_quantity: ExactDecimal
    commission_asset: str | None
    exchange_transaction_time: DomainTime
    received_time: DomainTime
    source_channel: str
    source_event_identity: str
    source_payload_sha256: str
    managed_order_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != _TESTNET_EXECUTION_SCHEMA:
            raise ValueError("unsupported Testnet execution schema")
        _validate_testnet_scope(
            environment=self.environment,
            account_scope_id=self.account_scope_id,
            generation_id=self.generation_id,
            symbol=self.symbol,
            source_channel=self.source_channel,
            source_event_identity=self.source_event_identity,
            source_payload_sha256=self.source_payload_sha256,
        )
        if self.client_order_id is not None and (
            not isinstance(self.client_order_id, str) or not self.client_order_id
        ):
            raise ValueError("Testnet client order identity must be null or non-empty")
        if not isinstance(self.venue_order_id, str) or not self.venue_order_id:
            raise ValueError("Testnet execution requires a venue order identity")
        if type(self.trade_id) is not int or self.trade_id < 0:
            raise ValueError("Testnet execution trade ID must be a non-negative integer, never -1")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("Testnet execution side must be BUY or SELL")
        for name in (
            "last_base_quantity",
            "last_quote_quantity",
            "commission_quantity",
        ):
            _validate_testnet_amount(
                getattr(self, name), name=name, positive=name != "commission_quantity"
            )
        if self.last_price.kind != "price" or self.last_price.decimal <= 0:
            raise ValueError("Testnet execution price must be a positive exact price")
        if self.commission_asset is None and self.commission_quantity.decimal != 0:
            raise ValueError("a non-zero Testnet commission requires its actual asset")
        if self.commission_asset is not None and (
            not isinstance(self.commission_asset, str)
            or not self.commission_asset
            or self.commission_asset != self.commission_asset.upper()
        ):
            raise ValueError("Testnet commission asset must be uppercase or null")
        if not isinstance(self.exchange_transaction_time, DomainTime) or not isinstance(
            self.received_time, DomainTime
        ):
            raise TypeError("Testnet execution times must be DomainTime values")
        if self.managed_order_id is not None:
            _require_sha256(self.managed_order_id, name="managed order identity")

    @property
    def execution_identity(self) -> str:
        return content_identity(
            "binance-testnet-trade/v1",
            {
                "environment": self.environment,
                "account_scope_id": self.account_scope_id,
                "generation_id": self.generation_id,
                "symbol": self.symbol,
                "trade_id": self.trade_id,
            },
        )

    @property
    def economic_facts(self) -> dict[str, Any]:
        # REST myTrades omits clientOrderId; it is not an economic fact.
        return {
            "environment": self.environment,
            "account_scope_id": self.account_scope_id,
            "generation_id": self.generation_id,
            "symbol": self.symbol,
            "venue_order_id": self.venue_order_id,
            "trade_id": self.trade_id,
            "side": self.side,
            "last_base_quantity": self.last_base_quantity,
            "last_quote_quantity": self.last_quote_quantity,
            "last_price": self.last_price,
            "commission_quantity": self.commission_quantity,
            "commission_asset": self.commission_asset,
            "exchange_transaction_time": self.exchange_transaction_time,
        }

    @property
    def economic_facts_identity(self) -> str:
        return content_identity("binance-testnet-trade-economics/v1", self.economic_facts)


class TestnetExecutionConflict(ValueError):
    """One stable Testnet trade identity was reported with conflicting economics."""


@dataclass(frozen=True, slots=True)
class TestnetUnresolvedFinancialFactV1:
    """An authenticated managed execution retained when its economics cannot post."""

    __test__ = False

    schema_version: str
    execution: TestnetExecution
    managed_order_id: str
    reason: str
    recorded_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-unresolved-financial-fact/v1":
            raise ValueError("unsupported Testnet unresolved financial fact schema")
        if type(self.execution) is not TestnetExecution:
            raise TypeError("unresolved Testnet financial fact requires its exact execution")
        _require_sha256(self.managed_order_id, name="managed order identity")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("unresolved Testnet financial fact requires a reason")
        if not isinstance(self.recorded_at, DomainTime):
            raise TypeError("unresolved Testnet financial fact time must be DomainTime")

    @property
    def execution_identity(self) -> str:
        return self.execution.execution_identity

    @property
    def identity(self) -> str:
        return content_identity("testnet-unresolved-financial-fact/v1", self)


@dataclass(frozen=True, slots=True)
class TestnetAssetBalance:
    __test__ = False

    asset: str
    free: ExactDecimal
    locked: ExactDecimal
    schema_version: str = _TESTNET_ASSET_BALANCE_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != _TESTNET_ASSET_BALANCE_SCHEMA:
            raise ValueError("unsupported Testnet asset balance schema")
        if (
            not isinstance(self.asset, str)
            or not self.asset
            or self.asset != self.asset.upper()
            or not self.asset.isalnum()
        ):
            raise ValueError("Testnet balance asset must be uppercase alphanumeric")
        _validate_testnet_amount(self.free, name="free")
        _validate_testnet_amount(self.locked, name="locked")


@dataclass(frozen=True, slots=True)
class TestnetUnmanagedBalanceDeltaV1:
    __test__ = False

    """Report unrelated account assets against the run's first full snapshot."""

    schema_version: str
    asset: str
    baseline_free: ExactDecimal
    baseline_locked: ExactDecimal
    current_free: ExactDecimal
    current_locked: ExactDecimal
    free_change: ExactDecimal
    locked_change: ExactDecimal

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-unmanaged-balance-delta/v1":
            raise ValueError("unsupported Testnet unmanaged balance delta schema")
        if not isinstance(self.asset, str) or not self.asset or self.asset != self.asset.upper():
            raise ValueError("unmanaged Testnet balance asset must be uppercase")
        for name in ("baseline_free", "baseline_locked", "current_free", "current_locked"):
            _validate_testnet_amount(getattr(self, name), name=name)
        for name in ("free_change", "locked_change"):
            value = getattr(self, name)
            if not isinstance(value, ExactDecimal) or value.kind != "native_asset_quantity":
                raise ValueError(f"{name} must be an exact native asset quantity")
        if self.free_change.decimal != self.current_free.decimal - self.baseline_free.decimal:
            raise ValueError("unmanaged free balance change does not match the baseline")
        if self.locked_change.decimal != self.current_locked.decimal - self.baseline_locked.decimal:
            raise ValueError("unmanaged locked balance change does not match the baseline")


@dataclass(frozen=True, slots=True)
class TestnetAccountState:
    __test__ = False

    schema_version: str
    environment: str
    account_scope_id: str
    generation_id: str
    observation_kind: Literal["account_snapshot", "changed_balances"]
    balances: tuple[TestnetAssetBalance, ...]
    exchange_update_time: DomainTime
    received_time: DomainTime
    source_channel: str
    source_event_identity: str
    source_payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != _TESTNET_ACCOUNT_STATE_SCHEMA:
            raise ValueError("unsupported Testnet account-state schema")
        if self.observation_kind not in {"account_snapshot", "changed_balances"}:
            raise ValueError("Testnet account-state observation kind is invalid")
        if self.environment != "testnet":
            raise ValueError("authenticated account state must use the Testnet environment")
        if not self.account_scope_id or not self.generation_id:
            raise ValueError("Testnet account state requires account scope and generation")
        _validate_testnet_scope(
            environment=self.environment,
            account_scope_id=self.account_scope_id,
            generation_id=self.generation_id,
            symbol="ACCOUNT",
            source_channel=self.source_channel,
            source_event_identity=self.source_event_identity,
            source_payload_sha256=self.source_payload_sha256,
        )
        balances = tuple(self.balances)
        if any(type(balance) is not TestnetAssetBalance for balance in balances):
            raise TypeError("Testnet account state requires typed asset balances")
        if len({balance.asset for balance in balances}) != len(balances):
            raise ValueError("Testnet account state cannot repeat an asset")
        object.__setattr__(self, "balances", balances)
        if not isinstance(self.exchange_update_time, DomainTime) or not isinstance(
            self.received_time, DomainTime
        ):
            raise TypeError("Testnet account-state times must be DomainTime values")

    @property
    def state_identity(self) -> str:
        identity = {
            "environment": self.environment,
            "account_scope_id": self.account_scope_id,
            "generation_id": self.generation_id,
            "observation_kind": self.observation_kind,
            "balances": tuple(sorted(self.balances, key=lambda item: item.asset)),
            "exchange_update_time": self.exchange_update_time,
        }
        if self.observation_kind == "account_snapshot":
            # REST polls can return byte-identical balances and exchange update
            # times. Retain each local observation so reconciliation can use
            # its fresh receipt time instead of the original poll's time.
            identity["source_event_identity"] = self.source_event_identity
        return content_identity(
            "binance-testnet-account-state/v1",
            identity,
        )


@dataclass(frozen=True, slots=True)
class TestnetDiagnosticQuoteEvidenceV1:
    """One bounded REST book-ticker snapshot for a diagnostic Testnet order.

    The Binance bookTicker endpoint does not provide an exchange event time.
    This contract therefore records local request/response timing and source
    identity without implying WebSocket generation continuity.
    """

    __test__ = False

    schema_version: str
    environment: str
    symbol: str
    bid_price: ExactDecimal
    ask_price: ExactDecimal
    request_started_at: DomainTime
    response_received_at: DomainTime
    method: str
    path: str
    status_code: int
    response_payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-diagnostic-quote-evidence/v1":
            raise ValueError("unsupported Testnet diagnostic quote evidence schema")
        if self.environment != "testnet":
            raise ValueError("diagnostic quote evidence must be isolated to Testnet")
        if not self.symbol or self.symbol != self.symbol.upper() or not self.symbol.isalnum():
            raise ValueError("diagnostic quote symbol must be uppercase alphanumeric")
        if (
            self.bid_price.kind != "price"
            or self.ask_price.kind != "price"
            or self.bid_price.decimal <= 0
            or self.ask_price.decimal < self.bid_price.decimal
        ):
            raise ValueError("diagnostic quote must carry a positive, non-crossed bid/ask")
        if self.method != "GET" or self.path != "/api/v3/ticker/bookTicker":
            raise ValueError(
                "diagnostic quote requires the explicit public Spot bookTicker endpoint"
            )
        if self.status_code != 200:
            raise ValueError("diagnostic quote requires a successful REST response")
        if self.response_received_at.value < self.request_started_at.value:
            raise ValueError("diagnostic quote response cannot precede its request")
        if (
            not self.response_payload_sha256.startswith("sha256:")
            or len(self.response_payload_sha256) != 71
            or any(
                character not in "0123456789abcdef"
                for character in self.response_payload_sha256[7:]
            )
        ):
            raise ValueError("diagnostic quote requires its exact response payload digest")

    @property
    def identity(self) -> str:
        return content_identity("testnet-diagnostic-quote-evidence/v1", self)


@dataclass(frozen=True, slots=True)
class TestnetDiagnosticReadinessV1:
    """One decision-boundary bundle for a non-strategy Testnet order."""

    __test__ = False

    schema_version: str
    run_id: str
    account_scope_id: str
    generation_id: str
    observed_at: DomainTime
    quote_evidence: TestnetDiagnosticQuoteEvidenceV1
    venue_rules_id: str
    venue_rules_observed_at: DomainTime
    clock_evidence: ClockEvidence
    account_snapshot_identity: str
    account_received_at: DomainTime
    account_reconciliation_identity: str
    rest_overlap_identity: str
    allocation_fingerprint: str
    allocation_processing_position: int
    order_quote_principal: ExactDecimal
    clock_calibration_identity: str
    clock_sample_age_seconds: Decimal
    clock_sample_round_trip_ms: Decimal
    clock_calibration_uncertainty_ms: Decimal
    clock_validation_age_seconds: Decimal
    clock_validation_round_trip_ms: Decimal
    corrected_time_uncertainty_ms: Decimal
    corrected_time_residual_ms: Decimal

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-diagnostic-readiness/v1":
            raise ValueError("unsupported Testnet diagnostic readiness schema")
        for value, name in (
            (self.run_id, "run identity"),
            (self.generation_id, "account generation"),
            (self.venue_rules_id, "venue rules identity"),
            (self.account_snapshot_identity, "account snapshot identity"),
            (self.account_reconciliation_identity, "account reconciliation identity"),
            (self.rest_overlap_identity, "REST overlap identity"),
            (self.allocation_fingerprint, "allocation fingerprint"),
            (self.clock_calibration_identity, "clock calibration identity"),
        ):
            _require_sha256(value, name=name)
        if not self.account_scope_id:
            raise ValueError("diagnostic readiness requires an isolated account scope")
        if type(self.quote_evidence) is not TestnetDiagnosticQuoteEvidenceV1:
            raise TypeError("diagnostic readiness requires typed REST quote evidence")
        if self.quote_evidence.environment != "testnet":
            raise ValueError("diagnostic readiness quote is outside Testnet")
        if type(self.clock_evidence) is not ClockEvidence:
            raise TypeError("diagnostic readiness requires observed calibrated clock evidence")
        if self.clock_evidence.condition is not EvidenceCondition.HEALTHY:
            raise ValueError("diagnostic readiness requires a healthy calibrated clock")
        if (
            type(self.allocation_processing_position) is not int
            or self.allocation_processing_position <= 0
        ):
            raise ValueError("diagnostic readiness requires a committed allocation journal")
        if (
            type(self.order_quote_principal) is not ExactDecimal
            or self.order_quote_principal.kind != "quote_quantity"
            or self.order_quote_principal.decimal <= 0
        ):
            raise ValueError("diagnostic readiness requires an exact positive order principal")
        quality = (
            self.clock_sample_age_seconds,
            self.clock_sample_round_trip_ms,
            self.clock_calibration_uncertainty_ms,
            self.clock_validation_age_seconds,
            self.clock_validation_round_trip_ms,
            self.corrected_time_uncertainty_ms,
            self.corrected_time_residual_ms,
        )
        if any(type(value) is not Decimal or not value.is_finite() for value in quality):
            raise TypeError("diagnostic readiness clock quality values must be finite Decimals")
        if (
            self.clock_sample_age_seconds < 0
            or self.clock_sample_age_seconds > TESTNET_CLOCK_POLICY.max_sample_age_seconds
            or self.clock_validation_age_seconds < 0
            or self.clock_validation_age_seconds > TESTNET_CLOCK_POLICY.max_sample_age_seconds
            or self.clock_sample_round_trip_ms < 0
            or self.clock_sample_round_trip_ms > TESTNET_CLOCK_POLICY.max_sample_round_trip_ms
            or self.clock_validation_round_trip_ms < 0
            or self.clock_validation_round_trip_ms > TESTNET_CLOCK_POLICY.max_sample_round_trip_ms
            or self.clock_calibration_uncertainty_ms < 0
            or self.clock_calibration_uncertainty_ms
            > TESTNET_CLOCK_POLICY.max_correction_uncertainty_ms
            or self.corrected_time_uncertainty_ms < 0
            or not evaluate_clock_policy(
                self.corrected_time_residual_ms, self.corrected_time_uncertainty_ms
            ).accepted
        ):
            raise ValueError(
                "diagnostic readiness clock calibration quality exceeds its safety bounds"
            )
        for timestamp, name in (
            (self.observed_at, "readiness decision time"),
            (self.venue_rules_observed_at, "venue rules observation time"),
            (self.account_received_at, "account receipt time"),
        ):
            if not isinstance(timestamp, DomainTime):
                raise TypeError(f"{name} must be DomainTime")
        for received_at, label in (
            (self.quote_evidence.response_received_at, "REST quote"),
            (self.account_received_at, "account snapshot"),
            (self.clock_evidence.response_received_at, "clock observation"),
        ):
            age = self.observed_at.value - received_at.value
            if age < timedelta(0) or age > timedelta(seconds=5):
                raise ValueError(
                    f"diagnostic readiness {label} is outside the five-second safety gate"
                )
        rules_age = self.observed_at.value - self.venue_rules_observed_at.value
        if rules_age < timedelta(0) or rules_age > timedelta(minutes=15):
            raise ValueError("diagnostic readiness venue rules are stale or future-dated")
        if (
            self.quote_evidence.symbol == ""
            or self.quote_evidence.response_received_at.value > self.observed_at.value
        ):
            raise ValueError("diagnostic readiness quote is missing or future-dated")

    @property
    def identity(self) -> str:
        return content_identity("testnet-diagnostic-readiness/v1", self)


MAX_TESTNET_STRATEGY_MANAGED_CAPITAL_QUOTE = 160

_MAX_TESTNET_SMOKE_DURATION_SECONDS = 300
_EXTENDED_TESTNET_STRATEGY_DURATIONS_SECONDS = frozenset({3_600, 21_600, 86_400, 259_200})


def validate_testnet_active_duration_seconds(purpose: str, duration_seconds: object) -> int:
    """Validate the bounded active duration for a Testnet run purpose.

    Existing strategy durations through five minutes remain valid. Longer
    strategy runs are admitted only at the explicitly supported checkpoints;
    order-lifecycle smoke remains capped at five minutes.
    """
    if type(duration_seconds) is not int:
        raise ValueError("active duration must be an integer number of seconds")
    if purpose == "order_lifecycle_smoke":
        if not 1 <= duration_seconds <= _MAX_TESTNET_SMOKE_DURATION_SECONDS:
            raise ValueError("smoke active duration must be between 1 and 300 seconds")
    elif purpose == "strategy_run":
        if not (
            1 <= duration_seconds <= _MAX_TESTNET_SMOKE_DURATION_SECONDS
            or duration_seconds in _EXTENDED_TESTNET_STRATEGY_DURATIONS_SECONDS
        ):
            raise ValueError(
                "strategy active duration must be from 1 to 300 seconds or one of "
                "3600, 21600, 86400, or 259200 seconds"
            )
    else:
        raise ValueError("Testnet run purpose is invalid")
    return duration_seconds


TESTNET_FILL_OBSERVATION_PROFILE = "ethusdt-fill-observation-6h"
TESTNET_FILL_OBSERVATION_CANDIDATES = {
    "five-150": (5, "0.015", "0.020"),
    "five-100": (5, "0.010", "0.015"),
    "five-250": (5, "0.025", "0.030"),
    "three-100": (3, "0.010", "0.015"),
}
TESTNET_FILL_OBSERVATION_MAX_INTENTS = 60


@dataclass(frozen=True, slots=True)
class TestnetRunLimitsV1:
    __test__ = False

    schema_version: str
    purpose: Literal["order_lifecycle_smoke", "strategy_run"]
    max_open_managed_orders: int
    max_new_placement_intents: int
    max_order_quote_notional: ExactDecimal
    max_cumulative_quote_notional: ExactDecimal | None
    max_managed_capital_quote_equivalent: ExactDecimal
    fee_headroom_quote_equivalent: ExactDecimal
    readiness_deadline_seconds: int
    active_duration_seconds: int
    fill_observation_candidate: str | None = None

    def identity_payload(self) -> dict[str, object]:
        # Preserve identities of journals and previews created without the
        # named profile before the optional discriminator was introduced.
        return {
            entry.name: identity_payload(getattr(self, entry.name))
            for entry in fields(self)
            if entry.name != "fill_observation_candidate"
            or self.fill_observation_candidate is not None
        }

    @property
    def extended_strategy_duration(self) -> bool:
        return (
            self.purpose == "strategy_run"
            and self.active_duration_seconds > _MAX_TESTNET_SMOKE_DURATION_SECONDS
        )

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-run-limits/v1":
            raise ValueError("unsupported Testnet run limits schema")
        if self.purpose not in {"order_lifecycle_smoke", "strategy_run"}:
            raise ValueError("Testnet run purpose is invalid")
        if min(self.max_open_managed_orders, self.max_new_placement_intents) <= 0:
            raise ValueError("Testnet order and placement limits must be positive")
        if (
            type(self.readiness_deadline_seconds) is not int
            or not 1 <= self.readiness_deadline_seconds <= _MAX_TESTNET_SMOKE_DURATION_SECONDS
        ):
            raise ValueError("Testnet readiness deadline must be from 1 to 300 seconds")
        validate_testnet_active_duration_seconds(self.purpose, self.active_duration_seconds)
        if self.fill_observation_candidate is not None and (
            self.fill_observation_candidate not in TESTNET_FILL_OBSERVATION_CANDIDATES
            or self.purpose != "strategy_run"
            or self.active_duration_seconds != 21_600
        ):
            raise ValueError(
                "the fill-observation candidate requires the named six-hour strategy profile"
            )
        for name in (
            "max_order_quote_notional",
            "max_managed_capital_quote_equivalent",
            "fee_headroom_quote_equivalent",
        ):
            _validate_testnet_amount(
                getattr(self, name),
                name=name,
                positive=name != "fee_headroom_quote_equivalent",
                kind="quote_quantity",
            )
        if self.max_cumulative_quote_notional is not None:
            _validate_testnet_amount(
                self.max_cumulative_quote_notional,
                name="max_cumulative_quote_notional",
                positive=True,
                kind="quote_quantity",
            )
        if self.fee_headroom_quote_equivalent.decimal < 5:
            raise ValueError("Testnet fee headroom must reserve at least 5 quote units")
        if self.max_order_quote_notional.decimal > 25:
            raise ValueError("Testnet per-order quote-notional limit cannot exceed 25 quote units")
        if self.purpose == "order_lifecycle_smoke":
            if self.max_open_managed_orders > 1 or self.max_new_placement_intents > 2:
                raise ValueError(
                    "smoke limits cannot exceed one open order or two placement intents"
                )
            if self.max_cumulative_quote_notional is None:
                raise ValueError("smoke limits require an explicit cumulative quote-notional cap")
            if self.max_cumulative_quote_notional.decimal > 50:
                raise ValueError(
                    "smoke cumulative quote-notional limit cannot exceed 50 quote units"
                )
            if self.max_managed_capital_quote_equivalent.decimal > 55:
                raise ValueError("smoke managed-capital limit cannot exceed 55 quote units")
        else:
            intent_ceiling = (
                TESTNET_FILL_OBSERVATION_MAX_INTENTS if self.fill_observation_candidate else 8
            )
            if self.max_open_managed_orders > 4 or self.max_new_placement_intents > intent_ceiling:
                raise ValueError(
                    f"strategy limits cannot exceed four open orders or {intent_ceiling} intents"
                )
            if self.max_cumulative_quote_notional is not None:
                raise ValueError("strategy-run cumulative quote limit must remain unspecified")
            if (
                self.max_managed_capital_quote_equivalent.decimal
                > MAX_TESTNET_STRATEGY_MANAGED_CAPITAL_QUOTE
            ):
                raise ValueError(
                    "strategy managed-capital limit cannot exceed "
                    f"{MAX_TESTNET_STRATEGY_MANAGED_CAPITAL_QUOTE} quote units"
                )


@dataclass(frozen=True, slots=True)
class TestnetRuntimeContextV1:
    __test__ = False

    schema_version: str
    account_scope_id: str
    generation_id: str
    allocation_id: str
    base_asset: str
    quote_asset: str
    limits: TestnetRunLimitsV1
    testnet_generation: TestnetGeneration
    origin_account_marker: TestnetAccountMarker
    fee_reserves: tuple[TestnetFeeReserveV1, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-runtime-context/v1":
            raise ValueError("unsupported Testnet runtime context schema")
        if any(
            not isinstance(value, str) or not value
            for value in (self.account_scope_id, self.generation_id, self.allocation_id)
        ):
            raise ValueError("Testnet runtime scope identities are required")
        if (
            not self.base_asset
            or not self.quote_asset
            or self.base_asset == self.quote_asset
            or self.quote_asset != "USDT"
            or any(
                value != value.upper() or not value.isalnum()
                for value in (self.base_asset, self.quote_asset)
            )
        ):
            raise ValueError(
                "Ticket 164 Testnet runtime requires uppercase base and USDT quote assets"
            )
        if type(self.limits) is not TestnetRunLimitsV1:
            raise TypeError("Testnet runtime context requires typed run limits")
        if self.limits.fill_observation_candidate is not None and self.base_asset != "ETH":
            raise ValueError("the named fill-observation strategy requires ETHUSDT")
        if type(self.testnet_generation) is not TestnetGeneration:
            raise TypeError("Testnet runtime context requires the authenticated account generation")
        if type(self.origin_account_marker) is not TestnetAccountMarker:
            raise TypeError("Testnet runtime context requires its authenticated origin marker")
        if (
            self.testnet_generation.generation_id != self.generation_id
            or self.testnet_generation.origin_marker_id != self.origin_account_marker.marker_id
        ):
            raise ValueError("Testnet runtime generation does not bind its origin marker")
        reserves = tuple(self.fee_reserves)
        if any(type(reserve) is not TestnetFeeReserveV1 for reserve in reserves):
            raise TypeError("Testnet fee reserves must use the exact typed reserve contract")
        if any(reserve.asset in {self.base_asset, self.quote_asset} for reserve in reserves):
            raise ValueError("third-asset fee reserves cannot repeat the base or quote asset")
        if len({reserve.asset for reserve in reserves}) != len(reserves):
            raise ValueError("Testnet runtime cannot repeat a fee-reserve asset")
        object.__setattr__(self, "fee_reserves", tuple(sorted(reserves, key=lambda x: x.asset)))

    @property
    def identity(self) -> str:
        return content_identity("testnet-runtime-context/v1", self)


@dataclass(frozen=True, slots=True)
class TestnetFeeReserveV1:
    __test__ = False

    asset: str
    quantity: ExactDecimal

    def __post_init__(self) -> None:
        if (
            not isinstance(self.asset, str)
            or not self.asset
            or self.asset != self.asset.upper()
            or not self.asset.isalnum()
        ):
            raise ValueError("Testnet fee-reserve asset must be uppercase alphanumeric")
        _validate_testnet_amount(
            self.quantity,
            name="fee reserve quantity",
            positive=True,
            kind="native_asset_quantity",
        )


@dataclass(frozen=True, slots=True)
class TestnetFeeReserveValuationV1:
    __test__ = False

    asset: str
    quantity: ExactDecimal
    bid_price: ExactDecimal
    quote_equivalent: ExactDecimal
    generation_id: str
    observed_at: DomainTime

    def __post_init__(self) -> None:
        if not self.asset or self.asset != self.asset.upper() or not self.asset.isalnum():
            raise ValueError("Testnet fee valuation asset must be uppercase alphanumeric")
        _validate_testnet_amount(
            self.quantity,
            name="fee reserve valuation quantity",
            positive=False,
            kind="native_asset_quantity",
        )
        _validate_testnet_amount(
            self.bid_price,
            name="fee reserve valuation bid",
            positive=True,
            kind="price",
        )
        _validate_testnet_amount(
            self.quote_equivalent,
            name="fee reserve quote equivalent",
            positive=False,
            kind="quote_quantity",
        )
        _require_sha256(self.generation_id, name="fee reserve market generation")
        if not isinstance(self.observed_at, DomainTime):
            raise TypeError("fee reserve valuation time must be DomainTime")


@dataclass(frozen=True, slots=True)
class TestnetLossValuationV1:
    __test__ = False

    schema_version: str
    valuation_sequence: int
    mark_identity: str
    generation_id: str
    symbol: str
    bid_price: ExactDecimal
    observed_at: DomainTime
    received_at: DomainTime
    conservative_equity: ExactDecimal
    high_water_mark: ExactDecimal
    baseline_identity: str
    allocation_fingerprint: str
    allocation_processing_position: int

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-loss-valuation/v1":
            raise ValueError("unsupported Testnet loss valuation schema")
        if self.valuation_sequence < 1:
            raise ValueError("Testnet loss valuation sequence must be positive")
        for value, name in (
            (self.mark_identity, "loss mark identity"),
            (self.generation_id, "loss valuation generation"),
            (self.baseline_identity, "loss valuation baseline identity"),
            (self.allocation_fingerprint, "loss valuation allocation fingerprint"),
        ):
            _require_sha256(value, name=name)
        if (
            type(self.allocation_processing_position) is not int
            or self.allocation_processing_position < 0
        ):
            raise ValueError("Testnet loss valuation allocation position must be non-negative")
        if not self.symbol:
            raise ValueError("Testnet loss valuation requires a symbol")
        _validate_testnet_amount(
            self.bid_price, name="loss valuation bid", positive=True, kind="price"
        )
        _validate_testnet_amount(
            self.conservative_equity,
            name="conservative liquidation equity",
            positive=False,
            kind="quote_quantity",
        )
        _validate_testnet_amount(
            self.high_water_mark,
            name="run high-water mark",
            positive=False,
            kind="quote_quantity",
        )
        if not isinstance(self.observed_at, DomainTime) or not isinstance(
            self.received_at, DomainTime
        ):
            raise TypeError("Testnet loss valuation times must be DomainTime")
        if self.received_at.value < self.observed_at.value:
            raise ValueError("Testnet loss valuation cannot be received before observation")


@dataclass(frozen=True, slots=True)
class TestnetSafetyAccountingSnapshotV1:
    __test__ = False

    schema_version: str
    observed_at: DomainTime
    safety_inputs_ready: bool
    reason: str | None
    high_water_mark_evidence_complete: bool
    high_water_mark_evidence_identity: str | None
    loss_facts: LossFacts | None
    current_conservative_equity: ExactDecimal | None
    current_quote_available: ExactDecimal
    current_quote_reserved: ExactDecimal
    current_base_available: ExactDecimal
    current_base_inventory: ExactDecimal
    current_base_reserved: ExactDecimal
    current_base_retained: ExactDecimal
    fee_reserve_quantities: tuple[TestnetFeeReserveV1, ...]
    fee_reserve_valuations: tuple[TestnetFeeReserveValuationV1, ...]
    fee_reserve_quote_equivalent: ExactDecimal
    allocation_id: str
    allocation_fingerprint: str
    allocation_processing_position: int
    managed_execution_count: int
    managed_execution_identities: tuple[str, ...]
    account_reconciliation: TestnetAccountReconciliationStatusV1
    active_bbo_generation_id: str | None
    active_bbo_bid: ExactDecimal | None
    active_bbo_observed_at: DomainTime | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-safety-accounting-snapshot/v1":
            raise ValueError("unsupported Testnet safety-accounting snapshot schema")
        if not isinstance(self.observed_at, DomainTime):
            raise TypeError("Testnet safety snapshot time must be DomainTime")
        if type(self.safety_inputs_ready) is not bool:
            raise ValueError("Testnet safety input readiness must be boolean")
        if type(self.high_water_mark_evidence_complete) is not bool:
            raise ValueError("Testnet high-water evidence completeness must be boolean")
        if self.high_water_mark_evidence_identity is not None:
            _require_sha256(
                self.high_water_mark_evidence_identity,
                name="high-water mark evidence identity",
            )
        if self.high_water_mark_evidence_complete != (
            self.high_water_mark_evidence_identity is not None
        ):
            raise ValueError("Testnet high-water completeness conflicts with its evidence identity")
        if self.safety_inputs_ready != (self.reason is None and self.loss_facts is not None):
            raise ValueError("Testnet safety readiness conflicts with its reason or LossFacts")
        if self.loss_facts is not None and type(self.loss_facts) is not LossFacts:
            raise TypeError("Testnet safety snapshot requires canonical LossFacts")
        quantity_fields = (
            self.current_quote_available,
            self.current_quote_reserved,
            self.current_base_available,
            self.current_base_inventory,
            self.current_base_reserved,
            self.current_base_retained,
        )
        if any(
            value.kind != "native_asset_quantity" or value.decimal < 0 for value in quantity_fields
        ):
            raise ValueError(
                "Testnet safety allocation quantities must be non-negative native units"
            )
        if self.current_conservative_equity is not None:
            _validate_testnet_amount(
                self.current_conservative_equity,
                name="current conservative equity",
                positive=False,
                kind="quote_quantity",
            )
        _validate_testnet_amount(
            self.fee_reserve_quote_equivalent,
            name="fee reserve quote equivalent",
            positive=False,
            kind="quote_quantity",
        )
        reserves = tuple(self.fee_reserve_quantities)
        valuations = tuple(self.fee_reserve_valuations)
        if any(type(item) is not TestnetFeeReserveV1 for item in reserves):
            raise TypeError("Testnet safety snapshot fee reserves must be typed")
        if any(type(item) is not TestnetFeeReserveValuationV1 for item in valuations):
            raise TypeError("Testnet safety snapshot fee valuations must be typed")
        object.__setattr__(self, "fee_reserve_quantities", reserves)
        object.__setattr__(self, "fee_reserve_valuations", valuations)
        if not self.allocation_id:
            raise ValueError("Testnet safety snapshot requires an allocation identity")
        _require_sha256(self.allocation_fingerprint, name="allocation fingerprint")
        if min(self.allocation_processing_position, self.managed_execution_count) < 0:
            raise ValueError("Testnet safety snapshot counters cannot be negative")
        identities = tuple(self.managed_execution_identities)
        if any(not isinstance(item, str) or not item.startswith("sha256:") for item in identities):
            raise ValueError("managed execution identities must be sha256 values")
        if len(identities) != self.managed_execution_count:
            raise ValueError("managed execution identities do not match their count")
        object.__setattr__(self, "managed_execution_identities", identities)
        if type(self.account_reconciliation) is not TestnetAccountReconciliationStatusV1:
            raise TypeError("Testnet safety snapshot requires typed account reconciliation")
        if self.active_bbo_generation_id is not None:
            _require_sha256(self.active_bbo_generation_id, name="active BBO generation")
        if self.active_bbo_bid is not None:
            _validate_testnet_amount(
                self.active_bbo_bid,
                name="active BBO bid",
                positive=True,
                kind="price",
            )
        if (self.active_bbo_generation_id is None) != (self.active_bbo_bid is None):
            raise ValueError("active Testnet BBO generation and bid must be present together")
        if self.active_bbo_observed_at is not None and not isinstance(
            self.active_bbo_observed_at, DomainTime
        ):
            raise TypeError("active BBO observation time must be DomainTime or null")


@dataclass(frozen=True, slots=True)
class TestnetAccountReconciliationStatusV1:
    __test__ = False

    schema_version: str
    ready: bool
    reason: str | None
    snapshot_identity: str | None
    observed_at: DomainTime | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-account-reconciliation-status/v1":
            raise ValueError("unsupported Testnet account-reconciliation status schema")
        if type(self.ready) is not bool:
            raise ValueError("Testnet reconciliation readiness must be boolean")
        if self.ready != (self.reason is None):
            raise ValueError("Testnet reconciliation status reason conflicts with readiness")
        if self.snapshot_identity is not None and not self.snapshot_identity:
            raise ValueError("Testnet snapshot identity must be null or non-empty")
        if self.observed_at is not None and not isinstance(self.observed_at, DomainTime):
            raise TypeError("Testnet account snapshot observation time must be DomainTime")


@dataclass(frozen=True, slots=True)
class TestnetRecoveryStatusV1:
    __test__ = False

    schema_version: str
    ready: bool
    open_managed_orders: int
    unresolved_command_ids: tuple[str, ...]
    account_reconciliation: TestnetAccountReconciliationStatusV1
    stop_reason: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-recovery-status/v1":
            raise ValueError("unsupported Testnet recovery status schema")
        if type(self.ready) is not bool or self.open_managed_orders < 0:
            raise ValueError("Testnet recovery readiness and order count are invalid")
        unresolved = tuple(self.unresolved_command_ids)
        if any(not isinstance(item, str) or not item for item in unresolved):
            raise ValueError("unresolved Testnet command identities must be non-empty")
        object.__setattr__(self, "unresolved_command_ids", unresolved)
        if type(self.account_reconciliation) is not TestnetAccountReconciliationStatusV1:
            raise TypeError("Testnet recovery status requires typed account reconciliation")
        expected_ready = (
            self.open_managed_orders == 0 and not unresolved and self.account_reconciliation.ready
        )
        if self.ready != expected_ready:
            raise ValueError("Testnet recovery readiness conflicts with unresolved facts")


@dataclass(frozen=True, slots=True)
class TestnetManagedOrderBinding:
    schema_version: str
    client_order_id: str
    managed_order_id: str
    command_id: str
    venue_order_id: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-managed-order-binding/v1":
            raise ValueError("unsupported Testnet order binding schema")
        if not self.client_order_id:
            raise ValueError("Testnet order binding requires a client order ID")
        _require_sha256(self.managed_order_id, name="managed order identity")
        _require_sha256(self.command_id, name="command identity")
        if self.venue_order_id is not None and not self.venue_order_id:
            raise ValueError("Testnet venue order ID must be null or non-empty")


@dataclass(frozen=True, slots=True)
class TestnetBudgetSnapshotV1:
    schema_version: str
    effective_limits: TestnetRunLimitsV1
    placement_intents: int
    cumulative_submitted_quote_notional: ExactDecimal
    open_managed_orders: int
    managed_capital_quote_equivalent: ExactDecimal | None
    active_since: DomainTime | None
    stop_reason: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-budget-snapshot/v1":
            raise ValueError("unsupported Testnet budget snapshot schema")
        if min(self.placement_intents, self.open_managed_orders) < 0:
            raise ValueError("Testnet budget counters cannot be negative")
        _validate_testnet_amount(
            self.cumulative_submitted_quote_notional,
            name="cumulative_submitted_quote_notional",
            kind="quote_quantity",
        )
        if self.managed_capital_quote_equivalent is not None:
            _validate_testnet_amount(
                self.managed_capital_quote_equivalent,
                name="managed_capital_quote_equivalent",
                kind="quote_quantity",
            )
        if self.active_since is not None and not isinstance(self.active_since, DomainTime):
            raise TypeError("Testnet active-start boundary must be DomainTime or null")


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
class TestnetPlanAdmissionV1:
    """One exact, operator-authorized canonical Testnet placement plan."""

    __test__ = False

    schema_version: str
    account_scope_id: str
    generation_id: str
    preview_digest: str
    authorization_id: str
    decision_fingerprint: str
    safety_fingerprint: str
    intent_fingerprint: str
    intents: tuple[ManagedCommandIntent, ...]

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-plan-admission/v1":
            raise ValueError("unsupported Testnet plan admission schema")
        if not self.account_scope_id:
            raise ValueError("Testnet plan admission requires an account scope")
        for name in (
            "generation_id",
            "preview_digest",
            "authorization_id",
            "decision_fingerprint",
            "safety_fingerprint",
            "intent_fingerprint",
        ):
            _require_sha256(getattr(self, name), name=name.replace("_", " "))
        intents = tuple(self.intents)
        canonical = all(
            type(intent) is ManagedCommandIntent
            and intent.schema_version == "runtime-command-intent/v3"
            and intent.environment == "testnet"
            and intent.command_kind is CommandIntentKind.PLACE_RUNG_ORDER
            for intent in intents
        )
        diagnostic = all(
            type(intent) is ManagedCommandIntent
            and intent.schema_version == "runtime-command-intent/v1"
            and intent.environment == "testnet"
            and intent.command_kind is CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
            for intent in intents
        )
        if not intents or not (canonical or diagnostic):
            raise ValueError(
                "Testnet plan admission requires one canonical or diagnostic placement kind"
            )
        if len({intent.command_id for intent in intents}) != len(intents):
            raise ValueError("Testnet plan admission cannot repeat a command identity")
        expected = content_identity("testnet-authorized-command-intents/v1", intents)
        if expected != self.intent_fingerprint:
            raise ValueError("Testnet plan admission intent fingerprint does not match exact terms")
        object.__setattr__(self, "intents", intents)

    @property
    def identity(self) -> str:
        return content_identity("testnet-plan-admission/v1", self)


@dataclass(frozen=True, slots=True)
class TestnetFillReactionAdmissionV1:
    """One exact canonical paired order caused by an admitted Testnet fill."""

    __test__ = False

    schema_version: str
    account_scope_id: str
    generation_id: str
    preview_digest: str
    authorization_id: str
    source_execution_identity: str
    source_managed_order_id: str
    decision_fingerprint: str
    safety_fingerprint: str
    consequence_proof_id: str
    intent: ManagedCommandIntent

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-fill-reaction-admission/v1":
            raise ValueError("unsupported Testnet fill-reaction admission schema")
        if not self.account_scope_id:
            raise ValueError("Testnet fill-reaction admission requires an account scope")
        for name in (
            "generation_id",
            "preview_digest",
            "authorization_id",
            "source_execution_identity",
            "source_managed_order_id",
            "decision_fingerprint",
            "safety_fingerprint",
            "consequence_proof_id",
        ):
            _require_sha256(getattr(self, name), name=name.replace("_", " "))
        if (
            type(self.intent) is not ManagedCommandIntent
            or self.intent.schema_version != "runtime-command-intent/v3"
            or self.intent.environment != "testnet"
            or self.intent.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
            or self.intent.exact_order_intent is None
            or self.intent.exact_order_intent.role not in {"paired_sell", "replacement_buy"}
        ):
            raise ValueError(
                "fill-reaction admission requires one canonical paired Testnet command"
            )

    @property
    def identity(self) -> str:
        return content_identity("testnet-fill-reaction-admission/v1", self)


class TestnetFillConsequenceDisposition(str, Enum):
    ADMITTED = "ADMITTED"
    DEFERRED = "DEFERRED"
    REFUSED = "REFUSED"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"


@dataclass(frozen=True, slots=True)
class TestnetFillConsequenceCandidateV1:
    """One registry-bound terminal strategy fill the runtime can resolve."""

    schema_version: str
    managed_order_id: str
    terminal_order_state: str
    source_execution_identity: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-fill-consequence-candidate/v1":
            raise ValueError("unsupported Testnet fill-consequence candidate schema")
        _require_sha256(self.managed_order_id, name="managed order identity")
        if self.terminal_order_state not in {"FILLED", "CANCELLED"}:
            raise ValueError("Testnet fill-consequence candidate requires a terminal order state")
        if self.source_execution_identity is not None:
            _require_sha256(self.source_execution_identity, name="source execution identity")


@dataclass(frozen=True, slots=True)
class TestnetFillConsequenceResolutionV1:
    """Durable status of one terminal strategy order's fill consequence."""

    schema_version: str
    managed_order_id: str
    source_execution_identity: str | None
    disposition: TestnetFillConsequenceDisposition
    reason: str | None
    intent: ManagedCommandIntent | None
    attempt_count: int
    retryable: bool
    evaluated_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-fill-consequence-resolution/v1":
            raise ValueError("unsupported Testnet fill-consequence resolution schema")
        _require_sha256(self.managed_order_id, name="managed order identity")
        if self.source_execution_identity is not None:
            _require_sha256(self.source_execution_identity, name="source execution identity")
        if not isinstance(self.disposition, TestnetFillConsequenceDisposition):
            raise TypeError("Testnet fill-consequence disposition must be typed")
        if self.reason is not None and (not isinstance(self.reason, str) or not self.reason):
            raise ValueError("Testnet fill-consequence reason must be non-empty or null")
        if self.attempt_count < 0:
            raise ValueError("Testnet fill-consequence attempt count cannot be negative")
        if not isinstance(self.evaluated_at, DomainTime):
            raise TypeError("Testnet fill-consequence evaluation time must be DomainTime")
        if self.retryable != (self.disposition is TestnetFillConsequenceDisposition.DEFERRED):
            raise ValueError("only deferred Testnet fill consequences are retryable")
        if self.disposition is TestnetFillConsequenceDisposition.ADMITTED:
            if (
                self.reason is not None
                or self.source_execution_identity is None
                or type(self.intent) is not ManagedCommandIntent
            ):
                raise ValueError("admitted Testnet fill consequence requires exactly one intent")
            if (
                self.intent.environment != "testnet"
                or self.intent.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
                or self.intent.exact_order_intent is None
                or self.intent.exact_order_intent.role not in {"paired_sell", "replacement_buy"}
            ):
                raise ValueError(
                    "admitted Testnet fill consequence must be canonical strategy intent"
                )
        else:
            if self.reason is None:
                raise ValueError("blocked Testnet fill consequence requires a durable reason")
            if self.intent is not None:
                raise ValueError("blocked Testnet fill consequence cannot carry an intent")

    @property
    def command_id(self) -> str | None:
        return self.intent.command_id if self.intent is not None else None

    @property
    def identity(self) -> str:
        return content_identity("testnet-fill-consequence-resolution/v1", self)


@dataclass(frozen=True)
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
    testnet_order_update: TestnetOrderUpdate | None = None
    testnet_execution: TestnetExecution | None = None
    testnet_account_state: TestnetAccountState | None = None
    testnet_plan_admission: TestnetPlanAdmissionV1 | None = None
    testnet_cancel_request: TestnetCancelRequestV1 | None = None
    testnet_fill_reaction_admission: TestnetFillReactionAdmissionV1 | None = None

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
        testnet_observations = (
            self.testnet_order_update,
            self.testnet_execution,
            self.testnet_account_state,
        )
        if self.kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
            request = self.testnet_cancel_request
            if (
                self.schema_version != "runtime-ingress-item/v7"
                or type(request) is not TestnetCancelRequestV1
                or any(item is not None for item in testnet_observations)
                or self.testnet_plan_admission is not None
                or self.testnet_fill_reaction_admission is not None
                or any(
                    item is not None
                    for item in (
                        self.adaptation_observation,
                        self.command_observation,
                        self.market_event,
                        self.market_data_generation,
                        self.safety_source_evidence,
                        self.aggregate_trade_observation,
                    )
                )
            ):
                raise ValueError("Testnet cancel request ingress requires only its typed request")
            expected_payload = {
                "request_identity": request.identity,
                "account_scope_id": request.account_scope_id,
                "generation_id": request.generation_id,
                "managed_order_id": request.managed_order_id,
                "client_order_id": request.client_order_id,
                "venue_order_id": request.venue_order_id,
                "placement_command_id": request.placement_command_id,
                "active_epoch_id": request.active_epoch_id,
                "side": request.side,
                "quantity": request.quantity.to_payload(),
                "price": request.price.to_payload(),
            }
            if (
                self.event.schema != "testnet-cancel-request/v1"
                or self.event.source.system != "operator"
                or self.event.source.stream != "testnet-cancel-request"
                or self.event.source_event_key != request.identity
                or self.event.correlation_id != request.managed_order_id
                or self.event.payload != expected_payload
            ):
                raise ValueError(
                    "Testnet cancel request event conflicts with its registry evidence"
                )
            return
        if self.kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
            admission = self.testnet_plan_admission
            if (
                self.schema_version != "runtime-ingress-item/v6"
                or type(admission) is not TestnetPlanAdmissionV1
                or any(item is not None for item in testnet_observations)
                or self.testnet_cancel_request is not None
                or self.testnet_fill_reaction_admission is not None
                or any(
                    item is not None
                    for item in (
                        self.adaptation_observation,
                        self.command_observation,
                        self.market_event,
                        self.market_data_generation,
                        self.safety_source_evidence,
                        self.aggregate_trade_observation,
                    )
                )
            ):
                raise ValueError("Testnet plan admission ingress requires only its typed event")
            expected_payload = {
                "admission_identity": admission.identity,
                "account_scope_id": admission.account_scope_id,
                "generation_id": admission.generation_id,
                "preview_digest": admission.preview_digest,
                "authorization_id": admission.authorization_id,
                "decision_fingerprint": admission.decision_fingerprint,
                "safety_fingerprint": admission.safety_fingerprint,
                "intent_fingerprint": admission.intent_fingerprint,
            }
            if (
                self.event.schema != "testnet-plan-admission/v1"
                or self.event.source.system != "operator"
                or self.event.source.stream != "testnet-plan-admission"
                or self.event.source_event_key != admission.preview_digest
                or self.event.correlation_id != admission.authorization_id
                or self.event.payload != expected_payload
            ):
                raise ValueError(
                    "Testnet plan admission event conflicts with its exact authorization"
                )
            return
        if self.kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
            reaction = self.testnet_fill_reaction_admission
            if (
                self.schema_version != "runtime-ingress-item/v8"
                or type(reaction) is not TestnetFillReactionAdmissionV1
                or any(item is not None for item in testnet_observations)
                or self.testnet_plan_admission is not None
                or self.testnet_cancel_request is not None
                or any(
                    item is not None
                    for item in (
                        self.adaptation_observation,
                        self.command_observation,
                        self.market_event,
                        self.market_data_generation,
                        self.safety_source_evidence,
                        self.aggregate_trade_observation,
                    )
                )
            ):
                raise ValueError("Testnet fill-reaction admission requires only its typed event")
            expected_payload = {
                "admission_identity": reaction.identity,
                "account_scope_id": reaction.account_scope_id,
                "generation_id": reaction.generation_id,
                "preview_digest": reaction.preview_digest,
                "authorization_id": reaction.authorization_id,
                "source_execution_identity": reaction.source_execution_identity,
                "source_managed_order_id": reaction.source_managed_order_id,
                "decision_fingerprint": reaction.decision_fingerprint,
                "safety_fingerprint": reaction.safety_fingerprint,
                "consequence_proof_id": reaction.consequence_proof_id,
                "command_id": reaction.intent.command_id,
            }
            if (
                self.event.schema != "testnet-fill-reaction-admission/v1"
                or self.event.source.system != "testnet-runtime"
                or self.event.source.stream != "canonical-fill-reaction"
                or self.event.source_event_key != reaction.source_execution_identity
                or self.event.correlation_id != reaction.authorization_id
                or self.event.payload != expected_payload
            ):
                raise ValueError("Testnet fill-reaction event conflicts with its exact proof")
            return
        if self.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
            if self.schema_version != _TESTNET_INGRESS_SCHEMA:
                raise ValueError("Testnet authenticated ingress requires schema v5")
            if not any(observation is not None for observation in testnet_observations):
                raise ValueError("Testnet authenticated ingress requires an observation")
            if any(
                observation is not None and type(observation) is not expected
                for observation, expected in zip(
                    testnet_observations,
                    (TestnetOrderUpdate, TestnetExecution, TestnetAccountState),
                    strict=True,
                )
            ):
                raise TypeError("Testnet ingress observations must use their exact typed contracts")
            if any(
                observation is not None
                for observation in (
                    self.adaptation_observation,
                    self.command_observation,
                    self.market_event,
                    self.market_data_generation,
                    self.safety_source_evidence,
                    self.aggregate_trade_observation,
                    self.testnet_plan_admission,
                    self.testnet_cancel_request,
                    self.testnet_fill_reaction_admission,
                )
            ):
                raise ValueError("Testnet authenticated ingress cannot mix other ingress kinds")
            observations = tuple(item for item in testnet_observations if item is not None)
            scope = {
                (item.environment, item.account_scope_id, item.generation_id)
                for item in observations
            }
            if len(scope) != 1:
                raise ValueError("combined Testnet observations must share environment and scope")
            accepted_identities = {
                _testnet_authenticated_ingress_identity(
                    self.testnet_order_update,
                    self.testnet_execution,
                    self.testnet_account_state,
                    distinguish_order_query=distinguish,
                )
                for distinguish in (False, True)
            }
            if (
                self.event.schema != "binance-testnet-authenticated-observation/v1"
                or self.event.source.system != "binance-testnet"
                or self.event.source.stream != "authenticated-observation"
                or self.event.source_event_key not in accepted_identities
                or self.event.payload.get("semantic_identity") != self.event.source_event_key
            ):
                raise ValueError("Testnet authenticated ingress event identity is inconsistent")
            if (
                self.testnet_execution is not None
                and self.testnet_execution.managed_order_id is not None
            ):
                raise ValueError("Testnet execution managed ownership is resolved only by runtime")
            return
        if any(observation is not None for observation in testnet_observations):
            raise ValueError("only Testnet authenticated ingress may carry Testnet observations")
        if self.testnet_plan_admission is not None:
            raise ValueError("only Testnet plan admission ingress may carry plan authorization")
        if self.testnet_cancel_request is not None:
            raise ValueError("only Testnet cancel request ingress may carry cancel evidence")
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

    @cached_property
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
        if self.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
            return str(self.event.payload["semantic_identity"])
        if self.kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
            assert self.testnet_plan_admission is not None
            return self.testnet_plan_admission.identity
        if self.kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
            assert self.testnet_cancel_request is not None
            return self.testnet_cancel_request.identity
        if self.kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
            assert self.testnet_fill_reaction_admission is not None
            return self.testnet_fill_reaction_admission.identity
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
        if self.kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
            assert self.testnet_plan_admission is not None
            return self.testnet_plan_admission.generation_id
        if self.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
            observation = next(
                item
                for item in (
                    self.testnet_order_update,
                    self.testnet_execution,
                    self.testnet_account_state,
                )
                if item is not None
            )
            return observation.generation_id
        if self.kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
            assert self.testnet_cancel_request is not None
            return self.testnet_cancel_request.generation_id
        if self.kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
            assert self.testnet_fill_reaction_admission is not None
            return self.testnet_fill_reaction_admission.generation_id
        if self.market_data_generation is None:
            if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
                value = self.event.payload.get("generation_identity")
                return value if isinstance(value, str) else ""
            return ""
        return self.market_data_generation.source_identity


def testnet_managed_order_id_for_exact_intent(exact: ExactOrderIntent) -> str:
    """Return the canonical allocation order targeted by an exact Testnet intent.

    Initial orders are keyed by their strategy intent. Fill consequences target
    the paired/replacement order already established by the allocation journal.
    """
    if type(exact) is not ExactOrderIntent:
        raise TypeError("Testnet managed-order identity requires an exact canonical intent")
    if exact.role == "paired_sell":
        if exact.paired_obligation_id is None:
            raise ValueError("paired SELL identity requires its pair obligation")
        # A stopped order is terminal. A separate restoration decision must
        # never inherit its managed or venue client ID, even at equal size.
        if exact.cause_id.startswith("restored-exit/"):
            from gridlab.canonical.order_decisions import _strategy_intent_id

            source = exact.cause_id.removeprefix("restored-exit/")
            if (
                exact.strategy_intent_id != _strategy_intent_id(exact)
                or not source.startswith("sha256:")
                or len(source) != 71
            ):
                raise ValueError("invalid restored SELL cause or strategy identity")
            if exact.side != "SELL" or not exact.origin_order_id or not exact.lot_id:
                raise ValueError("restored paired SELL requires original lot provenance")
            return content_identity("testnet-restored-order/v1", source)
        return content_identity(
            "cumulative-paired-order/v2",
            {
                "obligation_id": exact.paired_obligation_id,
                "remaining_quantity": format(exact.base_quantity.decimal, "f"),
            },
        )
    if exact.role == "replacement_buy":
        if exact.paired_obligation_id is None:
            raise ValueError("replacement BUY identity requires its pair obligation")
        return content_identity("fixed-principal-replacement/v1", exact.paired_obligation_id)
    return content_identity(
        "testnet-managed-order-identity/v1",
        {
            "run_id": exact.run_id,
            "allocation_id": exact.allocation_id,
            "strategy_intent_id": exact.strategy_intent_id,
        },
    )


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
        if self.schema_version not in {
            "runtime-command-intent/v1",
            "runtime-command-intent/v2",
            "runtime-command-intent/v3",
        }:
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
        if self.schema_version == "runtime-command-intent/v3":
            if (
                self.environment != "testnet"
                or self.command_kind is not CommandIntentKind.PLACE_RUNG_ORDER
                or online is not None
                or exact is None
                or not isinstance(self.strategy_intent_id, str)
                or self.strategy_intent_id != exact.strategy_intent_id
            ):
                raise ValueError("v3 command intent requires canonical Testnet strategy provenance")
            expected_order_id = testnet_managed_order_id_for_exact_intent(exact)
            if self.managed_order_id != expected_order_id:
                raise ValueError(
                    "Testnet managed order identity does not match canonical strategy intent"
                )
            if (
                self.active_epoch_id != exact.epoch_id
                or self.proposed_epoch_id is not None
                or self.causation_id != exact.cause_id
                or self.side != exact.side
                or self.quantity != exact.base_quantity
                or self.price != exact.price
                or self.order_style != "LIMIT"
            ):
                raise ValueError("Testnet command terms conflict with canonical exact order intent")
            return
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
class TestnetCancelRequestV1:
    __test__ = False

    schema_version: str
    account_scope_id: str
    generation_id: str
    managed_order_id: str
    client_order_id: str
    venue_order_id: str
    placement_command_id: str
    active_epoch_id: str
    side: str
    quantity: ExactDecimal
    price: ExactDecimal
    requested_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-cancel-request/v1":
            raise ValueError("unsupported Testnet cancel request schema")
        for name in (
            "generation_id",
            "managed_order_id",
            "placement_command_id",
        ):
            _require_sha256(getattr(self, name), name=name.replace("_", " "))
        if not self.account_scope_id or not self.client_order_id or not self.venue_order_id:
            raise ValueError("Testnet cancel request requires durable account and venue bindings")
        if not self.active_epoch_id or self.side not in {"BUY", "SELL"}:
            raise ValueError("Testnet cancel request requires the original epoch and side")
        _validate_testnet_amount(
            self.quantity,
            name="cancel original quantity",
            positive=True,
            kind="base_quantity",
        )
        _validate_testnet_amount(
            self.price,
            name="cancel original price",
            positive=True,
            kind="price",
        )
        if not isinstance(self.requested_at, DomainTime):
            raise TypeError("Testnet cancel request time must be DomainTime")

    @property
    def identity(self) -> str:
        return content_identity(
            "testnet-cancel-request-identity/v1",
            {
                "account_scope_id": self.account_scope_id,
                "generation_id": self.generation_id,
                "managed_order_id": self.managed_order_id,
                "client_order_id": self.client_order_id,
                "venue_order_id": self.venue_order_id,
                "placement_command_id": self.placement_command_id,
                "active_epoch_id": self.active_epoch_id,
                "side": self.side,
                "quantity": self.quantity,
                "price": self.price,
            },
        )


@dataclass(frozen=True, slots=True)
class RuntimeSeed:
    schema_version: str
    run_id: str
    environment: str
    active_epoch: GridPlanEpoch | None
    active_epoch_started_at: DomainTime
    last_transition_completed_at: DomainTime | None
    transitions_in_current_day: int
    venue_rules: VenueRuleEvidence
    bootstrap_evidence: BootstrapEvidence | None
    admission_context: PlanAdmissionContext | None
    safety: SafetyEvaluation | None
    inventory_basis: InventoryBasis
    old_orders: tuple[OldEpochOrder, ...]
    late_fill_postings: tuple[LateFillPosting, ...]
    request_submitted: bool
    cancellation_submitted: bool
    reconciliation_complete: bool
    activation_committed: bool
    replacement_order_ids: tuple[str, ...] = ()
    grid_lifecycle: str = "ACTIVE"
    diagnostic_quote_evidence: TestnetDiagnosticQuoteEvidenceV1 | None = None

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
        if self.active_epoch is None:
            if (
                self.environment != "testnet"
                or type(self.diagnostic_quote_evidence) is not TestnetDiagnosticQuoteEvidenceV1
            ):
                raise ValueError(
                    "epoch-free runtime seeds require explicit Testnet diagnostic quote evidence"
                )
            if self.bootstrap_evidence is not None or self.admission_context is not None:
                raise ValueError(
                    "diagnostic runtime seeds cannot claim strategy bootstrap admission"
                )
        elif self.diagnostic_quote_evidence is not None:
            raise ValueError("strategy runtime seeds cannot carry diagnostic quote evidence")

    @property
    def runtime_scope_id(self) -> str:
        if self.active_epoch is not None:
            return self.active_epoch.epoch_id
        assert self.diagnostic_quote_evidence is not None
        return content_identity(
            "testnet-diagnostic-runtime-scope/v1",
            {"run_id": self.run_id, "quote_evidence_id": self.diagnostic_quote_evidence.identity},
        )

    @property
    def seed_id(self) -> str:
        # Preserve identities for persisted v1 strategy seeds written before
        # diagnostic quote evidence was added to this dataclass.
        if self.diagnostic_quote_evidence is None:
            return content_identity(
                "mode-isolated-runtime-seed/v1",
                {
                    name: getattr(self, name)
                    for name in (
                        "schema_version",
                        "run_id",
                        "environment",
                        "active_epoch",
                        "active_epoch_started_at",
                        "last_transition_completed_at",
                        "transitions_in_current_day",
                        "venue_rules",
                        "bootstrap_evidence",
                        "admission_context",
                        "safety",
                        "inventory_basis",
                        "old_orders",
                        "late_fill_postings",
                        "request_submitted",
                        "cancellation_submitted",
                        "reconciliation_complete",
                        "activation_committed",
                        "replacement_order_ids",
                        "grid_lifecycle",
                    )
                },
            )
        return content_identity("mode-isolated-runtime-seed/v1", self)

    def transition_facts(
        self, observation: AdaptationObservation, *, decision_time: DomainTime | None = None
    ) -> EpochTransitionFacts:
        if (
            self.active_epoch is None
            or self.bootstrap_evidence is None
            or self.admission_context is None
            or self.safety is None
        ):
            raise ValueError("diagnostic Testnet seeds do not admit strategy epoch transitions")
        return EpochTransitionFacts(
            schema_version="epoch-transition-facts/v1",
            decision_time=decision_time if decision_time is not None else observation.event_time,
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
            # Older Testnet seeds set this flag for account reconciliation.
            # It describes epoch-transition progress only after a request.
            reconciliation_complete=(
                self.reconciliation_complete
                and (self.environment != "testnet" or self.request_submitted)
            ),
            activation_committed=self.activation_committed,
            replacement_order_ids=self.replacement_order_ids,
            operator_preempted=False,
            restart_boundaries=(),
            transition_requested_at=observation.event_time if self.request_submitted else None,
        )


@dataclass(frozen=True, slots=True)
class TestnetRuntimeSeedSnapshotV1:
    schema_version: str
    seed: RuntimeSeed
    context: TestnetRuntimeContextV1

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-runtime-seed-snapshot/v1":
            raise ValueError("unsupported Testnet runtime seed snapshot schema")
        if type(self.seed) is not RuntimeSeed or self.seed.environment != "testnet":
            raise ValueError("Testnet seed snapshot requires its original Testnet RuntimeSeed")
        if type(self.context) is not TestnetRuntimeContextV1:
            raise TypeError("Testnet seed snapshot requires its original runtime context")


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


def _testnet_authenticated_ingress_identity(
    order_update: TestnetOrderUpdate | None,
    execution: TestnetExecution | None,
    account_state: TestnetAccountState | None,
    *,
    distinguish_order_query: bool,
) -> str:
    facts: dict[str, object] = {
        "order_update": order_update.update_identity if order_update is not None else None,
        "execution": execution.execution_identity if execution is not None else None,
        "account_state": account_state.state_identity if account_state is not None else None,
    }
    if (
        distinguish_order_query
        and order_update is not None
        and order_update.source_channel == "binance-testnet-rest-order-query"
    ):
        # A matching authenticated order query can settle a pending status
        # observed earlier on the stream, even at the same exchange time.
        facts["authoritative_order_query"] = True
    return content_identity("runtime-testnet-authenticated-ingress/v1", facts)


def make_testnet_ingress_item(
    *,
    order_update: TestnetOrderUpdate | None = None,
    execution: TestnetExecution | None = None,
    account_state: TestnetAccountState | None = None,
) -> RuntimeIngressItem:
    """Build one versioned authenticated event, retaining component-level identities."""
    observations = tuple(
        item for item in (order_update, execution, account_state) if item is not None
    )
    if not observations:
        raise ValueError("Testnet authenticated ingress requires at least one observation")
    semantic_identity = _testnet_authenticated_ingress_identity(
        order_update,
        execution,
        account_state,
        distinguish_order_query=True,
    )
    scope_ids = {
        (item.environment, item.account_scope_id, item.generation_id) for item in observations
    }
    if len(scope_ids) != 1:
        raise ValueError("combined Testnet observations must share environment and scope")
    environment, account_scope_id, generation_id = next(iter(scope_ids))
    event_time = max(
        (
            item.exchange_update_time
            if isinstance(item, (TestnetOrderUpdate, TestnetAccountState))
            else item.exchange_transaction_time
            for item in observations
        ),
        key=lambda value: value.value,
    )
    received_time = max(
        (item.received_time for item in observations),
        key=lambda value: value.value,
    )
    event = CanonicalEvent.create(
        schema="binance-testnet-authenticated-observation/v1",
        source=EventSource("binance-testnet", "authenticated-observation"),
        source_event_key=semantic_identity,
        source_sequence=1,
        event_time=event_time,
        received_time=received_time,
        correlation_id=content_identity(
            "binance-testnet-account-scope/v1",
            {"environment": environment, "account_scope_id": account_scope_id},
        ),
        causation_id=None,
        payload={
            "semantic_identity": semantic_identity,
            "order_update_identity": order_update.update_identity if order_update else None,
            "execution_identity": execution.execution_identity if execution else None,
            "account_state_identity": account_state.state_identity if account_state else None,
            "generation_id": generation_id,
            "provenance_sha256": sorted(item.source_payload_sha256 for item in observations),
        },
    )
    return RuntimeIngressItem(
        schema_version=_TESTNET_INGRESS_SCHEMA,
        kind=IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION,
        event=event,
        testnet_order_update=order_update,
        testnet_execution=execution,
        testnet_account_state=account_state,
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
    event_time_ms = _domain_time_milliseconds(observation.event_time)
    expected_environment_by_source = {
        "binance-public": "production_public",
        "binance-testnet-public": "testnet",
    }
    environment = expected_environment_by_source.get(generation.source_name)
    if environment is None:
        raise ValueError("closed-kline generation is not a supported Binance public source")

    if isinstance(source, dict):
        data = source.get("data")
        raw_kline = data.get("k") if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(raw_kline, dict):
            raise ValueError("closed-kline WebSocket payload lacks the event or Kline object")
        source_stream = f"{observation.symbol.lower()}@kline_1m"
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
        source_matches = (
            source.get("stream") == source_stream
            and data.get("e") == "kline"
            and data.get("s") == observation.symbol
            and raw_kline.get("s") == observation.symbol
            and raw_kline.get("i") == "1m"
            and raw_kline.get("x") is True
            and type(raw_kline.get("t")) is int
            and type(raw_kline.get("T")) is int
            and type(data.get("E")) is int
            and raw_kline.get("t") == observation.open_time_ms
            and raw_kline.get("T") == observation.close_time_ms
            and data.get("E") == event_time_ms
            and all(
                raw_kline.get(field) == getattr(observation, field_name)
                for field, field_name in (
                    ("o", "open"),
                    ("h", "high"),
                    ("l", "low"),
                    ("c", "close"),
                    ("v", "volume"),
                )
            )
        )
    elif isinstance(source, list):
        source_stream = "rest:/api/v3/klines"
        expected_endpoint = {
            "production_public": "https://data-api.binance.vision/api/v3/klines",
            "testnet": "https://testnet.binance.vision/api/v3/klines",
        }[environment]
        expected_payload = {
            "market_data_environment": environment,
            "source_endpoint": expected_endpoint,
            "interval": observation.interval,
            "open_time_ms": observation.open_time_ms,
            "close_time_ms": observation.close_time_ms,
            "open": observation.open,
            "high": observation.high,
            "low": observation.low,
            "close": observation.close,
            "volume": observation.volume,
            "source_payload": source_payload,
            "source_payload_sha256": source_payload_sha256,
        }
        source_matches = (
            len(source) == 12
            and type(source[0]) is int
            and type(source[6]) is int
            and source[0] == observation.open_time_ms
            and source[6] == observation.close_time_ms
            and all(
                source[index] == getattr(observation, field_name)
                for index, field_name in (
                    (1, "open"),
                    (2, "high"),
                    (3, "low"),
                    (4, "close"),
                    (5, "volume"),
                )
            )
            and event_time_ms == observation.close_time_ms
        )
    else:
        raise ValueError("closed-kline source payload must be a WebSocket object or REST row")

    if (
        not source_matches
        or item.event.schema != "market-kline/v1"
        or item.event.source.system != generation.source_name
        or item.event.source.stream != source_stream
        or item.event.source_event_key != observation.source_event_key
        or item.event.source_sequence != observation.source_sequence
        or item.event.event_time != observation.event_time
        or item.event.received_time != observation.received_time
        or item.event.correlation_id != generation.source_identity
        or item.event.payload != expected_payload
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
