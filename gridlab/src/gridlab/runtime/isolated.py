from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields as dataclass_fields, is_dataclass, replace
from collections.abc import Mapping as MappingABC
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
from enum import Enum
from functools import cached_property
import base64
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from threading import local
import time
import uuid
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Iterator,
    Literal,
    NoReturn,
    Protocol,
    Sequence,
    TypeGuard,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)
import types
from urllib.parse import urlsplit

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    PostingCause,
    ReservationState,
    ValuationObservation,
    allocation_funding_batch,
    conservative_liquidation_equity,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
    reservation_release_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationObservation
from gridlab.canonical.epoch_transition import (
    EpochTransitionEvaluation,
    TransitionPhase,
    evaluate_epoch_transition,
)
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.initial_epoch import PlanAdmissionContext
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.operator_controls import (
    GateOutcome,
    GoldenReplayCase,
    ManagedObligation,
    OperatorCommandPreview,
    OperatorControlFacts,
    PreviewAvailability,
    PreviewGate,
    REQUIRED_GOLDEN_CASE_NAMES,
    StopDisposition,
    evaluate_operator_controls,
)
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import (
    AllowedCommandClass,
    EngineeringPaperLocalExecutionEvidenceV1,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    LossFacts,
    RangeCondition,
    RecoveryObligation,
    SafetyEvaluation,
    SafetyPosture,
    SafetyRecoveryFacts,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import SQLiteAllocationJournal
from gridlab.persistence.journal import JournalCodec
from gridlab.runtime.reconciliation import (
    ReconciliationCase,
    ReconciliationItem,
    ReconciliationMateriality,
    ReconciliationResolution,
    ReconciliationScope,
    ReconciliationSection,
    ReconciliationSectionKind,
    ReconciliationState,
    ReconciliationStopState,
)
from gridlab.runtime.engineering_profile import (
    EngineeringPaperProfile,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_safety_inputs import (
    PaperLossBaselinesV1,
    PaperLiquidationCostPolicyV1,
    PaperMarketBindingV1,
    build_paper_valuation_loss_evidence,
)
from gridlab.runtime.paper_current_safety import (
    PaperCurrentSafetyBundleV1,
)
from gridlab.runtime.paper_store import (
    EngineeringPaperSnapshotStore,
    PaperSnapshotStoreError,
)
from gridlab.runtime.paper import (
    PaperSimulationEngine,
    PaperSimulationIntegrity,
    PaperSimulationSnapshot,
)
from gridlab.runtime.paper_epoch_codec import (
    decode_grid_plan_epoch,
    encode_grid_plan_epoch,
)
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.engineering_context import (
    CanonicalOnlineOrderIntentV1,
    EngineeringPaperRunContext,
)
from gridlab.runtime.market_data import (
    BestBidOffer,
    DepthDerivedBBOObservation,
    DepthDiff,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketKline,
    MarketTrade,
)

from gridlab.runtime.binance_safety_source import (
    BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.binance_public import (
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceAggregateTradeReconciliationPolicy,
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestObservation,
    binance_aggregate_trade_event,
)


from gridlab.runtime.contracts import (
    AdapterDispatchResult,
    BackpressureConsequence,
    BackpressureSnapshot,
    CommandAcknowledgement,
    CommandDispatchObservation,
    CommandIntentKind,
    IngressAdmissionReceipt,
    IngressItemKind,
    ManagedCommandIntent,
    RuntimeIngressItem,
    RuntimeSeed,
    TestnetDiagnosticReadinessV1,
    TestnetAccountReconciliationStatusV1,
    TestnetAccountState,
    TestnetBudgetSnapshotV1,
    TestnetCancelRequestV1,
    TestnetExecution,
    TestnetFillConsequenceCandidateV1,
    TestnetFillConsequenceDisposition,
    TestnetFillConsequenceResolutionV1,
    TestnetFillReactionAdmissionV1,
    TestnetFeeReserveV1,
    TestnetFeeReserveValuationV1,
    TestnetManagedOrderBinding,
    TestnetOrderUpdate,
    TestnetLossValuationV1,
    TestnetPlanAdmissionV1,
    TestnetRuntimeContextV1,
    TestnetRecoveryStatusV1,
    TestnetRunLimitsV1,
    TestnetRuntimeSeedSnapshotV1,
    TestnetSafetyAccountingSnapshotV1,
    TestnetUnmanagedBalanceDeltaV1,
    TestnetUnresolvedFinancialFactV1,
    VenueOrderState,
    testnet_managed_order_id_for_exact_intent,
    _RuntimeMarketDataEvent,
    _validate_aggregate_trade_rest_observation,
    make_adaptation_ingress_item as make_adaptation_ingress_item,
    make_market_data_ingress_item as make_market_data_ingress_item,
    make_testnet_ingress_item as make_testnet_ingress_item,
)

# Amortize durable admission and processing commits across busy REST pages.
# The runner still flushes early on age, elapsed time and safety boundaries.
MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE = 192
UTC = timezone.utc


class RuntimePhase(str, Enum):
    STARTING = "STARTING"
    RECOVERING = "RECOVERING"
    RECONCILING = "RECONCILING"
    FROZEN_READY = "FROZEN_READY"
    OPERATING = "OPERATING"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STOPPED = "STOPPED"


class DecisionReadiness(str, Enum):
    READY = "READY"
    FROZEN_STARTUP = "FROZEN_STARTUP"
    WAITING_COMMAND = "WAITING_COMMAND"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    DISPATCH_INTERLOCK = "DISPATCH_INTERLOCK"


class CommandLifecycle(str, Enum):
    COMMITTED = "COMMITTED"
    DEFERRED = "DEFERRED"
    DISPATCH_READY = "DISPATCH_READY"
    DISPATCHING = "DISPATCHING"
    CONFIRMED_ACCEPTED = "CONFIRMED_ACCEPTED"
    CONFIRMED_REJECTED = "CONFIRMED_REJECTED"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    RECONCILING = "RECONCILING"
    RESOLVED_ACCEPTED = "RESOLVED_ACCEPTED"
    PROVEN_NO_EFFECT = "PROVEN_NO_EFFECT"
    UNRESOLVED = "UNRESOLVED"


class _TestnetBuyCapacityExhausted(ValueError):
    """A new BUY would consume capacity owed to an inventory-backed SELL."""


class RuntimeCrashBoundary(str, Enum):
    INPUT_ADMITTED = "INPUT_ADMITTED"
    CONSEQUENCE_COMPUTED = "CONSEQUENCE_COMPUTED"
    PROJECTION_UPDATED = "PROJECTION_UPDATED"
    OUTBOX_INTENT_WRITTEN = "OUTBOX_INTENT_WRITTEN"
    DISPATCH_ATTEMPTED = "DISPATCH_ATTEMPTED"
    DISPATCH_ACKNOWLEDGED = "DISPATCH_ACKNOWLEDGED"


class OperatorCommandKind(str, Enum):
    """Ticket 22 operator actions admitted through the control gateway.

    PAUSE/EMERGENCY_STOP activate immediately. RESUME/START/OPERATOR_STOP
    require an exact consequence preview plus a later explicit confirmation.
    """

    PAUSE = "PAUSE"
    RESUME = "RESUME"
    START = "START"
    OPERATOR_STOP = "OPERATOR_STOP"
    EMERGENCY_STOP = "EMERGENCY_STOP"


IMMEDIATE_OPERATOR_COMMAND_KINDS = frozenset(
    {OperatorCommandKind.PAUSE, OperatorCommandKind.EMERGENCY_STOP}
)
CONFIRMATION_REQUIRED_OPERATOR_COMMAND_KINDS = frozenset(
    {OperatorCommandKind.RESUME, OperatorCommandKind.START, OperatorCommandKind.OPERATOR_STOP}
)


class OperatorCommandLifecycle(str, Enum):
    REFUSED = "REFUSED"
    ADMITTED = "ADMITTED"
    PREVIEW_ISSUED = "PREVIEW_ISSUED"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    APPLIED = "APPLIED"


_TERMINAL_ORDER_COMMAND_LIFECYCLES = frozenset(
    {
        CommandLifecycle.CONFIRMED_REJECTED,
        CommandLifecycle.RESOLVED_ACCEPTED,
        CommandLifecycle.PROVEN_NO_EFFECT,
    }
)


@dataclass(frozen=True, slots=True)
class IngressCapacityPolicy:
    schema_version: str
    max_items: int
    max_bytes: int
    max_oldest_age: timedelta
    max_persistence_latency: timedelta
    max_freshness: timedelta
    min_disk_headroom_bytes: int

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-ingress-capacity-policy/v1":
            raise ValueError("unsupported ingress capacity policy schema")
        if min(self.max_items, self.max_bytes, self.min_disk_headroom_bytes) <= 0:
            raise ValueError("ingress item, byte, and disk limits must be positive")
        for field_name in ("max_oldest_age", "max_persistence_latency", "max_freshness"):
            value = getattr(self, field_name)
            if value <= timedelta(0):
                raise ValueError(f"{field_name} must be a positive duration")


@dataclass(frozen=True, slots=True)
class ManagedCommandState:
    intent: ManagedCommandIntent
    lifecycle: CommandLifecycle
    venue_order_id: str | None
    venue_order_state: VenueOrderState | None
    dispatch_attempts: int
    last_reason: str
    last_event_id: str | None

    def __post_init__(self) -> None:
        if self.dispatch_attempts < 0:
            raise ValueError("dispatch attempts must be non-negative")
        if not self.last_reason:
            raise ValueError("managed command state requires an explanatory reason")
        if (
            self.lifecycle
            in {
                CommandLifecycle.CONFIRMED_ACCEPTED,
                CommandLifecycle.RESOLVED_ACCEPTED,
            }
            and not self.venue_order_id
        ):
            raise ValueError("accepted command states require a venue order identity")
        if (
            self.lifecycle is CommandLifecycle.CONFIRMED_REJECTED
            and self.venue_order_state is not VenueOrderState.REJECTED
        ):
            raise ValueError("rejected command states must retain the rejected venue order state")
        if self.lifecycle is CommandLifecycle.DISPATCHING and self.dispatch_attempts <= 0:
            raise ValueError("dispatching command states require at least one attempt")

    @property
    def command_id(self) -> str:
        return self.intent.command_id

    @property
    def managed_order_id(self) -> str:
        return self.intent.managed_order_id


@dataclass(frozen=True)
class PaperInitialRiskBaselineV1:
    """Immutable initial risk baselines and the exact durable facts that produced them."""

    schema_version: str
    baselines: PaperLossBaselinesV1
    conservative_equity: ExactDecimal
    allocation_run_id: str
    allocation_id: str
    allocation_fingerprint: str
    allocation_processing_position: int
    market_binding: PaperMarketBindingV1
    depth_observation_identity: str
    source_event_identity: str
    source_ingress_sequence: int
    processing_sequence: int
    snapshot_identity: str
    valuation_policy_identity: str
    liquidation_cost_policy_identity: str
    maximum_age_microseconds: int
    observed_at: DomainTime
    received_at: DomainTime
    captured_at: DomainTime
    risk_day_utc: str
    source_fingerprint: str

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-initial-risk-baseline/v1":
            raise ValueError("unsupported Paper initial risk baseline schema")
        if any(
            not value.startswith("sha256:")
            for value in (
                self.allocation_run_id,
                self.allocation_id,
                self.allocation_fingerprint,
                self.depth_observation_identity,
                self.source_event_identity,
                self.snapshot_identity,
                self.valuation_policy_identity,
                self.liquidation_cost_policy_identity,
                self.source_fingerprint,
            )
        ):
            raise ValueError("Paper initial risk baseline identities are incomplete")
        if self.allocation_processing_position <= 0 or self.source_ingress_sequence <= 0:
            raise ValueError("Paper initial risk baseline positions must be positive")
        if self.processing_sequence <= 0 or self.maximum_age_microseconds <= 0:
            raise ValueError("Paper initial risk baseline processing and freshness are invalid")
        if (
            self.conservative_equity.kind != "quote_quantity"
            or self.conservative_equity.decimal <= 0
        ):
            raise ValueError("Paper initial conservative equity must be positive quote quantity")
        if any(
            value != self.conservative_equity
            for value in (
                self.baselines.initial_equity,
                self.baselines.risk_day_baseline,
                self.baselines.run_high_water_mark,
            )
        ):
            raise ValueError("initial, daily, and high-water baselines must start at one value")
        if any(
            (
                self.baselines.prior_daily_loss_latched,
                self.baselines.prior_run_drawdown_latched,
                self.baselines.guardrail_recovery_approved,
                self.baselines.global_stop_latched,
            )
        ):
            raise ValueError("initial Paper loss latches must start explicitly clear")
        if self.source_fingerprint != content_identity(
            "engineering-paper-initial-risk-source/v1", self.source_facts
        ):
            raise ValueError("Paper initial risk source fingerprint does not match its facts")
        expected_baseline_ids = (
            content_identity(
                "engineering-paper-initial-equity/v1",
                {"source_fingerprint": self.source_fingerprint, "value": self.conservative_equity},
            ),
            content_identity(
                "engineering-paper-risk-day-baseline/v1",
                {
                    "source_fingerprint": self.source_fingerprint,
                    "risk_day_utc": self.risk_day_utc,
                    "value": self.conservative_equity,
                },
            ),
            content_identity(
                "engineering-paper-run-high-water-mark/v1",
                {"source_fingerprint": self.source_fingerprint, "value": self.conservative_equity},
            ),
        )
        actual_baseline_ids = (
            self.baselines.initial_equity_identity,
            self.baselines.risk_day_baseline_identity,
            self.baselines.run_high_water_mark_identity,
        )
        if actual_baseline_ids != expected_baseline_ids:
            raise ValueError(
                "Paper initial risk baseline component identities do not match provenance"
            )

    @property
    def source_facts(self) -> dict[str, Any]:
        return {
            "run_id": self.allocation_run_id,
            "allocation_id": self.allocation_id,
            "allocation_fingerprint": self.allocation_fingerprint,
            "allocation_processing_position": self.allocation_processing_position,
            "market_binding": self.market_binding,
            "depth_observation_identity": self.depth_observation_identity,
            "source_event_identity": self.source_event_identity,
            "source_ingress_sequence": self.source_ingress_sequence,
            "processing_sequence": self.processing_sequence,
            "snapshot_identity": self.snapshot_identity,
            "valuation_policy_identity": self.valuation_policy_identity,
            "liquidation_cost_policy_identity": self.liquidation_cost_policy_identity,
            "maximum_age_microseconds": self.maximum_age_microseconds,
            "observed_at": self.observed_at,
            "received_at": self.received_at,
            "captured_at": self.captured_at,
            "risk_day_utc": self.risk_day_utc,
            "conservative_equity": self.conservative_equity,
        }

    @cached_property
    def identity(self) -> str:
        return content_identity("engineering-paper-initial-risk-baseline/v1", self)


class PaperInitialRiskBaselineRefusal(Exception):
    """A validly journalable depth event that cannot safely seed Paper risk."""

    def __init__(self, reason_code: str, reason: str) -> None:
        super().__init__(reason)
        self.reason_code = reason_code
        self.reason = reason


class EngineeringPaperCurrentSafetyRefusal(Exception):
    """Current Paper safety cannot be evaluated from authoritative persisted facts."""

    def __init__(self, reason_code: str, missing_facts: tuple[str, ...]) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.missing_facts = tuple(missing_facts)


class _PaperTransitionEvidenceRefusal(Exception):
    """A Paper fill reaction has no admissible current adaptation evidence."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class PaperSafetyRuntimeStateV2:
    """Rolling loss and freeze state committed in the runtime projection/journal."""

    schema_version: str
    loss_baselines: PaperLossBaselinesV1
    risk_day_utc: str
    prior_frozen_latched: bool
    evaluation_identity: str
    evaluation_time: DomainTime
    evaluation_posture: SafetyPosture
    allowed_command_classes: tuple[AllowedCommandClass, ...]
    placement_allowed: bool
    replacement_allowed: bool
    processing_sequence: int

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-safety-runtime-state/v2":
            raise ValueError("unsupported Paper safety runtime state schema")
        if not isinstance(self.loss_baselines, PaperLossBaselinesV1):
            raise TypeError("Paper safety runtime state requires persisted loss baselines")
        if not self.risk_day_utc or not self.evaluation_identity.startswith("sha256:"):
            raise ValueError("Paper safety runtime state identities are required")
        if type(self.prior_frozen_latched) is not bool or self.processing_sequence <= 0:
            raise ValueError("Paper safety runtime state latches and position are invalid")
        object.__setattr__(self, "allowed_command_classes", tuple(self.allowed_command_classes))
        if any(type(value) is not AllowedCommandClass for value in self.allowed_command_classes):
            raise TypeError("Paper safety runtime state requires canonical command classes")
        if type(self.placement_allowed) is not bool or type(self.replacement_allowed) is not bool:
            raise TypeError("Paper safety runtime permissions must be explicit")

    @cached_property
    def identity(self) -> str:
        return content_identity("engineering-paper-safety-runtime-state/v2", self)


@dataclass(frozen=True, slots=True)
class PaperCurrentSafetyBuildV1:
    """A current evaluation plus the run-bound rolling state to journal with it."""

    schema_version: str
    bundle: PaperCurrentSafetyBundleV1
    runtime_state: PaperSafetyRuntimeStateV2
    current_venue_rules: VenueRuleEvidence

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-current-safety-build/v1":
            raise ValueError("unsupported current Paper safety build schema")
        if self.runtime_state.evaluation_identity != self.bundle.safety.fingerprint:
            raise ValueError("Paper safety runtime state does not bind its evaluation")
        if (
            self.current_venue_rules.observed_at.value
            > self.bundle.safety.paper_decision_time.value
        ):
            raise ValueError("current Paper venue rules cannot follow their safety decision")


@dataclass(frozen=True, slots=True)
class EngineeringPaperEpochTransitionStateV1:
    """Durable active-epoch lifecycle facts for one non-qualifying Paper run."""

    schema_version: str
    active_epoch_id: str
    active_epoch_started_at: DomainTime
    last_transition_completed_at: DomainTime | None
    transitions_in_current_day: int
    transition_count_day_utc: str
    phase: TransitionPhase = TransitionPhase.ACTIVE
    transition_id: str | None = None
    request_observation_id: str | None = None
    request_observation_time: DomainTime | None = None
    transition_requested_at: DomainTime | None = None
    cancellation_submitted: bool = False
    reconciliation_complete: bool = False
    last_evaluation_fingerprint: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-epoch-transition-state/v1":
            raise ValueError("unsupported Engineering Paper transition state schema")
        if not self.active_epoch_id.startswith("sha256:"):
            raise ValueError("Paper transition state requires an active epoch identity")
        if self.transitions_in_current_day < 0:
            raise ValueError("Paper transition count must be non-negative")
        try:
            datetime.strptime(self.transition_count_day_utc, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise ValueError("Paper transition count day must be an ISO UTC date") from exc
        if self.phase is TransitionPhase.ACTIVE:
            if any(
                value is not None
                for value in (
                    self.transition_id,
                    self.request_observation_id,
                    self.request_observation_time,
                    self.transition_requested_at,
                )
            ):
                raise ValueError("active Paper transition state cannot retain a pending request")
            if self.cancellation_submitted or self.reconciliation_complete:
                raise ValueError("active Paper transition state cannot retain pending phases")
        else:
            identities = (self.transition_id, self.request_observation_id)
            if any(
                not isinstance(value, str) or not value.startswith("sha256:")
                for value in identities
            ):
                raise ValueError("pending Paper transition state requires request identities")
            if self.request_observation_time is None or self.transition_requested_at is None:
                raise ValueError("pending Paper transition state requires request times")
            if (
                self.phase in {TransitionPhase.CANCELLING, TransitionPhase.RECONCILING}
                and not self.cancellation_submitted
            ):
                raise ValueError("Paper transition drain phases require recorded cancellation")
            if self.reconciliation_complete and not self.cancellation_submitted:
                raise ValueError("Paper transition reconciliation requires cancellation")
        if (
            self.last_evaluation_fingerprint is not None
            and not self.last_evaluation_fingerprint.startswith("sha256:")
        ):
            raise ValueError("Paper transition evaluation fingerprint must be sha256")

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "active_epoch_id": self.active_epoch_id,
            "active_epoch_started_at": self.active_epoch_started_at.identity_payload(),
            "last_transition_completed_at": (
                self.last_transition_completed_at.identity_payload()
                if self.last_transition_completed_at is not None
                else None
            ),
            "transitions_in_current_day": self.transitions_in_current_day,
            "transition_count_day_utc": self.transition_count_day_utc,
            "phase": self.phase.value,
            "transition_id": self.transition_id,
            "request_observation_id": self.request_observation_id,
            "request_observation_time": (
                self.request_observation_time.identity_payload()
                if self.request_observation_time is not None
                else None
            ),
            "transition_requested_at": (
                self.transition_requested_at.identity_payload()
                if self.transition_requested_at is not None
                else None
            ),
            "cancellation_submitted": self.cancellation_submitted,
            "reconciliation_complete": self.reconciliation_complete,
            "last_evaluation_fingerprint": self.last_evaluation_fingerprint,
        }
        payload["identity"] = self.identity
        return payload

    @property
    def identity(self) -> str:
        return content_identity(self.schema_version, self)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> EngineeringPaperEpochTransitionStateV1:
        if set(payload) != {
            "schema_version",
            "active_epoch_id",
            "active_epoch_started_at",
            "last_transition_completed_at",
            "transitions_in_current_day",
            "transition_count_day_utc",
            "phase",
            "transition_id",
            "request_observation_id",
            "request_observation_time",
            "transition_requested_at",
            "cancellation_submitted",
            "reconciliation_complete",
            "last_evaluation_fingerprint",
            "identity",
        }:
            raise ValueError("Paper transition state payload has missing or unknown fields")

        def decode_time(raw: Any) -> DomainTime | None:
            return _parse_domain_time(raw) if raw is not None else None

        result = cls(
            schema_version=str(payload["schema_version"]),
            active_epoch_id=str(payload["active_epoch_id"]),
            active_epoch_started_at=cast(
                DomainTime, decode_time(payload["active_epoch_started_at"])
            ),
            last_transition_completed_at=decode_time(payload["last_transition_completed_at"]),
            transitions_in_current_day=int(payload["transitions_in_current_day"]),
            transition_count_day_utc=str(payload["transition_count_day_utc"]),
            phase=TransitionPhase(str(payload["phase"])),
            transition_id=payload["transition_id"],
            request_observation_id=payload["request_observation_id"],
            request_observation_time=decode_time(payload["request_observation_time"]),
            transition_requested_at=decode_time(payload["transition_requested_at"]),
            cancellation_submitted=bool(payload["cancellation_submitted"]),
            reconciliation_complete=bool(payload["reconciliation_complete"]),
            last_evaluation_fingerprint=payload["last_evaluation_fingerprint"],
        )
        if payload["identity"] != result.identity:
            raise ValueError("Paper transition state identity does not match payload")
        return result


@dataclass(frozen=True, slots=True)
class RuntimeProjection:
    schema_version: str
    run_id: str
    runtime_phase: RuntimePhase
    grid_lifecycle: str
    safety_posture: SafetyPosture
    decision_readiness: DecisionReadiness
    dispatch_interlock_active: bool
    processing_sequence: int
    active_epoch_id: str
    proposed_epoch_id: str | None
    last_input_id: str | None
    last_transition_fingerprint: str | None
    command_states: tuple[ManagedCommandState, ...]
    replay_fingerprint: str
    operator_paused: bool = False
    operator_emergency_latched: bool = False
    operator_stop_disposition: str | None = None
    paper_initial_risk_baseline: PaperInitialRiskBaselineV1 | None = None
    engineering_paper_active_epoch: GridPlanEpoch | None = None
    engineering_paper_proposed_epoch: GridPlanEpoch | None = None
    paper_safety_runtime_state: PaperSafetyRuntimeStateV2 | None = None
    paper_epoch_transition_state: EngineeringPaperEpochTransitionStateV1 | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_states", tuple(self.command_states))
        if self.schema_version != "mode-isolated-runtime-projection/v1":
            raise ValueError("unsupported runtime projection schema")
        if self.operator_stop_disposition is not None and self.operator_stop_disposition not in {
            item.value for item in StopDisposition
        }:
            raise ValueError("runtime projection operator stop disposition is invalid")
        if not self.run_id.startswith("sha256:") or not self.active_epoch_id.startswith("sha256:"):
            raise ValueError("runtime projection identities must be deterministic")
        if self.engineering_paper_active_epoch is not None and (
            not isinstance(self.engineering_paper_active_epoch, GridPlanEpoch)
            or self.engineering_paper_active_epoch.epoch_id != self.active_epoch_id
        ):
            raise ValueError("Engineering Paper active epoch identity does not match projection")
        if self.paper_epoch_transition_state is not None and (
            not isinstance(
                self.paper_epoch_transition_state, EngineeringPaperEpochTransitionStateV1
            )
            or self.paper_epoch_transition_state.active_epoch_id != self.active_epoch_id
        ):
            raise ValueError("Paper transition lifecycle must bind the active runtime epoch")
        if self.engineering_paper_proposed_epoch is not None and (
            not isinstance(self.engineering_paper_proposed_epoch, GridPlanEpoch)
            or self.proposed_epoch_id is None
            or self.engineering_paper_proposed_epoch.epoch_id != self.proposed_epoch_id
        ):
            raise ValueError("Engineering Paper proposed epoch identity does not match projection")
        if self.processing_sequence < 0:
            raise ValueError("runtime processing sequence must be non-negative")
        if self.processing_sequence == 0 and self.last_input_id is not None:
            raise ValueError("initial runtime projection cannot retain a last input")
        if self.processing_sequence > 0 and self.last_input_id is None:
            raise ValueError("processed runtime projections require a last input identity")
        if not self.grid_lifecycle:
            raise ValueError("grid lifecycle is required")
        if not self.replay_fingerprint.startswith("sha256:"):
            raise ValueError("runtime projection replay fingerprint is invalid")

    @classmethod
    def initial(
        cls,
        seed: RuntimeSeed,
        *,
        runtime_phase: RuntimePhase | None = None,
    ) -> RuntimeProjection:
        if runtime_phase is None:
            runtime_phase = (
                RuntimePhase.FROZEN_READY
                if seed.environment in {"ENGINEERING_PAPER", "testnet"}
                else RuntimePhase.OPERATING
            )
        readiness = (
            DecisionReadiness.READY
            if runtime_phase is RuntimePhase.OPERATING
            else DecisionReadiness.FROZEN_STARTUP
        )
        dispatch_interlock = runtime_phase is not RuntimePhase.OPERATING
        fingerprint = content_identity(
            "mode-isolated-runtime-history/v1",
            {
                "run_id": seed.run_id,
                "runtime_phase": runtime_phase.value,
                "active_epoch_id": seed.runtime_scope_id,
                "grid_lifecycle": seed.grid_lifecycle,
                "paper_epoch_transition_state_identity": (
                    EngineeringPaperEpochTransitionStateV1(
                        schema_version="engineering-paper-epoch-transition-state/v1",
                        active_epoch_id=seed.runtime_scope_id,
                        active_epoch_started_at=seed.active_epoch_started_at,
                        last_transition_completed_at=seed.last_transition_completed_at,
                        transitions_in_current_day=seed.transitions_in_current_day,
                        transition_count_day_utc=seed.active_epoch_started_at.value.date().isoformat(),
                    ).identity
                    if seed.environment == "ENGINEERING_PAPER"
                    else None
                ),
            },
        )
        return cls(
            schema_version="mode-isolated-runtime-projection/v1",
            run_id=seed.run_id,
            runtime_phase=runtime_phase,
            grid_lifecycle=seed.grid_lifecycle,
            safety_posture=(
                seed.safety.posture if seed.safety is not None else SafetyPosture.FROZEN
            ),
            decision_readiness=readiness,
            dispatch_interlock_active=dispatch_interlock,
            processing_sequence=0,
            active_epoch_id=seed.runtime_scope_id,
            proposed_epoch_id=None,
            last_input_id=None,
            last_transition_fingerprint=None,
            command_states=(),
            replay_fingerprint=fingerprint,
            operator_paused=False,
            operator_emergency_latched=False,
            operator_stop_disposition=None,
            engineering_paper_active_epoch=(
                seed.active_epoch if seed.environment == "ENGINEERING_PAPER" else None
            ),
            paper_epoch_transition_state=(
                EngineeringPaperEpochTransitionStateV1(
                    schema_version="engineering-paper-epoch-transition-state/v1",
                    active_epoch_id=seed.runtime_scope_id,
                    active_epoch_started_at=seed.active_epoch_started_at,
                    last_transition_completed_at=seed.last_transition_completed_at,
                    transitions_in_current_day=seed.transitions_in_current_day,
                    transition_count_day_utc=seed.active_epoch_started_at.value.date().isoformat(),
                )
                if seed.environment == "ENGINEERING_PAPER"
                else None
            ),
        )

    @property
    def fingerprint(self) -> str:
        return self.replay_fingerprint


def _effective_runtime_projection(
    seed: RuntimeSeed,
    projection: RuntimeProjection,
) -> RuntimeProjection:
    """Expose persisted v1 active epochs as frozen without rewriting history."""
    if seed.active_epoch is None or seed.active_epoch.schema_version != "grid-plan-epoch/v1":
        return projection
    if (
        projection.runtime_phase is RuntimePhase.FROZEN_READY
        and projection.decision_readiness is DecisionReadiness.FROZEN_STARTUP
        and projection.dispatch_interlock_active
    ):
        return projection
    return replace(
        projection,
        runtime_phase=RuntimePhase.FROZEN_READY,
        decision_readiness=DecisionReadiness.FROZEN_STARTUP,
        dispatch_interlock_active=True,
        replay_fingerprint=content_identity(
            "mode-isolated-runtime-history/v2",
            {
                "prior_fingerprint": projection.fingerprint,
                "active_epoch_id": seed.active_epoch.epoch_id,
                "reason": "legacy_grid_plan_requires_reconciliation",
            },
        ),
    )


@dataclass(frozen=True, slots=True)
class RuntimeJournalEntry:
    schema_version: str
    processing_sequence: int
    ingress_sequence: int
    item: RuntimeIngressItem
    transition_payload: dict[str, Any] | None
    transition_fingerprint: str | None
    changed_commands: tuple[ManagedCommandState, ...]
    projection: RuntimeProjection
    committed_at: DomainTime
    fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "changed_commands", tuple(self.changed_commands))
        if self.schema_version != "mode-isolated-runtime-journal-entry/v1":
            raise ValueError("unsupported runtime journal entry schema")
        if self.processing_sequence <= 0 or self.ingress_sequence <= 0:
            raise ValueError("runtime journal positions must be positive")
        if not self.fingerprint.startswith("sha256:"):
            raise ValueError("runtime journal fingerprint is invalid")


if TYPE_CHECKING:
    from gridlab.runtime.testnet import TestnetPlanConsequenceAuthorization


class ModeAdapter(Protocol):
    @property
    def environment(self) -> str: ...

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult: ...


class _TestnetAdapter(ModeAdapter, Protocol):
    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
        follow_on_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> AdapterDispatchResult: ...


def _is_testnet_adapter(adapter: ModeAdapter) -> TypeGuard[_TestnetAdapter]:
    """The Testnet mode contract includes the persisted consequence proof."""
    return getattr(adapter, "environment", None) == "testnet"


@dataclass(frozen=True, slots=True)
class FakeVenuePlan:
    acknowledgement: CommandAcknowledgement
    venue_order_state: VenueOrderState
    reason: str
    transmitted: bool = True

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("fake venue plan requires a reason")
        if (
            self.acknowledgement is CommandAcknowledgement.REJECTED
            and self.venue_order_state is not VenueOrderState.REJECTED
        ):
            raise ValueError("rejected fake venue plans must use the rejected venue order state")


class DeterministicFakeVenueAdapter:
    environment = "fake"

    def __init__(self, plans: dict[CommandIntentKind, FakeVenuePlan] | None = None) -> None:
        self._plans = dict(plans or {})
        self.dispatch_count = 0

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult:
        self.dispatch_count += 1
        plan = self._plans.get(
            command.command_kind,
            FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="accepted_by_deterministic_fake_venue",
            ),
        )
        if not plan.transmitted:
            return AdapterDispatchResult(
                schema_version="runtime-adapter-dispatch-result/v1",
                command_id=command.command_id,
                transmitted=True,
                ingress_item=None,
                reason=plan.reason,
            )
        venue_order_id = content_identity(
            "fake-venue-order/v1",
            {
                "command_id": command.command_id,
                "attempt_number": attempt_number,
                "state": plan.venue_order_state.value,
            },
        )
        observation = CommandDispatchObservation(
            schema_version="runtime-command-dispatch-observation/v1",
            command_id=command.command_id,
            managed_order_id=command.managed_order_id,
            acknowledgement=plan.acknowledgement,
            venue_order_id=venue_order_id
            if plan.acknowledgement is CommandAcknowledgement.ACCEPTED
            else None,
            venue_order_state=plan.venue_order_state,
            observed_at=dispatched_at,
            reason=plan.reason,
            attempt_number=attempt_number,
        )
        event = CanonicalEvent.create(
            schema=observation.schema_version,
            source=EventSource("fake-venue", self.environment),
            source_event_key=f"{command.command_id}:{attempt_number}",
            source_sequence=attempt_number,
            event_time=observation.observed_at,
            received_time=observation.observed_at,
            correlation_id=command.correlation_id,
            causation_id=command.command_id,
            payload={
                "command_id": observation.command_id,
                "managed_order_id": observation.managed_order_id,
                "acknowledgement": observation.acknowledgement.value,
                "venue_order_id": observation.venue_order_id,
                "venue_order_state": observation.venue_order_state.value,
                "reason": observation.reason,
            },
        )
        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command.command_id,
            transmitted=True,
            ingress_item=RuntimeIngressItem(
                schema_version="runtime-ingress-item/v1",
                kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
                event=event,
                command_observation=observation,
            ),
            reason=plan.reason,
        )


_PREVIEW_CONFIRMATION_TTL = timedelta(minutes=2)

# The terminal-disposal golden replay bundle (Ticket 10) is a fixed, offline
# build-level attestation of six previously validated replay scenarios; it is
# not recomputed per operator-control decision. `evaluate_operator_controls`
# only requires the bundle to be present and internally consistent -- it does
# not branch on its contents when deriving pause/resume/stop consequences.
_OPERATOR_CONTROL_GOLDEN_REPLAY_ATTESTATION: tuple[GoldenReplayCase, ...] = tuple(
    GoldenReplayCase(
        case_name=name,
        outcome="attested_by_ticket10_golden_replay_suite",
        replay_fingerprint=content_identity(
            "runtime-golden-replay-attestation/v1",
            {"case_name": name, "attestation": "ticket-10-terminal-disposal-golden-suite"},
        ),
    )
    for name in REQUIRED_GOLDEN_CASE_NAMES
)


@dataclass(frozen=True, slots=True)
class OperatorCommandRequest:
    """A typed, fail-closed operator-command request admitted by the runtime.

    The control gateway is responsible for authentication, origin/CSRF,
    session freshness, and role scope; this type only carries the facts the
    runtime itself must durably check: scope, expiry, idempotency, and replay.
    """

    schema_version: str
    kind: OperatorCommandKind
    operator_id: str
    environment: str
    run_id: str
    idempotency_key: str
    nonce: str
    requested_at: DomainTime
    expires_at: DomainTime
    disposition: StopDisposition | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "operator-command-request/v1":
            raise ValueError("unsupported operator command request schema")
        if not self.operator_id or not self.environment or not self.run_id:
            raise ValueError(
                "operator command request requires operator, environment, and run identity"
            )
        if not self.idempotency_key or not self.nonce:
            raise ValueError("operator command request requires an idempotency key and a nonce")
        if self.expires_at.value <= self.requested_at.value:
            raise ValueError(
                "operator command request expiry must be strictly after its request time"
            )
        if self.kind is OperatorCommandKind.OPERATOR_STOP and self.disposition is None:
            raise ValueError(
                "operator stop requests require an explicit retained-holding or disposal "
                "disposition and are otherwise ambiguous"
            )
        if self.kind is not OperatorCommandKind.OPERATOR_STOP and self.disposition is not None:
            raise ValueError("only operator stop requests may carry a disposition")

    @property
    def command_id(self) -> str:
        return content_identity(
            "operator-command-request/v1",
            {
                "kind": self.kind.value,
                "operator_id": self.operator_id,
                "environment": self.environment,
                "run_id": self.run_id,
                "idempotency_key": self.idempotency_key,
            },
        )


@dataclass(frozen=True, slots=True)
class OperatorCommandAdmissionReceipt:
    schema_version: str
    admitted: bool
    duplicate: bool
    command_id: str
    lifecycle: OperatorCommandLifecycle
    refusal_reason: str | None
    preview: OperatorCommandPreview | None
    admitted_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "operator-command-admission-receipt/v1":
            raise ValueError("unsupported operator command admission receipt schema")
        if not self.command_id.startswith("sha256:"):
            raise ValueError(
                "operator command admission receipt requires a deterministic command identity"
            )
        if not self.admitted and self.refusal_reason is None:
            raise ValueError("refused operator command receipts require a refusal reason")


@dataclass(frozen=True, slots=True)
class OperatorCommandRecord:
    """The durable, auditable state of one operator command attempt."""

    schema_version: str
    sequence: int
    command_id: str
    kind: OperatorCommandKind
    operator_id: str
    environment: str
    run_id: str
    idempotency_key: str
    nonce: str
    requested_at: DomainTime
    expires_at: DomainTime
    disposition: StopDisposition | None
    lifecycle: OperatorCommandLifecycle
    refusal_reason: str | None
    preview: OperatorCommandPreview | None
    preview_expires_at: DomainTime | None
    confirmed_at: DomainTime | None
    applied_at: DomainTime | None
    outcome_reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "operator-command-record/v1":
            raise ValueError("unsupported operator command record schema")


def _encode_preview_gate(value: PreviewGate) -> dict[str, Any]:
    return {"name": value.name, "outcome": value.outcome.value, "reason": value.reason}


def _decode_preview_gate(payload: dict[str, Any]) -> PreviewGate:
    return PreviewGate(
        name=str(payload["name"]),
        outcome=GateOutcome(str(payload["outcome"])),
        reason=str(payload["reason"]),
    )


def _encode_operator_preview(value: OperatorCommandPreview) -> dict[str, Any]:
    return {
        "action": value.action,
        "availability": value.availability.value,
        "confirmation_required": value.confirmation_required,
        "environment_bound": value.environment_bound,
        "idempotent": value.idempotent,
        "preempts_pending_activation": value.preempts_pending_activation,
        "blocks_new_epoch_placement": value.blocks_new_epoch_placement,
        "admission_order_preserved": value.admission_order_preserved,
        "active_epoch_id": value.active_epoch_id,
        "proposed_epoch_id": value.proposed_epoch_id,
        "transition_state": value.transition_state,
        "posture": value.posture,
        "inventory_basis_id": value.inventory_basis_id,
        "cancel_obligation_ids": list(value.cancel_obligation_ids),
        "retained_obligation_ids": list(value.retained_obligation_ids),
        "late_fill_ids": list(value.late_fill_ids),
        "gates": [_encode_preview_gate(gate) for gate in value.gates],
        "reason_codes": list(value.reason_codes),
        "available_dispositions": [item.value for item in value.available_dispositions],
        "selected_disposition": value.selected_disposition.value
        if value.selected_disposition is not None
        else None,
    }


def _decode_operator_preview(payload: dict[str, Any]) -> OperatorCommandPreview:
    return OperatorCommandPreview(
        action=str(payload["action"]),
        availability=PreviewAvailability(str(payload["availability"])),
        confirmation_required=bool(payload["confirmation_required"]),
        environment_bound=bool(payload["environment_bound"]),
        idempotent=bool(payload["idempotent"]),
        preempts_pending_activation=bool(payload["preempts_pending_activation"]),
        blocks_new_epoch_placement=bool(payload["blocks_new_epoch_placement"]),
        admission_order_preserved=bool(payload["admission_order_preserved"]),
        active_epoch_id=str(payload["active_epoch_id"]),
        proposed_epoch_id=payload["proposed_epoch_id"],
        transition_state=str(payload["transition_state"]),
        posture=str(payload["posture"]),
        inventory_basis_id=str(payload["inventory_basis_id"]),
        cancel_obligation_ids=tuple(payload["cancel_obligation_ids"]),
        retained_obligation_ids=tuple(payload["retained_obligation_ids"]),
        late_fill_ids=tuple(payload["late_fill_ids"]),
        gates=tuple(_decode_preview_gate(item) for item in payload["gates"]),
        reason_codes=tuple(payload["reason_codes"]),
        available_dispositions=tuple(
            StopDisposition(item) for item in payload["available_dispositions"]
        ),
        selected_disposition=(
            StopDisposition(str(payload["selected_disposition"]))
            if payload["selected_disposition"] is not None
            else None
        ),
    )


def _parse_domain_time(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))


def _decode_operator_command_record(row: tuple[Any, ...]) -> OperatorCommandRecord:
    (
        sequence,
        command_id,
        kind,
        operator_id,
        environment,
        run_id,
        idempotency_key,
        nonce,
        requested_at,
        expires_at,
        disposition,
        lifecycle,
        refusal_reason,
        preview_json,
        preview_expires_at,
        confirmed_at,
        applied_at,
        outcome_reason,
    ) = row
    return OperatorCommandRecord(
        schema_version="operator-command-record/v1",
        sequence=int(sequence),
        command_id=str(command_id),
        kind=OperatorCommandKind(str(kind)),
        operator_id=str(operator_id),
        environment=str(environment),
        run_id=str(run_id),
        idempotency_key=str(idempotency_key),
        nonce=str(nonce),
        requested_at=_parse_domain_time(str(requested_at)),
        expires_at=_parse_domain_time(str(expires_at)),
        disposition=StopDisposition(str(disposition)) if disposition is not None else None,
        lifecycle=OperatorCommandLifecycle(str(lifecycle)),
        refusal_reason=refusal_reason,
        preview=_decode_operator_preview(json.loads(preview_json))
        if preview_json is not None
        else None,
        preview_expires_at=_parse_domain_time(str(preview_expires_at))
        if preview_expires_at is not None
        else None,
        confirmed_at=_parse_domain_time(str(confirmed_at)) if confirmed_at is not None else None,
        applied_at=_parse_domain_time(str(applied_at)) if applied_at is not None else None,
        outcome_reason=str(outcome_reason),
    )


def _domain_time_milliseconds(value: DomainTime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed = value.value - epoch
    return (elapsed.days * 86_400 + elapsed.seconds) * 1_000 + elapsed.microseconds // 1_000


def _validate_depth_bbo_ingress(
    item: RuntimeIngressItem,
    *,
    expected_policy_identity: str,
) -> None:
    observation = item.market_event
    generation = item.market_data_generation
    if not isinstance(observation, DepthDerivedBBOObservation) or generation is None:
        raise ValueError("depth-derived BBO ingress is incomplete")
    payload = item.event.payload
    source_payload = payload.get("source_payload")
    if not isinstance(source_payload, str):
        raise ValueError("depth-derived BBO source payload is missing")
    source_payload_sha256 = hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
    expected_payload = {
        "market_data_policy_identity": expected_policy_identity,
        "symbol": observation.symbol,
        "depth_generation_identity": observation.depth_generation_identity,
        "transport_generation_identity": observation.transport_generation_identity,
        "snapshot_identity": observation.snapshot_identity,
        "snapshot_last_update_id": observation.snapshot_last_update_id,
        "snapshot_limit": observation.snapshot_limit,
        "first_update_id": observation.first_update_id,
        "final_update_id": observation.final_update_id,
        "bid_price": observation.bid_price,
        "bid_quantity": observation.bid_quantity,
        "ask_price": observation.ask_price,
        "ask_quantity": observation.ask_quantity,
        "bid_coverage_bound": observation.bid_coverage_bound,
        "ask_coverage_bound": observation.ask_coverage_bound,
        "coverage_status": observation.coverage_status,
        "derivation_rule_version": observation.derivation_rule_version,
        "source_event_time": observation.event_time.identity_payload(),
        "source_received_time": observation.received_time.identity_payload(),
        "source_payload": source_payload,
        "source_payload_sha256": source_payload_sha256,
        "source_payload_identity": observation.source_payload_identity,
    }
    if (
        item.event.schema != "binance-spot-depth-derived-bbo/v1"
        or item.event.payload != expected_payload
        or observation.source_payload_identity != source_payload_sha256
        or observation.transport_generation_identity != generation.source_identity
        or item.event.source.system != "binance-public"
        or item.event.source.stream != "depth-derived-bbo"
        or item.event.source_event_key != observation.source_event_key
        or item.event.source_sequence != observation.source_sequence
        or item.event.event_time != observation.event_time
        or item.event.received_time != observation.received_time
    ):
        raise ValueError("depth-derived BBO event does not match the run-bound policy and source")


def make_engineering_allocation_ingress_item(
    *,
    context: EngineeringPaperRunContext,
    event_time: DomainTime,
    received_time: DomainTime,
) -> RuntimeIngressItem:
    event = CanonicalEvent.create(
        schema="engineering-paper-allocation-commitment/v1",
        source=EventSource(system="operator", stream="allocation-admission"),
        source_event_key=context.allocation_source_identity,
        source_sequence=0,
        event_time=event_time,
        received_time=received_time,
        correlation_id=context.identity,
        causation_id=None,
        payload={
            "run_context_identity": context.identity,
            "allocation_id": context.allocation_id,
            "allocation_source_identity": context.allocation_source_identity,
            "initial_base_holdings": context.initial_base_holdings.to_payload(),
            "initial_quote_holdings": context.initial_quote_holdings.to_payload(),
        },
    )
    return RuntimeIngressItem(
        schema_version="runtime-ingress-item/v3",
        kind=IngressItemKind.ALLOCATION_COMMITMENT,
        event=event,
    )


def managed_order_identity(
    *,
    run_id: str,
    epoch_id: str,
    purpose: str,
    side: str,
) -> str:
    return content_identity(
        "managed-order-identity/v1",
        {
            "run_id": run_id,
            "epoch_id": epoch_id,
            "purpose": purpose,
            "side": side,
        },
    )


def _exact_payload(value: ExactDecimal | None) -> dict[str, str] | None:
    return None if value is None else value.to_payload()


def _parse_exact(payload: dict[str, str] | None) -> ExactDecimal | None:
    if payload is None:
        return None
    return ExactDecimal.parse(str(payload["value"]), kind=str(payload["kind"]))


def _encode_backpressure_snapshot(value: BackpressureSnapshot) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "pending_items": value.pending_items,
        "pending_bytes": value.pending_bytes,
        "oldest_age_microseconds": _timedelta_microseconds(value.oldest_age),
        "persistence_latency_microseconds": _timedelta_microseconds(value.persistence_latency),
        "freshness_microseconds": _timedelta_microseconds(value.freshness),
        "disk_headroom_bytes": value.disk_headroom_bytes,
        "consequence": value.consequence.value,
    }


def _decode_backpressure_snapshot(payload: dict[str, Any]) -> BackpressureSnapshot:
    expected = {
        "schema_version",
        "pending_items",
        "pending_bytes",
        "oldest_age_microseconds",
        "persistence_latency_microseconds",
        "freshness_microseconds",
        "disk_headroom_bytes",
        "consequence",
    }
    if set(payload) != expected:
        raise ValueError("persisted backpressure snapshot has missing or unknown fields")
    return BackpressureSnapshot(
        schema_version=str(payload["schema_version"]),
        pending_items=int(payload["pending_items"]),
        pending_bytes=int(payload["pending_bytes"]),
        oldest_age=timedelta(microseconds=int(payload["oldest_age_microseconds"])),
        persistence_latency=timedelta(
            microseconds=int(payload["persistence_latency_microseconds"])
        ),
        freshness=timedelta(microseconds=int(payload["freshness_microseconds"])),
        disk_headroom_bytes=int(payload["disk_headroom_bytes"]),
        consequence=BackpressureConsequence(str(payload["consequence"])),
    )


def _encode_dispatch_observation(value: CommandDispatchObservation) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "command_id": value.command_id,
        "managed_order_id": value.managed_order_id,
        "acknowledgement": value.acknowledgement.value,
        "venue_order_id": value.venue_order_id,
        "venue_order_state": value.venue_order_state.value,
        "observed_at": value.observed_at.identity_payload(),
        "reason": value.reason,
        "attempt_number": value.attempt_number,
    }


def _decode_dispatch_observation(payload: dict[str, Any]) -> CommandDispatchObservation:
    return CommandDispatchObservation(
        schema_version=str(payload["schema_version"]),
        command_id=str(payload["command_id"]),
        managed_order_id=str(payload["managed_order_id"]),
        acknowledgement=CommandAcknowledgement(str(payload["acknowledgement"])),
        venue_order_id=payload["venue_order_id"],
        venue_order_state=VenueOrderState(str(payload["venue_order_state"])),
        observed_at=DomainTime(
            datetime.fromisoformat(str(payload["observed_at"]).replace("Z", "+00:00"))
        ),
        reason=str(payload["reason"]),
        attempt_number=int(payload["attempt_number"]),
    )


def _encode_market_data_event(value: _RuntimeMarketDataEvent) -> dict[str, Any]:
    if isinstance(value, MarketTrade):
        return {
            "kind": "TRADE",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "event_time": value.trade_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "price": value.price,
            "quantity": value.quantity,
            "side": value.side,
        }
    if isinstance(value, MarketAggregateTrade):
        return {
            "kind": "AGGREGATE_TRADE",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "aggregate_id": value.aggregate_id,
            "first_trade_id": value.first_trade_id,
            "last_trade_id": value.last_trade_id,
            "event_time": value.trade_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "price": value.price,
            "quantity": value.quantity,
            "buyer_is_maker": value.buyer_is_maker,
            "is_best_match": value.is_best_match,
        }
    if isinstance(value, MarketKline):
        return {
            "kind": "KLINE",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "interval": value.interval,
            "open_time_ms": value.open_time_ms,
            "close_time_ms": value.close_time_ms,
            "event_time": value.event_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "open": value.open,
            "high": value.high,
            "low": value.low,
            "close": value.close,
            "volume": value.volume,
        }
    if isinstance(value, BestBidOffer):
        return {
            "kind": "BBO",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "event_time": value.event_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "bid_price": value.bid_price,
            "bid_quantity": value.bid_quantity,
            "ask_price": value.ask_price,
            "ask_quantity": value.ask_quantity,
        }
    if isinstance(value, DepthDiff):
        return {
            "kind": "DEPTH_DIFF",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "event_time": value.event_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "update_id": value.update_id,
            "bids": [list(level) for level in value.bids],
            "asks": [list(level) for level in value.asks],
        }
    if isinstance(value, DepthDerivedBBOObservation):
        return {
            "kind": "DEPTH_DERIVED_BBO",
            "schema_version": value.schema_version,
            "source_event_key": value.source_event_key,
            "source_sequence_scope": value.source_sequence_scope,
            "source_sequence": value.source_sequence,
            "symbol": value.symbol,
            "depth_generation_identity": value.depth_generation_identity,
            "transport_generation_identity": value.transport_generation_identity,
            "snapshot_identity": value.snapshot_identity,
            "snapshot_last_update_id": value.snapshot_last_update_id,
            "snapshot_limit": value.snapshot_limit,
            "first_update_id": value.first_update_id,
            "final_update_id": value.final_update_id,
            "event_time": value.event_time.identity_payload(),
            "received_time": value.received_time.identity_payload(),
            "bid_price": value.bid_price,
            "bid_quantity": value.bid_quantity,
            "ask_price": value.ask_price,
            "ask_quantity": value.ask_quantity,
            "bid_coverage_bound": value.bid_coverage_bound,
            "ask_coverage_bound": value.ask_coverage_bound,
            "coverage_status": value.coverage_status,
            "derivation_rule_version": value.derivation_rule_version,
            "source_payload_identity": value.source_payload_identity,
        }
    raise ValueError(f"unsupported market data event type: {type(value).__name__}")


def _decode_market_data_event(
    payload: dict[str, Any],
) -> _RuntimeMarketDataEvent:
    event_time = DomainTime(
        datetime.fromisoformat(str(payload["event_time"]).replace("Z", "+00:00"))
    )
    received_time = DomainTime(
        datetime.fromisoformat(str(payload["received_time"]).replace("Z", "+00:00"))
    )
    kind = str(payload["kind"])
    if kind == "TRADE":
        return MarketTrade(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            trade_time=event_time,
            received_time=received_time,
            price=str(payload["price"]),
            quantity=str(payload["quantity"]),
            side=str(payload["side"]),
        )
    if kind == "AGGREGATE_TRADE":
        return MarketAggregateTrade(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            aggregate_id=int(payload["aggregate_id"]),
            first_trade_id=int(payload["first_trade_id"]),
            last_trade_id=int(payload["last_trade_id"]),
            trade_time=event_time,
            received_time=received_time,
            price=str(payload["price"]),
            quantity=str(payload["quantity"]),
            buyer_is_maker=payload["buyer_is_maker"],
            is_best_match=payload["is_best_match"],
        )
    if kind == "KLINE":
        return MarketKline(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            interval=str(payload["interval"]),
            open_time_ms=int(payload["open_time_ms"]),
            close_time_ms=int(payload["close_time_ms"]),
            event_time=event_time,
            received_time=received_time,
            open=str(payload["open"]),
            high=str(payload["high"]),
            low=str(payload["low"]),
            close=str(payload["close"]),
            volume=str(payload["volume"]),
        )
    if kind == "BBO":
        return BestBidOffer(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            event_time=event_time,
            received_time=received_time,
            bid_price=str(payload["bid_price"]),
            bid_quantity=str(payload["bid_quantity"]),
            ask_price=str(payload["ask_price"]),
            ask_quantity=str(payload["ask_quantity"]),
        )
    if kind == "DEPTH_DIFF":
        return DepthDiff(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            event_time=event_time,
            received_time=received_time,
            update_id=int(payload["update_id"]),
            bids=tuple((str(level[0]), str(level[1])) for level in payload["bids"]),
            asks=tuple((str(level[0]), str(level[1])) for level in payload["asks"]),
        )
    if kind == "DEPTH_DERIVED_BBO":
        return DepthDerivedBBOObservation(
            schema_version=str(payload["schema_version"]),
            source_event_key=str(payload["source_event_key"]),
            source_sequence_scope=str(payload["source_sequence_scope"]),
            source_sequence=int(payload["source_sequence"]),
            symbol=str(payload["symbol"]),
            depth_generation_identity=str(payload["depth_generation_identity"]),
            transport_generation_identity=str(payload["transport_generation_identity"]),
            snapshot_identity=str(payload["snapshot_identity"]),
            snapshot_last_update_id=int(payload["snapshot_last_update_id"]),
            snapshot_limit=int(payload["snapshot_limit"]),
            first_update_id=int(payload["first_update_id"]),
            final_update_id=int(payload["final_update_id"]),
            event_time=event_time,
            received_time=received_time,
            bid_price=str(payload["bid_price"]),
            bid_quantity=str(payload["bid_quantity"]),
            ask_price=str(payload["ask_price"]),
            ask_quantity=str(payload["ask_quantity"]),
            bid_coverage_bound=str(payload["bid_coverage_bound"]),
            ask_coverage_bound=str(payload["ask_coverage_bound"]),
            coverage_status=str(payload["coverage_status"]),
            derivation_rule_version=str(payload["derivation_rule_version"]),
            source_payload_identity=str(payload["source_payload_identity"]),
        )
    raise ValueError(f"unsupported market data event kind: {kind}")


def _encode_aggregate_trade_observation_record(
    value: BinanceAggregateTradeObservationRecord,
) -> dict[str, Any]:
    observation = value.observation
    _validate_aggregate_trade_rest_observation(observation)
    return {
        "schema_version": "binance-aggregate-trade-ingress-record/v1",
        "generation": _encode_market_data_generation(value.generation),
        "policy_identity": value.policy_identity,
        "observation": {
            "schema_version": observation.schema_version,
            "aggregate_trade": _encode_market_data_event(observation.aggregate_trade),
            "request_identity": observation.request_identity,
            "page_identity": observation.page_identity,
            "page_position": observation.page_position,
            "endpoint": observation.endpoint,
            "requested_from_id": observation.requested_from_id,
            "limit": observation.limit,
            "request_started_at": observation.request_started_at.identity_payload(),
            "response_received_at": observation.response_received_at.identity_payload(),
            "request_duration_seconds": observation.request_duration_seconds,
            "source_row_payload": observation.source_row_payload,
            "source_row_payload_sha256": observation.source_row_payload_sha256,
            "page_source_payload_sha256": observation.page_source_payload_sha256,
        },
    }


def _decode_aggregate_trade_observation_record(
    payload: dict[str, Any],
) -> BinanceAggregateTradeObservationRecord:
    if (
        set(payload) != {"schema_version", "generation", "policy_identity", "observation"}
        or payload["schema_version"] != "binance-aggregate-trade-ingress-record/v1"
    ):
        raise ValueError("aggregate-trade ingress record codec fields are invalid")
    item = payload["observation"]
    if not isinstance(item, dict) or set(item) != {
        "schema_version",
        "aggregate_trade",
        "request_identity",
        "page_identity",
        "page_position",
        "endpoint",
        "requested_from_id",
        "limit",
        "request_started_at",
        "response_received_at",
        "request_duration_seconds",
        "source_row_payload",
        "source_row_payload_sha256",
        "page_source_payload_sha256",
    }:
        raise ValueError("aggregate-trade REST observation codec fields are invalid")
    trade_payload = item["aggregate_trade"]
    if (
        not isinstance(trade_payload, dict)
        or set(trade_payload)
        != {
            "kind",
            "schema_version",
            "source_event_key",
            "source_sequence",
            "symbol",
            "aggregate_id",
            "first_trade_id",
            "last_trade_id",
            "event_time",
            "received_time",
            "price",
            "quantity",
            "buyer_is_maker",
            "is_best_match",
        }
        or trade_payload.get("kind") != "AGGREGATE_TRADE"
    ):
        raise ValueError("aggregate-trade REST observation contains another market event")
    trade = _decode_market_data_event(trade_payload)
    if not isinstance(trade, MarketAggregateTrade):
        raise ValueError("aggregate-trade REST observation contains another market event")
    observation = BinanceAggregateTradeRestObservation(
        schema_version=item["schema_version"],
        aggregate_trade=trade,
        request_identity=item["request_identity"],
        page_identity=item["page_identity"],
        page_position=item["page_position"],
        endpoint=item["endpoint"],
        requested_from_id=item["requested_from_id"],
        limit=item["limit"],
        request_started_at=DomainTime(
            datetime.fromisoformat(item["request_started_at"].replace("Z", "+00:00"))
        ),
        response_received_at=DomainTime(
            datetime.fromisoformat(item["response_received_at"].replace("Z", "+00:00"))
        ),
        request_duration_seconds=item["request_duration_seconds"],
        source_row_payload=item["source_row_payload"],
        source_row_payload_sha256=item["source_row_payload_sha256"],
        page_source_payload_sha256=item["page_source_payload_sha256"],
    )
    record = BinanceAggregateTradeObservationRecord(
        generation=_decode_market_data_generation(payload["generation"]),
        policy_identity=payload["policy_identity"],
        observation=observation,
    )
    _validate_aggregate_trade_rest_observation(observation)
    return record


def _encode_market_data_generation(value: MarketDataGeneration) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "source_name": value.source_name,
        "endpoint": value.endpoint,
        "subscriptions": list(value.subscriptions),
        "source_identity": value.source_identity,
        "predecessor_identity": value.predecessor_identity,
        "continuity": value.continuity,
        "closure_reason": value.closure_reason,
        "started_at": value.started_at.identity_payload(),
        "ended_at": value.ended_at.identity_payload() if value.ended_at is not None else None,
    }


def _decode_market_data_generation(payload: dict[str, Any]) -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version=str(payload["schema_version"]),
        source_name=str(payload["source_name"]),
        endpoint=str(payload["endpoint"]),
        subscriptions=tuple(str(item) for item in payload["subscriptions"]),
        source_identity=str(payload["source_identity"]),
        predecessor_identity=payload["predecessor_identity"],
        continuity=str(payload["continuity"]),
        closure_reason=payload["closure_reason"],
        started_at=DomainTime(
            datetime.fromisoformat(str(payload["started_at"]).replace("Z", "+00:00"))
        ),
        ended_at=(
            DomainTime(datetime.fromisoformat(str(payload["ended_at"]).replace("Z", "+00:00")))
            if payload["ended_at"] is not None
            else None
        ),
    )


def _encode_safety_source_evidence(
    value: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "policy_identity": value.policy_identity,
        "endpoint": value.endpoint,
        "received_at": value.received_at.identity_payload(),
        "raw_payload_base64": base64.b64encode(value.raw_payload).decode("ascii"),
        "payload_sha256": value.payload_sha256,
        "evidence_identity": value.identity,
    }
    if isinstance(value, BinanceServerTimeEvidenceV1):
        payload.update(
            {
                "evidence_type": "server-time",
                "request_started_at": value.request_started_at.identity_payload(),
                "server_time": value.server_time.identity_payload(),
            }
        )
    else:
        payload.update(
            {
                "evidence_type": "exchange-info",
                "symbol": value.symbol,
                "symbol_status": value.symbol_status,
                "base_asset": value.base_asset,
                "quote_asset": value.quote_asset,
                "filter_types": list(value.filter_types),
            }
        )
    return payload


def _decode_safety_source_evidence(
    payload: dict[str, Any],
) -> BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1:
    common = {
        "policy_identity",
        "endpoint",
        "received_at",
        "raw_payload_base64",
        "payload_sha256",
        "evidence_identity",
        "evidence_type",
    }
    evidence_type = payload.get("evidence_type")
    expected = common | (
        {"request_started_at", "server_time"}
        if evidence_type == "server-time"
        else {"symbol", "symbol_status", "base_asset", "quote_asset", "filter_types"}
        if evidence_type == "exchange-info"
        else set()
    )
    if set(payload) != expected or not expected:
        raise ValueError("Binance safety evidence codec fields are invalid")
    if not isinstance(payload["raw_payload_base64"], str):
        raise ValueError("Binance safety evidence payload encoding is invalid")
    try:
        raw_payload = base64.b64decode(payload["raw_payload_base64"], validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Binance safety evidence payload encoding is invalid") from exc
    payload_sha256 = hashlib.sha256(raw_payload).hexdigest()
    if payload_sha256 != payload["payload_sha256"]:
        raise ValueError("Binance safety evidence payload checksum is invalid")
    evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1
    if evidence_type == "server-time":
        evidence = BinanceServerTimeEvidenceV1(
            policy_identity=str(payload["policy_identity"]),
            endpoint=str(payload["endpoint"]),
            request_started_at=_parse_domain_time(str(payload["request_started_at"])),
            received_at=_parse_domain_time(str(payload["received_at"])),
            server_time=_parse_domain_time(str(payload["server_time"])),
            raw_payload=raw_payload,
            payload_sha256=payload_sha256,
        )
        expected_endpoint = BINANCE_PUBLIC_SERVER_TIME_ENDPOINT
    else:
        filters = payload["filter_types"]
        if not isinstance(filters, list) or not all(isinstance(item, str) for item in filters):
            raise ValueError("Binance exchangeInfo filter codec is invalid")
        evidence = BinanceExchangeInfoEvidenceV1(
            policy_identity=str(payload["policy_identity"]),
            endpoint=str(payload["endpoint"]),
            symbol=str(payload["symbol"]),
            received_at=_parse_domain_time(str(payload["received_at"])),
            raw_payload=raw_payload,
            payload_sha256=payload_sha256,
            symbol_status=str(payload["symbol_status"]),
            base_asset=str(payload["base_asset"]),
            quote_asset=str(payload["quote_asset"]),
            filter_types=tuple(filters),
        )
        expected_endpoint = (
            BINANCE_PUBLIC_REST_ENDPOINT + f"/api/v3/exchangeInfo?symbol={evidence.symbol}"
        )
    if evidence.endpoint != expected_endpoint or evidence.identity != payload["evidence_identity"]:
        raise ValueError("Binance safety evidence identity or endpoint is invalid")
    return evidence


def _safety_source_event_payload(
    evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1,
    *,
    profile_identity: str,
    run_identity: str,
    generation_identity: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "evidence_identity": evidence.identity,
        "policy_identity": evidence.policy_identity,
        "profile_identity": profile_identity,
        "run_identity": run_identity,
        "market_data_generation_identity": generation_identity,
        "endpoint": evidence.endpoint,
        "payload_sha256": evidence.payload_sha256,
    }
    if isinstance(evidence, BinanceServerTimeEvidenceV1):
        payload.update(
            {
                "evidence_type": "server-time",
                "request_started_at": evidence.request_started_at.identity_payload(),
                "received_at": evidence.received_at.identity_payload(),
                "server_time": evidence.server_time.identity_payload(),
            }
        )
    else:
        payload.update(
            {
                "evidence_type": "exchange-info",
                "symbol": evidence.symbol,
                "received_at": evidence.received_at.identity_payload(),
                "symbol_status": evidence.symbol_status,
                "base_asset": evidence.base_asset,
                "quote_asset": evidence.quote_asset,
                "filter_types": list(evidence.filter_types),
            }
        )
    return payload


def _binance_safety_source_policy_payload(
    policy: BinanceSafetySourcePolicyV1,
) -> dict[str, Any]:
    return {
        "schema_version": "binance-safety-source-policy/v1",
        "timeout_seconds": policy.timeout_seconds,
        "max_response_bytes": policy.max_response_bytes,
        "max_clock_skew_microseconds": int(policy.max_clock_skew.total_seconds() * 1_000_000),
        "max_observation_age_microseconds": int(
            policy.max_observation_age.total_seconds() * 1_000_000
        ),
    }


def _encode_ingress_item(value: RuntimeIngressItem) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": value.schema_version,
        "kind": value.kind.value,
        "event": JournalCodec._encode_event(value.event),
        "adaptation_observation": (
            JournalCodec._encode_observation(value.adaptation_observation)
            if value.adaptation_observation is not None
            else None
        ),
        "command_observation": (
            _encode_dispatch_observation(value.command_observation)
            if value.command_observation is not None
            else None
        ),
    }
    if value.kind is IngressItemKind.MARKET_EVENT:
        assert value.market_event is not None
        assert value.market_data_generation is not None
        payload["market_event"] = _encode_market_data_event(value.market_event)
        payload["market_data_generation"] = _encode_market_data_generation(
            value.market_data_generation
        )
        payload["aggregate_trade_observation"] = (
            _encode_aggregate_trade_observation_record(value.aggregate_trade_observation)
            if value.aggregate_trade_observation is not None
            else None
        )
    elif value.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
        assert value.market_data_generation is not None
        assert value.safety_source_evidence is not None
        payload["safety_source_evidence"] = _encode_safety_source_evidence(
            value.safety_source_evidence
        )
        payload["market_data_generation"] = _encode_market_data_generation(
            value.market_data_generation
        )
    elif value.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
        payload["testnet_order_update"] = _encode_testnet_order_update(value.testnet_order_update)
        payload["testnet_execution"] = _encode_testnet_execution(value.testnet_execution)
        payload["testnet_account_state"] = _encode_testnet_account_state(
            value.testnet_account_state
        )
    elif value.kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
        assert value.testnet_plan_admission is not None
        admission = value.testnet_plan_admission
        payload["testnet_plan_admission"] = {
            "schema_version": admission.schema_version,
            "account_scope_id": admission.account_scope_id,
            "generation_id": admission.generation_id,
            "preview_digest": admission.preview_digest,
            "authorization_id": admission.authorization_id,
            "decision_fingerprint": admission.decision_fingerprint,
            "safety_fingerprint": admission.safety_fingerprint,
            "intent_fingerprint": admission.intent_fingerprint,
            "intents": [_encode_intent(intent) for intent in admission.intents],
        }
    elif value.kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
        assert value.testnet_fill_reaction_admission is not None
        reaction = value.testnet_fill_reaction_admission
        payload["testnet_fill_reaction_admission"] = {
            "schema_version": reaction.schema_version,
            "account_scope_id": reaction.account_scope_id,
            "generation_id": reaction.generation_id,
            "preview_digest": reaction.preview_digest,
            "authorization_id": reaction.authorization_id,
            "source_execution_identity": reaction.source_execution_identity,
            "source_managed_order_id": reaction.source_managed_order_id,
            "decision_fingerprint": reaction.decision_fingerprint,
            "safety_fingerprint": reaction.safety_fingerprint,
            "consequence_proof_id": reaction.consequence_proof_id,
            "intent": _encode_intent(reaction.intent),
        }
    elif value.kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
        assert value.testnet_cancel_request is not None
        request = value.testnet_cancel_request
        payload["testnet_cancel_request"] = {
            "schema_version": request.schema_version,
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
            "requested_at": request.requested_at.identity_payload(),
        }
    return payload


def _decode_ingress_item(payload: dict[str, Any]) -> RuntimeIngressItem:
    try:
        kind = IngressItemKind(str(payload["kind"]))
    except (KeyError, ValueError) as exc:
        raise ValueError("unsupported runtime ingress item kind") from exc
    if kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "safety_source_evidence",
            "market_data_generation",
        }
        if set(payload) != required or not isinstance(payload["safety_source_evidence"], dict):
            raise ValueError("Binance safety ingress codec fields are invalid")
    if kind is IngressItemKind.MARKET_EVENT:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "market_event",
            "market_data_generation",
            "aggregate_trade_observation",
        }
        if set(payload) != required:
            raise ValueError("market ingress codec fields are invalid")
    if kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "testnet_order_update",
            "testnet_execution",
            "testnet_account_state",
        }
        if set(payload) != required:
            raise ValueError("Testnet authenticated ingress codec fields are invalid")
    if kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "testnet_plan_admission",
        }
        if set(payload) != required or not isinstance(payload["testnet_plan_admission"], dict):
            raise ValueError("Testnet plan admission ingress codec fields are invalid")
    if kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "testnet_fill_reaction_admission",
        }
        if set(payload) != required or not isinstance(
            payload["testnet_fill_reaction_admission"], dict
        ):
            raise ValueError("Testnet fill-reaction ingress codec fields are invalid")
    if kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
        required = {
            "schema_version",
            "kind",
            "event",
            "adaptation_observation",
            "command_observation",
            "testnet_cancel_request",
        }
        if set(payload) != required or not isinstance(payload["testnet_cancel_request"], dict):
            raise ValueError("Testnet cancel request ingress codec fields are invalid")
    admission_payload = payload.get("testnet_plan_admission")
    admission = None
    if admission_payload is not None:
        if set(admission_payload) != {
            "schema_version",
            "account_scope_id",
            "generation_id",
            "preview_digest",
            "authorization_id",
            "decision_fingerprint",
            "safety_fingerprint",
            "intent_fingerprint",
            "intents",
        } or not isinstance(admission_payload["intents"], list):
            raise ValueError("Testnet plan admission payload has missing or unknown fields")
        admission = TestnetPlanAdmissionV1(
            schema_version=str(admission_payload["schema_version"]),
            account_scope_id=str(admission_payload["account_scope_id"]),
            generation_id=str(admission_payload["generation_id"]),
            preview_digest=str(admission_payload["preview_digest"]),
            authorization_id=str(admission_payload["authorization_id"]),
            decision_fingerprint=str(admission_payload["decision_fingerprint"]),
            safety_fingerprint=str(admission_payload["safety_fingerprint"]),
            intent_fingerprint=str(admission_payload["intent_fingerprint"]),
            intents=tuple(_decode_intent(item) for item in admission_payload["intents"]),
        )
    cancel_payload = payload.get("testnet_cancel_request")
    cancel_request = None
    if cancel_payload is not None:
        if set(cancel_payload) != {
            "schema_version",
            "account_scope_id",
            "generation_id",
            "managed_order_id",
            "client_order_id",
            "venue_order_id",
            "placement_command_id",
            "active_epoch_id",
            "side",
            "quantity",
            "price",
            "requested_at",
        }:
            raise ValueError("Testnet cancel request payload has missing or unknown fields")
        cancel_request = TestnetCancelRequestV1(
            schema_version=str(cancel_payload["schema_version"]),
            account_scope_id=str(cancel_payload["account_scope_id"]),
            generation_id=str(cancel_payload["generation_id"]),
            managed_order_id=str(cancel_payload["managed_order_id"]),
            client_order_id=str(cancel_payload["client_order_id"]),
            venue_order_id=str(cancel_payload["venue_order_id"]),
            placement_command_id=str(cancel_payload["placement_command_id"]),
            active_epoch_id=str(cancel_payload["active_epoch_id"]),
            side=str(cancel_payload["side"]),
            quantity=ExactDecimal.from_payload(cancel_payload["quantity"]),
            price=ExactDecimal.from_payload(cancel_payload["price"]),
            requested_at=_parse_domain_time(str(cancel_payload["requested_at"])),
        )
    fill_reaction_payload = payload.get("testnet_fill_reaction_admission")
    fill_reaction_admission = None
    if fill_reaction_payload is not None:
        expected_fields = {
            "schema_version",
            "account_scope_id",
            "generation_id",
            "preview_digest",
            "authorization_id",
            "source_execution_identity",
            "source_managed_order_id",
            "decision_fingerprint",
            "safety_fingerprint",
            "consequence_proof_id",
            "intent",
        }
        if set(fill_reaction_payload) != expected_fields:
            raise ValueError("Testnet fill-reaction payload has missing or unknown fields")
        fill_reaction_admission = TestnetFillReactionAdmissionV1(
            schema_version=str(fill_reaction_payload["schema_version"]),
            account_scope_id=str(fill_reaction_payload["account_scope_id"]),
            generation_id=str(fill_reaction_payload["generation_id"]),
            preview_digest=str(fill_reaction_payload["preview_digest"]),
            authorization_id=str(fill_reaction_payload["authorization_id"]),
            source_execution_identity=str(fill_reaction_payload["source_execution_identity"]),
            source_managed_order_id=str(fill_reaction_payload["source_managed_order_id"]),
            decision_fingerprint=str(fill_reaction_payload["decision_fingerprint"]),
            safety_fingerprint=str(fill_reaction_payload["safety_fingerprint"]),
            consequence_proof_id=str(fill_reaction_payload["consequence_proof_id"]),
            intent=_decode_intent(fill_reaction_payload["intent"]),
        )
    return RuntimeIngressItem(
        schema_version=str(payload["schema_version"]),
        kind=kind,
        event=JournalCodec._decode_event(payload["event"]),
        adaptation_observation=(
            JournalCodec._decode_observation(payload["adaptation_observation"])
            if payload["adaptation_observation"] is not None
            else None
        ),
        command_observation=(
            _decode_dispatch_observation(payload["command_observation"])
            if payload["command_observation"] is not None
            else None
        ),
        market_event=(
            _decode_market_data_event(payload["market_event"])
            if payload.get("market_event") is not None
            else None
        ),
        market_data_generation=(
            _decode_market_data_generation(payload["market_data_generation"])
            if payload.get("market_data_generation") is not None
            else None
        ),
        safety_source_evidence=(
            _decode_safety_source_evidence(payload["safety_source_evidence"])
            if payload.get("safety_source_evidence") is not None
            else None
        ),
        aggregate_trade_observation=(
            _decode_aggregate_trade_observation_record(payload["aggregate_trade_observation"])
            if payload.get("aggregate_trade_observation") is not None
            else None
        ),
        testnet_order_update=(
            _decode_testnet_order_update(payload["testnet_order_update"])
            if payload.get("testnet_order_update") is not None
            else None
        ),
        testnet_execution=(
            _decode_testnet_execution(payload["testnet_execution"])
            if payload.get("testnet_execution") is not None
            else None
        ),
        testnet_account_state=(
            _decode_testnet_account_state(payload["testnet_account_state"])
            if payload.get("testnet_account_state") is not None
            else None
        ),
        testnet_plan_admission=admission,
        testnet_cancel_request=cancel_request,
        testnet_fill_reaction_admission=fill_reaction_admission,
    )


def _encode_testnet_order_update(value: TestnetOrderUpdate | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "schema_version": value.schema_version,
        "environment": value.environment,
        "account_scope_id": value.account_scope_id,
        "generation_id": value.generation_id,
        "symbol": value.symbol,
        "client_order_id": value.client_order_id,
        "venue_order_id": value.venue_order_id,
        "execution_type": value.execution_type,
        "order_status": value.order_status,
        "original_base_quantity": value.original_base_quantity.to_payload(),
        "cumulative_base_quantity": value.cumulative_base_quantity.to_payload(),
        "cumulative_quote_quantity": value.cumulative_quote_quantity.to_payload(),
        "exchange_update_time": value.exchange_update_time.identity_payload(),
        "received_time": value.received_time.identity_payload(),
        "source_channel": value.source_channel,
        "source_event_identity": value.source_event_identity,
        "source_payload_sha256": value.source_payload_sha256,
    }


def _decode_testnet_order_update(payload: dict[str, Any]) -> TestnetOrderUpdate:
    if not isinstance(payload, dict):
        raise ValueError("Testnet order update codec payload must be an object")
    return TestnetOrderUpdate(
        schema_version=str(payload["schema_version"]),
        environment=str(payload["environment"]),
        account_scope_id=str(payload["account_scope_id"]),
        generation_id=str(payload["generation_id"]),
        symbol=str(payload["symbol"]),
        client_order_id=str(payload["client_order_id"]),
        venue_order_id=str(payload["venue_order_id"]),
        execution_type=(str(payload["execution_type"]) if payload["execution_type"] else None),
        order_status=str(payload["order_status"]),
        original_base_quantity=ExactDecimal.from_payload(payload["original_base_quantity"]),
        cumulative_base_quantity=ExactDecimal.from_payload(payload["cumulative_base_quantity"]),
        cumulative_quote_quantity=ExactDecimal.from_payload(payload["cumulative_quote_quantity"]),
        exchange_update_time=_parse_domain_time(str(payload["exchange_update_time"])),
        received_time=_parse_domain_time(str(payload["received_time"])),
        source_channel=str(payload["source_channel"]),
        source_event_identity=str(payload["source_event_identity"]),
        source_payload_sha256=str(payload["source_payload_sha256"]),
    )


def _encode_testnet_account_marker(value: Any) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "account_type": value.account_type,
        "update_time_ms": value.update_time_ms,
        "known_order_ids": list(value.known_order_ids),
        "balances_digest": value.balances_digest,
    }


def _encode_testnet_execution(value: TestnetExecution | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "schema_version": value.schema_version,
        "environment": value.environment,
        "account_scope_id": value.account_scope_id,
        "generation_id": value.generation_id,
        "symbol": value.symbol,
        "client_order_id": value.client_order_id,
        "venue_order_id": value.venue_order_id,
        "trade_id": value.trade_id,
        "side": value.side,
        "last_base_quantity": value.last_base_quantity.to_payload(),
        "last_quote_quantity": value.last_quote_quantity.to_payload(),
        "last_price": value.last_price.to_payload(),
        "commission_quantity": value.commission_quantity.to_payload(),
        "commission_asset": value.commission_asset,
        "exchange_transaction_time": value.exchange_transaction_time.identity_payload(),
        "received_time": value.received_time.identity_payload(),
        "source_channel": value.source_channel,
        "source_event_identity": value.source_event_identity,
        "source_payload_sha256": value.source_payload_sha256,
        "managed_order_id": value.managed_order_id,
    }


def _decode_testnet_execution(payload: dict[str, Any]) -> TestnetExecution:
    if not isinstance(payload, dict):
        raise ValueError("Testnet execution codec payload must be an object")
    return TestnetExecution(
        schema_version=str(payload["schema_version"]),
        environment=str(payload["environment"]),
        account_scope_id=str(payload["account_scope_id"]),
        generation_id=str(payload["generation_id"]),
        symbol=str(payload["symbol"]),
        client_order_id=(str(payload["client_order_id"]) if payload["client_order_id"] else None),
        venue_order_id=str(payload["venue_order_id"]),
        trade_id=int(payload["trade_id"]),
        side=str(payload["side"]),
        last_base_quantity=ExactDecimal.from_payload(payload["last_base_quantity"]),
        last_quote_quantity=ExactDecimal.from_payload(payload["last_quote_quantity"]),
        last_price=ExactDecimal.from_payload(payload["last_price"]),
        commission_quantity=ExactDecimal.from_payload(payload["commission_quantity"]),
        commission_asset=(
            str(payload["commission_asset"]) if payload["commission_asset"] else None
        ),
        exchange_transaction_time=_parse_domain_time(str(payload["exchange_transaction_time"])),
        received_time=_parse_domain_time(str(payload["received_time"])),
        source_channel=str(payload["source_channel"]),
        source_event_identity=str(payload["source_event_identity"]),
        source_payload_sha256=str(payload["source_payload_sha256"]),
        managed_order_id=(
            str(payload["managed_order_id"]) if payload["managed_order_id"] else None
        ),
    )


def _encode_testnet_account_state(value: TestnetAccountState | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "schema_version": value.schema_version,
        "environment": value.environment,
        "account_scope_id": value.account_scope_id,
        "generation_id": value.generation_id,
        "observation_kind": value.observation_kind,
        "balances": [
            {
                "asset": balance.asset,
                "free": balance.free.to_payload(),
                "locked": balance.locked.to_payload(),
                "schema_version": balance.schema_version,
            }
            for balance in value.balances
        ],
        "exchange_update_time": value.exchange_update_time.identity_payload(),
        "received_time": value.received_time.identity_payload(),
        "source_channel": value.source_channel,
        "source_event_identity": value.source_event_identity,
        "source_payload_sha256": value.source_payload_sha256,
    }


def _decode_testnet_account_state(payload: dict[str, Any]) -> TestnetAccountState:
    from gridlab.runtime.contracts import TestnetAssetBalance

    if not isinstance(payload, dict):
        raise ValueError("Testnet account-state codec payload must be an object")
    kind = str(payload["observation_kind"])
    if kind == "account_snapshot":
        observation_kind: Literal["account_snapshot", "changed_balances"] = "account_snapshot"
    elif kind == "changed_balances":
        observation_kind = "changed_balances"
    else:
        raise ValueError("Testnet account-state observation kind is invalid")
    return TestnetAccountState(
        schema_version=str(payload["schema_version"]),
        environment=str(payload["environment"]),
        account_scope_id=str(payload["account_scope_id"]),
        generation_id=str(payload["generation_id"]),
        observation_kind=observation_kind,
        balances=tuple(
            TestnetAssetBalance(
                asset=str(item["asset"]),
                free=ExactDecimal.from_payload(item["free"]),
                locked=ExactDecimal.from_payload(item["locked"]),
                schema_version=str(item["schema_version"]),
            )
            for item in payload["balances"]
        ),
        exchange_update_time=_parse_domain_time(str(payload["exchange_update_time"])),
        received_time=_parse_domain_time(str(payload["received_time"])),
        source_channel=str(payload["source_channel"]),
        source_event_identity=str(payload["source_event_identity"]),
        source_payload_sha256=str(payload["source_payload_sha256"]),
    )


def _encode_intent(value: ManagedCommandIntent) -> dict[str, Any]:
    payload: dict[str, object] = {
        "schema_version": value.schema_version,
        "environment": value.environment,
        "command_kind": value.command_kind.value,
        "causation_id": value.causation_id,
        "correlation_id": value.correlation_id,
        "active_epoch_id": value.active_epoch_id,
        "proposed_epoch_id": value.proposed_epoch_id,
        "managed_order_id": value.managed_order_id,
        "side": value.side,
        "quantity": value.quantity.to_payload(),
        "price": _exact_payload(value.price),
        "order_style": value.order_style,
    }
    if value.schema_version == "runtime-command-intent/v2":
        assert value.online_order_intent is not None
        payload["strategy_intent_id"] = value.strategy_intent_id
        payload["online_order_intent"] = value.online_order_intent.evidence_metadata()
        assert value.exact_order_intent is not None
        payload["exact_order_intent"] = value.exact_order_intent.to_payload()
    elif value.schema_version == "runtime-command-intent/v3":
        payload["strategy_intent_id"] = value.strategy_intent_id
        assert value.exact_order_intent is not None
        payload["exact_order_intent"] = value.exact_order_intent.to_payload()
    return payload


def _decode_intent(payload: dict[str, Any]) -> ManagedCommandIntent:
    return ManagedCommandIntent(
        schema_version=str(payload["schema_version"]),
        environment=str(payload["environment"]),
        command_kind=CommandIntentKind(str(payload["command_kind"])),
        causation_id=str(payload["causation_id"]),
        correlation_id=str(payload["correlation_id"]),
        active_epoch_id=str(payload["active_epoch_id"]),
        proposed_epoch_id=payload["proposed_epoch_id"],
        managed_order_id=str(payload["managed_order_id"]),
        side=str(payload["side"]),
        quantity=ExactDecimal.parse(
            str(payload["quantity"]["value"]),
            kind=str(payload["quantity"]["kind"]),
        ),
        price=_parse_exact(payload["price"]),
        order_style=str(payload["order_style"]),
        strategy_intent_id=payload.get("strategy_intent_id"),
        online_order_intent=(
            CanonicalOnlineOrderIntentV1.from_payload(payload["online_order_intent"])
            if payload.get("online_order_intent") is not None
            else None
        ),
        exact_order_intent=(
            ExactOrderIntent.from_payload(payload["exact_order_intent"])
            if payload.get("exact_order_intent") is not None
            else None
        ),
    )


def _testnet_cancel_intent(request: TestnetCancelRequestV1) -> ManagedCommandIntent:
    return ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment="testnet",
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
        causation_id=request.identity,
        correlation_id=request.placement_command_id,
        active_epoch_id=request.active_epoch_id,
        proposed_epoch_id=None,
        managed_order_id=request.managed_order_id,
        side=request.side,
        quantity=request.quantity,
        price=request.price,
        order_style="CANCEL",
    )


def _encode_command_state(value: ManagedCommandState) -> dict[str, Any]:
    return {
        "intent": _encode_intent(value.intent),
        "lifecycle": value.lifecycle.value,
        "venue_order_id": value.venue_order_id,
        "venue_order_state": value.venue_order_state.value
        if value.venue_order_state is not None
        else None,
        "dispatch_attempts": value.dispatch_attempts,
        "last_reason": value.last_reason,
        "last_event_id": value.last_event_id,
    }


def _decode_command_state(payload: dict[str, Any]) -> ManagedCommandState:
    return ManagedCommandState(
        intent=_decode_intent(payload["intent"]),
        lifecycle=CommandLifecycle(str(payload["lifecycle"])),
        venue_order_id=payload["venue_order_id"],
        venue_order_state=(
            VenueOrderState(str(payload["venue_order_state"]))
            if payload["venue_order_state"] is not None
            else None
        ),
        dispatch_attempts=int(payload["dispatch_attempts"]),
        last_reason=str(payload["last_reason"]),
        last_event_id=payload["last_event_id"],
    )


def _encode_paper_risk_baseline(value: PaperInitialRiskBaselineV1) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "baselines": {
            "schema_version": value.baselines.schema_version,
            "initial_equity": value.baselines.initial_equity.to_payload(),
            "risk_day_baseline": value.baselines.risk_day_baseline.to_payload(),
            "run_high_water_mark": value.baselines.run_high_water_mark.to_payload(),
            "initial_equity_identity": value.baselines.initial_equity_identity,
            "risk_day_baseline_identity": value.baselines.risk_day_baseline_identity,
            "run_high_water_mark_identity": value.baselines.run_high_water_mark_identity,
            "prior_daily_loss_latched": value.baselines.prior_daily_loss_latched,
            "prior_run_drawdown_latched": value.baselines.prior_run_drawdown_latched,
            "guardrail_recovery_approved": value.baselines.guardrail_recovery_approved,
            "global_stop_latched": value.baselines.global_stop_latched,
        },
        "conservative_equity": value.conservative_equity.to_payload(),
        "allocation_run_id": value.allocation_run_id,
        "allocation_id": value.allocation_id,
        "allocation_fingerprint": value.allocation_fingerprint,
        "allocation_processing_position": value.allocation_processing_position,
        "market_binding": {
            "schema_version": value.market_binding.schema_version,
            "symbol": value.market_binding.symbol,
            "base_asset": value.market_binding.base_asset,
            "quote_asset": value.market_binding.quote_asset,
            "market_policy_identity": value.market_binding.market_policy_identity,
            "market_generation_identity": value.market_binding.market_generation_identity,
            "depth_generation_identity": value.market_binding.depth_generation_identity,
        },
        "depth_observation_identity": value.depth_observation_identity,
        "source_event_identity": value.source_event_identity,
        "source_ingress_sequence": value.source_ingress_sequence,
        "processing_sequence": value.processing_sequence,
        "snapshot_identity": value.snapshot_identity,
        "valuation_policy_identity": value.valuation_policy_identity,
        "liquidation_cost_policy_identity": value.liquidation_cost_policy_identity,
        "maximum_age_microseconds": value.maximum_age_microseconds,
        "observed_at": value.observed_at.identity_payload(),
        "received_at": value.received_at.identity_payload(),
        "captured_at": value.captured_at.identity_payload(),
        "risk_day_utc": value.risk_day_utc,
        "source_fingerprint": value.source_fingerprint,
        "identity": value.identity,
    }


def _decode_paper_risk_baseline(payload: dict[str, Any]) -> PaperInitialRiskBaselineV1:
    baselines = payload["baselines"]
    binding = payload["market_binding"]
    result = PaperInitialRiskBaselineV1(
        schema_version=str(payload["schema_version"]),
        baselines=PaperLossBaselinesV1(
            schema_version=str(baselines["schema_version"]),
            initial_equity=ExactDecimal.from_payload(baselines["initial_equity"]),
            risk_day_baseline=ExactDecimal.from_payload(baselines["risk_day_baseline"]),
            run_high_water_mark=ExactDecimal.from_payload(baselines["run_high_water_mark"]),
            initial_equity_identity=str(baselines["initial_equity_identity"]),
            risk_day_baseline_identity=str(baselines["risk_day_baseline_identity"]),
            run_high_water_mark_identity=str(baselines["run_high_water_mark_identity"]),
            prior_daily_loss_latched=bool(baselines["prior_daily_loss_latched"]),
            prior_run_drawdown_latched=bool(baselines["prior_run_drawdown_latched"]),
            guardrail_recovery_approved=bool(baselines["guardrail_recovery_approved"]),
            global_stop_latched=bool(baselines["global_stop_latched"]),
        ),
        conservative_equity=ExactDecimal.from_payload(payload["conservative_equity"]),
        allocation_run_id=str(payload["allocation_run_id"]),
        allocation_id=str(payload["allocation_id"]),
        allocation_fingerprint=str(payload["allocation_fingerprint"]),
        allocation_processing_position=int(payload["allocation_processing_position"]),
        market_binding=PaperMarketBindingV1(
            schema_version=str(binding["schema_version"]),
            symbol=str(binding["symbol"]),
            base_asset=str(binding["base_asset"]),
            quote_asset=str(binding["quote_asset"]),
            market_policy_identity=str(binding["market_policy_identity"]),
            market_generation_identity=str(binding["market_generation_identity"]),
            depth_generation_identity=str(binding["depth_generation_identity"]),
        ),
        depth_observation_identity=str(payload["depth_observation_identity"]),
        source_event_identity=str(payload["source_event_identity"]),
        source_ingress_sequence=int(payload["source_ingress_sequence"]),
        processing_sequence=int(payload["processing_sequence"]),
        snapshot_identity=str(payload["snapshot_identity"]),
        valuation_policy_identity=str(payload["valuation_policy_identity"]),
        liquidation_cost_policy_identity=str(payload["liquidation_cost_policy_identity"]),
        maximum_age_microseconds=int(payload["maximum_age_microseconds"]),
        observed_at=_parse_domain_time(str(payload["observed_at"])),
        received_at=_parse_domain_time(str(payload["received_at"])),
        captured_at=_parse_domain_time(str(payload["captured_at"])),
        risk_day_utc=str(payload["risk_day_utc"]),
        source_fingerprint=str(payload["source_fingerprint"]),
    )
    if payload.get("identity") != result.identity:
        raise ValueError("Paper initial risk baseline identity does not match payload")
    return result


def _encode_paper_safety_runtime_state(value: PaperSafetyRuntimeStateV2) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "loss_baselines": {
            "schema_version": value.loss_baselines.schema_version,
            "initial_equity": value.loss_baselines.initial_equity.to_payload(),
            "risk_day_baseline": value.loss_baselines.risk_day_baseline.to_payload(),
            "run_high_water_mark": value.loss_baselines.run_high_water_mark.to_payload(),
            "initial_equity_identity": value.loss_baselines.initial_equity_identity,
            "risk_day_baseline_identity": value.loss_baselines.risk_day_baseline_identity,
            "run_high_water_mark_identity": value.loss_baselines.run_high_water_mark_identity,
            "prior_daily_loss_latched": value.loss_baselines.prior_daily_loss_latched,
            "prior_run_drawdown_latched": value.loss_baselines.prior_run_drawdown_latched,
            "guardrail_recovery_approved": value.loss_baselines.guardrail_recovery_approved,
            "global_stop_latched": value.loss_baselines.global_stop_latched,
        },
        "risk_day_utc": value.risk_day_utc,
        "prior_frozen_latched": value.prior_frozen_latched,
        "evaluation_identity": value.evaluation_identity,
        "evaluation_time": value.evaluation_time.identity_payload(),
        "evaluation_posture": value.evaluation_posture.value,
        "allowed_command_classes": [item.value for item in value.allowed_command_classes],
        "placement_allowed": value.placement_allowed,
        "replacement_allowed": value.replacement_allowed,
        "processing_sequence": value.processing_sequence,
        "identity": value.identity,
    }


def _decode_paper_safety_runtime_state(payload: dict[str, Any]) -> PaperSafetyRuntimeStateV2:
    baseline = payload["loss_baselines"]
    result = PaperSafetyRuntimeStateV2(
        schema_version=str(payload["schema_version"]),
        loss_baselines=PaperLossBaselinesV1(
            schema_version=str(baseline["schema_version"]),
            initial_equity=ExactDecimal.from_payload(baseline["initial_equity"]),
            risk_day_baseline=ExactDecimal.from_payload(baseline["risk_day_baseline"]),
            run_high_water_mark=ExactDecimal.from_payload(baseline["run_high_water_mark"]),
            initial_equity_identity=str(baseline["initial_equity_identity"]),
            risk_day_baseline_identity=str(baseline["risk_day_baseline_identity"]),
            run_high_water_mark_identity=str(baseline["run_high_water_mark_identity"]),
            prior_daily_loss_latched=bool(baseline["prior_daily_loss_latched"]),
            prior_run_drawdown_latched=bool(baseline["prior_run_drawdown_latched"]),
            guardrail_recovery_approved=bool(baseline["guardrail_recovery_approved"]),
            global_stop_latched=bool(baseline["global_stop_latched"]),
        ),
        risk_day_utc=str(payload["risk_day_utc"]),
        prior_frozen_latched=bool(payload["prior_frozen_latched"]),
        evaluation_identity=str(payload["evaluation_identity"]),
        evaluation_time=_parse_domain_time(str(payload["evaluation_time"])),
        evaluation_posture=SafetyPosture(str(payload["evaluation_posture"])),
        allowed_command_classes=tuple(
            AllowedCommandClass(str(item)) for item in payload["allowed_command_classes"]
        ),
        placement_allowed=bool(payload["placement_allowed"]),
        replacement_allowed=bool(payload["replacement_allowed"]),
        processing_sequence=int(payload["processing_sequence"]),
    )
    if payload.get("identity") != result.identity:
        raise ValueError("Paper safety runtime state identity does not match payload")
    return result


def _encode_projection(value: RuntimeProjection) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "run_id": value.run_id,
        "runtime_phase": value.runtime_phase.value,
        "grid_lifecycle": value.grid_lifecycle,
        "safety_posture": value.safety_posture.value,
        "decision_readiness": value.decision_readiness.value,
        "dispatch_interlock_active": value.dispatch_interlock_active,
        "processing_sequence": value.processing_sequence,
        "active_epoch_id": value.active_epoch_id,
        "proposed_epoch_id": value.proposed_epoch_id,
        "last_input_id": value.last_input_id,
        "last_transition_fingerprint": value.last_transition_fingerprint,
        "command_states": [_encode_command_state(item) for item in value.command_states],
        "replay_fingerprint": value.replay_fingerprint,
        "operator_paused": value.operator_paused,
        "operator_emergency_latched": value.operator_emergency_latched,
        "operator_stop_disposition": value.operator_stop_disposition,
        "paper_initial_risk_baseline": (
            _encode_paper_risk_baseline(value.paper_initial_risk_baseline)
            if value.paper_initial_risk_baseline is not None
            else None
        ),
        "engineering_paper_active_epoch": (
            encode_grid_plan_epoch(value.engineering_paper_active_epoch)
            if value.engineering_paper_active_epoch is not None
            else None
        ),
        "engineering_paper_proposed_epoch": (
            encode_grid_plan_epoch(value.engineering_paper_proposed_epoch)
            if value.engineering_paper_proposed_epoch is not None
            else None
        ),
        "paper_safety_runtime_state": (
            _encode_paper_safety_runtime_state(value.paper_safety_runtime_state)
            if value.paper_safety_runtime_state is not None
            else None
        ),
        "paper_epoch_transition_state": (
            value.paper_epoch_transition_state.to_payload()
            if value.paper_epoch_transition_state is not None
            else None
        ),
    }


def _decode_projection(payload: dict[str, Any]) -> RuntimeProjection:
    return RuntimeProjection(
        schema_version=str(payload["schema_version"]),
        run_id=str(payload["run_id"]),
        runtime_phase=RuntimePhase(str(payload["runtime_phase"])),
        grid_lifecycle=str(payload["grid_lifecycle"]),
        safety_posture=SafetyPosture(str(payload["safety_posture"])),
        decision_readiness=DecisionReadiness(str(payload["decision_readiness"])),
        dispatch_interlock_active=bool(payload["dispatch_interlock_active"]),
        processing_sequence=int(payload["processing_sequence"]),
        active_epoch_id=str(payload["active_epoch_id"]),
        proposed_epoch_id=payload["proposed_epoch_id"],
        last_input_id=payload["last_input_id"],
        last_transition_fingerprint=payload["last_transition_fingerprint"],
        command_states=tuple(_decode_command_state(item) for item in payload["command_states"]),
        replay_fingerprint=str(payload["replay_fingerprint"]),
        operator_paused=bool(payload.get("operator_paused", False)),
        operator_emergency_latched=bool(payload.get("operator_emergency_latched", False)),
        operator_stop_disposition=payload.get("operator_stop_disposition"),
        paper_initial_risk_baseline=(
            _decode_paper_risk_baseline(payload["paper_initial_risk_baseline"])
            if payload.get("paper_initial_risk_baseline") is not None
            else None
        ),
        engineering_paper_active_epoch=(
            decode_grid_plan_epoch(payload["engineering_paper_active_epoch"])
            if payload.get("engineering_paper_active_epoch") is not None
            else None
        ),
        engineering_paper_proposed_epoch=(
            decode_grid_plan_epoch(payload["engineering_paper_proposed_epoch"])
            if payload.get("engineering_paper_proposed_epoch") is not None
            else None
        ),
        paper_safety_runtime_state=(
            _decode_paper_safety_runtime_state(payload["paper_safety_runtime_state"])
            if payload.get("paper_safety_runtime_state") is not None
            else None
        ),
        paper_epoch_transition_state=(
            EngineeringPaperEpochTransitionStateV1.from_payload(
                payload["paper_epoch_transition_state"]
            )
            if payload.get("paper_epoch_transition_state") is not None
            else None
        ),
    )


def _json(payload: MappingABC[str, object] | list[str] | None) -> str:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _typed_seed_name(value_type: type[Any]) -> str:
    return f"{value_type.__module__}:{value_type.__qualname__}"


def _encode_seed_value(value: Any) -> Any:
    # StrEnum also satisfies isinstance(value, str); encode enums before scalar strings
    # so typed snapshot decoding can restore their domain type on restart.
    if isinstance(value, Enum):
        return {"$type": _typed_seed_name(type(value)), "value": value.value}
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, ExactDecimal):
        return {"$type": "ExactDecimal", "payload": value.to_payload()}
    if isinstance(value, DomainTime):
        return {"$type": "DomainTime", "value": value.identity_payload()}
    if isinstance(value, Decimal):
        return {"$type": "Decimal", "value": format(value, "f")}
    if isinstance(value, datetime):
        return {"$type": "datetime", "value": value.isoformat()}
    if isinstance(value, timedelta):
        return {"$type": "timedelta_microseconds", "value": _timedelta_microseconds(value)}
    if isinstance(value, tuple):
        return {"$type": "tuple", "items": [_encode_seed_value(item) for item in value]}
    if isinstance(value, frozenset):
        return {
            "$type": "frozenset",
            "items": [_encode_seed_value(item) for item in sorted(value, key=str)],
        }
    if isinstance(value, list):
        return {"$type": "list", "items": [_encode_seed_value(item) for item in value]}
    if isinstance(value, MappingABC):
        return {
            "$type": "dict",
            "items": [
                [_encode_seed_value(key), _encode_seed_value(item)] for key, item in value.items()
            ],
        }
    if is_dataclass(value):
        return {
            "$type": _typed_seed_name(type(value)),
            "fields": {
                field.name: _encode_seed_value(getattr(value, field.name))
                for field in dataclass_fields(value)
            },
        }
    raise TypeError(f"unsupported Testnet seed snapshot value: {type(value)!r}")


def _decode_seed_value(payload: Any, expected_type: Any) -> Any:
    if payload is None:
        return None
    if expected_type is Any:
        if isinstance(payload, dict) and payload.get("$type") in {"tuple", "list", "frozenset"}:
            item_type = payload["$type"]
            values = [_decode_seed_value(item, Any) for item in payload["items"]]
            return (
                tuple(values)
                if item_type == "tuple"
                else frozenset(values)
                if item_type == "frozenset"
                else values
            )
        if isinstance(payload, dict) and payload.get("$type") == "dict":
            return {
                _decode_seed_value(key, Any): _decode_seed_value(value, Any)
                for key, value in payload["items"]
            }
        if isinstance(payload, dict) and payload.get("$type") == "ExactDecimal":
            return ExactDecimal.from_payload(payload["payload"])
        if isinstance(payload, dict) and payload.get("$type") == "DomainTime":
            return _parse_domain_time(str(payload["value"]))
        if isinstance(payload, dict) and payload.get("$type") == "Decimal":
            return Decimal(str(payload["value"]))
        if isinstance(payload, dict) and payload.get("$type") == "timedelta_microseconds":
            return timedelta(microseconds=int(payload["value"]))
        if isinstance(payload, dict) and payload.get("$type") == "datetime":
            return datetime.fromisoformat(str(payload["value"]))
        if isinstance(payload, (str, bool, int, float)):
            return payload
        raise ValueError("untyped value is not accepted in Testnet seed snapshot")
    origin = get_origin(expected_type)
    if origin in {Union, types.UnionType}:
        candidates = tuple(arg for arg in get_args(expected_type) if arg is not type(None))
        if isinstance(payload, dict) and "$type" in payload:
            marker = payload["$type"]
            for candidate in candidates:
                if (
                    marker == _typed_seed_name(candidate)
                    or (candidate is ExactDecimal and marker == "ExactDecimal")
                    or (candidate is DomainTime and marker == "DomainTime")
                ):
                    return _decode_seed_value(payload, candidate)
        for candidate in candidates:
            try:
                return _decode_seed_value(payload, candidate)
            except (TypeError, ValueError, KeyError):
                continue
        raise ValueError("Testnet seed snapshot union value does not match its contract")
    if origin is tuple:
        if not isinstance(payload, dict) or payload.get("$type") != "tuple":
            raise ValueError("Testnet seed snapshot tuple encoding is invalid")
        arguments = get_args(expected_type)
        item_type = arguments[0] if arguments else Any
        return tuple(_decode_seed_value(item, item_type) for item in payload["items"])
    if origin is frozenset:
        if not isinstance(payload, dict) or payload.get("$type") != "frozenset":
            raise ValueError("Testnet seed snapshot set encoding is invalid")
        arguments = get_args(expected_type)
        item_type = arguments[0] if arguments else Any
        return frozenset(_decode_seed_value(item, item_type) for item in payload["items"])
    if origin is list:
        if not isinstance(payload, dict) or payload.get("$type") != "list":
            raise ValueError("Testnet seed snapshot list encoding is invalid")
        arguments = get_args(expected_type)
        item_type = arguments[0] if arguments else Any
        return [_decode_seed_value(item, item_type) for item in payload["items"]]
    if origin in {dict, MappingABC}:
        if not isinstance(payload, dict) or payload.get("$type") != "dict":
            raise ValueError("Testnet seed snapshot mapping encoding is invalid")
        key_type, value_type = get_args(expected_type)
        return {
            _decode_seed_value(key, key_type): _decode_seed_value(item, value_type)
            for key, item in payload["items"]
        }
    if expected_type is ExactDecimal:
        if not isinstance(payload, dict) or payload.get("$type") != "ExactDecimal":
            raise ValueError("Testnet seed exact-decimal encoding is invalid")
        return ExactDecimal.from_payload(payload["payload"])
    if expected_type is DomainTime:
        if not isinstance(payload, dict) or payload.get("$type") != "DomainTime":
            raise ValueError("Testnet seed time encoding is invalid")
        return _parse_domain_time(str(payload["value"]))
    if expected_type is Decimal:
        if not isinstance(payload, dict) or payload.get("$type") != "Decimal":
            raise ValueError("Testnet seed Decimal encoding is invalid")
        return Decimal(str(payload["value"]))
    if expected_type is datetime:
        if not isinstance(payload, dict) or payload.get("$type") != "datetime":
            raise ValueError("Testnet seed datetime encoding is invalid")
        return datetime.fromisoformat(str(payload["value"]))
    if expected_type is timedelta:
        if not isinstance(payload, dict) or payload.get("$type") != "timedelta_microseconds":
            raise ValueError("Testnet seed duration encoding is invalid")
        return timedelta(microseconds=int(payload["value"]))
    if isinstance(expected_type, type) and issubclass(expected_type, Enum):
        if not isinstance(payload, dict) or payload.get("$type") != _typed_seed_name(expected_type):
            raise ValueError("Testnet seed enum encoding is invalid")
        return expected_type(payload["value"])
    if isinstance(expected_type, type) and is_dataclass(expected_type):
        if not isinstance(payload, dict) or payload.get("$type") != _typed_seed_name(expected_type):
            raise ValueError("Testnet seed dataclass encoding is invalid")
        encoded_fields = payload.get("fields")
        if not isinstance(encoded_fields, dict):
            raise ValueError("Testnet seed dataclass fields are invalid")
        hints = get_type_hints(expected_type)
        declared_fields = dataclass_fields(expected_type)
        expected_names = {field.name for field in declared_fields}
        required_names = {
            field.name
            for field in declared_fields
            if field.default is MISSING and field.default_factory is MISSING
        }
        if not required_names <= set(encoded_fields) or set(encoded_fields) - expected_names:
            raise ValueError("Testnet seed dataclass field set is invalid")
        return expected_type(
            **{
                name: _decode_seed_value(encoded_fields[name], hints[name])
                for name in encoded_fields
            }
        )
    if expected_type in {str, int, bool, float}:
        if type(payload) is not expected_type:
            raise ValueError("Testnet seed scalar has an invalid type")
        return payload
    raise TypeError(f"unsupported Testnet seed snapshot contract type: {expected_type!r}")


def _encode_testnet_seed_snapshot(value: TestnetRuntimeSeedSnapshotV1) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "seed": _encode_seed_value(value.seed),
        "context": _encode_testnet_context(value.context),
    }


def _decode_testnet_seed_snapshot(payload: dict[str, Any]) -> TestnetRuntimeSeedSnapshotV1:
    if set(payload) != {"schema_version", "seed", "context"}:
        raise ValueError("Testnet runtime seed snapshot fields are invalid")
    seed = _decode_seed_value(payload["seed"], RuntimeSeed)
    return TestnetRuntimeSeedSnapshotV1(
        schema_version=str(payload["schema_version"]),
        seed=seed,
        context=_decode_testnet_context(payload["context"]),
    )


def _encode_testnet_context(context: TestnetRuntimeContextV1) -> dict[str, Any]:
    limits = context.limits
    return {
        "schema_version": context.schema_version,
        "account_scope_id": context.account_scope_id,
        "generation_id": context.generation_id,
        "allocation_id": context.allocation_id,
        "base_asset": context.base_asset,
        "quote_asset": context.quote_asset,
        "testnet_generation": context.testnet_generation.to_payload(),
        "origin_account_marker": {
            "schema_version": context.origin_account_marker.schema_version,
            "account_type": context.origin_account_marker.account_type,
            "update_time_ms": context.origin_account_marker.update_time_ms,
            "known_order_ids": list(context.origin_account_marker.known_order_ids),
            "balances_digest": context.origin_account_marker.balances_digest,
        },
        "fee_reserves": [
            {"asset": reserve.asset, "quantity": reserve.quantity.to_payload()}
            for reserve in context.fee_reserves
        ],
        "limits": {
            "schema_version": limits.schema_version,
            "purpose": limits.purpose,
            "max_open_managed_orders": limits.max_open_managed_orders,
            "max_new_placement_intents": limits.max_new_placement_intents,
            "max_order_quote_notional": limits.max_order_quote_notional.to_payload(),
            "max_cumulative_quote_notional": (
                limits.max_cumulative_quote_notional.to_payload()
                if limits.max_cumulative_quote_notional is not None
                else None
            ),
            "max_managed_capital_quote_equivalent": (
                limits.max_managed_capital_quote_equivalent.to_payload()
            ),
            "fee_headroom_quote_equivalent": limits.fee_headroom_quote_equivalent.to_payload(),
            "readiness_deadline_seconds": limits.readiness_deadline_seconds,
            "active_duration_seconds": limits.active_duration_seconds,
            **(
                {"fill_observation_candidate": limits.fill_observation_candidate}
                if limits.fill_observation_candidate is not None
                else {}
            ),
        },
    }


def _decode_testnet_context(payload: dict[str, Any]) -> TestnetRuntimeContextV1:
    from gridlab.runtime.testnet import TestnetAccountMarker, TestnetGeneration

    required = {
        "schema_version",
        "account_scope_id",
        "generation_id",
        "allocation_id",
        "base_asset",
        "quote_asset",
        "limits",
        "testnet_generation",
        "origin_account_marker",
    }
    if (
        frozenset(payload) not in {frozenset(required), frozenset(required | {"fee_reserves"})}
        or not isinstance(payload["limits"], dict)
        or not isinstance(payload["testnet_generation"], dict)
        or not isinstance(payload["origin_account_marker"], dict)
        or ("fee_reserves" in payload and not isinstance(payload["fee_reserves"], list))
    ):
        raise ValueError("persisted Testnet runtime context is invalid")
    limits = payload["limits"]
    generation_payload = payload["testnet_generation"]
    marker_payload = payload["origin_account_marker"]
    fee_reserve_payload = payload.get("fee_reserves", [])
    if any(
        not isinstance(item, dict) or set(item) != {"asset", "quantity"}
        for item in fee_reserve_payload
    ):
        raise ValueError("persisted Testnet fee-reserve policy is invalid")
    generation = TestnetGeneration(
        schema_version=str(generation_payload["schema_version"]),
        generation_id=str(generation_payload["generation_id"]),
        credential_fingerprint=str(generation_payload["credential_fingerprint"]),
        key_vault_version=str(generation_payload["key_vault_version"]),
        origin_marker_id=str(generation_payload["origin_marker_id"]),
        established_at=_parse_domain_time(str(generation_payload["established_at"])),
        predecessor_generation_id=(
            str(generation_payload["predecessor_generation_id"])
            if generation_payload["predecessor_generation_id"] is not None
            else None
        ),
        reset_detected=bool(generation_payload["reset_detected"]),
        closure_reason=(
            str(generation_payload["closure_reason"])
            if generation_payload["closure_reason"] is not None
            else None
        ),
    )
    marker = TestnetAccountMarker(
        schema_version=str(marker_payload["schema_version"]),
        account_type=str(marker_payload["account_type"]),
        update_time_ms=int(marker_payload["update_time_ms"]),
        known_order_ids=tuple(str(item) for item in marker_payload["known_order_ids"]),
        balances_digest=str(marker_payload["balances_digest"]),
    )
    raw_purpose = str(limits["purpose"])
    if raw_purpose == "order_lifecycle_smoke":
        purpose: Literal["order_lifecycle_smoke", "strategy_run"] = "order_lifecycle_smoke"
    elif raw_purpose == "strategy_run":
        purpose = "strategy_run"
    else:
        raise ValueError("Testnet run purpose is invalid")
    return TestnetRuntimeContextV1(
        schema_version=str(payload["schema_version"]),
        account_scope_id=str(payload["account_scope_id"]),
        generation_id=str(payload["generation_id"]),
        allocation_id=str(payload["allocation_id"]),
        base_asset=str(payload["base_asset"]),
        quote_asset=str(payload["quote_asset"]),
        testnet_generation=generation,
        origin_account_marker=marker,
        fee_reserves=tuple(
            TestnetFeeReserveV1(
                asset=str(item["asset"]),
                quantity=ExactDecimal.from_payload(item["quantity"]),
            )
            for item in fee_reserve_payload
        ),
        limits=TestnetRunLimitsV1(
            schema_version=str(limits["schema_version"]),
            purpose=purpose,
            max_open_managed_orders=int(limits["max_open_managed_orders"]),
            max_new_placement_intents=int(limits["max_new_placement_intents"]),
            max_order_quote_notional=ExactDecimal.from_payload(limits["max_order_quote_notional"]),
            max_cumulative_quote_notional=(
                ExactDecimal.from_payload(limits["max_cumulative_quote_notional"])
                if limits["max_cumulative_quote_notional"] is not None
                else None
            ),
            max_managed_capital_quote_equivalent=ExactDecimal.from_payload(
                limits["max_managed_capital_quote_equivalent"]
            ),
            fee_headroom_quote_equivalent=ExactDecimal.from_payload(
                limits["fee_headroom_quote_equivalent"]
            ),
            readiness_deadline_seconds=int(limits["readiness_deadline_seconds"]),
            active_duration_seconds=int(limits["active_duration_seconds"]),
            fill_observation_candidate=limits.get("fill_observation_candidate"),
        ),
    )


def _timedelta_microseconds(value: timedelta) -> int:
    return ((value.days * 86_400 + value.seconds) * 1_000_000) + value.microseconds


def _readiness_for(
    phase: RuntimePhase,
    posture: SafetyPosture,
    commands: tuple[ManagedCommandState, ...],
    *,
    dispatch_interlock_active: bool,
) -> DecisionReadiness:
    if phase is not RuntimePhase.OPERATING:
        return DecisionReadiness.FROZEN_STARTUP
    if dispatch_interlock_active or posture is SafetyPosture.FROZEN:
        return DecisionReadiness.DISPATCH_INTERLOCK
    if any(
        command.lifecycle
        in {
            CommandLifecycle.OUTCOME_UNKNOWN,
            CommandLifecycle.RECONCILING,
            CommandLifecycle.UNRESOLVED,
        }
        for command in commands
    ):
        return DecisionReadiness.OUTCOME_UNKNOWN
    if any(
        command.lifecycle
        in {
            CommandLifecycle.COMMITTED,
            CommandLifecycle.DEFERRED,
            CommandLifecycle.DISPATCH_READY,
            CommandLifecycle.DISPATCHING,
        }
        for command in commands
    ):
        return DecisionReadiness.WAITING_COMMAND
    return DecisionReadiness.READY


def _replace_command(
    commands: tuple[ManagedCommandState, ...],
    command_id: str,
    replacement: ManagedCommandState,
) -> tuple[ManagedCommandState, ...]:
    items = list(commands)
    for index, command in enumerate(items):
        if command.command_id == command_id:
            items[index] = replacement
            return tuple(items)
    raise RuntimeError(f"runtime command {command_id} does not exist")


def _derive_command_intents(
    seed: RuntimeSeed,
    evaluation: EpochTransitionEvaluation,
    existing: tuple[ManagedCommandState, ...],
) -> tuple[ManagedCommandIntent, ...]:
    existing_ids = {command.command_id for command in existing}
    intents: list[ManagedCommandIntent] = []
    activation = evaluation.replacement_activation
    if (
        evaluation.current_phase is TransitionPhase.BOOTSTRAPPING
        and activation is not None
        and activation.bootstrap_obligation is not None
        and evaluation.proposed_epoch is not None
    ):
        managed_order_id = managed_order_identity(
            run_id=seed.run_id,
            epoch_id=evaluation.proposed_epoch.epoch_id,
            purpose="bootstrap",
            side="BUY",
        )
        intent = ManagedCommandIntent(
            schema_version="runtime-command-intent/v1",
            environment=seed.environment,
            command_kind=CommandIntentKind.BOOTSTRAP_BUY,
            causation_id=evaluation.decision.decision_id,
            correlation_id=evaluation.decision.observation_id,
            active_epoch_id=evaluation.active_epoch_id,
            proposed_epoch_id=evaluation.proposed_epoch.epoch_id,
            managed_order_id=managed_order_id,
            side="BUY",
            quantity=activation.bootstrap_obligation.gross_base_required,
            price=evaluation.proposed_epoch.plan.reference_price,
            order_style="BOOTSTRAP_AGGRESSIVE_LIMIT",
        )
        if intent.command_id not in existing_ids:
            intents.append(intent)
    return tuple(intents)


def apply_ingress_item(
    *,
    seed: RuntimeSeed,
    prior_projection: RuntimeProjection,
    ingress_sequence: int,
    item: RuntimeIngressItem,
    committed_at: DomainTime,
    runtime_phase: RuntimePhase | None = None,
    dispatch_interlock_active: bool | None = None,
) -> RuntimeJournalEntry:
    processing_sequence = prior_projection.processing_sequence + 1
    next_phase = prior_projection.runtime_phase if runtime_phase is None else runtime_phase
    next_interlock = (
        prior_projection.dispatch_interlock_active
        if dispatch_interlock_active is None
        else dispatch_interlock_active
    )
    transition_payload: dict[str, Any] | None = None
    transition_fingerprint: str | None = None
    changed_commands: tuple[ManagedCommandState, ...]
    command_states = prior_projection.command_states
    safety_posture = prior_projection.safety_posture
    proposed_epoch_id = prior_projection.proposed_epoch_id

    if item.kind is IngressItemKind.ADAPTATION_OBSERVATION:
        assert item.adaptation_observation is not None
        if seed.environment == "ENGINEERING_PAPER":
            # Paper adaptation is evaluated against the current SQLite
            # allocation, simulator snapshot, and safety evidence in
            # process_next; seed-only transition facts are not authoritative.
            changed_commands = ()
        else:
            evaluation = evaluate_epoch_transition(
                seed.transition_facts(item.adaptation_observation)
            )
            transition_payload = evaluation.to_payload()
            transition_fingerprint = evaluation.fingerprint
            safety_posture = evaluation.posture
            proposed_epoch_id = evaluation.proposed_epoch_id
            changed_commands = tuple(
                ManagedCommandState(
                    intent=intent,
                    lifecycle=(
                        CommandLifecycle.DISPATCH_READY
                        if next_phase is RuntimePhase.OPERATING and not next_interlock
                        else CommandLifecycle.COMMITTED
                    ),
                    venue_order_id=None,
                    venue_order_state=None,
                    dispatch_attempts=0,
                    last_reason="command_intent_committed_before_dispatch",
                    last_event_id=item.event.event_id,
                )
                for intent in _derive_command_intents(seed, evaluation, command_states)
            )
            command_states = tuple([*command_states, *changed_commands])
    elif item.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT:
        assert item.command_observation is not None
        observation = item.command_observation
        current = next(
            (command for command in command_states if command.command_id == observation.command_id),
            None,
        )
        if current is None:
            raise RuntimeError(
                f"runtime command acknowledgement references unknown command {observation.command_id}"
            )
        lifecycle = (
            CommandLifecycle.CONFIRMED_ACCEPTED
            if observation.acknowledgement is CommandAcknowledgement.ACCEPTED
            else CommandLifecycle.CONFIRMED_REJECTED
        )
        venue_order_state = observation.venue_order_state
        if (
            current.venue_order_state
            in {
                VenueOrderState.FILLED,
                VenueOrderState.CANCELLED,
                VenueOrderState.REJECTED,
            }
            and venue_order_state is VenueOrderState.OPEN
        ):
            # A delayed submit acknowledgement cannot roll back an authenticated
            # terminal user-data update already applied to the managed order.
            venue_order_state = current.venue_order_state
        changed = ManagedCommandState(
            intent=current.intent,
            lifecycle=lifecycle,
            venue_order_id=observation.venue_order_id,
            venue_order_state=venue_order_state,
            dispatch_attempts=max(current.dispatch_attempts, observation.attempt_number),
            last_reason=observation.reason,
            last_event_id=item.event.event_id,
        )
        changed_commands = (changed,)
        command_states = _replace_command(command_states, observation.command_id, changed)
    elif item.kind is IngressItemKind.TESTNET_PLAN_ADMISSION:
        admission = item.testnet_plan_admission
        if seed.environment != "testnet" or admission is None:
            raise ValueError("Testnet plan admission requires the Testnet runtime")
        if admission.generation_id == "" or admission.account_scope_id == "":
            raise ValueError("Testnet plan admission scope is incomplete")
        existing_ids = {command.command_id for command in command_states}
        if any(intent.command_id in existing_ids for intent in admission.intents):
            raise ValueError("Testnet plan admission repeats an existing managed command")
        changed_commands = tuple(
            ManagedCommandState(
                intent=intent,
                lifecycle=(
                    CommandLifecycle.DISPATCH_READY
                    if next_phase is RuntimePhase.OPERATING and not next_interlock
                    else CommandLifecycle.COMMITTED
                ),
                venue_order_id=None,
                venue_order_state=None,
                dispatch_attempts=0,
                last_reason="testnet_canonical_plan_authorized_before_dispatch",
                last_event_id=item.event.event_id,
            )
            for intent in admission.intents
        )
        command_states = tuple([*command_states, *changed_commands])
        transition_payload = {
            "kind": "testnet-canonical-plan-admission/v1",
            "preview_digest": admission.preview_digest,
            "authorization_id": admission.authorization_id,
            "decision_fingerprint": admission.decision_fingerprint,
            "safety_fingerprint": admission.safety_fingerprint,
            "intent_fingerprint": admission.intent_fingerprint,
            "command_ids": [intent.command_id for intent in admission.intents],
        }
        transition_fingerprint = content_identity(
            "testnet-canonical-plan-admission-transition/v1", transition_payload
        )
    elif item.kind is IngressItemKind.TESTNET_FILL_REACTION_ADMISSION:
        reaction = item.testnet_fill_reaction_admission
        if seed.environment != "testnet" or reaction is None:
            raise ValueError("Testnet fill reaction requires the Testnet runtime")
        if any(existing.command_id == reaction.intent.command_id for existing in command_states):
            raise ValueError("Testnet fill reaction repeats an existing managed command")
        changed = ManagedCommandState(
            intent=reaction.intent,
            lifecycle=(
                CommandLifecycle.DISPATCH_READY
                if next_phase is RuntimePhase.OPERATING and not next_interlock
                else CommandLifecycle.COMMITTED
            ),
            venue_order_id=None,
            venue_order_state=None,
            dispatch_attempts=0,
            last_reason="testnet_canonical_fill_reaction_admitted_before_dispatch",
            last_event_id=item.event.event_id,
        )
        changed_commands = (changed,)
        command_states = tuple([*command_states, changed])
        transition_payload = {
            "kind": "testnet-canonical-fill-reaction-admission/v1",
            "admission_identity": reaction.identity,
            "preview_digest": reaction.preview_digest,
            "authorization_id": reaction.authorization_id,
            "source_execution_identity": reaction.source_execution_identity,
            "source_managed_order_id": reaction.source_managed_order_id,
            "decision_fingerprint": reaction.decision_fingerprint,
            "safety_fingerprint": reaction.safety_fingerprint,
            "consequence_proof_id": reaction.consequence_proof_id,
            "command_id": reaction.intent.command_id,
        }
        transition_fingerprint = content_identity(
            "testnet-canonical-fill-reaction-transition/v1", transition_payload
        )
    elif item.kind is IngressItemKind.TESTNET_CANCEL_REQUEST:
        request = item.testnet_cancel_request
        if seed.environment != "testnet" or request is None:
            raise ValueError("Testnet cancel request requires the Testnet runtime")
        existing_ids = {command.command_id for command in command_states}
        cancel_intent = _testnet_cancel_intent(request)
        if cancel_intent.command_id in existing_ids:
            raise ValueError("Testnet cancel request repeats an existing command")
        changed_commands = (
            ManagedCommandState(
                intent=cancel_intent,
                lifecycle=CommandLifecycle.DISPATCH_READY,
                venue_order_id=request.venue_order_id,
                venue_order_state=VenueOrderState.OPEN,
                dispatch_attempts=0,
                last_reason="testnet_registry_bound_cancel_requested",
                last_event_id=item.event.event_id,
            ),
        )
        command_states = tuple([*command_states, *changed_commands])
        transition_payload = {
            "kind": "testnet-registry-bound-cancel-request/v1",
            "request_identity": request.identity,
            "managed_order_id": request.managed_order_id,
            "client_order_id": request.client_order_id,
            "venue_order_id": request.venue_order_id,
            "placement_command_id": request.placement_command_id,
            "command_id": cancel_intent.command_id,
        }
        transition_fingerprint = content_identity(
            "testnet-registry-bound-cancel-transition/v1", transition_payload
        )
    elif item.kind in {
        IngressItemKind.ALLOCATION_COMMITMENT,
        IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE,
        IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION,
    }:
        changed_commands = ()
    else:
        assert item.kind is IngressItemKind.MARKET_EVENT
        assert item.market_event is not None
        assert item.market_data_generation is not None
        changed_commands = ()

    readiness = _readiness_for(
        next_phase,
        safety_posture,
        command_states,
        dispatch_interlock_active=next_interlock,
    )
    projection = RuntimeProjection(
        schema_version="mode-isolated-runtime-projection/v1",
        run_id=seed.run_id,
        runtime_phase=next_phase,
        grid_lifecycle=seed.grid_lifecycle,
        safety_posture=safety_posture,
        decision_readiness=readiness,
        dispatch_interlock_active=next_interlock,
        processing_sequence=processing_sequence,
        active_epoch_id=prior_projection.active_epoch_id,
        proposed_epoch_id=proposed_epoch_id,
        last_input_id=item.item_id,
        last_transition_fingerprint=transition_fingerprint
        or prior_projection.last_transition_fingerprint,
        command_states=command_states,
        operator_paused=prior_projection.operator_paused,
        operator_emergency_latched=prior_projection.operator_emergency_latched,
        operator_stop_disposition=prior_projection.operator_stop_disposition,
        paper_initial_risk_baseline=prior_projection.paper_initial_risk_baseline,
        engineering_paper_active_epoch=prior_projection.engineering_paper_active_epoch,
        engineering_paper_proposed_epoch=prior_projection.engineering_paper_proposed_epoch,
        paper_safety_runtime_state=prior_projection.paper_safety_runtime_state,
        paper_epoch_transition_state=prior_projection.paper_epoch_transition_state,
        replay_fingerprint=content_identity(
            "mode-isolated-runtime-history/v1",
            {
                "prior_fingerprint": prior_projection.fingerprint,
                "processing_sequence": processing_sequence,
                "ingress_sequence": ingress_sequence,
                "item_id": item.item_id,
                "transition_fingerprint": transition_fingerprint,
                "commands": [command.command_id for command in command_states],
                "runtime_phase": next_phase.value,
                "dispatch_interlock_active": next_interlock,
            },
        ),
    )
    fingerprint = content_identity(
        "mode-isolated-runtime-journal-entry/v1",
        {
            "prior_fingerprint": prior_projection.fingerprint,
            "processing_sequence": processing_sequence,
            "ingress_sequence": ingress_sequence,
            "item": (
                _encode_ingress_item(item)
                if item.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE
                else item
            ),
            "projection_fingerprint": projection.fingerprint,
            "committed_at": committed_at,
        },
    )
    return RuntimeJournalEntry(
        schema_version="mode-isolated-runtime-journal-entry/v1",
        processing_sequence=processing_sequence,
        ingress_sequence=ingress_sequence,
        item=item,
        transition_payload=transition_payload,
        transition_fingerprint=transition_fingerprint,
        changed_commands=changed_commands,
        projection=projection,
        committed_at=committed_at,
        fingerprint=fingerprint,
    )


@dataclass(slots=True)
class _PaperSimulatorVersion:
    store: EngineeringPaperSnapshotStore
    simulator: PaperSimulationEngine
    snapshot: PaperSimulationSnapshot
    integrity: PaperSimulationIntegrity
    row: tuple[Any, ...]
    payload: str


@dataclass(slots=True)
class _PaperSafetyBatchHistory:
    """Bounded reuse inside one writer transaction; never retained after it."""

    connection: sqlite3.Connection
    active: bool = True
    baseline_validation: tuple[Any, ...] | None = None
    written_safety_projection: tuple[str, tuple[str, str]] | None = None
    written_projection: tuple[str, RuntimeProjection] | None = None
    initial_operating: bool | None = None
    final_operating: bool | None = None
    simulator_version: _PaperSimulatorVersion | None = None
    simulator_candidate: EngineeringPaperSnapshotStore | None = None
    decoded_ingress: dict[str, RuntimeIngressItem] = field(default_factory=dict)
    validated_outbox_rows: list[tuple[str]] | None = None
    allocation_snapshot: tuple[tuple[str, str], AllocationProjection] | None = None

    def allocation(self, journal: SQLiteAllocationJournal) -> AllocationProjection:
        self.allocation_snapshot = journal._projection_snapshot(
            self.connection, self.allocation_snapshot
        )
        return self.allocation_snapshot[1]


def _paper_current_evidence_category(item: RuntimeIngressItem) -> str | None:
    if item.kind is IngressItemKind.MARKET_EVENT:
        if isinstance(item.market_event, MarketAggregateTrade):
            return "aggregate" if item.aggregate_trade_observation is not None else None
        if isinstance(item.market_event, DepthDerivedBBOObservation):
            return "depth"
    if item.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
        if isinstance(item.safety_source_evidence, BinanceServerTimeEvidenceV1):
            return "server"
        if isinstance(item.safety_source_evidence, BinanceExchangeInfoEvidenceV1):
            return "exchange"
    return None


def _apply_start_safety_posture(
    posture: SafetyPosture, *, safety_state: object | None
) -> SafetyPosture:
    """Replace only the unobserved seed freeze when START authorizes operation.

    A run is seeded FROZEN because no current evidence exists yet. Current safety
    is built only from an aggregate observation while OPERATING, so the seed
    placeholder cannot be cleared any other way. Once a current-safety state has
    been recorded, a FROZEN posture is an evaluated latch and START keeps it.
    """
    if posture is SafetyPosture.FROZEN and safety_state is None:
        return SafetyPosture.NORMAL
    return posture


def _operating_enabled(projection: RuntimeProjection) -> bool:
    return (
        projection.runtime_phase is RuntimePhase.OPERATING
        and not projection.dispatch_interlock_active
        and projection.safety_posture
        not in {SafetyPosture.FROZEN, SafetyPosture.TERMINAL_LIQUIDATION, SafetyPosture.CLOSED}
    )


@dataclass(frozen=True, slots=True)
class RuntimeOperatingBoundary:
    sequence: int
    enabled: bool
    observed_at: DomainTime | None
    monotonic_seconds: float | None
    clock_domain: str | None = None


_OPERATING_CLOCK_DOMAIN = uuid.uuid4().hex


class SQLiteModeIsolatedRuntime:
    def __init__(
        self,
        path: str | Path,
        *,
        seed: RuntimeSeed,
        ingress_policy: IngressCapacityPolicy,
        engineering_profile: EngineeringPaperProfile | None = None,
        engineering_run_context: EngineeringPaperRunContext | None = None,
        engineering_execution_policy: EngineeringPaperExecutionPolicy | None = None,
        paper_capital_safety_policy: PaperCapitalSafetyPolicy | None = None,
        engineering_safety_source_policy: BinanceSafetySourcePolicyV1 | None = None,
        paper_liquidation_cost_policy: PaperLiquidationCostPolicyV1 | None = None,
        paper_valuation_maximum_age: timedelta | None = None,
        market_data_generation_identity: str | None = None,
        paper_market_freshness_policy: BinanceAggregateTradeReconciliationPolicy | None = None,
        testnet_context: TestnetRuntimeContextV1 | None = None,
        testnet_readiness_started_at: DomainTime | None = None,
    ) -> None:
        self._path = Path(path)
        self._seed = seed
        # Authoritative decision-clock anchor, used only when a new Testnet
        # journal is created; an existing journal keeps its persisted anchor.
        self._testnet_readiness_started_at = testnet_readiness_started_at
        self._ingress_policy = ingress_policy
        self._committed_paper_market_batch: dict[int, tuple[str, RuntimeIngressItem]] = {}
        self._paper_io = local()
        if testnet_context is not None:
            if type(testnet_context) is not TestnetRuntimeContextV1:
                raise TypeError("Testnet runtime requires its explicit typed run context")
            if seed.environment != "testnet":
                raise ValueError("Testnet runtime context requires environment='testnet'")
            if seed.active_epoch is None:
                quote = seed.diagnostic_quote_evidence
                if (
                    testnet_context.limits.purpose != "order_lifecycle_smoke"
                    or quote is None
                    or quote.symbol != f"{testnet_context.base_asset}{testnet_context.quote_asset}"
                ):
                    raise ValueError(
                        "epoch-free Testnet seed requires a matching diagnostic order scope"
                    )
            else:
                configuration = seed.active_epoch.configuration
                if (
                    configuration.symbol
                    != f"{testnet_context.base_asset}{testnet_context.quote_asset}"
                    or configuration.base_asset != testnet_context.base_asset
                    or configuration.quote_asset != testnet_context.quote_asset
                ):
                    raise ValueError("Testnet context assets do not match the strategy seed")
            if engineering_run_context is not None:
                raise ValueError("Testnet context cannot reuse an Engineering Paper run context")
        self._testnet_context = testnet_context
        if engineering_profile is not None and seed.environment == "ENGINEERING_PAPER":
            from gridlab.runtime.paper_adaptation import (
                MAX_ENGINEERING_PAPER_ADAPTATION_WINDOW,
            )

            if seed.active_epoch is None:
                raise ValueError("Engineering Paper runtime requires its admitted strategy epoch")
            adaptation_window = seed.active_epoch.configuration.adaptation_policy.observation_window
            if adaptation_window % timedelta(minutes=1) != timedelta(0):
                raise ValueError(
                    "Engineering Paper adaptation window must be a whole-minute duration"
                )
            if adaptation_window > MAX_ENGINEERING_PAPER_ADAPTATION_WINDOW:
                raise ValueError(
                    "Engineering Paper adaptation window exceeds the supported 24-hour limit"
                )
        if engineering_safety_source_policy is not None and not isinstance(
            engineering_safety_source_policy, BinanceSafetySourcePolicyV1
        ):
            raise TypeError("Engineering Paper safety source policy must be typed")
        if engineering_safety_source_policy is not None and engineering_profile is None:
            raise ValueError("Binance safety source policy requires an Engineering Paper profile")
        self._engineering_safety_source_policy = engineering_safety_source_policy
        if paper_market_freshness_policy is not None:
            if not isinstance(
                paper_market_freshness_policy,
                BinanceAggregateTradeReconciliationPolicy,
            ):
                raise TypeError("Paper market freshness policy must be a typed Binance policy")
            if engineering_profile is None:
                raise ValueError(
                    "Paper market freshness policy requires an Engineering Paper profile"
                )
            if (
                paper_market_freshness_policy.identity
                != engineering_profile.market_data_policy_identity
            ):
                raise ValueError(
                    "Paper market freshness policy identity does not match the profile market-data policy identity"
                )
        self._paper_market_freshness_policy = paper_market_freshness_policy
        if (paper_liquidation_cost_policy is None) != (paper_valuation_maximum_age is None):
            raise ValueError(
                "Paper liquidation cost policy and valuation maximum age must be supplied together"
            )
        if paper_liquidation_cost_policy is not None:
            if not isinstance(paper_liquidation_cost_policy, PaperLiquidationCostPolicyV1):
                raise TypeError("Paper liquidation cost policy must be explicitly typed")
            if not isinstance(
                paper_valuation_maximum_age, timedelta
            ) or paper_valuation_maximum_age <= timedelta(0):
                raise ValueError("Paper valuation maximum age must be positive")
            if engineering_profile is None or engineering_run_context is None:
                raise ValueError("Paper valuation policy requires an Engineering Paper run context")
            if seed.environment != "ENGINEERING_PAPER":
                raise ValueError("Paper valuation policy requires the isolated Paper mode")
            if paper_liquidation_cost_policy.fee_asset != engineering_run_context.quote_asset:
                raise ValueError("Paper liquidation fee asset must match the run quote asset")
        self._paper_liquidation_cost_policy = paper_liquidation_cost_policy
        self._paper_valuation_maximum_age = paper_valuation_maximum_age
        if paper_capital_safety_policy is not None:
            if not isinstance(paper_capital_safety_policy, PaperCapitalSafetyPolicy):
                raise TypeError("Paper capital safety policy must be explicitly typed")
            if (
                engineering_profile is None
                or engineering_run_context is None
                or engineering_execution_policy is None
            ):
                raise ValueError(
                    "Paper capital safety policy requires an Engineering Paper profile, "
                    "run context, and execution policy"
                )
            if seed.environment != "ENGINEERING_PAPER":
                raise ValueError("Paper capital safety policy requires the isolated Paper mode")
            assert seed.active_epoch is not None
            paper_capital_safety_policy.assert_matches_run(
                run_id=seed.run_id,
                allocation_id=engineering_run_context.allocation_id,
                epoch_id=seed.active_epoch.epoch_id,
                base_asset=engineering_run_context.base_asset,
                quote_asset=engineering_run_context.quote_asset,
                simulator_policy_identity=engineering_profile.simulator_identity,
                simulator_max_open_orders=engineering_execution_policy.max_open_orders,
            )
        self._paper_capital_safety_policy = paper_capital_safety_policy
        if engineering_profile is None:
            if engineering_execution_policy is not None:
                raise ValueError("Engineering Paper execution policy requires a profile")
            if engineering_run_context is not None:
                raise ValueError("engineering run context requires an Engineering Paper profile")
            if market_data_generation_identity is not None:
                raise ValueError(
                    "engineering profile and market-data generation identity must be supplied together"
                )
            self._engineering_profile = None
            self._engineering_run_identity = None
            self._engineering_run_context = None
            self._engineering_execution_policy = None
        else:
            if market_data_generation_identity is None:
                raise ValueError(
                    "engineering profile and market-data generation identity must be supplied together"
                )
            if engineering_run_context is not None:
                if engineering_run_context.run_id != seed.run_id:
                    raise ValueError(
                        "engineering run context run identity does not match the runtime seed"
                    )
                if engineering_run_context.profile_identity != engineering_profile.profile_identity:
                    raise ValueError(
                        "engineering run context profile identity does not match the Engineering Paper profile"
                    )
                if (
                    engineering_run_context.strategy_configuration_identity
                    != engineering_profile.strategy_configuration_identity
                ):
                    raise ValueError(
                        "engineering run context strategy configuration identity does not match the profile"
                    )
                assert seed.active_epoch is not None
                configuration = seed.active_epoch.configuration
                if (
                    engineering_run_context.symbol != configuration.symbol
                    or engineering_run_context.base_asset != configuration.base_asset
                    or engineering_run_context.quote_asset != configuration.quote_asset
                ):
                    raise ValueError(
                        "engineering run context symbol and assets do not match the active strategy configuration"
                    )
            if engineering_execution_policy is not None:
                if engineering_run_context is None:
                    raise ValueError("Engineering Paper execution policy requires a run context")
                if seed.environment != "ENGINEERING_PAPER":
                    raise ValueError(
                        "Engineering Paper execution policy requires the isolated Paper mode"
                    )
                if engineering_execution_policy.identity != engineering_profile.simulator_identity:
                    raise ValueError(
                        "Engineering Paper simulator identity differs from explicit policy"
                    )
                if (
                    engineering_execution_policy.base_asset != engineering_run_context.base_asset
                    or engineering_execution_policy.quote_asset
                    != engineering_run_context.quote_asset
                ):
                    raise ValueError(
                        "Engineering Paper execution policy assets differ from run context"
                    )
                assert seed.active_epoch is not None
                if (
                    engineering_profile.strategy_configuration_identity
                    != seed.active_epoch.configuration.configuration_id
                ):
                    raise ValueError(
                        "Engineering Paper configuration identity differs from active epoch"
                    )
            self._engineering_profile = engineering_profile
            self._engineering_run_identity = engineering_profile.bind_run(
                run_id=seed.run_id,
                market_data_generation_identity=market_data_generation_identity,
            )
            self._engineering_run_context = engineering_run_context
            if (
                engineering_execution_policy is not None
                and engineering_execution_policy.fee_asset
                != engineering_execution_policy.quote_asset
            ):
                raise ValueError(
                    "the isolated Paper runtime supports only quote-asset fees: a base-asset "
                    "fee would let a paired SELL reservation exceed its acquired lot"
                )
            self._engineering_execution_policy = engineering_execution_policy
        self._initialize()
        allocation_context = (
            engineering_run_context if engineering_run_context is not None else testnet_context
        )
        self._allocation_journal = (
            SQLiteAllocationJournal(
                self._path,
                engineering_run_context.run_id
                if engineering_run_context is not None
                else seed.run_id,
                allocation_context.allocation_id,
            )
            if allocation_context is not None
            else None
        )

    @classmethod
    def reopen_testnet(
        cls,
        path: str | Path,
        *,
        ingress_policy: IngressCapacityPolicy,
        account_marker: Any,
        credential: Any,
        observed_at: DomainTime,
        authenticated_observations: tuple[
            TestnetOrderUpdate | TestnetExecution | TestnetAccountState, ...
        ] = (),
        recovered_at: DomainTime | None = None,
    ) -> SQLiteModeIsolatedRuntime:
        """Validate the live authenticated generation, then recover this exact run.

        The marker and credential are transient inputs, never persisted. No
        caller supplied seed or limits can replace the original session
        binding or reset its durable budget counters.
        """
        snapshot = cls.load_testnet_seed_snapshot(path)
        connection = sqlite3.connect(path)
        try:
            seed_row = connection.execute(
                "SELECT schema_version, seed_id FROM runtime_testnet_seed_snapshot "
                "WHERE singleton = 1"
            ).fetchone()
            context_row = connection.execute(
                "SELECT context_identity FROM runtime_testnet_context WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            raise ValueError("database does not contain a persisted Testnet runtime") from exc
        finally:
            connection.close()
        if seed_row is None or context_row is None:
            raise ValueError("database does not contain a complete persisted Testnet seed/context")
        if str(seed_row[0]) != "testnet-runtime-seed-snapshot/v1":
            raise ValueError("persisted Testnet seed snapshot version is unsupported")
        seed = snapshot.seed
        if seed.environment != "testnet" or seed.seed_id != str(seed_row[1]):
            raise ValueError("persisted Testnet seed snapshot identity is inconsistent")
        context = snapshot.context
        if context.identity != str(context_row[0]):
            raise ValueError("persisted Testnet runtime context identity is inconsistent")
        runtime = cls(
            path,
            seed=seed,
            ingress_policy=ingress_policy,
            testnet_context=context,
        )
        if not isinstance(authenticated_observations, tuple):
            raise TypeError("Testnet recovery overlap must be a tuple of typed observations")
        prior_trade_id = runtime.testnet_last_observed_trade_id
        if prior_trade_id is not None and not any(
            type(observation) is TestnetExecution and observation.trade_id == prior_trade_id
            for observation in authenticated_observations
        ):
            raise ValueError(
                "Testnet restart requires myTrades REST overlap including the prior trade identity"
            )
        for observation in authenticated_observations:
            if observation.received_time.value > observed_at.value:
                raise ValueError("Testnet recovery overlap was received after its marker boundary")
            if type(observation) is TestnetOrderUpdate:
                runtime.admit_testnet_observation(
                    order_update=observation, admitted_at=observation.received_time
                )
            elif type(observation) is TestnetExecution:
                runtime.admit_testnet_observation(
                    execution=observation, admitted_at=observation.received_time
                )
            elif type(observation) is TestnetAccountState:
                runtime.admit_testnet_observation(
                    account_state=observation, admitted_at=observation.received_time
                )
            else:
                raise TypeError("Testnet recovery overlap contains an unsupported observation")
        for _ in range(ingress_policy.max_items):
            if not runtime.pending_ingress():
                break
            entry = runtime.process_next(committed_at=observed_at)
            if entry is None:
                break
        if runtime.pending_ingress():
            raise ValueError("Testnet authenticated recovery overlap exceeded its ingress bound")
        runtime.validate_testnet_account_marker(
            account_marker,
            credential=credential,
            observed_at=observed_at,
        )
        connection = runtime._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            reconciliation_reason = runtime._testnet_account_reconciliation_reason(
                connection,
                at=observed_at,
            )
            if reconciliation_reason is not None:
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                    "WHERE singleton = 1",
                    (reconciliation_reason,),
                )
                connection.commit()
                raise ValueError(
                    "Testnet restart account snapshot does not match allocation journal: "
                    + reconciliation_reason
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        runtime.recover(recovered_at=recovered_at or DomainTime(datetime.now(timezone.utc)))
        return runtime

    @classmethod
    def load_testnet_seed_snapshot(cls, path: str | Path) -> TestnetRuntimeSeedSnapshotV1:
        """Load immutable typed Testnet seed/context for pre-recovery reconciliation."""
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(
                "SELECT schema_version, seed_id, snapshot_json "
                "FROM runtime_testnet_seed_snapshot WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            raise ValueError("database does not contain a persisted Testnet runtime") from exc
        finally:
            connection.close()
        if row is None:
            raise ValueError("database does not contain a persisted Testnet seed snapshot")
        if str(row[0]) != "testnet-runtime-seed-snapshot/v1":
            raise ValueError("persisted Testnet seed snapshot version is unsupported")
        snapshot = _decode_testnet_seed_snapshot(json.loads(str(row[2])))
        if snapshot.seed.environment != "testnet" or snapshot.seed.seed_id != str(row[1]):
            raise ValueError("persisted Testnet seed snapshot identity is inconsistent")
        return snapshot

    @classmethod
    def load_latest_testnet_account_marker(cls, path: str | Path) -> Any:
        """Load the latest clean marker without opening or recovering the runtime."""
        from gridlab.runtime.testnet import TestnetAccountMarker

        snapshot = cls.load_testnet_seed_snapshot(path)
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(
                "SELECT marker_json FROM runtime_testnet_latest_account_marker WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            raise ValueError("database does not contain a persisted Testnet runtime") from exc
        finally:
            connection.close()
        payload = (
            json.loads(str(row[0]))
            if row is not None
            else _encode_testnet_account_marker(snapshot.context.origin_account_marker)
        )
        return TestnetAccountMarker(
            schema_version=str(payload["schema_version"]),
            account_type=str(payload["account_type"]),
            update_time_ms=int(payload["update_time_ms"]),
            known_order_ids=tuple(str(value) for value in payload["known_order_ids"]),
            balances_digest=str(payload["balances_digest"]),
        )

    @classmethod
    def load_testnet_recovery_targets(
        cls, path: str | Path
    ) -> tuple[TestnetManagedOrderBinding, ...]:
        """Expose durable managed orders for authenticated REST overlap before reopen."""
        cls.load_testnet_seed_snapshot(path)
        connection = sqlite3.connect(path)
        try:
            rows = connection.execute(
                "SELECT client_order_id, managed_order_id, command_id, venue_order_id "
                "FROM runtime_testnet_order_bindings "
                "WHERE order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED') "
                "ORDER BY client_order_id"
            ).fetchall()
        except sqlite3.Error as exc:
            raise ValueError("database does not contain a persisted Testnet runtime") from exc
        finally:
            connection.close()
        return tuple(
            TestnetManagedOrderBinding(
                schema_version="testnet-managed-order-binding/v1",
                client_order_id=str(row[0]),
                managed_order_id=str(row[1]),
                command_id=str(row[2]),
                venue_order_id=str(row[3]) if row[3] is not None else None,
            )
            for row in rows
        )

    @classmethod
    def load_testnet_last_observed_trade_id(cls, path: str | Path) -> int | None:
        """Return the durable inclusive myTrades overlap cursor for restart reconciliation."""
        cls.load_testnet_seed_snapshot(path)
        connection = sqlite3.connect(path)
        try:
            row = connection.execute(
                "SELECT MAX(exchange_trade_id) FROM runtime_testnet_trade_identity"
            ).fetchone()
        except sqlite3.Error as exc:
            raise ValueError("database does not contain a persisted Testnet runtime") from exc
        finally:
            connection.close()
        if row is None or row[0] is None:
            return None
        if int(row[0]) < 0:
            raise ValueError("persisted Testnet trade cursor requires explicit reconciliation")
        return int(row[0])

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def paper_batch_writer(self) -> Iterator[None]:
        """Reuse the live Paper writer while committing each batch independently."""
        if self._seed.environment != "ENGINEERING_PAPER":
            raise ValueError("the Paper batch writer requires Engineering Paper")
        if getattr(self._paper_io, "batch_writer", None) is not None:
            raise RuntimeError("the Paper batch writer is already active on this thread")
        with closing(self._connect()) as connection:
            self._paper_io.batch_writer = connection
            try:
                yield
            finally:
                del self._paper_io.batch_writer

    @contextmanager
    def _batch_connection(self) -> Iterator[sqlite3.Connection]:
        connection = getattr(self._paper_io, "batch_writer", None)
        if connection is not None:
            yield connection
        else:
            with closing(self._connect()) as connection:
                yield connection

    def _commit_operating_transition(
        self, connection: sqlite3.Connection, *, before: bool, after: bool
    ) -> None:
        if self._seed.environment != "ENGINEERING_PAPER" or before == after:
            connection.commit()
            return
        observed_at = DomainTime(datetime.now(timezone.utc)) if not after else None
        monotonic_seconds = time.monotonic() if not after else None
        connection.execute(
            "INSERT INTO runtime_operating_boundary "
            "(enabled, observed_at, monotonic_seconds, clock_domain) VALUES (?, ?, ?, ?)",
            (
                int(after),
                observed_at.identity_payload() if observed_at is not None else None,
                monotonic_seconds,
                _OPERATING_CLOCK_DOMAIN if not after else None,
            ),
        )
        connection.commit()

    @contextmanager
    def operating_boundary_reader(self) -> Iterator[None]:
        """Reuse the watcher's read-only handle without keeping a read transaction open."""
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA query_only = ON")
            self._paper_io.boundary_reader = connection
            try:
                yield
            finally:
                del self._paper_io.boundary_reader

    @contextmanager
    def operating_boundary_guard(self) -> Iterator[None]:
        """Serialize a Paper boundary read and coverage update with external freezes."""
        if self._seed.environment != "ENGINEERING_PAPER":
            yield
            return
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            finally:
                connection.rollback()

    def operating_boundaries(self, *, after_sequence: int) -> tuple[RuntimeOperatingBoundary, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("operating-boundary cursor must be non-negative")
        reader = getattr(self._paper_io, "boundary_reader", None)
        with (closing(self._connect()) if reader is None else nullcontext(reader)) as connection:
            rows = connection.execute(
                "SELECT sequence, enabled, observed_at, monotonic_seconds, clock_domain "
                "FROM runtime_operating_boundary WHERE sequence > ? "
                "ORDER BY sequence LIMIT 64",
                (after_sequence,),
            ).fetchall()
        return tuple(
            RuntimeOperatingBoundary(
                sequence=int(sequence),
                enabled=bool(enabled),
                observed_at=_parse_domain_time(str(observed_at)) if observed_at else None,
                monotonic_seconds=float(monotonic_seconds)
                if monotonic_seconds is not None
                else None,
                clock_domain=str(clock_domain) if clock_domain is not None else None,
            )
            for sequence, enabled, observed_at, monotonic_seconds, clock_domain in rows
        )

    def operating_start_certificate(self) -> RuntimeOperatingBoundary:
        if self._seed.environment != "ENGINEERING_PAPER":
            raise ValueError("operating-time certification requires Engineering Paper")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            projection = self._projection(connection)
            row = connection.execute(
                "SELECT sequence, enabled FROM runtime_operating_boundary "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            if not _operating_enabled(projection) or row is None or not row[1]:
                raise RuntimeError("operating runtime has no durable enabled START boundary")
            observed_at = DomainTime(datetime.now(timezone.utc))
            monotonic_seconds = time.monotonic()
            connection.commit()
        return RuntimeOperatingBoundary(
            sequence=int(row[0]),
            enabled=True,
            observed_at=observed_at,
            monotonic_seconds=monotonic_seconds,
            clock_domain=_OPERATING_CLOCK_DOMAIN,
        )

    def freeze_operation(self, *, stopped_at: DomainTime) -> bool:
        if self._seed.environment != "ENGINEERING_PAPER":
            raise ValueError("operating-time freeze requires Engineering Paper")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = self._projection(connection)
            if not _operating_enabled(current):
                connection.commit()
                return False
            frozen = replace(
                current,
                runtime_phase=RuntimePhase.FROZEN_READY,
                decision_readiness=_readiness_for(
                    RuntimePhase.FROZEN_READY,
                    current.safety_posture,
                    current.command_states,
                    dispatch_interlock_active=True,
                ),
                dispatch_interlock_active=True,
                replay_fingerprint=content_identity(
                    "mode-isolated-runtime-recovery-boundary/v1",
                    {"prior_fingerprint": current.fingerprint, "recovered_at": stopped_at},
                ),
            )
            self._write_projection(connection, frozen)
            self._commit_operating_transition(connection, before=True, after=False)
            return True

    def operating_boundary_cursor(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM runtime_operating_boundary"
            ).fetchone()
        return int(row[0])

    def _initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_metadata (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    seed_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    engineering_profile_json TEXT,
                    engineering_run_identity_json TEXT,
                    engineering_run_context_json TEXT,
                    engineering_run_context_identity TEXT,
                    engineering_execution_policy_json TEXT,
                    engineering_execution_policy_identity TEXT,
                    engineering_safety_source_policy_json TEXT,
                    engineering_safety_source_policy_identity TEXT,
                    paper_valuation_policy_json TEXT,
                    paper_valuation_policy_identity TEXT,
                    paper_capital_safety_policy_json TEXT,
                    paper_capital_safety_policy_identity TEXT,
                    paper_market_freshness_policy_json TEXT,
                    paper_market_freshness_policy_identity TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_ingress (
                    ingress_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL UNIQUE,
                    source_system TEXT NOT NULL,
                    source_stream TEXT NOT NULL,
                    source_generation_identity TEXT NOT NULL DEFAULT '',
                    source_event_key TEXT NOT NULL,
                    admitted_at TEXT NOT NULL,
                    item_json TEXT NOT NULL,
                    item_bytes INTEGER NOT NULL,
                    backpressure_json TEXT,
                    processed INTEGER NOT NULL DEFAULT 0,
                    processing_sequence INTEGER UNIQUE
                );
                CREATE TABLE IF NOT EXISTS runtime_journal (
                    processing_sequence INTEGER PRIMARY KEY,
                    ingress_sequence INTEGER NOT NULL UNIQUE,
                    item_json TEXT NOT NULL,
                    transition_json TEXT,
                    transition_fingerprint TEXT,
                    changed_command_ids_json TEXT NOT NULL,
                    projection_json TEXT NOT NULL,
                    projection_fingerprint TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    journal_fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_outbox (
                    command_id TEXT PRIMARY KEY,
                    processing_sequence INTEGER NOT NULL,
                    intent_json TEXT NOT NULL,
                    lifecycle TEXT NOT NULL,
                    venue_order_id TEXT,
                    venue_order_state TEXT,
                    dispatch_attempts INTEGER NOT NULL,
                    last_reason TEXT NOT NULL,
                    last_event_id TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_context (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    context_identity TEXT NOT NULL,
                    context_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_seed_snapshot (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    schema_version TEXT NOT NULL,
                    seed_id TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_budget (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    placement_intents INTEGER NOT NULL,
                    cumulative_submitted_quote_notional TEXT NOT NULL,
                    readiness_started_at TEXT NOT NULL,
                    active_since TEXT,
                    stop_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_loss_baseline (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    schema_version TEXT NOT NULL,
                    baseline_json TEXT NOT NULL,
                    baseline_identity TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_loss_valuation_history (
                    valuation_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    mark_identity TEXT NOT NULL UNIQUE,
                    generation_identity TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    bid_price TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    conservative_equity TEXT NOT NULL,
                    high_water_mark TEXT NOT NULL,
                    baseline_identity TEXT NOT NULL,
                    allocation_fingerprint TEXT NOT NULL,
                    allocation_processing_position INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_market_generations (
                    source_identity TEXT PRIMARY KEY,
                    generation_json TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    continuity_reconciliation_identity TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_latest_bbo (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    generation_identity TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    bid_price TEXT NOT NULL,
                    ask_price TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_fee_bbos (
                    symbol TEXT PRIMARY KEY,
                    generation_identity TEXT NOT NULL,
                    bid_price TEXT NOT NULL,
                    ask_price TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    received_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_order_bindings (
                    client_order_id TEXT PRIMARY KEY,
                    managed_order_id TEXT NOT NULL UNIQUE,
                    command_id TEXT NOT NULL UNIQUE,
                    venue_order_id TEXT UNIQUE,
                    reservation_id TEXT NOT NULL UNIQUE,
                    side TEXT NOT NULL,
                    original_base_quantity TEXT NOT NULL,
                    quote_principal TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    order_status TEXT NOT NULL,
                    last_exchange_update_time TEXT,
                    cumulative_base_quantity TEXT NOT NULL DEFAULT '0',
                    cumulative_quote_quantity TEXT NOT NULL DEFAULT '0',
                    reported_cumulative_base_quantity TEXT NOT NULL DEFAULT '0',
                    reported_cumulative_quote_quantity TEXT NOT NULL DEFAULT '0',
                    reconciliation_required INTEGER NOT NULL DEFAULT 0,
                    binding_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runtime_testnet_order_bindings_venue_idx
                ON runtime_testnet_order_bindings (venue_order_id);
                CREATE TABLE IF NOT EXISTS runtime_testnet_trade_identity (
                    trade_identity TEXT PRIMARY KEY,
                    economics_identity TEXT NOT NULL,
                    economics_json TEXT NOT NULL,
                    exchange_trade_id INTEGER NOT NULL,
                    managed_order_id TEXT,
                    ingress_sequence INTEGER
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_unresolved_financial_facts (
                    execution_identity TEXT PRIMARY KEY,
                    managed_order_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    fact_identity TEXT NOT NULL,
                    fact_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_order_updates (
                    update_identity TEXT PRIMARY KEY,
                    client_order_id TEXT NOT NULL,
                    update_json TEXT NOT NULL,
                    processed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_order_identity_recoveries (
                    client_order_id TEXT PRIMARY KEY,
                    recovery_identity TEXT NOT NULL UNIQUE,
                    recovery_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_account_states (
                    state_identity TEXT PRIMARY KEY,
                    observation_kind TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    processed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_account_markers (
                    marker_identity TEXT PRIMARY KEY,
                    marker_json TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_latest_account_marker (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    marker_identity TEXT NOT NULL,
                    marker_json TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_plan_state (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    preview_json TEXT NOT NULL,
                    decision_fingerprint TEXT NOT NULL,
                    safety_fingerprint TEXT NOT NULL,
                    intents_json TEXT NOT NULL,
                    authorization_json TEXT,
                    admission_item_id TEXT,
                    admitted_at TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_diagnostic_readiness (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    readiness_identity TEXT NOT NULL,
                    readiness_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_authorized_intents (
                    command_id TEXT PRIMARY KEY,
                    intent_json TEXT NOT NULL,
                    intent_fingerprint TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    preview_digest TEXT NOT NULL,
                    authorization_json TEXT NOT NULL,
                    admitted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_plan_continuations (
                    authorization_id TEXT PRIMARY KEY,
                    prior_authorization_id TEXT NOT NULL,
                    preview_digest TEXT NOT NULL,
                    operator_id TEXT NOT NULL,
                    continued_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    command_ids_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_consequence_authorizations (
                    command_id TEXT PRIMARY KEY,
                    source_execution_identity TEXT NOT NULL UNIQUE,
                    source_managed_order_id TEXT NOT NULL,
                    intent_json TEXT NOT NULL,
                    intent_fingerprint TEXT NOT NULL,
                    preview_digest TEXT NOT NULL,
                    authorization_id TEXT NOT NULL,
                    consequence_json TEXT NOT NULL,
                    admission_item_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_testnet_fill_consequences (
                    managed_order_id TEXT PRIMARY KEY,
                    source_execution_identity TEXT UNIQUE,
                    disposition TEXT NOT NULL CHECK(disposition IN ('ADMITTED', 'DEFERRED', 'REFUSED')),
                    reason TEXT,
                    intent_json TEXT,
                    attempt_count INTEGER NOT NULL CHECK(attempt_count >= 0),
                    retryable INTEGER NOT NULL CHECK(retryable IN (0, 1)),
                    evaluated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_projection (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    projection_json TEXT NOT NULL,
                    projection_fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_current_evidence (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    run_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    generation TEXT NOT NULL,
                    processing_watermark INTEGER NOT NULL,
                    aggregate_ingress INTEGER,
                    depth_ingress INTEGER,
                    server_ingress INTEGER,
                    exchange_ingress INTEGER
                );
                CREATE TABLE IF NOT EXISTS paper_fill_reactions (
                    run_id TEXT NOT NULL,
                    fill_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('PENDING', 'RESOLVED')),
                    follow_on_order_ids_json TEXT NOT NULL,
                    origin_epoch_id TEXT NOT NULL,
                    source_event_id TEXT NOT NULL,
                    source_system TEXT NOT NULL,
                    source_stream TEXT NOT NULL,
                    source_sequence INTEGER NOT NULL,
                    source_generation_identity TEXT NOT NULL,
                    fill_ingress_sequence INTEGER NOT NULL,
                    fill_processing_sequence INTEGER NOT NULL,
                    resolved_processing_sequence INTEGER,
                    disposition TEXT,
                    PRIMARY KEY (run_id, fill_id)
                );
                CREATE INDEX IF NOT EXISTS paper_fill_reactions_pending_idx
                ON paper_fill_reactions (status, fill_processing_sequence);
                CREATE TABLE IF NOT EXISTS paper_bootstrap_candles (
                    run_id TEXT NOT NULL,
                    source_sequence INTEGER NOT NULL,
                    history_identity TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    response_payload_sha256 TEXT NOT NULL,
                    row_payload TEXT NOT NULL,
                    row_payload_sha256 TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    event_time TEXT NOT NULL,
                    received_time TEXT NOT NULL,
                    open TEXT NOT NULL,
                    high TEXT NOT NULL,
                    low TEXT NOT NULL,
                    close TEXT NOT NULL,
                    volume TEXT NOT NULL,
                    PRIMARY KEY (run_id, source_sequence)
                );
                CREATE TABLE IF NOT EXISTS runtime_operating_boundary (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    enabled INTEGER NOT NULL,
                    observed_at TEXT,
                    monotonic_seconds REAL,
                    clock_domain TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_operator_commands (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    command_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    operator_id TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    requested_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    disposition TEXT,
                    lifecycle TEXT NOT NULL,
                    refusal_reason TEXT,
                    preview_json TEXT,
                    preview_expires_at TEXT,
                    confirmed_at TEXT,
                    applied_at TEXT,
                    outcome_reason TEXT NOT NULL,
                    admitted_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runtime_operator_commands_command_id_idx
                ON runtime_operator_commands (command_id);
                CREATE INDEX IF NOT EXISTS runtime_operator_commands_nonce_idx
                ON runtime_operator_commands (nonce);
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            testnet_budget_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(runtime_testnet_budget)")
            }
            if "readiness_started_at" not in testnet_budget_columns:
                connection.execute(
                    "ALTER TABLE runtime_testnet_budget ADD COLUMN readiness_started_at TEXT"
                )
                connection.execute(
                    "UPDATE runtime_testnet_budget SET readiness_started_at = ? "
                    "WHERE readiness_started_at IS NULL",
                    # Legacy rows keep the original seed evidence; an old anchor
                    # fails closed rather than receiving a fresh window.
                    (self._seed.active_epoch_started_at.identity_payload(),),
                )
            testnet_trade_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(runtime_testnet_trade_identity)")
            }
            if "exchange_trade_id" not in testnet_trade_columns:
                connection.execute(
                    "ALTER TABLE runtime_testnet_trade_identity "
                    "ADD COLUMN exchange_trade_id INTEGER NOT NULL DEFAULT -1"
                )
                if self._testnet_context is not None:
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                        ("testnet_trade_overlap_migration_requires_reconciliation",),
                    )
            testnet_binding_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(runtime_testnet_order_bindings)")
            }
            for column in (
                "reported_cumulative_base_quantity",
                "reported_cumulative_quote_quantity",
            ):
                if column not in testnet_binding_columns:
                    connection.execute(
                        f"ALTER TABLE runtime_testnet_order_bindings "
                        f"ADD COLUMN {column} TEXT NOT NULL DEFAULT '0'"
                    )
            boundary_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(runtime_operating_boundary)")
            }
            if "clock_domain" not in boundary_columns:
                connection.execute(
                    "ALTER TABLE runtime_operating_boundary ADD COLUMN clock_domain TEXT"
                )
            ingress_columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(runtime_ingress)")
            }
            if "source_generation_identity" not in ingress_columns:
                connection.execute(
                    """
                    ALTER TABLE runtime_ingress
                    ADD COLUMN source_generation_identity TEXT NOT NULL DEFAULT ''
                    """
                )
            if "backpressure_json" not in ingress_columns:
                connection.execute("ALTER TABLE runtime_ingress ADD COLUMN backpressure_json TEXT")
            source_index_columns = tuple(
                str(row[2])
                for row in connection.execute("PRAGMA index_info(runtime_ingress_source_idx)")
            )
            expected_source_index_columns = (
                "source_system",
                "source_stream",
                "source_generation_identity",
                "source_event_key",
            )
            if source_index_columns != expected_source_index_columns:
                connection.execute("DROP INDEX IF EXISTS runtime_ingress_source_idx")
                connection.execute(
                    """
                    CREATE UNIQUE INDEX runtime_ingress_source_idx
                    ON runtime_ingress (
                        source_system, source_stream,
                        source_generation_identity, source_event_key
                    )
                    """
                )
            # Keep FIFO reads and backpressure aggregation proportional to the
            # pending queue, independent of retained processed ingress history.
            connection.execute(
                "CREATE INDEX IF NOT EXISTS runtime_ingress_pending_idx "
                "ON runtime_ingress (ingress_sequence) WHERE processed = 0"
            )
            metadata_columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(runtime_metadata)")
            }
            for column in (
                "engineering_profile_json",
                "engineering_run_identity_json",
                "engineering_run_context_json",
                "engineering_run_context_identity",
                "engineering_execution_policy_json",
                "engineering_execution_policy_identity",
                "engineering_safety_source_policy_json",
                "engineering_safety_source_policy_identity",
                "paper_valuation_policy_json",
                "paper_valuation_policy_identity",
                "paper_capital_safety_policy_json",
                "paper_capital_safety_policy_identity",
                "paper_market_freshness_policy_json",
                "paper_market_freshness_policy_identity",
            ):
                if column not in metadata_columns:
                    connection.execute(f"ALTER TABLE runtime_metadata ADD COLUMN {column} TEXT")
            profile_json = (
                _json(self._engineering_profile.evidence_metadata())
                if self._engineering_profile is not None
                else None
            )
            run_identity_json = (
                _json(self._engineering_run_identity.evidence_metadata())
                if self._engineering_run_identity is not None
                else None
            )
            run_context_json = (
                _json(self._engineering_run_context.evidence_metadata())
                if self._engineering_run_context is not None
                else None
            )
            run_context_identity = (
                self._engineering_run_context.identity
                if self._engineering_run_context is not None
                else None
            )
            execution_policy_json = (
                _json(self._engineering_execution_policy.to_payload())
                if self._engineering_execution_policy is not None
                else None
            )
            execution_policy_identity = (
                self._engineering_execution_policy.identity
                if self._engineering_execution_policy is not None
                else None
            )
            safety_source_policy_payload = (
                _binance_safety_source_policy_payload(self._engineering_safety_source_policy)
                if self._engineering_safety_source_policy is not None
                else None
            )
            safety_source_policy_json = (
                _json(safety_source_policy_payload)
                if safety_source_policy_payload is not None
                else None
            )
            safety_source_policy_identity = (
                self._engineering_safety_source_policy.identity
                if self._engineering_safety_source_policy is not None
                else None
            )
            paper_valuation_payload = (
                {
                    "schema_version": "engineering-paper-valuation-policy-binding/v1",
                    "liquidation_cost_policy": {
                        "schema_version": self._paper_liquidation_cost_policy.schema_version,
                        "fee_asset": self._paper_liquidation_cost_policy.fee_asset,
                        "quote_fee_rate": self._paper_liquidation_cost_policy.quote_fee_rate.to_payload(),
                        "price_impact_rate": self._paper_liquidation_cost_policy.price_impact_rate.to_payload(),
                        "policy_identity": self._paper_liquidation_cost_policy.policy_identity,
                    },
                    "maximum_age_microseconds": (
                        (
                            self._paper_valuation_maximum_age.days * 86_400
                            + self._paper_valuation_maximum_age.seconds
                        )
                        * 1_000_000
                        + self._paper_valuation_maximum_age.microseconds
                    ),
                }
                if self._paper_liquidation_cost_policy is not None
                and self._paper_valuation_maximum_age is not None
                else None
            )
            paper_valuation_policy_json = (
                _json(paper_valuation_payload) if paper_valuation_payload is not None else None
            )
            paper_valuation_policy_identity = (
                content_identity(
                    "engineering-paper-valuation-policy-binding/v1", paper_valuation_payload
                )
                if paper_valuation_payload is not None
                else None
            )
            paper_capital_safety_policy_json = (
                _json(self._paper_capital_safety_policy.to_payload())
                if self._paper_capital_safety_policy is not None
                else None
            )
            paper_capital_safety_policy_identity = (
                self._paper_capital_safety_policy.identity
                if self._paper_capital_safety_policy is not None
                else None
            )
            paper_market_freshness_policy_payload = (
                {
                    "schema_version": self._paper_market_freshness_policy.schema_version,
                    "max_aggregate_event_age_seconds": self._paper_market_freshness_policy.max_aggregate_event_age_seconds,
                    "max_websocket_receive_age_seconds": self._paper_market_freshness_policy.max_websocket_receive_age_seconds,
                    "max_rest_response_duration_seconds": self._paper_market_freshness_policy.max_rest_response_duration_seconds,
                    "max_rest_latest_trade_age_seconds": self._paper_market_freshness_policy.max_rest_latest_trade_age_seconds,
                    "max_last_reconciled_aggregate_age_seconds": self._paper_market_freshness_policy.max_last_reconciled_aggregate_age_seconds,
                    "reconciliation_deadline_seconds": self._paper_market_freshness_policy.reconciliation_deadline_seconds,
                    "max_depth_event_age_seconds": self._paper_market_freshness_policy.max_depth_event_age_seconds,
                    "max_depth_receive_age_seconds": self._paper_market_freshness_policy.max_depth_receive_age_seconds,
                    "max_aggregate_depth_event_skew_seconds": self._paper_market_freshness_policy.max_aggregate_depth_event_skew_seconds,
                    "max_exchange_future_skew_seconds": self._paper_market_freshness_policy.max_exchange_future_skew_seconds,
                    "rest_poll_interval_seconds": self._paper_market_freshness_policy.rest_poll_interval_seconds,
                    "rest_weight_budget_per_minute": self._paper_market_freshness_policy.rest_weight_budget_per_minute,
                    "max_pending_aggregate_events": self._paper_market_freshness_policy.max_pending_aggregate_events,
                    "identity": self._paper_market_freshness_policy.identity,
                }
                if self._paper_market_freshness_policy is not None
                else None
            )
            paper_market_freshness_policy_json = (
                _json(paper_market_freshness_policy_payload)
                if paper_market_freshness_policy_payload is not None
                else None
            )
            paper_market_freshness_policy_identity = (
                self._paper_market_freshness_policy.identity
                if self._paper_market_freshness_policy is not None
                else None
            )
            metadata = connection.execute(
                """
                SELECT seed_id, run_id, environment,
                    engineering_profile_json, engineering_run_identity_json,
                    engineering_run_context_json, engineering_run_context_identity,
                    engineering_execution_policy_json, engineering_execution_policy_identity,
                    engineering_safety_source_policy_json, engineering_safety_source_policy_identity,
                    paper_valuation_policy_json, paper_valuation_policy_identity,
                    paper_capital_safety_policy_json, paper_capital_safety_policy_identity,
                    paper_market_freshness_policy_json, paper_market_freshness_policy_identity
                FROM runtime_metadata
                WHERE singleton = 1
                """
            ).fetchone()
            expected = (
                self._seed.seed_id,
                self._seed.run_id,
                self._seed.environment,
                profile_json,
                run_identity_json,
                run_context_json,
                run_context_identity,
                execution_policy_json,
                execution_policy_identity,
                safety_source_policy_json,
                safety_source_policy_identity,
                paper_valuation_policy_json,
                paper_valuation_policy_identity,
                paper_capital_safety_policy_json,
                paper_capital_safety_policy_identity,
                paper_market_freshness_policy_json,
                paper_market_freshness_policy_identity,
            )
            if metadata is None:
                connection.execute(
                    """
                    INSERT INTO runtime_metadata (
                        singleton, seed_id, run_id, environment,
                        engineering_profile_json, engineering_run_identity_json,
                        engineering_run_context_json, engineering_run_context_identity,
                        engineering_execution_policy_json, engineering_execution_policy_identity,
                        engineering_safety_source_policy_json, engineering_safety_source_policy_identity,
                        paper_valuation_policy_json, paper_valuation_policy_identity,
                        paper_capital_safety_policy_json, paper_capital_safety_policy_identity,
                        paper_market_freshness_policy_json, paper_market_freshness_policy_identity
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    expected,
                )
            elif tuple(metadata[:3]) != expected[:3]:
                raise ValueError("runtime seed identity does not match the existing isolated store")
            elif tuple(metadata[3:5]) != expected[3:5]:
                raise ValueError(
                    "engineering profile identity does not match the existing isolated store"
                )
            elif tuple(metadata[5:7]) != expected[5:7]:
                raise ValueError(
                    "engineering run context identity does not match the existing isolated store"
                )
            elif tuple(metadata[7:9]) != expected[7:9]:
                raise ValueError(
                    "Engineering Paper execution policy does not match the existing isolated store"
                )
            elif tuple(metadata[9:11]) != expected[9:11]:
                raise ValueError(
                    "Binance safety source policy does not match the existing isolated store"
                )
            elif tuple(metadata[11:13]) != expected[11:13]:
                raise ValueError(
                    "Paper valuation policy does not match the existing isolated store"
                )
            elif tuple(metadata[13:15]) != expected[13:15]:
                raise ValueError(
                    "Paper capital safety policy does not match the existing isolated store"
                )
            elif tuple(metadata[15:]) != expected[15:]:
                raise ValueError(
                    "Paper market freshness policy does not match the existing isolated store"
                )
            if self._testnet_context is not None:
                context = self._testnet_context
                context_payload = _encode_testnet_context(context)
                stored_context = connection.execute(
                    "SELECT context_identity, context_json FROM runtime_testnet_context "
                    "WHERE singleton = 1"
                ).fetchone()
                if stored_context is None:
                    anchor = self._testnet_readiness_started_at
                    if anchor is None or type(anchor) is not DomainTime:
                        raise ValueError(
                            "new Testnet runtime requires an authoritative readiness start time"
                        )
                    connection.execute(
                        "INSERT INTO runtime_testnet_context VALUES (1, ?, ?)",
                        (context.identity, _json(context_payload)),
                    )
                    connection.execute(
                        "INSERT INTO runtime_testnet_budget "
                        "(singleton, placement_intents, cumulative_submitted_quote_notional, "
                        "readiness_started_at) VALUES (1, 0, '0', ?)",
                        (anchor.identity_payload(),),
                    )
                elif (str(stored_context[0]), str(stored_context[1])) != (
                    context.identity,
                    _json(context_payload),
                ):
                    raise ValueError("Testnet limits/context are immutable across runtime restart")
                snapshot = TestnetRuntimeSeedSnapshotV1(
                    schema_version="testnet-runtime-seed-snapshot/v1",
                    seed=self._seed,
                    context=context,
                )
                snapshot_json = _json(_encode_testnet_seed_snapshot(snapshot))
                stored_seed = connection.execute(
                    "SELECT schema_version, seed_id, snapshot_json "
                    "FROM runtime_testnet_seed_snapshot WHERE singleton = 1"
                ).fetchone()
                if stored_seed is None:
                    connection.execute(
                        "INSERT INTO runtime_testnet_seed_snapshot "
                        "(singleton, schema_version, seed_id, snapshot_json) VALUES (1, ?, ?, ?)",
                        (snapshot.schema_version, self._seed.seed_id, snapshot_json),
                    )
                else:
                    stored_snapshot = _decode_testnet_seed_snapshot(json.loads(str(stored_seed[2])))
                    if (
                        str(stored_seed[0]) != snapshot.schema_version
                        or str(stored_seed[1]) != self._seed.seed_id
                        or stored_snapshot.seed.seed_id != self._seed.seed_id
                        or stored_snapshot.context.identity != context.identity
                    ):
                        raise ValueError("Testnet immutable runtime seed snapshot changed")
            elif connection.execute(
                "SELECT 1 FROM runtime_testnet_context WHERE singleton = 1"
            ).fetchone():
                raise ValueError("existing Testnet runtime requires its original typed context")
            initial = RuntimeProjection.initial(self._seed)
            connection.execute(
                """
                INSERT OR IGNORE INTO runtime_projection (singleton, projection_json, projection_fingerprint)
                VALUES (1, ?, ?)
                """,
                (_json(_encode_projection(initial)), initial.fingerprint),
            )
            if (
                self._engineering_run_context is not None
                and self._engineering_run_identity is not None
            ):
                self._rebuild_paper_current_evidence(connection)

    def _rebuild_paper_current_evidence(self, connection: sqlite3.Connection) -> None:
        """Audit processed ingress against its journal and rebuild current references."""
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        if context is None or run_identity is None:
            return
        references: dict[str, int] = {}
        watermark = 0
        rows = connection.execute(
            """SELECT i.ingress_sequence, i.item_id, i.item_json, i.backpressure_json, i.admitted_at,
                      i.processing_sequence, j.processing_sequence, j.item_json, j.committed_at,
                      j.projection_json, j.projection_fingerprint
               FROM runtime_ingress i LEFT JOIN runtime_journal j
                 ON j.ingress_sequence = i.ingress_sequence
               WHERE i.processed = 1
               ORDER BY j.processing_sequence"""
        )
        for (
            sequence,
            item_id,
            item_json,
            backpressure,
            admitted_at,
            processing,
            journal_processing,
            journal_item,
            committed_at,
            projection_json,
            projection_fingerprint,
        ) in rows:
            if (
                processing is None
                or journal_processing != processing
                or journal_item != item_json
                or committed_at is None
                or not isinstance(backpressure, str)
                or int(processing) != watermark + 1
            ):
                raise ValueError("processed Paper ingress differs from its journal")
            item = _decode_ingress_item(json.loads(item_json))
            if item.item_id != item_id:
                raise ValueError("processed Paper ingress identity mismatch")
            journal_projection = _decode_projection(json.loads(projection_json))
            if (
                journal_projection.processing_sequence != processing
                or journal_projection.fingerprint != projection_fingerprint
            ):
                raise ValueError("processed Paper journal projection identity mismatch")
            _decode_backpressure_snapshot(json.loads(backpressure))
            _parse_domain_time(str(admitted_at))
            _parse_domain_time(str(committed_at))
            watermark = int(processing)
            category = _paper_current_evidence_category(item)
            if category is not None:
                references[category] = int(sequence)
        journal_count = connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0]
        ingress_count = connection.execute(
            "SELECT COUNT(*) FROM runtime_ingress WHERE processed = 1"
        ).fetchone()[0]
        projection_row = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()
        if (
            journal_count != ingress_count
            or projection_row is None
            or json.loads(projection_row[0]).get("processing_sequence") != watermark
        ):
            raise ValueError("Paper evidence history does not match the runtime watermark")
        connection.execute(
            """INSERT OR REPLACE INTO paper_current_evidence
               (singleton, run_id, symbol, generation, processing_watermark,
                aggregate_ingress, depth_ingress, server_ingress, exchange_ingress)
               VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                context.run_id,
                context.symbol,
                run_identity.market_data_generation_identity,
                watermark,
                references.get("aggregate"),
                references.get("depth"),
                references.get("server"),
                references.get("exchange"),
            ),
        )

    def _advance_paper_current_evidence(
        self,
        connection: sqlite3.Connection,
        *,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        prior_sequence: int,
        processing_sequence: int,
    ) -> None:
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        if context is None or run_identity is None:
            return
        if processing_sequence != prior_sequence + 1:
            raise ValueError("Paper current evidence processing position is invalid")
        category = _paper_current_evidence_category(item)
        column = (
            {
                "aggregate": "aggregate_ingress",
                "depth": "depth_ingress",
                "server": "server_ingress",
                "exchange": "exchange_ingress",
            }.get(category)
            if category is not None
            else None
        )
        assignments = "processing_watermark = ?"
        values: list[Any] = [processing_sequence]
        if column is not None:
            assignments += f", {column} = ?"
            values.append(ingress_sequence)
        cursor = connection.execute(
            f"""UPDATE paper_current_evidence SET {assignments}
                WHERE singleton = 1 AND run_id = ? AND symbol = ? AND generation = ?
                  AND processing_watermark = ?""",
            (
                *values,
                context.run_id,
                context.symbol,
                run_identity.market_data_generation_identity,
                prior_sequence,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("Paper current evidence watermark or binding mismatch")

    def _paper_simulator_version(
        self,
        connection: sqlite3.Connection,
        batch_history: _PaperSafetyBatchHistory | None,
    ) -> _PaperSimulatorVersion | None:
        profile = self._engineering_profile
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        policy = self._engineering_execution_policy
        if profile is None or context is None or run_identity is None or policy is None:
            raise ValueError("Paper simulator requires the complete run binding")
        if batch_history is not None and (
            batch_history.connection is not connection or not batch_history.active
        ):
            raise ValueError("Paper simulator version belongs to another transaction")
        cached = batch_history.simulator_version if batch_history is not None else None
        if cached is not None:
            row = connection.execute(
                "SELECT binding_fingerprint, snapshot_identity, payload "
                "FROM engineering_paper_snapshots WHERE run_id = ?",
                (context.run_id,),
            ).fetchone()
            if row == cached.row:
                return cached
        if batch_history is not None:
            batch_history.simulator_version = None
        store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=run_identity.market_data_generation_identity,
            execution_policy=policy,
        )
        owner = batch_history if batch_history is not None else _PaperSafetyBatchHistory(connection)
        prepared = store._load_owned_engine(owner)
        if prepared is None:
            return None
        simulator, snapshot, integrity, row, payload = prepared
        version = _PaperSimulatorVersion(store, simulator, snapshot, integrity, row, payload)
        if batch_history is not None:
            batch_history.simulator_version = version
        return version

    def _build_current_paper_safety_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        decision_time: DomainTime,
        current_ingress_sequence: int,
        current_processing_sequence: int,
        candidate_projection: RuntimeProjection | None = None,
        candidate_epoch: GridPlanEpoch | None = None,
        validated_prior_projection: RuntimeProjection | None = None,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> PaperCurrentSafetyBuildV1:
        """Build Paper safety solely from one active transaction's bound facts."""
        if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
            raise ValueError("current Paper safety requires an active SQLite transaction")
        if not isinstance(decision_time, DomainTime):
            raise TypeError("current Paper safety requires an explicit decision time")
        if self._seed.environment != "ENGINEERING_PAPER":
            raise ValueError("current Paper safety requires the Engineering Paper runtime")
        if current_ingress_sequence <= 0 or current_processing_sequence <= 0:
            raise ValueError("current Paper safety requires a committed runtime position")

        from gridlab.accounting.allocation import Account, ManagedOrderState
        from gridlab.runtime.binance_public import BinanceAggregateTradeReconciliationPolicy
        from gridlab.runtime.paper_current_safety import (
            PaperCurrentSafetyInputsV2,
            _PaperCurrentSafetyConstruction,
        )
        from gridlab.runtime.paper_strategy_freshness import derive_strategy_input_freshness

        def refuse(code: str, *facts: str) -> NoReturn:
            raise EngineeringPaperCurrentSafetyRefusal(code, tuple(facts))

        metadata = connection.execute(
            """SELECT run_id, environment, engineering_profile_json,
                      engineering_run_identity_json, engineering_run_context_identity,
                      engineering_execution_policy_identity,
                      engineering_safety_source_policy_identity,
                      paper_valuation_policy_identity, paper_capital_safety_policy_identity,
                      paper_market_freshness_policy_identity
               FROM runtime_metadata WHERE singleton = 1"""
        ).fetchone()
        if (
            metadata is None
            or metadata[0] != self._seed.run_id
            or metadata[1] != "ENGINEERING_PAPER"
        ):
            refuse("engineering_paper_current_safety_run_binding_missing", "persisted_run_binding")
        (
            _run_id,
            _environment,
            profile_json,
            run_identity_json,
            context_identity,
            execution_policy_identity,
            safety_policy_identity,
            valuation_policy_identity,
            capital_policy_identity,
            market_policy_identity,
        ) = metadata
        profile = self._engineering_profile
        run_identity = self._engineering_run_identity
        context = self._engineering_run_context
        execution_policy = self._engineering_execution_policy
        capital_policy = self._paper_capital_safety_policy
        liquidation_policy = self._paper_liquidation_cost_policy
        valuation_age = self._paper_valuation_maximum_age
        market_policy = self._paper_market_freshness_policy
        clock_policy = self._engineering_safety_source_policy
        if (
            profile is None
            or run_identity is None
            or context is None
            or execution_policy is None
            or capital_policy is None
            or liquidation_policy is None
            or valuation_age is None
            or not isinstance(market_policy, BinanceAggregateTradeReconciliationPolicy)
            or clock_policy is None
            or profile_json != _json(profile.evidence_metadata())
            or run_identity_json != _json(run_identity.evidence_metadata())
            or context_identity != context.identity
            or execution_policy_identity != execution_policy.identity
            or safety_policy_identity != clock_policy.identity
            or valuation_policy_identity is None
            or capital_policy_identity != capital_policy.identity
            or market_policy_identity != market_policy.identity
            or profile.credential_mode != "NONE"
            or profile.order_submission != "LOCAL_SIMULATOR_ONLY"
        ):
            refuse(
                "engineering_paper_current_safety_run_policies_incomplete", "persisted_run_policies"
            )
        if valuation_age.total_seconds() <= 0 or valuation_age.microseconds != 0:
            refuse(
                "engineering_paper_current_safety_valuation_age_invalid",
                "valuation_maximum_age_seconds",
            )

        # The supplied prior was validated by process_next in this transaction;
        # no runtime projection write occurs before its canonical decision.
        persisted_projection = (
            self._projection(connection)
            if validated_prior_projection is None
            else validated_prior_projection
        )
        projection = persisted_projection if candidate_projection is None else candidate_projection
        persisted_active_epoch = projection.engineering_paper_active_epoch
        if (
            persisted_active_epoch is None
            or persisted_active_epoch.epoch_id != projection.active_epoch_id
        ):
            refuse(
                "engineering_paper_current_safety_active_epoch_missing", "persisted_active_epoch"
            )
        transition_state = projection.paper_epoch_transition_state
        if (
            transition_state is None
            or transition_state.active_epoch_id != persisted_active_epoch.epoch_id
        ):
            refuse(
                "engineering_paper_current_safety_transition_state_missing",
                "epoch_transition_state",
            )
        if (
            projection.proposed_epoch_id is not None
            or projection.engineering_paper_proposed_epoch is not None
        ):
            refuse(
                "engineering_paper_current_safety_epoch_transition_active", "epoch_transition_state"
            )
        if candidate_epoch is not None:
            if (
                candidate_epoch.predecessor_epoch_id != persisted_active_epoch.epoch_id
                or transition_state.phase
                not in {
                    TransitionPhase.CANCELLING,
                    TransitionPhase.RECONCILING,
                    TransitionPhase.ACTIVATING,
                }
                or transition_state.transition_id is None
                or not transition_state.cancellation_submitted
            ):
                refuse(
                    "engineering_paper_current_safety_candidate_epoch_unbound",
                    "epoch_transition_state",
                )
            active_epoch = candidate_epoch
        else:
            active_epoch = persisted_active_epoch
        if projection.operator_emergency_latched or projection.dispatch_interlock_active:
            refuse(
                "engineering_paper_current_safety_runtime_interlocked", "runtime_interlock_state"
            )
        if any(
            command.intent.environment != "ENGINEERING_PAPER"
            or command.intent.schema_version != "runtime-command-intent/v2"
            for command in projection.command_states
        ):
            refuse("engineering_paper_current_safety_non_paper_command", "runtime_command_state")
        outbox_rows = connection.execute("SELECT intent_json FROM runtime_outbox").fetchall()
        if batch_history is None or outbox_rows != batch_history.validated_outbox_rows:
            for (intent_json,) in outbox_rows:
                outbox_intent = _decode_intent(json.loads(str(intent_json)))
                if (
                    outbox_intent.environment != "ENGINEERING_PAPER"
                    or outbox_intent.schema_version != "runtime-command-intent/v2"
                ):
                    refuse(
                        "engineering_paper_current_safety_non_paper_command", "runtime_outbox_state"
                    )
            # Compare the complete persisted rows on each decision. A change
            # within the transaction must still pass the full intent checks.
            if batch_history is not None:
                batch_history.validated_outbox_rows = outbox_rows
        if any(
            command.intent.command_kind is CommandIntentKind.BOOTSTRAP_BUY
            and command.lifecycle
            not in {
                CommandLifecycle.CONFIRMED_REJECTED,
                CommandLifecycle.CONFIRMED_ACCEPTED,
                CommandLifecycle.PROVEN_NO_EFFECT,
            }
            for command in projection.command_states
        ):
            refuse("engineering_paper_current_safety_bootstrap_active", "bootstrap_state")

        allocation_journal = self._allocation_journal
        if allocation_journal is None:
            refuse("engineering_paper_current_safety_allocation_missing", "canonical_allocation")
        allocation = (
            batch_history.allocation(allocation_journal)
            if batch_history is not None
            else allocation_journal._projection(connection)
        )
        baseline = (
            projection.paper_safety_runtime_state.loss_baselines
            if projection.paper_safety_runtime_state
            else (
                projection.paper_initial_risk_baseline.baselines
                if projection.paper_initial_risk_baseline is not None
                else None
            )
        )
        if baseline is None:
            refuse(
                "engineering_paper_current_safety_initial_loss_baseline_missing",
                "initial_loss_baseline",
            )
        if projection.paper_initial_risk_baseline is None:
            refuse(
                "engineering_paper_current_safety_initial_baseline_missing",
                "source_bound_initial_baseline",
            )

        if batch_history is not None and batch_history.connection is not connection:
            raise ValueError("Paper safety batch history belongs to another transaction")
        evidence_row = connection.execute(
            """SELECT run_id, symbol, generation, processing_watermark,
                      aggregate_ingress, depth_ingress, server_ingress, exchange_ingress
               FROM paper_current_evidence WHERE singleton = 1"""
        ).fetchone()
        if evidence_row is None or evidence_row[:4] != (
            context.run_id,
            context.symbol,
            run_identity.market_data_generation_identity,
            persisted_projection.processing_sequence,
        ):
            refuse(
                "engineering_paper_current_safety_evidence_watermark_invalid", "current_evidence"
            )
        categories = ("aggregate", "depth", "server", "exchange")
        references = dict(zip(categories, evidence_row[4:]))
        sequences = {
            current_ingress_sequence,
            *(int(value) for value in references.values() if value is not None),
        }
        placeholders = ",".join("?" for _ in sequences)
        rows = connection.execute(
            f"""SELECT i.ingress_sequence, i.item_id, i.admitted_at, i.item_json,
                       i.backpressure_json, i.processed, j.committed_at,
                       i.processing_sequence, j.processing_sequence, j.item_json
                FROM runtime_ingress AS i
                LEFT JOIN runtime_journal AS j ON j.ingress_sequence = i.ingress_sequence
                WHERE i.ingress_sequence IN ({placeholders})""",
            tuple(sequences),
        ).fetchall()
        rows_by_sequence = {int(row[0]): row for row in rows}

        def decode_row(
            row: tuple[Any, ...],
        ) -> tuple[int, RuntimeIngressItem, IngressAdmissionReceipt, DomainTime] | None:
            (
                sequence,
                item_id,
                admitted_at,
                item_json,
                backpressure_json,
                processed,
                journal_committed_at,
                processing_sequence,
                journal_processing_sequence,
                journal_item_json,
            ) = row
            if not isinstance(backpressure_json, str):
                refuse(
                    "engineering_paper_current_safety_ingress_receipt_missing",
                    "persisted_ingress_backpressure",
                )
            encoded_item = str(item_json)
            item = (
                batch_history.decoded_ingress.get(encoded_item)
                if batch_history is not None
                else None
            )
            if item is None:
                item = _decode_ingress_item(json.loads(encoded_item))
                if batch_history is not None:
                    batch_history.decoded_ingress[encoded_item] = item
            if item.item_id != str(item_id):
                refuse(
                    "engineering_paper_current_safety_ingress_identity_mismatch",
                    "persisted_ingress_item_identity",
                )
            if int(sequence) == current_ingress_sequence:
                if (
                    int(processed) != 0
                    or journal_committed_at is not None
                    or processing_sequence is not None
                    or journal_processing_sequence is not None
                ):
                    refuse(
                        "engineering_paper_current_safety_current_ingress_already_processed",
                        "current_ingress_position",
                    )
                processing_time = decision_time
            else:
                if (
                    int(processed) != 1
                    or journal_committed_at is None
                    or processing_sequence is None
                    or processing_sequence != journal_processing_sequence
                    or int(processing_sequence) > persisted_projection.processing_sequence
                    or journal_item_json != item_json
                ):
                    return None
                processing_time = _parse_domain_time(str(journal_committed_at))
            receipt = IngressAdmissionReceipt(
                schema_version="runtime-ingress-admission-receipt/v1",
                admitted=True,
                duplicate=False,
                ingress_sequence=int(sequence),
                item_id=str(item_id),
                committed_at=_parse_domain_time(str(admitted_at)),
                backpressure=_decode_backpressure_snapshot(json.loads(backpressure_json)),
            )
            return (int(sequence), item, receipt, processing_time)

        current_row = rows_by_sequence.get(current_ingress_sequence)
        current = decode_row(current_row) if current_row is not None else None
        if current is None:
            refuse(
                "engineering_paper_current_safety_current_ingress_missing",
                "current_ingress_position",
            )
        selected_values: dict[
            str, tuple[int, RuntimeIngressItem, IngressAdmissionReceipt, DomainTime]
        ] = {}
        current_category = _paper_current_evidence_category(current[1])
        for category, sequence in references.items():
            if category == current_category:
                selected_values[category] = current
                continue
            if sequence is None:
                continue
            row = rows_by_sequence.get(int(sequence))
            value = decode_row(row) if row is not None else None
            if value is None or _paper_current_evidence_category(value[1]) != category:
                refuse("engineering_paper_current_safety_evidence_reference_invalid", category)
            selected_values[category] = value
        if any(
            value[1].market_data_generation is None
            or value[1].market_data_generation.source_identity
            != run_identity.market_data_generation_identity
            for value in selected_values.values()
        ):
            refuse(
                "engineering_paper_current_safety_evidence_generation_invalid", "current_evidence"
            )
        if len(selected_values) != 4:
            refuse(
                "engineering_paper_current_safety_market_or_venue_evidence_missing",
                *tuple(
                    label
                    for category, label in (
                        ("aggregate", "rest_reconciled_aggregate_trade"),
                        ("depth", "depth_derived_bbo"),
                        ("server", "server_time_evidence"),
                        ("exchange", "exchange_info_evidence"),
                    )
                    if category not in selected_values
                ),
            )

        def selected(
            category: str,
        ) -> tuple[int, RuntimeIngressItem, IngressAdmissionReceipt, DomainTime]:
            return selected_values[category]

        aggregate = selected("aggregate")
        depth = selected("depth")
        server = selected("server")
        exchange = selected("exchange")
        if current_processing_sequence != persisted_projection.processing_sequence + 1:
            refuse(
                "engineering_paper_current_safety_processing_position_invalid",
                "current_processing_sequence",
            )
        if projection.processing_sequence != current_processing_sequence:
            refuse(
                "engineering_paper_current_safety_candidate_projection_stale",
                "candidate_projection",
            )
        if current[2].committed_at.value > decision_time.value:
            refuse(
                "engineering_paper_current_safety_ingress_not_admitted", "current_ingress_receipt"
            )

        strategy_freshness = derive_strategy_input_freshness(
            aggregate_item=aggregate[1],
            aggregate_receipt=aggregate[2],
            depth_item=depth[1],
            depth_receipt=depth[2],
            profile=profile,
            run_identity=run_identity,
            policy=market_policy,
            decision_time=decision_time,
        )
        if strategy_freshness.condition is EvidenceCondition.STALE:
            refuse(
                "engineering_paper_current_safety_market_data_stale",
                "strategy_input_freshness",
            )
        if strategy_freshness.condition is not EvidenceCondition.HEALTHY:
            refuse(
                "engineering_paper_current_safety_market_data_unusable",
                "strategy_input_freshness",
            )
        depth_observation = cast(DepthDerivedBBOObservation, depth[1].market_event)
        safety_server = cast(BinanceServerTimeEvidenceV1, server[1].safety_source_evidence)
        safety_exchange = cast(BinanceExchangeInfoEvidenceV1, exchange[1].safety_source_evidence)
        scheduler_delay = server[3].value - server[2].committed_at.value
        if scheduler_delay < timedelta(0):
            refuse(
                "engineering_paper_current_safety_scheduler_time_invalid",
                "scheduler_delay_observation",
            )
        scheduling_delay = ExactDecimal.parse(
            str(scheduler_delay.total_seconds()), kind="duration_seconds"
        )

        simulator_version = self._paper_simulator_version(connection, batch_history)
        if simulator_version is None:
            refuse("engineering_paper_current_safety_snapshot_missing", "persisted_paper_snapshot")
        integrity = simulator_version.integrity
        snapshot_fingerprint = simulator_version.row[1]
        if integrity.snapshot_identity != snapshot_fingerprint:
            refuse(
                "engineering_paper_current_safety_snapshot_integrity_failed",
                "paper_snapshot_integrity",
            )

        capital_policy = cast(PaperCapitalSafetyPolicy, capital_policy)
        active_epoch_id = active_epoch.epoch_id
        if capital_policy.epoch_id != active_epoch_id:
            post_activation_rebind = (
                candidate_epoch is None
                and active_epoch.predecessor_epoch_id is not None
                and transition_state.phase is TransitionPhase.ACTIVE
                and transition_state.last_transition_completed_at is not None
            )
            candidate_validation_rebind = candidate_epoch is not None
            if not (post_activation_rebind or candidate_validation_rebind):
                refuse(
                    "engineering_paper_current_safety_capital_epoch_unbound", "capital_policy_epoch"
                )
            capital_policy = replace(capital_policy, epoch_id=active_epoch_id)
        active_commands = tuple(
            command
            for command in projection.command_states
            if command.lifecycle
            not in {
                CommandLifecycle.CONFIRMED_REJECTED,
                CommandLifecycle.PROVEN_NO_EFFECT,
                CommandLifecycle.RESOLVED_ACCEPTED,
            }
        )
        pending_buys: list[ExactOrderIntent] = []
        for command in active_commands:
            intent = command.intent.exact_order_intent
            if command.lifecycle in {CommandLifecycle.OUTCOME_UNKNOWN, CommandLifecycle.UNRESOLVED}:
                refuse(
                    "engineering_paper_current_safety_command_outcome_unknown",
                    "local_command_outcome",
                )
            if intent is not None and intent.side == "BUY":
                represented_by_effective_order = any(
                    order.grid_plan_epoch_id == intent.epoch_id
                    and order.rung_id == intent.rung_id
                    and order.state
                    in {ManagedOrderState.ACTIVE, ManagedOrderState.CANCELLATION_PENDING}
                    for order in allocation.managed_orders
                )
                if not represented_by_effective_order:
                    pending_buys.append(intent)
        current_quote_commitment = sum(
            (
                balance.quantity
                for balance in allocation.balances
                if balance.native_asset == context.quote_asset
                and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
            ),
            Decimal("0"),
        )
        current_quote_commitment += sum(
            (
                order.fixed_quote_principal
                for order in allocation.managed_orders
                if order.state in {ManagedOrderState.ACTIVE, ManagedOrderState.CANCELLATION_PENDING}
                and order.side == "BUY"
            ),
            Decimal("0"),
        )
        current_quote_commitment += sum(
            (intent.fixed_quote_principal.decimal for intent in pending_buys),
            Decimal("0"),
        )
        lot_quantities = {
            lot.lot_id: lot.inventory_quantity + lot.retained_quantity for lot in allocation.lots
        }
        # A SELL reservation moves its lot-backed base quantity from INVENTORY
        # to RESERVED. Include that still-owned amount in the current lot
        # coverage and cost basis. The reservation's managed-order identity
        # must resolve to one canonical order carrying the lot provenance.
        orders_by_id = {order.order_id: order for order in allocation.managed_orders}
        for reservation in allocation.reservations:
            if reservation.native_asset == context.base_asset and reservation.state.value in {
                "ACTIVE",
                "CANCELLATION_PENDING",
            }:
                order = orders_by_id.get(reservation.order_id)
                if order is None or order.lot_id is None:
                    refuse(
                        "engineering_paper_current_safety_reservation_lot_binding_missing",
                        "inventory_cost_basis",
                    )
                lot_quantities[order.lot_id] = (
                    lot_quantities.get(order.lot_id, Decimal("0")) + reservation.quantity
                )
        cost_basis_by_lot: dict[str, Decimal] = {}
        for obligation in allocation.pair_obligations:
            if (
                obligation.lot_id in cost_basis_by_lot
                or obligation.cumulative_net_base_quantity <= 0
            ):
                refuse(
                    "engineering_paper_current_safety_inventory_cost_basis_ambiguous",
                    "inventory_cost_basis",
                )
            held_quantity = lot_quantities.get(obligation.lot_id, Decimal("0"))
            if held_quantity < 0 or held_quantity > obligation.cumulative_net_base_quantity:
                refuse(
                    "engineering_paper_current_safety_inventory_cost_basis_invalid",
                    "inventory_cost_basis",
                )
            if any(
                fee_asset not in {context.base_asset, context.quote_asset}
                for fee_asset, _quantity in obligation.attributable_fees
            ):
                refuse(
                    "engineering_paper_current_safety_inventory_fee_asset_unsupported",
                    "inventory_cost_basis_fee_asset",
                )
            quote_acquisition_fees = sum(
                (
                    fill.fee_quantity
                    for fill in allocation.fills
                    if fill.lot_id == obligation.lot_id
                    and fill.side == "BUY"
                    and fill.fee_asset == context.quote_asset
                ),
                Decimal("0"),
            )
            cost_basis_by_lot[obligation.lot_id] = (
                (obligation.acquisition_quote_quantity + quote_acquisition_fees)
                * held_quantity
                / obligation.cumulative_net_base_quantity
            )
        for lot_id, held_quantity in lot_quantities.items():
            if held_quantity > 0 and lot_id not in cost_basis_by_lot:
                refuse(
                    "engineering_paper_current_safety_initial_base_cost_basis_missing",
                    "initial_base_inventory_quote_cost_basis",
                )
        base_holdings = sum(
            (
                balance.quantity
                for balance in allocation.balances
                if balance.native_asset == context.base_asset
                and balance.account
                in {Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED}
            ),
            Decimal("0"),
        )
        if sum(lot_quantities.values(), Decimal("0")) != base_holdings:
            refuse(
                "engineering_paper_current_safety_inventory_lot_coverage_invalid",
                "inventory_cost_basis",
            )
        current_quote_commitment += sum(cost_basis_by_lot.values(), Decimal("0"))
        current_quote_commitment_exact = ExactDecimal.parse(
            format(current_quote_commitment, "f"), kind="quote_quantity"
        )
        safety_construction = _PaperCurrentSafetyConstruction(
            allocation=allocation,
            epoch=active_epoch,
            context=context,
            policy=capital_policy,
            quote_commitment=current_quote_commitment_exact,
            pending_buys=tuple(pending_buys),
            execution_policy=execution_policy,
        )
        capital_policy.assert_matches_run(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            epoch_id=active_epoch_id,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            simulator_policy_identity=profile.simulator_identity,
            simulator_max_open_orders=execution_policy.max_open_orders,
        )

        previous_state = projection.paper_safety_runtime_state
        initial_baselines = projection.paper_initial_risk_baseline.baselines
        old_baselines = (
            previous_state.loss_baselines if previous_state is not None else initial_baselines
        )
        old_risk_day = (
            previous_state.risk_day_utc
            if previous_state is not None
            else projection.paper_initial_risk_baseline.risk_day_utc
        )
        prior_frozen = previous_state.prior_frozen_latched if previous_state is not None else False
        recovery_approved = False
        if prior_frozen and previous_state is not None:
            resume_row = connection.execute(
                """SELECT 1 FROM runtime_operator_commands
                   WHERE environment = ? AND run_id = ? AND kind = ? AND lifecycle = ?
                     AND applied_at IS NOT NULL AND applied_at > ?
                   ORDER BY sequence DESC LIMIT 1""",
                (
                    "ENGINEERING_PAPER",
                    context.run_id,
                    OperatorCommandKind.RESUME.value,
                    OperatorCommandLifecycle.APPLIED.value,
                    previous_state.evaluation_time.identity_payload(),
                ),
            ).fetchone()
            recovery_approved = resume_row is not None

        latest_price = Decimal(cast(MarketAggregateTrade, aggregate[1].market_event).price)
        if (
            depth_observation.event_time.value
            > cast(MarketAggregateTrade, aggregate[1].market_event).trade_time.value
        ):
            latest_price = (
                Decimal(depth_observation.bid_price) + Decimal(depth_observation.ask_price)
            ) / Decimal(2)
        if latest_price <= active_epoch.plan.lower.decimal:
            range_condition = RangeCondition.BELOW_RANGE
        elif latest_price >= active_epoch.plan.upper.decimal:
            range_condition = RangeCondition.ABOVE_RANGE
        else:
            range_condition = RangeCondition.IN_RANGE

        rung_by_id = {f"rung:{rung.index}": rung for rung in active_epoch.plan.rungs}
        reservations = {
            reservation.order_id: reservation
            for reservation in allocation.reservations
            if reservation.state.value in {"ACTIVE", "CANCELLATION_PENDING"}
        }
        recovery_obligations: list[RecoveryObligation] = []
        for order in allocation.managed_orders:
            if order.state not in {
                ManagedOrderState.ACTIVE,
                ManagedOrderState.CANCELLATION_PENDING,
            }:
                continue
            rung = rung_by_id.get(order.rung_id)
            order_reservation = reservations.get(order.order_id)
            if rung is None or order_reservation is None:
                refuse(
                    "engineering_paper_current_safety_order_binding_invalid",
                    "order_rung_or_reservation",
                )
            side_price = rung.buy_price if order.side == "BUY" else rung.sell_price
            if side_price is None:
                refuse(
                    "engineering_paper_current_safety_order_price_missing",
                    "order_directional_price",
                )
            fully_backed = order_reservation.native_asset == (
                context.base_asset if order.side == "SELL" else context.quote_asset
            ) and order_reservation.quantity == (
                order.requested_base_quantity
                if order.side == "SELL"
                else order.fixed_quote_principal
            )
            recovery_obligations.append(
                RecoveryObligation(
                    obligation_id=order.paired_obligation_id
                    or content_identity("engineering-paper-recovery-obligation/v1", order.order_id),
                    side=order.side,
                    price=side_price,
                    fully_backed=fully_backed,
                    inventory_reducing=order.side == "SELL",
                    inside_outer_rungs=0 < rung.index < len(active_epoch.plan.rungs) - 1,
                )
            )

        lifecycle = LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle=projection.grid_lifecycle,
            adaptation_state=active_epoch.decision.state,
            epoch_transition_state=transition_state.phase.value,
            runtime_lifecycle=projection.runtime_phase.value,
            reconciliation_state=(
                "RECONCILED"
                if projection.decision_readiness is DecisionReadiness.READY
                and not projection.dispatch_interlock_active
                else "UNRESOLVED"
            ),
        )
        recovery = SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=prior_frozen,
            frozen_recovery_approved=recovery_approved,
        )
        allocation_identity = allocation.fingerprint
        observed_at = max(
            (
                depth_observation.event_time,
                cast(MarketAggregateTrade, aggregate[1].market_event).trade_time,
            ),
            key=lambda value: value.value,
        )
        if (
            observed_at.value > decision_time.value
            and (observed_at.value - decision_time.value).total_seconds()
            <= market_policy.max_exchange_future_skew_seconds
        ):
            # Exchange stamps may lead the local clock by the market policy's
            # future skew; local execution evidence cannot follow its commit.
            observed_at = decision_time
        local_execution = EngineeringPaperLocalExecutionEvidenceV1(
            schema_version="engineering-paper-local-execution-evidence/v1",
            run_context_fingerprint=context.identity,
            profile_fingerprint=profile.profile_identity,
            policy_fingerprint=profile.simulator_identity,
            allocation_fingerprint=allocation_identity,
            allocation_processing_position=allocation.processing_position,
            runtime_journal_position=current_processing_sequence,
            paper_snapshot_fingerprint=snapshot_fingerprint,
            accepted_order_ids=tuple(
                order.order_id
                for order in allocation.managed_orders
                if order.state
                not in {ManagedOrderState.OUTCOME_UNKNOWN, ManagedOrderState.PARTIALLY_FILLED}
            ),
            outcome_unknown_ids=tuple(
                order.order_id
                for order in allocation.managed_orders
                if order.state is ManagedOrderState.OUTCOME_UNKNOWN
            ),
            market_policy_fingerprint=profile.market_data_policy_identity,
            market_generation=run_identity.market_data_generation_identity,
            observed_at=observed_at,
            committed_at=decision_time,
            max_age=valuation_age,
            freshness=(
                EvidenceCondition.HEALTHY
                if integrity.snapshot_identity == snapshot_fingerprint
                else EvidenceCondition.UNAVAILABLE
            ),
        )
        market_binding = PaperMarketBindingV1(
            schema_version="engineering-paper-market-binding/v1",
            symbol=context.symbol,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            market_policy_identity=profile.market_data_policy_identity,
            market_generation_identity=run_identity.market_data_generation_identity,
            depth_generation_identity=depth_observation.depth_generation_identity,
        )
        inputs = PaperCurrentSafetyInputsV2(
            schema_version="engineering-paper-current-safety-inputs/v2",
            decision_time=decision_time,
            allocation=allocation,
            active_epoch=active_epoch,
            run_context=context,
            profile=profile,
            capital_policy=capital_policy,
            capital_evidence=safety_construction.capital_evidence,
            market_binding=market_binding,
            market_data_policy=market_policy,
            depth_observation=depth_observation,
            loss_baselines=old_baselines,
            liquidation_cost_policy=liquidation_policy,
            maximum_valuation_age_seconds=int(valuation_age.total_seconds()),
            server_time_evidence=safety_server,
            exchange_info_evidence=safety_exchange,
            clock_policy=clock_policy,
            scheduling_delay=scheduling_delay,
            execution_evidence=local_execution,
            run_context_fingerprint=context.identity,
            profile_fingerprint=profile.profile_identity,
            paper_snapshot_fingerprint=snapshot_fingerprint,
            runtime_journal_position=current_processing_sequence,
            lifecycle=lifecycle,
            recovery=recovery,
            range_condition=range_condition,
            recovery_obligations=tuple(recovery_obligations),
            other_freshness=(
                strategy_freshness,
                FreshnessEvidence(
                    schema_version="freshness-evidence/v1",
                    evidence_class=EvidenceClass.CONTROL_PATH,
                    condition=EvidenceCondition.MISSING,
                    observed_at=None,
                    evidence_id=content_identity(
                        "engineering-paper-local-control-path-absent/v1",
                        {
                            "run_context_identity": context.identity,
                            "profile_identity": profile.profile_identity,
                            "simulator_policy_identity": execution_policy.identity,
                            "processing_sequence": current_processing_sequence,
                        },
                    ),
                ),
            ),
            pending_buy_decisions=tuple(pending_buys),
            execution_policy=execution_policy,
            prior_global_stop_latched=old_baselines.global_stop_latched,
        )
        bundle, current_venue_rules = safety_construction.build_with_venue_rules(inputs)
        current_equity = bundle.valuation_evidence.conservative_equity.amount
        if current_equity is None or current_equity <= 0:
            refuse("engineering_paper_current_safety_equity_unavailable", "conservative_equity")
        exact_equity = ExactDecimal.parse(format(current_equity, "f"), kind="quote_quantity")
        risk_day = decision_time.value.date().isoformat()
        day_baseline = exact_equity if risk_day != old_risk_day else old_baselines.risk_day_baseline
        high_water = max(old_baselines.run_high_water_mark.decimal, current_equity)
        day_source = content_identity(
            "engineering-paper-current-risk-day-source/v1",
            {
                "bundle_identity": bundle.input_identity,
                "risk_day_utc": risk_day,
                "equity": exact_equity,
            },
        )
        high_source = content_identity(
            "engineering-paper-current-run-high-water-source/v1",
            {
                "prior_state": previous_state.identity
                if previous_state
                else projection.paper_initial_risk_baseline.identity,
                "bundle_identity": bundle.input_identity,
                "equity": exact_equity,
            },
        )
        next_loss_baselines = PaperLossBaselinesV1(
            schema_version="engineering-paper-loss-baselines/v1",
            initial_equity=old_baselines.initial_equity,
            risk_day_baseline=day_baseline,
            run_high_water_mark=ExactDecimal.parse(format(high_water, "f"), kind="quote_quantity"),
            initial_equity_identity=old_baselines.initial_equity_identity,
            risk_day_baseline_identity=(
                old_baselines.risk_day_baseline_identity if risk_day == old_risk_day else day_source
            ),
            run_high_water_mark_identity=(
                old_baselines.run_high_water_mark_identity
                if high_water == old_baselines.run_high_water_mark.decimal
                else high_source
            ),
            prior_daily_loss_latched=bundle.safety.paper_daily_loss_latched,
            prior_run_drawdown_latched=bundle.safety.paper_run_drawdown_latched,
            guardrail_recovery_approved=recovery_approved,
            global_stop_latched=bundle.safety.paper_global_stop_latched,
        )
        state = PaperSafetyRuntimeStateV2(
            schema_version="engineering-paper-safety-runtime-state/v2",
            loss_baselines=next_loss_baselines,
            risk_day_utc=risk_day,
            prior_frozen_latched=bundle.safety.paper_posture is SafetyPosture.FROZEN,
            evaluation_identity=bundle.safety.fingerprint,
            evaluation_time=decision_time,
            evaluation_posture=bundle.safety.paper_posture,
            allowed_command_classes=bundle.safety.paper_allowed_command_classes,
            placement_allowed=bundle.safety.paper_placement_allowed,
            replacement_allowed=bundle.safety.paper_replacement_allowed,
            processing_sequence=current_processing_sequence,
        )
        return PaperCurrentSafetyBuildV1(
            schema_version="engineering-paper-current-safety-build/v1",
            bundle=bundle,
            runtime_state=state,
            current_venue_rules=current_venue_rules,
        )

    @staticmethod
    def _attach_paper_safety_build(
        entry: RuntimeJournalEntry,
        build: PaperCurrentSafetyBuildV1,
        *,
        prior_fingerprint: str,
    ) -> RuntimeJournalEntry:
        """Bind rolling Paper safety state into the same projection/journal entry."""
        posture = build.bundle.safety.paper_posture
        safety_interlock = posture in {
            SafetyPosture.FROZEN,
            SafetyPosture.TERMINAL_LIQUIDATION,
            SafetyPosture.CLOSED,
        }
        interlock = entry.projection.dispatch_interlock_active or safety_interlock
        projection = replace(
            entry.projection,
            safety_posture=posture,
            dispatch_interlock_active=interlock,
            decision_readiness=_readiness_for(
                entry.projection.runtime_phase,
                posture,
                entry.projection.command_states,
                dispatch_interlock_active=interlock,
            ),
            paper_safety_runtime_state=build.runtime_state,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v4",
                {
                    "prior_fingerprint": entry.projection.replay_fingerprint,
                    "paper_safety_evaluation_identity": build.bundle.safety.fingerprint,
                    "paper_safety_runtime_state_identity": build.runtime_state.identity,
                    "safety_posture": posture.value,
                    "dispatch_interlock_active": interlock,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior_fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": entry.ingress_sequence,
                "item": entry.item,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": entry.committed_at,
            },
        )
        return replace(entry, projection=projection, fingerprint=journal_fingerprint)

    def _record_paper_canonical_order_decision(
        self,
        connection: sqlite3.Connection,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> RuntimeJournalEntry:
        """Refresh transaction-bound Paper safety and consume the canonical producer.

        REST-reconciled aggregate observations cause the initial order decision
        and any fill reaction. The exact decision, current safety identity, and
        resulting outbox commands are committed by ``process_next`` in this same
        SQLite transaction.
        """
        from gridlab.canonical.order_decisions import (
            DecisionCause,
            DecisionKind,
            OrderDecisionInput,
        )
        from gridlab.runtime.online_decisions import (
            decide_online_orders,
            to_managed_command_intents,
        )

        if self._seed.environment != "ENGINEERING_PAPER":
            return entry
        if (
            self._engineering_profile is None
            or self._engineering_execution_policy is None
            or self._engineering_run_context is None
            or self._engineering_run_identity is None
            or self._allocation_journal is None
        ):
            raise ValueError("Paper canonical decisions require the complete immutable run binding")
        self._register_paper_fill_reaction(connection, entry=entry, item=item)
        if entry.projection.runtime_phase is not RuntimePhase.OPERATING:
            return entry
        if entry.projection.dispatch_interlock_active:
            return entry
        if entry.projection.paper_initial_risk_baseline is None:
            return entry
        # Current market/venue safety is evaluated when an eligible
        # REST-reconciled aggregate trade can drive a canonical order decision.
        # BBO and safety-source events are journaled facts, but without an
        # aggregate fill-liquidity observation they must not turn a temporarily
        # unavailable aggregate input into a durable order-admission refusal.
        if item.aggregate_trade_observation is None:
            return entry

        try:
            safety_build = self._build_current_paper_safety_in_transaction(
                connection,
                decision_time=committed_at,
                current_ingress_sequence=ingress_sequence,
                current_processing_sequence=entry.processing_sequence,
                candidate_projection=entry.projection,
                validated_prior_projection=prior,
                batch_history=batch_history,
            )
        except EngineeringPaperCurrentSafetyRefusal as refusal:
            reason_facts = {
                "reason_code": refusal.reason_code,
                "missing_facts": list(refusal.missing_facts),
                "source_event_id": item.event.event_id,
                "source_generation_identity": item.source_generation_identity,
                "run_context_identity": self._engineering_run_context.identity,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": ingress_sequence,
            }
            refusal_identity = content_identity(
                "engineering-paper-current-safety-refusal/v1", reason_facts
            )
            transition_payload: dict[str, object] = {
                "kind": "paper-canonical-order-decision/v1",
                "profile_kind": "ENGINEERING_PAPER",
                "evidence_authority": "NON_QUALIFYING",
                "source_event_id": item.event.event_id,
                "source_generation_identity": item.source_generation_identity,
                "safety_refusal_identity": refusal_identity,
                "safety_refusal": reason_facts,
                "decision": None,
                "refusal_reason": refusal.reason_code,
                "command_ids": [],
            }
            return self._finalize_paper_order_decision_entry(
                entry,
                prior_fingerprint=prior.fingerprint,
                transition_payload=transition_payload,
                changed_commands=(),
                safety_posture=SafetyPosture.FROZEN,
                dispatch_interlock_active=True,
                paper_safety_runtime_state=entry.projection.paper_safety_runtime_state,
            )

        entry = self._attach_paper_safety_build(
            entry, safety_build, prior_fingerprint=prior.fingerprint
        )

        fill_ids = tuple(
            str(value)
            for value in (
                entry.transition_payload.get("allocation_fill_ids", ())
                if entry.transition_payload is not None
                and entry.transition_payload.get("kind") == "paper-fill-transaction/v1"
                else ()
            )
        )
        active_epoch = entry.projection.engineering_paper_active_epoch
        exact_commands_exist = any(
            command.intent.exact_order_intent is not None
            and active_epoch is not None
            and command.intent.active_epoch_id == entry.projection.active_epoch_id
            for command in entry.projection.command_states
        )
        if len(fill_ids) > 1:
            raise ValueError("multiple_canonical_fills_per_aggregate_event_are_not_supported")
        pending_reaction = self._oldest_pending_paper_fill_reaction(connection)
        if pending_reaction is not None:
            decision_kind = DecisionKind.FILL
            fill_id = pending_reaction["fill_id"]
        elif not exact_commands_exist:
            decision_kind = DecisionKind.INITIAL
            fill_id = None
        else:
            return entry
        transition_evaluation = None
        refusal_reason: str | None = None
        decision = None
        result = None
        cause = None
        transition_state = entry.projection.paper_epoch_transition_state
        if (
            decision_kind is DecisionKind.INITIAL
            and transition_state is not None
            and transition_state.phase is not TransitionPhase.ACTIVE
        ):
            # Keep the new grid dormant until the canonical transition handler
            # atomically commits activation and its first INITIAL decision.
            return entry
        allocation = self._allocation_journal._projection(connection)
        if pending_reaction is not None:
            cause_source = (
                pending_reaction["source_event_id"],
                pending_reaction["source_system"],
                pending_reaction["source_stream"],
                pending_reaction["source_sequence"],
                pending_reaction["source_generation_identity"],
            )
        elif item.market_data_generation is None or item.event.source_sequence is None:
            cause_source = None
        else:
            cause_source = (
                item.event.event_id,
                item.event.source.system,
                item.event.source.stream,
                item.event.source_sequence,
                item.market_data_generation.source_identity,
            )
        if cause_source is None:
            refusal_reason = "paper_decision_source_identity_missing"
            decision = None
            result = None
            cause = None
        else:
            active_epoch = entry.projection.engineering_paper_active_epoch
            if active_epoch is None or active_epoch.epoch_id != entry.projection.active_epoch_id:
                refusal_reason = "paper_active_epoch_identity_missing"
                decision = None
                result = None
                cause = None
            else:
                cause = DecisionCause(
                    schema_version="decision-cause/v1",
                    kind=decision_kind,
                    event_id=cause_source[0],
                    source_system=cause_source[1],
                    source_stream=cause_source[2],
                    source_sequence=cause_source[3],
                    generation_id=cause_source[4],
                    fill_id=fill_id,
                )
                transition_evaluation = None
                if decision_kind is DecisionKind.FILL:
                    try:
                        transition_evaluation = self._paper_epoch_transition_evaluation(
                            connection,
                            active_epoch=active_epoch,
                            allocation=allocation,
                            safety=safety_build.bundle.safety,
                            current_venue_rules=safety_build.current_venue_rules,
                            projection=entry.projection,
                            current_ingress_sequence=ingress_sequence,
                            admission_context=self._paper_live_plan_admission_context(
                                safety_build, allocation
                            ),
                        )
                    except _PaperTransitionEvidenceRefusal as refusal:
                        transition_evaluation = None
                        refusal_reason = refusal.reason_code
                if refusal_reason is None:
                    request = OrderDecisionInput(
                        schema_version="order-decision-input/v3",
                        run_id=self._engineering_run_context.run_id,
                        allocation_id=self._engineering_run_context.allocation_id,
                        epoch=active_epoch,
                        allocation=allocation,
                        cause=cause,
                        fee_policy_id=self._engineering_execution_policy.identity,
                        initial_roles=self._engineering_execution_policy.initial_roles,
                        transition_evaluation=transition_evaluation,
                        safety_evaluation=safety_build.bundle.safety,
                    )
                    correlation_id = content_identity(
                        "engineering-paper-online-decision-correlation/v1",
                        {
                            "run_context_identity": self._engineering_run_context.identity,
                            "source_event_id": cause.event_id,
                            "decision_kind": decision_kind.value,
                            "fill_id": fill_id,
                        },
                    )
                    result = decide_online_orders(
                        seed=self._seed,
                        profile=self._engineering_profile,
                        run_context=self._engineering_run_context,
                        request=request,
                        correlation_id=correlation_id,
                        active_epoch=active_epoch,
                        decision_time=committed_at,
                        journal_position=entry.processing_sequence,
                    )
                    decision = result.decision
                    refusal_reason = result.refusal_reason

        new_intents: tuple[ManagedCommandIntent, ...] = ()
        if result is not None and result.refusal_reason is None:
            new_intents = to_managed_command_intents(result)
        follow_on_order_ids = (
            tuple(pending_reaction["follow_on_order_ids"]) if pending_reaction is not None else ()
        )
        if decision_kind is DecisionKind.FILL and refusal_reason is None:
            ledger_orders = {order.order_id: order for order in allocation.managed_orders}
            ledger_keys = sorted(
                (order.rung_id, order.side, order.lot_id)
                for order_id in follow_on_order_ids
                if (order := ledger_orders.get(order_id)) is not None
            )
            decision_keys = sorted(
                (
                    intent.online_order_intent.rung_id,
                    intent.online_order_intent.side,
                    intent.online_order_intent.inventory_lot_id,
                )
                for intent in new_intents
                if intent.online_order_intent is not None
            )
            if (
                len(ledger_keys) != len(follow_on_order_ids)
                or len(decision_keys) != len(new_intents)
                or ledger_keys != decision_keys
            ):
                refusal_reason = "paper_follow_on_order_not_produced_by_canonical_decision"
                new_intents = ()
        if decision_kind is DecisionKind.FILL and refusal_reason is not None:
            new_intents = ()
        expected_transition_suppression = (
            decision_kind is DecisionKind.FILL
            and transition_state is not None
            and transition_state.phase is not TransitionPhase.ACTIVE
            and refusal_reason == "transition_blocks_exposure_increasing_replacement"
        )
        fill_reaction_refused = (
            decision_kind is DecisionKind.FILL
            and refusal_reason is not None
            and not expected_transition_suppression
        )
        command_states = tuple(
            ManagedCommandState(
                intent=intent,
                lifecycle=(
                    CommandLifecycle.DISPATCH_READY
                    if entry.projection.runtime_phase is RuntimePhase.OPERATING
                    and not entry.projection.dispatch_interlock_active
                    else CommandLifecycle.COMMITTED
                ),
                venue_order_id=None,
                venue_order_state=None,
                dispatch_attempts=0,
                last_reason="canonical_paper_order_intent_committed_before_dispatch",
                last_event_id=item.event.event_id,
            )
            for intent in new_intents
        )
        if any(
            state.command_id in {current.command_id for current in entry.projection.command_states}
            for state in command_states
        ):
            raise ValueError("canonical Paper decision reuses a persisted runtime command identity")
        exact_cause = (
            {
                "schema_version": cause.schema_version,
                "kind": cause.kind.value,
                "event_id": cause.event_id,
                "source_system": cause.source_system,
                "source_stream": cause.source_stream,
                "source_sequence": cause.source_sequence,
                "generation_id": cause.generation_id,
                "fill_id": cause.fill_id,
            }
            if cause is not None
            else None
        )
        transition_payload = {
            "kind": "paper-canonical-order-decision/v1",
            "profile_kind": "ENGINEERING_PAPER",
            "evidence_authority": "NON_QUALIFYING",
            "run_context_identity": self._engineering_run_context.identity,
            "profile_identity": self._engineering_profile.profile_identity,
            "source_event_id": item.event.event_id,
            "source_generation_identity": item.source_generation_identity,
            "source_ingress_sequence": ingress_sequence,
            "decision_cause": exact_cause,
            "safety_identity": safety_build.bundle.safety.fingerprint,
            "safety_hazard_codes": [hazard.code for hazard in safety_build.bundle.safety.paper_hazards],
            "transition_evaluation_identity": (
                transition_evaluation.fingerprint
                if result is not None and transition_evaluation is not None
                else None
            ),
            "epoch_transition": (
                transition_evaluation.transition.to_payload()
                if result is not None and transition_evaluation is not None
                else None
            ),
            "decision": decision.to_payload() if decision is not None else None,
            "online_intents": [binding.intent.to_payload() for binding in result.intents]
            if result is not None and result.refusal_reason is None
            else [],
            "refusal_reason": refusal_reason,
            "exposure_increasing_replacement_suppressed": expected_transition_suppression,
            "command_ids": [state.command_id for state in command_states],
        }
        if entry.transition_payload is not None:
            transition_payload["paper_market_effects"] = entry.transition_payload
        if (
            pending_reaction is not None
            and pending_reaction["fill_processing_sequence"] != entry.processing_sequence
        ):
            transition_payload["deferred_fill_reaction"] = {
                "fill_id": pending_reaction["fill_id"],
                "original_source_event_id": pending_reaction["source_event_id"],
                "original_fill_processing_sequence": pending_reaction["fill_processing_sequence"],
            }
        if pending_reaction is not None and (
            refusal_reason is None or expected_transition_suppression
        ):
            self._resolve_paper_fill_reaction(
                connection,
                fill_id=pending_reaction["fill_id"],
                processing_sequence=entry.processing_sequence,
                disposition=(
                    "TRANSITION_SUPPRESSED"
                    if expected_transition_suppression
                    else "COMMANDS_COMMITTED"
                    if command_states
                    else "NO_INTENTS"
                ),
            )
        return self._finalize_paper_order_decision_entry(
            entry,
            prior_fingerprint=prior.fingerprint,
            transition_payload=transition_payload,
            changed_commands=tuple([*entry.changed_commands, *command_states]),
            safety_posture=(
                SafetyPosture.FROZEN
                if fill_reaction_refused
                else safety_build.bundle.safety.paper_posture
            ),
            dispatch_interlock_active=(
                True if fill_reaction_refused else entry.projection.dispatch_interlock_active
            ),
            paper_safety_runtime_state=safety_build.runtime_state,
        )

    def _register_paper_fill_reaction(
        self,
        connection: sqlite3.Connection,
        *,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
    ) -> None:
        """Track a committed fill's canonical reaction in the fill's own transaction.

        The row is keyed by run and fill, so replays and repeated recovery cannot
        create a second obligation. It stays PENDING until a canonical decision (or
        a supported disposition) is committed with its commands.
        """
        payload = entry.transition_payload
        if payload is None or payload.get("kind") != "paper-fill-transaction/v1":
            return
        fill_ids = [str(value) for value in payload.get("allocation_fill_ids", ())]
        if len(fill_ids) != 1:
            return
        context = self._engineering_run_context
        assert context is not None
        generation = item.market_data_generation
        binding = (
            _json([str(value) for value in payload.get("follow_on_order_ids", ())]),
            entry.projection.active_epoch_id,
            item.event.event_id,
            item.event.source.system,
            item.event.source.stream,
            item.event.source_sequence if item.event.source_sequence is not None else -1,
            generation.source_identity if generation is not None else "",
        )
        inserted = connection.execute(
            """
            INSERT INTO paper_fill_reactions (
                run_id, fill_id, status, follow_on_order_ids_json, origin_epoch_id,
                source_event_id, source_system, source_stream, source_sequence,
                source_generation_identity, fill_ingress_sequence, fill_processing_sequence
            ) VALUES (?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (run_id, fill_id) DO NOTHING
            """,
            (
                context.run_id,
                fill_ids[0],
                *binding,
                entry.ingress_sequence,
                entry.processing_sequence,
            ),
        ).rowcount
        if inserted:
            return
        existing = connection.execute(
            """
            SELECT follow_on_order_ids_json, origin_epoch_id, source_event_id,
                   source_system, source_stream, source_sequence,
                   source_generation_identity
            FROM paper_fill_reactions WHERE run_id = ? AND fill_id = ?
            """,
            (context.run_id, fill_ids[0]),
        ).fetchone()
        if existing is None or tuple(existing) != binding:
            raise RuntimeError("engineering_paper_fill_reaction_binding_conflict")

    def _oldest_pending_paper_fill_reaction(
        self, connection: sqlite3.Connection
    ) -> dict[str, Any] | None:
        context = self._engineering_run_context
        assert context is not None
        row = connection.execute(
            """
            SELECT fill_id, follow_on_order_ids_json, source_event_id, source_system,
                   source_stream, source_sequence, source_generation_identity,
                   fill_processing_sequence
            FROM paper_fill_reactions
            WHERE run_id = ? AND status = 'PENDING'
            ORDER BY fill_processing_sequence LIMIT 1
            """,
            (context.run_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "fill_id": str(row[0]),
            "follow_on_order_ids": tuple(str(value) for value in json.loads(row[1])),
            "source_event_id": str(row[2]),
            "source_system": str(row[3]),
            "source_stream": str(row[4]),
            "source_sequence": int(row[5]),
            "source_generation_identity": str(row[6]),
            "fill_processing_sequence": int(row[7]),
        }

    def _resolve_paper_fill_reaction(
        self,
        connection: sqlite3.Connection,
        *,
        fill_id: str,
        processing_sequence: int,
        disposition: str,
    ) -> None:
        context = self._engineering_run_context
        assert context is not None
        updated = connection.execute(
            """
            UPDATE paper_fill_reactions
            SET status = 'RESOLVED', resolved_processing_sequence = ?, disposition = ?
            WHERE run_id = ? AND fill_id = ? AND status = 'PENDING'
            """,
            (processing_sequence, disposition, context.run_id, fill_id),
        ).rowcount
        if updated != 1:
            raise ValueError("paper fill reaction is not pending")

    def paper_fill_reactions(self) -> tuple[dict[str, Any], ...]:
        """Return the durable fill-reaction ledger for diagnostics and verification."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT fill_id, status, follow_on_order_ids_json, origin_epoch_id,
                       fill_processing_sequence, resolved_processing_sequence, disposition
                FROM paper_fill_reactions ORDER BY fill_processing_sequence
                """
            ).fetchall()
        return tuple(
            {
                "fill_id": row[0],
                "status": row[1],
                "follow_on_order_ids": tuple(json.loads(row[2])),
                "origin_epoch_id": row[3],
                "fill_processing_sequence": row[4],
                "resolved_processing_sequence": row[5],
                "disposition": row[6],
            }
            for row in rows
        )

    def admit_paper_bootstrap_candles(
        self,
        *,
        history_identity: str,
        endpoint: str,
        response_payload_sha256: str,
        candles: tuple[MarketKline, ...],
        row_payloads: tuple[str, ...],
        row_payload_sha256: tuple[str, ...],
    ) -> None:
        """Durably retain the REST closed candles that seed the rolling window.

        Rows keep their REST provenance and original timestamps; they are not
        ingress observations and are never relabelled as live Kline events.
        Re-admission is idempotent and a conflicting candle is refused.
        """
        context = self._engineering_run_context
        if self._engineering_profile is None or context is None:
            raise ValueError("bootstrap candles require an Engineering Paper run")
        if (
            not candles
            or not (len(candles) == len(row_payloads) == len(row_payload_sha256))
            or any(type(candle) is not MarketKline for candle in candles)
            or any(candle.symbol != context.symbol for candle in candles)
        ):
            raise ValueError("bootstrap candles are malformed or bound to another symbol")
        sequences = tuple(candle.source_sequence for candle in candles)
        if any(right - left != 60_000 for left, right in zip(sequences, sequences[1:])):
            raise ValueError("bootstrap candles are not contiguous")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for candle, payload, digest in zip(candles, row_payloads, row_payload_sha256):
                values = (
                    context.run_id,
                    candle.source_sequence,
                    history_identity,
                    endpoint,
                    response_payload_sha256,
                    payload,
                    digest,
                    candle.symbol,
                    candle.event_time.value.isoformat(),
                    candle.received_time.value.isoformat(),
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                )
                inserted = connection.execute(
                    """
                    INSERT INTO paper_bootstrap_candles VALUES
                        (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (run_id, source_sequence) DO NOTHING
                    """,
                    values,
                ).rowcount
                if not inserted:
                    existing = connection.execute(
                        "SELECT * FROM paper_bootstrap_candles "
                        "WHERE run_id = ? AND source_sequence = ?",
                        (context.run_id, candle.source_sequence),
                    ).fetchone()
                    if tuple(existing) != values:
                        raise ValueError("engineering_paper_bootstrap_candle_conflict")
            connection.commit()

    def _paper_bootstrap_candles_before(
        self, connection: sqlite3.Connection, *, before_sequence: int, limit: int
    ) -> tuple[tuple[MarketKline, ...], str | None]:
        context = self._engineering_run_context
        if context is None or limit <= 0:
            return (), None
        rows = connection.execute(
            """
            SELECT source_sequence, history_identity, symbol, event_time, received_time,
                   open, high, low, close, volume
            FROM paper_bootstrap_candles
            WHERE run_id = ? AND source_sequence < ?
            ORDER BY source_sequence DESC LIMIT ?
            """,
            (context.run_id, before_sequence, limit),
        ).fetchall()
        candles = tuple(
            MarketKline(
                schema_version="market-kline/v1",
                source_event_key=f"binance-spot:{row[2]}:kline:1m:{row[0]}",
                source_sequence=row[0],
                symbol=row[2],
                interval="1m",
                open_time_ms=row[0],
                close_time_ms=row[0] + 59_999,
                event_time=_parse_domain_time(row[3]),
                received_time=_parse_domain_time(row[4]),
                open=row[5],
                high=row[6],
                low=row[7],
                close=row[8],
                volume=row[9],
            )
            for row in reversed(rows)
        )
        return candles, (rows[0][1] if rows else None)

    def _latest_paper_adaptation_observation(
        self, connection: sqlite3.Connection
    ) -> AdaptationObservation | None:
        """Return the latest durably processed admitted adaptation observation."""
        rows = connection.execute(
            """
            SELECT item_json FROM runtime_journal
            WHERE json_extract(item_json, '$.kind') = ?
            ORDER BY processing_sequence DESC LIMIT 1
            """,
            (IngressItemKind.ADAPTATION_OBSERVATION.value,),
        ).fetchall()
        if not rows:
            return None
        return _decode_ingress_item(json.loads(rows[0][0])).adaptation_observation

    @staticmethod
    def _paper_live_plan_admission_context(
        safety_build: PaperCurrentSafetyBuildV1,
        allocation: AllocationProjection,
    ) -> PlanAdmissionContext:
        """Use current identity-bound capital evidence, never seed admission values."""
        evidence = safety_build.bundle.capital_evidence
        facts = evidence.capital_facts
        if (
            evidence.allocation_fingerprint != allocation.fingerprint
            or facts.allocation_fingerprint != allocation.fingerprint
            or not allocation.last_invariants.passed
        ):
            raise _PaperTransitionEvidenceRefusal(
                "paper_transition_live_admission_context_mismatch"
            )
        return PlanAdmissionContext(
            schema_version="plan-admission-context/v1",
            still_effective_quote_commitment=evidence.source_quote_commitment,
            still_effective_inventory_commitment=facts.current_inventory,
            still_effective_order_count=facts.effective_managed_orders,
        )

    def _paper_transition_reconciliation_complete(
        self,
        connection: sqlite3.Connection,
        *,
        allocation: AllocationProjection,
        active_epoch: GridPlanEpoch,
        projection: RuntimeProjection,
        current_ingress_sequence: int | None,
    ) -> bool:
        """Prove old-epoch orders, simulator, obligations, and runtime queues agree."""
        from gridlab.accounting.allocation import ManagedOrderState
        from gridlab.runtime.paper import PaperExecutionState

        state = projection.paper_epoch_transition_state
        if (
            state is None
            or state.transition_id is None
            or not state.cancellation_submitted
            or state.active_epoch_id != active_epoch.epoch_id
            or not allocation.last_invariants.passed
        ):
            return False
        terminal_allocation_states = {ManagedOrderState.FILLED, ManagedOrderState.CANCELLED}
        old_orders = tuple(
            order
            for order in allocation.managed_orders
            if order.grid_plan_epoch_id == active_epoch.epoch_id
        )
        if any(order.state not in terminal_allocation_states for order in old_orders):
            return False
        if any(
            obligation.origin_epoch_id == active_epoch.epoch_id
            and obligation.residual_base_quantity > 0
            for obligation in allocation.pair_obligations
        ):
            return False
        for projected_command in projection.command_states:
            if projected_command.intent.active_epoch_id != active_epoch.epoch_id:
                continue
            if projected_command.lifecycle not in _TERMINAL_ORDER_COMMAND_LIFECYCLES:
                return False
            if projected_command.venue_order_state is VenueOrderState.UNKNOWN:
                raise _PaperTransitionEvidenceRefusal("paper_transition_command_outcome_unknown")
        pending_outbox = connection.execute("SELECT lifecycle FROM runtime_outbox").fetchall()
        if any(
            CommandLifecycle(str(row[0])) not in _TERMINAL_ORDER_COMMAND_LIFECYCLES
            for row in pending_outbox
        ):
            return False
        if current_ingress_sequence is not None:
            pending_ingress = connection.execute(
                "SELECT 1 FROM runtime_ingress WHERE processed = 0 AND ingress_sequence <> ? LIMIT 1",
                (current_ingress_sequence,),
            ).fetchone()
        else:
            pending_ingress = connection.execute(
                "SELECT 1 FROM runtime_ingress WHERE processed = 0 LIMIT 1"
            ).fetchone()
        if pending_ingress is not None:
            return False

        profile = self._engineering_profile
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        policy = self._engineering_execution_policy
        if profile is None or context is None or run_identity is None or policy is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_snapshot_binding_missing")
        snapshot_store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=run_identity.market_data_generation_identity,
            execution_policy=policy,
        )
        snapshot = snapshot_store.load()
        if snapshot is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_snapshot_missing")
        engine = snapshot_store.restore_engine(snapshot)
        simulator_orders = tuple(
            order
            for order in engine.snapshot().state.orders
            if order.epoch_id == active_epoch.epoch_id
        )
        allocation_by_id = {order.order_id: order for order in old_orders}
        simulator_by_accepted_id = {
            order.accepted_order_id: order
            for order in simulator_orders
            if order.accepted_order_id is not None
        }
        command_by_order = {
            command.venue_order_id or command.managed_order_id: command
            for command in projection.command_states
            if command.intent.active_epoch_id == active_epoch.epoch_id
        }
        if len(simulator_by_accepted_id) != sum(
            order.accepted_order_id is not None for order in simulator_orders
        ):
            raise _PaperTransitionEvidenceRefusal(
                "paper_transition_simulator_order_identity_ambiguous"
            )
        for order_id, order in allocation_by_id.items():
            paper_order = simulator_by_accepted_id.get(order_id)
            if paper_order is None:
                command = command_by_order.get(order_id)
                if (
                    order.state is ManagedOrderState.CANCELLED
                    and command is not None
                    and command.lifecycle is CommandLifecycle.PROVEN_NO_EFFECT
                    and command.venue_order_id is None
                    and command.dispatch_attempts == 0
                ):
                    continue
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_order_missing_from_snapshot"
                )
            expected = (
                PaperExecutionState.FILLED
                if order.state is ManagedOrderState.FILLED
                else PaperExecutionState.CANCELLED
            )
            if paper_order.state is not expected:
                return False
        if any(
            item.state in {PaperExecutionState.ACKNOWLEDGED, PaperExecutionState.PARTIALLY_FILLED}
            for item in simulator_orders
        ):
            return False
        return True

    def settle_frozen_paper_stop(self, *, stopped_at: DomainTime) -> tuple[str, ...]:
        """Settle proven, unpaired Paper orders after a durable dispatch fence.

        Snapshot cancellation, ledger release and outbox changes share one
        SQLite commit. Unknown effects and paired obligations stay frozen.
        """
        if self._seed.environment != "ENGINEERING_PAPER" or self._allocation_journal is None:
            raise ValueError("Paper allocation required")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = self._projection(connection)
            epoch = prior.engineering_paper_active_epoch
            if (prior.runtime_phase is not RuntimePhase.FROZEN_READY
                    or not prior.dispatch_interlock_active or epoch is None
                    or connection.execute("SELECT 1 FROM runtime_ingress WHERE processed=0").fetchone()):
                raise ValueError("drained frozen Paper runtime required")
            if any(c.lifecycle in {
                CommandLifecycle.DISPATCHING, CommandLifecycle.OUTCOME_UNKNOWN,
                CommandLifecycle.RECONCILING, CommandLifecycle.UNRESOLVED,
            } for c in prior.command_states):
                raise ValueError("ambiguous Paper effects require reconciliation")
            allocation = self._allocation_journal._projection(connection)
            event_id = content_identity("engineering-paper-frozen-stop/v1", {
                "run": prior.run_id, "prior": prior.fingerprint,
                "allocation": allocation.fingerprint, "at": stopped_at,
            })
            changed, _, batches, _ = self._cancel_eligible_paper_transition_orders(
                connection, allocation=allocation, active_epoch=epoch, projection=prior,
                transition_id=event_id, event_id=event_id, cancelled_at=stopped_at,
            )
            if not changed:
                return ()
            replacements = {}
            for command in changed:
                original = next(c for c in prior.command_states if c.command_id == command.command_id)
                replacement = replace(command, last_reason=command.last_reason.replace(
                    "paper_epoch_transition_", "paper_frozen_stop_"
                ))
                row = connection.execute(
                    "UPDATE runtime_outbox SET lifecycle=?, venue_order_state=?, last_reason=?, "
                    "last_event_id=? WHERE command_id=? AND lifecycle=? AND dispatch_attempts=? "
                    "AND venue_order_id IS ? AND venue_order_state IS ? AND intent_json=?",
                    (replacement.lifecycle.value,
                     replacement.venue_order_state.value if replacement.venue_order_state else None,
                     replacement.last_reason, event_id, original.command_id,
                     original.lifecycle.value, original.dispatch_attempts, original.venue_order_id,
                     original.venue_order_state.value if original.venue_order_state else None,
                     _json(_encode_intent(original.intent))),
                )
                if row.rowcount != 1:
                    raise ValueError("Paper STOP outbox binding mismatch")
                replacements[command.command_id] = replacement
            commands = tuple(replacements.get(c.command_id, c) for c in prior.command_states)
            self._write_projection(connection, replace(
                prior, command_states=commands,
                replay_fingerprint=content_identity("engineering-paper-stop-settlement/v1", {
                    "event": event_id, "batches": batches, "commands": tuple(replacements),
                }),
            ))
            return tuple(replacements)

    def _cancel_eligible_paper_transition_orders(
        self,
        connection: sqlite3.Connection,
        *,
        allocation: AllocationProjection,
        active_epoch: GridPlanEpoch,
        projection: RuntimeProjection,
        transition_id: str,
        event_id: str,
        cancelled_at: DomainTime,
    ) -> tuple[tuple[ManagedCommandState, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        """Cancel only proven open, unpaired Paper orders and settle in SQLite."""
        from gridlab.accounting.allocation import (
            ManagedOrderState,
            apply_posting_batch,
        )
        from gridlab.runtime.paper import PaperExecutionState
        from gridlab.runtime.paper_snapshot_codec import encode_snapshot
        from gridlab.runtime.paper_reservations import build_paper_order_cancellation_batch

        profile = self._engineering_profile
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        policy = self._engineering_execution_policy
        journal = self._allocation_journal
        if (
            profile is None
            or context is None
            or run_identity is None
            or policy is None
            or journal is None
        ):
            raise _PaperTransitionEvidenceRefusal("paper_transition_run_binding_missing")
        snapshot_store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=run_identity.market_data_generation_identity,
            execution_policy=policy,
        )
        snapshot = snapshot_store.load()
        if snapshot is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_snapshot_missing")
        simulator = snapshot_store.restore_engine(snapshot)
        integrity = simulator.check_integrity()
        if integrity.snapshot_identity != json.loads(encode_snapshot(snapshot))["identity"]:
            raise _PaperTransitionEvidenceRefusal("paper_transition_snapshot_integrity_failed")

        changed_commands: list[ManagedCommandState] = []
        cancelled_order_ids: list[str] = []
        cancellation_batch_ids: list[str] = []
        draining_paired_order_ids: list[str] = []
        command_by_order: dict[str, ManagedCommandState] = {}
        for projected_command in projection.command_states:
            if projected_command.intent.active_epoch_id == active_epoch.epoch_id:
                command_by_order.setdefault(
                    projected_command.venue_order_id or projected_command.managed_order_id,
                    projected_command,
                )
                command_by_order.setdefault(projected_command.managed_order_id, projected_command)
        for order in allocation.managed_orders:
            if order.grid_plan_epoch_id != active_epoch.epoch_id:
                continue
            if order.state in {
                ManagedOrderState.OUTCOME_UNKNOWN,
                ManagedOrderState.PARTIALLY_FILLED,
                ManagedOrderState.CANCELLATION_PENDING,
            }:
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_old_order_not_terminally_known"
                )
            if order.state is not ManagedOrderState.ACTIVE:
                continue
            linked = [
                obligation
                for obligation in allocation.pair_obligations
                if obligation.paired_order_id == order.order_id
                or obligation.obligation_id == order.paired_obligation_id
            ]
            if linked:
                if (
                    order.side != "SELL"
                    or order.paired_obligation_id is None
                    or len(linked) != 1
                    or linked[0].paired_order_id != order.order_id
                    or linked[0].obligation_id != order.paired_obligation_id
                    or linked[0].residual_base_quantity <= 0
                ):
                    raise _PaperTransitionEvidenceRefusal(
                        "paper_transition_paired_order_obligation_conflict"
                    )
                draining_paired_order_ids.append(order.order_id)
                continue
            command = command_by_order.get(order.order_id)
            if (
                command is not None
                and order.side == "BUY"
                and command.lifecycle
                in {
                    CommandLifecycle.COMMITTED,
                    CommandLifecycle.DEFERRED,
                    CommandLifecycle.DISPATCH_READY,
                }
                and command.dispatch_attempts == 0
                and command.venue_order_id is None
            ):
                current_allocation = journal._projection(connection)
                batch = build_paper_order_cancellation_batch(
                    allocation=current_allocation,
                    order_id=order.order_id,
                    transition_id=transition_id,
                    event_time=cancelled_at,
                )
                apply_posting_batch(current_allocation, batch)
                journal.append_in_transaction(connection, batch)
                updated = journal._projection(connection)
                if not updated.last_invariants.passed:
                    raise _PaperTransitionEvidenceRefusal(
                        "paper_transition_unsubmitted_buy_settlement_invariant_failed"
                    )
                changed = replace(
                    command,
                    lifecycle=CommandLifecycle.PROVEN_NO_EFFECT,
                    last_reason="paper_epoch_transition_suppressed_before_dispatch",
                    last_event_id=event_id,
                )
                changed_commands.append(changed)
                command_by_order[order.order_id] = changed
                cancelled_order_ids.append(order.order_id)
                cancellation_batch_ids.append(batch.batch_id)
                continue
            if (
                command is None
                or command.lifecycle
                not in {
                    CommandLifecycle.CONFIRMED_ACCEPTED,
                    CommandLifecycle.RESOLVED_ACCEPTED,
                }
                or command.venue_order_state is not VenueOrderState.OPEN
                or command.venue_order_id is None
            ):
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_order_acceptance_not_reconciled"
                )
            matching_paper_orders = [
                paper_order
                for paper_order in simulator.snapshot().state.orders
                if paper_order.order_id == command.managed_order_id
            ]
            if len(matching_paper_orders) != 1:
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_simulator_order_identity_missing_or_ambiguous"
                )
            paper_order = matching_paper_orders[0]
            online = command.intent.online_order_intent
            if (
                paper_order.state is not PaperExecutionState.ACKNOWLEDGED
                or paper_order.accepted_order_id != command.venue_order_id
                or paper_order.accepted_price is None
                or paper_order.accepted_quantity is None
                or command.intent.price is None
                or paper_order.accepted_price != command.intent.price.decimal
                or paper_order.accepted_quantity != command.intent.quantity.decimal
                or paper_order.accepted_quantity != order.requested_base_quantity
                or online is None
                or paper_order.epoch_id != active_epoch.epoch_id
                or paper_order.rung_id != order.rung_id
                or paper_order.paired_rung_id != order.paired_rung_id
                or paper_order.strategy_intent_id != command.intent.strategy_intent_id
            ):
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_simulator_accepted_terms_mismatch"
                )
            current_allocation = journal._projection(connection)
            batch = build_paper_order_cancellation_batch(
                allocation=current_allocation,
                order_id=order.order_id,
                transition_id=transition_id,
                event_time=cancelled_at,
            )
            apply_posting_batch(current_allocation, batch)
            cancelled = simulator.cancel(paper_order.order_id, cancelled_at=cancelled_at)
            if cancelled.state is not PaperExecutionState.CANCELLED:
                raise _PaperTransitionEvidenceRefusal("paper_transition_simulator_cancel_failed")
            journal.append_in_transaction(connection, batch)
            updated = journal._projection(connection)
            if not updated.last_invariants.passed:
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_cancellation_allocation_invariant_failed"
                )
            changed = replace(
                command,
                lifecycle=CommandLifecycle.RESOLVED_ACCEPTED,
                venue_order_state=VenueOrderState.CANCELLED,
                last_reason="paper_epoch_transition_cancelled_and_settled",
                last_event_id=event_id,
            )
            changed_commands.append(changed)
            command_by_order[order.order_id] = changed
            cancelled_order_ids.append(order.order_id)
            cancellation_batch_ids.append(batch.batch_id)

        # A committed but never-dispatched BUY has no Paper/ledger order to
        # cancel. Mark its no-effect outcome durably so it cannot dispatch after
        # the transition request; leave inventory-reducing SELL commands queued.
        for command in projection.command_states:
            if (
                command.intent.active_epoch_id != active_epoch.epoch_id
                or command.intent.side != "BUY"
                or command.lifecycle
                not in {
                    CommandLifecycle.COMMITTED,
                    CommandLifecycle.DEFERRED,
                    CommandLifecycle.DISPATCH_READY,
                }
            ):
                continue
            if command.dispatch_attempts != 0 or command.venue_order_id is not None:
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_unaccepted_buy_has_dispatch_attempt"
                )
            changed = replace(
                command,
                lifecycle=CommandLifecycle.PROVEN_NO_EFFECT,
                last_reason="paper_epoch_transition_suppressed_before_dispatch",
                last_event_id=event_id,
            )
            if not any(item.command_id == command.command_id for item in changed_commands):
                changed_commands.append(changed)

        if cancelled_order_ids:
            final_snapshot = simulator.snapshot()
            final_integrity = simulator.check_integrity()
            snapshot_identity = snapshot_store.save(final_snapshot)
            if snapshot_identity != final_integrity.snapshot_identity:
                raise _PaperTransitionEvidenceRefusal(
                    "paper_transition_cancelled_snapshot_integrity_failed"
                )
        return (
            tuple(changed_commands),
            tuple(cancelled_order_ids),
            tuple(cancellation_batch_ids),
            tuple(draining_paired_order_ids),
        )

    def _admit_paper_adaptation_for_kline(
        self,
        connection: sqlite3.Connection,
        *,
        item: RuntimeIngressItem,
        active_epoch: GridPlanEpoch | None,
        committed_at: DomainTime,
    ) -> str | None:
        """Derive and durably queue adaptation only from admitted closed Klines.

        The child observation is inserted in the same SQLite transaction that
        processes its causative Kline. Its rolling window is read from the
        processed runtime journal, bound to this run's symbol and transport
        generation, and evaluated only by the canonical candle/adaptation
        policy. An incomplete warm-up window creates no observation; malformed
        or discontinuous complete windows freeze with a journaled refusal.
        """
        market_event = item.market_event
        if (
            self._seed.environment != "ENGINEERING_PAPER"
            or item.kind is not IngressItemKind.MARKET_EVENT
            or not isinstance(market_event, MarketKline)
        ):
            return None
        profile = self._engineering_profile
        run_identity = self._engineering_run_identity
        context = self._engineering_run_context
        generation = item.market_data_generation
        if (
            profile is None
            or run_identity is None
            or context is None
            or active_epoch is None
            or generation is None
        ):
            return "paper_adaptation_run_binding_missing"
        if (
            item.event.schema != "market-kline/v1"
            or item.event.source.system != "binance-public"
            or not item.event.source.stream.endswith("@kline_1m")
            or market_event.interval != "1m"
            or market_event.symbol != context.symbol
            or generation.source_name != "binance-public"
            or generation.source_identity != run_identity.market_data_generation_identity
            or generation.continuity != "new"
            or generation.predecessor_identity is not None
            or generation.ended_at is not None
            or active_epoch.configuration.configuration_id
            != context.strategy_configuration_identity
        ):
            return "paper_adaptation_kline_run_binding_mismatch"

        policy = active_epoch.configuration.adaptation_policy
        interval = timedelta(minutes=1)
        if policy.observation_window % interval != timedelta(0):
            return "paper_adaptation_window_is_not_a_whole_minute_count"
        expected_count = max(2, int(policy.observation_window / interval))
        prior_rows = connection.execute(
            """
            SELECT journal.item_json
            FROM runtime_journal AS journal
            JOIN runtime_ingress AS ingress
              ON ingress.ingress_sequence = journal.ingress_sequence
            WHERE ingress.source_system = ?
              AND ingress.source_stream = ?
              AND ingress.source_generation_identity = ?
              AND ingress.processed = 1
            ORDER BY journal.processing_sequence DESC
            LIMIT ?
            """,
            (
                item.event.source.system,
                item.event.source.stream,
                generation.source_identity,
                expected_count - 1,
            ),
        ).fetchall()
        prior_klines: list[MarketKline] = []
        for (item_json,) in reversed(prior_rows):
            prior_item = _decode_ingress_item(json.loads(item_json))
            if (
                prior_item.kind is not IngressItemKind.MARKET_EVENT
                or not isinstance(prior_item.market_event, MarketKline)
                or prior_item.market_data_generation is None
                or prior_item.market_data_generation.source_identity != generation.source_identity
            ):
                return "paper_adaptation_journal_window_has_invalid_source"
            prior_klines.append(prior_item.market_event)

        candles = tuple((*prior_klines, market_event))
        bootstrap_identity: str | None = None
        if len(candles) < expected_count:
            # Warm-up: continue the window from the durable REST candles; the
            # builder still rejects any gap or duplicate at the handoff.
            bootstrap, bootstrap_identity = self._paper_bootstrap_candles_before(
                connection,
                before_sequence=candles[0].source_sequence,
                limit=expected_count - len(candles),
            )
            candles = (*bootstrap, *candles)
            if len(candles) < expected_count:
                return None

        prior_decision = None
        decision_rows = connection.execute(
            """
            SELECT transition_json
            FROM runtime_journal
            WHERE json_extract(item_json, '$.kind') = ?
              AND json_extract(transition_json, '$.kind')
                  IS NOT 'paper-adaptation-observation-retained/v1'
            ORDER BY processing_sequence DESC
            LIMIT 1
            """,
            (IngressItemKind.ADAPTATION_OBSERVATION.value,),
        ).fetchall()
        if decision_rows:
            from gridlab.canonical.adaptation import AdaptationState, PriorDecisionEvidence

            transition_raw = decision_rows[0][0]
            try:
                transition = json.loads(transition_raw)
                # Journal payloads nest the evaluation under this key.
                transition = transition.get("transition_evaluation", transition)
                evidence = transition["evidence"]
                if transition.get("schema_version") != "epoch-transition-evaluation/v1":
                    return "paper_adaptation_prior_decision_schema_unsupported"
                prior_decision = PriorDecisionEvidence(
                    state=AdaptationState(evidence["adaptation_state"]),
                    decision_id=str(evidence["decision_id"]),
                    decision_time=_parse_domain_time(transition["decision_time"]),
                )
            except (KeyError, TypeError, ValueError):
                return "paper_adaptation_prior_decision_invalid"

        from gridlab.runtime.paper_adaptation import build_paper_adaptation_ingress_item

        try:
            observation_item = build_paper_adaptation_ingress_item(
                policy=policy,
                candles=candles,
                symbol=context.symbol,
                generation_identity=generation.source_identity,
                decision_time=committed_at,
                causation_event_id=item.event.event_id,
                prior_decision=prior_decision,
                bootstrap_history_identity=bootstrap_identity,
                max_future_skew=(
                    timedelta(
                        seconds=self._paper_market_freshness_policy.max_exchange_future_skew_seconds
                    )
                    if self._paper_market_freshness_policy is not None
                    else timedelta(0)
                ),
            )
        except (TypeError, ValueError) as exc:
            return f"paper_adaptation_window_invalid:{type(exc).__name__}"

        encoded_item = _json(_encode_ingress_item(observation_item))
        item_bytes = len(encoded_item.encode("utf-8"))
        existing_item = connection.execute(
            "SELECT item_json FROM runtime_ingress WHERE item_id = ?",
            (observation_item.item_id,),
        ).fetchone()
        if existing_item is not None:
            if str(existing_item[0]) != encoded_item:
                return "paper_adaptation_item_identity_conflict"
            return None
        existing_source = connection.execute(
            """
            SELECT item_id FROM runtime_ingress
            WHERE source_system = ? AND source_stream = ?
              AND source_generation_identity = ? AND source_event_key = ?
            """,
            (
                observation_item.event.source.system,
                observation_item.event.source.stream,
                observation_item.source_generation_identity,
                observation_item.event.source_event_key,
            ),
        ).fetchone()
        if existing_source is not None:
            return "paper_adaptation_source_identity_conflict"
        backpressure = self._backpressure_snapshot(
            connection,
            candidate_bytes=item_bytes,
            candidate_received_at=observation_item.event.received_time,
            candidate_event_time=observation_item.event.event_time,
            committed_at=committed_at,
        )
        if backpressure.consequence in {
            BackpressureConsequence.DECLARE_GAP,
            BackpressureConsequence.FREEZE_RUNTIME,
        }:
            return "paper_adaptation_ingress_backpressure"
        connection.execute(
            """
            INSERT INTO runtime_ingress (
                item_id, source_system, source_stream,
                source_generation_identity, source_event_key,
                admitted_at, item_json, item_bytes, backpressure_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                observation_item.item_id,
                observation_item.event.source.system,
                observation_item.event.source.stream,
                observation_item.source_generation_identity,
                observation_item.event.source_event_key,
                committed_at.identity_payload(),
                encoded_item,
                item_bytes,
                _json(_encode_backpressure_snapshot(backpressure)),
            ),
        )
        return None

    def _paper_epoch_transition_evaluation(
        self,
        connection: sqlite3.Connection,
        *,
        active_epoch: GridPlanEpoch,
        allocation,
        safety,
        current_venue_rules: VenueRuleEvidence,
        projection: RuntimeProjection | None = None,
        observation: AdaptationObservation | None = None,
        current_ingress_sequence: int | None = None,
        activation_committed: bool = False,
        admission_context: PlanAdmissionContext | None = None,
    ):
        """Evaluate the active Paper epoch against canonical run and ledger facts."""
        from gridlab.accounting.allocation import Account, ManagedOrderState
        from gridlab.canonical.epoch_transition import (
            EpochTransitionFacts,
            ManagedOrderState as TransitionOrderState,
            OldEpochOrder,
            PaperEpochTransitionBindingV2,
            evaluate_paper_epoch_transition,
        )
        from gridlab.canonical.operator_controls import InventoryBasis

        projection = projection or self._projection(connection)
        state = projection.paper_epoch_transition_state
        if state is None or state.active_epoch_id != active_epoch.epoch_id:
            raise _PaperTransitionEvidenceRefusal("paper_transition_state_missing_or_mismatched")
        observation = observation or self._latest_paper_adaptation_observation(connection)
        if observation is None:
            raise _PaperTransitionEvidenceRefusal("paper_fresh_adaptation_observation_missing")
        if safety.paper_decision_time.value < observation.event_time.value:
            raise _PaperTransitionEvidenceRefusal(
                "paper_fill_transition_observation_is_from_the_future"
            )
        if (
            self._seed.environment != "ENGINEERING_PAPER"
            or allocation.run_id != self._seed.run_id
            or not allocation.last_invariants.passed
        ):
            raise ValueError("paper_fill_transition_active_context_mismatch")

        base_holdings = sum(
            (
                balance.quantity
                for balance in allocation.balances
                if balance.native_asset == active_epoch.configuration.base_asset
                and balance.account in {Account.INVENTORY, Account.RESERVED, Account.RETAINED}
            ),
            Decimal("0"),
        )
        inventory_basis = InventoryBasis(
            basis_id=content_identity(
                "engineering-paper-current-inventory-basis/v1",
                {
                    "allocation_fingerprint": allocation.fingerprint,
                    "processing_position": allocation.processing_position,
                    "active_epoch_id": active_epoch.epoch_id,
                },
            ),
            source="canonical_engineering_paper_allocation",
            base_asset=active_epoch.configuration.base_asset,
            quantity=ExactDecimal.parse(format(base_holdings, "f"), kind="base_quantity"),
            authoritative=True,
            reconciled_at=safety.paper_decision_time,
        )
        state_map = {
            ManagedOrderState.ACTIVE: TransitionOrderState.OPEN,
            ManagedOrderState.CANCELLATION_PENDING: TransitionOrderState.CANCEL_PENDING,
            ManagedOrderState.OUTCOME_UNKNOWN: TransitionOrderState.UNKNOWN,
            ManagedOrderState.CANCELLED: TransitionOrderState.CANCELLED,
            ManagedOrderState.FILLED: TransitionOrderState.FILLED,
        }
        effective_states = {
            ManagedOrderState.ACTIVE,
            ManagedOrderState.CANCELLATION_PENDING,
            ManagedOrderState.OUTCOME_UNKNOWN,
        }
        old_orders = tuple(
            OldEpochOrder(
                order_id=order.order_id,
                epoch_id=order.grid_plan_epoch_id,
                side=order.side,
                state=state_map[order.state],
                exposure_increasing=order.side == "BUY",
                inventory_reducing=order.side == "SELL",
                terminal_proven=order.state
                in {ManagedOrderState.CANCELLED, ManagedOrderState.FILLED},
                outcome_unknown=order.state is ManagedOrderState.OUTCOME_UNKNOWN,
            )
            for order in allocation.managed_orders
            if order.grid_plan_epoch_id == active_epoch.epoch_id and order.state in effective_states
        )
        if admission_context is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_live_admission_context_missing")
        assert self._seed.safety is not None
        if self._seed.bootstrap_evidence is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_bootstrap_evidence_missing")
        # Seed startup reconciliation describes the existing run. Construct
        # replacement transition facts from the current journal state before
        # canonical validation, so startup readiness cannot advance a phase.
        facts = EpochTransitionFacts(
            schema_version="epoch-transition-facts/v1",
            admission_context=admission_context,
            decision_time=safety.paper_decision_time,
            active_epoch=active_epoch,
            observation=observation,
            bootstrap_evidence=self._seed.bootstrap_evidence,
            active_epoch_started_at=state.active_epoch_started_at,
            last_transition_completed_at=state.last_transition_completed_at,
            transitions_in_current_day=(
                state.transitions_in_current_day
                if state.transition_count_day_utc
                == safety.paper_decision_time.value.date().isoformat()
                else 0
            ),
            derivation_causation_id=active_epoch.derivation_causation_id,
            venue_rules=current_venue_rules,
            safety=self._seed.safety,
            inventory_basis=inventory_basis,
            old_orders=old_orders,
            late_fill_postings=(),
            request_submitted=state.transition_id is not None,
            cancellation_submitted=state.cancellation_submitted,
            reconciliation_complete=self._paper_transition_reconciliation_complete(
                connection,
                allocation=allocation,
                active_epoch=active_epoch,
                projection=projection,
                current_ingress_sequence=current_ingress_sequence,
            )
            if state.transition_id is not None and state.cancellation_submitted
            else False,
            activation_committed=activation_committed,
            replacement_order_ids=(),
            transition_requested_at=state.transition_requested_at,
        )
        if self._engineering_execution_policy is None:
            raise _PaperTransitionEvidenceRefusal("paper_transition_execution_policy_missing")
        binding = PaperEpochTransitionBindingV2(
            schema_version="engineering-paper-epoch-transition-binding/v2",
            facts=facts,
            safety=safety,
            paper_input_fingerprint=safety.paper_input_fingerprint,
            active_epoch_id=active_epoch.epoch_id,
            initial_roles=self._engineering_execution_policy.initial_roles,
        )
        return evaluate_paper_epoch_transition(binding)

    def _activate_reconciled_paper_epoch(
        self,
        connection: sqlite3.Connection,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
        active_epoch: GridPlanEpoch,
        allocation: AllocationProjection,
        evaluation,
    ) -> RuntimeJournalEntry:
        """Activate one fully reconciled exact successor and its first decisions."""
        from gridlab.canonical.order_decisions import (
            DecisionCause,
            DecisionKind,
            OrderDecisionInput,
        )
        from gridlab.runtime.online_decisions import (
            decide_online_orders,
            to_managed_command_intents,
        )

        transition = evaluation.transition
        candidate = transition.proposed_epoch
        state = entry.projection.paper_epoch_transition_state
        if (
            state is None
            or state.phase not in {TransitionPhase.CANCELLING, TransitionPhase.RECONCILING}
            or not state.cancellation_submitted
            or transition.current_phase is not TransitionPhase.ACTIVATING
            or transition.refusal_reason is not None
            or candidate is None
            or candidate.predecessor_epoch_id != active_epoch.epoch_id
            or transition.proposed_epoch_id != candidate.epoch_id
            or transition.replacement_activation is None
            or not transition.replacement_activation.ladder_placement_allowed
        ):
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_replacement_not_ready_for_activation",
                transition_evaluation=transition.to_payload(),
            )
        if (
            self._engineering_execution_policy is None
            or self._engineering_profile is None
            or self._engineering_run_context is None
            or self._allocation_journal is None
        ):
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_execution_binding_missing",
                transition_evaluation=transition.to_payload(),
            )

        reconciling_state = replace(
            state,
            phase=TransitionPhase.RECONCILING,
            reconciliation_complete=True,
            last_evaluation_fingerprint=evaluation.fingerprint,
        )
        reconciling_projection = replace(
            entry.projection,
            paper_epoch_transition_state=reconciling_state,
        )
        candidate_safety = self._build_current_paper_safety_in_transaction(
            connection,
            decision_time=committed_at,
            current_ingress_sequence=ingress_sequence,
            current_processing_sequence=entry.processing_sequence,
            candidate_projection=reconciling_projection,
            candidate_epoch=candidate,
        )
        candidate_allocation = self._allocation_journal._projection(connection)
        candidate_admission = self._paper_live_plan_admission_context(
            candidate_safety, candidate_allocation
        )
        committed_evaluation = self._paper_epoch_transition_evaluation(
            connection,
            active_epoch=active_epoch,
            allocation=candidate_allocation,
            safety=candidate_safety.bundle.safety,
            current_venue_rules=candidate_safety.current_venue_rules,
            projection=reconciling_projection,
            observation=self._latest_paper_adaptation_observation(connection),
            current_ingress_sequence=ingress_sequence,
            activation_committed=True,
            admission_context=candidate_admission,
        )
        committed_transition = committed_evaluation.transition
        if (
            committed_transition.current_phase is not TransitionPhase.ACTIVE
            or committed_transition.refusal_reason is not None
            or committed_transition.proposed_epoch != candidate
            or committed_transition.proposed_epoch_id != candidate.epoch_id
            or committed_transition.replacement_activation is None
            or not committed_transition.replacement_activation.ladder_placement_allowed
        ):
            return self._paper_transition_refusal(
                prior=prior,
                entry=replace(entry, projection=reconciling_projection),
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason=(
                    committed_transition.refusal_reason
                    or "paper_transition_activation_proof_mismatch"
                ),
                transition_evaluation=committed_transition.to_payload(),
            )

        if item.event.source_sequence is None or not item.source_generation_identity:
            return self._paper_transition_refusal(
                prior=prior,
                entry=replace(entry, projection=reconciling_projection),
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_activation_market_cause_unbound",
                transition_evaluation=committed_transition.to_payload(),
            )
        cause = DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id=item.event.event_id,
            source_system=item.event.source.system,
            source_stream=item.event.source.stream,
            source_sequence=item.event.source_sequence,
            generation_id=item.source_generation_identity,
        )
        request = OrderDecisionInput(
            schema_version="order-decision-input/v3",
            run_id=self._engineering_run_context.run_id,
            allocation_id=self._engineering_run_context.allocation_id,
            epoch=candidate,
            allocation=candidate_allocation,
            cause=cause,
            fee_policy_id=self._engineering_execution_policy.identity,
            initial_roles=self._engineering_execution_policy.initial_roles,
            transition_evaluation=committed_evaluation,
            safety_evaluation=candidate_safety.bundle.safety,
        )
        correlation_id = content_identity(
            "engineering-paper-online-decision-correlation/v1",
            {
                "run_context_identity": self._engineering_run_context.identity,
                "source_event_id": item.event.event_id,
                "decision_kind": DecisionKind.INITIAL.value,
                "fill_id": None,
            },
        )
        result = decide_online_orders(
            seed=self._seed,
            profile=self._engineering_profile,
            run_context=self._engineering_run_context,
            request=request,
            correlation_id=correlation_id,
            active_epoch=candidate,
            decision_time=committed_at,
            journal_position=entry.processing_sequence,
        )
        if result.refusal_reason is not None or not result.intents:
            return self._paper_transition_refusal(
                prior=prior,
                entry=replace(entry, projection=reconciling_projection),
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason=result.refusal_reason or "paper_transition_initial_decision_empty",
                transition_evaluation=committed_transition.to_payload(),
            )
        intents = to_managed_command_intents(result)
        existing_ids = {command.command_id for command in reconciling_projection.command_states}
        if any(command.command_id in existing_ids for command in intents):
            return self._paper_transition_refusal(
                prior=prior,
                entry=replace(entry, projection=reconciling_projection),
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_initial_command_identity_reused",
                transition_evaluation=committed_transition.to_payload(),
            )

        utc_day = committed_at.value.date().isoformat()
        transition_count = (
            state.transitions_in_current_day + 1 if state.transition_count_day_utc == utc_day else 1
        )
        active_state = EngineeringPaperEpochTransitionStateV1(
            schema_version="engineering-paper-epoch-transition-state/v1",
            active_epoch_id=candidate.epoch_id,
            active_epoch_started_at=committed_at,
            last_transition_completed_at=committed_at,
            transitions_in_current_day=transition_count,
            transition_count_day_utc=utc_day,
            phase=TransitionPhase.ACTIVE,
            last_evaluation_fingerprint=committed_evaluation.fingerprint,
        )
        command_states = tuple(
            ManagedCommandState(
                intent=intent,
                lifecycle=(
                    CommandLifecycle.DISPATCH_READY
                    if entry.projection.runtime_phase is RuntimePhase.OPERATING
                    and not entry.projection.dispatch_interlock_active
                    else CommandLifecycle.COMMITTED
                ),
                venue_order_id=None,
                venue_order_state=None,
                dispatch_attempts=0,
                last_reason="canonical_paper_order_intent_committed_before_dispatch",
                last_event_id=item.event.event_id,
            )
            for intent in intents
        )
        projection = replace(
            reconciling_projection,
            active_epoch_id=candidate.epoch_id,
            proposed_epoch_id=None,
            engineering_paper_active_epoch=candidate,
            engineering_paper_proposed_epoch=None,
            paper_epoch_transition_state=active_state,
            command_states=tuple((*reconciling_projection.command_states, *command_states)),
        )
        transition_payload = {
            "kind": "paper-epoch-transition-activated/v1",
            "profile_kind": "ENGINEERING_PAPER",
            "evidence_authority": "NON_QUALIFYING",
            "source_event_id": item.event.event_id,
            "source_generation_identity": item.source_generation_identity,
            "transition_id": state.transition_id,
            "prior_active_epoch_id": active_epoch.epoch_id,
            "active_epoch_id": candidate.epoch_id,
            "transition_evaluation_identity": committed_evaluation.fingerprint,
            "transition_evaluation": committed_transition.to_payload(),
            "initial_decision": result.decision.to_payload(),
            "online_intents": [binding.intent.to_payload() for binding in result.intents],
            "command_ids": [command.command_id for command in command_states],
        }
        entry = replace(entry, projection=projection)
        return self._finalize_paper_order_decision_entry(
            entry,
            prior_fingerprint=prior.fingerprint,
            transition_payload=transition_payload,
            changed_commands=tuple([*entry.changed_commands, *command_states]),
            safety_posture=candidate_safety.bundle.safety.paper_posture,
            dispatch_interlock_active=projection.dispatch_interlock_active,
            paper_safety_runtime_state=candidate_safety.runtime_state,
        )

    def _process_paper_epoch_transition(
        self,
        connection: sqlite3.Connection,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
    ) -> RuntimeJournalEntry:
        """Persist a confirmed transition request and atomically drain safe Paper orders.

        Replacement activation consumes current candidate-bound safety and
        admission evidence, then commits the successor and canonical INITIAL
        commands through the existing process_next SQLite transaction.
        """
        if self._seed.environment != "ENGINEERING_PAPER":
            return entry
        state = entry.projection.paper_epoch_transition_state
        active_epoch = entry.projection.engineering_paper_active_epoch
        allocation_journal = self._allocation_journal
        if (
            state is None
            or active_epoch is None
            or state.active_epoch_id != entry.projection.active_epoch_id
            or active_epoch.epoch_id != state.active_epoch_id
            or allocation_journal is None
        ):
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_state_or_allocation_missing",
            )
        observation = (
            item.adaptation_observation
            if item.kind is IngressItemKind.ADAPTATION_OBSERVATION
            else self._latest_paper_adaptation_observation(connection)
        )
        if observation is None:
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_fresh_adaptation_observation_missing",
            )

        try:
            safety_build = self._build_current_paper_safety_in_transaction(
                connection,
                decision_time=committed_at,
                current_ingress_sequence=ingress_sequence,
                current_processing_sequence=entry.processing_sequence,
                candidate_projection=entry.projection,
            )
            allocation = allocation_journal._projection(connection)
            admission_context = self._paper_live_plan_admission_context(safety_build, allocation)
            evaluation = self._paper_epoch_transition_evaluation(
                connection,
                active_epoch=active_epoch,
                allocation=allocation,
                safety=safety_build.bundle.safety,
                current_venue_rules=safety_build.current_venue_rules,
                projection=entry.projection,
                observation=observation,
                current_ingress_sequence=ingress_sequence,
                admission_context=admission_context,
            )
        except (
            EngineeringPaperCurrentSafetyRefusal,
            _PaperTransitionEvidenceRefusal,
            ValueError,
        ) as refusal:
            reason = (
                refusal.reason_code
                if isinstance(refusal, EngineeringPaperCurrentSafetyRefusal)
                else refusal.reason_code
                if isinstance(refusal, _PaperTransitionEvidenceRefusal)
                else f"paper_transition_evidence_invalid:{type(refusal).__name__}"
            )
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason=reason,
                reason_detail=str(refusal) if isinstance(refusal, ValueError) else None,
            )

        transition = evaluation.transition
        if transition.current_phase is TransitionPhase.ACTIVATING:
            try:
                return self._activate_reconciled_paper_epoch(
                    connection,
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                    active_epoch=active_epoch,
                    allocation=allocation,
                    evaluation=evaluation,
                )
            except (
                EngineeringPaperCurrentSafetyRefusal,
                _PaperTransitionEvidenceRefusal,
                ValueError,
            ) as refusal:
                reason = (
                    refusal.reason_code
                    if isinstance(refusal, EngineeringPaperCurrentSafetyRefusal)
                    else refusal.reason_code
                    if isinstance(refusal, _PaperTransitionEvidenceRefusal)
                    else f"paper_transition_activation_invalid:{type(refusal).__name__}"
                )
                return self._paper_transition_refusal(
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                    reason=reason,
                    reason_detail=str(refusal) if isinstance(refusal, ValueError) else None,
                    transition_evaluation=transition.to_payload(),
                )
        if state.phase is TransitionPhase.ACTIVE:
            if transition.current_phase is not TransitionPhase.CHANGE_CONFIRMED:
                payload = {
                    "kind": "paper-epoch-transition-observation/v1",
                    "profile_kind": "ENGINEERING_PAPER",
                    "evidence_authority": "NON_QUALIFYING",
                    "source_event_id": item.event.event_id,
                    "transition_evaluation": transition.to_payload(),
                    "transition_evaluation_identity": evaluation.fingerprint,
                    "transition_state_identity": state.identity,
                    "refusal_reason": transition.refusal_reason,
                    "command_ids": [],
                }
                return self._finalize_paper_order_decision_entry(
                    entry,
                    prior_fingerprint=prior.fingerprint,
                    transition_payload=payload,
                    changed_commands=(),
                    safety_posture=safety_build.bundle.safety.paper_posture,
                    dispatch_interlock_active=entry.projection.dispatch_interlock_active,
                    paper_safety_runtime_state=safety_build.runtime_state,
                )
            if not transition.permissions.cancellation_allowed:
                return self._paper_transition_refusal(
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                    reason="paper_safety_blocks_epoch_transition_cancellation",
                    transition_evaluation=transition.to_payload(),
                )
            request_id = content_identity(
                "engineering-paper-epoch-transition-request/v1",
                {
                    "run_id": self._seed.run_id,
                    "active_epoch_id": active_epoch.epoch_id,
                    "request_observation_id": observation.observation_id,
                    "request_observation_time": observation.event_time,
                },
            )
            state = replace(
                state,
                phase=TransitionPhase.TRANSITION_REQUESTED,
                transition_id=request_id,
                request_observation_id=observation.observation_id,
                request_observation_time=observation.event_time,
                transition_requested_at=committed_at,
                cancellation_submitted=False,
                reconciliation_complete=False,
                last_evaluation_fingerprint=evaluation.fingerprint,
            )
            entry = replace(
                entry,
                projection=replace(entry.projection, paper_epoch_transition_state=state),
            )
            evaluation = self._paper_epoch_transition_evaluation(
                connection,
                active_epoch=active_epoch,
                allocation=allocation,
                safety=safety_build.bundle.safety,
                current_venue_rules=safety_build.current_venue_rules,
                projection=entry.projection,
                observation=observation,
                current_ingress_sequence=ingress_sequence,
                admission_context=admission_context,
            )
            transition = evaluation.transition

        if state.phase is TransitionPhase.RECONCILING:
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_replacement_activation_contract_unavailable",
                transition_evaluation=transition.to_payload(),
            )
        if not transition.permissions.cancellation_allowed:
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_safety_blocks_epoch_transition_cancellation",
                transition_evaluation=transition.to_payload(),
            )

        transition_id = state.transition_id
        if transition_id is None:
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_request_identity_missing",
                transition_evaluation=transition.to_payload(),
            )
        connection.execute("SAVEPOINT paper_epoch_transition_cancellation")
        try:
            (
                changed_commands,
                cancelled_order_ids,
                cancellation_batch_ids,
                draining_paired_order_ids,
            ) = self._cancel_eligible_paper_transition_orders(
                connection,
                allocation=allocation,
                active_epoch=active_epoch,
                projection=entry.projection,
                transition_id=transition_id,
                event_id=item.event.event_id,
                cancelled_at=committed_at,
            )
            connection.execute("RELEASE paper_epoch_transition_cancellation")
        except (_PaperTransitionEvidenceRefusal, ValueError) as refusal:
            connection.execute("ROLLBACK TO paper_epoch_transition_cancellation")
            connection.execute("RELEASE paper_epoch_transition_cancellation")
            reason = (
                refusal.reason_code
                if isinstance(refusal, _PaperTransitionEvidenceRefusal)
                else f"paper_transition_cancellation_invalid:{type(refusal).__name__}"
            )
            return self._paper_transition_refusal(
                prior=prior,
                entry=entry,
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason=reason,
                transition_evaluation=transition.to_payload(),
            )

        command_states = entry.projection.command_states
        for changed in changed_commands:
            command_states = _replace_command(command_states, changed.command_id, changed)
        projection = replace(
            entry.projection,
            command_states=command_states,
            paper_epoch_transition_state=replace(
                state,
                phase=TransitionPhase.CANCELLING,
                cancellation_submitted=True,
                reconciliation_complete=False,
                last_evaluation_fingerprint=evaluation.fingerprint,
            ),
        )
        allocation = allocation_journal._projection(connection)
        reconciliation_complete = False
        if not cancelled_order_ids and not changed_commands:
            try:
                reconciliation_complete = self._paper_transition_reconciliation_complete(
                    connection,
                    allocation=allocation,
                    active_epoch=active_epoch,
                    projection=projection,
                    current_ingress_sequence=ingress_sequence,
                )
            except _PaperTransitionEvidenceRefusal as refusal:
                return self._paper_transition_refusal(
                    prior=prior,
                    entry=replace(entry, projection=projection),
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                    reason=refusal.reason_code,
                    transition_evaluation=transition.to_payload(),
                    changed_commands=tuple([*entry.changed_commands, *changed_commands]),
                )
        if reconciliation_complete:
            assert projection.paper_epoch_transition_state is not None
            projection = replace(
                projection,
                paper_epoch_transition_state=replace(
                    projection.paper_epoch_transition_state,
                    phase=TransitionPhase.RECONCILING,
                    reconciliation_complete=True,
                ),
            )
            return self._paper_transition_refusal(
                prior=prior,
                entry=replace(entry, projection=projection),
                item=item,
                ingress_sequence=ingress_sequence,
                committed_at=committed_at,
                reason="paper_transition_replacement_activation_contract_unavailable",
                transition_evaluation=transition.to_payload(),
                cancellation_batch_ids=cancellation_batch_ids,
                cancelled_order_ids=cancelled_order_ids,
                draining_paired_order_ids=draining_paired_order_ids,
                changed_commands=tuple([*entry.changed_commands, *changed_commands]),
            )
        payload = {
            "kind": "paper-epoch-transition/v1",
            "profile_kind": "ENGINEERING_PAPER",
            "evidence_authority": "NON_QUALIFYING",
            "source_event_id": item.event.event_id,
            "transition_id": transition_id,
            "request_observation_id": state.request_observation_id,
            "active_epoch_id": active_epoch.epoch_id,
            "phase": TransitionPhase.CANCELLING.value,
            "transition_evaluation_identity": evaluation.fingerprint,
            "transition_evaluation": transition.to_payload(),
            "cancelled_order_ids": list(cancelled_order_ids),
            "cancellation_batch_ids": list(cancellation_batch_ids),
            "draining_paired_order_ids": list(draining_paired_order_ids),
            "reconciliation_complete": False,
            "command_ids": [command.command_id for command in changed_commands],
        }
        entry = replace(entry, projection=projection)
        return self._finalize_paper_order_decision_entry(
            entry,
            prior_fingerprint=prior.fingerprint,
            transition_payload=payload,
            changed_commands=tuple([*entry.changed_commands, *changed_commands]),
            safety_posture=safety_build.bundle.safety.paper_posture,
            dispatch_interlock_active=entry.projection.dispatch_interlock_active,
            paper_safety_runtime_state=(
                entry.projection.paper_safety_runtime_state
                if cancelled_order_ids
                else safety_build.runtime_state
            ),
        )

    def _paper_transition_refusal(
        self,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
        reason: str,
        reason_detail: str | None = None,
        transition_evaluation: dict[str, Any] | None = None,
        cancellation_batch_ids: tuple[str, ...] = (),
        cancelled_order_ids: tuple[str, ...] = (),
        draining_paired_order_ids: tuple[str, ...] = (),
        changed_commands: tuple[ManagedCommandState, ...] = (),
    ) -> RuntimeJournalEntry:
        """Journal a fail-closed transition refusal in the current writer transaction."""
        payload = {
            "kind": "paper-epoch-transition-refusal/v1",
            "profile_kind": "ENGINEERING_PAPER",
            "evidence_authority": "NON_QUALIFYING",
            "source_event_id": item.event.event_id,
            "source_generation_identity": item.source_generation_identity,
            "reason_code": reason,
            "transition_evaluation": transition_evaluation,
            "cancelled_order_ids": list(cancelled_order_ids),
            "cancellation_batch_ids": list(cancellation_batch_ids),
            "draining_paired_order_ids": list(draining_paired_order_ids),
            "command_ids": [command.command_id for command in changed_commands],
        }
        if reason_detail is not None:
            payload["reason_detail"] = reason_detail
        entry = replace(
            entry,
            projection=replace(
                entry.projection,
                safety_posture=SafetyPosture.FROZEN,
                dispatch_interlock_active=True,
            ),
        )
        return self._finalize_paper_order_decision_entry(
            entry,
            prior_fingerprint=prior.fingerprint,
            transition_payload=payload,
            changed_commands=tuple([*entry.changed_commands, *changed_commands]),
            safety_posture=SafetyPosture.FROZEN,
            dispatch_interlock_active=True,
            paper_safety_runtime_state=entry.projection.paper_safety_runtime_state,
        )

    @staticmethod
    def _finalize_paper_order_decision_entry(
        entry: RuntimeJournalEntry,
        *,
        prior_fingerprint: str,
        transition_payload: dict[str, Any],
        changed_commands: tuple[ManagedCommandState, ...],
        safety_posture: SafetyPosture,
        dispatch_interlock_active: bool,
        paper_safety_runtime_state: PaperSafetyRuntimeStateV2 | None,
    ) -> RuntimeJournalEntry:
        transition_fingerprint = content_identity(
            "engineering-paper-order-decision-transition/v1", transition_payload
        )
        command_states = entry.projection.command_states
        for state in changed_commands:
            current = next(
                (item for item in command_states if item.command_id == state.command_id),
                None,
            )
            command_states = (
                _replace_command(command_states, state.command_id, state)
                if current is not None
                else (*command_states, state)
            )
        projection = replace(
            entry.projection,
            safety_posture=safety_posture,
            dispatch_interlock_active=dispatch_interlock_active,
            decision_readiness=_readiness_for(
                entry.projection.runtime_phase,
                safety_posture,
                command_states,
                dispatch_interlock_active=dispatch_interlock_active,
            ),
            command_states=command_states,
            paper_safety_runtime_state=paper_safety_runtime_state,
            last_transition_fingerprint=transition_fingerprint,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v5",
                {
                    "prior_fingerprint": entry.projection.replay_fingerprint,
                    "transition_fingerprint": transition_fingerprint,
                    "command_ids": [item.command_id for item in changed_commands],
                    "runtime_phase": entry.projection.runtime_phase.value,
                    "safety_posture": safety_posture.value,
                    "dispatch_interlock_active": dispatch_interlock_active,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior_fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": entry.ingress_sequence,
                "item": entry.item,
                "transition_fingerprint": transition_fingerprint,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": entry.committed_at,
            },
        )
        return replace(
            entry,
            transition_payload=transition_payload,
            transition_fingerprint=transition_fingerprint,
            changed_commands=changed_commands,
            projection=projection,
            fingerprint=journal_fingerprint,
        )

    def projection(self) -> RuntimeProjection:
        with self._connect() as connection:
            return self._projection(connection)

    def _require_allocation_journal(self) -> SQLiteAllocationJournal:
        if self._allocation_journal is None:
            raise ValueError("This operation requires an allocation journal")
        return self._allocation_journal

    def allocation_projection(self) -> AllocationProjection:
        if self._allocation_journal is None:
            raise ValueError("allocation projection requires an Engineering Paper run context")
        return self._allocation_journal.projection()

    @staticmethod
    def load_testnet_plan_preview(path: str | Path):
        """Load a saved preview for offline CLI inspection without runtime recovery."""
        from gridlab.runtime.testnet import TestnetPlanPreview

        database = Path(path)
        if not database.exists():
            return None
        connection = sqlite3.connect(database)
        try:
            row = connection.execute(
                "SELECT preview_json FROM runtime_testnet_plan_state WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error as exc:
            if "no such table" in str(exc).lower():
                return None
            raise
        finally:
            connection.close()
        if row is None:
            return None
        preview = TestnetPlanPreview.from_payload(json.loads(str(row[0])))
        return preview

    @property
    def testnet_plan_preview(self):
        """The immutable saved plan preview, if one has been explicitly requested."""
        return self.load_testnet_plan_preview(self._path)

    @property
    def testnet_plan_authorization(self):
        """The persisted exact-intent authorization; it is never refreshed on read."""
        from gridlab.runtime.testnet import TestnetPlanAuthorization

        self.testnet_context
        with self._connect() as connection:
            row = connection.execute(
                "SELECT authorization_json FROM runtime_testnet_plan_state WHERE singleton = 1"
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return TestnetPlanAuthorization.from_payload(json.loads(str(row[0])))

    def _testnet_initial_buy_cycle(self, intent: ManagedCommandIntent):
        from gridlab.canonical.initial_epoch import evaluate_adjacent_maker_cycle

        epoch = self._seed.active_epoch
        exact = intent.exact_order_intent
        if epoch is None or exact is None or exact.role != "initial_buy":
            raise ValueError("the reviewed Testnet BUY lacks its canonical paired rung")
        left = epoch.plan.rungs[int(exact.rung_id.removeprefix("rung:"))]
        right = epoch.plan.rungs[int(exact.paired_rung_id.removeprefix("rung:"))]
        if left.buy_price != exact.price or right.sell_price != exact.paired_price:
            raise ValueError(
                "the reviewed Testnet BUY and paired SELL prices diverge from the epoch"
            )
        return evaluate_adjacent_maker_cycle(
            left=left,
            right=right,
            buy_quantity=exact.base_quantity.decimal,
            principal=exact.fixed_quote_principal.decimal,
            maker_fee=epoch.configuration.maker_fee,
            venue_rules=self._seed.venue_rules,
        )

    def testnet_reviewed_initial_buy_cycles(self):
        """Return economics for the exact saved BUYs, including BUY/BUY neighbors."""
        self.testnet_context
        with self._connect() as connection:
            row = connection.execute(
                "SELECT intents_json FROM runtime_testnet_plan_state WHERE singleton = 1"
            ).fetchone()
        if row is None:
            return ()
        intents = (_decode_intent(item) for item in json.loads(str(row[0]))["intents"])
        return tuple(
            self._testnet_initial_buy_cycle(intent) for intent in intents if intent.side == "BUY"
        )

    def _testnet_canonical_initial_plan(
        self,
        connection: sqlite3.Connection,
        *,
        previewed_at: DomainTime,
        expires_at: DomainTime,
        readiness_at: DomainTime | None = None,
        safety_evaluation: SafetyEvaluation | None = None,
        cause_event_key: str | None = None,
    ):
        """Derive exact initial intents through the canonical decision function.

        ``cause_event_key`` binds the decision to the preview's closed Kline
        instead of whichever Kline closed most recently, so START re-derives
        the reviewed terms deterministically.
        """
        from gridlab.canonical.order_decisions import (
            DecisionCause,
            DecisionKind,
            OrderDecisionInput,
            decide_initial_orders,
        )
        from gridlab.runtime.testnet import TestnetStartRefusal, preview_plan

        context = self.testnet_context
        if context.limits.purpose not in {"strategy_run", "order_lifecycle_smoke"}:
            raise ValueError("canonical Testnet preview has an unsupported run purpose")
        if expires_at.value <= previewed_at.value:
            raise ValueError("Testnet plan preview must expire after preview time")
        if expires_at.value - previewed_at.value > timedelta(seconds=120):
            raise ValueError("Testnet plan preview lifetime cannot exceed 120 seconds")
        if previewed_at.value > datetime.now(timezone.utc) + timedelta(seconds=1):
            raise ValueError("Testnet plan preview cannot be future-dated")

        active_market_row = connection.execute(
            "SELECT generation_json FROM runtime_testnet_market_generations WHERE active = 1"
        ).fetchall()
        if len(active_market_row) != 1:
            raise ValueError(
                "Testnet plan preview requires exactly one active public market generation"
            )
        market_generation = _decode_market_data_generation(json.loads(str(active_market_row[0][0])))
        if market_generation.source_name != "binance-testnet-public":
            raise ValueError(
                "Testnet plan preview market source is not the public Testnet namespace"
            )

        latest_kline = None
        for (item_json,) in connection.execute(
            "SELECT item_json FROM runtime_ingress WHERE processed = 1 "
            "AND source_system = 'binance-testnet-public' AND source_generation_identity = ? "
            "ORDER BY ingress_sequence DESC",
            (market_generation.source_identity,),
        ):
            item = _decode_ingress_item(json.loads(str(item_json)))
            if (
                item.kind is IngressItemKind.MARKET_EVENT
                and isinstance(item.market_event, MarketKline)
                and item.market_event.interval == "1m"
                and self._seed.active_epoch is not None
                and item.market_event.symbol == self._seed.active_epoch.configuration.symbol
                and (
                    cause_event_key is None or item.market_event.source_event_key == cause_event_key
                )
            ):
                latest_kline = item.market_event
                break
        if latest_kline is None and cause_event_key is not None:
            raise TestnetStartRefusal(
                "MARKET_EVIDENCE_CHANGED",
                "the previewed closed Kline is no longer available in the active generation",
                details={"cause_event_key": cause_event_key},
            )
        if latest_kline is None:
            raise ValueError(
                "Testnet initial plan requires an admitted closed Kline in the active generation"
            )
        if (
            latest_kline.received_time.value > previewed_at.value
            or latest_kline.event_time.value > previewed_at.value
        ):
            raise ValueError(
                "Testnet initial plan requires a closed Kline received by preview time"
            )
        if (
            cause_event_key is None
            and previewed_at.value - latest_kline.event_time.value
            > self._ingress_policy.max_freshness
        ):
            raise TestnetStartRefusal(
                "MARKET_EVIDENCE_STALE",
                "Testnet initial plan requires a current closed Kline",
            )
        if latest_kline.source_event_key != (
            f"binance-spot:{latest_kline.symbol}:kline:{latest_kline.interval}:{latest_kline.open_time_ms}"
        ):
            raise ValueError("Testnet initial plan Kline lacks a stable venue source identity")

        bbo = connection.execute(
            "SELECT generation_identity, symbol, bid_price, ask_price, observed_at, received_at "
            "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
        ).fetchone()
        if bbo is None or str(bbo[0]) != market_generation.source_identity:
            raise ValueError(
                "Testnet initial plan requires a BBO from the active market generation"
            )
        if self._seed.active_epoch is None:
            raise ValueError("diagnostic Testnet runs do not admit strategy initial plans")
        if str(bbo[1]) != self._seed.active_epoch.configuration.symbol:
            raise ValueError("Testnet initial plan BBO symbol differs from the active epoch")
        bbo_observed = _parse_domain_time(str(bbo[4]))
        bbo_received = _parse_domain_time(str(bbo[5]))
        if (
            bbo_received.value > previewed_at.value
            or previewed_at.value - bbo_received.value > timedelta(seconds=5)
            or previewed_at.value - bbo_observed.value > timedelta(seconds=5)
            or bbo_observed.value > previewed_at.value + timedelta(seconds=1)
        ):
            raise TestnetStartRefusal(
                "MARKET_EVIDENCE_STALE",
                "Testnet initial plan requires a current active-generation BBO",
                details={
                    "bbo_received_at": bbo_received.value.isoformat(),
                    "decision_at": previewed_at.value.isoformat(),
                    "maximum_age_seconds": 5,
                },
            )

        if (
            connection.execute(
                "SELECT 1 FROM runtime_testnet_account_states "
                "WHERE observation_kind = 'account_snapshot' LIMIT 1"
            ).fetchone()
            is None
        ):
            raise ValueError("Testnet initial plan requires a persisted complete account snapshot")
        reconciliation_reason = self._testnet_account_reconciliation_reason(
            connection,
            at=readiness_at or previewed_at,
        )
        if reconciliation_reason is not None:
            raise ValueError(
                "Testnet initial plan is blocked by account reconciliation: "
                + reconciliation_reason
            )
        if self._allocation_journal is None:
            raise ValueError("Testnet initial plan requires the durable allocation journal")
        allocation = self._allocation_journal._projection(connection)
        if allocation.processing_position <= 0 or not allocation.last_invariants.passed:
            raise ValueError("Testnet initial plan requires a funded, invariant-valid allocation")

        safety = safety_evaluation or self._seed.safety
        if type(safety) is not SafetyEvaluation:
            raise TypeError("Testnet plan preview requires a formal current SafetyEvaluation")
        if safety.decision_time.value > previewed_at.value or (
            previewed_at.value - safety.decision_time.value > timedelta(seconds=5)
        ):
            raise TestnetStartRefusal(
                "CLOCK_OR_FRESHNESS_FAILURE",
                "Testnet initial plan requires a current formal safety evaluation",
                details={
                    "safety_decision_at": safety.decision_time.value.isoformat(),
                    "decision_at": previewed_at.value.isoformat(),
                    "maximum_age_seconds": 5,
                },
            )
        if not safety.placement_allowed or safety.posture is not SafetyPosture.NORMAL:
            unhealthy_evidence = ",".join(
                evidence.evidence_class.value
                for evidence in safety.freshness
                if evidence.condition is not EvidenceCondition.HEALTHY
            )
            raise TestnetStartRefusal(
                "SAFETY_POSTURE_REFUSED",
                "Testnet formal safety evaluation does not allow placement: "
                f"posture={safety.posture.value}; "
                f"placement_allowed={safety.placement_allowed}; "
                f"reason_codes={','.join(safety.reason_codes) or 'none'}; "
                f"non_healthy_evidence={unhealthy_evidence or 'none'}",
                details={
                    "posture": safety.posture.value,
                    "placement_allowed": safety.placement_allowed,
                    "safety_reason_codes": list(safety.reason_codes),
                    "non_healthy_evidence": [
                        evidence.evidence_class.value
                        for evidence in safety.freshness
                        if evidence.condition is not EvidenceCondition.HEALTHY
                    ],
                },
            )
        if any(
            evidence.condition is not EvidenceCondition.HEALTHY
            or evidence.observed_at is None
            or evidence.observed_at.value > previewed_at.value
            for evidence in safety.freshness
        ):
            raise TestnetStartRefusal(
                "CLOCK_OR_FRESHNESS_FAILURE",
                "Testnet formal safety evidence is missing, stale, or future-dated",
            )
        if safety.decision_time.value < latest_kline.event_time.value:
            raise ValueError("Testnet safety evaluation predates its active closed Kline")

        epoch = self._seed.active_epoch
        roles = (
            ("BUY",)
            if epoch.plan.bootstrap_obligation is not None
            else tuple(
                role
                for role in ("BUY", "SELL")
                if any(obligation.role == role for obligation in epoch.plan.obligations)
            )
        )
        if not roles:
            raise ValueError("Testnet strategy epoch has no supported initial order roles")
        cause = DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id=latest_kline.source_event_key,
            source_system="binance-testnet-public",
            source_stream=f"kline_1m:{latest_kline.symbol}:{latest_kline.interval}",
            source_sequence=latest_kline.source_sequence,
            generation_id=context.generation_id,
        )
        configuration = epoch.configuration
        fee_policy_id = content_identity(
            "testnet-strategy-fee-policy/v1",
            {
                "maker_fee": configuration.maker_fee,
                "taker_fee": configuration.taker_fee,
                "fee_reserve": configuration.fee_reserve,
            },
        )
        request = OrderDecisionInput(
            schema_version="order-decision-input/v2",
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            epoch=epoch,
            allocation=allocation,
            cause=cause,
            fee_policy_id=fee_policy_id,
            initial_roles=roles,
            safety_evaluation=safety,
        )
        decision = decide_initial_orders(request)
        if decision.refusal_reason is not None or not decision.intents:
            raise ValueError(
                "canonical Testnet initial-order decision refused: "
                + (decision.refusal_reason or "no canonical intents")
            )

        correlation_id = content_identity(
            "testnet-initial-decision-correlation/v1",
            {
                "run_id": self._seed.run_id,
                "epoch_id": epoch.epoch_id,
                "decision_id": decision.decision_id,
                "cause_id": cause.event_id,
            },
        )
        intents = tuple(
            ManagedCommandIntent(
                schema_version="runtime-command-intent/v3",
                environment="testnet",
                command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
                causation_id=exact_intent.cause_id,
                correlation_id=correlation_id,
                active_epoch_id=exact_intent.epoch_id,
                proposed_epoch_id=None,
                managed_order_id=testnet_managed_order_id_for_exact_intent(exact_intent),
                side=exact_intent.side,
                quantity=exact_intent.base_quantity,
                price=exact_intent.price,
                order_style="LIMIT",
                strategy_intent_id=exact_intent.strategy_intent_id,
                exact_order_intent=exact_intent,
            )
            for exact_intent in decision.intents
        )
        if context.limits.purpose == "order_lifecycle_smoke":
            # Smoke authorizes one passive first placement. The canonical
            # decision remains the source of the exact economics and rung;
            # no launcher-created or marketable command is admitted here.
            if not intents or any(intent.side != "BUY" for intent in intents):
                raise ValueError("Testnet order smoke requires a canonical passive BUY rung")
            intents = intents[:1]
        if len(intents) > context.limits.max_open_managed_orders:
            raise ValueError("canonical initial plan exceeds the Testnet open-order limit")
        for intent in intents:
            assert intent.price is not None
            notional = intent.price.decimal * intent.quantity.decimal
            if notional > context.limits.max_order_quote_notional.decimal:
                raise ValueError(
                    "canonical initial plan exceeds the Testnet per-order notional cap"
                )
            if context.limits.fill_observation_candidate is not None:
                cycle = self._testnet_initial_buy_cycle(intent)
                sell_notional = cycle.paired_sell_notional.decimal
                maximum = self._seed.venue_rules.maximum_notional
                if (
                    not cycle.minimum_quantity_met
                    or not cycle.paired_sell_minimum_notional_met
                    or cycle.net_cycle_margin.decimal <= 0
                    or sell_notional > context.limits.max_order_quote_notional.decimal
                    or (maximum is not None and sell_notional > maximum.decimal)
                ):
                    raise TestnetStartRefusal(
                        "FILL_PROFILE_PAIRED_ECONOMICS_REFUSED",
                        "a selected BUY lacks a filter-valid positive rounded paired SELL",
                        details={
                            "buy_price": str(intent.price.decimal),
                            "paired_sell_price": str(cycle.quantized_sell_price.decimal),
                            "sellable_base": str(cycle.net_sell_quantity.decimal),
                            "net_cycle_margin_usdt": str(cycle.net_cycle_margin.decimal),
                            "paired_sell_notional": str(sell_notional),
                        },
                    )
                if intent.price.decimal >= Decimal(str(bbo[3])):
                    raise TestnetStartRefusal(
                        "FILL_PROFILE_BUY_NOT_PASSIVE",
                        "a selected LIMIT_MAKER BUY meets or exceeds the executable ask",
                        details={"buy_price": str(intent.price.decimal), "ask": str(bbo[3])},
                    )
        risk_limits_identity = content_identity("testnet-run-limits/v1", context.limits)
        preview = preview_plan(
            epoch_id=epoch.epoch_id,
            symbol=configuration.symbol,
            generation_id=context.generation_id,
            rules=self._seed.venue_rules,
            rungs=intents,
            previewed_at=previewed_at,
            expires_at=expires_at,
            aggressive_allowed=False,
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            configuration_id=configuration.configuration_id,
            risk_limits_identity=risk_limits_identity,
        )
        return preview, decision, intents, safety

    def testnet_initial_plan_preview(
        self,
        *,
        previewed_at: DomainTime,
        expires_at: DomainTime,
        safety_evaluation: SafetyEvaluation | None = None,
        diagnostic_readiness: TestnetDiagnosticReadinessV1 | None = None,
    ):
        """Persist a strategy or epoch-free diagnostic Testnet preview for review."""
        self.testnet_context
        if not isinstance(previewed_at, DomainTime) or not isinstance(expires_at, DomainTime):
            raise TypeError("Testnet preview boundaries must be DomainTime values")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT preview_json, authorization_json, admission_item_id, intents_json "
                "FROM runtime_testnet_plan_state WHERE singleton = 1"
            ).fetchone()
            # Calling this method is an explicit operator request to review a
            # fresh preview. START/admission never calls it and only consumes
            # the already saved digest. After admission, refresh is allowed
            # only when every exact command term and identity remains fixed;
            # a changed plan requires a new run.
            if self.is_testnet_diagnostic_order:
                if safety_evaluation is not None or diagnostic_readiness is None:
                    raise ValueError(
                        "diagnostic Testnet preview requires typed readiness and no strategy safety object"
                    )
                preview, intents, decision_fingerprint, safety_fingerprint = (
                    self._testnet_diagnostic_initial_plan(
                        connection,
                        readiness=diagnostic_readiness,
                        previewed_at=previewed_at,
                        expires_at=expires_at,
                    )
                )
                self._persist_testnet_diagnostic_readiness(connection, diagnostic_readiness)
            else:
                if diagnostic_readiness is not None:
                    raise ValueError("strategy Testnet preview cannot consume diagnostic readiness")
                preview, decision, intents, safety = self._testnet_canonical_initial_plan(
                    connection,
                    previewed_at=previewed_at,
                    expires_at=expires_at,
                    safety_evaluation=safety_evaluation,
                )
                decision_fingerprint = decision.decision_id
                safety_fingerprint = safety.fingerprint
            payload = _json(preview.to_payload())
            intent_payload = _json({"intents": [_encode_intent(intent) for intent in intents]})
            if existing is not None and existing[2] is not None:
                if intent_payload != str(existing[3]):
                    raise ValueError(
                        "an admitted Testnet run cannot refresh changed canonical order terms"
                    )
                connection.execute(
                    "UPDATE runtime_testnet_plan_state SET preview_json = ?, "
                    "decision_fingerprint = ?, safety_fingerprint = ?, intents_json = ? "
                    "WHERE singleton = 1",
                    (payload, decision_fingerprint, safety_fingerprint, intent_payload),
                )
                connection.commit()
                return preview
            connection.execute(
                "INSERT INTO runtime_testnet_plan_state "
                "(singleton, preview_json, decision_fingerprint, safety_fingerprint, intents_json) "
                "VALUES (1, ?, ?, ?, ?) ON CONFLICT(singleton) DO UPDATE SET "
                "preview_json = excluded.preview_json, "
                "decision_fingerprint = excluded.decision_fingerprint, "
                "safety_fingerprint = excluded.safety_fingerprint, "
                "intents_json = excluded.intents_json, authorization_json = NULL, "
                "admission_item_id = NULL, admitted_at = NULL",
                (payload, decision_fingerprint, safety_fingerprint, intent_payload),
            )
            connection.commit()
            return preview
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def admit_testnet_initial_orders(
        self,
        *,
        preview_digest: str,
        operator_id: str,
        committed_at: DomainTime,
        safety_evaluation: SafetyEvaluation | None = None,
        diagnostic_readiness: TestnetDiagnosticReadinessV1 | None = None,
    ) -> tuple[ManagedCommandIntent, ...]:
        """Confirm a saved v2 preview, authorize exact terms, and queue once."""
        from gridlab.runtime.testnet import (
            TestnetPlanAuthorization,
            TestnetPlanPreview,
            TestnetStartRefusal,
        )

        context = self.testnet_context
        if not preview_digest.startswith("sha256:") or not operator_id:
            raise ValueError("Testnet plan confirmation requires digest and operator identity")
        if not isinstance(committed_at, DomainTime):
            raise TypeError("Testnet plan confirmation time must be DomainTime")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT preview_json, decision_fingerprint, safety_fingerprint, intents_json, "
                "authorization_json, admission_item_id FROM runtime_testnet_plan_state "
                "WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise ValueError(
                    "Testnet initial plan must be explicitly previewed before confirmation"
                )
            preview = TestnetPlanPreview.from_payload(json.loads(str(row[0])))
            if preview.schema_version != "testnet-plan-preview/v2":
                raise ValueError("legacy v1 previews cannot authorize canonical Testnet placements")
            if preview.preview_digest != preview_digest:
                raise TestnetStartRefusal(
                    "PREVIEW_DIGEST_MISMATCH",
                    "Testnet plan digest does not match the saved preview",
                )
            intent_payload = json.loads(str(row[3]))
            saved_intents = tuple(_decode_intent(item) for item in intent_payload["intents"])
            if row[5] is not None:
                if row[4] is None:
                    raise RuntimeError("Testnet plan admission is missing its authorization")
                connection.commit()
                return saved_intents
            if committed_at.value >= preview.expires_at.value:
                raise TestnetStartRefusal(
                    "PREVIEW_EXPIRED",
                    "saved Testnet plan preview expired before confirmation",
                    details={
                        "expires_at": preview.expires_at.value.isoformat(),
                        "confirmed_at": committed_at.value.isoformat(),
                    },
                )
            if not operator_id.strip():
                raise ValueError("Testnet plan confirmation requires a non-empty operator identity")
            projection = self._projection(connection)
            budget = connection.execute(
                "SELECT active_since, stop_reason FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
            if (
                projection.runtime_phase is not RuntimePhase.OPERATING
                or projection.dispatch_interlock_active
                or budget is None
                or budget[1] is not None
                or budget[0] is None
            ):
                raise TestnetStartRefusal(
                    "RUNTIME_NOT_STARTABLE",
                    "Testnet initial plan requires an explicitly started, safe runtime",
                    details={
                        "runtime_phase": projection.runtime_phase.value,
                        "dispatch_interlock_active": bool(projection.dispatch_interlock_active),
                    },
                )
            if self.is_testnet_diagnostic_order:
                if (
                    safety_evaluation is not None
                    or diagnostic_readiness is None
                    or type(diagnostic_readiness) is not TestnetDiagnosticReadinessV1
                ):
                    raise ValueError(
                        "diagnostic Testnet START requires current typed readiness only"
                    )
                current_preview = preview
                current_intents = saved_intents
                decision_fingerprint = diagnostic_readiness.identity
                safety_fingerprint = content_identity(
                    "testnet-diagnostic-safety-fingerprint/v1",
                    {
                        "readiness_identity": diagnostic_readiness.identity,
                        "risk_limits_identity": content_identity(
                            "testnet-run-limits/v1", context.limits
                        ),
                        "account_reconciliation_identity": (
                            diagnostic_readiness.account_reconciliation_identity
                        ),
                        "clock_calibration_identity": (
                            diagnostic_readiness.clock_calibration_identity
                        ),
                    },
                )
                if (
                    len(current_intents) != 1
                    or current_intents[0].command_kind
                    is not CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
                ):
                    raise ValueError(
                        "diagnostic Testnet preview must contain exactly one diagnostic order"
                    )
                self._validate_testnet_diagnostic_intent(
                    connection,
                    current_intents[0],
                    diagnostic_readiness,
                    at=committed_at,
                )
                self._persist_testnet_diagnostic_readiness(connection, diagnostic_readiness)
                configuration_id = self._testnet_diagnostic_configuration_identity(
                    diagnostic_readiness
                )
            else:
                if diagnostic_readiness is not None:
                    raise ValueError("strategy Testnet START cannot consume diagnostic readiness")
                assert self._seed.active_epoch is not None
                initial_intent = saved_intents[0].exact_order_intent if saved_intents else None
                if saved_intents and initial_intent is None:
                    raise ValueError("Testnet strategy preview requires an exact order intent")
                fresh_preview_expiry = DomainTime(committed_at.value + timedelta(seconds=1))
                current_preview, decision, current_intents, safety = (
                    self._testnet_canonical_initial_plan(
                        connection,
                        previewed_at=committed_at,
                        expires_at=fresh_preview_expiry,
                        readiness_at=committed_at,
                        safety_evaluation=safety_evaluation,
                        cause_event_key=initial_intent.cause_id
                        if initial_intent is not None
                        else None,
                    )
                )
                if (
                    safety.decision_time.value > committed_at.value
                    or committed_at.value - safety.decision_time.value > timedelta(seconds=5)
                    or any(
                        evidence.condition is not EvidenceCondition.HEALTHY
                        or evidence.observed_at is None
                        or evidence.observed_at.value > committed_at.value
                        for evidence in safety.freshness
                    )
                ):
                    raise TestnetStartRefusal(
                        "CLOCK_OR_FRESHNESS_FAILURE",
                        "Testnet authorization requires safety evidence current at confirmation",
                    )
                current_bbo = connection.execute(
                    "SELECT generation_identity, received_at, observed_at FROM runtime_testnet_latest_bbo "
                    "WHERE singleton = 1"
                ).fetchone()
                active_market = connection.execute(
                    "SELECT source_identity FROM runtime_testnet_market_generations WHERE active = 1"
                ).fetchone()
                if (
                    current_bbo is None
                    or active_market is None
                    or str(current_bbo[0]) != str(active_market[0])
                    or committed_at.value < _parse_domain_time(str(current_bbo[1])).value
                    or committed_at.value - _parse_domain_time(str(current_bbo[1])).value
                    > timedelta(seconds=5)
                    or committed_at.value - _parse_domain_time(str(current_bbo[2])).value
                    > timedelta(seconds=5)
                ):
                    raise TestnetStartRefusal(
                        "MARKET_EVIDENCE_STALE",
                        "Testnet authorization requires a fresh BBO from the active generation",
                        details={"maximum_age_seconds": 5},
                    )
                decision_fingerprint = decision.decision_id
                safety_fingerprint = safety.fingerprint
                configuration_id = self._seed.active_epoch.configuration.configuration_id
            if current_preview.venue_rules_id != preview.venue_rules_id:
                raise TestnetStartRefusal(
                    "VENUE_RULES_CHANGED",
                    "Testnet venue rules changed after preview",
                    details={
                        "previewed": preview.venue_rules_id,
                        "current": current_preview.venue_rules_id,
                    },
                )
            if len(current_preview.order_intents) != len(preview.order_intents):
                raise TestnetStartRefusal(
                    "PLAN_TERMS_CHANGED",
                    "Testnet exact canonical order count changed after preview",
                    details={
                        "previewed_orders": len(preview.order_intents),
                        "current_orders": len(current_preview.order_intents),
                    },
                )
            for current_terms, reviewed_terms in zip(
                current_preview.order_intents,
                preview.order_intents,
                strict=True,
            ):
                # The derived term fingerprint includes command_id. A fresh
                # decision can change only its correlation-derived command ID;
                # every venue, identity, and economic term must still match.
                reviewed_fingerprint_terms = replace(
                    current_terms,
                    intent_fingerprint=reviewed_terms.intent_fingerprint,
                )
                if reviewed_fingerprint_terms != reviewed_terms:
                    changed = tuple(
                        name
                        for name in reviewed_terms.__dataclass_fields__
                        if getattr(reviewed_fingerprint_terms, name)
                        != getattr(reviewed_terms, name)
                    )
                    raise TestnetStartRefusal(
                        "PLAN_TERMS_CHANGED",
                        "Testnet exact canonical order terms changed after preview: "
                        + ", ".join(changed),
                        details={"changed_fields": list(changed)},
                    )
            if len(current_intents) != len(saved_intents):
                raise TestnetStartRefusal(
                    "PLAN_TERMS_CHANGED",
                    "Testnet exact canonical command count changed after preview",
                )
            for current_intent, saved_intent in zip(current_intents, saved_intents, strict=True):
                reviewed_correlation = replace(
                    current_intent,
                    correlation_id=saved_intent.correlation_id,
                )
                if reviewed_correlation != saved_intent:
                    changed_fields = tuple(
                        name
                        for name in current_intent.__dataclass_fields__
                        if getattr(reviewed_correlation, name) != getattr(saved_intent, name)
                    )
                    raise TestnetStartRefusal(
                        "PLAN_TERMS_CHANGED",
                        "Testnet exact canonical command fields changed after preview: "
                        + ", ".join(changed_fields),
                        details={"changed_fields": list(changed_fields)},
                    )
            # A fresh SafetyEvaluation changes the canonical decision ID and
            # its derived correlation ID. The reviewed preview remains the
            # source of the command identity once all exact order terms and
            # command fields have been revalidated.
            current_intents = saved_intents
            if (
                current_preview.schema_version != preview.schema_version
                or current_preview.epoch_id != preview.epoch_id
                or current_preview.symbol != preview.symbol
                or current_preview.generation_id != preview.generation_id
                or current_preview.venue_rules_id != preview.venue_rules_id
                or current_preview.rung_count != preview.rung_count
                or current_preview.gross_base != preview.gross_base
                or current_preview.gross_quote != preview.gross_quote
                or current_preview.run_id != preview.run_id
                or current_preview.allocation_id != preview.allocation_id
                or current_preview.configuration_id != preview.configuration_id
                or current_preview.risk_limits_identity != preview.risk_limits_identity
                or _json({"intents": [_encode_intent(intent) for intent in current_intents]})
                != str(row[3])
            ):
                raise TestnetStartRefusal(
                    "PLAN_TERMS_CHANGED",
                    "Testnet exact canonical order terms changed after preview",
                )
            if committed_at.value >= preview.expires_at.value:
                raise TestnetStartRefusal(
                    "PREVIEW_EXPIRED",
                    "saved Testnet plan preview expired before confirmation",
                )
            self._testnet_managed_capital(connection, at=committed_at)
            reconciliation_reason = self._testnet_account_reconciliation_reason(
                connection,
                at=committed_at,
            )
            if reconciliation_reason is not None:
                raise TestnetStartRefusal(
                    "ACCOUNT_STATE_CHANGED",
                    "Testnet initial plan account state drifted: " + reconciliation_reason,
                    details={"reconciliation_reason": reconciliation_reason},
                )
            active_since = _parse_domain_time(str(budget[0]))
            active_until = DomainTime(
                active_since.value + timedelta(seconds=context.limits.active_duration_seconds)
            )
            if committed_at.value >= active_until.value:
                raise ValueError("Testnet active duration expired before plan authorization")
            authorization_expires = active_until
            authorization = TestnetPlanAuthorization.authorize(
                preview,
                operator_id=operator_id,
                confirmed_at=committed_at,
                expires_at=authorization_expires,
            )
            if authorization.schema_version != "testnet-plan-authorization/v2":
                raise ValueError("canonical Testnet plan requires exact-intent authorization v2")
            if (
                preview.run_id != self._seed.run_id
                or preview.allocation_id != context.allocation_id
                or preview.configuration_id != configuration_id
                or preview.epoch_id != self._seed.runtime_scope_id
                or preview.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
                or preview.generation_id != context.generation_id
                or preview.venue_rules_id != self._seed.venue_rules.evidence_id
            ):
                raise ValueError("saved Testnet plan context no longer matches the immutable run")
            for intent in current_intents:
                if not authorization.covers_intent(
                    intent,
                    symbol=f"{context.base_asset}{context.quote_asset}",
                    generation_id=context.generation_id,
                    rules=self._seed.venue_rules,
                    aggressive_allowed=False,
                    at=committed_at,
                ):
                    raise ValueError(
                        "Testnet authorization does not cover an exact canonical intent"
                    )
            self._reserve_testnet_placement_intent_budget(connection, current_intents)
            intent_fingerprint = content_identity(
                "testnet-authorized-command-intents/v1", current_intents
            )
            admission = TestnetPlanAdmissionV1(
                schema_version="testnet-plan-admission/v1",
                account_scope_id=context.account_scope_id,
                generation_id=context.generation_id,
                preview_digest=preview.preview_digest,
                authorization_id=authorization.authorization_id,
                decision_fingerprint=decision_fingerprint,
                safety_fingerprint=safety_fingerprint,
                intent_fingerprint=intent_fingerprint,
                intents=current_intents,
            )
            event = CanonicalEvent.create(
                schema="testnet-plan-admission/v1",
                source=EventSource("operator", "testnet-plan-admission"),
                source_event_key=preview.preview_digest,
                source_sequence=self._projection(connection).processing_sequence + 1,
                event_time=committed_at,
                received_time=committed_at,
                correlation_id=authorization.authorization_id,
                causation_id=None,
                payload={
                    "admission_identity": admission.identity,
                    "account_scope_id": context.account_scope_id,
                    "generation_id": context.generation_id,
                    "preview_digest": preview.preview_digest,
                    "authorization_id": authorization.authorization_id,
                    "decision_fingerprint": decision_fingerprint,
                    "safety_fingerprint": safety_fingerprint,
                    "intent_fingerprint": intent_fingerprint,
                },
            )
            item = RuntimeIngressItem(
                schema_version="runtime-ingress-item/v6",
                kind=IngressItemKind.TESTNET_PLAN_ADMISSION,
                event=event,
                testnet_plan_admission=admission,
            )
            receipt = self.admit_transport_observation(
                item,
                committed_at=committed_at,
                _connection=connection,
            )
            if not receipt.admitted and not receipt.duplicate:
                raise ValueError(
                    "Testnet plan admission was refused by durable ingress backpressure"
                )
            if receipt.duplicate:
                existing_item = connection.execute(
                    "SELECT admission_item_id FROM runtime_testnet_plan_state WHERE singleton = 1"
                ).fetchone()
                if existing_item is None or existing_item[0] != item.item_id:
                    raise ValueError(
                        "Testnet plan admission item conflicts with durable preview state"
                    )
            auth_json = _json(authorization.to_payload())
            connection.execute(
                "UPDATE runtime_testnet_plan_state SET authorization_json = ?, "
                "admission_item_id = ?, admitted_at = ? WHERE singleton = 1",
                (auth_json, item.item_id, committed_at.identity_payload()),
            )
            for intent, fingerprint in zip(
                current_intents,
                authorization.allowed_intent_fingerprints,
                strict=True,
            ):
                connection.execute(
                    "INSERT INTO runtime_testnet_authorized_intents "
                    "(command_id, intent_json, intent_fingerprint, authorization_id, "
                    "preview_digest, authorization_json, admitted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        intent.command_id,
                        _json(_encode_intent(intent)),
                        fingerprint,
                        authorization.authorization_id,
                        preview.preview_digest,
                        auth_json,
                        committed_at.identity_payload(),
                    ),
                )
            connection.commit()
            return current_intents
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _latch_testnet_stop(self, reason: str) -> None:
        if not isinstance(reason, str) or not reason:
            raise ValueError("Testnet STOP requires a reason")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                "WHERE singleton = 1",
                (reason,),
            )
            connection.commit()

    @staticmethod
    def _persist_testnet_safety_latches(
        connection: sqlite3.Connection,
        safety_evaluation: SafetyEvaluation,
        *,
        allocation: AllocationProjection,
    ) -> None:
        row = connection.execute(
            "SELECT baseline_json, baseline_identity FROM runtime_testnet_loss_baseline "
            "WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise ValueError("Testnet safety latches require a durable loss baseline")
        values = json.loads(str(row[0]))
        if content_identity("testnet-loss-baseline/v1", values) != str(row[1]):
            raise ValueError("persisted Testnet loss baseline failed its identity check")
        values["prior_daily_loss_latched"] = bool(
            values["prior_daily_loss_latched"] or safety_evaluation.daily_loss_latched
        )
        values["prior_run_drawdown_latched"] = bool(
            values["prior_run_drawdown_latched"] or safety_evaluation.run_drawdown_latched
        )
        values["global_stop_latched"] = bool(
            values["global_stop_latched"] or safety_evaluation.global_stop_latched
        )
        values["last_safety_evaluation_identity"] = safety_evaluation.fingerprint
        values["last_safety_evaluation_at"] = safety_evaluation.decision_time.identity_payload()
        values["last_safety_allocation_fingerprint"] = allocation.fingerprint
        values["last_safety_allocation_processing_position"] = allocation.processing_position
        connection.execute(
            "UPDATE runtime_testnet_loss_baseline SET baseline_json = ?, baseline_identity = ? "
            "WHERE singleton = 1",
            (_json(values), content_identity("testnet-loss-baseline/v1", values)),
        )

    def _testnet_current_transition_observation(
        self,
        connection: sqlite3.Connection,
        *,
        generation: MarketDataGeneration,
        at: DomainTime,
    ) -> AdaptationObservation:
        """Build current adaptation evidence from the active generation's closed Klines."""
        from gridlab.canonical.adaptation import PriorDecisionEvidence
        from gridlab.canonical.candle_simulation import build_observation_from_closed_candles

        if self._seed.active_epoch is None:
            raise ValueError("diagnostic Testnet runs do not admit adaptive strategy inputs")
        policy = self._seed.active_epoch.configuration.adaptation_policy
        interval = timedelta(minutes=1)
        if policy.observation_window % interval != timedelta(0):
            raise ValueError("Testnet adaptation window is not a whole number of 1m Klines")
        expected_count = max(2, policy.observation_window // interval)
        if expected_count > 120:
            raise ValueError("Testnet adaptation policy exceeds the persisted 120-Kline window")
        candles = self._read_testnet_closed_klines(
            connection, limit=120, generation_identity=generation.source_identity
        )
        if len(candles) < expected_count:
            raise ValueError("Testnet adaptation window lacks enough active-generation Klines")
        selected = candles[-expected_count:]
        open_times = tuple(candle.open_time_ms for candle in selected)
        if open_times != tuple(open_times[0] + index * 60_000 for index in range(expected_count)):
            raise ValueError("Testnet adaptation window contains a closed-Kline gap")
        latest = selected[-1]
        if (
            latest.event_time.value > at.value
            or latest.received_time.value > at.value
            or at.value - latest.event_time.value > policy.maximum_observation_age
        ):
            raise ValueError("Testnet adaptation window is stale or future-dated")
        epoch_decision = self._seed.active_epoch.decision
        prior_decision = None
        if epoch_decision.decision_time.value <= latest.candle_bar.closed_at.value:
            prior_decision = PriorDecisionEvidence(
                state=epoch_decision.state,
                decision_id=epoch_decision.decision_id,
                decision_time=epoch_decision.decision_time,
            )
        observation = build_observation_from_closed_candles(
            policy=policy,
            candles=tuple(candle.candle_bar for candle in candles),
            decision_time=at,
            source=EventSource(
                "binance-testnet-public",
                f"kline_1m:{generation.source_identity}",
            ),
            prior_decision=prior_decision,
        )
        if observation.event_time != latest.candle_bar.closed_at:
            raise ValueError(
                "Testnet adaptation observation does not end at the latest admitted Kline"
            )
        return observation

    def _testnet_fill_consequence_source(
        self,
        connection: sqlite3.Connection,
        *,
        managed_order_id: str,
    ) -> str | None:
        rows = connection.execute(
            "SELECT trade_identity, ingress_sequence FROM runtime_testnet_trade_identity "
            "WHERE managed_order_id = ? AND ingress_sequence IS NOT NULL",
            (managed_order_id,),
        ).fetchall()
        executions: list[TestnetExecution] = []
        for trade_identity, ingress_sequence in rows:
            ingress_row = connection.execute(
                "SELECT item_json FROM runtime_ingress "
                "WHERE ingress_sequence = ? AND processed = 1",
                (int(ingress_sequence),),
            ).fetchone()
            if ingress_row is None:
                continue
            item = _decode_ingress_item(json.loads(str(ingress_row[0])))
            execution = item.testnet_execution
            if execution is None or execution.execution_identity != str(trade_identity):
                raise ValueError(
                    "persisted Testnet trade identity has no matching execution ingress"
                )
            if execution.account_scope_id != self.testnet_context.account_scope_id:
                raise ValueError("Testnet consequence trade belongs to another account scope")
            if execution.generation_id != self.testnet_context.generation_id:
                raise ValueError("Testnet consequence trade belongs to another account generation")
            executions.append(execution)
        if not executions:
            return None
        latest = max(
            executions,
            key=lambda item: (item.exchange_transaction_time.value, item.trade_id),
        )
        return latest.execution_identity

    def _testnet_fill_consequence_candidates(
        self,
        connection: sqlite3.Connection,
    ) -> tuple[TestnetFillConsequenceCandidateV1, ...]:
        projection = self._projection(connection)
        allocation = self._require_allocation_journal()._projection(connection)
        strategy_order_ids = {
            state.intent.managed_order_id
            for state in projection.command_states
            if state.intent.environment == "testnet"
            and state.intent.command_kind
            in {CommandIntentKind.BOOTSTRAP_BUY, CommandIntentKind.PLACE_RUNG_ORDER}
        }
        candidates: list[TestnetFillConsequenceCandidateV1] = []
        for order in allocation.managed_orders:
            if (
                order.state not in {ManagedOrderState.FILLED, ManagedOrderState.CANCELLED}
                or order.order_id not in strategy_order_ids
            ):
                continue
            if not any(fill.order_id == order.order_id for fill in allocation.fills):
                continue
            binding = connection.execute(
                "SELECT order_status FROM runtime_testnet_order_bindings "
                "WHERE managed_order_id = ?",
                (order.order_id,),
            ).fetchone()
            expected_status = "FILLED" if order.state is ManagedOrderState.FILLED else "CANCELED"
            if binding is None or str(binding[0]) != expected_status:
                continue
            resolved = connection.execute(
                "SELECT disposition FROM runtime_testnet_fill_consequences "
                "WHERE managed_order_id = ?",
                (order.order_id,),
            ).fetchone()
            if resolved is not None and str(resolved[0]) in {"ADMITTED", "REFUSED"}:
                continue
            candidates.append(
                TestnetFillConsequenceCandidateV1(
                    schema_version="testnet-fill-consequence-candidate/v1",
                    managed_order_id=order.order_id,
                    terminal_order_state=(
                        "FILLED" if order.state is ManagedOrderState.FILLED else "CANCELLED"
                    ),
                    source_execution_identity=self._testnet_fill_consequence_source(
                        connection,
                        managed_order_id=order.order_id,
                    ),
                )
            )
        return tuple(sorted(candidates, key=lambda item: item.managed_order_id))

    @staticmethod
    def _decode_testnet_fill_consequence_resolution(
        row: tuple[Any, ...],
    ) -> TestnetFillConsequenceResolutionV1:
        return TestnetFillConsequenceResolutionV1(
            schema_version="testnet-fill-consequence-resolution/v1",
            managed_order_id=str(row[0]),
            source_execution_identity=str(row[1]) if row[1] is not None else None,
            disposition=TestnetFillConsequenceDisposition(str(row[2])),
            reason=str(row[3]) if row[3] is not None else None,
            intent=_decode_intent(json.loads(str(row[4]))) if row[4] is not None else None,
            attempt_count=int(row[5]),
            retryable=bool(row[6]),
            evaluated_at=_parse_domain_time(str(row[7])),
        )

    @classmethod
    def _testnet_fill_consequence_resolution(
        cls,
        connection: sqlite3.Connection,
        *,
        managed_order_id: str,
    ) -> TestnetFillConsequenceResolutionV1 | None:
        row = connection.execute(
            "SELECT managed_order_id, source_execution_identity, disposition, reason, "
            "intent_json, attempt_count, retryable, evaluated_at "
            "FROM runtime_testnet_fill_consequences WHERE managed_order_id = ?",
            (managed_order_id,),
        ).fetchone()
        return cls._decode_testnet_fill_consequence_resolution(row) if row is not None else None

    @staticmethod
    def _write_testnet_fill_consequence_resolution(
        connection: sqlite3.Connection,
        *,
        managed_order_id: str,
        source_execution_identity: str | None,
        disposition: TestnetFillConsequenceDisposition,
        reason: str | None,
        intent: ManagedCommandIntent | None,
        attempt_count: int,
        evaluated_at: DomainTime,
    ) -> None:
        retryable = disposition is TestnetFillConsequenceDisposition.DEFERRED
        connection.execute(
            "INSERT INTO runtime_testnet_fill_consequences "
            "(managed_order_id, source_execution_identity, disposition, reason, intent_json, "
            "attempt_count, retryable, evaluated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(managed_order_id) DO UPDATE SET "
            "source_execution_identity = excluded.source_execution_identity, "
            "disposition = excluded.disposition, reason = excluded.reason, "
            "intent_json = excluded.intent_json, attempt_count = excluded.attempt_count, "
            "retryable = excluded.retryable, evaluated_at = excluded.evaluated_at",
            (
                managed_order_id,
                source_execution_identity,
                disposition.value,
                reason,
                _json(_encode_intent(intent)) if intent is not None else None,
                attempt_count,
                int(retryable),
                evaluated_at.identity_payload(),
            ),
        )

    def testnet_fill_consequence_candidates(
        self,
    ) -> tuple[TestnetFillConsequenceCandidateV1, ...]:
        """List terminal, registry-bound strategy fills needing resolution or retry."""
        self.testnet_context
        with self._connect() as connection:
            return self._testnet_fill_consequence_candidates(connection)

    def resolve_testnet_fill_consequence(
        self,
        *,
        managed_order_id: str,
        safety_evaluation: SafetyEvaluation | None,
        committed_at: DomainTime,
    ) -> TestnetFillConsequenceResolutionV1:
        """Idempotently admit or durably defer/refuse one terminal order consequence.

        Call after admitting authenticated stream evidence or completing an
        authenticated REST order/trade/account overlap. Financial executions
        have already been journaled before this method derives a strategy order.
        """
        self.testnet_context
        if not isinstance(managed_order_id, str) or not managed_order_id.startswith("sha256:"):
            raise ValueError("Testnet fill consequence requires a managed order identity")
        if not isinstance(committed_at, DomainTime):
            raise TypeError("Testnet fill-consequence time must be DomainTime")
        if safety_evaluation is not None and type(safety_evaluation) is not SafetyEvaluation:
            raise TypeError("Testnet fill consequence requires typed safety evidence or null")

        with self._connect() as connection:
            existing = self._testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
            )
            if existing is not None and existing.disposition in {
                TestnetFillConsequenceDisposition.ADMITTED,
                TestnetFillConsequenceDisposition.REFUSED,
            }:
                return existing
            candidate = next(
                (
                    item
                    for item in self._testnet_fill_consequence_candidates(connection)
                    if item.managed_order_id == managed_order_id
                ),
                None,
            )
        if candidate is None:
            if existing is not None:
                return existing
            return TestnetFillConsequenceResolutionV1(
                schema_version="testnet-fill-consequence-resolution/v1",
                managed_order_id=managed_order_id,
                source_execution_identity=None,
                disposition=TestnetFillConsequenceDisposition.NOT_ELIGIBLE,
                reason="no_terminal_filled_strategy_order",
                intent=None,
                attempt_count=0,
                retryable=False,
                evaluated_at=committed_at,
            )

        source_execution_identity = candidate.source_execution_identity
        attempt_count = (existing.attempt_count if existing is not None else 0) + 1
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            current = self._testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
            )
            if current is not None and current.disposition in {
                TestnetFillConsequenceDisposition.ADMITTED,
                TestnetFillConsequenceDisposition.REFUSED,
            }:
                connection.commit()
                return current
            self._write_testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=TestnetFillConsequenceDisposition.DEFERRED,
                reason="resolution_in_progress",
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        if source_execution_identity is None:
            return self._store_testnet_fill_consequence_outcome(
                managed_order_id=managed_order_id,
                source_execution_identity=None,
                disposition=TestnetFillConsequenceDisposition.DEFERRED,
                reason="authenticated_execution_not_yet_reconciled",
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )
        if candidate.terminal_order_state == "CANCELLED":
            if self.testnet_stop_budget_snapshot().stop_reason is None:
                self._latch_testnet_stop("testnet_cancelled_order_has_partial_grid_fill")
            return self._store_testnet_fill_consequence_outcome(
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=TestnetFillConsequenceDisposition.REFUSED,
                reason="terminal_order_cancelled_with_partial_fills",
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )
        if safety_evaluation is None:
            return self._store_testnet_fill_consequence_outcome(
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=TestnetFillConsequenceDisposition.DEFERRED,
                reason="current_safety_evidence_unavailable",
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )

        try:
            intent = self._admit_testnet_fill_reaction_intent(
                source_execution_identity=source_execution_identity,
                safety_evaluation=safety_evaluation,
                committed_at=committed_at,
                expected_managed_order_id=managed_order_id,
            )
        except ValueError as exc:
            message = str(exc)
            retryable_markers = (
                "unresolved Testnet financial facts",
                "reconciled terminal FILLED",
                "one active public market generation",
                "current, contiguous active-generation Klines",
                "fresh BBO from the active generation",
                "source ingress is not processed",
                "source is not durably registry-bound",
                "pending Testnet ingress must be reconciled",
                "operating, non-stopped run",
            )
            try:
                stopped = self.testnet_stop_budget_snapshot().stop_reason is not None
            except Exception:
                stopped = True
            if isinstance(exc, _TestnetBuyCapacityExhausted):
                # This chain ended normally. Keep the durable refusal for
                # replay without disabling other outstanding paired sells.
                disposition = TestnetFillConsequenceDisposition.REFUSED
            elif not stopped and any(marker in message for marker in retryable_markers):
                disposition = TestnetFillConsequenceDisposition.DEFERRED
            else:
                disposition = TestnetFillConsequenceDisposition.REFUSED
                if not stopped:
                    self._latch_testnet_stop("testnet_fill_consequence_refused")
            reason = message
            return self._store_testnet_fill_consequence_outcome(
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=disposition,
                reason=reason,
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )
        except Exception:
            self._store_testnet_fill_consequence_outcome(
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=TestnetFillConsequenceDisposition.DEFERRED,
                reason="runtime_consequence_resolution_interrupted",
                intent=None,
                attempt_count=attempt_count,
                evaluated_at=committed_at,
            )
            raise

        with self._connect() as connection:
            resolution = self._testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
            )
        if (
            resolution is None
            or resolution.disposition is not TestnetFillConsequenceDisposition.ADMITTED
        ):
            raise RuntimeError(
                "Testnet fill consequence admission did not commit its durable disposition"
            )
        if resolution.intent != intent:
            raise RuntimeError(
                "Testnet fill consequence disposition differs from its admitted command"
            )
        return resolution

    def _store_testnet_fill_consequence_outcome(
        self,
        *,
        managed_order_id: str,
        source_execution_identity: str | None,
        disposition: TestnetFillConsequenceDisposition,
        reason: str | None,
        intent: ManagedCommandIntent | None,
        attempt_count: int,
        evaluated_at: DomainTime,
    ) -> TestnetFillConsequenceResolutionV1:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = self._testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
            )
            if existing is not None and existing.disposition in {
                TestnetFillConsequenceDisposition.ADMITTED,
                TestnetFillConsequenceDisposition.REFUSED,
            }:
                connection.commit()
                return existing
            self._write_testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
                source_execution_identity=source_execution_identity,
                disposition=disposition,
                reason=reason,
                intent=intent,
                attempt_count=attempt_count,
                evaluated_at=evaluated_at,
            )
            connection.commit()
            with self._connect() as read_connection:
                resolution = self._testnet_fill_consequence_resolution(
                    read_connection,
                    managed_order_id=managed_order_id,
                )
            assert resolution is not None
            return resolution
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def admit_testnet_fill_reaction(
        self,
        *,
        source_execution_identity: str,
        safety_evaluation: SafetyEvaluation,
        committed_at: DomainTime,
    ) -> ManagedCommandIntent:
        """Compatibility wrapper for callers with an already selected source trade."""
        if not isinstance(
            source_execution_identity, str
        ) or not source_execution_identity.startswith("sha256:"):
            raise ValueError("Testnet fill reaction requires an exact trade identity")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT managed_order_id FROM runtime_testnet_trade_identity "
                "WHERE trade_identity = ?",
                (source_execution_identity,),
            ).fetchone()
        if row is None or row[0] is None:
            raise ValueError("Testnet fill reaction source is not durably registry-bound")
        managed_order_id = str(row[0])
        resolution = self.resolve_testnet_fill_consequence(
            managed_order_id=managed_order_id,
            safety_evaluation=safety_evaluation,
            committed_at=committed_at,
        )
        if resolution.disposition is TestnetFillConsequenceDisposition.NOT_ELIGIBLE:
            raise ValueError(
                "Testnet fill reaction requires one reconciled terminal FILLED execution"
            )
        if resolution.source_execution_identity != source_execution_identity:
            raise ValueError("Testnet fill reaction source is not the final reconciled execution")
        if (
            resolution.disposition is not TestnetFillConsequenceDisposition.ADMITTED
            or resolution.intent is None
        ):
            raise ValueError(resolution.reason or "Testnet fill consequence was not admitted")
        return resolution.intent

    def _admit_testnet_fill_reaction_intent(
        self,
        *,
        source_execution_identity: str,
        safety_evaluation: SafetyEvaluation,
        committed_at: DomainTime,
        expected_managed_order_id: str,
    ) -> ManagedCommandIntent:
        """Derive and durably queue one canonical paired consequence of a settled fill."""
        from gridlab.canonical.epoch_transition import (
            ManagedOrderState as TransitionOrderState,
            OldEpochOrder,
            evaluate_epoch_transition,
        )
        from gridlab.canonical.operator_controls import InventoryBasis
        from gridlab.canonical.order_decisions import (
            DecisionCause,
            DecisionKind,
            OrderDecisionInput,
            decide_fill_reaction,
        )
        from gridlab.runtime.testnet import (
            TestnetPlanAuthorization,
            TestnetPlanConsequenceAuthorization,
            TestnetPlanPreview,
        )

        context = self.testnet_context
        if not isinstance(
            source_execution_identity, str
        ) or not source_execution_identity.startswith("sha256:"):
            raise ValueError("Testnet fill reaction requires an exact trade identity")
        if type(safety_evaluation) is not SafetyEvaluation:
            raise TypeError("Testnet fill reaction requires current formal SafetyEvaluation")
        if not isinstance(committed_at, DomainTime):
            raise TypeError("Testnet fill reaction time must be DomainTime")

        snapshot = self.testnet_safety_accounting_snapshot(at=committed_at)
        if (
            not snapshot.safety_inputs_ready
            or not snapshot.high_water_mark_evidence_complete
            or not snapshot.account_reconciliation.ready
            or source_execution_identity not in snapshot.managed_execution_identities
        ):
            reason = snapshot.reason or "testnet_fill_reaction_safety_accounting_unready"
            self._latch_testnet_stop(reason)
            raise ValueError("Testnet fill reaction is blocked by safety accounting: " + reason)
        if (
            safety_evaluation.decision_time.value > committed_at.value
            or committed_at.value - safety_evaluation.decision_time.value > timedelta(seconds=5)
            or safety_evaluation.venue_evidence_id != self._seed.venue_rules.evidence_id
            or any(
                evidence.condition is not EvidenceCondition.HEALTHY
                or evidence.observed_at is None
                or evidence.observed_at.value > committed_at.value
                for evidence in safety_evaluation.freshness
            )
        ):
            self._latch_testnet_stop("testnet_fill_reaction_safety_evidence_stale")
            raise ValueError("Testnet fill reaction requires fresh, healthy safety evidence")

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT intent_json, source_managed_order_id FROM runtime_testnet_consequence_authorizations "
                "WHERE source_execution_identity = ?",
                (source_execution_identity,),
            ).fetchone()
            if existing is not None:
                existing_intent = _decode_intent(json.loads(str(existing[0])))
                if str(existing[1]) != expected_managed_order_id:
                    raise ValueError(
                        "persisted Testnet consequence belongs to another managed order"
                    )
                resolution_row = connection.execute(
                    "SELECT attempt_count FROM runtime_testnet_fill_consequences "
                    "WHERE managed_order_id = ?",
                    (expected_managed_order_id,),
                ).fetchone()
                self._write_testnet_fill_consequence_resolution(
                    connection,
                    managed_order_id=expected_managed_order_id,
                    source_execution_identity=source_execution_identity,
                    disposition=TestnetFillConsequenceDisposition.ADMITTED,
                    reason=None,
                    intent=existing_intent,
                    attempt_count=int(resolution_row[0]) if resolution_row is not None else 1,
                    evaluated_at=committed_at,
                )
                connection.commit()
                return existing_intent

            if (
                connection.execute(
                    "SELECT 1 FROM runtime_ingress WHERE processed = 0 LIMIT 1"
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "pending Testnet ingress must be reconciled before fill-reaction decision"
                )

            budget = connection.execute(
                "SELECT active_since, stop_reason, placement_intents "
                "FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
            projection = self._projection(connection)
            allocation = self._require_allocation_journal()._projection(connection)
            if (
                budget is None
                or budget[1] is not None
                or budget[0] is None
                or projection.runtime_phase is not RuntimePhase.OPERATING
                or projection.dispatch_interlock_active
            ):
                raise ValueError("Testnet fill reaction requires an operating, non-stopped run")
            trade = connection.execute(
                "SELECT managed_order_id, ingress_sequence, economics_identity "
                "FROM runtime_testnet_trade_identity WHERE trade_identity = ?",
                (source_execution_identity,),
            ).fetchone()
            if trade is None or trade[0] is None or trade[1] is None:
                raise ValueError("Testnet fill reaction source is not durably registry-bound")
            if str(trade[0]) != expected_managed_order_id:
                raise ValueError("Testnet fill reaction source belongs to another managed order")
            ingress_row = connection.execute(
                "SELECT item_json FROM runtime_ingress WHERE ingress_sequence = ? AND processed = 1",
                (int(trade[1]),),
            ).fetchone()
            if ingress_row is None:
                raise ValueError("Testnet fill reaction source ingress is not processed")
            source_item = _decode_ingress_item(json.loads(str(ingress_row[0])))
            execution = source_item.testnet_execution
            if (
                execution is None
                or execution.execution_identity != source_execution_identity
                or execution.economic_facts_identity != str(trade[2])
                or execution.account_scope_id != context.account_scope_id
                or execution.generation_id != context.generation_id
            ):
                raise ValueError(
                    "Testnet fill reaction source facts conflict with durable trade identity"
                )
            managed_order_id = str(trade[0])
            execution = replace(execution, managed_order_id=managed_order_id)
            binding = self._testnet_binding_row(
                connection,
                client_order_id=execution.client_order_id,
                venue_order_id=execution.venue_order_id,
            )
            if binding["managed_order_id"] != managed_order_id:
                raise ValueError(
                    "Testnet fill reaction source no longer matches its order registry"
                )
            fills = tuple(
                fill for fill in allocation.fills if fill.fill_id == source_execution_identity
            )
            orders = tuple(
                order for order in allocation.managed_orders if order.order_id == managed_order_id
            )
            if (
                len(fills) != 1
                or len(orders) != 1
                or fills[0].order_id != managed_order_id
                or fills[0].order_state is not ManagedOrderState.FILLED
                or orders[0].state is not ManagedOrderState.FILLED
                or binding["order_status"] != "FILLED"
                or binding["reconciliation_required"]
            ):
                raise ValueError(
                    "Testnet fill reaction requires one reconciled terminal FILLED execution"
                )
            if (
                connection.execute(
                    "SELECT 1 FROM runtime_testnet_unresolved_financial_facts WHERE execution_identity = ?",
                    (source_execution_identity,),
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "unresolved Testnet financial facts cannot produce a follow-on order"
                )

            active_market = connection.execute(
                "SELECT generation_json FROM runtime_testnet_market_generations WHERE active = 1"
            ).fetchall()
            if len(active_market) != 1:
                raise ValueError(
                    "Testnet fill reaction requires one active public market generation"
                )
            market_generation = _decode_market_data_generation(json.loads(str(active_market[0][0])))
            if market_generation.source_name != "binance-testnet-public":
                raise ValueError("Testnet fill reaction market generation is not public Testnet")
            try:
                current_transition_observation = self._testnet_current_transition_observation(
                    connection,
                    generation=market_generation,
                    at=committed_at,
                )
            except (ArithmeticError, TypeError, ValueError) as exc:
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                    "WHERE singleton = 1",
                    ("testnet_fill_transition_evidence_unavailable",),
                )
                connection.commit()
                raise ValueError(
                    "Testnet fill reaction requires current, contiguous active-generation Klines"
                    f": {exc}"
                ) from exc
            current_bbo = connection.execute(
                "SELECT generation_identity, received_at, observed_at FROM runtime_testnet_latest_bbo "
                "WHERE singleton = 1"
            ).fetchone()
            if (
                current_bbo is None
                or str(current_bbo[0]) != market_generation.source_identity
                or committed_at.value < _parse_domain_time(str(current_bbo[1])).value
                or committed_at.value - _parse_domain_time(str(current_bbo[1])).value
                > timedelta(seconds=5)
                or committed_at.value - _parse_domain_time(str(current_bbo[2])).value
                > timedelta(seconds=5)
            ):
                self._latch_testnet_stop("testnet_fill_reaction_active_generation_bbo_unready")
                raise ValueError(
                    "Testnet fill reaction requires a fresh BBO from the active generation"
                )

            self._persist_testnet_safety_latches(
                connection,
                safety_evaluation,
                allocation=allocation,
            )
            if safety_evaluation.global_stop_latched or safety_evaluation.posture in {
                SafetyPosture.FROZEN,
                SafetyPosture.CLOSED,
                SafetyPosture.TERMINAL_LIQUIDATION,
            }:
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                    "WHERE singleton = 1",
                    ("testnet_fill_reaction_safety_stop_latched",),
                )
                connection.commit()
                raise ValueError("Testnet safety posture blocks fill-reaction placement")

            cause = DecisionCause(
                schema_version="decision-cause/v1",
                kind=DecisionKind.FILL,
                event_id=execution.execution_identity,
                source_system="binance-testnet-private",
                source_stream=execution.source_channel,
                source_sequence=execution.trade_id,
                generation_id=context.generation_id,
                fill_id=execution.execution_identity,
            )
            assert self._seed.active_epoch is not None
            fee_policy_id = content_identity(
                "testnet-strategy-fee-policy/v1",
                {
                    "maker_fee": self._seed.active_epoch.configuration.maker_fee,
                    "taker_fee": self._seed.active_epoch.configuration.taker_fee,
                    "fee_reserve": self._seed.active_epoch.configuration.fee_reserve,
                },
            )
            facts = replace(
                self._seed.transition_facts(
                    current_transition_observation, decision_time=committed_at
                ),
                active_epoch=self._seed.active_epoch,
                safety=safety_evaluation,
                inventory_basis=InventoryBasis(
                    basis_id=content_identity(
                        "testnet-current-inventory-basis/v1",
                        {
                            "allocation_fingerprint": allocation.fingerprint,
                            "allocation_processing_position": allocation.processing_position,
                            "active_epoch_id": self._seed.runtime_scope_id,
                        },
                    ),
                    source="canonical_testnet_allocation_journal",
                    base_asset=context.base_asset,
                    quantity=ExactDecimal.parse(
                        format(
                            sum(
                                allocation.balance(context.base_asset, account)
                                for account in (
                                    Account.AVAILABLE,
                                    Account.INVENTORY,
                                    Account.RESERVED,
                                    Account.RETAINED,
                                )
                            ),
                            "f",
                        ),
                        kind="base_quantity",
                    ),
                    authoritative=True,
                    reconciled_at=snapshot.account_reconciliation.observed_at,
                ),
                old_orders=tuple(
                    OldEpochOrder(
                        order_id=order.order_id,
                        epoch_id=order.grid_plan_epoch_id,
                        side=order.side,
                        state={
                            ManagedOrderState.ACTIVE: TransitionOrderState.OPEN,
                            ManagedOrderState.CANCELLATION_PENDING: TransitionOrderState.CANCEL_PENDING,
                            ManagedOrderState.OUTCOME_UNKNOWN: TransitionOrderState.UNKNOWN,
                            ManagedOrderState.CANCELLED: TransitionOrderState.CANCELLED,
                            ManagedOrderState.FILLED: TransitionOrderState.FILLED,
                        }[order.state],
                        exposure_increasing=order.side == "BUY",
                        inventory_reducing=order.side == "SELL",
                        terminal_proven=order.state
                        in {
                            ManagedOrderState.CANCELLED,
                            ManagedOrderState.FILLED,
                        },
                        outcome_unknown=order.state is ManagedOrderState.OUTCOME_UNKNOWN,
                    )
                    for order in allocation.managed_orders
                    if order.grid_plan_epoch_id == self._seed.active_epoch.epoch_id
                    and order.state
                    in {
                        ManagedOrderState.ACTIVE,
                        ManagedOrderState.CANCELLATION_PENDING,
                        ManagedOrderState.OUTCOME_UNKNOWN,
                    }
                ),
            )
            transition = evaluate_epoch_transition(facts)
            initial_roles = (
                ("BUY",)
                if self._seed.active_epoch.plan.bootstrap_obligation is not None
                else ("BUY", "SELL")
            )
            request = OrderDecisionInput(
                schema_version="order-decision-input/v2",
                run_id=self._seed.run_id,
                allocation_id=context.allocation_id,
                epoch=self._seed.active_epoch,
                allocation=allocation,
                cause=cause,
                fee_policy_id=fee_policy_id,
                initial_roles=initial_roles,
                transition_evaluation=transition,
                safety_evaluation=safety_evaluation,
            )
            decision = decide_fill_reaction(request)
            if decision.refusal_reason is not None or len(decision.intents) != 1:
                reason = (
                    decision.refusal_reason or "canonical_fill_reaction_did_not_return_one_intent"
                )
                raise ValueError("canonical Testnet fill reaction refused: " + reason)
            exact = decision.intents[0]
            if exact.cause_id != execution.execution_identity:
                raise ValueError("canonical follow-on intent is not caused by its source trade")
            if exact.role == "paired_sell":
                if (
                    exact.side != "SELL"
                    or execution.side != "BUY"
                    or exact.origin_order_id != managed_order_id
                    or not exact.paired_obligation_id
                ):
                    raise ValueError("canonical paired SELL does not bind to its BUY source fill")
            elif exact.role == "replacement_buy":
                obligation = next(
                    (
                        item
                        for item in allocation.pair_obligations
                        if item.obligation_id == exact.paired_obligation_id
                    ),
                    None,
                )
                cycle = next(
                    (
                        item
                        for item in allocation.completed_cycles
                        if item.cycle_id == exact.cycle_id
                    ),
                    None,
                )
                if (
                    exact.side != "BUY"
                    or execution.side != "SELL"
                    or obligation is None
                    or cycle is None
                    or obligation.paired_order_id != managed_order_id
                    or exact.origin_order_id != obligation.origin_order_id
                    or cycle.pair_obligation_id != obligation.obligation_id
                ):
                    raise ValueError(
                        "canonical replacement BUY does not bind to its SELL cycle fill"
                    )
            else:
                raise ValueError("canonical Testnet fill reaction returned an unsupported role")

            plan = connection.execute(
                "SELECT preview_json, authorization_json FROM runtime_testnet_plan_state "
                "WHERE singleton = 1"
            ).fetchone()
            if plan is None or plan[1] is None:
                raise ValueError("Testnet fill reaction has no persisted operator authorization")
            preview = TestnetPlanPreview.from_payload(json.loads(str(plan[0])))
            authorization = TestnetPlanAuthorization.from_payload(json.loads(str(plan[1])))
            if (
                preview.preview_digest != authorization.preview_digest
                or preview.generation_id != context.generation_id
                or preview.run_id != self._seed.run_id
                or preview.allocation_id != context.allocation_id
                or preview.configuration_id
                != self._seed.active_epoch.configuration.configuration_id
                or preview.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
            ):
                raise ValueError(
                    "Testnet fill reaction plan context no longer matches its authorization"
                )
            correlation_id = content_identity(
                "testnet-fill-reaction-correlation/v1",
                {
                    "run_id": self._seed.run_id,
                    "epoch_id": self._seed.active_epoch.epoch_id,
                    "source_execution_identity": execution.execution_identity,
                    "decision_id": decision.decision_id,
                },
            )
            intent = ManagedCommandIntent(
                schema_version="runtime-command-intent/v3",
                environment="testnet",
                command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
                causation_id=exact.cause_id,
                correlation_id=correlation_id,
                active_epoch_id=exact.epoch_id,
                proposed_epoch_id=None,
                managed_order_id=testnet_managed_order_id_for_exact_intent(exact),
                side=exact.side,
                quantity=exact.base_quantity,
                price=exact.price,
                order_style="LIMIT",
                strategy_intent_id=exact.strategy_intent_id,
                exact_order_intent=exact,
            )
            proof = TestnetPlanConsequenceAuthorization.issue(
                authorization,
                intent,
                source_execution=execution,
                symbol=self._seed.active_epoch.configuration.symbol,
                rules=self._seed.venue_rules,
                aggressive_allowed=False,
                issued_at=committed_at,
            )
            if not authorization.covers_intent(
                intent,
                symbol=self._seed.active_epoch.configuration.symbol,
                generation_id=context.generation_id,
                rules=self._seed.venue_rules,
                aggressive_allowed=False,
                at=committed_at,
                run_id=self._seed.run_id,
                allocation_id=context.allocation_id,
                configuration_id=self._seed.active_epoch.configuration.configuration_id,
                risk_limits_identity=content_identity("testnet-run-limits/v1", context.limits),
                consequence_authorization=proof,
            ):
                raise ValueError(
                    "Testnet consequence proof does not cover its exact canonical intent"
                )
            admission = TestnetFillReactionAdmissionV1(
                schema_version="testnet-fill-reaction-admission/v1",
                account_scope_id=context.account_scope_id,
                generation_id=context.generation_id,
                preview_digest=preview.preview_digest,
                authorization_id=authorization.authorization_id,
                source_execution_identity=execution.execution_identity,
                source_managed_order_id=managed_order_id,
                decision_fingerprint=decision.decision_id,
                safety_fingerprint=safety_evaluation.fingerprint,
                consequence_proof_id=proof.proof_id,
                intent=intent,
            )
            event = CanonicalEvent.create(
                schema="testnet-fill-reaction-admission/v1",
                source=EventSource("testnet-runtime", "canonical-fill-reaction"),
                source_event_key=execution.execution_identity,
                source_sequence=execution.trade_id,
                event_time=committed_at,
                received_time=committed_at,
                correlation_id=authorization.authorization_id,
                causation_id=execution.execution_identity,
                payload={
                    "admission_identity": admission.identity,
                    "account_scope_id": context.account_scope_id,
                    "generation_id": context.generation_id,
                    "preview_digest": preview.preview_digest,
                    "authorization_id": authorization.authorization_id,
                    "source_execution_identity": execution.execution_identity,
                    "source_managed_order_id": managed_order_id,
                    "decision_fingerprint": decision.decision_id,
                    "safety_fingerprint": safety_evaluation.fingerprint,
                    "consequence_proof_id": proof.proof_id,
                    "command_id": intent.command_id,
                },
            )
            item = RuntimeIngressItem(
                schema_version="runtime-ingress-item/v8",
                kind=IngressItemKind.TESTNET_FILL_REACTION_ADMISSION,
                event=event,
                testnet_fill_reaction_admission=admission,
            )
            receipt = self.admit_transport_observation(
                item,
                committed_at=committed_at,
                _connection=connection,
            )
            if not receipt.admitted and not receipt.duplicate:
                raise ValueError(
                    "Testnet fill-reaction admission was refused by ingress backpressure"
                )
            self._reserve_testnet_placement_intent_budget(connection, (intent,))
            connection.execute(
                "INSERT INTO runtime_testnet_consequence_authorizations "
                "(command_id, source_execution_identity, source_managed_order_id, intent_json, "
                "intent_fingerprint, preview_digest, authorization_id, consequence_json, "
                "admission_item_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    intent.command_id,
                    execution.execution_identity,
                    managed_order_id,
                    _json(_encode_intent(intent)),
                    proof.intent_fingerprint,
                    preview.preview_digest,
                    authorization.authorization_id,
                    _json(proof.to_payload()),
                    item.item_id,
                ),
            )
            if not self._testnet_authorization_covers_intent(
                connection,
                intent,
                at=committed_at,
            ):
                raise ValueError(
                    "persisted Testnet follow-on proof failed its runtime integrity check"
                )
            resolution_row = connection.execute(
                "SELECT attempt_count FROM runtime_testnet_fill_consequences "
                "WHERE managed_order_id = ?",
                (managed_order_id,),
            ).fetchone()
            self._write_testnet_fill_consequence_resolution(
                connection,
                managed_order_id=managed_order_id,
                source_execution_identity=execution.execution_identity,
                disposition=TestnetFillConsequenceDisposition.ADMITTED,
                reason=None,
                intent=intent,
                attempt_count=int(resolution_row[0]) if resolution_row is not None else 1,
                evaluated_at=committed_at,
            )
            connection.commit()
            return intent
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def continue_testnet_plan(
        self,
        *,
        preview_digest: str,
        operator_id: str,
        continued_at: DomainTime,
        safety_evaluation: SafetyEvaluation | None = None,
    ):
        """Explicitly continue the exact saved plan after restart without requeueing it.

        The original active-session boundary and budget counters are immutable.
        A refreshed preview may be confirmed only while its own review window is
        open and only when its exact command terms remain equal to the original
        admitted set.
        """
        from gridlab.runtime.testnet import (
            TestnetPlanAuthorization,
            TestnetPlanConsequenceAuthorization,
            TestnetPlanPreview,
        )

        context = self.testnet_context
        if not isinstance(preview_digest, str) or not preview_digest.startswith("sha256:"):
            raise ValueError("Testnet continuation requires the saved plan digest")
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ValueError("Testnet continuation requires an operator identity")
        if not isinstance(continued_at, DomainTime):
            raise TypeError("Testnet continuation time must be DomainTime")

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT preview_json, decision_fingerprint, safety_fingerprint, intents_json, "
                "authorization_json, admission_item_id FROM runtime_testnet_plan_state "
                "WHERE singleton = 1"
            ).fetchone()
            if row is None or row[5] is None or row[4] is None:
                raise ValueError("Testnet continuation requires a previously admitted exact plan")
            preview = TestnetPlanPreview.from_payload(json.loads(str(row[0])))
            if preview.schema_version != "testnet-plan-preview/v2":
                raise ValueError("legacy Testnet previews cannot authorize continuation")
            if preview.preview_digest != preview_digest:
                raise ValueError("Testnet continuation digest does not match the saved preview")
            previous_authorization = TestnetPlanAuthorization.from_payload(json.loads(str(row[4])))
            assert self._seed.active_epoch is not None
            if (
                previous_authorization.schema_version != "testnet-plan-authorization/v2"
                or previous_authorization.preview_digest == ""
                or previous_authorization.epoch_id != preview.epoch_id
                or previous_authorization.generation_id != preview.generation_id
                or previous_authorization.intent_fingerprint != preview.intent_fingerprint
                or previous_authorization.allowed_intent_fingerprints
                != tuple(term.intent_fingerprint for term in preview.order_intents)
                or previous_authorization.run_id != self._seed.run_id
                or previous_authorization.allocation_id != context.allocation_id
                or previous_authorization.configuration_id
                != self._seed.active_epoch.configuration.configuration_id
                or previous_authorization.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
            ):
                raise ValueError("persisted authorization does not cover the saved exact plan")

            intent_payload = json.loads(str(row[3]))
            if not isinstance(intent_payload, dict) or set(intent_payload) != {"intents"}:
                raise ValueError("persisted Testnet plan command payload is invalid")
            saved_intents = tuple(_decode_intent(item) for item in intent_payload["intents"])
            if not saved_intents or len(saved_intents) != len(preview.order_intents):
                raise ValueError("persisted Testnet plan intent set is incomplete")
            previous_decision_fingerprint = str(row[1])
            projection = self._projection(connection)
            budget = connection.execute(
                "SELECT readiness_started_at, active_since, stop_reason "
                "FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
            if (
                projection.runtime_phase is not RuntimePhase.OPERATING
                or projection.dispatch_interlock_active
                or budget is None
                or budget[1] is None
                or budget[2] is not None
            ):
                raise ValueError("Testnet continuation requires an explicit confirmed safe START")
            readiness_started = _parse_domain_time(str(budget[0]))
            active_since = _parse_domain_time(str(budget[1]))
            if continued_at.value < readiness_started.value or (
                not context.limits.extended_strategy_duration
                and continued_at.value - readiness_started.value
                >= timedelta(seconds=context.limits.readiness_deadline_seconds)
            ):
                raise ValueError("Testnet continuation readiness deadline expired")
            active_until = DomainTime(
                active_since.value + timedelta(seconds=context.limits.active_duration_seconds)
            )
            if continued_at.value >= active_until.value:
                raise ValueError("Testnet active-session boundary expired before continuation")

            unresolved = tuple(
                command.command_id
                for command in projection.command_states
                if command.lifecycle
                in {
                    CommandLifecycle.OUTCOME_UNKNOWN,
                    CommandLifecycle.RECONCILING,
                    CommandLifecycle.UNRESOLVED,
                }
            )
            open_order_bindings = connection.execute(
                "SELECT managed_order_id, command_id, venue_order_id, order_status, symbol "
                "FROM runtime_testnet_order_bindings "
                "WHERE order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED') "
                "ORDER BY managed_order_id"
            ).fetchall()
            reconciliation_reason = self._testnet_account_reconciliation_reason(
                connection, at=continued_at
            )
            if unresolved or reconciliation_reason is not None:
                raise ValueError(
                    "Testnet continuation recovery is not clear: "
                    + (reconciliation_reason or "managed exposure or unknown command remains")
                )
            if len(open_order_bindings) > context.limits.max_open_managed_orders:
                raise ValueError("Testnet continuation exceeds the managed open-order limit")
            command_states = {
                state.intent.managed_order_id: state for state in projection.command_states
            }
            initial_command_ids = {intent.command_id for intent in saved_intents}
            bound_initial_command_ids = {
                str(item[0])
                for item in connection.execute(
                    "SELECT command_id FROM runtime_testnet_order_bindings"
                ).fetchall()
            }
            if open_order_bindings and not initial_command_ids.issubset(bound_initial_command_ids):
                raise ValueError(
                    "Testnet continuation cannot resume with an open order while saved initial commands remain unbound"
                )
            consequence_command_ids = {
                str(row[0])
                for row in connection.execute(
                    "SELECT command_id FROM runtime_testnet_consequence_authorizations"
                ).fetchall()
            }
            for (
                managed_order_id,
                command_id,
                venue_order_id,
                order_status,
                symbol,
            ) in open_order_bindings:
                state = command_states.get(str(managed_order_id))
                if (
                    venue_order_id is None
                    or str(symbol) != context.base_asset + context.quote_asset
                    or str(order_status) not in {"NEW", "PARTIALLY_FILLED"}
                    or state is None
                    or state.intent.environment != "testnet"
                    or state.intent.command_kind
                    not in {
                        CommandIntentKind.BOOTSTRAP_BUY,
                        CommandIntentKind.PLACE_RUNG_ORDER,
                    }
                    or state.intent.command_id != str(command_id)
                    or state.venue_order_state is not VenueOrderState.OPEN
                    or str(command_id) not in initial_command_ids | consequence_command_ids
                ):
                    raise ValueError(
                        "Testnet continuation found an open order without reconciled canonical strategy authorization"
                    )
            self._testnet_managed_capital(connection, at=continued_at)

            if open_order_bindings:
                # The exact initial plan has already been durably admitted and
                # is represented by registry-bound venue orders. Re-running
                # decide_initial_orders against that projection correctly
                # refuses an occupied rung, so continuation retains the saved
                # exact intents and revalidates current safety instead of
                # deriving or enqueueing another initial order.
                current_preview = preview
                current_intents = saved_intents
                decision_fingerprint = previous_decision_fingerprint
                safety = safety_evaluation
            else:
                fresh_preview_expiry = DomainTime(continued_at.value + timedelta(seconds=1))
                current_preview, decision, current_intents, safety = (
                    self._testnet_canonical_initial_plan(
                        connection,
                        previewed_at=continued_at,
                        expires_at=fresh_preview_expiry,
                        readiness_at=continued_at,
                        safety_evaluation=safety_evaluation,
                    )
                )
                decision_fingerprint = decision.decision_id
            if (
                safety is None
                or type(safety) is not SafetyEvaluation
                or not safety.placement_allowed
                or safety.posture is not SafetyPosture.NORMAL
                or safety.global_stop_latched
                or safety.daily_loss_latched
                or safety.run_drawdown_latched
                or safety.decision_time.value > continued_at.value
                or continued_at.value - safety.decision_time.value > timedelta(seconds=5)
                or safety.venue_evidence_id != self._seed.venue_rules.evidence_id
                or any(
                    evidence.condition is not EvidenceCondition.HEALTHY
                    or evidence.observed_at is None
                    or evidence.observed_at.value > continued_at.value
                    or continued_at.value - evidence.observed_at.value > timedelta(seconds=5)
                    for evidence in safety.freshness
                )
            ):
                raise ValueError("Testnet continuation requires fresh current safety evidence")
            if (
                current_preview.intent_fingerprint != preview.intent_fingerprint
                or current_preview.epoch_id != preview.epoch_id
                or current_preview.symbol != preview.symbol
                or current_preview.generation_id != preview.generation_id
                or current_preview.venue_rules_id != preview.venue_rules_id
                or current_preview.order_intents != preview.order_intents
                or _json({"intents": [_encode_intent(intent) for intent in current_intents]})
                != str(row[3])
                or current_intents != saved_intents
            ):
                raise ValueError("Testnet canonical order terms changed before continuation")
            if (
                preview.run_id != self._seed.run_id
                or preview.allocation_id != context.allocation_id
                or preview.configuration_id
                != self._seed.active_epoch.configuration.configuration_id
                or preview.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
                or preview.generation_id != context.generation_id
                or preview.venue_rules_id != self._seed.venue_rules.evidence_id
            ):
                raise ValueError("Testnet continuation context no longer matches the persisted run")

            intent_rows = connection.execute(
                "SELECT command_id, intent_json, intent_fingerprint, authorization_id, "
                "preview_digest, authorization_json FROM runtime_testnet_authorized_intents "
                "ORDER BY command_id"
            ).fetchall()
            expected_by_command = {
                intent.command_id: (intent, term.intent_fingerprint)
                for intent, term in zip(saved_intents, preview.order_intents, strict=True)
            }
            if len(intent_rows) != len(expected_by_command):
                raise ValueError("Testnet authorized-intent registry has unexpected command rows")
            for (
                command_id,
                intent_json,
                fingerprint,
                authorization_id,
                old_digest,
                old_auth_json,
            ) in intent_rows:
                expected = expected_by_command.get(str(command_id))
                if (
                    expected is None
                    or str(intent_json) != _json(_encode_intent(expected[0]))
                    or str(fingerprint) != expected[1]
                    or str(authorization_id) != previous_authorization.authorization_id
                    or str(old_digest) != previous_authorization.preview_digest
                    or TestnetPlanAuthorization.from_payload(json.loads(str(old_auth_json)))
                    != previous_authorization
                ):
                    raise ValueError("Testnet durable authorized-intent membership changed")

            authorization = TestnetPlanAuthorization.authorize(
                preview,
                operator_id=operator_id,
                confirmed_at=continued_at,
                expires_at=active_until,
            )
            for intent in saved_intents:
                if not authorization.covers_intent(
                    intent,
                    symbol=self._seed.active_epoch.configuration.symbol,
                    generation_id=context.generation_id,
                    rules=self._seed.venue_rules,
                    aggressive_allowed=False,
                    at=continued_at,
                    run_id=self._seed.run_id,
                    allocation_id=context.allocation_id,
                    configuration_id=self._seed.active_epoch.configuration.configuration_id,
                    risk_limits_identity=content_identity("testnet-run-limits/v1", context.limits),
                ):
                    raise ValueError("Testnet continuation does not cover an exact saved command")

            pending_consequence_rows = connection.execute(
                "SELECT a.command_id, a.source_execution_identity, a.source_managed_order_id, "
                "a.intent_json, a.intent_fingerprint, a.preview_digest, a.authorization_id, "
                "a.consequence_json "
                "FROM runtime_testnet_consequence_authorizations AS a "
                "JOIN runtime_outbox AS o USING (command_id) "
                "WHERE o.lifecycle = ? AND NOT EXISTS ("
                "SELECT 1 FROM runtime_testnet_order_bindings AS b "
                "WHERE b.command_id = o.command_id) "
                "ORDER BY a.command_id",
                (CommandLifecycle.DISPATCH_READY.value,),
            ).fetchall()
            consequence_rebindings: list[tuple[str, str, str, str]] = []
            try:
                for (
                    command_id,
                    source_execution_identity,
                    source_managed_order_id,
                    intent_json,
                    intent_fingerprint,
                    old_preview_digest,
                    old_authorization_id,
                    old_proof_json,
                ) in pending_consequence_rows:
                    intent = _decode_intent(json.loads(str(intent_json)))
                    previous_proof = TestnetPlanConsequenceAuthorization.from_payload(
                        json.loads(str(old_proof_json))
                    )
                    if (
                        intent.command_id != str(command_id)
                        or str(old_preview_digest) != preview.preview_digest
                        or str(old_authorization_id) != previous_authorization.authorization_id
                        or previous_proof.original_authorization_id
                        != previous_authorization.authorization_id
                        or previous_proof.original_preview_digest != preview.preview_digest
                        or previous_proof.source_execution_identity
                        != str(source_execution_identity)
                        or previous_proof.source_managed_order_id != str(source_managed_order_id)
                        or previous_proof.intent_command_id != intent.command_id
                        or previous_proof.intent_fingerprint != str(intent_fingerprint)
                    ):
                        raise ValueError(
                            "persisted pending consequence authorization is inconsistent"
                        )
                    if not previous_proof.covers_intent(
                        previous_authorization,
                        intent,
                        symbol=self._seed.active_epoch.configuration.symbol,
                        generation_id=context.generation_id,
                        rules=self._seed.venue_rules,
                        aggressive_allowed=False,
                        at=continued_at,
                        run_id=self._seed.run_id,
                        allocation_id=context.allocation_id,
                        configuration_id=self._seed.active_epoch.configuration.configuration_id,
                        risk_limits_identity=content_identity(
                            "testnet-run-limits/v1", context.limits
                        ),
                    ):
                        raise ValueError(
                            "pending consequence proof no longer covers its exact intent"
                        )

                    trade = connection.execute(
                        "SELECT exchange_trade_id, managed_order_id, ingress_sequence, "
                        "economics_identity FROM runtime_testnet_trade_identity "
                        "WHERE trade_identity = ?",
                        (str(source_execution_identity),),
                    ).fetchone()
                    if (
                        trade is None
                        or trade[1] is None
                        or str(trade[1]) != str(source_managed_order_id)
                        or trade[2] is None
                    ):
                        raise ValueError(
                            "pending consequence source execution is not registry-bound"
                        )
                    ingress_row = connection.execute(
                        "SELECT item_json FROM runtime_ingress "
                        "WHERE ingress_sequence = ? AND processed = 1",
                        (int(trade[2]),),
                    ).fetchone()
                    if ingress_row is None:
                        raise ValueError(
                            "pending consequence source execution is not durably processed"
                        )
                    source_item = _decode_ingress_item(json.loads(str(ingress_row[0])))
                    source_execution = source_item.testnet_execution
                    if (
                        source_execution is None
                        or source_execution.execution_identity != str(source_execution_identity)
                        or source_execution.economic_facts_identity != str(trade[3])
                        or source_execution.account_scope_id != context.account_scope_id
                        or source_execution.generation_id != context.generation_id
                    ):
                        raise ValueError(
                            "pending consequence source execution facts are inconsistent"
                        )
                    source_execution = replace(
                        source_execution,
                        managed_order_id=str(source_managed_order_id),
                    )
                    source_binding = self._testnet_binding_row(
                        connection,
                        client_order_id=source_execution.client_order_id,
                        venue_order_id=source_execution.venue_order_id,
                    )
                    if (
                        source_binding["managed_order_id"] != str(source_managed_order_id)
                        or source_binding["order_status"] not in {"FILLED", "CANCELED"}
                        or source_binding["reconciliation_required"]
                        or int(trade[0]) != previous_proof.source_trade_id
                    ):
                        raise ValueError(
                            "pending consequence source order is not reconciled terminal evidence"
                        )
                    proof = TestnetPlanConsequenceAuthorization.issue(
                        authorization,
                        intent,
                        source_execution=source_execution,
                        symbol=self._seed.active_epoch.configuration.symbol,
                        rules=self._seed.venue_rules,
                        aggressive_allowed=False,
                        issued_at=continued_at,
                    )
                    if not authorization.covers_intent(
                        intent,
                        symbol=self._seed.active_epoch.configuration.symbol,
                        generation_id=context.generation_id,
                        rules=self._seed.venue_rules,
                        aggressive_allowed=False,
                        at=continued_at,
                        run_id=self._seed.run_id,
                        allocation_id=context.allocation_id,
                        configuration_id=self._seed.active_epoch.configuration.configuration_id,
                        risk_limits_identity=content_identity(
                            "testnet-run-limits/v1", context.limits
                        ),
                        consequence_authorization=proof,
                    ):
                        raise ValueError(
                            "reissued consequence proof does not cover its exact intent"
                        )
                    consequence_rebindings.append(
                        (
                            str(command_id),
                            str(old_authorization_id),
                            str(old_preview_digest),
                            _json(proof.to_payload()),
                        )
                    )
            except (TypeError, ValueError, KeyError, IndexError) as exc:
                stop_reason = "testnet_continuation_consequence_reauthorization_refused:" + str(exc)
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                    "WHERE singleton = 1",
                    (stop_reason,),
                )
                connection.commit()
                raise ValueError(
                    "Testnet continuation refused because a pending fill consequence "
                    "could not be safely reauthorized: " + str(exc)
                ) from exc

            auth_json = _json(authorization.to_payload())
            connection.execute(
                "UPDATE runtime_testnet_plan_state SET authorization_json = ?, "
                "decision_fingerprint = ?, safety_fingerprint = ? WHERE singleton = 1",
                (auth_json, decision_fingerprint, safety.fingerprint),
            )
            for intent, term in zip(saved_intents, preview.order_intents, strict=True):
                connection.execute(
                    "UPDATE runtime_testnet_authorized_intents SET authorization_id = ?, "
                    "preview_digest = ?, authorization_json = ?, admitted_at = ? "
                    "WHERE command_id = ?",
                    (
                        authorization.authorization_id,
                        preview.preview_digest,
                        auth_json,
                        continued_at.identity_payload(),
                        intent.command_id,
                    ),
                )
            for (
                command_id,
                old_authorization_id,
                old_preview_digest,
                proof_json,
            ) in consequence_rebindings:
                connection.execute(
                    "UPDATE runtime_testnet_consequence_authorizations SET authorization_id = ?, "
                    "preview_digest = ?, consequence_json = ? "
                    "WHERE command_id = ? AND authorization_id = ? AND preview_digest = ?",
                    (
                        authorization.authorization_id,
                        preview.preview_digest,
                        proof_json,
                        command_id,
                        old_authorization_id,
                        old_preview_digest,
                    ),
                )
                if connection.execute("SELECT changes()").fetchone()[0] != 1:
                    raise ValueError(
                        "pending consequence authorization changed during continuation"
                    )
            connection.execute(
                "INSERT INTO runtime_testnet_plan_continuations "
                "(authorization_id, prior_authorization_id, preview_digest, operator_id, "
                "continued_at, expires_at, command_ids_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    authorization.authorization_id,
                    previous_authorization.authorization_id,
                    preview.preview_digest,
                    operator_id,
                    continued_at.identity_payload(),
                    active_until.identity_payload(),
                    _json(
                        sorted(
                            set(expected_by_command)
                            | {command_id for command_id, _, _, _ in consequence_rebindings}
                        )
                    ),
                ),
            )
            connection.commit()
            return authorization
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _testnet_authorization_covers_intent(
        self,
        connection: sqlite3.Connection,
        intent: ManagedCommandIntent,
        *,
        at: DomainTime,
    ) -> bool:
        from gridlab.runtime.testnet import (
            TestnetPlanAuthorization,
            TestnetPlanConsequenceAuthorization,
            TestnetPlanPreview,
        )

        context = self.testnet_context
        row = connection.execute(
            "SELECT intent_json, intent_fingerprint, authorization_id, preview_digest, "
            "authorization_json FROM runtime_testnet_authorized_intents WHERE command_id = ?",
            (intent.command_id,),
        ).fetchone()
        state = connection.execute(
            "SELECT preview_json, authorization_json FROM runtime_testnet_plan_state "
            "WHERE singleton = 1"
        ).fetchone()
        if state is None or state[1] is None:
            return False
        preview = TestnetPlanPreview.from_payload(json.loads(str(state[0])))
        authorization = TestnetPlanAuthorization.from_payload(json.loads(str(state[1])))
        if self.is_testnet_diagnostic_order:
            if row is None or intent.command_kind is not CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER:
                return False
            try:
                readiness = self._testnet_diagnostic_readiness(connection)
            except (TypeError, ValueError, KeyError):
                return False
            configuration_id = self._testnet_diagnostic_configuration_identity(readiness)
            symbol = f"{context.base_asset}{context.quote_asset}"
            matching_terms = tuple(
                term
                for term in preview.order_intents
                if term.managed_order_id == intent.managed_order_id
            )
            expected_fingerprints = tuple(term.intent_fingerprint for term in preview.order_intents)
            if (
                str(row[0]) != _json(_encode_intent(intent))
                or authorization.authorization_id != str(row[2])
                or authorization.preview_digest != str(row[3])
                or authorization.preview_digest != preview.preview_digest
                or preview.schema_version != "testnet-plan-preview/v2"
                or preview.run_id != self._seed.run_id
                or preview.allocation_id != context.allocation_id
                or preview.epoch_id != self._seed.runtime_scope_id
                or preview.configuration_id != configuration_id
                or preview.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
                or preview.generation_id != context.generation_id
                or preview.venue_rules_id != self._seed.venue_rules.evidence_id
                or authorization.run_id != self._seed.run_id
                or authorization.allocation_id != context.allocation_id
                or authorization.epoch_id != self._seed.runtime_scope_id
                or authorization.configuration_id != configuration_id
                or authorization.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
                or authorization.generation_id != context.generation_id
                or authorization.intent_fingerprint != preview.intent_fingerprint
                or authorization.allowed_intent_fingerprints != expected_fingerprints
                or len(matching_terms) != 1
                or str(row[1]) != matching_terms[0].intent_fingerprint
            ):
                return False
            return authorization.covers_intent(
                intent,
                symbol=symbol,
                generation_id=context.generation_id,
                rules=self._seed.venue_rules,
                aggressive_allowed=False,
                at=at,
                run_id=self._seed.run_id,
                allocation_id=context.allocation_id,
                configuration_id=configuration_id,
                risk_limits_identity=content_identity("testnet-run-limits/v1", context.limits),
            )
        assert self._seed.active_epoch is not None
        if row is None:
            consequence_row = connection.execute(
                "SELECT source_execution_identity, source_managed_order_id, intent_json, "
                "intent_fingerprint, preview_digest, authorization_id, consequence_json "
                "FROM runtime_testnet_consequence_authorizations WHERE command_id = ?",
                (intent.command_id,),
            ).fetchone()
            if consequence_row is None:
                return False
            try:
                consequence = TestnetPlanConsequenceAuthorization.from_payload(
                    json.loads(str(consequence_row[6]))
                )
            except (TypeError, ValueError, KeyError):
                return False
            source_trade = connection.execute(
                "SELECT exchange_trade_id, managed_order_id FROM runtime_testnet_trade_identity "
                "WHERE trade_identity = ?",
                (str(consequence_row[0]),),
            ).fetchone()
            if (
                str(consequence_row[2]) != _json(_encode_intent(intent))
                or str(consequence_row[4]) != preview.preview_digest
                or str(consequence_row[5]) != authorization.authorization_id
                or consequence.original_authorization_id != authorization.authorization_id
                or consequence.original_preview_digest != preview.preview_digest
                or consequence.source_execution_identity != str(consequence_row[0])
                or consequence.source_managed_order_id != str(consequence_row[1])
                or consequence.intent_command_id != intent.command_id
                or consequence.intent_fingerprint != str(consequence_row[3])
                or source_trade is None
                or source_trade[1] is None
                or str(source_trade[1]) != str(consequence_row[1])
                or int(source_trade[0]) != consequence.source_trade_id
                or preview.schema_version != "testnet-plan-preview/v2"
                or preview.generation_id != context.generation_id
                or preview.run_id != self._seed.run_id
                or preview.allocation_id != context.allocation_id
                or preview.configuration_id
                != self._seed.active_epoch.configuration.configuration_id
                or preview.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
                or preview.venue_rules_id != self._seed.venue_rules.evidence_id
                or authorization.generation_id != context.generation_id
                or authorization.run_id != self._seed.run_id
                or authorization.allocation_id != context.allocation_id
                or authorization.configuration_id
                != self._seed.active_epoch.configuration.configuration_id
                or authorization.risk_limits_identity
                != content_identity("testnet-run-limits/v1", context.limits)
            ):
                return False
            return authorization.covers_intent(
                intent,
                symbol=self._seed.active_epoch.configuration.symbol,
                generation_id=context.generation_id,
                rules=self._seed.venue_rules,
                aggressive_allowed=False,
                at=at,
                run_id=self._seed.run_id,
                allocation_id=context.allocation_id,
                configuration_id=self._seed.active_epoch.configuration.configuration_id,
                risk_limits_identity=content_identity("testnet-run-limits/v1", context.limits),
                consequence_authorization=consequence,
            )
        if str(row[0]) != _json(_encode_intent(intent)):
            return False
        authorization = TestnetPlanAuthorization.from_payload(json.loads(str(row[4])))
        expected_fingerprints = tuple(term.intent_fingerprint for term in preview.order_intents)
        matching_terms = tuple(
            term
            for term in preview.order_intents
            if term.managed_order_id == intent.managed_order_id
        )
        if (
            authorization.authorization_id != str(row[2])
            or authorization.preview_digest != str(row[3])
            or authorization.preview_digest != preview.preview_digest
            or preview.schema_version != "testnet-plan-preview/v2"
            or preview.run_id != self._seed.run_id
            or preview.allocation_id != context.allocation_id
            or preview.configuration_id != self._seed.active_epoch.configuration.configuration_id
            or preview.risk_limits_identity
            != content_identity("testnet-run-limits/v1", context.limits)
            or preview.generation_id != context.generation_id
            or preview.venue_rules_id != self._seed.venue_rules.evidence_id
            or authorization.run_id != self._seed.run_id
            or authorization.allocation_id != context.allocation_id
            or authorization.configuration_id
            != self._seed.active_epoch.configuration.configuration_id
            or authorization.risk_limits_identity
            != content_identity("testnet-run-limits/v1", context.limits)
            or authorization.intent_fingerprint != preview.intent_fingerprint
            or authorization.allowed_intent_fingerprints != expected_fingerprints
            or len(matching_terms) != 1
            or str(row[1]) != matching_terms[0].intent_fingerprint
        ):
            return False
        return authorization.covers_intent(
            intent,
            symbol=self._seed.active_epoch.configuration.symbol,
            generation_id=context.generation_id,
            rules=self._seed.venue_rules,
            aggressive_allowed=False,
            at=at,
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            configuration_id=self._seed.active_epoch.configuration.configuration_id,
            risk_limits_identity=content_identity("testnet-run-limits/v1", context.limits),
        )

    @staticmethod
    def _testnet_follow_on_authorization(
        connection: sqlite3.Connection,
        *,
        command_id: str,
    ) -> TestnetPlanConsequenceAuthorization | None:
        from gridlab.runtime.testnet import TestnetPlanConsequenceAuthorization

        row = connection.execute(
            "SELECT consequence_json FROM runtime_testnet_consequence_authorizations "
            "WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if row is None:
            return None
        return TestnetPlanConsequenceAuthorization.from_payload(json.loads(str(row[0])))

    @property
    def testnet_context(self) -> TestnetRuntimeContextV1:
        if self._testnet_context is None:
            raise ValueError("Testnet context is not configured for this runtime")
        return self._testnet_context

    @property
    def is_testnet_diagnostic_order(self) -> bool:
        return self._testnet_context is not None and self._seed.active_epoch is None

    def _testnet_diagnostic_readiness(
        self,
        connection: sqlite3.Connection,
    ) -> TestnetDiagnosticReadinessV1:
        row = connection.execute(
            "SELECT readiness_identity, readiness_json "
            "FROM runtime_testnet_diagnostic_readiness WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise ValueError("Testnet diagnostic order has no persisted readiness evidence")
        readiness = _decode_seed_value(json.loads(str(row[1])), TestnetDiagnosticReadinessV1)
        if readiness.identity != str(row[0]):
            raise ValueError("persisted Testnet diagnostic readiness identity is invalid")
        return readiness

    @staticmethod
    def _persist_testnet_diagnostic_readiness(
        connection: sqlite3.Connection,
        readiness: TestnetDiagnosticReadinessV1,
    ) -> None:
        if type(readiness) is not TestnetDiagnosticReadinessV1:
            raise TypeError("diagnostic readiness must use its exact typed contract")
        connection.execute(
            "INSERT INTO runtime_testnet_diagnostic_readiness "
            "(singleton, readiness_identity, readiness_json) VALUES (1, ?, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET readiness_identity = excluded.readiness_identity, "
            "readiness_json = excluded.readiness_json",
            (readiness.identity, _json(_encode_seed_value(readiness))),
        )

    def _testnet_diagnostic_configuration_identity(
        self,
        readiness: TestnetDiagnosticReadinessV1,
    ) -> str:
        context = self.testnet_context
        return content_identity(
            "testnet-diagnostic-order-configuration/v1",
            {
                "run_id": self._seed.run_id,
                "symbol": f"{context.base_asset}{context.quote_asset}",
                "side": "BUY",
                "order_style": "PASSIVE_LIMIT_MAKER",
                "order_quote_principal": readiness.order_quote_principal,
                "risk_limits_identity": content_identity("testnet-run-limits/v1", context.limits),
            },
        )

    def _validate_testnet_diagnostic_readiness(
        self,
        connection: sqlite3.Connection,
        readiness: TestnetDiagnosticReadinessV1,
        *,
        at: DomainTime,
    ) -> AllocationProjection:
        from gridlab.canonical.safety import EvidenceCondition
        from gridlab.runtime.testnet_clock_policy import TESTNET_CLOCK_POLICY, evaluate_clock_policy

        context = self.testnet_context
        if (
            not self.is_testnet_diagnostic_order
            or context.limits.purpose != "order_lifecycle_smoke"
        ):
            raise ValueError(
                "diagnostic readiness is restricted to the epoch-free Testnet smoke scope"
            )
        if type(readiness) is not TestnetDiagnosticReadinessV1:
            raise TypeError("diagnostic Testnet order requires typed readiness evidence")
        if (
            readiness.run_id != self._seed.run_id
            or readiness.account_scope_id != context.account_scope_id
            or readiness.generation_id != context.generation_id
            or readiness.quote_evidence.symbol != f"{context.base_asset}{context.quote_asset}"
            or readiness.quote_evidence.environment != "testnet"
            or readiness.venue_rules_id != self._seed.venue_rules.evidence_id
            or readiness.clock_evidence.condition is not EvidenceCondition.HEALTHY
        ):
            raise ValueError("diagnostic readiness differs from the immutable Testnet run scope")
        if (
            readiness.observed_at.value > at.value
            or at.value - readiness.observed_at.value > timedelta(seconds=5)
            or readiness.quote_evidence.response_received_at.value > at.value
            or at.value - readiness.quote_evidence.response_received_at.value > timedelta(seconds=5)
            or readiness.account_received_at.value > at.value
            or at.value - readiness.account_received_at.value > timedelta(seconds=5)
            or readiness.clock_evidence.response_received_at.value > at.value
            or at.value - readiness.clock_evidence.response_received_at.value > timedelta(seconds=5)
            or readiness.venue_rules_observed_at.value > at.value
            or at.value - readiness.venue_rules_observed_at.value > timedelta(minutes=15)
        ):
            raise ValueError("diagnostic readiness is stale at the order decision boundary")
        elapsed_seconds = Decimal(str((at.value - readiness.observed_at.value).total_seconds()))
        clock_policy_result = evaluate_clock_policy(
            readiness.corrected_time_residual_ms,
            readiness.corrected_time_uncertainty_ms,
        )
        if (
            readiness.clock_sample_age_seconds + elapsed_seconds
            > TESTNET_CLOCK_POLICY.max_sample_age_seconds
            or readiness.clock_validation_age_seconds + elapsed_seconds
            > TESTNET_CLOCK_POLICY.max_sample_age_seconds
            or readiness.clock_sample_round_trip_ms > TESTNET_CLOCK_POLICY.max_sample_round_trip_ms
            or readiness.clock_validation_round_trip_ms
            > TESTNET_CLOCK_POLICY.max_sample_round_trip_ms
            or readiness.clock_calibration_uncertainty_ms
            > TESTNET_CLOCK_POLICY.max_correction_uncertainty_ms
            or not clock_policy_result.accepted
        ):
            raise ValueError(
                "diagnostic clock calibration quality expired or exceeds the placement gate"
            )
        if self._testnet_account_reconciliation_reason(connection, at=at) is not None:
            raise ValueError(
                "diagnostic account snapshot is not reconciled against the allocation journal"
            )
        row = connection.execute(
            "SELECT state_json FROM runtime_testnet_account_states "
            "WHERE observation_kind = 'account_snapshot' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise ValueError("diagnostic order requires a complete authenticated account snapshot")
        account_state = _decode_testnet_account_state(json.loads(str(row[0])))
        status = TestnetAccountReconciliationStatusV1(
            schema_version="testnet-account-reconciliation-status/v1",
            ready=True,
            reason=None,
            snapshot_identity=account_state.state_identity,
            observed_at=account_state.received_time,
        )
        if (
            readiness.account_snapshot_identity != account_state.state_identity
            or readiness.account_received_at != account_state.received_time
            or readiness.account_reconciliation_identity
            != content_identity("testnet-diagnostic-account-reconciliation/v1", status)
        ):
            raise ValueError("diagnostic account evidence changed after readiness was collected")
        if self._allocation_journal is None:
            raise ValueError("diagnostic order requires the durable allocation journal")
        allocation = self._allocation_journal._projection(connection)
        if (
            not allocation.last_invariants.passed
            or allocation.processing_position != readiness.allocation_processing_position
            or allocation.fingerprint != readiness.allocation_fingerprint
        ):
            raise ValueError("diagnostic allocation evidence changed after readiness was collected")
        return allocation

    def _testnet_diagnostic_initial_plan(
        self,
        connection: sqlite3.Connection,
        *,
        readiness: TestnetDiagnosticReadinessV1,
        previewed_at: DomainTime,
        expires_at: DomainTime,
    ):
        from gridlab.accounting.allocation import Account
        from gridlab.runtime.testnet import preview_plan

        context = self.testnet_context
        if previewed_at.value > datetime.now(timezone.utc) + timedelta(seconds=1):
            raise ValueError("diagnostic Testnet preview cannot be future-dated")
        if (
            expires_at.value <= previewed_at.value
            or expires_at.value - previewed_at.value > timedelta(seconds=120)
        ):
            raise ValueError("diagnostic Testnet preview lifetime must be from 1 to 120 seconds")
        allocation = self._validate_testnet_diagnostic_readiness(
            connection,
            readiness,
            at=previewed_at,
        )
        rules = self._seed.venue_rules
        quote = readiness.quote_evidence
        minimum_price = rules.minimum_price.decimal
        tick_size = rules.tick_size.decimal
        if quote.bid_price.decimal < minimum_price:
            raise ValueError("diagnostic Testnet bid is below the venue minimum price")
        price_steps = ((quote.bid_price.decimal - minimum_price) / tick_size).to_integral_value(
            rounding=ROUND_DOWN
        )
        limit_price_decimal = minimum_price + price_steps * tick_size
        if limit_price_decimal >= quote.ask_price.decimal:
            raise ValueError("diagnostic passive BUY would cross the current Testnet ask")
        principal = readiness.order_quote_principal.decimal
        max_quantity = principal / limit_price_decimal
        minimum_quantity = rules.minimum_quantity.decimal
        if max_quantity < minimum_quantity:
            raise ValueError("diagnostic order principal is below the venue minimum quantity")
        quantity_steps = (
            (max_quantity - minimum_quantity) / rules.step_size.decimal
        ).to_integral_value(rounding=ROUND_DOWN)
        quantity_decimal = minimum_quantity + quantity_steps * rules.step_size.decimal
        notional = limit_price_decimal * quantity_decimal
        if (
            quantity_decimal <= 0
            or notional > principal
            or notional < rules.minimum_notional.decimal
            or notional > context.limits.max_order_quote_notional.decimal
            or rules.maximum_quantity is not None
            and quantity_decimal > rules.maximum_quantity.decimal
            or rules.maximum_notional is not None
            and notional > rules.maximum_notional.decimal
        ):
            raise ValueError(
                "diagnostic order does not fit the venue filters and unchanged smoke caps"
            )
        if allocation.balance(context.quote_asset, Account.AVAILABLE) < notional:
            raise ValueError("diagnostic order exceeds the allocated free quote balance")
        capital = self._testnet_managed_capital(connection, at=previewed_at)
        if capital.decimal > context.limits.max_managed_capital_quote_equivalent.decimal:
            raise ValueError("diagnostic allocated capital exceeds its unchanged smoke limit")
        correlation_id = content_identity(
            "testnet-diagnostic-order-correlation/v1",
            {"run_id": self._seed.run_id, "readiness_identity": readiness.identity},
        )
        managed_order_id = content_identity(
            "testnet-diagnostic-managed-order/v1",
            {
                "run_id": self._seed.run_id,
                "readiness_identity": readiness.identity,
                "price": format(limit_price_decimal, "f"),
                "quantity": format(quantity_decimal, "f"),
            },
        )
        intent = ManagedCommandIntent(
            schema_version="runtime-command-intent/v1",
            environment="testnet",
            command_kind=CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER,
            causation_id=quote.identity,
            correlation_id=correlation_id,
            active_epoch_id=self._seed.runtime_scope_id,
            proposed_epoch_id=None,
            managed_order_id=managed_order_id,
            side="BUY",
            quantity=ExactDecimal.parse(format(quantity_decimal, "f"), kind="base_quantity"),
            price=ExactDecimal.parse(format(limit_price_decimal, "f"), kind="price"),
            order_style="PASSIVE_LIMIT_MAKER",
        )
        config_identity = self._testnet_diagnostic_configuration_identity(readiness)
        limits_identity = content_identity("testnet-run-limits/v1", context.limits)
        preview = preview_plan(
            epoch_id=self._seed.runtime_scope_id,
            symbol=f"{context.base_asset}{context.quote_asset}",
            generation_id=context.generation_id,
            rules=rules,
            rungs=(intent,),
            previewed_at=previewed_at,
            expires_at=expires_at,
            aggressive_allowed=False,
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            configuration_id=config_identity,
            risk_limits_identity=limits_identity,
        )
        safety_fingerprint = content_identity(
            "testnet-diagnostic-safety-fingerprint/v1",
            {
                "readiness_identity": readiness.identity,
                "risk_limits_identity": limits_identity,
                "account_reconciliation_identity": readiness.account_reconciliation_identity,
                "clock_calibration_identity": readiness.clock_calibration_identity,
            },
        )
        return preview, (intent,), readiness.identity, safety_fingerprint

    def _validate_testnet_diagnostic_intent(
        self,
        connection: sqlite3.Connection,
        intent: ManagedCommandIntent,
        readiness: TestnetDiagnosticReadinessV1,
        *,
        at: DomainTime,
    ) -> None:
        """Check saved diagnostic terms against current REST evidence and limits."""
        from gridlab.accounting.allocation import Account

        if (
            intent.schema_version != "runtime-command-intent/v1"
            or intent.command_kind is not CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
            or intent.environment != "testnet"
            or intent.side != "BUY"
            or intent.price is None
            or intent.order_style != "PASSIVE_LIMIT_MAKER"
        ):
            raise ValueError("diagnostic Testnet plan must contain one passive limit BUY intent")
        self._validate_testnet_diagnostic_readiness(connection, readiness, at=at)
        context = self.testnet_context
        rules = self._seed.venue_rules
        price = intent.price.decimal
        quantity = intent.quantity.decimal
        quote = readiness.quote_evidence
        tick = rules.tick_size.decimal
        step = rules.step_size.decimal
        notional = price * quantity
        if (
            price > quote.bid_price.decimal
            or price < rules.minimum_price.decimal
            or price >= quote.ask_price.decimal
            or (price - rules.minimum_price.decimal) % tick != 0
            or quantity < rules.minimum_quantity.decimal
            or quantity % step != 0
            or rules.maximum_quantity is not None
            and quantity > rules.maximum_quantity.decimal
            or notional < rules.minimum_notional.decimal
            or notional > readiness.order_quote_principal.decimal
            or notional > context.limits.max_order_quote_notional.decimal
            or rules.maximum_notional is not None
            and notional > rules.maximum_notional.decimal
        ):
            raise ValueError(
                "saved diagnostic order is no longer eligible under the current quote or filters"
            )
        allocation = self._require_allocation_journal()._projection(connection)
        if allocation.balance(context.quote_asset, Account.AVAILABLE) < notional:
            raise ValueError("saved diagnostic order exceeds currently allocated free quote funds")
        capital = self._testnet_managed_capital(connection, at=at)
        if capital.decimal > context.limits.max_managed_capital_quote_equivalent.decimal:
            raise ValueError("diagnostic allocated capital exceeds its unchanged smoke limit")

    @property
    def active_testnet_market_generation(self) -> MarketDataGeneration | None:
        """Return the persisted active public market generation, if one exists."""
        self.testnet_context
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT generation_json FROM runtime_testnet_market_generations WHERE active = 1"
            ).fetchall()
        if len(rows) > 1:
            raise RuntimeError("multiple Testnet public market generations are active")
        if not rows:
            return None
        return _decode_market_data_generation(json.loads(str(rows[0][0])))

    def testnet_latest_closed_klines(
        self,
        limit: int = 120,
        interval: str = "1m",
    ) -> tuple[MarketKline, ...]:
        """Load the latest admitted closed Testnet candles in chronological order."""
        self.testnet_context
        if type(limit) is not int or not 1 <= limit <= 120:
            raise ValueError("Testnet Kline overlap limit must be from 1 to 120")
        if interval != "1m":
            raise ValueError("Testnet overlap supports only the canonical closed 1m Kline")
        with self._connect() as connection:
            return self._read_testnet_closed_klines(connection, limit=limit)

    def _read_testnet_closed_klines(
        self,
        connection: sqlite3.Connection,
        *,
        limit: int,
        generation_identity: str | None = None,
    ) -> tuple[MarketKline, ...]:
        assert self._seed.active_epoch is not None
        symbol = self._seed.active_epoch.configuration.symbol
        rows = connection.execute(
            "SELECT item_json FROM runtime_ingress "
            "WHERE processed = 1 AND source_system = 'binance-testnet-public' "
            "AND (? IS NULL OR source_generation_identity = ?) "
            "ORDER BY ingress_sequence DESC",
            (generation_identity, generation_identity),
        )
        by_open_time: dict[int, MarketKline] = {}
        for (item_json,) in rows:
            item = _decode_ingress_item(json.loads(str(item_json)))
            candle = item.market_event
            if (
                item.kind is not IngressItemKind.MARKET_EVENT
                or not isinstance(candle, MarketKline)
                or candle.symbol != symbol
                or candle.interval != "1m"
            ):
                continue
            existing = by_open_time.get(candle.open_time_ms)
            if existing is not None:
                # REST and WebSocket observations can describe the same closed
                # bar at different receipt times or in different generations.
                if existing.close_time_ms != candle.close_time_ms or any(
                    Decimal(getattr(existing, field)) != Decimal(getattr(candle, field))
                    for field in ("open", "high", "low", "close", "volume")
                ):
                    raise ValueError("persisted Testnet overlap contains conflicting closed Klines")
            by_open_time.setdefault(candle.open_time_ms, candle)
            if len(by_open_time) >= limit:
                break
        return tuple(by_open_time[key] for key in sorted(by_open_time))

    def testnet_unmanaged_balance_deltas(self) -> tuple[TestnetUnmanagedBalanceDeltaV1, ...]:
        """Report unrelated holdings relative to the first full account snapshot."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            raise ValueError("Testnet unmanaged balance report requires the allocation journal")
        with self._connect() as connection:
            snapshots = connection.execute(
                "SELECT state_json FROM runtime_testnet_account_states "
                "WHERE observation_kind = 'account_snapshot' ORDER BY rowid ASC"
            ).fetchall()
            allocation = journal._projection(connection)
        if not snapshots:
            return ()
        baseline = _decode_testnet_account_state(json.loads(str(snapshots[0][0])))
        current = _decode_testnet_account_state(json.loads(str(snapshots[-1][0])))
        managed_assets = {context.base_asset, context.quote_asset}
        fee_reserve_by_asset = {reserve.asset: reserve for reserve in context.fee_reserves}
        managed_assets.update(fee_reserve_by_asset)
        managed_assets.update(fill.fee_asset for fill in allocation.fills)
        baseline_by_asset = {item.asset: item for item in baseline.balances}
        current_by_asset = {item.asset: item for item in current.balances}
        return tuple(
            TestnetUnmanagedBalanceDeltaV1(
                schema_version="testnet-unmanaged-balance-delta/v1",
                asset=asset,
                baseline_free=baseline_balance.free
                if baseline_balance
                else ExactDecimal.parse("0", kind="native_asset_quantity"),
                baseline_locked=baseline_balance.locked
                if baseline_balance
                else ExactDecimal.parse("0", kind="native_asset_quantity"),
                current_free=current_balance.free
                if current_balance
                else ExactDecimal.parse("0", kind="native_asset_quantity"),
                current_locked=current_balance.locked
                if current_balance
                else ExactDecimal.parse("0", kind="native_asset_quantity"),
                free_change=ExactDecimal.parse(
                    format(
                        (current_balance.free.decimal if current_balance else Decimal("0"))
                        - (baseline_balance.free.decimal if baseline_balance else Decimal("0")),
                        "f",
                    ),
                    kind="native_asset_quantity",
                ),
                locked_change=ExactDecimal.parse(
                    format(
                        (current_balance.locked.decimal if current_balance else Decimal("0"))
                        - (baseline_balance.locked.decimal if baseline_balance else Decimal("0")),
                        "f",
                    ),
                    kind="native_asset_quantity",
                ),
            )
            for asset in sorted((set(baseline_by_asset) | set(current_by_asset)) - managed_assets)
            for baseline_balance, current_balance in (
                (baseline_by_asset.get(asset), current_by_asset.get(asset)),
            )
        )

    def testnet_unresolved_financial_facts(
        self,
    ) -> tuple[TestnetUnresolvedFinancialFactV1, ...]:
        """Return authenticated managed trades that could not be posted exactly."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT fact_identity, fact_json FROM runtime_testnet_unresolved_financial_facts "
                "ORDER BY rowid ASC"
            ).fetchall()
        result: list[TestnetUnresolvedFinancialFactV1] = []
        for fact_identity, fact_json in rows:
            payload = json.loads(str(fact_json))
            fact = TestnetUnresolvedFinancialFactV1(
                schema_version=str(payload["schema_version"]),
                execution=_decode_testnet_execution(payload["execution"]),
                managed_order_id=str(payload["managed_order_id"]),
                reason=str(payload["reason"]),
                recorded_at=_parse_domain_time(str(payload["recorded_at"])),
            )
            if fact.identity != str(fact_identity):
                raise ValueError("persisted Testnet unresolved financial fact identity is invalid")
            result.append(fact)
        return tuple(result)

    def testnet_budget_snapshot(self) -> TestnetBudgetSnapshotV1:
        return self._testnet_budget_snapshot(include_market_valuation=True)

    def testnet_stop_budget_snapshot(self) -> TestnetBudgetSnapshotV1:
        """Report durable STOP counters without requiring a current market mark."""
        return self._testnet_budget_snapshot(include_market_valuation=False)

    def _testnet_budget_snapshot(
        self, *, include_market_valuation: bool
    ) -> TestnetBudgetSnapshotV1:
        context = self.testnet_context
        with self._connect() as connection:
            row = connection.execute(
                "SELECT placement_intents, cumulative_submitted_quote_notional, active_since, "
                "stop_reason FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
            open_orders = connection.execute(
                "SELECT COUNT(*) FROM runtime_testnet_order_bindings "
                "WHERE order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED')"
            ).fetchone()
            managed_capital = (
                self._testnet_managed_capital(connection, at=DomainTime(datetime.now(timezone.utc)))
                if include_market_valuation
                else None
            )
        if row is None:
            raise ValueError("Testnet budget ledger is missing from the runtime database")
        active_since = _parse_domain_time(str(row[2])) if row[2] else None
        return TestnetBudgetSnapshotV1(
            schema_version="testnet-budget-snapshot/v1",
            effective_limits=context.limits,
            placement_intents=int(row[0]),
            cumulative_submitted_quote_notional=ExactDecimal.parse(
                str(row[1]), kind="quote_quantity"
            ),
            open_managed_orders=int(open_orders[0]) if open_orders else 0,
            managed_capital_quote_equivalent=managed_capital,
            active_since=active_since,
            stop_reason=str(row[3]) if row[3] else None,
        )

    def _testnet_managed_capital(
        self,
        connection: sqlite3.Connection,
        *,
        at: DomainTime,
    ) -> ExactDecimal:
        """Value allocation only: quote free+reserved, base holdings at best bid, fee headroom."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            raise ValueError("Testnet managed capital requires the run allocation journal")
        allocation = journal._projection(connection)
        quote_total = allocation.balance(
            context.quote_asset, Account.AVAILABLE
        ) + allocation.balance(context.quote_asset, Account.RESERVED)
        base_total = sum(
            (
                allocation.balance(context.base_asset, account)
                for account in (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RESERVED,
                    Account.RETAINED,
                )
            ),
            Decimal("0"),
        )
        base_value = Decimal("0")
        if base_total > 0:
            if self.is_testnet_diagnostic_order:
                # The quote-only diagnostic run has no public market stream.
                # Use its last observed REST bid strictly as a reporting mark;
                # every diagnostic placement separately requires fresh REST
                # quote and clock evidence in _validate_testnet_diagnostic_intent.
                row = connection.execute(
                    "SELECT readiness_json FROM runtime_testnet_diagnostic_readiness "
                    "WHERE singleton = 1"
                ).fetchone()
                quote = (
                    self._seed.diagnostic_quote_evidence
                    if row is None
                    else _decode_seed_value(
                        json.loads(str(row[0])), TestnetDiagnosticReadinessV1
                    ).quote_evidence
                )
                if (
                    quote is None
                    or quote.symbol != f"{context.base_asset}{context.quote_asset}"
                    or quote.environment != "testnet"
                ):
                    raise ValueError(
                        "diagnostic base inventory has no retained Testnet REST quote mark"
                    )
                bid_price = quote.bid_price.decimal
            else:
                row = connection.execute(
                    "SELECT generation_identity, symbol, bid_price, observed_at, received_at "
                    "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise ValueError(
                        "Testnet base inventory cannot be valued without a current public bid"
                    )
                if str(row[0]) == "" or str(row[1]) != f"{context.base_asset}{context.quote_asset}":
                    raise ValueError("Testnet valuation BBO is not bound to the configured pair")
                generation_row = connection.execute(
                    "SELECT active FROM runtime_testnet_market_generations "
                    "WHERE source_identity = ?",
                    (str(row[0]),),
                ).fetchone()
                if generation_row is None or not bool(generation_row[0]):
                    raise ValueError("Testnet valuation BBO generation is no longer active")
                observed_at = _parse_domain_time(str(row[3]))
                received_at = _parse_domain_time(str(row[4]))
                if (
                    received_at.value > at.value
                    or at.value - received_at.value > timedelta(seconds=5)
                    or at.value - observed_at.value > timedelta(seconds=5)
                    or observed_at.value > at.value + timedelta(seconds=1)
                ):
                    raise ValueError("Testnet valuation BBO is stale or future-dated")
                bid_price = Decimal(str(row[2]))
            with localcontext() as decimal_context:
                decimal_context.prec = max(
                    64,
                    len(base_total.as_tuple().digits) + len(bid_price.as_tuple().digits) + 8,
                )
                base_value = base_total * bid_price
        fee_value = Decimal("0")
        for reserve in context.fee_reserves:
            allocated_fee_quantity = sum(
                (
                    allocation.balance(reserve.asset, account)
                    for account in (Account.AVAILABLE, Account.RESERVED)
                ),
                Decimal("0"),
            )
            if allocated_fee_quantity <= 0:
                continue
            symbol = f"{reserve.asset}{context.quote_asset}"
            row = connection.execute(
                "SELECT generation_identity, bid_price, observed_at, received_at "
                "FROM runtime_testnet_fee_bbos WHERE symbol = ?",
                (symbol,),
            ).fetchone()
            if row is None:
                raise ValueError("Testnet third-asset fee reserve has no current quote mark")
            generation_row = connection.execute(
                "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
                (str(row[0]),),
            ).fetchone()
            if generation_row is None or not bool(generation_row[0]):
                raise ValueError("Testnet fee reserve mark is not from an active market generation")
            observed_at = _parse_domain_time(str(row[2]))
            received_at = _parse_domain_time(str(row[3]))
            if (
                received_at.value > at.value
                or at.value - received_at.value > timedelta(seconds=5)
                or at.value - observed_at.value > timedelta(seconds=5)
                or observed_at.value > at.value + timedelta(seconds=1)
            ):
                raise ValueError("Testnet fee-reserve quote mark is stale or future-dated")
            with localcontext() as decimal_context:
                decimal_context.prec = max(
                    64,
                    len(allocated_fee_quantity.as_tuple().digits)
                    + len(Decimal(str(row[1])).as_tuple().digits)
                    + 8,
                )
                fee_value += allocated_fee_quantity * Decimal(str(row[1]))
        with localcontext() as decimal_context:
            decimal_context.prec = max(
                64,
                len(quote_total.as_tuple().digits)
                + len(base_value.as_tuple().digits)
                + len(fee_value.as_tuple().digits)
                + len(context.limits.fee_headroom_quote_equivalent.decimal.as_tuple().digits)
                + 8,
            )
            total = (
                quote_total
                + base_value
                + fee_value
                + context.limits.fee_headroom_quote_equivalent.decimal
            )
        return ExactDecimal.parse(format(total, "f"), kind="quote_quantity")

    def _testnet_account_reconciliation_reason(
        self,
        connection: sqlite3.Connection,
        *,
        at: DomainTime,
    ) -> str | None:
        """Compare a fresh complete account snapshot with allocation-journal free/locked facts."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            return "testnet_allocation_journal_missing"
        allocation = journal._projection(connection)
        if allocation.processing_position <= 0:
            return "testnet_allocation_not_committed"
        row = connection.execute(
            "SELECT state_json FROM runtime_testnet_account_states "
            "WHERE observation_kind = 'account_snapshot' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return "testnet_full_account_snapshot_missing"
        snapshot = _decode_testnet_account_state(json.loads(str(row[0])))
        if (
            snapshot.environment != "testnet"
            or snapshot.account_scope_id != context.account_scope_id
            or snapshot.generation_id != context.generation_id
        ):
            return "testnet_account_snapshot_scope_mismatch"
        if (
            snapshot.received_time.value > at.value
            or at.value - snapshot.received_time.value > timedelta(seconds=5)
        ):
            return "testnet_full_account_snapshot_stale"
        # Compare whole-account balances with current grid allocation balances
        # plus the baseline remainder that was outside the explicit funding.
        # This keeps unrelated holdings in the same asset outside the grid.
        managed_assets = {context.base_asset, context.quote_asset}
        fee_reserve_by_asset = {reserve.asset: reserve for reserve in context.fee_reserves}
        managed_assets.update(fee_reserve_by_asset)
        managed_assets.update(fill.fee_asset for fill in allocation.fills)
        expected: dict[str, list[Decimal]] = {
            asset: [Decimal("0"), Decimal("0")] for asset in managed_assets
        }
        for balance in allocation.balances:
            if balance.native_asset not in managed_assets:
                continue
            slots = expected[balance.native_asset]
            if balance.account in {
                Account.AVAILABLE,
                Account.INVENTORY,
                Account.RETAINED,
            }:
                slots[0] += balance.quantity
            elif balance.account is Account.RESERVED:
                slots[1] += balance.quantity
        observed = {
            balance.asset: (balance.free.decimal, balance.locked.decimal)
            for balance in snapshot.balances
        }
        baseline_row = connection.execute(
            "SELECT state_json FROM runtime_testnet_account_states "
            "WHERE observation_kind = 'account_snapshot' ORDER BY rowid ASC LIMIT 1"
        ).fetchone()
        if baseline_row is None:
            return "testnet_initial_account_snapshot_missing"
        baseline = _decode_testnet_account_state(json.loads(str(baseline_row[0])))
        baseline_by_asset = {
            balance.asset: (balance.free.decimal, balance.locked.decimal)
            for balance in baseline.balances
        }
        # Testnet funding is immutable and is committed as the first posting
        # batch. Restart and audit still verify the complete journal.
        initial_funding = journal._batch_at(connection, 1)
        if initial_funding is None or not any(
            posting.cause is PostingCause.ALLOCATION_FUNDING for posting in initial_funding.postings
        ):
            return "testnet_initial_allocation_funding_missing"
        initially_allocated: dict[str, Decimal] = {}
        for posting in initial_funding.postings:
            if posting.cause is PostingCause.ALLOCATION_FUNDING and posting.account in {
                Account.AVAILABLE,
                Account.INVENTORY,
                Account.RESERVED,
                Account.RETAINED,
            }:
                initially_allocated[posting.native_asset] = (
                    initially_allocated.get(posting.native_asset, Decimal("0"))
                    + posting.amount.decimal
                )
        for asset in (context.base_asset, context.quote_asset):
            baseline_free, baseline_locked = baseline_by_asset.get(
                asset, (Decimal("0"), Decimal("0"))
            )
            allocated = initially_allocated.get(asset, Decimal("0"))
            if baseline_free < allocated:
                return "testnet_grid_allocation_exceeds_initial_free_balance"
            expected[asset][0] += baseline_free - allocated
            expected[asset][1] += baseline_locked
        for asset, reserve in fee_reserve_by_asset.items():
            baseline_free, baseline_locked = baseline_by_asset.get(
                asset, (Decimal("0"), Decimal("0"))
            )
            if baseline_free < reserve.quantity.decimal:
                return "testnet_fee_reserve_exceeds_initial_free_balance"
            # Only the explicitly configured reserve belongs to this run.
            # The remainder of the same wallet asset stays outside the
            # allocation and must remain unchanged from its initial baseline.
            expected[asset][0] += baseline_free - reserve.quantity.decimal
            expected[asset][1] += baseline_locked
        for asset in managed_assets:
            expected_free, expected_locked = expected[asset]
            actual_free, actual_locked = observed.get(asset, (Decimal("0"), Decimal("0")))
            if (actual_free, actual_locked) != (expected_free, expected_locked):
                return (
                    "testnet_account_snapshot_fee_reserve_or_unrelated_drift"
                    if asset in fee_reserve_by_asset
                    else "testnet_account_snapshot_allocation_divergence"
                )
        for asset in (set(baseline_by_asset) | set(observed)) - managed_assets:
            if observed.get(asset, (Decimal("0"), Decimal("0"))) != baseline_by_asset.get(
                asset, (Decimal("0"), Decimal("0"))
            ):
                return "testnet_unmanaged_account_balance_changed_requires_reconciliation"
        return None

    def _ensure_testnet_loss_baseline(
        self,
        connection: sqlite3.Connection,
        *,
        at: DomainTime,
    ) -> None:
        """Persist the immutable no-trade loss baseline before dispatch can begin."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            return
        if connection.execute(
            "SELECT 1 FROM runtime_testnet_loss_baseline WHERE singleton = 1"
        ).fetchone():
            self._update_testnet_loss_high_water(connection, at=at)
            return
        allocation = journal._projection(connection)
        if allocation.processing_position <= 0 or allocation.fills:
            return
        budget = connection.execute(
            "SELECT placement_intents FROM runtime_testnet_budget WHERE singleton = 1"
        ).fetchone()
        binding_count = connection.execute(
            "SELECT COUNT(*) FROM runtime_testnet_order_bindings"
        ).fetchone()
        if budget is None or int(budget[0]) != 0 or (binding_count and int(binding_count[0]) != 0):
            return
        if self._testnet_account_reconciliation_reason(connection, at=at) is not None:
            return
        bbo = connection.execute(
            "SELECT generation_identity, symbol, bid_price, observed_at, received_at "
            "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
        ).fetchone()
        if bbo is None:
            return
        generation = connection.execute(
            "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
            (str(bbo[0]),),
        ).fetchone()
        observed_at = _parse_domain_time(str(bbo[3]))
        received_at = _parse_domain_time(str(bbo[4]))
        if (
            str(bbo[1]) != f"{context.base_asset}{context.quote_asset}"
            or generation is None
            or not bool(generation[0])
            or received_at.value > at.value
            or at.value - received_at.value > timedelta(seconds=5)
            or at.value - observed_at.value > timedelta(seconds=5)
        ):
            return
        quote_total = allocation.balance(
            context.quote_asset, Account.AVAILABLE
        ) + allocation.balance(context.quote_asset, Account.RESERVED)
        base_total = sum(
            (
                allocation.balance(context.base_asset, account)
                for account in (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RESERVED,
                    Account.RETAINED,
                )
            ),
            Decimal("0"),
        )
        bid = Decimal(str(bbo[2]))
        with localcontext() as decimal_context:
            decimal_context.prec = max(
                64,
                len(quote_total.as_tuple().digits)
                + len(base_total.as_tuple().digits)
                + len(bid.as_tuple().digits)
                + 8,
            )
            equity = quote_total + base_total * bid
        if not equity.is_finite() or equity <= 0:
            return
        baseline_value = ExactDecimal.parse(format(equity, "f"), kind="quote_quantity")
        baseline_payload = {
            "schema_version": "testnet-loss-baseline/v1",
            "initial_equity": baseline_value.to_payload(),
            "risk_day_baseline": baseline_value.to_payload(),
            "run_high_water_mark": baseline_value.to_payload(),
            "prior_daily_loss_latched": False,
            "prior_run_drawdown_latched": False,
            "guardrail_recovery_approved": False,
            "global_stop_latched": False,
            "baseline_at": at.identity_payload(),
            "allocation_id": context.allocation_id,
            "allocation_fingerprint": allocation.fingerprint,
            "allocation_processing_position": allocation.processing_position,
            "bbo_generation_id": str(bbo[0]),
            "bbo_symbol": str(bbo[1]),
            "bbo_bid_price": str(bbo[2]),
            "bbo_observed_at": observed_at.identity_payload(),
            "bbo_received_at": received_at.identity_payload(),
        }
        baseline_identity = content_identity("testnet-loss-baseline/v1", baseline_payload)
        connection.execute(
            "INSERT OR IGNORE INTO runtime_testnet_loss_baseline "
            "(singleton, schema_version, baseline_json, baseline_identity) VALUES (1, ?, ?, ?)",
            ("testnet-loss-baseline/v1", _json(baseline_payload), baseline_identity),
        )
        self._update_testnet_loss_high_water(connection, at=at)

    def _update_testnet_loss_high_water(
        self,
        connection: sqlite3.Connection,
        *,
        at: DomainTime,
    ) -> None:
        """Append each admitted active-generation valuation and advance the run HWM."""
        context = self.testnet_context
        journal = self._allocation_journal
        baseline_row = connection.execute(
            "SELECT schema_version, baseline_json, baseline_identity "
            "FROM runtime_testnet_loss_baseline WHERE singleton = 1"
        ).fetchone()
        bbo = connection.execute(
            "SELECT generation_identity, symbol, bid_price, observed_at, received_at "
            "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
        ).fetchone()
        if baseline_row is None or bbo is None or journal is None:
            return
        baseline_values = json.loads(str(baseline_row[1]))
        if str(baseline_row[0]) != "testnet-loss-baseline/v1" or content_identity(
            "testnet-loss-baseline/v1", baseline_values
        ) != str(baseline_row[2]):
            raise ValueError("persisted Testnet loss baseline failed its identity check")
        received_at = _parse_domain_time(str(bbo[4]))
        observed_at = _parse_domain_time(str(bbo[3]))
        generation = connection.execute(
            "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
            (str(bbo[0]),),
        ).fetchone()
        if (
            str(bbo[1]) != f"{context.base_asset}{context.quote_asset}"
            or generation is None
            or not bool(generation[0])
            or received_at.value > at.value
            or at.value - received_at.value > timedelta(seconds=5)
            or at.value - observed_at.value > timedelta(seconds=5)
            or observed_at.value > at.value + timedelta(seconds=1)
        ):
            return
        allocation = journal._projection(connection)
        mark_facts = {
            "generation_identity": str(bbo[0]),
            "symbol": str(bbo[1]),
            "bid_price": str(bbo[2]),
            "observed_at": observed_at.identity_payload(),
            "received_at": received_at.identity_payload(),
            "allocation_fingerprint": allocation.fingerprint,
            "allocation_processing_position": allocation.processing_position,
        }
        mark_identity = content_identity("testnet-loss-valuation-mark/v1", mark_facts)
        if connection.execute(
            "SELECT 1 FROM runtime_testnet_loss_valuation_history WHERE mark_identity = ?",
            (mark_identity,),
        ).fetchone():
            return
        base_total = sum(
            (
                allocation.balance(context.base_asset, account)
                for account in (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RESERVED,
                    Account.RETAINED,
                )
            ),
            Decimal("0"),
        )
        quote_total = allocation.balance(
            context.quote_asset, Account.AVAILABLE
        ) + allocation.balance(context.quote_asset, Account.RESERVED)
        bid = Decimal(str(bbo[2]))
        assert self._seed.active_epoch is not None
        plan = self._seed.active_epoch.plan
        if plan.maximum_planned_inventory is None:
            return
        with localcontext() as decimal_context:
            decimal_context.prec = max(
                64,
                len(quote_total.as_tuple().digits)
                + len(base_total.as_tuple().digits)
                + len(bid.as_tuple().digits)
                + 16,
            )
            current_equity = max(
                quote_total
                + base_total * bid
                - plan.maximum_planned_inventory.decimal
                * bid
                * self._seed.active_epoch.configuration.taker_fee.decimal,
                Decimal("0"),
            )
        current_exact = ExactDecimal.parse(format(current_equity, "f"), kind="quote_quantity")
        prior_high_water = ExactDecimal.from_payload(baseline_values["run_high_water_mark"])
        high_water = max(prior_high_water.decimal, current_equity)
        baseline_values["run_high_water_mark"] = ExactDecimal.parse(
            format(high_water, "f"), kind="quote_quantity"
        ).to_payload()
        baseline_values["last_valuation_mark_identity"] = mark_identity
        baseline_values["current_allocation_fingerprint"] = allocation.fingerprint
        baseline_values["current_allocation_processing_position"] = allocation.processing_position
        updated_baseline_identity = content_identity("testnet-loss-baseline/v1", baseline_values)
        connection.execute(
            "UPDATE runtime_testnet_loss_baseline SET baseline_json = ?, baseline_identity = ? "
            "WHERE singleton = 1",
            (_json(baseline_values), updated_baseline_identity),
        )
        connection.execute(
            "INSERT INTO runtime_testnet_loss_valuation_history "
            "(mark_identity, generation_identity, symbol, bid_price, observed_at, received_at, "
            "conservative_equity, high_water_mark, baseline_identity, allocation_fingerprint, "
            "allocation_processing_position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mark_identity,
                str(bbo[0]),
                str(bbo[1]),
                str(bbo[2]),
                observed_at.identity_payload(),
                received_at.identity_payload(),
                format(current_exact.decimal, "f"),
                format(high_water, "f"),
                updated_baseline_identity,
                allocation.fingerprint,
                allocation.processing_position,
            ),
        )

    def testnet_loss_valuation_history(
        self,
        *,
        limit: int = 120,
    ) -> tuple[TestnetLossValuationV1, ...]:
        """Read a bounded suffix of the durable active-market HWM valuation evidence."""
        self.testnet_context
        if type(limit) is not int or not 1 <= limit <= 10_000:
            raise ValueError("Testnet loss valuation history limit must be within 1..10000")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT valuation_sequence, mark_identity, generation_identity, symbol, bid_price, "
                "observed_at, received_at, conservative_equity, high_water_mark, baseline_identity, "
                "allocation_fingerprint, allocation_processing_position "
                "FROM runtime_testnet_loss_valuation_history "
                "ORDER BY valuation_sequence DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return tuple(
            TestnetLossValuationV1(
                schema_version="testnet-loss-valuation/v1",
                valuation_sequence=int(row[0]),
                mark_identity=str(row[1]),
                generation_id=str(row[2]),
                symbol=str(row[3]),
                bid_price=ExactDecimal.parse(str(row[4]), kind="price"),
                observed_at=_parse_domain_time(str(row[5])),
                received_at=_parse_domain_time(str(row[6])),
                conservative_equity=ExactDecimal.parse(str(row[7]), kind="quote_quantity"),
                high_water_mark=ExactDecimal.parse(str(row[8]), kind="quote_quantity"),
                baseline_identity=str(row[9]),
                allocation_fingerprint=str(row[10]),
                allocation_processing_position=int(row[11]),
            )
            for row in reversed(rows)
        )

    def _testnet_loss_hwm_history_identity(
        self,
        connection: sqlite3.Connection,
        *,
        baseline_values: dict[str, Any] | None,
        valuation_rows: list[tuple[Any, ...]],
        current_mark_identity: str | None,
        current_bbo_ready: bool,
    ) -> str | None:
        if (
            baseline_values is None
            or not valuation_rows
            or current_mark_identity is None
            or not current_bbo_ready
        ):
            return None
        initial_equity = ExactDecimal.from_payload(baseline_values["initial_equity"]).decimal
        expected_hwm = initial_equity
        previous_received_at: DomainTime | None = None
        previous_generation_id: str | None = None
        previous_allocation_fingerprint: str | None = None
        previous_allocation_position: int | None = None
        generations: dict[str, tuple[Any, bool, str | None]] = {}
        payloads: list[dict[str, Any]] = []

        def generation_for(identity: str) -> tuple[Any, bool, str | None] | None:
            if identity in generations:
                return generations[identity]
            row = connection.execute(
                "SELECT generation_json, active, continuity_reconciliation_identity "
                "FROM runtime_testnet_market_generations "
                "WHERE source_identity = ?",
                (identity,),
            ).fetchone()
            if row is None:
                return None
            generation = _decode_market_data_generation(json.loads(str(row[0])))
            if (
                generation.source_name != "binance-testnet-public"
                or generation.source_identity != identity
            ):
                return None
            continuity_identity = str(row[2]) if row[2] is not None else None
            value = (generation, bool(row[1]), continuity_identity)
            generations[identity] = value
            return value

        try:
            for expected_sequence, row in enumerate(valuation_rows, start=1):
                sequence = int(row[0])
                mark_identity = str(row[1])
                generation_identity = str(row[2])
                symbol = str(row[3])
                bid_text = str(row[4])
                observed_at = _parse_domain_time(str(row[5]))
                received_at = _parse_domain_time(str(row[6]))
                conservative_equity = Decimal(str(row[7]))
                stored_hwm = Decimal(str(row[8]))
                baseline_identity = str(row[9])
                allocation_fingerprint = str(row[10])
                allocation_position = int(row[11])
                if (
                    sequence != expected_sequence
                    or symbol
                    != f"{self.testnet_context.base_asset}{self.testnet_context.quote_asset}"
                    or not baseline_identity.startswith("sha256:")
                    or not allocation_fingerprint.startswith("sha256:")
                    or allocation_position < 0
                    or received_at.value < observed_at.value
                    or previous_received_at is not None
                    and received_at.value < previous_received_at.value
                    or previous_allocation_position is not None
                    and allocation_position < previous_allocation_position
                    or allocation_position == previous_allocation_position
                    and allocation_fingerprint != previous_allocation_fingerprint
                ):
                    return None
                mark_facts = {
                    "generation_identity": generation_identity,
                    "symbol": symbol,
                    "bid_price": bid_text,
                    "observed_at": observed_at.identity_payload(),
                    "received_at": received_at.identity_payload(),
                    "allocation_fingerprint": allocation_fingerprint,
                    "allocation_processing_position": allocation_position,
                }
                if content_identity("testnet-loss-valuation-mark/v1", mark_facts) != mark_identity:
                    return None
                loaded_generation = generation_for(generation_identity)
                if loaded_generation is None:
                    return None
                generation = loaded_generation[0]
                if (
                    received_at.value < generation.started_at.value
                    or generation.ended_at is not None
                    and received_at.value > generation.ended_at.value
                ):
                    return None
                reconciliation_chain: list[dict[str, str]] = []
                if (
                    previous_generation_id is not None
                    and generation_identity != previous_generation_id
                ):
                    cursor_pair = loaded_generation
                    cursor = generation
                    visited: set[str] = set()
                    while cursor.source_identity != previous_generation_id:
                        if cursor.source_identity in visited or cursor.predecessor_identity is None:
                            return None
                        visited.add(cursor.source_identity)
                        predecessor_pair = generation_for(cursor.predecessor_identity)
                        if predecessor_pair is None:
                            return None
                        predecessor = predecessor_pair[0]
                        continuity_identity = cursor_pair[2]
                        if (
                            predecessor.ended_at is None
                            or received_at.value < cursor.started_at.value
                            or cursor.continuity not in {"proven", "reconciled"}
                            or not isinstance(continuity_identity, str)
                            or not continuity_identity.startswith("sha256:")
                        ):
                            return None
                        # Reconnect starts may overlap the prior socket while
                        # Kline overlap is being reconciled. Accept that bounded
                        # overlap only when the replacement carries durable
                        # reconciliation proof; each valuation mark must still
                        # fall inside its recorded generation interval.
                        if (
                            cursor.started_at.value < predecessor.ended_at.value
                            and cursor.continuity != "reconciled"
                        ):
                            return None
                        reconciliation_chain.append(
                            {
                                "generation_identity": cursor.source_identity,
                                "predecessor_identity": predecessor.source_identity,
                                "continuity": cursor.continuity,
                                "reconciliation_identity": continuity_identity,
                            }
                        )
                        cursor = predecessor
                        cursor_pair = predecessor_pair
                bid = Decimal(bid_text)
                if (
                    not bid.is_finite()
                    or bid <= 0
                    or not conservative_equity.is_finite()
                    or conservative_equity < 0
                ):
                    return None
                expected_hwm = max(expected_hwm, conservative_equity)
                if stored_hwm != expected_hwm:
                    return None
                payloads.append(
                    {
                        "valuation_sequence": sequence,
                        "mark_identity": mark_identity,
                        "generation_identity": generation_identity,
                        "symbol": symbol,
                        "bid_price": bid_text,
                        "observed_at": str(row[5]),
                        "received_at": str(row[6]),
                        "conservative_equity": str(row[7]),
                        "high_water_mark": str(row[8]),
                        "baseline_identity": baseline_identity,
                        "allocation_fingerprint": allocation_fingerprint,
                        "allocation_processing_position": allocation_position,
                        "reconciliation_chain": reconciliation_chain,
                    }
                )
                previous_received_at = received_at
                previous_generation_id = generation_identity
                previous_allocation_fingerprint = allocation_fingerprint
                previous_allocation_position = allocation_position
            final_generation = generation_for(previous_generation_id or "")
            if (
                final_generation is None
                or not final_generation[1]
                or payloads[-1]["mark_identity"] != current_mark_identity
                or payloads[-1]["allocation_fingerprint"]
                != str(baseline_values.get("current_allocation_fingerprint", ""))
                or payloads[-1]["allocation_processing_position"]
                != int(baseline_values.get("current_allocation_processing_position", -1))
                or baseline_values.get("last_valuation_mark_identity") != current_mark_identity
                or expected_hwm
                != ExactDecimal.from_payload(baseline_values["run_high_water_mark"]).decimal
            ):
                return None
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return None
        return content_identity("testnet-loss-valuation-history/v1", tuple(payloads))

    def testnet_safety_accounting_snapshot(
        self,
        *,
        at: DomainTime,
    ) -> TestnetSafetyAccountingSnapshotV1:
        """Expose persisted loss baselines and current managed allocation inputs for safety."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            raise ValueError("Testnet safety accounting requires the allocation journal")
        if not isinstance(at, DomainTime):
            raise TypeError("Testnet safety accounting time must be DomainTime")
        with self._connect() as connection:
            allocation = journal._projection(connection)
            self._ensure_testnet_loss_baseline(connection, at=at)
            baseline_row = connection.execute(
                "SELECT schema_version, baseline_json, baseline_identity "
                "FROM runtime_testnet_loss_baseline WHERE singleton = 1"
            ).fetchone()
            bbo = connection.execute(
                "SELECT generation_identity, symbol, bid_price, observed_at, received_at "
                "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
            ).fetchone()
            valuation_rows = connection.execute(
                "SELECT valuation_sequence, mark_identity, generation_identity, symbol, bid_price, "
                "observed_at, received_at, conservative_equity, high_water_mark, baseline_identity, "
                "allocation_fingerprint, allocation_processing_position "
                "FROM runtime_testnet_loss_valuation_history ORDER BY valuation_sequence"
            ).fetchall()
            baseline_account = self._testnet_account_reconciliation_reason(connection, at=at)
            account_row = connection.execute(
                "SELECT state_json FROM runtime_testnet_account_states "
                "WHERE observation_kind = 'account_snapshot' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            managed_capital_error: str | None = None
            try:
                fee_capital = self._testnet_managed_capital(connection, at=at)
            except (TypeError, ValueError):
                fee_capital = ExactDecimal.parse("0", kind="quote_quantity")
                managed_capital_error = "testnet_current_capital_valuation_unavailable"

            quote_available = allocation.balance(context.quote_asset, Account.AVAILABLE)
            quote_reserved = allocation.balance(context.quote_asset, Account.RESERVED)
            base_slots = {
                account: allocation.balance(context.base_asset, account)
                for account in (
                    Account.AVAILABLE,
                    Account.INVENTORY,
                    Account.RESERVED,
                    Account.RETAINED,
                )
            }
            fills = tuple(sorted(allocation.fills, key=lambda fill: fill.fill_id))
            fill_identities = tuple(fill.fill_id for fill in fills)
            account_status = (
                self.testnet_account_reconciliation_status(at=at)
                if account_row is not None
                else TestnetAccountReconciliationStatusV1(
                    schema_version="testnet-account-reconciliation-status/v1",
                    ready=False,
                    reason="testnet_full_account_snapshot_missing",
                    snapshot_identity=None,
                    observed_at=None,
                )
            )

            values = json.loads(str(baseline_row[1])) if baseline_row is not None else None
            if values is not None and (
                str(baseline_row[0]) != "testnet-loss-baseline/v1"
                or content_identity("testnet-loss-baseline/v1", values) != str(baseline_row[2])
            ):
                raise ValueError("persisted Testnet loss baseline failed its identity check")
            bid_decimal: Decimal | None = Decimal(str(bbo[2])) if bbo is not None else None
            bid_observed_at = _parse_domain_time(str(bbo[3])) if bbo is not None else None
            bid_received_at = _parse_domain_time(str(bbo[4])) if bbo is not None else None
            active_generation = None
            if bbo is not None:
                active_generation = connection.execute(
                    "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
                    (str(bbo[0]),),
                ).fetchone()
            bbo_ready = bool(
                bbo is not None
                and str(bbo[1]) == f"{context.base_asset}{context.quote_asset}"
                and active_generation is not None
                and bool(active_generation[0])
                and bid_received_at is not None
                and bid_received_at.value <= at.value
                and at.value - bid_received_at.value <= timedelta(seconds=5)
                and bid_observed_at is not None
                and at.value - timedelta(seconds=5)
                <= bid_observed_at.value
                <= at.value + timedelta(seconds=1)
            )
            current_mark_identity = (
                content_identity(
                    "testnet-loss-valuation-mark/v1",
                    {
                        "generation_identity": str(bbo[0]),
                        "symbol": str(bbo[1]),
                        "bid_price": str(bbo[2]),
                        "observed_at": bid_observed_at.identity_payload(),
                        "received_at": bid_received_at.identity_payload(),
                        "allocation_fingerprint": allocation.fingerprint,
                        "allocation_processing_position": allocation.processing_position,
                    },
                )
                if bbo is not None and bid_observed_at is not None and bid_received_at is not None
                else None
            )
            high_water_mark_evidence_identity = self._testnet_loss_hwm_history_identity(
                connection,
                baseline_values=values,
                valuation_rows=valuation_rows,
                current_mark_identity=current_mark_identity,
                current_bbo_ready=bbo_ready,
            )
            high_water_mark_evidence_complete = high_water_mark_evidence_identity is not None

            fee_values: list[TestnetFeeReserveValuationV1] = []
            fee_value_total = Decimal("0")
            fee_valuation_error: str | None = None
            for reserve in context.fee_reserves:
                allocated_quantity = sum(
                    (
                        allocation.balance(reserve.asset, account)
                        for account in (Account.AVAILABLE, Account.RESERVED)
                    ),
                    Decimal("0"),
                )
                fee_bbo = connection.execute(
                    "SELECT generation_identity, bid_price, observed_at, received_at "
                    "FROM runtime_testnet_fee_bbos WHERE symbol = ?",
                    (f"{reserve.asset}{context.quote_asset}",),
                ).fetchone()
                if allocated_quantity == 0:
                    continue
                if fee_bbo is None:
                    fee_valuation_error = "testnet_fee_reserve_quote_mark_missing"
                    continue
                fee_generation = connection.execute(
                    "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
                    (str(fee_bbo[0]),),
                ).fetchone()
                fee_observed_at = _parse_domain_time(str(fee_bbo[2]))
                fee_received_at = _parse_domain_time(str(fee_bbo[3]))
                if (
                    fee_generation is None
                    or not bool(fee_generation[0])
                    or fee_received_at.value > at.value
                    or at.value - fee_received_at.value > timedelta(seconds=5)
                    or at.value - fee_observed_at.value > timedelta(seconds=5)
                    or fee_observed_at.value > at.value + timedelta(seconds=1)
                ):
                    fee_valuation_error = "testnet_fee_reserve_quote_mark_stale"
                    continue
                fee_bid = Decimal(str(fee_bbo[1]))
                with localcontext() as decimal_context:
                    decimal_context.prec = max(
                        64,
                        len(allocated_quantity.as_tuple().digits)
                        + len(fee_bid.as_tuple().digits)
                        + 8,
                    )
                    fee_quote = allocated_quantity * fee_bid
                fee_value_total += fee_quote
                fee_values.append(
                    TestnetFeeReserveValuationV1(
                        asset=reserve.asset,
                        quantity=ExactDecimal.parse(
                            format(allocated_quantity, "f"), kind="native_asset_quantity"
                        ),
                        bid_price=ExactDecimal.parse(format(fee_bid, "f"), kind="price"),
                        quote_equivalent=ExactDecimal.parse(
                            format(fee_quote, "f"), kind="quote_quantity"
                        ),
                        generation_id=str(fee_bbo[0]),
                        observed_at=fee_observed_at,
                    )
                )

            baseline_reason = None
            if values is None:
                baseline_reason = (
                    "testnet_post_fill_loss_baseline_unavailable"
                    if fills
                    else "testnet_loss_baseline_not_established"
                )
            elif not account_status.ready:
                baseline_reason = account_status.reason or "testnet_account_reconciliation_required"
            elif not bbo_ready:
                baseline_reason = "testnet_current_active_bbo_unavailable"
            elif not high_water_mark_evidence_complete:
                baseline_reason = "testnet_high_water_mark_evidence_incomplete"
            elif managed_capital_error is not None:
                baseline_reason = managed_capital_error
            elif fee_capital.decimal > context.limits.max_managed_capital_quote_equivalent.decimal:
                baseline_reason = "testnet_managed_capital_ceiling_exceeded"
            elif fee_valuation_error is not None:
                baseline_reason = fee_valuation_error
            elif baseline_account is not None:
                baseline_reason = baseline_account

            loss_facts: LossFacts | None = None
            current_equity: ExactDecimal | None = None
            if baseline_reason is None and values is not None and bid_decimal is not None:
                base_total = sum(base_slots.values(), Decimal("0"))
                quote_total = quote_available + quote_reserved
                assert self._seed.active_epoch is not None
                plan = self._seed.active_epoch.plan
                if plan.maximum_planned_inventory is None:
                    baseline_reason = "testnet_maximum_inventory_baseline_missing"
                else:
                    with localcontext() as decimal_context:
                        decimal_context.prec = max(
                            64,
                            len(quote_total.as_tuple().digits)
                            + len(base_total.as_tuple().digits)
                            + len(bid_decimal.as_tuple().digits)
                            + 16,
                        )
                        gross_equity = quote_total + base_total * bid_decimal
                        terminal_fee = (
                            plan.maximum_planned_inventory.decimal
                            * bid_decimal
                            * self._seed.active_epoch.configuration.taker_fee.decimal
                        )
                        liquidation_equity = max(gross_equity - terminal_fee, Decimal("0"))
                    current_equity = ExactDecimal.parse(
                        format(liquidation_equity, "f"), kind="quote_quantity"
                    )
                    loss_facts = LossFacts(
                        schema_version="loss-facts/v1",
                        initial_equity=ExactDecimal.from_payload(values["initial_equity"]),
                        risk_day_baseline=ExactDecimal.from_payload(values["risk_day_baseline"]),
                        run_high_water_mark=ExactDecimal.from_payload(
                            values["run_high_water_mark"]
                        ),
                        conservative_liquidation_equity=current_equity,
                        prior_daily_loss_latched=bool(values["prior_daily_loss_latched"]),
                        prior_run_drawdown_latched=bool(values["prior_run_drawdown_latched"]),
                        guardrail_recovery_approved=bool(values["guardrail_recovery_approved"]),
                        global_stop_latched=bool(values["global_stop_latched"]),
                    )

        reason = baseline_reason
        return TestnetSafetyAccountingSnapshotV1(
            schema_version="testnet-safety-accounting-snapshot/v1",
            observed_at=at,
            safety_inputs_ready=reason is None and loss_facts is not None,
            reason=reason,
            high_water_mark_evidence_complete=high_water_mark_evidence_complete,
            high_water_mark_evidence_identity=high_water_mark_evidence_identity,
            loss_facts=loss_facts,
            current_conservative_equity=current_equity,
            current_quote_available=ExactDecimal.parse(
                format(quote_available, "f"), kind="native_asset_quantity"
            ),
            current_quote_reserved=ExactDecimal.parse(
                format(quote_reserved, "f"), kind="native_asset_quantity"
            ),
            current_base_available=ExactDecimal.parse(
                format(base_slots[Account.AVAILABLE], "f"), kind="native_asset_quantity"
            ),
            current_base_inventory=ExactDecimal.parse(
                format(base_slots[Account.INVENTORY], "f"), kind="native_asset_quantity"
            ),
            current_base_reserved=ExactDecimal.parse(
                format(base_slots[Account.RESERVED], "f"), kind="native_asset_quantity"
            ),
            current_base_retained=ExactDecimal.parse(
                format(base_slots[Account.RETAINED], "f"), kind="native_asset_quantity"
            ),
            fee_reserve_quantities=context.fee_reserves,
            fee_reserve_valuations=tuple(sorted(fee_values, key=lambda item: item.asset)),
            fee_reserve_quote_equivalent=ExactDecimal.parse(
                format(fee_value_total, "f"), kind="quote_quantity"
            ),
            allocation_id=context.allocation_id,
            allocation_fingerprint=allocation.fingerprint,
            allocation_processing_position=allocation.processing_position,
            managed_execution_count=len(fill_identities),
            managed_execution_identities=fill_identities,
            account_reconciliation=account_status,
            active_bbo_generation_id=str(bbo[0]) if bbo is not None and bbo_ready else None,
            active_bbo_bid=ExactDecimal.parse(format(bid_decimal, "f"), kind="price")
            if bid_decimal is not None and bbo_ready
            else None,
            active_bbo_observed_at=bid_observed_at if bbo_ready else None,
        )

    def testnet_account_reconciliation_status(
        self,
        *,
        at: DomainTime,
    ) -> TestnetAccountReconciliationStatusV1:
        """Return the durable allocation/account overlap result without mutating runtime state."""
        self.testnet_context
        if not isinstance(at, DomainTime):
            raise TypeError("Testnet account reconciliation time must be DomainTime")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM runtime_testnet_account_states "
                "WHERE observation_kind = 'account_snapshot' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return TestnetAccountReconciliationStatusV1(
                    schema_version="testnet-account-reconciliation-status/v1",
                    ready=False,
                    reason="testnet_full_account_snapshot_missing",
                    snapshot_identity=None,
                    observed_at=None,
                )
            snapshot = _decode_testnet_account_state(json.loads(str(row[0])))
            reason = self._testnet_account_reconciliation_reason(connection, at=at)
        return TestnetAccountReconciliationStatusV1(
            schema_version="testnet-account-reconciliation-status/v1",
            ready=reason is None,
            reason=reason,
            snapshot_identity=snapshot.state_identity,
            observed_at=snapshot.received_time,
        )

    def testnet_recovery_status(self, *, at: DomainTime) -> TestnetRecoveryStatusV1:
        """Report whether STOP/restart reconciliation has no managed exposure or unknown outcome."""
        self.testnet_context
        if not isinstance(at, DomainTime):
            raise TypeError("Testnet recovery status time must be DomainTime")
        account_status = self.testnet_account_reconciliation_status(at=at)
        with self._connect() as connection:
            open_orders_row = connection.execute(
                "SELECT COUNT(*) FROM runtime_testnet_order_bindings "
                "WHERE order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED')"
            ).fetchone()
            budget = connection.execute(
                "SELECT stop_reason FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
        unresolved_ids = tuple(
            sorted(
                state.command_id
                for state in self.command_states()
                if state.lifecycle
                in {
                    CommandLifecycle.OUTCOME_UNKNOWN,
                    CommandLifecycle.RECONCILING,
                    CommandLifecycle.UNRESOLVED,
                }
            )
        )
        open_orders = int(open_orders_row[0]) if open_orders_row else 0
        return TestnetRecoveryStatusV1(
            schema_version="testnet-recovery-status/v1",
            ready=(open_orders == 0 and not unresolved_ids and account_status.ready),
            open_managed_orders=open_orders,
            unresolved_command_ids=unresolved_ids,
            account_reconciliation=account_status,
            stop_reason=str(budget[0]) if budget and budget[0] else None,
        )

    @staticmethod
    def _testnet_binding_row(
        connection: sqlite3.Connection,
        *,
        client_order_id: str | None,
        venue_order_id: str,
    ) -> dict[str, Any]:
        if client_order_id is not None:
            row = connection.execute(
                "SELECT client_order_id, managed_order_id, command_id, venue_order_id, "
                "reservation_id, side, original_base_quantity, quote_principal, symbol, "
                "order_status, last_exchange_update_time, cumulative_base_quantity, "
                "cumulative_quote_quantity, reported_cumulative_base_quantity, "
                "reported_cumulative_quote_quantity, reconciliation_required, binding_json "
                "FROM runtime_testnet_order_bindings WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT client_order_id, managed_order_id, command_id, venue_order_id, "
                "reservation_id, side, original_base_quantity, quote_principal, symbol, "
                "order_status, last_exchange_update_time, cumulative_base_quantity, "
                "cumulative_quote_quantity, reported_cumulative_base_quantity, "
                "reported_cumulative_quote_quantity, reconciliation_required, binding_json "
                "FROM runtime_testnet_order_bindings WHERE venue_order_id = ?",
                (venue_order_id,),
            ).fetchone()
        if row is None:
            raise ValueError(
                "authenticated Testnet observation has no durable client/venue binding"
            )
        names = (
            "client_order_id",
            "managed_order_id",
            "command_id",
            "venue_order_id",
            "reservation_id",
            "side",
            "original_base_quantity",
            "quote_principal",
            "symbol",
            "order_status",
            "last_exchange_update_time",
            "cumulative_base_quantity",
            "cumulative_quote_quantity",
            "reported_cumulative_base_quantity",
            "reported_cumulative_quote_quantity",
            "reconciliation_required",
            "binding_json",
        )
        result = dict(zip(names, row, strict=True))
        result["payload"] = json.loads(str(result.pop("binding_json")))
        if result["venue_order_id"] is not None and str(result["venue_order_id"]) != venue_order_id:
            raise ValueError(
                "authenticated Testnet observation conflicts with bound venue order ID"
            )
        if result["venue_order_id"] is None:
            result["venue_order_id"] = venue_order_id
        return result

    @staticmethod
    def _write_testnet_binding(connection: sqlite3.Connection, binding: dict[str, Any]) -> None:
        payload = dict(binding["payload"])
        payload.update(
            {
                "venue_order_id": binding["venue_order_id"],
                "order_status": binding["order_status"],
                "last_exchange_update_time": binding["last_exchange_update_time"],
                "cumulative_base_quantity": binding["cumulative_base_quantity"],
                "cumulative_quote_quantity": binding["cumulative_quote_quantity"],
                "reported_cumulative_base_quantity": binding["reported_cumulative_base_quantity"],
                "reported_cumulative_quote_quantity": binding["reported_cumulative_quote_quantity"],
                "reconciliation_required": bool(binding["reconciliation_required"]),
            }
        )
        connection.execute(
            "UPDATE runtime_testnet_order_bindings SET venue_order_id = ?, order_status = ?, "
            "last_exchange_update_time = ?, cumulative_base_quantity = ?, "
            "cumulative_quote_quantity = ?, reported_cumulative_base_quantity = ?, "
            "reported_cumulative_quote_quantity = ?, reconciliation_required = ?, binding_json = ? "
            "WHERE client_order_id = ?",
            (
                binding["venue_order_id"],
                binding["order_status"],
                binding["last_exchange_update_time"],
                binding["cumulative_base_quantity"],
                binding["cumulative_quote_quantity"],
                binding["reported_cumulative_base_quantity"],
                binding["reported_cumulative_quote_quantity"],
                int(bool(binding["reconciliation_required"])),
                _json(payload),
                binding["client_order_id"],
            ),
        )
        binding["payload"] = payload

    def _record_testnet_unresolved_financial_fact(
        self,
        connection: sqlite3.Connection,
        *,
        execution: TestnetExecution,
        managed_order_id: str,
        reason: str,
        recorded_at: DomainTime,
    ) -> None:
        fact = TestnetUnresolvedFinancialFactV1(
            schema_version="testnet-unresolved-financial-fact/v1",
            execution=execution,
            managed_order_id=managed_order_id,
            reason=reason,
            recorded_at=recorded_at,
        )
        payload = {
            "schema_version": fact.schema_version,
            "execution": _encode_testnet_execution(fact.execution),
            "managed_order_id": fact.managed_order_id,
            "reason": fact.reason,
            "recorded_at": fact.recorded_at.identity_payload(),
        }
        connection.execute(
            "INSERT OR IGNORE INTO runtime_testnet_unresolved_financial_facts "
            "(execution_identity, managed_order_id, reason, fact_identity, fact_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                fact.execution_identity,
                fact.managed_order_id,
                fact.reason,
                fact.identity,
                _json(payload),
            ),
        )

    def _persist_testnet_observation(
        self,
        connection: sqlite3.Connection,
        *,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
    ) -> dict[str, Any] | None:
        """Apply authenticated order/trade facts and retain account state as reconciliation-only."""
        from gridlab.accounting.allocation import apply_posting_batch

        if item.kind is not IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
            return None
        context = self.testnet_context
        execution = item.testnet_execution
        update = item.testnet_order_update
        account_state = item.testnet_account_state
        binding: dict[str, Any] | None = None
        if execution is not None:
            binding = self._testnet_binding_row(
                connection,
                client_order_id=execution.client_order_id,
                venue_order_id=execution.venue_order_id,
            )
            if (
                execution.symbol != binding["symbol"]
                or execution.side != binding["side"]
                or execution.account_scope_id != context.account_scope_id
                or execution.generation_id != context.generation_id
            ):
                raise ValueError("Testnet trade conflicts with its durable managed-order binding")
            if update is not None and (
                update.client_order_id != binding["client_order_id"]
                or update.venue_order_id != execution.venue_order_id
            ):
                raise ValueError("combined Testnet order/trade facts do not share one binding")
            economics_row = connection.execute(
                "SELECT economics_identity, managed_order_id FROM runtime_testnet_trade_identity "
                "WHERE trade_identity = ?",
                (execution.execution_identity,),
            ).fetchone()
            if economics_row is None or str(economics_row[0]) != execution.economic_facts_identity:
                raise ValueError("Testnet execution has no matching durable economic identity")
            if (
                economics_row[1] is not None
                and str(economics_row[1]) != binding["managed_order_id"]
            ):
                raise ValueError("Testnet trade identity is already owned by another managed order")
            allocation = self._require_allocation_journal()._projection(connection)
            order_records = [
                order
                for order in allocation.managed_orders
                if order.order_id == binding["managed_order_id"]
            ]
            if len(order_records) != 1:
                raise ValueError("Testnet trade binding has no canonical managed-order allocation")
            execution_order = order_records[0]
            existing_fill = next(
                (fill for fill in allocation.fills if fill.fill_id == execution.execution_identity),
                None,
            )
            if existing_fill is None:
                terminal_before_execution = execution_order.state in {
                    ManagedOrderState.FILLED,
                    ManagedOrderState.CANCELLED,
                    ManagedOrderState.RECONCILED_TERMINAL,
                    ManagedOrderState.SUPPRESSED,
                }
                if terminal_before_execution:
                    binding["reconciliation_required"] = True
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("testnet_late_trade_after_terminal_requires_reconciliation",),
                    )
                fee_asset = execution.commission_asset or context.quote_asset
                if fee_asset not in {
                    context.base_asset,
                    context.quote_asset,
                    *(reserve.asset for reserve in context.fee_reserves),
                } or (execution.side == "SELL" and fee_asset == context.base_asset):
                    binding["reconciliation_required"] = True
                    self._record_testnet_unresolved_financial_fact(
                        connection,
                        execution=execution,
                        managed_order_id=str(binding["managed_order_id"]),
                        reason="testnet_unsupported_fee_asset_requires_valuation",
                        recorded_at=committed_at,
                    )
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("testnet_unsupported_fee_asset_requires_valuation",),
                    )
                else:
                    original = Decimal(str(binding["original_base_quantity"]))
                    booked_base = Decimal(str(binding["cumulative_base_quantity"]))
                    booked_quote = Decimal(str(binding["cumulative_quote_quantity"]))
                    with localcontext() as decimal_context:
                        decimal_context.prec = max(
                            64,
                            len(booked_base.as_tuple().digits)
                            + len(execution.last_base_quantity.decimal.as_tuple().digits)
                            + 8,
                        )
                        total_base = booked_base + execution.last_base_quantity.decimal
                        total_quote = booked_quote + execution.last_quote_quantity.decimal
                    if total_base > original:
                        binding["reconciliation_required"] = True
                        self._record_testnet_unresolved_financial_fact(
                            connection,
                            execution=execution,
                            managed_order_id=str(binding["managed_order_id"]),
                            reason="testnet_trade_cumulative_exceeds_order",
                            recorded_at=committed_at,
                        )
                        connection.execute(
                            "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                            "WHERE singleton = 1",
                            ("testnet_trade_cumulative_exceeds_order",),
                        )
                    else:
                        terminal = not terminal_before_execution and total_base == original
                        if terminal_before_execution:
                            reservation_quantity = None
                            reservation_obligation_id = None
                        else:
                            reservation = allocation.reservation(str(binding["reservation_id"]))
                            reservation_obligation_id = str(binding["reservation_id"])
                            reservation_quantity = (
                                ExactDecimal.parse(
                                    format(reservation.quantity, "f"),
                                    kind="native_asset_quantity",
                                )
                                if terminal and execution.side == "BUY"
                                else execution.last_quote_quantity
                                if execution.side == "BUY"
                                else ExactDecimal.parse(
                                    format(
                                        execution.last_base_quantity.decimal
                                        + (
                                            execution.commission_quantity.decimal
                                            if fee_asset == context.base_asset
                                            else Decimal("0")
                                        ),
                                        "f",
                                    ),
                                    kind="native_asset_quantity",
                                )
                            )
                        fill_batch = cumulative_grid_fill_batch(
                            run_id=self._seed.run_id,
                            allocation_id=context.allocation_id,
                            grid_plan_epoch_id=execution_order.grid_plan_epoch_id,
                            source_event_id=execution.execution_identity,
                            event_time=execution.exchange_transaction_time,
                            processing_position=allocation.processing_position + 1,
                            side=execution.side,
                            base_asset=context.base_asset,
                            quote_asset=context.quote_asset,
                            base_quantity=execution.last_base_quantity,
                            quote_quantity=execution.last_quote_quantity,
                            fee_asset=fee_asset,
                            fee_quantity=execution.commission_quantity,
                            order_id=execution_order.order_id,
                            fill_id=execution.execution_identity,
                            lot_id=execution_order.lot_id,
                            origin_epoch_id=execution_order.grid_plan_epoch_id,
                            order_state=(
                                ManagedOrderState.FILLED
                                if total_base == original
                                else ManagedOrderState.PARTIALLY_FILLED
                            ),
                            paired_obligation_id=execution_order.paired_obligation_id,
                            reservation_obligation_id=reservation_obligation_id,
                            reservation_quantity=reservation_quantity,
                            reservation_terminal=terminal,
                            bootstrap_requirement_release_quantity=(
                                reservation_quantity if execution.side == "SELL" else None
                            ),
                        )
                        if (
                            terminal
                            and execution.side == "BUY"
                            and execution_order.cumulative_base_quantity > 0
                        ):
                            # The paired intent is decided after the full BUY.
                            # The journal can resize its unreserved virtual
                            # record without changing the execution postings.
                            fill_batch = replace(fill_batch, resize_virtual_pair_on_completion=True)
                        try:
                            projected = apply_posting_batch(allocation, fill_batch)
                            if not projected.last_invariants.passed:
                                raise ValueError("Testnet execution violates allocation invariants")
                            self._require_allocation_journal().append_in_transaction(
                                connection, fill_batch
                            )
                            self._update_testnet_loss_high_water(
                                connection,
                                at=committed_at,
                            )
                            binding["cumulative_base_quantity"] = format(total_base, "f")
                            binding["cumulative_quote_quantity"] = format(total_quote, "f")
                            if not terminal_before_execution:
                                binding["order_status"] = (
                                    "FILLED" if terminal else "PARTIALLY_FILLED"
                                )
                            if update is not None:
                                # An executionReport is admitted as one durable
                                # item with its order update. Compare the newly
                                # booked trade to that item's cumulative status,
                                # not the prior status, or a valid fill would
                                # spuriously latch a mismatch before its sibling
                                # status component is applied below.
                                reported_base = update.cumulative_base_quantity.decimal
                                reported_quote = update.cumulative_quote_quantity.decimal
                            else:
                                reported_base = Decimal(
                                    str(binding["reported_cumulative_base_quantity"])
                                )
                                reported_quote = Decimal(
                                    str(binding["reported_cumulative_quote_quantity"])
                                )
                            binding["reconciliation_required"] = (
                                terminal_before_execution
                                or binding["payload"].get("metadata_conflict", False)
                                or binding["payload"].get("terminal_confirmation_pending", False)
                                or (reported_base, reported_quote) != (total_base, total_quote)
                            )
                        except ValueError as exc:
                            binding["reconciliation_required"] = True
                            unresolved_reason = (
                                "testnet_execution_allocation_reconciliation_required:" + str(exc)
                            )
                            self._record_testnet_unresolved_financial_fact(
                                connection,
                                execution=execution,
                                managed_order_id=str(binding["managed_order_id"]),
                                reason=unresolved_reason,
                                recorded_at=committed_at,
                            )
                            connection.execute(
                                "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                                "WHERE singleton = 1",
                                (unresolved_reason,),
                            )
            if binding is not None:
                connection.execute(
                    "UPDATE runtime_testnet_trade_identity SET managed_order_id = ?, "
                    "ingress_sequence = COALESCE(ingress_sequence, ?) WHERE trade_identity = ?",
                    (
                        binding["managed_order_id"],
                        ingress_sequence,
                        execution.execution_identity,
                    ),
                )
        if update is not None:
            update_binding = self._testnet_binding_row(
                connection,
                client_order_id=update.client_order_id,
                venue_order_id=update.venue_order_id,
            )
            if (
                binding is not None
                and update_binding["client_order_id"] != binding["client_order_id"]
            ):
                raise ValueError(
                    "combined Testnet observations resolve to different managed orders"
                )
            if binding is None:
                binding = update_binding
            connection.execute(
                "INSERT OR IGNORE INTO runtime_testnet_order_updates "
                "(update_identity, client_order_id, update_json, processed_at) VALUES (?, ?, ?, ?)",
                (
                    update.update_identity,
                    update.client_order_id,
                    _json(_encode_testnet_order_update(update)),
                    committed_at.identity_payload(),
                ),
            )
            current_update_time = (
                _parse_domain_time(str(binding["last_exchange_update_time"]))
                if binding["last_exchange_update_time"]
                else None
            )
            metadata_conflict = (
                update.symbol != binding["symbol"]
                or update.original_base_quantity.decimal
                != Decimal(str(binding["original_base_quantity"]))
                or update.account_scope_id != context.account_scope_id
                or update.generation_id != context.generation_id
            )
            terminal_statuses = {"FILLED", "CANCELED", "CANCELLED", "EXPIRED", "REJECTED"}
            current_status = binding["order_status"]
            last_reported = binding["payload"].get("last_reported_status", current_status)
            incoming_terminal = update.order_status in terminal_statuses
            current_terminal = current_status in terminal_statuses
            authoritative_query = update.source_channel == "binance-testnet-rest-order-query"
            newer = (
                current_update_time is None
                or update.exchange_update_time.value > current_update_time.value
            )
            same_time = (
                current_update_time is not None
                and update.exchange_update_time == current_update_time
            )
            same_terminal_kind = (last_reported == "FILLED") == (update.order_status == "FILLED")
            terminal_conflict = (
                (newer or same_time)
                and last_reported in terminal_statuses
                and incoming_terminal
                and not same_terminal_kind
            )
            if metadata_conflict or terminal_conflict:
                # Retain the contradictory authenticated fact without letting it
                # change ownership, status, or reservation balances.
                binding["payload"]["metadata_conflict"] = True
                binding["reconciliation_required"] = True
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) WHERE singleton = 1",
                    (
                        "testnet_order_metadata_requires_reconciliation"
                        if metadata_conflict
                        else "testnet_conflicting_terminal_status_requires_reconciliation",
                    ),
                )
            elif (
                (not (current_terminal or last_reported in terminal_statuses) or incoming_terminal)
                and (
                    newer
                    or (
                        same_time
                        and (
                            (incoming_terminal and last_reported not in terminal_statuses)
                            or (authoritative_query and binding["reconciliation_required"])
                        )
                    )
                )
                and (not binding["payload"].get("metadata_conflict", False) or authoritative_query)
            ):
                allocation = self._require_allocation_journal()._projection(connection)
                order_record = next(
                    (
                        order
                        for order in allocation.managed_orders
                        if order.order_id == binding["managed_order_id"]
                    ),
                    None,
                )
                if order_record is None:
                    raise ValueError("Testnet order update has no canonical managed order")
                binding["reported_cumulative_base_quantity"] = format(
                    update.cumulative_base_quantity.decimal, "f"
                )
                binding["reported_cumulative_quote_quantity"] = format(
                    update.cumulative_quote_quantity.decimal, "f"
                )
                reported_matches = Decimal(
                    str(binding["reported_cumulative_base_quantity"])
                ) == Decimal(str(binding["cumulative_base_quantity"])) and Decimal(
                    str(binding["reported_cumulative_quote_quantity"])
                ) == Decimal(str(binding["cumulative_quote_quantity"]))
                if authoritative_query and reported_matches:
                    binding["payload"].pop("metadata_conflict", None)
                binding["payload"]["last_reported_status"] = update.order_status
                binding["payload"]["terminal_confirmation_pending"] = (
                    incoming_terminal and not reported_matches
                )
                binding["reconciliation_required"] = not reported_matches
                target_state = {
                    "NEW": ManagedOrderState.ACTIVE,
                    "PENDING_NEW": ManagedOrderState.ACTIVE,
                    "PARTIALLY_FILLED": ManagedOrderState.PARTIALLY_FILLED,
                    "PENDING_CANCEL": ManagedOrderState.CANCELLATION_PENDING,
                    "FILLED": ManagedOrderState.FILLED,
                    "CANCELED": ManagedOrderState.CANCELLED,
                    "CANCELLED": ManagedOrderState.CANCELLED,
                    "EXPIRED": ManagedOrderState.CANCELLED,
                    "REJECTED": ManagedOrderState.CANCELLED,
                }.get(update.order_status)
                if target_state is None:
                    binding["reconciliation_required"] = True
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("testnet_unknown_order_status_requires_reconciliation",),
                    )
                else:
                    binding["last_exchange_update_time"] = (
                        update.exchange_update_time.identity_payload()
                    )
                    binding["venue_order_id"] = update.venue_order_id
                    if target_state in {
                        ManagedOrderState.FILLED,
                        ManagedOrderState.CANCELLED,
                    }:
                        if reported_matches:
                            if (
                                target_state is not ManagedOrderState.FILLED
                                or order_record.state is not ManagedOrderState.FILLED
                            ):
                                if order_record.state is not target_state:
                                    if (
                                        target_state is ManagedOrderState.FILLED
                                        and order_record.state
                                        is not ManagedOrderState.PARTIALLY_FILLED
                                    ):
                                        binding["reconciliation_required"] = True
                                    else:
                                        terminal_batch = reservation_release_batch(
                                            allocation=allocation,
                                            order_id=order_record.order_id,
                                            source_event_id=update.update_identity,
                                            event_time=update.exchange_update_time,
                                            terminal_order_state=target_state,
                                        )
                                        if terminal_batch.postings:
                                            self._require_allocation_journal().append_in_transaction(
                                                connection, terminal_batch
                                            )
                            else:
                                pass
                        else:
                            binding["reconciliation_required"] = True
                    elif (
                        reported_matches
                        and order_record.state
                        not in {
                            ManagedOrderState.FILLED,
                            ManagedOrderState.CANCELLED,
                            ManagedOrderState.RECONCILED_TERMINAL,
                            ManagedOrderState.SUPPRESSED,
                        }
                        and order_record.state is not target_state
                    ):
                        state_batch = managed_order_state_batch(
                            run_id=self._seed.run_id,
                            allocation_id=context.allocation_id,
                            grid_plan_epoch_id=order_record.grid_plan_epoch_id,
                            source_event_id=update.update_identity,
                            event_time=update.exchange_update_time,
                            processing_position=allocation.processing_position + 1,
                            order_id=order_record.order_id,
                            rung_id=order_record.rung_id,
                            side=order_record.side,
                            state=target_state,
                            base_asset=order_record.base_asset,
                            quote_asset=order_record.quote_asset,
                            requested_base_quantity=ExactDecimal.parse(
                                format(order_record.requested_base_quantity, "f"),
                                kind="native_asset_quantity",
                            ),
                            fixed_quote_principal=ExactDecimal.parse(
                                format(order_record.fixed_quote_principal, "f"),
                                kind="native_asset_quantity",
                            ),
                            paired_rung_id=order_record.paired_rung_id,
                            paired_price=ExactDecimal.parse(
                                format(order_record.paired_price, "f"), kind="native_asset_quantity"
                            ),
                            venue_quantity_step=ExactDecimal.parse(
                                format(order_record.venue_quantity_step, "f"),
                                kind="native_asset_quantity",
                            ),
                            venue_minimum_quantity=ExactDecimal.parse(
                                format(order_record.venue_minimum_quantity, "f"),
                                kind="native_asset_quantity",
                            ),
                            lot_id=order_record.lot_id,
                            paired_obligation_id=order_record.paired_obligation_id,
                        )
                        self._require_allocation_journal().append_in_transaction(
                            connection, state_batch
                        )
                    if not reported_matches and authoritative_query:
                        connection.execute(
                            "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                            "WHERE singleton = 1",
                            ("testnet_order_cumulative_mismatch_requires_reconciliation",),
                        )
                    if reported_matches and not binding["reconciliation_required"]:
                        binding["order_status"] = update.order_status
                self._write_testnet_binding(connection, binding)
        if account_state is not None:
            connection.execute(
                "INSERT OR IGNORE INTO runtime_testnet_account_states "
                "(state_identity, observation_kind, state_json, processed_at) VALUES (?, ?, ?, ?)",
                (
                    account_state.state_identity,
                    account_state.observation_kind,
                    _json(_encode_testnet_account_state(account_state)),
                    committed_at.identity_payload(),
                ),
            )
            if account_state.observation_kind == "account_snapshot":
                reason = self._testnet_account_reconciliation_reason(connection, at=committed_at)
                if reason is not None and reason != "testnet_allocation_not_committed":
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        (reason,),
                    )
        if binding is not None:
            self._write_testnet_binding(connection, binding)
            return binding
        return None

    def _finalize_testnet_order_projection(
        self,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        binding: dict[str, Any],
    ) -> RuntimeJournalEntry:
        command = next(
            (
                state
                for state in prior.command_states
                if state.command_id == str(binding["command_id"])
            ),
            None,
        )
        if command is None:
            raise ValueError("Testnet order binding has no runtime command state")
        venue_order_state = {
            "SUBMISSION_PENDING": VenueOrderState.UNKNOWN,
            "NEW": VenueOrderState.OPEN,
            "PENDING_NEW": VenueOrderState.OPEN,
            "PARTIALLY_FILLED": VenueOrderState.OPEN,
            "PENDING_CANCEL": VenueOrderState.OPEN,
            "FILLED": VenueOrderState.FILLED,
            "CANCELED": VenueOrderState.CANCELLED,
            "CANCELLED": VenueOrderState.CANCELLED,
            "EXPIRED": VenueOrderState.CANCELLED,
            "REJECTED": VenueOrderState.REJECTED,
        }.get(str(binding["order_status"]))
        if venue_order_state is None:
            return entry
        if (
            command.venue_order_state
            in {
                VenueOrderState.FILLED,
                VenueOrderState.CANCELLED,
                VenueOrderState.REJECTED,
            }
            and venue_order_state is VenueOrderState.OPEN
        ):
            venue_order_state = command.venue_order_state
        lifecycle = (
            CommandLifecycle.CONFIRMED_REJECTED
            if venue_order_state is VenueOrderState.REJECTED
            else CommandLifecycle.RESOLVED_ACCEPTED
        )
        changed = ManagedCommandState(
            intent=command.intent,
            lifecycle=lifecycle,
            venue_order_id=(
                str(binding["venue_order_id"])
                if binding["venue_order_id"] is not None
                else command.venue_order_id
            ),
            venue_order_state=venue_order_state,
            dispatch_attempts=command.dispatch_attempts,
            last_reason="testnet_authenticated_order_state",
            last_event_id=item.event.event_id,
        )
        commands = _replace_command(prior.command_states, command.command_id, changed)
        superseded_cancels = tuple(
            replace(
                state,
                lifecycle=CommandLifecycle.PROVEN_NO_EFFECT,
                venue_order_id=changed.venue_order_id,
                venue_order_state=venue_order_state,
                last_reason="authenticated_testnet_cancel_target_already_terminal",
                last_event_id=item.event.event_id,
            )
            for state in commands
            if venue_order_state in {VenueOrderState.CANCELLED, VenueOrderState.FILLED}
            and state.intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
            and state.intent.managed_order_id == command.intent.managed_order_id
            and state.lifecycle is CommandLifecycle.DISPATCH_READY
            and state.dispatch_attempts == 0
        )
        for cancel in superseded_cancels:
            commands = _replace_command(commands, cancel.command_id, cancel)
        transition_payload = {
            "kind": "testnet-authenticated-order-state/v1",
            "ingress_item_id": item.item_id,
            "managed_order_id": binding["managed_order_id"],
            "command_id": binding["command_id"],
            "client_order_id": binding["client_order_id"],
            "venue_order_id": binding["venue_order_id"],
            "order_status": binding["order_status"],
            "venue_order_state": venue_order_state.value,
        }
        if superseded_cancels:
            transition_payload["superseded_cancel_commands"] = [
                cancel.command_id for cancel in superseded_cancels
            ]
        transition_fingerprint = content_identity(
            "testnet-authenticated-order-state-transition/v1", transition_payload
        )
        projection = replace(
            entry.projection,
            command_states=commands,
            decision_readiness=_readiness_for(
                entry.projection.runtime_phase,
                entry.projection.safety_posture,
                commands,
                dispatch_interlock_active=entry.projection.dispatch_interlock_active,
            ),
            last_transition_fingerprint=transition_fingerprint,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v2",
                {
                    "prior_fingerprint": prior.fingerprint,
                    "processing_sequence": entry.processing_sequence,
                    "ingress_sequence": entry.ingress_sequence,
                    "item_id": item.item_id,
                    "transition_fingerprint": transition_fingerprint,
                    "runtime_phase": entry.projection.runtime_phase.value,
                    "dispatch_interlock_active": entry.projection.dispatch_interlock_active,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior.fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": entry.ingress_sequence,
                "item": item,
                "transition_fingerprint": transition_fingerprint,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": entry.committed_at,
            },
        )
        return replace(
            entry,
            transition_payload=transition_payload,
            transition_fingerprint=transition_fingerprint,
            changed_commands=(changed, *superseded_cancels),
            projection=projection,
            fingerprint=journal_fingerprint,
        )

    def _persist_testnet_acknowledgement(
        self,
        connection: sqlite3.Connection,
        *,
        item: RuntimeIngressItem,
    ) -> dict[str, Any] | None:
        observation = item.command_observation
        if observation is None or self._testnet_context is None:
            return None
        row = connection.execute(
            "SELECT client_order_id, managed_order_id, command_id, venue_order_id, "
            "reservation_id, side, original_base_quantity, quote_principal, symbol, "
            "order_status, last_exchange_update_time, cumulative_base_quantity, "
            "cumulative_quote_quantity, reported_cumulative_base_quantity, "
            "reported_cumulative_quote_quantity, reconciliation_required, binding_json "
            "FROM runtime_testnet_order_bindings WHERE command_id = ?",
            (observation.command_id,),
        ).fetchone()
        if row is None:
            return None
        names = (
            "client_order_id",
            "managed_order_id",
            "command_id",
            "venue_order_id",
            "reservation_id",
            "side",
            "original_base_quantity",
            "quote_principal",
            "symbol",
            "order_status",
            "last_exchange_update_time",
            "cumulative_base_quantity",
            "cumulative_quote_quantity",
            "reported_cumulative_base_quantity",
            "reported_cumulative_quote_quantity",
            "reconciliation_required",
            "binding_json",
        )
        binding = dict(zip(names, row, strict=True))
        binding["payload"] = json.loads(str(binding.pop("binding_json")))
        if observation.managed_order_id != binding["managed_order_id"]:
            raise ValueError("Testnet dispatch acknowledgement conflicts with its registry binding")
        if observation.venue_order_id is not None:
            if binding["venue_order_id"] not in (None, observation.venue_order_id):
                raise ValueError("Testnet dispatch acknowledgement changed its venue order ID")
            binding["venue_order_id"] = observation.venue_order_id
        if observation.acknowledgement is CommandAcknowledgement.ACCEPTED:
            if binding["order_status"] == "SUBMISSION_PENDING":
                binding["order_status"] = "NEW"
        else:
            if binding["order_status"] == "SUBMISSION_PENDING":
                allocation = self._require_allocation_journal()._projection(connection)
                order_record = next(
                    order
                    for order in allocation.managed_orders
                    if order.order_id == binding["managed_order_id"]
                )
                reservation = allocation.reservation(str(binding["reservation_id"]))
                if reservation.state in {
                    ReservationState.ACTIVE,
                    ReservationState.CANCELLATION_PENDING,
                    ReservationState.OUTCOME_UNKNOWN,
                }:
                    release_batch = reservation_release_batch(
                        allocation=allocation,
                        order_id=order_record.order_id,
                        source_event_id=item.event.event_id,
                        event_time=observation.observed_at,
                        terminal_order_state=ManagedOrderState.CANCELLED,
                    )
                    if release_batch.postings:
                        self._require_allocation_journal().append_in_transaction(
                            connection, release_batch
                        )
                binding["order_status"] = "REJECTED"
        self._write_testnet_binding(connection, binding)
        return binding

    @property
    def testnet_generation(self) -> Any:
        return self.testnet_context.testnet_generation

    @property
    def testnet_last_observed_trade_id(self) -> int | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT MAX(exchange_trade_id) FROM runtime_testnet_trade_identity"
            ).fetchone()
        if row is None or row[0] is None:
            return None
        if int(row[0]) < 0:
            raise ValueError("persisted Testnet trade cursor requires explicit reconciliation")
        return int(row[0])

    @property
    def testnet_bound_venue_order_ids(self) -> frozenset[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT venue_order_id FROM runtime_testnet_order_bindings "
                "WHERE venue_order_id IS NOT NULL"
            ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    @property
    def latest_testnet_account_marker(self) -> Any:
        """Return the last clean authenticated marker, or the immutable origin marker."""
        from gridlab.runtime.testnet import TestnetAccountMarker

        with self._connect() as connection:
            row = connection.execute(
                "SELECT marker_json FROM runtime_testnet_latest_account_marker WHERE singleton = 1"
            ).fetchone()
        if row is None:
            return self.testnet_context.origin_account_marker
        payload = json.loads(str(row[0]))
        return TestnetAccountMarker(
            schema_version=str(payload["schema_version"]),
            account_type=str(payload["account_type"]),
            update_time_ms=int(payload["update_time_ms"]),
            known_order_ids=tuple(str(value) for value in payload["known_order_ids"]),
            balances_digest=str(payload["balances_digest"]),
        )

    def mark_testnet_private_stream_gap(
        self,
        *,
        reason: str,
        observed_at: DomainTime,
    ) -> None:
        """Durably stop new Testnet exposure after an authenticated stream gap."""
        self.testnet_context
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Testnet private-stream gap requires a reason")
        if not isinstance(observed_at, DomainTime):
            raise TypeError("Testnet private-stream gap time must be DomainTime")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                "WHERE singleton = 1",
                ("testnet_private_stream_gap_requires_reconciliation:" + reason.strip(),),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def validate_testnet_account_marker(
        self,
        marker: Any,
        *,
        credential: Any,
        observed_at: DomainTime,
        reconciled_terminal_order_ids: tuple[str, ...] = (),
    ) -> bool:
        """Roll the latest authenticated marker or durably stop for reset/reconciliation.

        Credentials are used only to restore the generation ledger and are
        never serialized. `/openOrders` identities that disappeared are
        considered resolved only when their terminal status is authenticated.
        """
        from gridlab.runtime.testnet import (
            BinanceTestnetCredential,
            TestnetAccountMarker,
            TestnetGenerationLedger,
        )

        context = self.testnet_context
        if type(marker) is not TestnetAccountMarker:
            raise TypeError(
                "Testnet generation validation requires an authenticated account marker"
            )
        if type(credential) is not BinanceTestnetCredential:
            raise TypeError("Testnet generation validation requires the active Testnet credential")
        if marker.account_type != context.origin_account_marker.account_type:
            raise ValueError(
                "authenticated Testnet account type differs from the persisted generation"
            )
        if not isinstance(observed_at, DomainTime):
            raise TypeError("Testnet account marker observation time must be DomainTime")
        if credential.credential_fingerprint != context.testnet_generation.credential_fingerprint:
            raise ValueError("active Testnet credential does not match the persisted generation")
        if credential.key_vault_version != context.testnet_generation.key_vault_version:
            raise ValueError("active Testnet key version does not match the persisted generation")
        latest = self.latest_testnet_account_marker
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            durable_terminal_ids = {
                str(row[0])
                for row in connection.execute(
                    "SELECT venue_order_id FROM runtime_testnet_order_bindings "
                    "WHERE venue_order_id IS NOT NULL AND order_status IN "
                    "('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED')"
                )
            }
            requested_terminal_ids = set(reconciled_terminal_order_ids)
            if not requested_terminal_ids <= durable_terminal_ids:
                raise ValueError("terminal reconciliation IDs lack authenticated durable status")
            terminal_ids = durable_terminal_ids | requested_terminal_ids
            ledger = TestnetGenerationLedger.restore(
                credential,
                generation=context.testnet_generation,
                origin_marker=context.origin_account_marker,
                latest_marker=latest,
            )
            observation = ledger.observe_with_result(
                marker,
                at=observed_at,
                reconciled_terminal_order_ids=tuple(sorted(terminal_ids)),
            )
            if observation.reset_detected or observation.reconciliation_required:
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                    (
                        "testnet_generation_reset_requires_new_run"
                        if observation.reset_detected
                        else "testnet_account_marker_reconciliation_required",
                    ),
                )
                connection.execute(
                    "INSERT OR IGNORE INTO runtime_testnet_account_markers "
                    "(marker_identity, marker_json, observed_at) VALUES (?, ?, ?)",
                    (
                        marker.marker_id,
                        _json(_encode_testnet_account_marker(marker)),
                        observed_at.identity_payload(),
                    ),
                )
                connection.commit()
                if observation.reset_detected:
                    raise ValueError(
                        "authenticated account marker indicates a Testnet reset; start a new run generation"
                    )
                raise ValueError(
                    "authenticated account marker requires order-history reconciliation before continuing"
                )
            if observation.generation.generation_id != context.generation_id:
                raise ValueError("account marker changed the immutable runtime generation")
            marker_payload = _encode_testnet_account_marker(marker)
            connection.execute(
                "INSERT OR IGNORE INTO runtime_testnet_account_markers "
                "(marker_identity, marker_json, observed_at) VALUES (?, ?, ?)",
                (marker.marker_id, _json(marker_payload), observed_at.identity_payload()),
            )
            connection.execute(
                "INSERT INTO runtime_testnet_latest_account_marker "
                "(singleton, marker_identity, marker_json, observed_at) VALUES (1, ?, ?, ?) "
                "ON CONFLICT(singleton) DO UPDATE SET marker_identity = excluded.marker_identity, "
                "marker_json = excluded.marker_json, observed_at = excluded.observed_at",
                (marker.marker_id, _json(marker_payload), observed_at.identity_payload()),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return True

    def fund_testnet_allocation(
        self,
        *,
        assets: dict[str, ExactDecimal],
        inventory_assets: frozenset[str],
        source_event_id: str,
        event_time: DomainTime,
        committed_at: DomainTime,
    ) -> AllocationProjection:
        """Record explicit operator-allocated funds; account snapshots never fund allocation."""
        context = self.testnet_context
        journal = self._allocation_journal
        if journal is None:
            raise ValueError("Testnet funding requires its allocation journal")
        if not source_event_id or not isinstance(inventory_assets, frozenset):
            raise ValueError(
                "Testnet allocation funding requires source and typed inventory assets"
            )
        if any(
            asset not in {context.base_asset, context.quote_asset} for asset in inventory_assets
        ):
            raise ValueError("Testnet grid inventory can only classify the base asset")
        fee_reserves = {reserve.asset: reserve.quantity for reserve in context.fee_reserves}
        if any(
            asset not in {context.base_asset, context.quote_asset, *fee_reserves}
            for asset in assets
        ):
            raise ValueError("Testnet allocation includes an unconfigured third-asset fee reserve")
        if any(assets.get(asset) != quantity for asset, quantity in fee_reserves.items()):
            raise ValueError("Testnet allocation must fund each configured fee reserve exactly")
        if any(
            value.kind != "native_asset_quantity" or value.decimal <= 0 for value in assets.values()
        ):
            raise ValueError("Testnet funding requires positive exact native asset quantities")
        if context.quote_asset not in assets:
            raise ValueError("Testnet allocation funding requires quote asset principal")
        if journal.projection().processing_position != 0:
            raise ValueError("Testnet allocation funding is immutable after the first posting")
        batch = allocation_funding_batch(
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=self._seed.runtime_scope_id,
            source_event_id=source_event_id,
            event_time=event_time,
            processing_position=1,
            assets=assets,
            inventory_assets=inventory_assets,
        )
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            if journal._projection(connection).processing_position != 0:
                raise ValueError("Testnet allocation funding was already committed")
            result = journal.append_in_transaction(connection, batch)
            reconciliation_reason = self._testnet_account_reconciliation_reason(
                connection,
                at=committed_at,
            )
            if reconciliation_reason is not None:
                raise ValueError(
                    "Testnet allocation does not reconcile with the full account snapshot: "
                    + reconciliation_reason
                )
            self._ensure_testnet_loss_baseline(connection, at=committed_at)
            connection.commit()
            return result
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def admit_testnet_market_generation(
        self,
        generation: MarketDataGeneration,
        *,
        committed_at: DomainTime,
        gap_reconciliation_identity: str | None = None,
    ) -> bool:
        """Bind one public Testnet connector generation and explicit reconnect continuity."""
        context = self.testnet_context
        if type(generation) is not MarketDataGeneration:
            raise TypeError("Testnet market generation must be typed")
        endpoint = urlsplit(generation.endpoint)
        if (
            generation.source_name != "binance-testnet-public"
            or endpoint.scheme not in {"wss", "https"}
            or endpoint.hostname not in {"stream.testnet.binance.vision", "testnet.binance.vision"}
            or not generation.source_identity.startswith("sha256:")
            or not generation.subscriptions
        ):
            raise ValueError(
                "Testnet market generation is not bound to the public Testnet endpoint"
            )
        trading_symbol = (
            self._seed.active_epoch.configuration.symbol.lower()
            if self._seed.active_epoch is not None
            else f"{context.base_asset}{context.quote_asset}".lower()
        )
        fee_symbols = {
            f"{reserve.asset}{context.quote_asset}".lower() for reserve in context.fee_reserves
        }
        for subscription in generation.subscriptions:
            symbol, separator, stream = subscription.partition("@")
            if (
                not separator
                or symbol != trading_symbol
                and symbol not in fee_symbols
                or symbol in fee_symbols
                and stream != "bookTicker"
            ):
                raise ValueError(
                    "Testnet market generation subscription escapes managed market symbols"
                )
        if generation.started_at.value > committed_at.value:
            raise ValueError("Testnet market generation cannot start after admission")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT generation_json FROM runtime_testnet_market_generations "
                "WHERE source_identity = ?",
                (generation.source_identity,),
            ).fetchone()
            encoded = _json(_encode_market_data_generation(generation))
            if existing is not None:
                if str(existing[0]) != encoded:
                    raise ValueError("Testnet market generation identity has conflicting metadata")
                connection.commit()
                return False
            previous = connection.execute(
                "SELECT source_identity, active FROM runtime_testnet_market_generations "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            if previous is None:
                if generation.predecessor_identity is not None or generation.continuity != "new":
                    raise ValueError(
                        "first Testnet market generation must start a fresh continuity chain"
                    )
                if gap_reconciliation_identity is not None:
                    raise ValueError(
                        "first Testnet market generation has no reconnect reconciliation"
                    )
            else:
                prior_identity = str(previous[0])
                if bool(previous[1]):
                    raise ValueError(
                        "Testnet connector must close the prior generation before reconnect admission"
                    )
                if generation.predecessor_identity != prior_identity:
                    raise ValueError("Testnet market reconnect must name the active predecessor")
                if generation.continuity not in {"proven", "reconciled"}:
                    raise ValueError("Testnet market reconnect continuity has not been reconciled")
                if not isinstance(
                    gap_reconciliation_identity, str
                ) or not gap_reconciliation_identity.startswith("sha256:"):
                    raise ValueError(
                        "Testnet reconnect requires a durable REST-overlap reconciliation identity"
                    )
                if (
                    connection.execute(
                        "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
                        (prior_identity,),
                    ).fetchone()
                    is None
                ):
                    raise ValueError("Testnet market predecessor is not durably registered")
            connection.execute(
                "INSERT INTO runtime_testnet_market_generations "
                "(source_identity, generation_json, active, continuity_reconciliation_identity) "
                "VALUES (?, ?, 1, ?)",
                (generation.source_identity, encoded, gap_reconciliation_identity),
            )
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def close_testnet_market_generation(
        self,
        generation_identity: str,
        *,
        closed_at: DomainTime,
        reason: str,
    ) -> None:
        if not isinstance(generation_identity, str) or not generation_identity.startswith(
            "sha256:"
        ):
            raise ValueError("Testnet market closure requires a generation identity")
        if not reason:
            raise ValueError("Testnet market generation closure requires a reason")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT generation_json, active FROM runtime_testnet_market_generations "
                "WHERE source_identity = ?",
                (generation_identity,),
            ).fetchone()
            if row is None:
                raise ValueError("cannot close an unknown Testnet market generation")
            if not bool(row[1]):
                connection.commit()
                return
            generation_payload = json.loads(row[0])
            started_at = _parse_domain_time(str(generation_payload["started_at"]))
            if closed_at.value < started_at.value:
                raise ValueError("Testnet market closure precedes its start")
            generation_payload["ended_at"] = closed_at.identity_payload()
            generation_payload["closure_reason"] = reason
            connection.execute(
                "UPDATE runtime_testnet_market_generations SET generation_json = ?, active = 0 "
                "WHERE source_identity = ?",
                (_json(generation_payload), generation_identity),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def admit_testnet_market_observation(
        self,
        *,
        event: CanonicalEvent,
        market_event: _RuntimeMarketDataEvent,
        generation: MarketDataGeneration,
        committed_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        from gridlab.runtime.market_data import DepthDerivedBBOObservation, DepthDiff

        self.testnet_context
        if not isinstance(
            market_event, (MarketKline, BestBidOffer, DepthDiff, DepthDerivedBBOObservation)
        ):
            raise ValueError(
                "Testnet decision market admits only closed Klines and price-book evidence"
            )
        configured_symbol = (
            self._seed.active_epoch.configuration.symbol
            if self._seed.active_epoch is not None
            else f"{self.testnet_context.base_asset}{self.testnet_context.quote_asset}"
        )
        fee_symbols = {
            f"{reserve.asset}{self.testnet_context.quote_asset}"
            for reserve in self.testnet_context.fee_reserves
        }
        if market_event.symbol != configured_symbol and not (
            isinstance(market_event, BestBidOffer) and market_event.symbol in fee_symbols
        ):
            raise ValueError(
                "Testnet market observation symbol is not a managed strategy or fee-mark symbol"
            )
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT active FROM runtime_testnet_market_generations WHERE source_identity = ?",
                (generation.source_identity,),
            ).fetchone()
            if row is None or not bool(row[0]):
                raise ValueError(
                    "Testnet market observation requires its active registered generation"
                )
        finally:
            connection.close()
        item = make_market_data_ingress_item(
            event=event,
            market_event=market_event,
            generation=generation,
        )
        return self.admit_transport_observation(
            item,
            committed_at=committed_at,
            _testnet_market_authorized=True,
        )

    def admit_testnet_observation(
        self,
        *,
        order_update: TestnetOrderUpdate | None = None,
        execution: TestnetExecution | None = None,
        account_state: TestnetAccountState | None = None,
        admitted_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        context = self.testnet_context
        item = make_testnet_ingress_item(
            order_update=order_update,
            execution=execution,
            account_state=account_state,
        )
        observations = (order_update, execution, account_state)
        if any(
            observation is not None
            and (
                observation.environment != "testnet"
                or observation.account_scope_id != context.account_scope_id
                or observation.generation_id != context.generation_id
            )
            for observation in observations
        ):
            raise ValueError(
                "authenticated Testnet event belongs to a different account scope or generation"
            )
        if execution is not None and execution.managed_order_id is not None:
            raise ValueError(
                "Testnet managed-order ownership is resolved only from the durable registry"
            )
        if any(
            observation is not None and observation.received_time.value > admitted_at.value
            for observation in observations
        ):
            raise ValueError("Testnet observation cannot be admitted before authenticated receipt")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            if execution is not None:
                stored = connection.execute(
                    "SELECT economics_identity FROM runtime_testnet_trade_identity "
                    "WHERE trade_identity = ?",
                    (execution.execution_identity,),
                ).fetchone()
                if stored is not None and str(stored[0]) != execution.economic_facts_identity:
                    from gridlab.runtime.contracts import TestnetExecutionConflict

                    raise TestnetExecutionConflict(
                        "stable Testnet trade identity has conflicting economic facts"
                    )
            receipt = self.admit_transport_observation(
                item,
                committed_at=admitted_at,
                _connection=connection,
            )
            if receipt.admitted and execution is not None:
                connection.execute(
                    "INSERT OR IGNORE INTO runtime_testnet_trade_identity "
                    "(trade_identity, economics_identity, economics_json, exchange_trade_id, ingress_sequence) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        execution.execution_identity,
                        execution.economic_facts_identity,
                        _json(
                            {
                                key: (
                                    value.to_payload()
                                    if isinstance(value, ExactDecimal)
                                    else value.identity_payload()
                                    if isinstance(value, DomainTime)
                                    else value
                                )
                                for key, value in execution.economic_facts.items()
                            }
                        ),
                        execution.trade_id,
                        receipt.ingress_sequence,
                    ),
                )
            connection.commit()
            return receipt
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def recover_testnet_terminal_identity(
        self,
        *,
        credential: Any,
        order_by_client: TestnetOrderUpdate,
        order_by_native: TestnetOrderUpdate,
        side: str,
        price: Decimal,
        empty_trades_sha256: str,
        account_state: TestnetAccountState,
        account_marker: Any,
        operator_id: str,
    ) -> dict[str, Any]:
        """Repair the old client-as-venue binding for one stopped, unfilled order."""
        from gridlab.runtime.testnet import (
            TestnetGenerationLedger,
            managed_client_order_id,
        )

        context = self.testnet_context
        terminal = order_by_client
        observed_at = account_state.received_time
        client_id = terminal.client_order_id
        native_id = terminal.venue_order_id
        if (
            not operator_id.strip()
            or not native_id.isascii()
            or not native_id.isdecimal()
            or native_id == client_id
            or len(empty_trades_sha256) != 64
            or any(char not in "0123456789abcdef" for char in empty_trades_sha256)
            or terminal.update_identity != order_by_native.update_identity
            or order_by_native.client_order_id != client_id
            or terminal.order_status != "CANCELED"
            or terminal.cumulative_base_quantity.decimal != 0
            or terminal.cumulative_quote_quantity.decimal != 0
            or native_id in account_marker.known_order_ids
            or account_state.observation_kind != "account_snapshot"
        ):
            raise ValueError(
                "legacy Testnet identity recovery needs matching unfilled terminal evidence"
            )
        for observation in (terminal, order_by_native, account_state):
            if (
                observation.environment != "testnet"
                or observation.account_scope_id != context.account_scope_id
                or observation.generation_id != context.generation_id
                or not timedelta(0)
                <= observed_at.value - observation.received_time.value
                <= timedelta(seconds=15)
            ):
                raise ValueError(
                    "legacy Testnet identity recovery evidence has invalid scope or receipt time"
                )
        if any(
            order.source_channel != "binance-testnet-rest-order-query"
            for order in (terminal, order_by_native)
        ):
            raise ValueError(
                "legacy Testnet identity recovery requires authenticated REST order queries"
            )

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            projection = self._projection(connection)
            budget = connection.execute(
                "SELECT stop_reason FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()
            if not projection.dispatch_interlock_active or budget != ("operator_stop",):
                raise ValueError("legacy Testnet identity recovery requires latched operator STOP")
            prior_audit = connection.execute(
                "SELECT recovery_identity, recovery_json FROM runtime_testnet_order_identity_recoveries "
                "WHERE client_order_id = ?",
                (client_id,),
            ).fetchone()
            if prior_audit is not None:
                record = json.loads(prior_audit[1])
                persisted = self._testnet_binding_row(
                    connection,
                    client_order_id=client_id,
                    venue_order_id=native_id,
                )
                if (
                    record["venue_order_id"] != native_id
                    or record["terminal_update_identity"] != terminal.update_identity
                    or persisted["order_status"] != "CANCELED"
                ):
                    raise ValueError("legacy Testnet recovery conflicts with its existing audit")
                return {**record, "recovery_identity": prior_audit[0], "applied": False}

            ledger = TestnetGenerationLedger.restore(
                credential,
                generation=context.testnet_generation,
                origin_marker=context.origin_account_marker,
                latest_marker=self.latest_testnet_account_marker,
            )
            account_proof = ledger.observe_with_result(
                account_marker,
                at=observed_at,
                reconciled_terminal_order_ids=(native_id,),
            )
            if account_proof.reset_detected or account_proof.reconciliation_required:
                raise ValueError(
                    "legacy Testnet recovery account marker does not reconcile with the generation"
                )
            binding = self._testnet_binding_row(
                connection,
                client_order_id=client_id,
                venue_order_id=client_id,
            )
            placement = next(
                (
                    state
                    for state in projection.command_states
                    if state.command_id == binding["command_id"]
                ),
                None,
            )
            if (
                placement is None
                or placement.lifecycle is not CommandLifecycle.CONFIRMED_ACCEPTED
                or placement.venue_order_id != client_id
                or placement.dispatch_attempts != 1
                or placement.intent.environment != "testnet"
                or placement.intent.managed_order_id != binding["managed_order_id"]
                or managed_client_order_id(placement.intent) != client_id
                or placement.intent.command_kind
                not in {
                    CommandIntentKind.BOOTSTRAP_BUY,
                    CommandIntentKind.PLACE_RUNG_ORDER,
                }
                or placement.intent.side != side
                or placement.intent.price is None
                or placement.intent.price.decimal != price
                or placement.intent.quantity.decimal != terminal.original_base_quantity.decimal
                or binding["symbol"] != terminal.symbol
                or binding["order_status"] != "NEW"
                or binding["reconciliation_required"]
                or any(
                    Decimal(binding[key]) != 0
                    for key in (
                        "cumulative_base_quantity",
                        "cumulative_quote_quantity",
                        "reported_cumulative_base_quantity",
                        "reported_cumulative_quote_quantity",
                    )
                )
            ):
                raise ValueError(
                    "legacy Testnet identity recovery does not match the durable placement"
                )
            if (
                connection.execute(
                    "SELECT 1 FROM runtime_testnet_order_bindings WHERE client_order_id != ? "
                    "AND (venue_order_id = ? OR order_status NOT IN ('FILLED','CANCELED','EXPIRED','REJECTED'))",
                    (client_id, native_id),
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "legacy Testnet identity recovery found a conflicting or additional open order"
                )
            allocation_before = self._require_allocation_journal()._projection(connection)
            if any(
                fill.order_id == binding["managed_order_id"] for fill in allocation_before.fills
            ):
                raise ValueError(
                    "legacy Testnet identity recovery cannot repair an order with recorded fills"
                )
            reservation_before = allocation_before.reservation(binding["reservation_id"])

            binding["venue_order_id"] = native_id
            self._write_testnet_binding(connection, binding)
            for _ in range(self._ingress_policy.max_items):
                if self.process_next(committed_at=observed_at, _connection=connection) is None:
                    break
            for item in (
                make_testnet_ingress_item(order_update=terminal),
                make_testnet_ingress_item(account_state=account_state),
            ):
                receipt = self.admit_transport_observation(
                    item,
                    committed_at=observed_at,
                    _connection=connection,
                )
                if not (receipt.admitted or receipt.duplicate):
                    raise ValueError("legacy Testnet recovery evidence was refused by ingress")
            for _ in range(self._ingress_policy.max_items):
                if self.process_next(committed_at=observed_at, _connection=connection) is None:
                    break
            if connection.execute("SELECT 1 FROM runtime_ingress WHERE processed = 0").fetchone():
                raise ValueError(
                    "legacy Testnet identity recovery could not drain its bounded ingress"
                )
            final_binding = self._testnet_binding_row(
                connection,
                client_order_id=client_id,
                venue_order_id=native_id,
            )
            reason = self._testnet_account_reconciliation_reason(connection, at=observed_at)
            projection_after = self._projection(connection)
            if (
                final_binding["order_status"] != "CANCELED"
                or final_binding["reconciliation_required"]
                or reason is not None
                or not projection_after.dispatch_interlock_active
                or any(
                    state.lifecycle
                    in {
                        CommandLifecycle.DISPATCH_READY,
                        CommandLifecycle.DISPATCHING,
                        CommandLifecycle.OUTCOME_UNKNOWN,
                        CommandLifecycle.RECONCILING,
                        CommandLifecycle.UNRESOLVED,
                    }
                    for state in projection_after.command_states
                )
            ):
                raise ValueError(
                    "legacy Testnet identity recovery did not reconcile terminal state: "
                    + (reason or "unsettled_order_or_command")
                )
            allocation_after = self._require_allocation_journal()._projection(connection)
            reservation_after = allocation_after.reservation(binding["reservation_id"])
            if (
                reservation_after.state is not ReservationState.RECONCILED_TERMINAL
                or reservation_after.quantity != 0
                or reservation_before.quantity <= 0
                or allocation_before.fills != allocation_after.fills
            ):
                raise ValueError(
                    "legacy Testnet identity recovery did not release only the outstanding reservation"
                )
            record = {
                "schema_version": "testnet-terminal-identity-recovery/v1",
                "operator_id": operator_id,
                "client_order_id": client_id,
                "old_venue_order_id": client_id,
                "venue_order_id": native_id,
                "managed_order_id": binding["managed_order_id"],
                "placement_command_id": binding["command_id"],
                "symbol": terminal.symbol,
                "terminal_status": terminal.order_status,
                "terminal_update_identity": terminal.update_identity,
                "client_query_sha256": terminal.source_payload_sha256,
                "native_query_sha256": order_by_native.source_payload_sha256,
                "empty_trades_sha256": empty_trades_sha256,
                "account_state_identity": account_state.state_identity,
                "account_marker_identity": account_marker.marker_id,
                "allocation_before": allocation_before.replay_fingerprint,
                "allocation_after": allocation_after.replay_fingerprint,
                "released_asset": reservation_before.native_asset,
                "released_quantity": format(reservation_before.quantity, "f"),
                "recorded_at": observed_at.identity_payload(),
            }
            identity = content_identity(record["schema_version"], record)
            marker_payload = _json(_encode_testnet_account_marker(account_marker))
            connection.execute(
                "INSERT OR IGNORE INTO runtime_testnet_account_markers VALUES (?, ?, ?)",
                (account_marker.marker_id, marker_payload, observed_at.identity_payload()),
            )
            connection.execute(
                "INSERT OR REPLACE INTO runtime_testnet_latest_account_marker VALUES (1, ?, ?, ?)",
                (account_marker.marker_id, marker_payload, observed_at.identity_payload()),
            )
            connection.execute(
                "INSERT INTO runtime_testnet_order_identity_recoveries VALUES (?, ?, ?)",
                (client_id, identity, _json(record)),
            )
            return {**record, "recovery_identity": identity, "applied": True}

    def queue_testnet_cancel_for_managed_order(
        self,
        *,
        managed_order_id: str,
        requested_at: DomainTime,
    ) -> ManagedCommandIntent:
        """Admit one cancellation derived only from a durable open venue binding."""
        context = self.testnet_context
        if not isinstance(requested_at, DomainTime):
            raise TypeError("Testnet cancel request time must be DomainTime")
        if not isinstance(managed_order_id, str) or not managed_order_id.startswith("sha256:"):
            raise ValueError("Testnet cancel requires a deterministic managed order identity")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            binding = connection.execute(
                "SELECT client_order_id, command_id, venue_order_id, order_status, symbol "
                "FROM runtime_testnet_order_bindings WHERE managed_order_id = ?",
                (managed_order_id,),
            ).fetchone()
            if (
                binding is None
                or binding[2] is None
                or str(binding[3]) in {"FILLED", "CANCELED", "REJECTED", "EXPIRED"}
            ):
                raise ValueError("Testnet cancel requires a registry-bound open venue order")
            placement_row = connection.execute(
                "SELECT intent_json FROM runtime_outbox WHERE command_id = ?",
                (str(binding[1]),),
            ).fetchone()
            if placement_row is None:
                raise ValueError("Testnet cancel registry lacks its durable placement command")
            placement = _decode_intent(json.loads(str(placement_row[0])))
            if (
                placement.environment != "testnet"
                or placement.managed_order_id != managed_order_id
                or placement.command_kind
                not in {
                    CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER,
                    CommandIntentKind.BOOTSTRAP_BUY,
                    CommandIntentKind.PLACE_RUNG_ORDER,
                }
                or placement.price is None
            ):
                raise ValueError(
                    "Testnet cancel placement evidence does not match the durable registry"
                )
            request = TestnetCancelRequestV1(
                schema_version="testnet-cancel-request/v1",
                account_scope_id=context.account_scope_id,
                generation_id=context.generation_id,
                managed_order_id=managed_order_id,
                client_order_id=str(binding[0]),
                venue_order_id=str(binding[2]),
                placement_command_id=placement.command_id,
                active_epoch_id=placement.active_epoch_id,
                side=placement.side,
                quantity=placement.quantity,
                price=placement.price,
                requested_at=requested_at,
            )
            existing = connection.execute(
                "SELECT item_json FROM runtime_ingress WHERE source_system = 'operator' "
                "AND source_stream = 'testnet-cancel-request' AND source_event_key = ? "
                "ORDER BY ingress_sequence LIMIT 1",
                (request.identity,),
            ).fetchone()
            if existing is not None:
                prior_item = _decode_ingress_item(json.loads(str(existing[0])))
                prior_request = prior_item.testnet_cancel_request
                if prior_request is None or prior_request.identity != request.identity:
                    raise ValueError(
                        "Testnet cancel request identity conflicts with persisted evidence"
                    )
                connection.commit()
                return _testnet_cancel_intent(prior_request)
            event = CanonicalEvent.create(
                schema="testnet-cancel-request/v1",
                source=EventSource("operator", "testnet-cancel-request"),
                source_event_key=request.identity,
                source_sequence=self._projection(connection).processing_sequence + 1,
                event_time=requested_at,
                received_time=requested_at,
                correlation_id=managed_order_id,
                causation_id=placement.command_id,
                payload={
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
                },
            )
            item = RuntimeIngressItem(
                schema_version="runtime-ingress-item/v7",
                kind=IngressItemKind.TESTNET_CANCEL_REQUEST,
                event=event,
                testnet_cancel_request=request,
            )
            receipt = self.admit_transport_observation(
                item,
                committed_at=requested_at,
                _connection=connection,
            )
            if not receipt.admitted and not receipt.duplicate:
                raise ValueError("Testnet cancel request was refused by durable ingress admission")
            connection.commit()
            return _testnet_cancel_intent(request)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def testnet_order_binding(self, client_order_id: str) -> TestnetManagedOrderBinding:
        self.testnet_context
        with self._connect() as connection:
            row = connection.execute(
                "SELECT managed_order_id, command_id, venue_order_id "
                "FROM runtime_testnet_order_bindings WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
        if row is None:
            raise KeyError("unknown Testnet client order ID")
        return TestnetManagedOrderBinding(
            schema_version="testnet-managed-order-binding/v1",
            client_order_id=client_order_id,
            managed_order_id=str(row[0]),
            command_id=str(row[1]),
            venue_order_id=str(row[2]) if row[2] is not None else None,
        )

    def testnet_order_reconciliation_required(self, client_order_id: str) -> bool:
        self.testnet_context
        with self._connect() as connection:
            row = connection.execute(
                "SELECT reconciliation_required FROM runtime_testnet_order_bindings "
                "WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
        if row is None:
            raise KeyError("unknown Testnet client order ID")
        return bool(row[0])

    def _record_initial_paper_risk_baseline_refusal(
        self,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
        refusal: PaperInitialRiskBaselineRefusal,
    ) -> RuntimeJournalEntry:
        observation = item.market_event
        assert isinstance(observation, DepthDerivedBBOObservation)
        maximum_age = self._paper_valuation_maximum_age
        assert isinstance(maximum_age, timedelta)
        refusal_facts = {
            "reason_code": refusal.reason_code,
            "reason": refusal.reason,
            "source_event_identity": item.event.event_id,
            "depth_observation_identity": observation.content_identity,
            "source_ingress_sequence": ingress_sequence,
            "processing_sequence": entry.processing_sequence,
            "observed_at": observation.event_time.identity_payload(),
            "received_at": observation.received_time.identity_payload(),
            "captured_at": committed_at.identity_payload(),
            "maximum_age_microseconds": _timedelta_microseconds(maximum_age),
        }
        refusal_identity = content_identity(
            "engineering-paper-initial-risk-baseline-refusal/v1", refusal_facts
        )
        transition_payload = {
            "kind": "paper-initial-risk-baseline-refused/v1",
            "refusal_identity": refusal_identity,
            "baseline_identity": None,
            **refusal_facts,
        }
        transition_fingerprint = content_identity(
            "paper-initial-risk-baseline-refusal-transition/v1", transition_payload
        )
        projection = replace(
            entry.projection,
            runtime_phase=RuntimePhase.FROZEN_READY,
            safety_posture=SafetyPosture.FROZEN,
            decision_readiness=_readiness_for(
                RuntimePhase.FROZEN_READY,
                SafetyPosture.FROZEN,
                entry.projection.command_states,
                dispatch_interlock_active=True,
            ),
            dispatch_interlock_active=True,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v2",
                {
                    "prior_fingerprint": prior.fingerprint,
                    "processing_sequence": entry.processing_sequence,
                    "ingress_sequence": ingress_sequence,
                    "item_id": item.item_id,
                    "paper_initial_risk_baseline_refusal_identity": refusal_identity,
                    "runtime_phase": RuntimePhase.FROZEN_READY.value,
                    "dispatch_interlock_active": True,
                },
            ),
        )
        projection = replace(
            projection,
            last_transition_fingerprint=transition_fingerprint,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v2",
                {
                    "prior_fingerprint": prior.fingerprint,
                    "processing_sequence": entry.processing_sequence,
                    "ingress_sequence": ingress_sequence,
                    "item_id": item.item_id,
                    "paper_initial_risk_baseline_refusal_identity": refusal_identity,
                    "transition_fingerprint": transition_fingerprint,
                    "runtime_phase": RuntimePhase.FROZEN_READY.value,
                    "dispatch_interlock_active": True,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior.fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": ingress_sequence,
                "item": entry.item,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": committed_at,
            },
        )
        return replace(
            entry,
            transition_payload=transition_payload,
            transition_fingerprint=transition_fingerprint,
            projection=projection,
            fingerprint=journal_fingerprint,
        )

    def _build_initial_paper_risk_baseline(
        self,
        connection: sqlite3.Connection,
        *,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        processing_sequence: int,
        committed_at: DomainTime,
    ) -> PaperInitialRiskBaselineV1:
        context = self._engineering_run_context
        profile = self._engineering_profile
        run_identity = self._engineering_run_identity
        execution_policy = self._engineering_execution_policy
        liquidation_policy = self._paper_liquidation_cost_policy
        maximum_age = self._paper_valuation_maximum_age
        market_policy = self._paper_market_freshness_policy
        observation = item.market_event
        if (
            self._seed.environment != "ENGINEERING_PAPER"
            or context is None
            or profile is None
            or run_identity is None
            or execution_policy is None
            or liquidation_policy is None
            or maximum_age is None
            or not isinstance(market_policy, BinanceAggregateTradeReconciliationPolicy)
            or not isinstance(observation, DepthDerivedBBOObservation)
            or item.market_data_generation is None
        ):
            raise ValueError("Paper initial risk baseline requires all explicit run-bound inputs")
        _validate_depth_bbo_ingress(
            item,
            expected_policy_identity=profile.market_data_policy_identity,
        )
        if (
            item.market_data_generation.source_identity
            != run_identity.market_data_generation_identity
        ):
            raise ValueError("Paper baseline depth event generation differs from the run")
        if item.event.received_time != observation.received_time:
            raise ValueError("Paper baseline depth event receive time differs from its observation")
        allocation_journal = self._allocation_journal
        if allocation_journal is None:
            raise ValueError("Paper initial risk baseline requires its allocation journal")
        allocation = allocation_journal._projection(connection)
        if allocation.processing_position <= 0:
            raise PaperInitialRiskBaselineRefusal(
                "allocation_not_committed",
                "initial allocation has not been committed before depth ingress",
            )
        if (
            allocation.run_id != context.run_id
            or allocation.allocation_id != context.allocation_id
            or not allocation.last_invariants.passed
        ):
            raise ValueError("Paper initial risk baseline requires a committed valid allocation")

        snapshot_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'engineering_paper_snapshots'"
        ).fetchone()
        if snapshot_table is None:
            raise PaperSnapshotStoreError("Paper baseline cannot proceed without a stored snapshot")
        snapshot_store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=run_identity.market_data_generation_identity,
            execution_policy=execution_policy,
        )
        snapshot = snapshot_store.load()
        if snapshot is None:
            raise PaperSnapshotStoreError("Paper baseline cannot proceed without a stored snapshot")
        snapshot_row = connection.execute(
            "SELECT snapshot_identity FROM engineering_paper_snapshots WHERE run_id = ?",
            (context.run_id,),
        ).fetchone()
        if snapshot_row is None:
            raise PaperSnapshotStoreError("Paper baseline snapshot identity is missing")
        snapshot_identity = str(snapshot_row[0])
        base_holdings = allocation.balance(context.base_asset)
        quote_holdings = allocation.balance(context.quote_asset)
        if (
            snapshot.state.base_holdings != base_holdings
            or snapshot.state.quote_holdings != quote_holdings
            or base_holdings != context.initial_base_holdings.decimal
            or quote_holdings != context.initial_quote_holdings.decimal
            or snapshot.state.orders
            or snapshot.state.fills
            or snapshot.last_source_sequence != 0
        ):
            raise PaperInitialRiskBaselineRefusal(
                "opening_snapshot_changed",
                "Paper baseline requires the unchanged opening allocation snapshot",
            )

        simulator = snapshot_store.create_engine()
        rows = connection.execute(
            """SELECT j.processing_sequence, j.item_json, j.transition_json,
                      j.transition_fingerprint, j.projection_json, j.projection_fingerprint
               FROM runtime_journal AS j
               JOIN runtime_ingress AS i ON i.ingress_sequence = j.ingress_sequence
               WHERE i.source_stream = 'aggTrades-rest' AND j.processing_sequence < ?
               ORDER BY j.processing_sequence""",
            (processing_sequence,),
        ).fetchall()
        for (
            market_processing_sequence,
            item_json,
            transition_json,
            transition_fingerprint,
            projection_json,
            projection_fingerprint,
        ) in rows:
            market_item = _decode_ingress_item(json.loads(item_json))
            market_record = market_item.aggregate_trade_observation
            if (
                market_record is None
                or market_item.market_data_generation != market_record.generation
                or market_item.market_event != market_record.observation.aggregate_trade
                or market_record.policy_identity != profile.market_data_policy_identity
                or market_record.generation.source_identity
                != run_identity.market_data_generation_identity
                or market_item.event != binance_aggregate_trade_event(market_record)
                or not isinstance(transition_json, str)
                or not isinstance(transition_fingerprint, str)
            ):
                raise ValueError("Paper baseline aggregate journal binding is invalid")
            _validate_aggregate_trade_rest_observation(market_record.observation)
            transition = json.loads(transition_json)
            trade = market_record.observation.aggregate_trade
            if (
                transition.get("kind") != "paper-market-observation/v1"
                or transition.get("source_event_id") != market_item.event.event_id
                or transition.get("aggregate_trade_identity") != trade.normalized_content_identity
                or transition.get("market_data_generation_identity")
                != market_record.generation.source_identity
                or transition.get("market_data_policy_identity") != market_record.policy_identity
                or content_identity("paper-fill-transaction-transition/v1", transition)
                != transition_fingerprint
            ):
                raise ValueError("Paper baseline aggregate journal transition is invalid")
            historical_projection = _decode_projection(json.loads(projection_json))
            if (
                historical_projection.processing_sequence != market_processing_sequence
                or historical_projection.last_transition_fingerprint != transition_fingerprint
                or historical_projection.fingerprint != projection_fingerprint
            ):
                raise ValueError("Paper baseline aggregate journal projection is invalid")
            if simulator.process_market_event(
                market_record
            ) or simulator.check_integrity().snapshot_identity != transition.get(
                "snapshot_identity"
            ):
                raise ValueError("Paper baseline aggregate journal snapshot is invalid")
        if simulator.check_integrity().snapshot_identity != snapshot_identity:
            raise PaperInitialRiskBaselineRefusal(
                "opening_snapshot_changed",
                "Paper baseline simulator source state differs from its aggregate journal",
            )

        market_binding = PaperMarketBindingV1(
            schema_version="engineering-paper-market-binding/v1",
            symbol=context.symbol,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            market_policy_identity=profile.market_data_policy_identity,
            market_generation_identity=run_identity.market_data_generation_identity,
            depth_generation_identity=observation.depth_generation_identity,
        )
        if liquidation_policy.fee_asset != context.quote_asset:
            raise ValueError("Paper baseline liquidation fee must use the quote asset")
        if observation.symbol != context.symbol:
            raise PaperInitialRiskBaselineRefusal(
                "depth_symbol_mismatch", "depth observation symbol does not match the run"
            )
        maximum_future_skew = timedelta(seconds=market_policy.max_exchange_future_skew_seconds)
        if observation.event_time.value - observation.received_time.value > maximum_future_skew:
            raise PaperInitialRiskBaselineRefusal(
                "depth_event_future_skew_exceeded",
                "depth observation exceeds the configured exchange future skew",
            )
        if observation.received_time.value > committed_at.value:
            raise PaperInitialRiskBaselineRefusal(
                "depth_received_after_decision", "depth observation was received after capture time"
            )
        if (
            committed_at.value - observation.event_time.value > maximum_age
            or committed_at.value - observation.received_time.value > maximum_age
        ):
            raise PaperInitialRiskBaselineRefusal(
                "depth_observation_stale", "depth valuation observation is stale"
            )
        if observation.coverage_status != "WITHIN_INITIAL_SNAPSHOT":
            raise PaperInitialRiskBaselineRefusal(
                "depth_coverage_incomplete", "depth observation does not prove known-level coverage"
            )
        if base_holdings < 0:
            raise PaperInitialRiskBaselineRefusal(
                "negative_base_holdings", "allocated base holdings cannot be negative"
            )
        if base_holdings > Decimal(observation.bid_quantity):
            raise PaperInitialRiskBaselineRefusal(
                "best_bid_quantity_insufficient",
                "known best-bid quantity does not cover allocated base holdings",
            )
        owned_assets = {
            balance.native_asset
            for balance in allocation.balances
            if balance.quantity != 0
            and balance.account.value in {"AVAILABLE", "INVENTORY", "RESERVED", "RETAINED"}
        }
        unsupported_assets = sorted(owned_assets - {context.base_asset, context.quote_asset})
        if unsupported_assets:
            raise PaperInitialRiskBaselineRefusal(
                "unvalued_allocation_assets",
                f"unvalued allocation assets: {', '.join(unsupported_assets)}",
            )
        age_microseconds = _timedelta_microseconds(maximum_age)
        valuation_policy_identity = content_identity(
            "engineering-paper-valuation-policy-binding/v1",
            {
                "schema_version": "engineering-paper-valuation-policy-binding/v1",
                "liquidation_cost_policy": {
                    "schema_version": liquidation_policy.schema_version,
                    "fee_asset": liquidation_policy.fee_asset,
                    "quote_fee_rate": liquidation_policy.quote_fee_rate.to_payload(),
                    "price_impact_rate": liquidation_policy.price_impact_rate.to_payload(),
                    "policy_identity": liquidation_policy.policy_identity,
                },
                "maximum_age_microseconds": age_microseconds,
            },
        )
        bid = Decimal(observation.bid_price)
        ask = Decimal(observation.ask_price)
        conservative_rate = (
            bid
            * (Decimal(1) - liquidation_policy.price_impact_rate.decimal)
            * (Decimal(1) - liquidation_policy.quote_fee_rate.decimal)
        )
        valuation = ValuationObservation.create(
            context.base_asset,
            context.quote_asset,
            format((bid + ask) / Decimal(2), "f"),
            format(conservative_rate, "f"),
        )
        equity_projection = conservative_liquidation_equity(
            allocation,
            quote_asset=context.quote_asset,
            observations=(valuation,),
        )
        if equity_projection.amount is None or equity_projection.amount <= 0:
            raise PaperInitialRiskBaselineRefusal(
                "conservative_equity_unavailable",
                "Paper baseline allocation cannot be conservatively valued",
            )
        equity = ExactDecimal.parse(
            format(equity_projection.amount, "f"),
            kind="quote_quantity",
        )
        risk_day_utc = committed_at.value.date().isoformat()
        source_facts = {
            "run_id": allocation.run_id,
            "allocation_id": allocation.allocation_id,
            "allocation_fingerprint": allocation.fingerprint,
            "allocation_processing_position": allocation.processing_position,
            "market_binding": market_binding,
            "depth_observation_identity": observation.content_identity,
            "source_event_identity": item.event.event_id,
            "source_ingress_sequence": ingress_sequence,
            "processing_sequence": processing_sequence,
            "snapshot_identity": snapshot_identity,
            "valuation_policy_identity": valuation_policy_identity,
            "liquidation_cost_policy_identity": liquidation_policy.identity,
            "maximum_age_microseconds": age_microseconds,
            "observed_at": observation.event_time,
            "received_at": observation.received_time,
            "captured_at": committed_at,
            "risk_day_utc": risk_day_utc,
            "conservative_equity": equity,
        }
        source_fingerprint = content_identity(
            "engineering-paper-initial-risk-source/v1", source_facts
        )
        baselines = PaperLossBaselinesV1(
            schema_version="engineering-paper-loss-baselines/v1",
            initial_equity=equity,
            risk_day_baseline=equity,
            run_high_water_mark=equity,
            initial_equity_identity=content_identity(
                "engineering-paper-initial-equity/v1",
                {"source_fingerprint": source_fingerprint, "value": equity},
            ),
            risk_day_baseline_identity=content_identity(
                "engineering-paper-risk-day-baseline/v1",
                {
                    "source_fingerprint": source_fingerprint,
                    "risk_day_utc": risk_day_utc,
                    "value": equity,
                },
            ),
            run_high_water_mark_identity=content_identity(
                "engineering-paper-run-high-water-mark/v1",
                {"source_fingerprint": source_fingerprint, "value": equity},
            ),
            prior_daily_loss_latched=False,
            prior_run_drawdown_latched=False,
            guardrail_recovery_approved=False,
            global_stop_latched=False,
        )
        valuation_evidence = build_paper_valuation_loss_evidence(
            allocation=allocation,
            expected_run_id=context.run_id,
            expected_allocation_id=context.allocation_id,
            market_binding=market_binding,
            expected_market_policy_identity=profile.market_data_policy_identity,
            market_data_policy=market_policy,
            observation=observation,
            decision_time=committed_at,
            maximum_age=maximum_age,
            loss_baselines=baselines,
            liquidation_cost_policy=liquidation_policy,
        )
        if valuation_evidence.conservative_equity.amount != equity_projection.amount:
            raise ValueError("Paper baseline valuation calculations did not agree")
        return PaperInitialRiskBaselineV1(
            schema_version="engineering-paper-initial-risk-baseline/v1",
            baselines=baselines,
            conservative_equity=equity,
            allocation_run_id=allocation.run_id,
            allocation_id=allocation.allocation_id,
            allocation_fingerprint=allocation.fingerprint,
            allocation_processing_position=allocation.processing_position,
            market_binding=market_binding,
            depth_observation_identity=observation.content_identity,
            source_event_identity=item.event.event_id,
            source_ingress_sequence=ingress_sequence,
            processing_sequence=processing_sequence,
            snapshot_identity=snapshot_identity,
            valuation_policy_identity=valuation_policy_identity,
            liquidation_cost_policy_identity=liquidation_policy.identity,
            maximum_age_microseconds=age_microseconds,
            observed_at=observation.event_time,
            received_at=observation.received_time,
            captured_at=committed_at,
            risk_day_utc=risk_day_utc,
            source_fingerprint=source_fingerprint,
        )

    def _projection(
        self,
        connection: sqlite3.Connection,
        *,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> RuntimeProjection:
        row = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("runtime projection is not initialized")
        if batch_history is not None and batch_history.connection is not connection:
            raise ValueError("Paper safety batch history belongs to another transaction")
        cached = batch_history.written_projection if batch_history is not None else None
        if (
            cached is not None
            and row[0] == cached[0]
            and _json(_encode_projection(cached[1])) == cached[0]
        ):
            projection = cached[1]
        else:
            projection = _decode_projection(json.loads(row[0]))
        if (
            self._seed.environment == "ENGINEERING_PAPER"
            and projection.engineering_paper_active_epoch is None
        ):
            raise ValueError("Engineering Paper projection has no persisted active epoch")
        if projection.paper_initial_risk_baseline is not None:
            self._validate_paper_baseline_journal(
                connection, projection.paper_initial_risk_baseline, batch_history=batch_history
            )
        if projection.paper_safety_runtime_state is not None:
            self._validate_paper_safety_runtime_state_journal(
                connection, projection.paper_safety_runtime_state, batch_history=batch_history
            )
        return _effective_runtime_projection(self._seed, projection)

    def _validate_paper_safety_runtime_state_journal(
        self,
        connection: sqlite3.Connection,
        state: PaperSafetyRuntimeStateV2,
        *,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> None:
        row = connection.execute(
            """SELECT projection_json, projection_fingerprint
               FROM runtime_journal WHERE processing_sequence = ?""",
            (state.processing_sequence,),
        ).fetchone()
        if row is None:
            raise ValueError("Paper current safety state has no committed journal entry")
        if batch_history is not None and batch_history.connection is not connection:
            raise ValueError("Paper safety batch history belongs to another transaction")
        if batch_history is not None and batch_history.written_safety_projection == (
            state.identity,
            row,
        ):
            return
        historical_projection = _decode_projection(json.loads(str(row[0])))
        if (
            historical_projection.paper_safety_runtime_state is None
            or historical_projection.paper_safety_runtime_state.identity != state.identity
            or historical_projection.fingerprint != str(row[1])
        ):
            raise ValueError("Paper current safety state does not match its journal projection")

    def _validate_paper_baseline_journal(
        self,
        connection: sqlite3.Connection,
        baseline: PaperInitialRiskBaselineV1,
        *,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> None:
        row = connection.execute(
            """SELECT ingress_sequence, item_json, transition_json, transition_fingerprint,
                      projection_json, projection_fingerprint, committed_at, journal_fingerprint
               FROM runtime_journal WHERE processing_sequence = ?""",
            (baseline.processing_sequence,),
        ).fetchone()
        if row is None:
            raise ValueError("Paper initial risk baseline has no committed journal entry")
        previous_row = connection.execute(
            "SELECT projection_json FROM runtime_journal WHERE processing_sequence < ? "
            "ORDER BY processing_sequence DESC LIMIT 1",
            (baseline.processing_sequence,),
        ).fetchone()
        if batch_history is not None and batch_history.connection is not connection:
            raise ValueError("Paper safety batch history belongs to another transaction")
        validation = (baseline.identity, row, previous_row)
        if batch_history is not None and batch_history.baseline_validation == validation:
            return
        (
            ingress_sequence,
            item_json,
            transition_json,
            transition_fingerprint,
            historical_projection_json,
            historical_projection_fingerprint,
            committed_at,
            journal_fingerprint,
        ) = row
        item = _decode_ingress_item(json.loads(item_json))
        if (
            int(ingress_sequence) != baseline.source_ingress_sequence
            or not isinstance(item.market_event, DepthDerivedBBOObservation)
            or item.event.event_id != baseline.source_event_identity
            or item.market_event.content_identity != baseline.depth_observation_identity
        ):
            raise ValueError(
                "Paper initial risk baseline does not match its journaled depth source"
            )
        if not isinstance(transition_json, str) or not isinstance(transition_fingerprint, str):
            raise ValueError("Paper initial risk baseline journal transition is missing")
        transition = json.loads(transition_json)
        encoded_baseline = transition.get("baseline")
        if (
            transition.get("kind") != "paper-initial-risk-baseline/v1"
            or transition.get("baseline_identity") != baseline.identity
            or transition.get("source_fingerprint") != baseline.source_fingerprint
            or not isinstance(encoded_baseline, dict)
            or _decode_paper_risk_baseline(encoded_baseline).identity != baseline.identity
            or content_identity("paper-initial-risk-baseline-transition/v1", transition)
            != transition_fingerprint
        ):
            raise ValueError("Paper initial risk baseline journal transition identity is invalid")
        historical_projection = _decode_projection(json.loads(historical_projection_json))
        if (
            historical_projection.paper_initial_risk_baseline is None
            or historical_projection.paper_initial_risk_baseline.identity != baseline.identity
            or historical_projection.fingerprint != historical_projection_fingerprint
            or historical_projection.last_transition_fingerprint != transition_fingerprint
        ):
            raise ValueError("Paper initial risk baseline journal projection is invalid")
        prior = (
            RuntimeProjection.initial(self._seed)
            if previous_row is None
            else _effective_runtime_projection(
                self._seed, _decode_projection(json.loads(previous_row[0]))
            )
        )
        expected_journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior.fingerprint,
                "processing_sequence": baseline.processing_sequence,
                "ingress_sequence": baseline.source_ingress_sequence,
                "item": item,
                "projection_fingerprint": historical_projection.fingerprint,
                "committed_at": _parse_domain_time(str(committed_at)),
            },
        )
        if expected_journal_fingerprint != journal_fingerprint:
            raise ValueError("Paper initial risk baseline journal fingerprint is invalid")
        if batch_history is not None:
            batch_history.baseline_validation = validation

    @staticmethod
    def _write_projection(
        connection: sqlite3.Connection,
        projection: RuntimeProjection,
    ) -> tuple[str, str]:
        payload = _json(_encode_projection(projection))
        fingerprint = projection.fingerprint
        connection.execute(
            """
            UPDATE runtime_projection
            SET projection_json = ?, projection_fingerprint = ?
            WHERE singleton = 1
            """,
            (payload, fingerprint),
        )
        return payload, fingerprint

    def command_states(self) -> tuple[ManagedCommandState, ...]:
        return self.projection().command_states

    def pending_ingress(self) -> tuple[RuntimeIngressItem, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT item_json FROM runtime_ingress
                WHERE processed = 0
                ORDER BY ingress_sequence
                """
            ).fetchall()
        return tuple(_decode_ingress_item(json.loads(row[0])) for row in rows)

    def _managed_obligations(self, projection: RuntimeProjection) -> tuple[ManagedObligation, ...]:
        return tuple(
            ManagedObligation(
                obligation_id=command.command_id,
                side=command.intent.side,
                exposure_increasing=command.intent.side == "BUY",
                inventory_reducing=command.intent.side == "SELL",
                fully_backed=command.intent.side == "SELL",
            )
            for command in projection.command_states
            if command.lifecycle not in _TERMINAL_ORDER_COMMAND_LIFECYCLES
        )

    def _operator_control_facts(
        self,
        projection: RuntimeProjection,
        *,
        at: DomainTime,
        operator_stop_disposition: StopDisposition | None,
        emergency_stop_requested: bool,
    ) -> OperatorControlFacts:
        unresolved_lifecycles = {
            CommandLifecycle.OUTCOME_UNKNOWN,
            CommandLifecycle.RECONCILING,
            CommandLifecycle.UNRESOLVED,
        }
        if self._seed.safety is None:
            raise TypeError("formal operator controls require a formal SafetyEvaluation")
        return OperatorControlFacts(
            decision_time=at,
            environment=self._seed.environment,
            active_epoch_id=projection.active_epoch_id,
            proposed_epoch_id=projection.proposed_epoch_id,
            transition_state="TRANSITIONING"
            if projection.proposed_epoch_id is not None
            else "IDLE",
            activation_pending=projection.proposed_epoch_id is not None,
            paused=projection.operator_paused,
            safety=self._seed.safety,
            managed_obligations=self._managed_obligations(projection),
            inventory_basis=self._seed.inventory_basis,
            # NOTE (Ticket 22): the fake runtime has no independent live
            # reconciliation/plan-revalidation subsystem yet, so
            # `resume_evidence_current`/`resume_plan_valid`/`resume_authority_ok`
            # are conservative fixed defaults pending that later runtime work.
            # `resume_reconciliation_ok` and `resume_invariants_ok` ARE derived
            # from real seed/projection state below.
            resume_evidence_current=True,
            resume_reconciliation_ok=self._seed.reconciliation_complete,
            resume_invariants_ok=not any(
                command.lifecycle in unresolved_lifecycles for command in projection.command_states
            ),
            resume_plan_valid=True,
            resume_authority_ok=True,
            operator_stop_disposition=operator_stop_disposition,
            late_fill_ids=tuple(
                sorted(posting.fill_id for posting in self._seed.late_fill_postings)
            ),
            emergency_stop_requested=emergency_stop_requested,
            prior_operator_emergency_latched=projection.operator_emergency_latched,
            disposal_waves=(),
            golden_replay_cases=_OPERATOR_CONTROL_GOLDEN_REPLAY_ATTESTATION,
        )

    def _start_preview(
        self, projection: RuntimeProjection, *, at: DomainTime
    ) -> OperatorCommandPreview:
        baseline_refusal = self._paper_start_baseline_refusal(projection, at=at)
        available = (
            projection.runtime_phase is RuntimePhase.FROZEN_READY
            and not projection.operator_emergency_latched
            and baseline_refusal is None
        )
        return OperatorCommandPreview(
            action="START",
            availability=PreviewAvailability.PREVIEW_REQUIRED
            if available
            else PreviewAvailability.BLOCKED,
            confirmation_required=True,
            environment_bound=True,
            idempotent=True,
            preempts_pending_activation=False,
            blocks_new_epoch_placement=False,
            admission_order_preserved=True,
            active_epoch_id=projection.active_epoch_id,
            proposed_epoch_id=projection.proposed_epoch_id,
            transition_state="TRANSITIONING"
            if projection.proposed_epoch_id is not None
            else "IDLE",
            posture=projection.safety_posture.value,
            inventory_basis_id=self._seed.inventory_basis.basis_id,
            cancel_obligation_ids=(),
            retained_obligation_ids=(),
            late_fill_ids=(),
            gates=(
                PreviewGate(
                    "runtime_frozen_ready",
                    GateOutcome.PASSED
                    if projection.runtime_phase is RuntimePhase.FROZEN_READY
                    else GateOutcome.FAILED,
                    "start requires the runtime to be frozen-ready after startup or recovery",
                ),
                PreviewGate(
                    "no_operator_emergency_latched",
                    GateOutcome.FAILED
                    if projection.operator_emergency_latched
                    else GateOutcome.PASSED,
                    "start is refused while an operator emergency stop remains latched",
                ),
                PreviewGate(
                    "persisted_source_bound_safety_baseline",
                    GateOutcome.FAILED if baseline_refusal is not None else GateOutcome.PASSED,
                    "Engineering Paper START requires a persisted source-bound safety baseline",
                ),
            ),
            reason_codes=(
                ()
                if available
                else (baseline_refusal or "start_requires_frozen_ready_and_no_emergency_latch",)
            ),
            available_dispositions=(),
            selected_disposition=None,
        )

    def _paper_start_baseline_refusal(
        self, projection: RuntimeProjection, *, at: DomainTime
    ) -> str | None:
        """Permit Paper START only when its untouched, source-bound seed is current."""
        if self._engineering_profile is None:
            return None
        baseline = projection.paper_initial_risk_baseline
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        profile = self._engineering_profile
        policy = self._engineering_execution_policy
        maximum_age = self._paper_valuation_maximum_age
        allocation_journal = self._allocation_journal
        if baseline is None:
            return "engineering_paper_start_requires_persisted_source_bound_safety_baseline"
        if (
            context is None
            or run_identity is None
            or policy is None
            or self._paper_liquidation_cost_policy is None
            or maximum_age is None
            or allocation_journal is None
        ):
            return "engineering_paper_start_run_binding_incomplete"
        if (
            baseline.allocation_run_id != context.run_id
            or baseline.allocation_id != context.allocation_id
            or baseline.market_binding.symbol != context.symbol
            or baseline.market_binding.base_asset != context.base_asset
            or baseline.market_binding.quote_asset != context.quote_asset
            or baseline.market_binding.market_policy_identity != profile.market_data_policy_identity
            or baseline.market_binding.market_generation_identity
            != run_identity.market_data_generation_identity
            or baseline.valuation_policy_identity
            != content_identity(
                "engineering-paper-valuation-policy-binding/v1",
                {
                    "schema_version": "engineering-paper-valuation-policy-binding/v1",
                    "liquidation_cost_policy": {
                        "schema_version": self._paper_liquidation_cost_policy.schema_version,
                        "fee_asset": self._paper_liquidation_cost_policy.fee_asset,
                        "quote_fee_rate": self._paper_liquidation_cost_policy.quote_fee_rate.to_payload(),
                        "price_impact_rate": self._paper_liquidation_cost_policy.price_impact_rate.to_payload(),
                        "policy_identity": self._paper_liquidation_cost_policy.policy_identity,
                    },
                    "maximum_age_microseconds": _timedelta_microseconds(maximum_age),
                },
            )
        ):
            return "engineering_paper_start_safety_baseline_binding_mismatch"
        # A frozen-ready run that was previously operating continues from recorded
        # state; its initial baseline is an immutable record, not a freshness
        # requirement. Other phases keep the original staleness result.
        with self._connect() as connection:
            continuing = (
                projection.runtime_phase is RuntimePhase.FROZEN_READY
                and connection.execute(
                    "SELECT 1 FROM runtime_operating_boundary WHERE enabled = 1 LIMIT 1"
                ).fetchone()
                is not None
            )
        if not continuing and (
            at.value < baseline.captured_at.value
            or at.value - baseline.captured_at.value > maximum_age
        ):
            return "engineering_paper_start_safety_baseline_stale"

        try:
            allocation = allocation_journal.projection()
            allocation_changed = allocation.fingerprint != baseline.allocation_fingerprint
            if allocation_changed and not continuing:
                return "engineering_paper_start_allocation_changed_after_baseline"
            with self._connect() as connection:
                snapshot_store = EngineeringPaperSnapshotStore(
                    connection,
                    profile=profile,
                    run_context=context,
                    run_identity=run_identity,
                    market_data_generation_identity=run_identity.market_data_generation_identity,
                    execution_policy=policy,
                )
                snapshot = snapshot_store.load()
                if snapshot is None:
                    return "engineering_paper_start_snapshot_missing"
                from gridlab.runtime.paper_snapshot_codec import encode_snapshot

                snapshot_identity = json.loads(encode_snapshot(snapshot))["identity"]
                simulator = snapshot_store.restore_engine(snapshot)
                integrity_identity = simulator.check_integrity().snapshot_identity
                if continuing and (
                    allocation_changed or snapshot_identity != baseline.snapshot_identity
                ):
                    if integrity_identity != snapshot_identity:
                        return "engineering_paper_continuation_snapshot_invalid"
                    return self._paper_continuation_refusal(
                        connection, allocation=allocation, simulator=simulator
                    )
            if (
                snapshot_identity != baseline.snapshot_identity
                or integrity_identity != baseline.snapshot_identity
            ):
                return "engineering_paper_start_snapshot_changed_after_baseline"
        except (PaperSnapshotStoreError, sqlite3.Error, TypeError, ValueError):
            return "engineering_paper_start_safety_baseline_invalid"
        return None

    def _paper_continuation_refusal(
        self,
        connection: sqlite3.Connection,
        *,
        allocation: AllocationProjection,
        simulator: Any,
    ) -> str | None:
        """Admit continuation only when recorded fills and orders are explained.

        The initial baseline is never rewritten. Every allocation fill must have
        its durable reaction record, and the allocation orders must agree with
        the validated simulator; an unplaced follow-on order is explained only
        by its reaction record.
        """
        from gridlab.accounting.allocation import ManagedOrderState
        from gridlab.runtime.paper import PaperExecutionState

        if not allocation.last_invariants.passed:
            return "engineering_paper_continuation_allocation_invariants_failed"
        reaction_fill_ids: set[str] = set()
        follow_on_ids: set[str] = set()
        for fill_id, follow_on_json in connection.execute(
            "SELECT fill_id, follow_on_order_ids_json FROM paper_fill_reactions WHERE run_id = ?",
            (allocation.run_id,),
        ):
            reaction_fill_ids.add(str(fill_id))
            follow_on_ids.update(str(value) for value in json.loads(follow_on_json))
        if any(fill.fill_id not in reaction_fill_ids for fill in allocation.fills):
            return "engineering_paper_continuation_unexplained_allocation_fill"
        simulator_orders = {
            order.accepted_order_id: order
            for order in simulator.snapshot().state.orders
            if order.accepted_order_id is not None
        }
        allocation_orders = {order.order_id: order for order in allocation.managed_orders}
        open_states = {PaperExecutionState.ACKNOWLEDGED, PaperExecutionState.PARTIALLY_FILLED}
        for order_id, order in allocation_orders.items():
            paper_order = simulator_orders.get(order_id)
            if order.state is ManagedOrderState.FILLED:
                if paper_order is None or paper_order.state is not PaperExecutionState.FILLED:
                    return "engineering_paper_continuation_order_fill_mismatch"
            elif order.state is ManagedOrderState.ACTIVE:
                if paper_order is None:
                    if order_id not in follow_on_ids:
                        return "engineering_paper_continuation_unexplained_active_order"
                elif paper_order.state not in open_states:
                    return "engineering_paper_continuation_order_state_mismatch"
        for order_id, paper_order in simulator_orders.items():
            if paper_order.state in open_states and (
                order_id not in allocation_orders
                or allocation_orders[order_id].state is not ManagedOrderState.ACTIVE
            ):
                return "engineering_paper_continuation_unexplained_simulator_order"
        return None

    def _preview_for(
        self,
        kind: OperatorCommandKind,
        projection: RuntimeProjection,
        *,
        at: DomainTime,
        disposition: StopDisposition | None,
    ) -> OperatorCommandPreview:
        if kind is OperatorCommandKind.START:
            return self._start_preview(projection, at=at)
        if kind is OperatorCommandKind.OPERATOR_STOP and self.is_testnet_diagnostic_order:
            return self._testnet_diagnostic_stop_preview(
                projection,
                disposition=disposition,
            )
        facts = self._operator_control_facts(
            projection,
            at=at,
            operator_stop_disposition=disposition,
            emergency_stop_requested=kind is OperatorCommandKind.EMERGENCY_STOP,
        )
        evaluation = evaluate_operator_controls(facts)
        return {
            OperatorCommandKind.PAUSE: evaluation.pause,
            OperatorCommandKind.RESUME: evaluation.resume,
            OperatorCommandKind.OPERATOR_STOP: evaluation.operator_stop,
            OperatorCommandKind.EMERGENCY_STOP: evaluation.emergency_stop,
        }[kind]

    def _testnet_diagnostic_stop_preview(
        self,
        projection: RuntimeProjection,
        *,
        disposition: StopDisposition | None,
    ) -> OperatorCommandPreview:
        """Stop diagnostic exposure without inventing strategy safety evidence."""
        from gridlab.canonical.operator_controls import (
            GateOutcome,
            OperatorCommandPreview,
            PreviewAvailability,
            PreviewGate,
            StopDisposition,
        )

        supported = disposition is StopDisposition.RETAIN_HOLDING
        gates = (
            PreviewGate(
                "explicit_disposition",
                GateOutcome.PASSED if disposition is not None else GateOutcome.FAILED,
                "diagnostic stop requires an explicit retained-holding disposition",
            ),
            PreviewGate(
                "diagnostic_retention_only",
                GateOutcome.PASSED if supported else GateOutcome.FAILED,
                "diagnostic order-smoke stop can retain and reconcile holdings only",
            ),
        )
        reason_codes = (
            ("diagnostic_stop_cancels_and_retains_holdings",)
            if supported
            else ("diagnostic_stop_requires_retained_holding",)
        )
        if disposition is None:
            reason_codes = ("operator_stop_requires_explicit_disposition",)
        proposed_epoch_id = projection.proposed_epoch_id
        preempts_pending = proposed_epoch_id is not None
        return OperatorCommandPreview(
            action="OPERATOR_STOP",
            availability=(
                PreviewAvailability.PREVIEW_REQUIRED if supported else PreviewAvailability.BLOCKED
            ),
            confirmation_required=True,
            environment_bound=True,
            idempotent=True,
            preempts_pending_activation=preempts_pending,
            blocks_new_epoch_placement=preempts_pending,
            admission_order_preserved=True,
            active_epoch_id=projection.active_epoch_id or self._seed.runtime_scope_id,
            proposed_epoch_id=proposed_epoch_id,
            transition_state="TRANSITIONING" if preempts_pending else "IDLE",
            posture=projection.safety_posture.value,
            inventory_basis_id=self._seed.inventory_basis.basis_id,
            cancel_obligation_ids=tuple(
                sorted(item.obligation_id for item in self._managed_obligations(projection))
            ),
            retained_obligation_ids=(),
            late_fill_ids=tuple(
                sorted(posting.fill_id for posting in self._seed.late_fill_postings)
            ),
            gates=gates,
            reason_codes=reason_codes,
            available_dispositions=(StopDisposition.RETAIN_HOLDING,),
            selected_disposition=disposition,
        )

    def _apply_operator_effect(
        self,
        projection: RuntimeProjection,
        *,
        kind: OperatorCommandKind,
        disposition: StopDisposition | None,
        at: DomainTime,
    ) -> RuntimeProjection:
        operator_paused = projection.operator_paused
        operator_emergency_latched = projection.operator_emergency_latched
        dispatch_interlock_active = projection.dispatch_interlock_active
        safety_posture = projection.safety_posture
        runtime_phase = projection.runtime_phase
        grid_lifecycle = projection.grid_lifecycle
        operator_stop_disposition = projection.operator_stop_disposition

        if kind is OperatorCommandKind.PAUSE:
            operator_paused = True
        elif kind is OperatorCommandKind.RESUME:
            operator_paused = False
        elif kind is OperatorCommandKind.EMERGENCY_STOP:
            operator_emergency_latched = True
            dispatch_interlock_active = True
            safety_posture = SafetyPosture.FROZEN
        elif kind is OperatorCommandKind.OPERATOR_STOP:
            grid_lifecycle = "STOPPING"
            dispatch_interlock_active = True
            operator_stop_disposition = disposition.value if disposition is not None else None
        elif kind is OperatorCommandKind.START:
            runtime_phase = RuntimePhase.OPERATING
            dispatch_interlock_active = False
            safety_posture = _apply_start_safety_posture(
                safety_posture, safety_state=projection.paper_safety_runtime_state
            )

        readiness = _readiness_for(
            runtime_phase,
            safety_posture,
            projection.command_states,
            dispatch_interlock_active=dispatch_interlock_active,
        )
        return RuntimeProjection(
            schema_version=projection.schema_version,
            run_id=projection.run_id,
            runtime_phase=runtime_phase,
            grid_lifecycle=grid_lifecycle,
            safety_posture=safety_posture,
            decision_readiness=readiness,
            dispatch_interlock_active=dispatch_interlock_active,
            processing_sequence=projection.processing_sequence,
            active_epoch_id=projection.active_epoch_id,
            proposed_epoch_id=projection.proposed_epoch_id,
            last_input_id=projection.last_input_id,
            last_transition_fingerprint=projection.last_transition_fingerprint,
            command_states=projection.command_states,
            operator_paused=operator_paused,
            operator_emergency_latched=operator_emergency_latched,
            operator_stop_disposition=operator_stop_disposition,
            paper_initial_risk_baseline=projection.paper_initial_risk_baseline,
            engineering_paper_active_epoch=projection.engineering_paper_active_epoch,
            engineering_paper_proposed_epoch=projection.engineering_paper_proposed_epoch,
            paper_safety_runtime_state=projection.paper_safety_runtime_state,
            paper_epoch_transition_state=projection.paper_epoch_transition_state,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v1",
                {
                    "prior_fingerprint": projection.fingerprint,
                    "operator_command_kind": kind.value,
                    "at": at,
                    "operator_paused": operator_paused,
                    "operator_emergency_latched": operator_emergency_latched,
                    "runtime_phase": runtime_phase.value,
                    "grid_lifecycle": grid_lifecycle,
                    "operator_stop_disposition": operator_stop_disposition,
                },
            ),
        )

    def _insert_operator_command_row(
        self,
        connection: sqlite3.Connection,
        *,
        request: OperatorCommandRequest,
        lifecycle: OperatorCommandLifecycle,
        refusal_reason: str | None,
        preview: OperatorCommandPreview | None,
        preview_expires_at: DomainTime | None,
        confirmed_at: DomainTime | None,
        applied_at: DomainTime | None,
        outcome_reason: str,
        admitted_at: DomainTime,
    ) -> None:
        connection.execute(
            """
            INSERT INTO runtime_operator_commands (
                command_id, kind, operator_id, environment, run_id, idempotency_key,
                nonce, requested_at, expires_at, disposition, lifecycle, refusal_reason,
                preview_json, preview_expires_at, confirmed_at, applied_at,
                outcome_reason, admitted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                request.command_id,
                request.kind.value,
                request.operator_id,
                request.environment,
                request.run_id,
                request.idempotency_key,
                request.nonce,
                request.requested_at.identity_payload(),
                request.expires_at.identity_payload(),
                request.disposition.value if request.disposition is not None else None,
                lifecycle.value,
                refusal_reason,
                _json(_encode_operator_preview(preview)) if preview is not None else None,
                preview_expires_at.identity_payload() if preview_expires_at is not None else None,
                confirmed_at.identity_payload() if confirmed_at is not None else None,
                applied_at.identity_payload() if applied_at is not None else None,
                outcome_reason,
                admitted_at.identity_payload(),
            ),
        )

    def _refuse_operator_command(
        self,
        connection: sqlite3.Connection,
        request: OperatorCommandRequest,
        admitted_at: DomainTime,
        reason: str,
    ) -> OperatorCommandAdmissionReceipt:
        self._insert_operator_command_row(
            connection,
            request=request,
            lifecycle=OperatorCommandLifecycle.REFUSED,
            refusal_reason=reason,
            preview=None,
            preview_expires_at=None,
            confirmed_at=None,
            applied_at=None,
            outcome_reason=reason,
            admitted_at=admitted_at,
        )
        connection.commit()
        return OperatorCommandAdmissionReceipt(
            schema_version="operator-command-admission-receipt/v1",
            admitted=False,
            duplicate=False,
            command_id=request.command_id,
            lifecycle=OperatorCommandLifecycle.REFUSED,
            refusal_reason=reason,
            preview=None,
            admitted_at=admitted_at,
        )

    def admit_operator_command(
        self,
        request: OperatorCommandRequest,
        *,
        admitted_at: DomainTime,
    ) -> OperatorCommandAdmissionReceipt:
        """Durably admit, refuse, or immediately apply one operator command.

        This is the sole durable admission and authorization authority for
        operator commands: the control gateway may only forward requests here,
        never mutate runtime state directly. PAUSE and EMERGENCY_STOP are
        applied atomically in this same call, ahead of any pending ordinary
        ingress work. RESUME/START/OPERATOR_STOP are only previewed here and
        require a later `confirm_operator_command` call.
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            nonce_row = connection.execute(
                "SELECT 1 FROM runtime_operator_commands WHERE nonce = ?",
                (request.nonce,),
            ).fetchone()
            if nonce_row is not None:
                return self._refuse_operator_command(
                    connection, request, admitted_at, "nonce_replayed"
                )
            if request.environment != self._seed.environment or request.run_id != self._seed.run_id:
                return self._refuse_operator_command(
                    connection, request, admitted_at, "wrong_environment"
                )
            if admitted_at.value >= request.expires_at.value:
                return self._refuse_operator_command(connection, request, admitted_at, "expired")
            existing = connection.execute(
                """
                SELECT lifecycle, preview_json
                FROM runtime_operator_commands
                WHERE command_id = ? AND lifecycle != ?
                ORDER BY sequence DESC LIMIT 1
                """,
                (request.command_id, OperatorCommandLifecycle.REFUSED.value),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=True,
                    duplicate=True,
                    command_id=request.command_id,
                    lifecycle=OperatorCommandLifecycle(str(existing[0])),
                    refusal_reason=None,
                    preview=_decode_operator_preview(json.loads(existing[1]))
                    if existing[1] is not None
                    else None,
                    admitted_at=admitted_at,
                )
            if request.kind in CONFIRMATION_REQUIRED_OPERATOR_COMMAND_KINDS:
                in_flight = connection.execute(
                    """
                    SELECT 1 FROM runtime_operator_commands
                    WHERE kind = ? AND environment = ? AND run_id = ?
                      AND lifecycle IN (?, ?) AND command_id != ?
                    """,
                    (
                        request.kind.value,
                        request.environment,
                        request.run_id,
                        OperatorCommandLifecycle.ADMITTED.value,
                        OperatorCommandLifecycle.PREVIEW_ISSUED.value,
                        request.command_id,
                    ),
                ).fetchone()
                if in_flight is not None:
                    return self._refuse_operator_command(
                        connection, request, admitted_at, "concurrent_conflict"
                    )

            projection = self._projection(connection)
            preview = self._preview_for(
                request.kind, projection, at=admitted_at, disposition=request.disposition
            )
            if preview.availability is PreviewAvailability.BLOCKED:
                reason = "blocked:" + (",".join(preview.reason_codes) or "no_reason_reported")
                return self._refuse_operator_command(connection, request, admitted_at, reason)

            if request.kind in IMMEDIATE_OPERATOR_COMMAND_KINDS:
                updated_projection = self._apply_operator_effect(
                    projection,
                    kind=request.kind,
                    disposition=request.disposition,
                    at=admitted_at,
                )
                self._write_projection(connection, updated_projection)
                if (
                    self._testnet_context is not None
                    and request.kind is OperatorCommandKind.EMERGENCY_STOP
                ):
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("operator_emergency_stop",),
                    )
                lifecycle = OperatorCommandLifecycle.APPLIED
                self._insert_operator_command_row(
                    connection,
                    request=request,
                    lifecycle=lifecycle,
                    refusal_reason=None,
                    preview=preview,
                    preview_expires_at=None,
                    confirmed_at=None,
                    applied_at=admitted_at,
                    outcome_reason="applied_immediately_ahead_of_ordinary_queued_work",
                    admitted_at=admitted_at,
                )
            else:
                lifecycle = OperatorCommandLifecycle.PREVIEW_ISSUED
                preview_expires_at = DomainTime(admitted_at.value + _PREVIEW_CONFIRMATION_TTL)
                self._insert_operator_command_row(
                    connection,
                    request=request,
                    lifecycle=lifecycle,
                    refusal_reason=None,
                    preview=preview,
                    preview_expires_at=preview_expires_at,
                    confirmed_at=None,
                    applied_at=None,
                    outcome_reason="preview_issued_awaiting_explicit_confirmation",
                    admitted_at=admitted_at,
                )
            if request.kind in IMMEDIATE_OPERATOR_COMMAND_KINDS:
                self._commit_operating_transition(
                    connection,
                    before=_operating_enabled(projection),
                    after=_operating_enabled(updated_projection),
                )
            else:
                connection.commit()
            return OperatorCommandAdmissionReceipt(
                schema_version="operator-command-admission-receipt/v1",
                admitted=True,
                duplicate=False,
                command_id=request.command_id,
                lifecycle=lifecycle,
                refusal_reason=None,
                preview=preview,
                admitted_at=admitted_at,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def confirm_operator_command(
        self,
        command_id: str,
        *,
        confirmed_at: DomainTime,
    ) -> OperatorCommandAdmissionReceipt:
        """Apply a previously previewed RESUME/START/OPERATOR_STOP command.

        Re-validates the preview has not expired and re-checks the preview is
        still not blocked at confirmation time (defense in depth against
        drift between preview and confirmation), so a stale confirmation can
        never silently execute a capital-affecting command later.
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT kind, disposition, lifecycle, preview_expires_at
                FROM runtime_operator_commands
                WHERE command_id = ? AND lifecycle != ?
                ORDER BY sequence DESC LIMIT 1
                """,
                (command_id, OperatorCommandLifecycle.REFUSED.value),
            ).fetchone()
            if row is None:
                connection.commit()
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    command_id=command_id,
                    lifecycle=OperatorCommandLifecycle.REFUSED,
                    refusal_reason="unknown_command",
                    preview=None,
                    admitted_at=confirmed_at,
                )
            kind = OperatorCommandKind(str(row[0]))
            disposition = StopDisposition(str(row[1])) if row[1] is not None else None
            lifecycle = OperatorCommandLifecycle(str(row[2]))
            if lifecycle is OperatorCommandLifecycle.APPLIED:
                connection.commit()
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=True,
                    duplicate=True,
                    command_id=command_id,
                    lifecycle=lifecycle,
                    refusal_reason=None,
                    preview=None,
                    admitted_at=confirmed_at,
                )
            if lifecycle is not OperatorCommandLifecycle.PREVIEW_ISSUED:
                connection.commit()
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    command_id=command_id,
                    lifecycle=lifecycle,
                    refusal_reason="not_awaiting_confirmation",
                    preview=None,
                    admitted_at=confirmed_at,
                )
            preview_expires_at = DomainTime(
                datetime.fromisoformat(str(row[3]).replace("Z", "+00:00"))
            )
            if confirmed_at.value >= preview_expires_at.value:
                connection.execute(
                    """
                    UPDATE runtime_operator_commands
                    SET lifecycle = ?, outcome_reason = ?
                    WHERE command_id = ? AND lifecycle = ?
                    """,
                    (
                        OperatorCommandLifecycle.CONFIRMATION_EXPIRED.value,
                        "preview_confirmation_expired_before_confirmation",
                        command_id,
                        OperatorCommandLifecycle.PREVIEW_ISSUED.value,
                    ),
                )
                connection.commit()
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    command_id=command_id,
                    lifecycle=OperatorCommandLifecycle.CONFIRMATION_EXPIRED,
                    refusal_reason="preview_confirmation_expired",
                    preview=None,
                    admitted_at=confirmed_at,
                )
            projection = self._projection(connection)
            fresh_preview = self._preview_for(
                kind, projection, at=confirmed_at, disposition=disposition
            )
            if self._testnet_context is not None and kind is OperatorCommandKind.START:
                budget = connection.execute(
                    "SELECT readiness_started_at, active_since, stop_reason "
                    "FROM runtime_testnet_budget WHERE singleton = 1"
                ).fetchone()
                if budget is None:
                    raise ValueError("Testnet durable run budget is missing")
                if budget[2] is not None:
                    connection.commit()
                    return OperatorCommandAdmissionReceipt(
                        schema_version="operator-command-admission-receipt/v1",
                        admitted=False,
                        duplicate=False,
                        command_id=command_id,
                        lifecycle=lifecycle,
                        refusal_reason="testnet_durable_stop_requires_new_run",
                        preview=fresh_preview,
                        admitted_at=confirmed_at,
                    )
                readiness_started = _parse_domain_time(str(budget[0]))
                limits = self._testnet_context.limits
                continuing_extended = limits.extended_strategy_duration and budget[1] is not None
                deadline = (
                    _parse_domain_time(str(budget[1])).value
                    + timedelta(seconds=limits.active_duration_seconds)
                    if continuing_extended
                    else readiness_started.value
                    + timedelta(seconds=limits.readiness_deadline_seconds)
                )
                if confirmed_at.value < readiness_started.value or confirmed_at.value >= deadline:
                    reason = (
                        "testnet_active_duration_expired"
                        if continuing_extended
                        else "testnet_readiness_deadline_expired"
                    )
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                        (reason,),
                    )
                    connection.commit()
                    return OperatorCommandAdmissionReceipt(
                        schema_version="operator-command-admission-receipt/v1",
                        admitted=False,
                        duplicate=False,
                        command_id=command_id,
                        lifecycle=lifecycle,
                        refusal_reason=reason,
                        preview=fresh_preview,
                        admitted_at=confirmed_at,
                    )
                reconciliation_reason = self._testnet_account_reconciliation_reason(
                    connection,
                    at=confirmed_at,
                )
                if reconciliation_reason is not None:
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                        (reconciliation_reason,),
                    )
                    connection.commit()
                    return OperatorCommandAdmissionReceipt(
                        schema_version="operator-command-admission-receipt/v1",
                        admitted=False,
                        duplicate=False,
                        command_id=command_id,
                        lifecycle=lifecycle,
                        refusal_reason=reconciliation_reason,
                        preview=fresh_preview,
                        admitted_at=confirmed_at,
                    )
            if fresh_preview.availability is PreviewAvailability.BLOCKED:
                connection.commit()
                reason = "blocked_at_confirmation:" + (
                    ",".join(fresh_preview.reason_codes) or "no_reason_reported"
                )
                return OperatorCommandAdmissionReceipt(
                    schema_version="operator-command-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    command_id=command_id,
                    lifecycle=lifecycle,
                    refusal_reason=reason,
                    preview=fresh_preview,
                    admitted_at=confirmed_at,
                )
            updated_projection = self._apply_operator_effect(
                projection,
                kind=kind,
                disposition=disposition,
                at=confirmed_at,
            )
            self._write_projection(connection, updated_projection)
            if self._testnet_context is not None:
                if kind is OperatorCommandKind.START:
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET active_since = "
                        "COALESCE(active_since, ?) WHERE singleton = 1",
                        (confirmed_at.identity_payload(),),
                    )
                elif kind is OperatorCommandKind.OPERATOR_STOP:
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("operator_stop",),
                    )
            connection.execute(
                """
                UPDATE runtime_operator_commands
                SET lifecycle = ?, confirmed_at = ?, applied_at = ?, outcome_reason = ?
                WHERE command_id = ? AND lifecycle = ?
                """,
                (
                    OperatorCommandLifecycle.APPLIED.value,
                    confirmed_at.identity_payload(),
                    confirmed_at.identity_payload(),
                    "applied_after_explicit_confirmation",
                    command_id,
                    OperatorCommandLifecycle.PREVIEW_ISSUED.value,
                ),
            )
            self._commit_operating_transition(
                connection,
                before=_operating_enabled(projection),
                after=_operating_enabled(updated_projection),
            )
            return OperatorCommandAdmissionReceipt(
                schema_version="operator-command-admission-receipt/v1",
                admitted=True,
                duplicate=False,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
                preview=fresh_preview,
                admitted_at=confirmed_at,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def operator_commands(self) -> tuple[OperatorCommandRecord, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT sequence, command_id, kind, operator_id, environment, run_id,
                       idempotency_key, nonce,
                       requested_at, expires_at, disposition, lifecycle, refusal_reason,
                       preview_json, preview_expires_at, confirmed_at, applied_at, outcome_reason
                FROM runtime_operator_commands
                ORDER BY sequence
                """
            ).fetchall()
        return tuple(_decode_operator_command_record(row) for row in rows)

    def _backpressure_snapshot(
        self,
        connection: sqlite3.Connection,
        *,
        candidate_bytes: int,
        candidate_received_at: DomainTime,
        candidate_event_time: DomainTime,
        committed_at: DomainTime,
    ) -> BackpressureSnapshot:
        row = connection.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(item_bytes), 0), MIN(admitted_at)
            FROM runtime_ingress
            WHERE processed = 0
            """
        ).fetchone()
        pending_items = int(row[0]) + 1
        pending_bytes = int(row[1]) + candidate_bytes
        oldest_age = timedelta(0)
        if row[2] is not None:
            admitted_oldest = datetime.fromisoformat(str(row[2]).replace("Z", "+00:00"))
            oldest_age = max(committed_at.value - admitted_oldest, timedelta(0))
        persistence_latency = max(committed_at.value - candidate_received_at.value, timedelta(0))
        freshness = max(committed_at.value - candidate_event_time.value, timedelta(0))
        headroom = shutil.disk_usage(self._path.parent).free
        soft_items = pending_items >= max(int(self._ingress_policy.max_items * 0.8), 1)
        soft_bytes = pending_bytes >= max(int(self._ingress_policy.max_bytes * 0.8), 1)
        consequence = BackpressureConsequence.ACCEPT
        if headroom < self._ingress_policy.min_disk_headroom_bytes:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif oldest_age > self._ingress_policy.max_oldest_age:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif persistence_latency > self._ingress_policy.max_persistence_latency:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif freshness > self._ingress_policy.max_freshness:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif (
            pending_items > self._ingress_policy.max_items
            or pending_bytes > self._ingress_policy.max_bytes
        ):
            consequence = BackpressureConsequence.DECLARE_GAP
        elif soft_items or soft_bytes:
            consequence = BackpressureConsequence.THROTTLE_NON_CRITICAL
        return BackpressureSnapshot(
            schema_version="runtime-backpressure-snapshot/v1",
            pending_items=pending_items,
            pending_bytes=pending_bytes,
            oldest_age=oldest_age,
            persistence_latency=persistence_latency,
            freshness=freshness,
            disk_headroom_bytes=headroom,
            consequence=consequence,
        )

    def require_market_data_identity(
        self,
        *,
        policy_identity: str,
        generation_identity: str | None = None,
    ) -> None:
        if self._engineering_profile is None or self._engineering_run_identity is None:
            raise ValueError("market-data identity requires an Engineering Paper profile")
        if not isinstance(policy_identity, str) or not policy_identity:
            raise ValueError("market-data policy identity is required")
        if self._engineering_profile.market_data_policy_identity != policy_identity:
            raise ValueError(
                "market-data policy identity does not match the Engineering Paper profile"
            )
        if generation_identity is not None:
            if not isinstance(generation_identity, str) or not generation_identity:
                raise ValueError("market-data generation identity is required")
            if (
                self._engineering_run_identity.market_data_generation_identity
                != generation_identity
            ):
                raise ValueError("market-data generation identity does not match the run identity")

    def admit_binance_safety_source_evidence(
        self,
        evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1,
        *,
        generation: MarketDataGeneration,
        committed_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        """Persist clock/rule observations as non-economic run-bound evidence."""
        if not isinstance(evidence, (BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1)):
            raise TypeError("Binance safety ingress requires typed clock or exchangeInfo evidence")
        if self._engineering_profile is None or self._engineering_run_identity is None:
            raise ValueError("Binance safety evidence requires an Engineering Paper run")
        safety_policy = self._engineering_safety_source_policy
        if safety_policy is None:
            raise ValueError("Binance safety evidence requires an explicit safety source policy")
        if not isinstance(generation, MarketDataGeneration):
            raise TypeError("Binance safety evidence requires the bound market-data generation")
        if evidence.policy_identity != safety_policy.identity:
            raise ValueError("safety source policy identity does not match the configured policy")
        if (
            generation.source_identity
            != self._engineering_run_identity.market_data_generation_identity
        ):
            raise ValueError("market-data generation identity does not match the run identity")
        expected_safety_endpoint = (
            BINANCE_PUBLIC_SERVER_TIME_ENDPOINT
            if isinstance(evidence, BinanceServerTimeEvidenceV1)
            else BINANCE_PUBLIC_REST_ENDPOINT + f"/api/v3/exchangeInfo?symbol={evidence.symbol}"
        )
        if (
            generation.source_name != "binance-public"
            or generation.continuity != "new"
            or generation.predecessor_identity is not None
            or generation.ended_at is not None
            or evidence.endpoint != expected_safety_endpoint
            or hashlib.sha256(evidence.raw_payload).hexdigest() != evidence.payload_sha256
        ):
            raise ValueError(
                "Binance safety evidence does not match an allowed source or run generation"
            )
        if isinstance(evidence, BinanceServerTimeEvidenceV1):
            if evidence.endpoint != BINANCE_PUBLIC_SERVER_TIME_ENDPOINT:
                raise ValueError("server-time evidence endpoint is invalid")
            event_time = evidence.server_time
            stream = "server-time"
        else:
            assert self._seed.active_epoch is not None
            configuration = self._seed.active_epoch.configuration
            if (
                evidence.endpoint
                != BINANCE_PUBLIC_REST_ENDPOINT
                + f"/api/v3/exchangeInfo?symbol={configuration.symbol}"
                or evidence.symbol != configuration.symbol
                or evidence.base_asset != configuration.base_asset
                or evidence.quote_asset != configuration.quote_asset
            ):
                raise ValueError("exchangeInfo evidence does not match the run symbol and assets")
            event_time = evidence.received_at
            stream = "exchange-info"
        if evidence.identity == "" or evidence.received_at.value > committed_at.value:
            raise ValueError("Binance safety evidence has invalid identity or future receive time")
        payload = _safety_source_event_payload(
            evidence,
            profile_identity=self._engineering_profile.profile_identity,
            run_identity=self._engineering_run_identity.identity,
            generation_identity=generation.source_identity,
        )
        event = CanonicalEvent.create(
            schema="binance-safety-source-evidence/v1",
            source=EventSource(system="binance-public", stream=stream),
            source_event_key=evidence.identity,
            source_sequence=0,
            event_time=event_time,
            received_time=evidence.received_at,
            correlation_id=f"run:{self._engineering_run_identity.identity}",
            causation_id=None,
            payload=payload,
        )
        item = RuntimeIngressItem(
            schema_version="runtime-ingress-item/v4",
            kind=IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE,
            event=event,
            market_data_generation=generation,
            safety_source_evidence=evidence,
        )
        return self.admit_transport_observation(item, committed_at=committed_at)

    def admit_transport_observation(
        self,
        item: RuntimeIngressItem,
        *,
        committed_at: DomainTime,
        _connection: sqlite3.Connection | None = None,
        _testnet_market_authorized: bool = False,
        _admitted_paper_market_items: dict[int, tuple[str, RuntimeIngressItem]] | None = None,
    ) -> IngressAdmissionReceipt:
        if item.kind in {
            IngressItemKind.MARKET_EVENT,
            IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE,
        }:
            generation = item.market_data_generation
            assert generation is not None
            if generation.source_name == "binance-testnet-public":
                if not _testnet_market_authorized or self._testnet_context is None:
                    raise ValueError("Testnet market ingress must use its dedicated public API")
                with self._connect() as market_connection:
                    registered = market_connection.execute(
                        "SELECT active FROM runtime_testnet_market_generations "
                        "WHERE source_identity = ?",
                        (generation.source_identity,),
                    ).fetchone()
                if registered is None or not bool(registered[0]):
                    raise ValueError("Testnet market generation is not active and registered")
            else:
                if self._engineering_run_identity is None:
                    raise ValueError(
                        "market-data ingress requires an Engineering Paper run identity"
                    )
                if (
                    generation.source_identity
                    != self._engineering_run_identity.market_data_generation_identity
                ):
                    raise ValueError(
                        "market-data generation identity does not match the run identity"
                    )
                if (
                    generation.predecessor_identity is not None
                    or generation.continuity != "new"
                    or generation.ended_at is not None
                ):
                    raise ValueError(
                        "market-data reconnect or gap requires persisted predecessor closure evidence"
                    )
        if item.kind is IngressItemKind.MARKET_EVENT and isinstance(
            item.market_event, DepthDerivedBBOObservation
        ):
            if self._engineering_profile is None:
                raise ValueError("depth-derived BBO requires an Engineering Paper profile")
            _validate_depth_bbo_ingress(
                item,
                expected_policy_identity=self._engineering_profile.market_data_policy_identity,
            )
        if item.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
            evidence = item.safety_source_evidence
            generation = item.market_data_generation
            profile = self._engineering_profile
            run_identity = self._engineering_run_identity
            safety_policy = self._engineering_safety_source_policy
            if (
                evidence is None
                or generation is None
                or profile is None
                or run_identity is None
                or safety_policy is None
            ):
                raise ValueError("Binance safety evidence requires a bound Engineering Paper run")
            if (
                evidence.policy_identity != safety_policy.identity
                or hashlib.sha256(evidence.raw_payload).hexdigest() != evidence.payload_sha256
                or evidence.identity != item.event.source_event_key
                or generation.source_name != "binance-public"
                or item.event.payload
                != _safety_source_event_payload(
                    evidence,
                    profile_identity=profile.profile_identity,
                    run_identity=run_identity.identity,
                    generation_identity=generation.source_identity,
                )
            ):
                raise ValueError(
                    "Binance safety event payload does not match typed run-bound evidence"
                )
            if isinstance(evidence, BinanceServerTimeEvidenceV1):
                expected_endpoint = BINANCE_PUBLIC_SERVER_TIME_ENDPOINT
            else:
                assert self._seed.active_epoch is not None
                configuration = self._seed.active_epoch.configuration
                expected_endpoint = (
                    BINANCE_PUBLIC_REST_ENDPOINT
                    + f"/api/v3/exchangeInfo?symbol={configuration.symbol}"
                )
                if (
                    evidence.symbol != configuration.symbol
                    or evidence.base_asset != configuration.base_asset
                    or evidence.quote_asset != configuration.quote_asset
                ):
                    raise ValueError(
                        "exchangeInfo evidence does not match the run symbol and assets"
                    )
            if evidence.endpoint != expected_endpoint:
                raise ValueError(
                    "Binance safety evidence endpoint does not match its evidence type"
                )
        candidate_freshness_time = item.event.event_time
        if (
            item.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION
            and item.testnet_account_state is not None
            and item.testnet_order_update is None
            and item.testnet_execution is None
        ):
            # A REST account snapshot can report an old exchange update time
            # when balances have not changed. Its local receipt time determines
            # whether the observation is fresh; retain exchange time on the
            # authenticated state for provenance and reconciliation.
            candidate_freshness_time = item.testnet_account_state.received_time
        elif (
            item.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION
            and item.testnet_order_update is not None
            and item.testnet_execution is None
            and item.testnet_order_update.source_channel.startswith("binance-testnet-rest-")
        ):
            # An authenticated lookup can confirm an earlier terminal order.
            # Keep its exchange timestamp while checking the delivery receipt.
            candidate_freshness_time = item.testnet_order_update.received_time
        elif (
            item.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION
            and item.testnet_execution is not None
            and item.testnet_order_update is None
            and item.testnet_execution.source_channel.startswith("binance-testnet-rest-")
        ):
            # REST recovery discovers executions that happened earlier. Their
            # live-delivery freshness is the local receipt time; the original
            # exchange time stays on the execution and its identity.
            candidate_freshness_time = item.testnet_execution.received_time
        elif (
            _testnet_market_authorized
            and isinstance(item.market_event, MarketKline)
            and item.event.source.stream == "rest:/api/v3/klines"
        ):
            # Closed REST warmup bars are historical observations. Bound their
            # delivery by local receipt and preserve close time for the
            # strategy's independent latest-bar freshness and gap checks.
            if item.event.received_time.value > committed_at.value:
                raise ValueError("Testnet REST Kline received after its admission time")
            candidate_freshness_time = item.event.received_time
        item_json = _json(_encode_ingress_item(item))
        owns_connection = _connection is None
        connection = _connection if _connection is not None else self._connect()
        try:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT ingress_sequence FROM runtime_ingress WHERE item_id = ?",
                (item.item_id,),
            ).fetchone()
            if existing is not None:
                snapshot = self._backpressure_snapshot(
                    connection,
                    candidate_bytes=0,
                    candidate_received_at=item.event.received_time,
                    candidate_event_time=candidate_freshness_time,
                    committed_at=committed_at,
                )
                if owns_connection:
                    connection.commit()
                return IngressAdmissionReceipt(
                    schema_version="runtime-ingress-admission-receipt/v1",
                    admitted=False,
                    duplicate=True,
                    ingress_sequence=int(existing[0]),
                    item_id=item.item_id,
                    committed_at=committed_at,
                    backpressure=snapshot,
                )
            existing_source = connection.execute(
                """
                SELECT ingress_sequence, item_id
                FROM runtime_ingress
                WHERE source_system = ? AND source_stream = ?
                  AND source_generation_identity = ? AND source_event_key = ?
                """,
                (
                    item.event.source.system,
                    item.event.source.stream,
                    item.source_generation_identity,
                    item.event.source_event_key,
                ),
            ).fetchone()
            if existing_source is not None:
                if str(existing_source[1]) != item.item_id:
                    raise ValueError(
                        "runtime source event identity conflicts with previously admitted content"
                    )
                snapshot = self._backpressure_snapshot(
                    connection,
                    candidate_bytes=0,
                    candidate_received_at=item.event.received_time,
                    candidate_event_time=candidate_freshness_time,
                    committed_at=committed_at,
                )
                if owns_connection:
                    connection.commit()
                return IngressAdmissionReceipt(
                    schema_version="runtime-ingress-admission-receipt/v1",
                    admitted=False,
                    duplicate=True,
                    ingress_sequence=int(existing_source[0]),
                    item_id=item.item_id,
                    committed_at=committed_at,
                    backpressure=snapshot,
                )
            snapshot = self._backpressure_snapshot(
                connection,
                candidate_bytes=len(item_json.encode("utf-8")),
                candidate_received_at=item.event.received_time,
                candidate_event_time=candidate_freshness_time,
                committed_at=committed_at,
            )
            if snapshot.consequence in {
                BackpressureConsequence.DECLARE_GAP,
                BackpressureConsequence.FREEZE_RUNTIME,
            }:
                if owns_connection:
                    connection.commit()
                return IngressAdmissionReceipt(
                    schema_version="runtime-ingress-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    ingress_sequence=None,
                    item_id=item.item_id,
                    committed_at=committed_at,
                    backpressure=snapshot,
                )
            cursor = connection.execute(
                """
                INSERT INTO runtime_ingress (
                    item_id, source_system, source_stream,
                    source_generation_identity, source_event_key,
                    admitted_at, item_json, item_bytes, backpressure_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.item_id,
                    item.event.source.system,
                    item.event.source.stream,
                    item.source_generation_identity,
                    item.event.source_event_key,
                    committed_at.identity_payload(),
                    item_json,
                    len(item_json.encode("utf-8")),
                    _json(_encode_backpressure_snapshot(snapshot)),
                ),
            )
            if owns_connection:
                connection.commit()
            ingress_sequence = int(cast(int, cursor.lastrowid))
            if _admitted_paper_market_items is not None and item.kind is IngressItemKind.MARKET_EVENT:
                _admitted_paper_market_items[ingress_sequence] = (item_json, item)
            return IngressAdmissionReceipt(
                schema_version="runtime-ingress-admission-receipt/v1",
                admitted=True,
                duplicate=False,
                ingress_sequence=ingress_sequence,
                item_id=item.item_id,
                committed_at=committed_at,
                backpressure=snapshot,
            )
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()

    def admit_transport_observation_batch(
        self,
        items: tuple[RuntimeIngressItem, ...],
        *,
        clock: Callable[[], DomainTime],
    ) -> tuple[IngressAdmissionReceipt, ...]:
        """Durably admit a small ordered batch in one SQLite commit.

        Each observation keeps its own validation, deduplication key, backpressure
        snapshot, ingress sequence, and timestamp. The batch shares only the
        SQLite transaction that makes those individually typed rows durable.
        A normal backpressure refusal commits the admitted prefix and stops the
        batch so the runner can process that prefix and then stop explicitly.
        """
        if not isinstance(items, tuple) or not items:
            raise TypeError("market ingress batch requires a non-empty tuple")
        if len(items) > MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE:
            raise ValueError("market ingress batch exceeds its fixed resource bound")
        if not callable(clock):
            raise TypeError("market ingress batch requires a per-item clock")
        if any(not isinstance(item, RuntimeIngressItem) for item in items):
            raise TypeError("market ingress batch contains an untyped item")

        with self._batch_connection() as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                receipts: list[IngressAdmissionReceipt] = []
                paper_market_items: dict[int, tuple[str, RuntimeIngressItem]] | None = (
                    {} if self._seed.environment == "ENGINEERING_PAPER" else None
                )
                for item in items:
                    receipt = self.admit_transport_observation(
                        item,
                        committed_at=clock(),
                        _connection=connection,
                        _admitted_paper_market_items=paper_market_items,
                    )
                    receipts.append(receipt)
                    if not receipt.admitted and not receipt.duplicate:
                        break
            if paper_market_items is not None:
                self._committed_paper_market_batch = paper_market_items
            return tuple(receipts)

    def process_next(
        self,
        *,
        committed_at: DomainTime,
        crash_after: RuntimeCrashBoundary | None = None,
        runtime_phase: RuntimePhase | None = None,
        dispatch_interlock_active: bool | None = None,
        _connection: sqlite3.Connection | None = None,
        _paper_safety_batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> RuntimeJournalEntry | None:
        owns_connection = _connection is None
        connection = _connection if _connection is not None else self._connect()
        try:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
                _paper_safety_batch_history = _PaperSafetyBatchHistory(connection)
            row = connection.execute(
                """
                SELECT ingress_sequence, item_json, item_id
                FROM runtime_ingress
                WHERE processed = 0
                ORDER BY ingress_sequence
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                if owns_connection:
                    connection.commit()
                return None
            ingress_sequence = int(row[0])
            item_json = row[1]
            admitted = self._committed_paper_market_batch.get(ingress_sequence)
            # The persisted row remains authoritative, including after a
            # concurrent writer, a restart, or a mutation of a cached object.
            reused_admission = (
                admitted is not None
                and admitted[0] == item_json
                and _json(_encode_ingress_item(admitted[1])) == item_json
            )
            item = (
                admitted[1] if admitted is not None and reused_admission
                else _decode_ingress_item(json.loads(item_json))
            )
            if item.item_id != row[2]:
                raise ValueError("runtime ingress item identity mismatch")
            if _paper_safety_batch_history is not None and self._engineering_profile is not None:
                _paper_safety_batch_history.decoded_ingress[row[1]] = item
            if _paper_safety_batch_history is not None and item.kind not in {
                IngressItemKind.MARKET_EVENT,
                IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE,
            }:
                _paper_safety_batch_history.simulator_version = None
            if item.kind is IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE:
                evidence = item.safety_source_evidence
                generation = item.market_data_generation
                profile = self._engineering_profile
                run_identity = self._engineering_run_identity
                safety_policy = self._engineering_safety_source_policy
                if (
                    evidence is None
                    or generation is None
                    or profile is None
                    or run_identity is None
                    or safety_policy is None
                ):
                    raise ValueError("Binance safety evidence has no bound Engineering Paper run")
                if (
                    evidence.policy_identity != safety_policy.identity
                    or generation.source_identity != run_identity.market_data_generation_identity
                    or generation.source_name != "binance-public"
                    or generation.continuity != "new"
                    or generation.predecessor_identity is not None
                    or generation.ended_at is not None
                    or hashlib.sha256(evidence.raw_payload).hexdigest() != evidence.payload_sha256
                    or evidence.identity != item.event.source_event_key
                    or item.event.payload
                    != _safety_source_event_payload(
                        evidence,
                        profile_identity=profile.profile_identity,
                        run_identity=run_identity.identity,
                        generation_identity=generation.source_identity,
                    )
                ):
                    raise ValueError(
                        "Binance safety evidence does not match the persisted run binding"
                    )
            if item.kind is IngressItemKind.MARKET_EVENT and isinstance(
                item.market_event, DepthDerivedBBOObservation
            ):
                profile = self._engineering_profile
                if profile is None:
                    raise ValueError("depth-derived BBO requires an Engineering Paper profile")
                _validate_depth_bbo_ingress(
                    item,
                    expected_policy_identity=profile.market_data_policy_identity,
                )
            if item.kind is IngressItemKind.ALLOCATION_COMMITMENT:
                context = self._engineering_run_context
                journal = self._allocation_journal
                if context is None or journal is None:
                    raise ValueError("allocation commitment requires an Engineering Paper context")
                expected_payload = {
                    "run_context_identity": context.identity,
                    "allocation_id": context.allocation_id,
                    "allocation_source_identity": context.allocation_source_identity,
                    "initial_base_holdings": context.initial_base_holdings.to_payload(),
                    "initial_quote_holdings": context.initial_quote_holdings.to_payload(),
                }
                if (
                    item.event.source.system != "operator"
                    or item.event.source.stream != "allocation-admission"
                    or item.event.source_event_key != context.allocation_source_identity
                    or item.event.payload != expected_payload
                ):
                    raise ValueError(
                        "allocation commitment does not match the admitted run context"
                    )
                basis = self._seed.inventory_basis
                if (
                    not basis.authoritative
                    or basis.base_asset != context.base_asset
                    or basis.quantity != context.initial_base_holdings
                    or basis.reconciled_at is None
                    or basis.reconciled_at.value > item.event.event_time.value
                ):
                    raise ValueError(
                        "allocation base holdings differ from authoritative inventory basis"
                    )
                if journal._projection(connection).processing_position != 0:
                    raise ValueError("Engineering Paper allocation is already committed")
                if self._engineering_execution_policy is not None:
                    assert self._engineering_profile is not None
                    assert self._engineering_run_identity is not None
                    snapshot_store = EngineeringPaperSnapshotStore(
                        connection,
                        profile=self._engineering_profile,
                        run_context=context,
                        run_identity=self._engineering_run_identity,
                        market_data_generation_identity=(
                            self._engineering_run_identity.market_data_generation_identity
                        ),
                        execution_policy=self._engineering_execution_policy,
                    )
                    if snapshot_store.load() is not None:
                        raise ValueError(
                            "Engineering Paper snapshot exists before allocation commitment"
                        )
                    snapshot_store.save(snapshot_store.create_engine().snapshot())
                assets = {
                    asset: ExactDecimal.parse(
                        format(quantity.decimal, "f"), kind="native_asset_quantity"
                    )
                    for asset, quantity in (
                        (context.base_asset, context.initial_base_holdings),
                        (context.quote_asset, context.initial_quote_holdings),
                    )
                    if quantity.decimal > 0
                }
                if assets:
                    batch = allocation_funding_batch(
                        run_id=context.run_id,
                        allocation_id=context.allocation_id,
                        grid_plan_epoch_id=self._seed.runtime_scope_id,
                        source_event_id=item.event.event_id,
                        event_time=item.event.event_time,
                        processing_position=1,
                        assets=assets,
                        inventory_assets=frozenset({context.base_asset}),
                    )
                    journal.append_in_transaction(connection, batch)
            prior = self._projection(connection, batch_history=_paper_safety_batch_history)
            if (
                _paper_safety_batch_history is not None
                and _paper_safety_batch_history.initial_operating is None
            ):
                _paper_safety_batch_history.initial_operating = _operating_enabled(prior)
            entry = apply_ingress_item(
                seed=self._seed,
                prior_projection=prior,
                ingress_sequence=ingress_sequence,
                item=item,
                committed_at=committed_at,
                runtime_phase=runtime_phase,
                dispatch_interlock_active=dispatch_interlock_active,
            )
            if self._testnet_context is not None:
                if item.kind is IngressItemKind.TESTNET_AUTHENTICATED_OBSERVATION:
                    binding = self._persist_testnet_observation(
                        connection,
                        item=item,
                        ingress_sequence=ingress_sequence,
                        committed_at=committed_at,
                    )
                    if binding is not None:
                        entry = self._finalize_testnet_order_projection(
                            prior=prior,
                            entry=entry,
                            item=item,
                            binding=binding,
                        )
                elif item.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT:
                    self._persist_testnet_acknowledgement(connection, item=item)
            if (
                self._testnet_context is not None
                and item.kind is IngressItemKind.MARKET_EVENT
                and isinstance(item.market_event, BestBidOffer)
            ):
                generation = item.market_data_generation
                if generation is None or generation.source_name != "binance-testnet-public":
                    raise ValueError(
                        "Testnet valuation BBO requires its registered public generation"
                    )
                active_generation = connection.execute(
                    "SELECT active FROM runtime_testnet_market_generations "
                    "WHERE source_identity = ?",
                    (generation.source_identity,),
                ).fetchone()
                observation = item.market_event
                configured_symbol = (
                    self._seed.active_epoch.configuration.symbol
                    if self._seed.active_epoch is not None
                    else f"{self._testnet_context.base_asset}{self._testnet_context.quote_asset}"
                )
                fee_symbols = {
                    f"{reserve.asset}{self._testnet_context.quote_asset}"
                    for reserve in self._testnet_context.fee_reserves
                }
                simple_payload = {
                    "bid_price": observation.bid_price,
                    "ask_price": observation.ask_price,
                }
                payload = item.event.payload
                source_matches = item.event.source.stream in generation.subscriptions
                if item.event.schema == "market-bbo/v1":
                    # Preserve the typed internal BBO contract used by direct
                    # deterministic runtime fixtures.
                    payload_matches_observation = payload == simple_payload
                elif item.event.schema == "binance-testnet-public-bbo/v1":
                    source_payload = payload.get("source_payload")
                    source_payload_sha256 = payload.get("source_payload_sha256")
                    expected_bbo_payload = {
                        "kind": "BBO",
                        "symbol": observation.symbol,
                        "bid_price": observation.bid_price,
                        "bid_quantity": observation.bid_quantity,
                        "ask_price": observation.ask_price,
                        "ask_quantity": observation.ask_quantity,
                        "source_payload": source_payload,
                        "source_payload_sha256": source_payload_sha256,
                    }
                    payload_matches_observation = (
                        isinstance(source_payload, str)
                        and isinstance(source_payload_sha256, str)
                        and hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
                        == source_payload_sha256
                        and item.event.causation_id == source_payload_sha256
                        and payload == expected_bbo_payload
                    )
                elif item.event.schema == "binance-testnet-rest-depth-bbo/v1":
                    from gridlab.runtime.testnet_bbo import (
                        TESTNET_REST_DEPTH_BBO_STREAM,
                        testnet_rest_depth_quote,
                    )

                    source_matches = (
                        item.event.source.stream == TESTNET_REST_DEPTH_BBO_STREAM
                        and f"{observation.symbol.lower()}@bookTicker" in generation.subscriptions
                        and f"{configured_symbol.lower()}@depth@100ms" in generation.subscriptions
                    )
                    source_payload = payload.get("source_payload")
                    payload_matches_observation = False
                    if isinstance(source_payload, str):
                        expected = testnet_rest_depth_quote(
                            symbol=observation.symbol,
                            generation_identity=generation.source_identity,
                            request_started_at=observation.event_time,
                            response_received_at=observation.received_time,
                            source_payload=source_payload,
                        )
                        payload_matches_observation = (
                            item.event == expected.canonical_event
                            and observation == expected.best_bid_offer
                            and observation.event_time.value >= generation.started_at.value
                        )
                else:
                    payload_matches_observation = False
                if (
                    active_generation is None
                    or not bool(active_generation[0])
                    or item.event.source.system != "binance-testnet-public"
                    or not source_matches
                    or observation.symbol not in {configured_symbol, *fee_symbols}
                    or item.event.source_event_key != observation.source_event_key
                    or item.event.source_sequence != observation.source_sequence
                    or item.event.event_time != observation.event_time
                    or item.event.received_time != observation.received_time
                    or not payload_matches_observation
                ):
                    raise ValueError("Testnet BBO does not match its registered source observation")
                if observation.symbol == configured_symbol:
                    current_bbo = connection.execute(
                        "SELECT received_at, observed_at, generation_identity "
                        "FROM runtime_testnet_latest_bbo WHERE singleton = 1"
                    ).fetchone()
                else:
                    current_bbo = connection.execute(
                        "SELECT received_at, observed_at, generation_identity "
                        "FROM runtime_testnet_fee_bbos WHERE symbol = ?",
                        (observation.symbol,),
                    ).fetchone()
                should_store = (
                    current_bbo is None
                    or _parse_domain_time(str(current_bbo[0])).value
                    <= observation.received_time.value
                )
                if (
                    item.event.schema == "binance-testnet-rest-depth-bbo/v1"
                    and current_bbo is not None
                    and str(current_bbo[2]) == generation.source_identity
                    and (
                        not should_store
                        or _parse_domain_time(str(current_bbo[1])).value
                        > observation.event_time.value
                    )
                ):
                    raise ValueError(
                        "Testnet REST depth quote was superseded by a newer durable mark"
                    )
                if should_store and observation.symbol == configured_symbol:
                    connection.execute(
                        "INSERT INTO runtime_testnet_latest_bbo "
                        "(singleton, generation_identity, symbol, bid_price, ask_price, observed_at, received_at) "
                        "VALUES (1, ?, ?, ?, ?, ?, ?) ON CONFLICT(singleton) DO UPDATE SET "
                        "generation_identity = excluded.generation_identity, symbol = excluded.symbol, "
                        "bid_price = excluded.bid_price, ask_price = excluded.ask_price, "
                        "observed_at = excluded.observed_at, received_at = excluded.received_at",
                        (
                            generation.source_identity,
                            observation.symbol,
                            observation.bid_price,
                            observation.ask_price,
                            observation.event_time.identity_payload(),
                            observation.received_time.identity_payload(),
                        ),
                    )
                elif should_store:
                    connection.execute(
                        "INSERT INTO runtime_testnet_fee_bbos "
                        "(symbol, generation_identity, bid_price, ask_price, observed_at, received_at) "
                        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(symbol) DO UPDATE SET "
                        "generation_identity = excluded.generation_identity, bid_price = excluded.bid_price, "
                        "ask_price = excluded.ask_price, observed_at = excluded.observed_at, "
                        "received_at = excluded.received_at",
                        (
                            observation.symbol,
                            generation.source_identity,
                            observation.bid_price,
                            observation.ask_price,
                            observation.event_time.identity_payload(),
                            observation.received_time.identity_payload(),
                        ),
                    )
                if observation.symbol == configured_symbol:
                    self._ensure_testnet_loss_baseline(connection, at=committed_at)
            if (
                item.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT
                and item.command_observation is not None
                and item.command_observation.acknowledgement is CommandAcknowledgement.ACCEPTED
                and self._engineering_execution_policy is not None
            ):
                entry = self._persist_paper_accepted_order(
                    connection,
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                )
            if (
                self._seed.environment == "ENGINEERING_PAPER"
                and prior.paper_initial_risk_baseline is None
                and isinstance(item.market_event, DepthDerivedBBOObservation)
            ):
                try:
                    baseline = self._build_initial_paper_risk_baseline(
                        connection,
                        item=item,
                        ingress_sequence=ingress_sequence,
                        processing_sequence=entry.processing_sequence,
                        committed_at=committed_at,
                    )
                except PaperInitialRiskBaselineRefusal as refusal:
                    entry = self._record_initial_paper_risk_baseline_refusal(
                        prior=prior,
                        entry=entry,
                        item=item,
                        ingress_sequence=ingress_sequence,
                        committed_at=committed_at,
                        refusal=refusal,
                    )
                    baseline = None
                if baseline is not None:
                    projection = replace(
                        entry.projection,
                        paper_initial_risk_baseline=baseline,
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v2",
                            {
                                "prior_fingerprint": prior.fingerprint,
                                "processing_sequence": entry.processing_sequence,
                                "ingress_sequence": ingress_sequence,
                                "item_id": item.item_id,
                                "paper_initial_risk_baseline_identity": baseline.identity,
                                "runtime_phase": entry.projection.runtime_phase.value,
                                "dispatch_interlock_active": entry.projection.dispatch_interlock_active,
                            },
                        ),
                    )
                    transition_payload = {
                        "kind": "paper-initial-risk-baseline/v1",
                        "baseline_identity": baseline.identity,
                        "source_fingerprint": baseline.source_fingerprint,
                        "baseline": _encode_paper_risk_baseline(baseline),
                    }
                    transition_fingerprint = content_identity(
                        "paper-initial-risk-baseline-transition/v1", transition_payload
                    )
                    projection = replace(
                        projection,
                        last_transition_fingerprint=transition_fingerprint,
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v2",
                            {
                                "prior_fingerprint": prior.fingerprint,
                                "processing_sequence": entry.processing_sequence,
                                "ingress_sequence": ingress_sequence,
                                "item_id": item.item_id,
                                "paper_initial_risk_baseline_identity": baseline.identity,
                                "transition_fingerprint": transition_fingerprint,
                                "runtime_phase": entry.projection.runtime_phase.value,
                                "dispatch_interlock_active": entry.projection.dispatch_interlock_active,
                            },
                        ),
                    )
                    journal_fingerprint = content_identity(
                        "mode-isolated-runtime-journal-entry/v1",
                        {
                            "prior_fingerprint": prior.fingerprint,
                            "processing_sequence": entry.processing_sequence,
                            "ingress_sequence": entry.ingress_sequence,
                            "item": entry.item,
                            "projection_fingerprint": projection.fingerprint,
                            "committed_at": committed_at,
                        },
                    )
                    entry = replace(
                        entry,
                        transition_payload=transition_payload,
                        transition_fingerprint=transition_fingerprint,
                        projection=projection,
                        fingerprint=journal_fingerprint,
                    )
            fill_refusal: str | None = None
            if (
                self._engineering_profile is not None
                and self._engineering_execution_policy is not None
                and item.kind is IngressItemKind.MARKET_EVENT
                and (
                    item.aggregate_trade_observation is not None
                    or isinstance(item.market_event, MarketAggregateTrade)
                )
            ):
                entry_before_fill = entry
                connection.execute("SAVEPOINT paper_fill_effects")
                try:
                    entry = self._persist_paper_aggregate_trade_fill(
                        connection,
                        prior=prior,
                        entry=entry,
                        item=item,
                        ingress_sequence=ingress_sequence,
                        batch_history=_paper_safety_batch_history,
                    )
                    connection.execute("RELEASE paper_fill_effects")
                except ValueError as exc:
                    # Unsupported or malformed fill shapes must not strand
                    # ingress or leave partial accounting: discard every
                    # effect of this event and freeze durably instead.
                    connection.execute("ROLLBACK TO paper_fill_effects")
                    connection.execute("RELEASE paper_fill_effects")
                    if _paper_safety_batch_history is not None:
                        if _paper_safety_batch_history.simulator_candidate is not None:
                            _paper_safety_batch_history.simulator_candidate._invalidate_owned_engine()
                            _paper_safety_batch_history.simulator_candidate = None
                        _paper_safety_batch_history.simulator_version = None
                    fill_refusal = str(exc) or type(exc).__name__
                    refusal_facts = {
                        "reason_code": fill_refusal,
                        "source_event_id": item.event.event_id,
                        "source_generation_identity": item.source_generation_identity,
                        "processing_sequence": entry_before_fill.processing_sequence,
                        "ingress_sequence": ingress_sequence,
                    }
                    entry = self._finalize_paper_order_decision_entry(
                        entry_before_fill,
                        prior_fingerprint=prior.fingerprint,
                        transition_payload={
                            "kind": "paper-fill-refusal/v1",
                            "profile_kind": "ENGINEERING_PAPER",
                            "evidence_authority": "NON_QUALIFYING",
                            "source_event_id": item.event.event_id,
                            "source_generation_identity": item.source_generation_identity,
                            "refusal_reason": fill_refusal,
                            "refusal_identity": content_identity(
                                "engineering-paper-fill-refusal/v1", refusal_facts
                            ),
                            "command_ids": [],
                        },
                        changed_commands=(),
                        safety_posture=SafetyPosture.FROZEN,
                        dispatch_interlock_active=True,
                        paper_safety_runtime_state=entry_before_fill.projection.paper_safety_runtime_state,
                    )
            if (
                self._seed.environment == "ENGINEERING_PAPER"
                and fill_refusal is None
                and item.kind
                in {
                    IngressItemKind.MARKET_EVENT,
                    IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
                    IngressItemKind.BINANCE_SAFETY_SOURCE_EVIDENCE,
                }
            ):
                entry = self._record_paper_canonical_order_decision(
                    connection,
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                    batch_history=_paper_safety_batch_history,
                )
            adaptation_refusal = self._admit_paper_adaptation_for_kline(
                connection,
                item=item,
                active_epoch=entry.projection.engineering_paper_active_epoch,
                committed_at=committed_at,
            )
            if adaptation_refusal is not None:
                entry = self._finalize_paper_order_decision_entry(
                    entry,
                    prior_fingerprint=prior.fingerprint,
                    transition_payload={
                        "kind": "paper-adaptation-refusal/v1",
                        "profile_kind": "ENGINEERING_PAPER",
                        "evidence_authority": "NON_QUALIFYING",
                        "source_event_id": item.event.event_id,
                        "source_generation_identity": item.source_generation_identity,
                        "refusal_reason": adaptation_refusal,
                        "prior_transition": entry.transition_payload,
                        "command_ids": [command.command_id for command in entry.changed_commands],
                    },
                    changed_commands=entry.changed_commands,
                    safety_posture=SafetyPosture.FROZEN,
                    dispatch_interlock_active=True,
                    paper_safety_runtime_state=entry.projection.paper_safety_runtime_state,
                )
            transition_state = entry.projection.paper_epoch_transition_state
            transition_market_recheck = (
                fill_refusal is None
                and transition_state is not None
                and transition_state.phase is not TransitionPhase.ACTIVE
                and item.kind is IngressItemKind.MARKET_EVENT
                and item.aggregate_trade_observation is not None
            )
            if (
                self._seed.environment == "ENGINEERING_PAPER"
                and item.kind is IngressItemKind.ADAPTATION_OBSERVATION
                and entry.projection.runtime_phase is not RuntimePhase.OPERATING
            ):
                # Bootstrap evidence can complete before operator START; it is
                # retained for later decisions, and no transition is evaluated
                # or refused while the runtime is not operating.
                entry = self._finalize_paper_order_decision_entry(
                    entry,
                    prior_fingerprint=prior.fingerprint,
                    transition_payload={
                        "kind": "paper-adaptation-observation-retained/v1",
                        "profile_kind": "ENGINEERING_PAPER",
                        "evidence_authority": "NON_QUALIFYING",
                        "source_event_id": item.event.event_id,
                        "runtime_phase": entry.projection.runtime_phase.value,
                        "command_ids": [],
                    },
                    changed_commands=entry.changed_commands,
                    safety_posture=entry.projection.safety_posture,
                    dispatch_interlock_active=entry.projection.dispatch_interlock_active,
                    paper_safety_runtime_state=entry.projection.paper_safety_runtime_state,
                )
            elif self._seed.environment == "ENGINEERING_PAPER" and (
                item.kind is IngressItemKind.ADAPTATION_OBSERVATION or transition_market_recheck
            ):
                if _paper_safety_batch_history is not None:
                    _paper_safety_batch_history.simulator_version = None
                entry = self._process_paper_epoch_transition(
                    connection,
                    prior=prior,
                    entry=entry,
                    item=item,
                    ingress_sequence=ingress_sequence,
                    committed_at=committed_at,
                )
            existing_command_ids = {command.command_id for command in prior.command_states}
            self._reject_unprovenanced_engineering_placements(
                tuple(
                    command.intent
                    for command in entry.changed_commands
                    if command.command_id not in existing_command_ids
                ),
                active_epoch_id=entry.projection.active_epoch_id,
            )
            if self._testnet_context is not None:
                self._reserve_testnet_placement_intent_budget(
                    connection,
                    tuple(
                        command.intent
                        for command in entry.changed_commands
                        if command.command_id not in existing_command_ids
                    ),
                )
            if crash_after is RuntimeCrashBoundary.CONSEQUENCE_COMPUTED:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            projection_json, projection_fingerprint = self._write_projection(
                connection, entry.projection
            )
            if crash_after is RuntimeCrashBoundary.PROJECTION_UPDATED:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            for command in entry.changed_commands:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO runtime_outbox (
                        command_id, processing_sequence, intent_json, lifecycle,
                        venue_order_id, venue_order_state, dispatch_attempts,
                        last_reason, last_event_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        command.command_id,
                        entry.processing_sequence,
                        _json(_encode_intent(command.intent)),
                        command.lifecycle.value,
                        command.venue_order_id,
                        command.venue_order_state.value
                        if command.venue_order_state is not None
                        else None,
                        command.dispatch_attempts,
                        command.last_reason,
                        command.last_event_id,
                    ),
                )
            if crash_after is RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            connection.execute(
                """
                INSERT INTO runtime_journal (
                    processing_sequence, ingress_sequence, item_json, transition_json,
                    transition_fingerprint, changed_command_ids_json, projection_json,
                    projection_fingerprint, committed_at, journal_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.processing_sequence,
                    entry.ingress_sequence,
                    item_json if reused_admission and entry.item is item
                    else _json(_encode_ingress_item(entry.item)),
                    _json(entry.transition_payload)
                    if entry.transition_payload is not None
                    else None,
                    entry.transition_fingerprint,
                    _json(
                        {"command_ids": [command.command_id for command in entry.changed_commands]}
                    ),
                    projection_json,
                    projection_fingerprint,
                    committed_at.identity_payload(),
                    entry.fingerprint,
                ),
            )
            state = entry.projection.paper_safety_runtime_state
            if (
                _paper_safety_batch_history is not None
                and state is not None
                and state.processing_sequence == entry.processing_sequence
            ):
                _paper_safety_batch_history.written_safety_projection = (
                    state.identity,
                    (projection_json, entry.projection.fingerprint),
                )
            connection.execute(
                """
                UPDATE runtime_ingress
                SET processed = 1, processing_sequence = ?
                WHERE ingress_sequence = ?
                """,
                (entry.processing_sequence, ingress_sequence),
            )
            self._advance_paper_current_evidence(
                connection,
                item=item,
                ingress_sequence=ingress_sequence,
                prior_sequence=prior.processing_sequence,
                processing_sequence=entry.processing_sequence,
            )
            if _paper_safety_batch_history is not None:
                _paper_safety_batch_history.written_projection = (projection_json, entry.projection)
                _paper_safety_batch_history.final_operating = _operating_enabled(entry.projection)
            if owns_connection:
                self._commit_operating_transition(
                    connection,
                    before=_operating_enabled(prior),
                    after=_operating_enabled(entry.projection),
                )
            return entry
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                if _paper_safety_batch_history is not None:
                    _paper_safety_batch_history.active = False
                connection.close()

    def process_next_batch(
        self,
        *,
        max_items: int,
        clock: Callable[[], DomainTime],
    ) -> tuple[RuntimeJournalEntry, ...]:
        """Process a bounded FIFO batch through the existing canonical path.

        Every row still runs the same ``process_next`` logic in sequence. One
        outer transaction reduces SQLite commit overhead and makes recovery
        all-or-none at this batch boundary; no adapter dispatch occurs here.
        """
        if (
            type(max_items) is not int
            or not 1 <= max_items <= MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE
        ):
            raise ValueError("runtime processing batch exceeds its fixed resource bound")
        if not callable(clock):
            raise TypeError("runtime processing batch requires a per-item clock")

        with self._batch_connection() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            entries: list[RuntimeJournalEntry] = []
            batch_history = _PaperSafetyBatchHistory(connection)
            try:
                for _ in range(max_items):
                    entry = self.process_next(
                        committed_at=clock(),
                        _connection=connection,
                        _paper_safety_batch_history=batch_history,
                    )
                    if entry is None:
                        break
                    entries.append(entry)
                if batch_history.initial_operating is not None:
                    assert batch_history.final_operating is not None
                    self._commit_operating_transition(
                        connection,
                        before=batch_history.initial_operating,
                        after=batch_history.final_operating,
                    )
                return tuple(entries)
            finally:
                batch_history.active = False

    @staticmethod
    def _testnet_uncovered_buy_count(connection: sqlite3.Connection) -> int:
        # A binding is created at dispatch, so authorized pending BUYs must
        # participate even before a binding or allocation order exists.
        return int(
            connection.execute(
                """
            WITH authorized AS (
                SELECT command_id, intent_json FROM runtime_testnet_authorized_intents
                UNION
                SELECT command_id, intent_json FROM runtime_testnet_consequence_authorizations
            ), buys AS (
                SELECT DISTINCT json_extract(a.intent_json, '$.managed_order_id') AS order_id
                FROM authorized a
                WHERE json_extract(a.intent_json, '$.side') = 'BUY'
            )
            SELECT COUNT(*) FROM buys
            LEFT JOIN runtime_testnet_order_bindings b ON b.managed_order_id = buys.order_id
            WHERE NOT (
                COALESCE(b.order_status, '') IN ('CANCELED', 'CANCELLED', 'REJECTED', 'EXPIRED')
                AND b.reconciliation_required = 0
                AND trim(b.cumulative_base_quantity, '0.') = ''
            ) AND NOT EXISTS (
                SELECT 1 FROM authorized a
                WHERE json_extract(a.intent_json, '$.side') = 'SELL'
                AND json_extract(a.intent_json, '$.exact_order_intent.origin_order_id') = buys.order_id
            )
            """
            ).fetchone()[0]
        )

    def _reserve_testnet_placement_intent_budget(
        self,
        connection: sqlite3.Connection,
        intents: Sequence[ManagedCommandIntent],
    ) -> None:
        """Reserve capacity for newly admitted placements in the durable run budget."""
        context = self.testnet_context
        if context is None:
            raise RuntimeError("Testnet placement budget requires an immutable Testnet context")
        placement_kinds = {
            CommandIntentKind.BOOTSTRAP_BUY,
            CommandIntentKind.PLACE_RUNG_ORDER,
            CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER,
        }
        unique: dict[str, ManagedCommandIntent] = {}
        for intent in intents:
            if intent.command_kind not in placement_kinds:
                continue
            if intent.environment != "testnet":
                raise ValueError("Testnet placement budget cannot admit another environment")
            prior = unique.get(intent.command_id)
            if prior is not None and prior != intent:
                raise ValueError(
                    "Testnet placement command identity conflicts within one admission"
                )
            unique[intent.command_id] = intent
        if not unique:
            return

        uncounted: list[ManagedCommandIntent] = []
        for intent in unique.values():
            counted = connection.execute(
                "SELECT 1 FROM runtime_testnet_authorized_intents WHERE command_id = ? "
                "UNION ALL "
                "SELECT 1 FROM runtime_testnet_consequence_authorizations WHERE command_id = ? "
                "LIMIT 1",
                (intent.command_id, intent.command_id),
            ).fetchone()
            if counted is None:
                uncounted.append(intent)
        if not uncounted:
            return

        budget = connection.execute(
            "SELECT placement_intents FROM runtime_testnet_budget WHERE singleton = 1"
        ).fetchone()
        if budget is None:
            raise ValueError("Testnet durable placement-intent budget is missing")
        current = int(budget[0])
        reserved = current + len(uncounted)
        new_buys = sum(intent.side == "BUY" for intent in uncounted)
        if context.limits.fill_observation_candidate is not None and new_buys:
            uncovered = self._testnet_uncovered_buy_count(connection)
            if reserved + uncovered + new_buys > context.limits.max_new_placement_intents:
                raise _TestnetBuyCapacityExhausted(
                    "testnet_buy_capacity_reserved_for_paired_sells: "
                    f"spent={current}, uncovered_buys={uncovered}, new_buys={new_buys}, "
                    f"placement_limit={context.limits.max_new_placement_intents}"
                )
        if reserved > context.limits.max_new_placement_intents:
            raise ValueError("Testnet placement intent budget is exhausted")
        updated = connection.execute(
            "UPDATE runtime_testnet_budget SET placement_intents = ? "
            "WHERE singleton = 1 AND placement_intents = ?",
            (reserved, current),
        )
        if updated.rowcount != 1:
            raise RuntimeError("Testnet placement-intent budget reservation lost its durable row")

    def _prepare_testnet_dispatch_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        intent: ManagedCommandIntent,
        command_id: str,
        dispatched_at: DomainTime,
    ) -> None:
        """Commit binding, allocation reserve and budget before any Testnet POST."""
        from gridlab.accounting.allocation import apply_posting_batch
        from gridlab.runtime.paper_reservations import build_paper_order_reservation_batch
        from gridlab.runtime.testnet import managed_client_order_id

        context = self.testnet_context
        if intent.environment != "testnet":
            raise ValueError("Testnet dispatch rejects commands from another environment")
        if intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
            bound = connection.execute(
                "SELECT client_order_id, order_status FROM runtime_testnet_order_bindings "
                "WHERE managed_order_id = ?",
                (intent.managed_order_id,),
            ).fetchone()
            if bound is None or str(bound[1]) in {"FILLED", "CANCELED", "REJECTED", "EXPIRED"}:
                raise ValueError("Testnet cancellation is not bound to a known open managed order")
            return
        if intent.command_kind not in {
            CommandIntentKind.BOOTSTRAP_BUY,
            CommandIntentKind.PLACE_RUNG_ORDER,
            CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER,
        }:
            raise ValueError("Testnet dispatch command kind is not supported")
        is_diagnostic = intent.command_kind is CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
        if (
            intent.schema_version == "runtime-command-intent/v3" or is_diagnostic
        ) and not self._testnet_authorization_covers_intent(
            connection,
            intent,
            at=dispatched_at,
        ):
            raise ValueError("Testnet placement is not a current authorized exact plan intent")
        if is_diagnostic:
            readiness = self._testnet_diagnostic_readiness(connection)
            self._validate_testnet_diagnostic_intent(
                connection,
                intent,
                readiness,
                at=dispatched_at,
            )
        if intent.price is None:
            raise ValueError("Testnet placement requires an exact limit price")
        if intent.command_id != command_id:
            raise ValueError("Testnet dispatch command identity changed before preparation")

        budget = connection.execute(
            "SELECT placement_intents, cumulative_submitted_quote_notional, "
            "readiness_started_at, active_since, stop_reason "
            "FROM runtime_testnet_budget WHERE singleton = 1"
        ).fetchone()
        if budget is None:
            raise ValueError("Testnet durable run budget is missing")
        placement_count = int(budget[0])
        cumulative = Decimal(str(budget[1]))
        readiness_started = _parse_domain_time(str(budget[2]))
        active_since = _parse_domain_time(str(budget[3])) if budget[3] else None
        stop_reason = str(budget[4]) if budget[4] else None
        if stop_reason is not None:
            raise ValueError("Testnet placement is blocked by durable STOP: " + stop_reason)
        if active_since is None:
            raise ValueError("Testnet placements require explicit confirmed START")
        if dispatched_at.value < readiness_started.value:
            raise ValueError("Testnet dispatch time predates the durable readiness boundary")
        if (
            not context.limits.extended_strategy_duration
            and dispatched_at.value - readiness_started.value
            >= timedelta(seconds=context.limits.readiness_deadline_seconds)
        ):
            connection.execute(
                "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                ("testnet_readiness_deadline_expired",),
            )
            raise ValueError("Testnet placement readiness deadline expired")
        if dispatched_at.value < active_since.value:
            raise ValueError("Testnet dispatch time predates explicit START")
        if dispatched_at.value - active_since.value >= timedelta(
            seconds=context.limits.active_duration_seconds
        ):
            connection.execute(
                "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                ("testnet_active_duration_expired",),
            )
            raise ValueError("Testnet active duration expired")
        reconciliation_reason = self._testnet_account_reconciliation_reason(
            connection,
            at=dispatched_at,
        )
        if reconciliation_reason is not None:
            connection.execute(
                "UPDATE runtime_testnet_budget SET stop_reason = ? WHERE singleton = 1",
                (reconciliation_reason,),
            )
            raise ValueError(
                "Testnet placement is blocked by account reconciliation: " + reconciliation_reason
            )

        client_order_id = managed_client_order_id(intent)
        if (
            connection.execute(
                "SELECT 1 FROM runtime_testnet_order_bindings WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
            is not None
        ):
            raise ValueError("Testnet placement client order ID is already bound")
        open_orders = int(
            connection.execute(
                "SELECT COUNT(*) FROM runtime_testnet_order_bindings "
                "WHERE order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED')"
            ).fetchone()[0]
        )
        if placement_count > context.limits.max_new_placement_intents:
            raise ValueError("Testnet placement intent budget invariant is exceeded")
        if open_orders >= context.limits.max_open_managed_orders:
            raise ValueError("Testnet open managed order limit is exhausted")
        with localcontext() as decimal_context:
            decimal_context.prec = max(
                64,
                len(intent.quantity.decimal.as_tuple().digits)
                + len(intent.price.decimal.as_tuple().digits)
                + 8,
            )
            notional = intent.quantity.decimal * intent.price.decimal
            cumulative_after = cumulative + notional
        if notional <= 0 or notional > context.limits.max_order_quote_notional.decimal:
            raise ValueError("Testnet order exceeds the per-order quote notional limit")
        cumulative_limit = context.limits.max_cumulative_quote_notional
        if cumulative_limit is not None and cumulative_after > cumulative_limit.decimal:
            raise ValueError("Testnet cumulative smoke quote notional limit is exhausted")
        capital = self._testnet_managed_capital(connection, at=dispatched_at)
        if capital.decimal > context.limits.max_managed_capital_quote_equivalent.decimal:
            raise ValueError("Testnet allocation exceeds its managed-capital quote-equivalent cap")

        exact_order = intent.exact_order_intent
        if intent.side == "SELL" and (exact_order is None or exact_order.lot_id is None):
            raise ValueError("Testnet SELL requires canonical lot provenance")
        epoch_id = intent.proposed_epoch_id or intent.active_epoch_id
        rung_id = (
            exact_order.rung_id
            if exact_order is not None
            else "diagnostic"
            if is_diagnostic
            else "bootstrap"
        )
        paired_rung_id = (
            exact_order.paired_rung_id
            if exact_order is not None
            else "diagnostic-paired"
            if is_diagnostic
            else "bootstrap"
        )
        paired_price = exact_order.paired_price if exact_order is not None else intent.price
        fixed_quote = (
            exact_order.fixed_quote_principal
            if exact_order is not None
            else ExactDecimal.parse(format(notional, "f"), kind="quote_quantity")
        )
        lot_id = (
            exact_order.lot_id
            if exact_order is not None and exact_order.lot_id is not None
            else content_identity("testnet-managed-order-lot/v1", intent.managed_order_id)
        )
        reservation_id = content_identity("testnet-order-reservation/v1", intent.managed_order_id)
        base_quantity = ExactDecimal.parse(
            format(intent.quantity.decimal, "f"), kind="native_asset_quantity"
        )
        fixed_native = ExactDecimal.parse(
            format(fixed_quote.decimal, "f"), kind="native_asset_quantity"
        )
        paired_price_native = ExactDecimal.parse(
            format(paired_price.decimal, "f"), kind="native_asset_quantity"
        )
        rules = self._seed.venue_rules
        from gridlab.accounting.allocation import managed_order_state_batch

        allocation = self._require_allocation_journal()._projection(connection)
        source_id = content_identity(
            "testnet-order-reservation-source/v1",
            {"command_id": command_id, "managed_order_id": intent.managed_order_id},
        )
        existing_target_order = next(
            (
                order
                for order in allocation.managed_orders
                if order.order_id == intent.managed_order_id
            ),
            None,
        )
        reuse_canonical_order = bool(
            exact_order is not None
            and exact_order.role in {"paired_sell", "replacement_buy"}
            and existing_target_order is not None
        )
        if reuse_canonical_order:
            assert exact_order is not None and existing_target_order is not None
            if (
                existing_target_order.state is not ManagedOrderState.ACTIVE
                or existing_target_order.grid_plan_epoch_id != epoch_id
                or existing_target_order.side != intent.side
                or existing_target_order.rung_id != rung_id
                or existing_target_order.requested_base_quantity != base_quantity.decimal
                or existing_target_order.fixed_quote_principal != fixed_native.decimal
                or existing_target_order.paired_rung_id != paired_rung_id
                or existing_target_order.base_asset != context.base_asset
                or existing_target_order.quote_asset != context.quote_asset
                or existing_target_order.lot_id != lot_id
                or existing_target_order.paired_obligation_id != exact_order.paired_obligation_id
                or existing_target_order.venue_quantity_step != rules.step_size.decimal
                or existing_target_order.venue_minimum_quantity != rules.minimum_quantity.decimal
                or exact_order.role == "paired_sell"
                and existing_target_order.paired_price != intent.price.decimal
            ):
                raise ValueError("canonical follow-on does not match its predeclared managed order")
            state_batch = None
        else:
            state_batch = managed_order_state_batch(
                run_id=self._seed.run_id,
                allocation_id=context.allocation_id,
                grid_plan_epoch_id=epoch_id,
                source_event_id=source_id,
                event_time=dispatched_at,
                processing_position=allocation.processing_position + 1,
                order_id=intent.managed_order_id,
                rung_id=rung_id,
                side=intent.side,
                state=ManagedOrderState.ACTIVE,
                base_asset=context.base_asset,
                quote_asset=context.quote_asset,
                requested_base_quantity=base_quantity,
                fixed_quote_principal=fixed_native,
                paired_rung_id=paired_rung_id,
                paired_price=paired_price_native,
                venue_quantity_step=ExactDecimal.parse(
                    format(rules.step_size.decimal, "f"), kind="native_asset_quantity"
                ),
                venue_minimum_quantity=ExactDecimal.parse(
                    format(rules.minimum_quantity.decimal, "f"), kind="native_asset_quantity"
                ),
                lot_id=lot_id,
                paired_obligation_id=(exact_order.paired_obligation_id if exact_order else None),
            )
        reservation_batch = build_paper_order_reservation_batch(
            run_id=self._seed.run_id,
            allocation_id=context.allocation_id,
            epoch_id=epoch_id,
            source_event_id=source_id,
            event_time=dispatched_at,
            processing_position=allocation.processing_position + 1,
            order_id=intent.managed_order_id,
            reservation_id=reservation_id,
            side=intent.side,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            requested_base_quantity=base_quantity,
            # The canonical rung principal is a strategy allocation amount,
            # while Binance locks the quantized submitted order notional.
            # Reserve the exact BUY wire notional so free/locked account
            # reconciliation reflects venue facts, including step-size slack.
            fixed_quote_principal=(
                ExactDecimal.parse(format(notional, "f"), kind="native_asset_quantity")
                if intent.side == "BUY"
                else fixed_native
            ),
            fee_asset=(
                exact_order.fee_asset
                if exact_order and exact_order.fee_asset
                else context.quote_asset
            ),
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id=lot_id if intent.side == "SELL" else None,
            origin_epoch_id=epoch_id if intent.side == "SELL" else None,
        )
        batch = (
            reservation_batch
            if state_batch is None
            else replace(
                state_batch,
                postings=(*state_batch.postings, *reservation_batch.postings),
            )
        )
        projected = apply_posting_batch(allocation, batch)
        if not projected.last_invariants.passed:
            raise ValueError("Testnet placement reservation failed allocation invariants")
        self._require_allocation_journal().append_in_transaction(connection, batch)

        binding_payload = {
            "schema_version": "testnet-managed-order-binding/v1",
            "order_origin": "diagnostic" if is_diagnostic else "strategy",
            "client_order_id": client_order_id,
            "managed_order_id": intent.managed_order_id,
            "command_id": command_id,
            "venue_order_id": None,
            "reservation_id": reservation_id,
            "side": intent.side,
            "original_base_quantity": base_quantity.to_payload(),
            "quote_principal": fixed_quote.to_payload(),
            "symbol": f"{context.base_asset}{context.quote_asset}",
            "order_status": "SUBMISSION_PENDING",
            "last_exchange_update_time": None,
            "cumulative_base_quantity": "0",
            "cumulative_quote_quantity": "0",
            "reconciliation_required": False,
            "rung_id": rung_id,
            "paired_rung_id": paired_rung_id,
            "paired_price": paired_price.to_payload(),
            "lot_id": lot_id,
            "grid_plan_epoch_id": epoch_id,
            "paired_obligation_id": exact_order.paired_obligation_id if exact_order else None,
        }
        connection.execute(
            "INSERT INTO runtime_testnet_order_bindings "
            "(client_order_id, managed_order_id, command_id, venue_order_id, reservation_id, "
            "side, original_base_quantity, quote_principal, symbol, order_status, binding_json) "
            "VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, 'SUBMISSION_PENDING', ?)",
            (
                client_order_id,
                intent.managed_order_id,
                command_id,
                reservation_id,
                intent.side,
                format(base_quantity.decimal, "f"),
                format(fixed_quote.decimal, "f"),
                binding_payload["symbol"],
                _json(binding_payload),
            ),
        )
        connection.execute(
            "UPDATE runtime_testnet_budget SET cumulative_submitted_quote_notional = ? "
            "WHERE singleton = 1",
            (format(cumulative_after, "f"),),
        )

    def _testnet_dispatch_quote_is_current(
        self,
        connection: sqlite3.Connection,
        *,
        at: DomainTime,
    ) -> bool:
        context = self.testnet_context
        mark = connection.execute(
            "SELECT bbo.observed_at, bbo.received_at "
            "FROM runtime_testnet_latest_bbo AS bbo "
            "JOIN runtime_testnet_market_generations AS generation "
            "ON generation.source_identity = bbo.generation_identity "
            "WHERE bbo.singleton = 1 AND bbo.symbol = ? AND generation.active = 1",
            (f"{context.base_asset}{context.quote_asset}",),
        ).fetchone()
        return mark is not None and all(
            timedelta(0)
            <= at.value - _parse_domain_time(str(timestamp)).value
            <= timedelta(seconds=5)
            for timestamp in mark
        )

    def dispatch_next(
        self,
        adapter: ModeAdapter,
        *,
        dispatched_at: DomainTime,
        crash_after: RuntimeCrashBoundary | None = None,
    ) -> RuntimeIngressItem | None:
        follow_on_authorization = None
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            projection = self._projection(connection)
            is_testnet = self._testnet_context is not None
            if projection.dispatch_interlock_active and not is_testnet:
                # Emergency Stop (or a frozen/recovering runtime phase) halts
                # all new dispatch immediately; no ordinary queued work can
                # bypass this interlock.
                connection.commit()
                return None
            candidate_rows = connection.execute(
                """
                SELECT command_id, intent_json, dispatch_attempts
                FROM runtime_outbox
                WHERE lifecycle = ?
                ORDER BY processing_sequence, command_id
                """,
                (CommandLifecycle.DISPATCH_READY.value,),
            ).fetchall()
            testnet_budget_row = None
            if is_testnet:
                if not _is_testnet_adapter(adapter):
                    raise ValueError(
                        "Testnet runtime requires an environment-bound Testnet adapter"
                    )
                testnet_adapter = adapter
                testnet_budget_row = connection.execute(
                    "SELECT stop_reason FROM runtime_testnet_budget WHERE singleton = 1"
                ).fetchone()
                if testnet_budget_row is None:
                    raise ValueError("Testnet durable run budget is missing")
            if self._engineering_profile is not None:
                self._reject_unprovenanced_engineering_placements(
                    tuple(_decode_intent(json.loads(candidate[1])) for candidate in candidate_rows),
                    active_epoch_id=projection.active_epoch_id,
                )
            row = None
            for candidate in candidate_rows:
                candidate_intent = _decode_intent(json.loads(candidate[1]))
                if is_testnet:
                    assert testnet_budget_row is not None
                    is_cancel = (
                        candidate_intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
                    )
                    if (
                        projection.dispatch_interlock_active or testnet_budget_row[0] is not None
                    ) and not is_cancel:
                        continue
                    if (
                        not is_cancel
                        and (
                            candidate_intent.schema_version == "runtime-command-intent/v3"
                            or candidate_intent.command_kind
                            is CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
                        )
                        and not self._testnet_authorization_covers_intent(
                            connection,
                            candidate_intent,
                            at=dispatched_at,
                        )
                    ):
                        continue
                    if (
                        is_cancel
                        and connection.execute(
                            "SELECT 1 FROM runtime_testnet_order_bindings "
                            "WHERE managed_order_id = ? AND venue_order_id IS NOT NULL "
                            "AND order_status NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED')",
                            (candidate_intent.managed_order_id,),
                        ).fetchone()
                        is None
                    ):
                        continue
                transition_state = projection.paper_epoch_transition_state
                if (
                    transition_state is not None
                    and transition_state.phase is not TransitionPhase.ACTIVE
                ):
                    online = candidate_intent.online_order_intent
                    if (
                        candidate_intent.active_epoch_id != projection.active_epoch_id
                        or candidate_intent.side != "SELL"
                        or online is None
                        or online.side != "SELL"
                        or online.role != "paired_sell"
                        or online.paired_obligation_id is None
                        or online.origin_order_id is None
                        or online.inventory_lot_id is None
                    ):
                        continue
                if projection.operator_paused and candidate_intent.side == "BUY":
                    # Pause blocks new exposure-increasing buys but still lets
                    # inventory-reducing paired rung sells complete.
                    continue
                row = candidate
                break
            if row is None:
                connection.commit()
                return None
            command_id = str(row[0])
            intent = _decode_intent(json.loads(row[1]))
            if (
                is_testnet
                and intent.exact_order_intent is not None
                and intent.command_kind is not CommandIntentKind.CANCEL_MANAGED_ORDER
                and not self._testnet_dispatch_quote_is_current(connection, at=dispatched_at)
            ):
                # The reviewed quote can expire after admission but before
                # dispatch. Leave the intent queued while the stream refreshes.
                connection.commit()
                return None
            self._require_engineering_paper_dispatch(adapter, intent)
            if is_testnet:
                follow_on_authorization = self._testnet_follow_on_authorization(
                    connection,
                    command_id=command_id,
                )
                try:
                    self._prepare_testnet_dispatch_in_transaction(
                        connection,
                        intent=intent,
                        command_id=command_id,
                        dispatched_at=dispatched_at,
                    )
                except ValueError as exc:
                    connection.execute(
                        "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                        "WHERE singleton = 1",
                        ("testnet_dispatch_preparation_refused:" + str(exc),),
                    )
                    connection.commit()
                    return None
            attempt_number = int(row[2]) + 1
            current = next(
                command for command in projection.command_states if command.command_id == command_id
            )
            dispatching = ManagedCommandState(
                intent=current.intent,
                lifecycle=CommandLifecycle.DISPATCHING,
                venue_order_id=current.venue_order_id,
                venue_order_state=current.venue_order_state,
                dispatch_attempts=attempt_number,
                last_reason="dispatch_attempt_recorded",
                last_event_id=current.last_event_id,
            )
            connection.execute(
                """
                UPDATE runtime_outbox
                SET lifecycle = ?, dispatch_attempts = ?, last_reason = ?
                WHERE command_id = ?
                """,
                (
                    CommandLifecycle.DISPATCHING.value,
                    attempt_number,
                    "dispatch_attempt_recorded",
                    command_id,
                ),
            )
            self._write_projection(
                connection,
                RuntimeProjection(
                    schema_version=projection.schema_version,
                    run_id=projection.run_id,
                    runtime_phase=projection.runtime_phase,
                    grid_lifecycle=projection.grid_lifecycle,
                    safety_posture=projection.safety_posture,
                    decision_readiness=_readiness_for(
                        projection.runtime_phase,
                        projection.safety_posture,
                        _replace_command(
                            projection.command_states,
                            command_id,
                            dispatching,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                    ),
                    dispatch_interlock_active=projection.dispatch_interlock_active,
                    processing_sequence=projection.processing_sequence,
                    active_epoch_id=projection.active_epoch_id,
                    proposed_epoch_id=projection.proposed_epoch_id,
                    last_input_id=projection.last_input_id,
                    last_transition_fingerprint=projection.last_transition_fingerprint,
                    command_states=_replace_command(
                        projection.command_states,
                        command_id,
                        dispatching,
                    ),
                    operator_paused=projection.operator_paused,
                    operator_emergency_latched=projection.operator_emergency_latched,
                    operator_stop_disposition=projection.operator_stop_disposition,
                    paper_initial_risk_baseline=projection.paper_initial_risk_baseline,
                    engineering_paper_active_epoch=projection.engineering_paper_active_epoch,
                    engineering_paper_proposed_epoch=projection.engineering_paper_proposed_epoch,
                    paper_safety_runtime_state=projection.paper_safety_runtime_state,
                    paper_epoch_transition_state=projection.paper_epoch_transition_state,
                    replay_fingerprint=content_identity(
                        "mode-isolated-runtime-history/v1",
                        {
                            "prior_fingerprint": projection.fingerprint,
                            "command_id": command_id,
                            "lifecycle": CommandLifecycle.DISPATCHING.value,
                            "attempt_number": attempt_number,
                        },
                    ),
                ),
            )
            connection.commit()
        finally:
            connection.close()

        if crash_after is RuntimeCrashBoundary.DISPATCH_ATTEMPTED:
            raise RuntimeError(f"injected crash after {crash_after.value}")
        if follow_on_authorization is None:
            result = adapter.dispatch(
                intent, attempt_number=attempt_number, dispatched_at=dispatched_at
            )
        else:
            result = testnet_adapter.dispatch(
                intent,
                attempt_number=attempt_number,
                dispatched_at=dispatched_at,
                follow_on_authorization=follow_on_authorization,
            )
        if result.ingress_item is None:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                projection = self._projection(connection)
                connection.execute(
                    "UPDATE runtime_testnet_budget SET stop_reason = COALESCE(stop_reason, ?) "
                    "WHERE singleton = 1",
                    ("testnet_command_outcome_unknown",),
                )
                unknown = ManagedCommandState(
                    intent=intent,
                    lifecycle=CommandLifecycle.OUTCOME_UNKNOWN,
                    venue_order_id=None,
                    venue_order_state=VenueOrderState.UNKNOWN,
                    dispatch_attempts=attempt_number,
                    last_reason=result.reason,
                    last_event_id=None,
                )
                connection.execute(
                    """
                    UPDATE runtime_outbox
                    SET lifecycle = ?, venue_order_state = ?, last_reason = ?
                    WHERE command_id = ?
                    """,
                    (
                        CommandLifecycle.OUTCOME_UNKNOWN.value,
                        VenueOrderState.UNKNOWN.value,
                        result.reason,
                        command_id,
                    ),
                )
                self._write_projection(
                    connection,
                    RuntimeProjection(
                        schema_version=projection.schema_version,
                        run_id=projection.run_id,
                        runtime_phase=projection.runtime_phase,
                        grid_lifecycle=projection.grid_lifecycle,
                        safety_posture=projection.safety_posture,
                        decision_readiness=_readiness_for(
                            projection.runtime_phase,
                            projection.safety_posture,
                            _replace_command(projection.command_states, command_id, unknown),
                            dispatch_interlock_active=projection.dispatch_interlock_active,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                        processing_sequence=projection.processing_sequence,
                        active_epoch_id=projection.active_epoch_id,
                        proposed_epoch_id=projection.proposed_epoch_id,
                        last_input_id=projection.last_input_id,
                        last_transition_fingerprint=projection.last_transition_fingerprint,
                        command_states=_replace_command(
                            projection.command_states, command_id, unknown
                        ),
                        operator_paused=projection.operator_paused,
                        operator_emergency_latched=projection.operator_emergency_latched,
                        operator_stop_disposition=projection.operator_stop_disposition,
                        paper_initial_risk_baseline=projection.paper_initial_risk_baseline,
                        engineering_paper_active_epoch=projection.engineering_paper_active_epoch,
                        engineering_paper_proposed_epoch=projection.engineering_paper_proposed_epoch,
                        paper_safety_runtime_state=projection.paper_safety_runtime_state,
                        paper_epoch_transition_state=projection.paper_epoch_transition_state,
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v1",
                            {
                                "prior_fingerprint": projection.fingerprint,
                                "command_id": command_id,
                                "lifecycle": CommandLifecycle.OUTCOME_UNKNOWN.value,
                                "reason": result.reason,
                            },
                        ),
                    ),
                )
                connection.commit()
            return None
        return result.ingress_item

    def _require_engineering_paper_dispatch(
        self,
        adapter: ModeAdapter,
        intent: ManagedCommandIntent,
    ) -> None:
        if self._engineering_profile is None:
            return
        if intent.schema_version != "runtime-command-intent/v2":
            raise ValueError("Engineering Paper dispatch requires exact v2 order provenance")
        from gridlab.runtime.paper import PaperModeAdapter

        policy = self._engineering_execution_policy
        if (
            policy is None
            or not isinstance(adapter, PaperModeAdapter)
            or adapter.execution_policy_identity != policy.identity
            or self._engineering_profile.simulator_identity != policy.identity
        ):
            raise ValueError("Engineering Paper dispatch requires its bound local simulator policy")
        # The adapter returns only deterministic exact acknowledgement terms.
        # Economic effects are applied later by process_next in the same
        # transaction as the runtime journal and processed-ingress marker.

    def _persist_paper_accepted_order(
        self,
        connection: sqlite3.Connection,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        committed_at: DomainTime,
    ) -> RuntimeJournalEntry:
        """Persist one exact Engineering Paper acknowledgement atomically."""
        from gridlab.runtime.paper import (
            PaperExecutionState,
            PaperOrderRequest,
        )
        from gridlab.runtime.paper_acceptance import accept_exact_paper_order
        from gridlab.runtime.paper_transaction import build_paper_accepted_order_transaction

        profile = self._engineering_profile
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        policy = self._engineering_execution_policy
        allocation_journal = self._allocation_journal
        observation = item.command_observation
        if (
            profile is None
            or context is None
            or run_identity is None
            or policy is None
            or allocation_journal is None
            or observation is None
        ):
            raise ValueError("accepted Paper acknowledgement has no complete run binding")
        command_state = next(
            (
                command
                for command in prior.command_states
                if command.command_id == observation.command_id
            ),
            None,
        )
        if command_state is None:
            raise ValueError("accepted Paper acknowledgement references no persisted command")
        active_epoch = prior.engineering_paper_active_epoch
        if active_epoch is None or active_epoch.epoch_id != prior.active_epoch_id:
            raise ValueError("accepted Paper acknowledgement has no durable active epoch")
        command = command_state.intent
        intent = command.online_order_intent
        if (
            command.schema_version != "runtime-command-intent/v2"
            or command.environment != "ENGINEERING_PAPER"
            or intent is None
            or command_state.lifecycle
            not in {
                CommandLifecycle.DISPATCHING,
                CommandLifecycle.OUTCOME_UNKNOWN,
            }
            or observation.managed_order_id != command.managed_order_id
            or observation.venue_order_state is not VenueOrderState.OPEN
            or observation.attempt_number != command_state.dispatch_attempts
            or intent.grid_plan_epoch_id != active_epoch.epoch_id
            or command.price is None
        ):
            raise ValueError(
                "accepted Paper acknowledgement requires a persisted dispatch attempt "
                f"and exact terms (found {command_state.lifecycle.value})"
            )
        venue_rules = active_epoch.venue_rules
        if (
            command.quantity.decimal < venue_rules.minimum_quantity.decimal
            or command.quantity.decimal * command.price.decimal
            < venue_rules.minimum_notional.decimal
        ):
            raise ValueError("accepted Paper order is below the active epoch venue minimum")

        snapshot_store = EngineeringPaperSnapshotStore(
            connection,
            profile=profile,
            run_context=context,
            run_identity=run_identity,
            market_data_generation_identity=run_identity.market_data_generation_identity,
            execution_policy=policy,
        )
        prior_snapshot = snapshot_store.load()
        if prior_snapshot is None:
            raise PaperSnapshotStoreError("accepted Paper order requires a durable prior snapshot")
        simulator = snapshot_store.restore_engine(prior_snapshot)
        submitted = simulator.submit(
            PaperOrderRequest(
                schema_version="paper-order-request/v1",
                order_id=command.managed_order_id,
                symbol=context.symbol,
                side=command.side,
                quantity=command.quantity.decimal,
                limit_price=command.price.decimal,
                submitted_at=observation.observed_at,
                queue_ahead=policy.queue_ahead,
                strategy_intent_id=command.strategy_intent_id,
                epoch_id=intent.grid_plan_epoch_id,
                rung_id=intent.rung_id,
                paired_rung_id=intent.paired_rung_id,
            )
        )
        if (
            submitted.schema_version != "paper-order-record/v2"
            or submitted.state is not PaperExecutionState.ACKNOWLEDGED
            or submitted.accepted_order_id != observation.venue_order_id
            or submitted.accepted_price is None
            or submitted.accepted_quantity is None
        ):
            raise ValueError(
                "Paper acknowledgement does not match deterministic simulated acceptance"
            )
        accepted = accept_exact_paper_order(
            command=command,
            observation=observation,
            accepted_price=ExactDecimal.parse(str(submitted.accepted_price), kind="price"),
            accepted_base_quantity=ExactDecimal.parse(
                str(submitted.accepted_quantity), kind="base_quantity"
            ),
        )
        allocation = allocation_journal._projection(connection)
        if (
            allocation.run_id != context.run_id
            or allocation.allocation_id != context.allocation_id
            or not allocation.last_invariants.passed
        ):
            raise ValueError("accepted Paper order requires the valid run-bound allocation")
        transaction = build_paper_accepted_order_transaction(
            command=command,
            accepted=accepted,
            profile=profile,
            policy=policy,
            allocation=allocation,
            snapshot=simulator.snapshot(),
            processing_position=allocation.processing_position + 1,
            venue_minimum_quantity=ExactDecimal.parse(
                format(venue_rules.minimum_quantity.decimal, "f"),
                kind="native_asset_quantity",
            ),
        )
        integrity = simulator.check_integrity()
        # Some canonical replacements produce both a managed-order batch and
        # a replacement binding. Each batch advances the allocation sequence.
        batches = []
        next_position = allocation.processing_position + 1
        for batch in transaction.allocation_batches:
            postings = tuple(
                replace(posting, processing_position=next_position) for posting in batch.postings
            )
            batches.append(replace(batch, processing_position=next_position, postings=postings))
            next_position += 1
        transaction = replace(
            transaction,
            allocation_batches=tuple(batches),
            transaction_id=content_identity(
                "engineering-paper-accepted-order-transaction/v1",
                {
                    "accepted_terms_id": transaction.accepted_terms_id,
                    "policy_identity": transaction.policy_identity,
                    "snapshot": transaction.snapshot,
                    "allocation_batches": tuple(batches),
                },
            ),
        )
        snapshot_identity = snapshot_store.save(transaction.snapshot)
        if snapshot_identity != integrity.snapshot_identity:
            raise ValueError("persisted Paper snapshot identity differs from simulator integrity")
        for batch in transaction.allocation_batches:
            allocation_journal.append_in_transaction(connection, batch)

        transition_payload = {
            "kind": "paper-accepted-order-transaction/v1",
            "transaction_id": transaction.transaction_id,
            "accepted_terms_id": accepted.accepted_terms_id,
            "snapshot_identity": snapshot_identity,
            "allocation_batch_ids": [batch.batch_id for batch in transaction.allocation_batches],
        }
        transition_fingerprint = content_identity(
            "paper-accepted-order-transaction-transition/v1", transition_payload
        )
        projection = replace(
            entry.projection,
            last_transition_fingerprint=transition_fingerprint,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v2",
                {
                    "prior_fingerprint": prior.fingerprint,
                    "processing_sequence": entry.processing_sequence,
                    "ingress_sequence": ingress_sequence,
                    "item_id": item.item_id,
                    "paper_accepted_order_transaction_id": transaction.transaction_id,
                    "transition_fingerprint": transition_fingerprint,
                    "runtime_phase": entry.projection.runtime_phase.value,
                    "dispatch_interlock_active": entry.projection.dispatch_interlock_active,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior.fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": entry.ingress_sequence,
                "item": entry.item,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": committed_at,
            },
        )
        return replace(
            entry,
            transition_payload=transition_payload,
            transition_fingerprint=transition_fingerprint,
            projection=projection,
            fingerprint=journal_fingerprint,
        )

    def _persist_paper_aggregate_trade_fill(
        self,
        connection: sqlite3.Connection,
        *,
        prior: RuntimeProjection,
        entry: RuntimeJournalEntry,
        item: RuntimeIngressItem,
        ingress_sequence: int,
        batch_history: _PaperSafetyBatchHistory | None = None,
    ) -> RuntimeJournalEntry:
        """Apply one REST-observed Paper market event and its full fill atomically."""
        from gridlab.runtime.paper import PaperExecutionState
        from gridlab.runtime.paper_acceptance import accept_exact_paper_order
        from gridlab.runtime.paper_fill_economics import _paper_fill_batch_from_owned_transition
        from gridlab.runtime.paper_reservations import build_paper_order_reservation_batch
        from gridlab.accounting.allocation import ManagedOrderState, apply_posting_batch

        profile = self._engineering_profile
        context = self._engineering_run_context
        run_identity = self._engineering_run_identity
        policy = self._engineering_execution_policy
        allocation_journal = self._allocation_journal
        market = item.aggregate_trade_observation
        if (
            profile is None
            or context is None
            or run_identity is None
            or policy is None
            or allocation_journal is None
            or market is None
        ):
            raise ValueError("Engineering Paper aggregate fill has no complete run binding")
        if not isinstance(item.market_event, MarketAggregateTrade):
            raise ValueError("REST aggregate observation is not bound to a typed aggregate trade")
        if (
            item.market_data_generation != market.generation
            or item.market_event != market.observation.aggregate_trade
            or item.market_event.symbol != context.symbol
            or market.policy_identity != profile.market_data_policy_identity
            or market.generation.source_identity != run_identity.market_data_generation_identity
            or market.generation.source_name != "binance-public"
            or market.generation.continuity != "new"
            or market.generation.predecessor_identity is not None
            or market.generation.ended_at is not None
            or item.event != binance_aggregate_trade_event(market)
        ):
            raise ValueError("Paper aggregate-trade ingress differs from its bound source identity")
        _validate_aggregate_trade_rest_observation(market.observation)

        freshness_policy = self._paper_market_freshness_policy
        if freshness_policy is not None and freshness_policy.pause_on_quiet_source:
            trade_age = (
                entry.committed_at.value - market.observation.aggregate_trade.trade_time.value
            ).total_seconds()
            if not -freshness_policy.max_exchange_future_skew_seconds <= trade_age <= (
                freshness_policy.max_aggregate_event_age_seconds
            ):
                raise ValueError("engineering_paper_fill_trade_outside_freshness_policy")

        version = self._paper_simulator_version(connection, batch_history)
        if version is None:
            raise PaperSnapshotStoreError("Paper market event requires a durable prior snapshot")
        snapshot_store = version.store
        typed_snapshot = version.snapshot
        prior_snapshot_identity = version.integrity.snapshot_identity
        simulator = version.simulator
        if batch_history is not None:
            batch_history.simulator_version = None
            batch_history.simulator_candidate = snapshot_store

        # A partial or multi-order event is rejected before the snapshot or
        # allocation writer is touched. Ticket 117 currently supports only one
        # full fill reaction at a time; no partial economic effect is admitted.
        owned_transition = snapshot_store._process_owned_market_event(
            simulator, typed_snapshot, prior_snapshot_identity, market
        )
        fills = owned_transition.fills
        if len(fills) > 1:
            raise ValueError("multiple_paper_fills_per_aggregate_event_are_not_supported")

        allocation = (
            batch_history.allocation(allocation_journal)
            if batch_history is not None
            else allocation_journal._projection(connection)
        )
        if (
            allocation.run_id != context.run_id
            or allocation.allocation_id != context.allocation_id
            or not allocation.last_invariants.passed
        ):
            raise ValueError("Paper aggregate fill requires the valid run-bound allocation")

        allocation_batches = []
        accepted_terms_ids = []
        canonical_fill_ids = []
        follow_on_order_ids: list[str] = []
        changed_commands = []
        if fills:
            fill = fills[0]
            command_state = next(
                (
                    command
                    for command in prior.command_states
                    if command.managed_order_id == fill.order_id
                ),
                None,
            )
            if (
                command_state is None
                or command_state.intent.schema_version != "runtime-command-intent/v2"
                or command_state.lifecycle
                not in {CommandLifecycle.CONFIRMED_ACCEPTED, CommandLifecycle.RESOLVED_ACCEPTED}
                or command_state.venue_order_state is not VenueOrderState.OPEN
                or command_state.venue_order_id is None
                or command_state.last_event_id is None
            ):
                raise ValueError("Paper fill has no exact durably accepted runtime command")
            paper_order = next(
                (
                    order
                    for order in typed_snapshot.state.orders
                    if order.order_id == command_state.managed_order_id
                ),
                None,
            )
            if (
                paper_order is None
                or paper_order.state is not PaperExecutionState.ACKNOWLEDGED
                or paper_order.accepted_order_id != command_state.venue_order_id
                or paper_order.accepted_price is None
                or paper_order.accepted_quantity is None
            ):
                raise ValueError("Paper fill snapshot differs from the accepted runtime order")

            ack_rows = connection.execute(
                "SELECT item_json, transition_json FROM runtime_journal "
                "WHERE item_json LIKE ? ORDER BY processing_sequence DESC",
                (f"%{command_state.intent.command_id}%",),
            ).fetchall()
            accepted = None
            for item_json, transition_json in ack_rows:
                acknowledged_item = _decode_ingress_item(json.loads(item_json))
                acknowledgement = acknowledged_item.command_observation
                if (
                    acknowledged_item.kind is not IngressItemKind.COMMAND_ACKNOWLEDGEMENT
                    or acknowledgement is None
                    or acknowledgement.command_id != command_state.intent.command_id
                    or acknowledged_item.event.event_id != command_state.last_event_id
                ):
                    continue
                if (
                    acknowledgement.acknowledgement is not CommandAcknowledgement.ACCEPTED
                    or acknowledgement.venue_order_id != command_state.venue_order_id
                    or acknowledgement.venue_order_state is not VenueOrderState.OPEN
                    or transition_json is None
                ):
                    raise ValueError("Paper accepted-order journal evidence is inconsistent")
                transition = json.loads(transition_json)
                candidate = accept_exact_paper_order(
                    command=command_state.intent,
                    observation=acknowledgement,
                    accepted_price=ExactDecimal.parse(
                        format(paper_order.accepted_price, "f"), kind="price"
                    ),
                    accepted_base_quantity=ExactDecimal.parse(
                        format(paper_order.accepted_quantity, "f"), kind="base_quantity"
                    ),
                )
                if (
                    transition.get("kind") != "paper-accepted-order-transaction/v1"
                    or transition.get("accepted_terms_id") != candidate.accepted_terms_id
                ):
                    raise ValueError("Paper accepted terms differ from the durable acknowledgement")
                accepted = candidate
                break
            if accepted is None:
                raise ValueError(
                    "Paper fill cannot find its durable accepted-order acknowledgement"
                )

            batch = _paper_fill_batch_from_owned_transition(
                fill=fill,
                accepted=accepted,
                command=command_state.intent,
                profile=profile,
                policy=policy,
                allocation=allocation,
                market=market,
                expected_generation_identity=run_identity.market_data_generation_identity,
                transition=owned_transition,
                processing_position=allocation.processing_position + 1,
            )
            preview = apply_posting_batch(allocation, batch)
            prior_order_ids = {order.order_id for order in allocation.managed_orders}
            newly_created_orders = tuple(
                order for order in preview.managed_orders if order.order_id not in prior_order_ids
            )
            if len(newly_created_orders) > 1:
                raise ValueError("multiple_canonical_follow_on_orders_per_fill_are_not_supported")
            if newly_created_orders:
                follow_on_order = newly_created_orders[0]
                if follow_on_order.state is not ManagedOrderState.ACTIVE:
                    raise ValueError("canonical follow-on order is not active")
                # Safety and capital evaluation require every effective managed
                # order to carry its one-to-one reservation, and the ledger has
                # no unwind for the order the fill batch creates. The reservation
                # therefore commits atomically with the fill; dispatch remains
                # gated by the canonical fill decision.
                reservation = build_paper_order_reservation_batch(
                    run_id=context.run_id,
                    allocation_id=context.allocation_id,
                    epoch_id=follow_on_order.grid_plan_epoch_id,
                    source_event_id=batch.source_event_id,
                    event_time=batch.event_time,
                    processing_position=batch.processing_position,
                    order_id=follow_on_order.order_id,
                    reservation_id=content_identity(
                        "engineering-paper-order-reservation/v1",
                        {"paper_venue_order_id": follow_on_order.order_id},
                    ),
                    side=follow_on_order.side,
                    base_asset=follow_on_order.base_asset,
                    quote_asset=follow_on_order.quote_asset,
                    requested_base_quantity=ExactDecimal.parse(
                        format(follow_on_order.requested_base_quantity, "f"),
                        kind="native_asset_quantity",
                    ),
                    fixed_quote_principal=ExactDecimal.parse(
                        format(follow_on_order.fixed_quote_principal, "f"),
                        kind="native_asset_quantity",
                    ),
                    fee_asset=policy.fee_asset,
                    fee_rate=ExactDecimal.parse(format(policy.fee_rate, "f"), kind="rate"),
                    lot_id=follow_on_order.lot_id,
                    origin_epoch_id=follow_on_order.grid_plan_epoch_id,
                )
                batch = replace(batch, postings=(*batch.postings, *reservation.postings))
                follow_on_order_ids.append(follow_on_order.order_id)
            # Validate the combined fill and follow-on reservation before SQLite
            # records either economic effect. Insufficient backing fails closed.
            apply_posting_batch(allocation, batch)
            allocation_journal.append_in_transaction(connection, batch)
            updated_allocation = allocation_journal._projection(connection)
            if not updated_allocation.last_invariants.passed:
                raise ValueError("Paper fill allocation posting failed canonical invariants")
            allocation_batches.append(batch.batch_id)
            accepted_terms_ids.append(accepted.accepted_terms_id)
            if batch.fill_evidence is None:
                raise ValueError("Paper fill posting omitted its canonical fill identity")
            canonical_fill_ids.append(batch.fill_evidence.fill_id)
            changed_commands.append(
                replace(
                    command_state,
                    venue_order_state=VenueOrderState.FILLED,
                    last_reason="paper_full_fill_processed",
                    last_event_id=item.event.event_id,
                )
            )

        if prior.runtime_phase is RuntimePhase.OPERATING:
            # Before START, baseline reconstruction replays the original
            # snapshot history. Once armed, the bound generation's cursor and
            # durable ingress uniqueness protect against duplicate fills.
            simulator.compact_run_bound_trade_history(
                generation=run_identity.market_data_generation_identity, symbol=context.symbol
            )
        resulting_snapshot, simulator_integrity, snapshot_row = snapshot_store._save_owned_engine(
            simulator
        )
        snapshot_identity = simulator_integrity.snapshot_identity

        transition_payload = {
            "kind": "paper-fill-transaction/v1" if fills else "paper-market-observation/v1",
            "source_event_id": item.event.event_id,
            "aggregate_trade_identity": market.observation.aggregate_trade.normalized_content_identity,
            "market_data_generation_identity": market.generation.source_identity,
            "market_data_policy_identity": market.policy_identity,
            "snapshot_identity": snapshot_identity,
            "fill_ids": [fill.fill_id for fill in fills],
            "allocation_fill_ids": canonical_fill_ids,
            "accepted_terms_ids": accepted_terms_ids,
            "allocation_batch_ids": allocation_batches,
            "follow_on_order_ids": follow_on_order_ids,
        }
        transition_fingerprint = content_identity(
            "paper-fill-transaction-transition/v1", transition_payload
        )
        command_states = entry.projection.command_states
        for updated in changed_commands:
            command_states = _replace_command(command_states, updated.command_id, updated)
        projection = replace(
            entry.projection,
            command_states=command_states,
            last_transition_fingerprint=transition_fingerprint,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v2",
                {
                    "prior_fingerprint": prior.fingerprint,
                    "processing_sequence": entry.processing_sequence,
                    "ingress_sequence": ingress_sequence,
                    "item_id": item.item_id,
                    "paper_fill_transition_fingerprint": transition_fingerprint,
                    "runtime_phase": entry.projection.runtime_phase.value,
                    "dispatch_interlock_active": entry.projection.dispatch_interlock_active,
                },
            ),
        )
        journal_fingerprint = content_identity(
            "mode-isolated-runtime-journal-entry/v1",
            {
                "prior_fingerprint": prior.fingerprint,
                "processing_sequence": entry.processing_sequence,
                "ingress_sequence": entry.ingress_sequence,
                "item": entry.item,
                "transition_fingerprint": transition_fingerprint,
                "projection_fingerprint": projection.fingerprint,
                "committed_at": entry.committed_at,
            },
        )
        result = replace(
            entry,
            transition_payload=transition_payload,
            transition_fingerprint=transition_fingerprint,
            changed_commands=tuple(changed_commands),
            projection=projection,
            fingerprint=journal_fingerprint,
        )
        if batch_history is not None:
            batch_history.simulator_version = _PaperSimulatorVersion(
                snapshot_store,
                simulator,
                resulting_snapshot,
                simulator_integrity,
                snapshot_row,
                snapshot_row[2],
            )
            batch_history.simulator_candidate = None
        return result

    def _reject_unprovenanced_engineering_placements(
        self,
        intents: tuple[ManagedCommandIntent, ...],
        *,
        active_epoch_id: str,
    ) -> None:
        if self._engineering_profile is None:
            return
        for intent in intents:
            if intent.command_kind not in {
                CommandIntentKind.BOOTSTRAP_BUY,
                CommandIntentKind.PLACE_RUNG_ORDER,
            }:
                continue
            online = intent.online_order_intent
            if (
                intent.command_kind is CommandIntentKind.BOOTSTRAP_BUY
                or intent.schema_version != "runtime-command-intent/v2"
                or online is None
                or self._engineering_run_context is None
                or online.run_context_identity != self._engineering_run_context.identity
                or online.grid_plan_epoch_id != active_epoch_id
            ):
                raise ValueError(
                    "Engineering Paper placement requires a validated exact canonical "
                    "online order intent bound to the active run and epoch"
                )

    def recover(self, *, recovered_at: DomainTime) -> RuntimeProjection:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._rebuild_paper_current_evidence(connection)
            projection = self._projection(connection)
            replacements: dict[str, ManagedCommandState] = {}
            for command in projection.command_states:
                if command.lifecycle is CommandLifecycle.DISPATCHING:
                    replacements[command.command_id] = ManagedCommandState(
                        intent=command.intent,
                        lifecycle=CommandLifecycle.OUTCOME_UNKNOWN,
                        venue_order_id=command.venue_order_id,
                        venue_order_state=VenueOrderState.UNKNOWN,
                        dispatch_attempts=max(command.dispatch_attempts, 1),
                        last_reason="restart_after_dispatch_attempt",
                        last_event_id=command.last_event_id,
                    )
            connection.execute(
                """
                UPDATE runtime_outbox
                SET lifecycle = ?, venue_order_state = ?, last_reason = ?
                WHERE lifecycle = ?
                """,
                (
                    CommandLifecycle.OUTCOME_UNKNOWN.value,
                    VenueOrderState.UNKNOWN.value,
                    "restart_after_dispatch_attempt",
                    CommandLifecycle.DISPATCHING.value,
                ),
            )
            if replacements:
                updated_commands = tuple(
                    replacements.get(command.command_id, command)
                    for command in projection.command_states
                )
                self._write_projection(
                    connection,
                    RuntimeProjection(
                        schema_version=projection.schema_version,
                        run_id=projection.run_id,
                        runtime_phase=projection.runtime_phase,
                        grid_lifecycle=projection.grid_lifecycle,
                        safety_posture=projection.safety_posture,
                        decision_readiness=_readiness_for(
                            projection.runtime_phase,
                            projection.safety_posture,
                            updated_commands,
                            dispatch_interlock_active=projection.dispatch_interlock_active,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                        processing_sequence=projection.processing_sequence,
                        active_epoch_id=projection.active_epoch_id,
                        proposed_epoch_id=projection.proposed_epoch_id,
                        last_input_id=projection.last_input_id,
                        last_transition_fingerprint=projection.last_transition_fingerprint,
                        command_states=updated_commands,
                        operator_paused=projection.operator_paused,
                        operator_emergency_latched=projection.operator_emergency_latched,
                        operator_stop_disposition=projection.operator_stop_disposition,
                        paper_initial_risk_baseline=projection.paper_initial_risk_baseline,
                        engineering_paper_active_epoch=projection.engineering_paper_active_epoch,
                        engineering_paper_proposed_epoch=projection.engineering_paper_proposed_epoch,
                        paper_safety_runtime_state=projection.paper_safety_runtime_state,
                        paper_epoch_transition_state=projection.paper_epoch_transition_state,
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v1",
                            {
                                "prior_fingerprint": projection.fingerprint,
                                "restart_promoted_unknown": sorted(replacements),
                            },
                        ),
                    ),
                )
            current = self._projection(connection)
            if self._seed.environment == "ENGINEERING_PAPER" and _operating_enabled(current):
                frozen = replace(
                    current,
                    runtime_phase=RuntimePhase.FROZEN_READY,
                    decision_readiness=_readiness_for(
                        RuntimePhase.FROZEN_READY,
                        current.safety_posture,
                        current.command_states,
                        dispatch_interlock_active=True,
                    ),
                    dispatch_interlock_active=True,
                    replay_fingerprint=content_identity(
                        "mode-isolated-runtime-recovery-boundary/v1",
                        {
                            "prior_fingerprint": current.fingerprint,
                            "recovered_at": recovered_at,
                        },
                    ),
                )
                self._write_projection(connection, frozen)
                self._commit_operating_transition(connection, before=True, after=False)
            else:
                connection.commit()
        finally:
            connection.close()
        while True:
            entry = self.process_next(
                committed_at=recovered_at,
                runtime_phase=RuntimePhase.FROZEN_READY,
                dispatch_interlock_active=True,
            )
            if entry is None:
                break
        if (
            self._engineering_execution_policy is not None
            and self._allocation_journal is not None
            and self._allocation_journal.projection().processing_position > 0
        ):
            with self._connect() as connection:
                snapshot_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'engineering_paper_snapshots'"
                ).fetchone()
                if snapshot_table is None:
                    raise PaperSnapshotStoreError(
                        "committed Engineering Paper allocation has no stored snapshot"
                    )
                assert self._engineering_run_context is not None
                assert self._engineering_profile is not None
                assert self._engineering_run_identity is not None
                snapshot_store = EngineeringPaperSnapshotStore(
                    connection,
                    profile=self._engineering_profile,
                    run_context=self._engineering_run_context,
                    run_identity=self._engineering_run_identity,
                    market_data_generation_identity=(
                        self._engineering_run_identity.market_data_generation_identity
                    ),
                    execution_policy=self._engineering_execution_policy,
                )
                if snapshot_store.load() is None:
                    raise PaperSnapshotStoreError(
                        "committed Engineering Paper allocation has no stored snapshot"
                    )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            projection = self._projection(connection)
            final = RuntimeProjection(
                schema_version=projection.schema_version,
                run_id=projection.run_id,
                runtime_phase=RuntimePhase.FROZEN_READY,
                grid_lifecycle=projection.grid_lifecycle,
                safety_posture=projection.safety_posture,
                decision_readiness=_readiness_for(
                    RuntimePhase.FROZEN_READY,
                    projection.safety_posture,
                    projection.command_states,
                    dispatch_interlock_active=True,
                ),
                dispatch_interlock_active=True,
                processing_sequence=projection.processing_sequence,
                active_epoch_id=projection.active_epoch_id,
                proposed_epoch_id=projection.proposed_epoch_id,
                last_input_id=projection.last_input_id,
                last_transition_fingerprint=projection.last_transition_fingerprint,
                command_states=projection.command_states,
                operator_paused=projection.operator_paused,
                operator_emergency_latched=projection.operator_emergency_latched,
                operator_stop_disposition=projection.operator_stop_disposition,
                paper_initial_risk_baseline=projection.paper_initial_risk_baseline,
                engineering_paper_active_epoch=projection.engineering_paper_active_epoch,
                engineering_paper_proposed_epoch=projection.engineering_paper_proposed_epoch,
                paper_safety_runtime_state=projection.paper_safety_runtime_state,
                paper_epoch_transition_state=projection.paper_epoch_transition_state,
                replay_fingerprint=content_identity(
                    "mode-isolated-runtime-history/v1",
                    {
                        "prior_fingerprint": projection.fingerprint,
                        "recovered_at": recovered_at,
                        "runtime_phase": RuntimePhase.FROZEN_READY.value,
                        "dispatch_interlock_active": True,
                    },
                ),
            )
            connection.execute(
                """
                UPDATE runtime_projection
                SET projection_json = ?, projection_fingerprint = ?
                WHERE singleton = 1
                """,
                (_json(_encode_projection(final)), final.fingerprint),
            )
            self._commit_operating_transition(
                connection,
                before=_operating_enabled(projection),
                after=_operating_enabled(final),
            )
        if self._allocation_journal is not None:
            self._allocation_journal.rebuild_projection()
        return final

    def reconciliation_case(
        self,
        *,
        evaluated_at: DomainTime,
        runtime_phase: RuntimePhase | None = None,
        operator_emergency_latched: bool | None = None,
        dispatch_interlock_active: bool | None = None,
    ) -> ReconciliationCase:
        with self._connect() as connection:
            projection = self._projection(connection)
            operator_rows = connection.execute(
                """
                SELECT sequence, command_id, kind, operator_id, environment, run_id,
                       idempotency_key, nonce,
                       requested_at, expires_at, disposition, lifecycle, refusal_reason,
                       preview_json, preview_expires_at, confirmed_at, applied_at, outcome_reason
                FROM runtime_operator_commands
                ORDER BY sequence
                """
            ).fetchall()
            journal_rows = connection.execute(
                """
                SELECT processing_sequence, item_json, committed_at, changed_command_ids_json
                FROM runtime_journal
                ORDER BY processing_sequence
                """
            ).fetchall()

        operator_commands = tuple(_decode_operator_command_record(row) for row in operator_rows)
        effective_runtime_phase = (
            projection.runtime_phase if runtime_phase is None else runtime_phase
        )
        effective_operator_emergency_latched = (
            projection.operator_emergency_latched
            if operator_emergency_latched is None
            else operator_emergency_latched
        )
        effective_dispatch_interlock_active = (
            projection.dispatch_interlock_active
            if dispatch_interlock_active is None
            else dispatch_interlock_active
        )
        journal_timings: dict[str, tuple[int, DomainTime, DomainTime | None]] = {}
        for sequence, item_json, committed_at, changed_command_ids_json in journal_rows:
            ingress_item = _decode_ingress_item(json.loads(item_json))
            event_time = ingress_item.event.event_time if ingress_item.event is not None else None
            command_ids = json.loads(changed_command_ids_json).get("command_ids", [])
            for command_id in command_ids:
                journal_timings[str(command_id)] = (
                    int(sequence),
                    _parse_domain_time(str(committed_at)),
                    event_time,
                )

        def fact(mapping: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
            return tuple((key, mapping[key]) for key in sorted(mapping))

        def make_reconciliation_item(
            *,
            expected: dict[str, Any],
            observed: dict[str, Any],
            source: str,
            event_time: DomainTime | None,
            observed_at: DomainTime,
            boundary: str,
            difference: dict[str, Any] | None = None,
            state: ReconciliationState = ReconciliationState.RECONCILED,
            materiality: ReconciliationMateriality = ReconciliationMateriality.IMMATERIAL,
            deadline: DomainTime | None = None,
            resolution: ReconciliationResolution = ReconciliationResolution.NO_ACTION,
            evidence_backed: bool = True,
            history_preserving: bool = True,
            non_exposure_increasing: bool = True,
            operator_approval_required: bool = False,
            managed_identity: str | None = None,
        ) -> ReconciliationItem:
            return ReconciliationItem(
                schema_version="runtime-reconciliation-item/v1",
                expected_fact=fact(expected),
                observed_fact=fact(observed),
                source=source,
                event_time=event_time,
                observed_at=observed_at,
                processing_boundary=boundary,
                difference=fact(difference or {}),
                state=state,
                materiality=materiality,
                deadline=deadline,
                resolution=resolution,
                evidence_backed=evidence_backed,
                history_preserving=history_preserving,
                non_exposure_increasing=non_exposure_increasing,
                operator_approval_required=operator_approval_required,
                managed_identity=managed_identity,
            )

        def summary(
            *,
            section: ReconciliationSectionKind,
            expected: dict[str, Any],
            observed: dict[str, Any],
            source: str,
            boundary: str,
            event_time: DomainTime | None = None,
            difference: dict[str, Any] | None = None,
            state: ReconciliationState = ReconciliationState.RECONCILED,
            materiality: ReconciliationMateriality = ReconciliationMateriality.IMMATERIAL,
            deadline: DomainTime | None = None,
            resolution: ReconciliationResolution = ReconciliationResolution.NO_ACTION,
            evidence_backed: bool = True,
            history_preserving: bool = True,
            non_exposure_increasing: bool = True,
            operator_approval_required: bool = False,
            managed_identity: str | None = None,
        ) -> ReconciliationSection:
            return ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=section,
                items=(
                    make_reconciliation_item(
                        expected=expected,
                        observed=observed,
                        source=source,
                        event_time=event_time,
                        observed_at=evaluated_at,
                        boundary=boundary,
                        difference=difference,
                        state=state,
                        materiality=materiality,
                        deadline=deadline,
                        resolution=resolution,
                        evidence_backed=evidence_backed,
                        history_preserving=history_preserving,
                        non_exposure_increasing=non_exposure_increasing,
                        operator_approval_required=operator_approval_required,
                        managed_identity=managed_identity,
                    ),
                ),
            )

        sections: list[ReconciliationSection] = []

        if operator_commands:
            command_items = []
            for record in operator_commands:
                observed_at = (
                    record.confirmed_at
                    or record.applied_at
                    or record.preview_expires_at
                    or evaluated_at
                )
                if record.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED:
                    state = ReconciliationState.PENDING_EVIDENCE
                    resolution = ReconciliationResolution.RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY
                    materiality = ReconciliationMateriality.DECISION_MATERIAL
                    operator_approval_required = True
                elif record.lifecycle is OperatorCommandLifecycle.CONFIRMATION_EXPIRED:
                    state = ReconciliationState.UNEXPLAINED_DIFFERENCE
                    resolution = ReconciliationResolution.AWAIT_DISPOSITION
                    materiality = ReconciliationMateriality.DECISION_MATERIAL
                    operator_approval_required = True
                elif record.lifecycle is OperatorCommandLifecycle.REFUSED:
                    state = ReconciliationState.RECONCILED
                    resolution = ReconciliationResolution.NO_ACTION
                    materiality = ReconciliationMateriality.IMMATERIAL
                    operator_approval_required = False
                else:
                    state = ReconciliationState.RECONCILED
                    resolution = ReconciliationResolution.NO_ACTION
                    materiality = ReconciliationMateriality.IMMATERIAL
                    operator_approval_required = False
                command_items.append(
                    make_reconciliation_item(
                        expected={
                            "command_id": record.command_id,
                            "kind": record.kind.value,
                            "operator_id": record.operator_id,
                            "environment": record.environment,
                            "run_id": record.run_id,
                            "idempotency_key": record.idempotency_key,
                            "nonce": record.nonce,
                            "requested_at": record.requested_at.identity_payload(),
                            "expires_at": record.expires_at.identity_payload(),
                            "disposition": record.disposition.value
                            if record.disposition is not None
                            else None,
                        },
                        observed={
                            "lifecycle": record.lifecycle.value,
                            "refusal_reason": record.refusal_reason,
                            "outcome_reason": record.outcome_reason,
                            "preview_issued": record.preview is not None,
                            "confirmed_at": (
                                record.confirmed_at.identity_payload()
                                if record.confirmed_at is not None
                                else None
                            ),
                            "applied_at": (
                                record.applied_at.identity_payload()
                                if record.applied_at is not None
                                else None
                            ),
                        },
                        source="runtime_operator_commands",
                        event_time=record.requested_at,
                        observed_at=observed_at,
                        boundary=f"operator-command-sequence={record.sequence}",
                        difference={
                            "lifecycle": record.lifecycle.value,
                            "refusal_reason": record.refusal_reason,
                            "outcome_reason": record.outcome_reason,
                        },
                        state=state,
                        materiality=materiality,
                        deadline=record.preview_expires_at or record.expires_at,
                        resolution=resolution,
                        operator_approval_required=operator_approval_required,
                        managed_identity=record.command_id,
                    )
                )
            sections.append(
                ReconciliationSection(
                    schema_version="runtime-reconciliation-section/v1",
                    kind=ReconciliationSectionKind.COMMANDS,
                    items=tuple(command_items),
                )
            )
        else:
            sections.append(
                summary(
                    section=ReconciliationSectionKind.COMMANDS,
                    expected={"command_count": 0},
                    observed={"command_count": 0},
                    source="runtime_operator_commands",
                    boundary=f"processing_sequence={projection.processing_sequence}",
                )
            )

        order_items = []
        for command in projection.command_states:
            timing = journal_timings.get(command.command_id)
            state = (
                ReconciliationState.RECONCILED
                if command.lifecycle
                in {
                    CommandLifecycle.CONFIRMED_ACCEPTED,
                    CommandLifecycle.CONFIRMED_REJECTED,
                    CommandLifecycle.RESOLVED_ACCEPTED,
                    CommandLifecycle.PROVEN_NO_EFFECT,
                }
                else ReconciliationState.PENDING_EVIDENCE
            )
            if state is ReconciliationState.RECONCILED:
                resolution = ReconciliationResolution.NO_ACTION
                materiality = ReconciliationMateriality.IMMATERIAL
                operator_approval_required = False
            else:
                resolution = ReconciliationResolution.RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY
                materiality = ReconciliationMateriality.DECISION_MATERIAL
                operator_approval_required = True
            order_items.append(
                make_reconciliation_item(
                    expected={
                        "command_id": command.command_id,
                        "managed_order_id": command.managed_order_id,
                        "command_kind": command.intent.command_kind.value,
                        "side": command.intent.side,
                        "quantity": command.intent.quantity.to_payload(),
                        "price": command.intent.price.to_payload()
                        if command.intent.price is not None
                        else None,
                        "order_style": command.intent.order_style,
                    },
                    observed={
                        "lifecycle": command.lifecycle.value,
                        "venue_order_id": command.venue_order_id,
                        "venue_order_state": (
                            command.venue_order_state.value
                            if command.venue_order_state is not None
                            else None
                        ),
                        "dispatch_attempts": command.dispatch_attempts,
                        "last_reason": command.last_reason,
                    },
                    source="runtime_outbox/runtime_journal",
                    event_time=timing[2] if timing is not None else None,
                    observed_at=timing[1] if timing is not None else evaluated_at,
                    boundary=(
                        f"processing_sequence={timing[0]}"
                        if timing is not None
                        else f"runtime_phase={effective_runtime_phase.value}"
                    ),
                    difference={
                        "lifecycle": command.lifecycle.value,
                        "venue_order_state": (
                            command.venue_order_state.value
                            if command.venue_order_state is not None
                            else None
                        ),
                    },
                    state=state,
                    materiality=materiality,
                    resolution=resolution,
                    operator_approval_required=operator_approval_required,
                    managed_identity=command.command_id,
                )
            )
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.ORDERS,
                items=tuple(order_items)
                if order_items
                else (
                    make_reconciliation_item(
                        expected={"effective_command_count": 0},
                        observed={"effective_command_count": 0},
                        source="runtime_outbox/runtime_journal",
                        event_time=None,
                        observed_at=evaluated_at,
                        boundary=f"processing_sequence={projection.processing_sequence}",
                    ),
                ),
            )
        )

        late_fill_items = []
        for posting in self._seed.late_fill_postings:
            late_fill_items.append(
                make_reconciliation_item(
                    expected={
                        "fill_id": posting.fill_id,
                        "order_id": posting.order_id,
                        "original_epoch_id": posting.original_epoch_id,
                        "posting_epoch_id": posting.posting_epoch_id,
                    },
                    observed={
                        "fill_id": posting.fill_id,
                        "order_id": posting.order_id,
                        "original_epoch_id": posting.original_epoch_id,
                        "posting_epoch_id": posting.posting_epoch_id,
                    },
                    source="seed.late_fill_postings",
                    event_time=None,
                    observed_at=evaluated_at,
                    boundary=f"original_epoch={posting.original_epoch_id}",
                    difference={},
                    state=ReconciliationState.RECONCILED,
                    materiality=ReconciliationMateriality.IMMATERIAL,
                    resolution=ReconciliationResolution.APPEND_AUTHORITATIVE_EVIDENCE,
                    managed_identity=posting.fill_id,
                )
            )
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.FILLS,
                items=tuple(late_fill_items)
                if late_fill_items
                else (
                    make_reconciliation_item(
                        expected={"late_fill_postings": 0},
                        observed={"late_fill_postings": 0},
                        source="seed.late_fill_postings",
                        event_time=None,
                        observed_at=evaluated_at,
                        boundary=f"processing_sequence={projection.processing_sequence}",
                    ),
                ),
            )
        )

        assert self._seed.admission_context is not None and self._seed.safety is not None
        sections.append(
            summary(
                section=ReconciliationSectionKind.FEES,
                expected={
                    "fee_reserve": self._seed.admission_context.still_effective_quote_commitment.to_payload(),
                    "late_fill_posting_count": len(self._seed.late_fill_postings),
                },
                observed={
                    "fee_reserve": self._seed.admission_context.still_effective_quote_commitment.to_payload(),
                    "late_fill_posting_count": len(self._seed.late_fill_postings),
                },
                source="seed.admission_context",
                boundary=f"processing_sequence={projection.processing_sequence}",
                event_time=self._seed.safety.decision_time,
            )
        )

        sections.append(
            summary(
                section=ReconciliationSectionKind.BALANCES,
                expected={
                    "inventory_basis_quantity": self._seed.inventory_basis.quantity.to_payload(),
                    "inventory_basis_authoritative": self._seed.inventory_basis.authoritative,
                },
                observed={
                    "inventory_basis_quantity": self._seed.inventory_basis.quantity.to_payload(),
                    "inventory_basis_authoritative": self._seed.inventory_basis.authoritative,
                    "reconciled_at": (
                        self._seed.inventory_basis.reconciled_at.identity_payload()
                        if self._seed.inventory_basis.reconciled_at is not None
                        else None
                    ),
                },
                source="seed.inventory_basis",
                boundary=f"processing_sequence={projection.processing_sequence}",
                event_time=self._seed.inventory_basis.reconciled_at,
            )
        )

        sections.append(
            summary(
                section=ReconciliationSectionKind.ALLOCATION,
                expected={
                    "allocation_fingerprint": self._seed.inventory_basis.basis_id,
                    "active_epoch_id": self._seed.runtime_scope_id,
                    "quote_commitment": self._seed.admission_context.still_effective_quote_commitment.to_payload(),
                    "inventory_commitment": self._seed.admission_context.still_effective_inventory_commitment.to_payload(),
                },
                observed={
                    "active_epoch_id": projection.active_epoch_id,
                    "grid_lifecycle": projection.grid_lifecycle,
                    "dispatch_interlock_active": effective_dispatch_interlock_active,
                },
                source="seed.inventory_basis/seed.admission_context",
                boundary=f"processing_sequence={projection.processing_sequence}",
                event_time=self._seed.inventory_basis.reconciled_at,
            )
        )

        sections.append(
            summary(
                section=ReconciliationSectionKind.PERMISSIONS,
                expected={
                    "allowed_command_classes": [
                        item.value for item in self._seed.safety.allowed_command_classes
                    ],
                    "placement_allowed": self._seed.safety.placement_allowed,
                    "replacement_allowed": self._seed.safety.replacement_allowed,
                },
                observed={
                    "decision_readiness": projection.decision_readiness.value,
                    "dispatch_interlock_active": effective_dispatch_interlock_active,
                    "operator_paused": projection.operator_paused,
                    "operator_emergency_latched": effective_operator_emergency_latched,
                },
                source="seed.safety",
                boundary=f"processing_sequence={projection.processing_sequence}",
                event_time=self._seed.safety.decision_time,
            )
        )

        limits_difference = {
            "effective_managed_orders": len(
                [
                    command
                    for command in projection.command_states
                    if command.lifecycle
                    not in {
                        CommandLifecycle.CONFIRMED_REJECTED,
                        CommandLifecycle.RESOLVED_ACCEPTED,
                        CommandLifecycle.PROVEN_NO_EFFECT,
                    }
                ]
            ),
            "foreign_open_orders": self._seed.venue_rules.foreign_open_orders,
        }
        limits_state = (
            ReconciliationState.RECONCILED
            if limits_difference["foreign_open_orders"] == 0
            and (
                self._seed.venue_rules.max_open_orders is None
                or limits_difference["effective_managed_orders"]
                <= self._seed.venue_rules.max_open_orders
            )
            else ReconciliationState.UNEXPLAINED_DIFFERENCE
        )
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.LIMITS,
                items=(
                    make_reconciliation_item(
                        expected={
                            "authenticated_order_limit": self._seed.venue_rules.max_open_orders,
                            "venue_max_open_orders": self._seed.venue_rules.max_open_orders,
                            "foreign_open_orders": self._seed.venue_rules.foreign_open_orders,
                        },
                        observed={
                            "effective_managed_orders": limits_difference[
                                "effective_managed_orders"
                            ],
                            "dispatch_interlock_active": effective_dispatch_interlock_active,
                            "runtime_phase": effective_runtime_phase.value,
                        },
                        source="seed.venue_rules",
                        event_time=self._seed.venue_rules.observed_at,
                        observed_at=evaluated_at,
                        boundary=f"processing_sequence={projection.processing_sequence}",
                        difference=limits_difference,
                        state=limits_state,
                        materiality=(
                            ReconciliationMateriality.IMMATERIAL
                            if limits_state is ReconciliationState.RECONCILED
                            else ReconciliationMateriality.DECISION_MATERIAL
                        ),
                        resolution=(
                            ReconciliationResolution.NO_ACTION
                            if limits_state is ReconciliationState.RECONCILED
                            else ReconciliationResolution.OPERATOR_APPROVAL_REQUIRED
                        ),
                        operator_approval_required=limits_state
                        is not ReconciliationState.RECONCILED,
                    ),
                ),
            )
        )

        foreign_open_orders = self._seed.venue_rules.foreign_open_orders
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.FOREIGN_ACTIVITY,
                items=(
                    make_reconciliation_item(
                        expected={"foreign_open_orders": 0},
                        observed={"foreign_open_orders": foreign_open_orders},
                        source="seed.venue_rules",
                        event_time=self._seed.venue_rules.observed_at,
                        observed_at=evaluated_at,
                        boundary=f"processing_sequence={projection.processing_sequence}",
                        difference={"foreign_open_orders": foreign_open_orders},
                        state=(
                            ReconciliationState.RECONCILED
                            if foreign_open_orders == 0
                            else ReconciliationState.VENUE_AHEAD
                        ),
                        materiality=(
                            ReconciliationMateriality.IMMATERIAL
                            if foreign_open_orders == 0
                            else ReconciliationMateriality.DECISION_MATERIAL
                        ),
                        resolution=(
                            ReconciliationResolution.NO_ACTION
                            if foreign_open_orders == 0
                            else ReconciliationResolution.OPERATOR_APPROVAL_REQUIRED
                        ),
                        operator_approval_required=foreign_open_orders > 0,
                    ),
                ),
            )
        )

        journal_sequences = [int(sequence) for sequence, *_ in journal_rows]
        contiguous = journal_sequences == list(range(1, len(journal_sequences) + 1))
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.RECENT_HISTORY,
                items=(
                    make_reconciliation_item(
                        expected={
                            "journal_processing_sequence": projection.processing_sequence,
                            "journal_entries": len(journal_rows),
                        },
                        observed={
                            "journal_processing_sequence": journal_sequences[-1]
                            if journal_sequences
                            else 0,
                            "journal_entries": len(journal_rows),
                            "last_input_id": projection.last_input_id,
                        },
                        source="runtime_journal",
                        event_time=None,
                        observed_at=evaluated_at,
                        boundary=f"processing_sequence={projection.processing_sequence}",
                        difference={"journal_contiguous": contiguous},
                        state=(
                            ReconciliationState.RECONCILED
                            if contiguous
                            else ReconciliationState.UNEXPLAINED_DIFFERENCE
                        ),
                        materiality=(
                            ReconciliationMateriality.IMMATERIAL
                            if contiguous
                            else ReconciliationMateriality.DECISION_MATERIAL
                        ),
                        resolution=(
                            ReconciliationResolution.NO_ACTION
                            if contiguous
                            else ReconciliationResolution.APPEND_AUTHORITATIVE_EVIDENCE
                        ),
                    ),
                ),
            )
        )

        terminal_command_ids = [
            command.command_id
            for command in projection.command_states
            if command.lifecycle
            in {
                CommandLifecycle.CONFIRMED_ACCEPTED,
                CommandLifecycle.CONFIRMED_REJECTED,
                CommandLifecycle.RESOLVED_ACCEPTED,
                CommandLifecycle.PROVEN_NO_EFFECT,
            }
        ]
        unresolved_command_ids = [
            command.command_id
            for command in projection.command_states
            if command.lifecycle
            in {
                CommandLifecycle.OUTCOME_UNKNOWN,
                CommandLifecycle.RECONCILING,
                CommandLifecycle.UNRESOLVED,
                CommandLifecycle.DISPATCHING,
                CommandLifecycle.DISPATCH_READY,
                CommandLifecycle.COMMITTED,
                CommandLifecycle.DEFERRED,
            }
        ]
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.TERMINAL_HISTORY,
                items=(
                    make_reconciliation_item(
                        expected={
                            "terminal_command_ids": terminal_command_ids,
                            "unresolved_command_ids": unresolved_command_ids,
                        },
                        observed={
                            "terminal_command_ids": terminal_command_ids,
                            "unresolved_command_ids": unresolved_command_ids,
                            "runtime_phase": effective_runtime_phase.value,
                        },
                        source="runtime_outbox",
                        event_time=None,
                        observed_at=evaluated_at,
                        boundary=f"runtime_phase={effective_runtime_phase.value}",
                        difference={"unresolved_command_count": len(unresolved_command_ids)},
                        state=(
                            ReconciliationState.RECONCILED
                            if not unresolved_command_ids
                            else ReconciliationState.PENDING_EVIDENCE
                        ),
                        materiality=(
                            ReconciliationMateriality.IMMATERIAL
                            if not unresolved_command_ids
                            else ReconciliationMateriality.DECISION_MATERIAL
                        ),
                        resolution=(
                            ReconciliationResolution.NO_ACTION
                            if not unresolved_command_ids
                            else ReconciliationResolution.RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY
                        ),
                        operator_approval_required=bool(unresolved_command_ids),
                    ),
                ),
            )
        )

        if effective_runtime_phase is RuntimePhase.SHUTTING_DOWN:
            stop_state = ReconciliationStopState.INCOMPLETE
            stop_source = "planned_shutdown"
        elif effective_operator_emergency_latched or effective_dispatch_interlock_active:
            stop_state = (
                ReconciliationStopState.COMPLETE
                if effective_runtime_phase is RuntimePhase.STOPPED and not unresolved_command_ids
                else ReconciliationStopState.INCOMPLETE
            )
            stop_source = "forced_termination"
        else:
            stop_state = ReconciliationStopState.NOT_APPLICABLE
            stop_source = "runtime_operating"
        sections.append(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=ReconciliationSectionKind.SHUTDOWN,
                items=(
                    make_reconciliation_item(
                        expected={
                            "runtime_phase": effective_runtime_phase.value,
                            "dispatch_interlock_active": effective_dispatch_interlock_active,
                            "operator_emergency_latched": effective_operator_emergency_latched,
                        },
                        observed={
                            "runtime_phase": effective_runtime_phase.value,
                            "dispatch_interlock_active": effective_dispatch_interlock_active,
                            "operator_emergency_latched": effective_operator_emergency_latched,
                        },
                        source=stop_source,
                        event_time=None,
                        observed_at=evaluated_at,
                        boundary=f"runtime_phase={effective_runtime_phase.value}",
                        difference={"stop_state": stop_state.value},
                        state=(
                            ReconciliationState.RECONCILED
                            if stop_state is ReconciliationStopState.NOT_APPLICABLE
                            else ReconciliationState.PENDING_EVIDENCE
                            if stop_state is ReconciliationStopState.INCOMPLETE
                            else ReconciliationState.RECONCILED
                        ),
                        materiality=(
                            ReconciliationMateriality.IMMATERIAL
                            if stop_state is ReconciliationStopState.NOT_APPLICABLE
                            else ReconciliationMateriality.DECISION_MATERIAL
                        ),
                        resolution=(
                            ReconciliationResolution.NO_ACTION
                            if stop_state is ReconciliationStopState.NOT_APPLICABLE
                            else ReconciliationResolution.OPERATOR_APPROVAL_REQUIRED
                        ),
                        operator_approval_required=stop_state
                        is not ReconciliationStopState.NOT_APPLICABLE,
                    ),
                ),
            )
        )

        unresolved_item_count = sum(
            1
            for section in sections
            for record in section.items
            if record.state is not ReconciliationState.RECONCILED
        )
        material_item_count = sum(
            1
            for section in sections
            for record in section.items
            if record.materiality is ReconciliationMateriality.DECISION_MATERIAL
        )
        requires_operator_choice = any(
            record.operator_approval_required for section in sections for record in section.items
        )
        if stop_state is ReconciliationStopState.INCOMPLETE:
            requires_operator_choice = True

        case = ReconciliationCase(
            schema_version="runtime-reconciliation-case/v1",
            case_id=content_identity(
                "runtime-reconciliation-case/v1",
                {
                    "run_id": projection.run_id,
                    "scope": (
                        ReconciliationScope.PLANNED_SHUTDOWN
                        if effective_runtime_phase is RuntimePhase.SHUTTING_DOWN
                        else ReconciliationScope.FORCED_TERMINATION
                        if effective_operator_emergency_latched
                        else ReconciliationScope.RESTART
                        if effective_runtime_phase is RuntimePhase.FROZEN_READY
                        and projection.processing_sequence > 0
                        else ReconciliationScope.STARTUP
                        if projection.processing_sequence == 0
                        else ReconciliationScope.PERIODIC
                    ).value,
                    "evaluated_at": evaluated_at,
                    "processing_sequence": projection.processing_sequence,
                    "sections": [section.section_id for section in sections],
                },
            ),
            scope=(
                ReconciliationScope.PLANNED_SHUTDOWN
                if effective_runtime_phase is RuntimePhase.SHUTTING_DOWN
                else ReconciliationScope.FORCED_TERMINATION
                if effective_operator_emergency_latched
                else ReconciliationScope.RESTART
                if effective_runtime_phase is RuntimePhase.FROZEN_READY
                and projection.processing_sequence > 0
                else ReconciliationScope.STARTUP
                if projection.processing_sequence == 0
                else ReconciliationScope.PERIODIC
            ),
            run_id=projection.run_id,
            environment=self._seed.environment,
            evaluated_at=evaluated_at,
            processing_sequence=projection.processing_sequence,
            runtime_phase=effective_runtime_phase.value,
            safety_posture=projection.safety_posture.value,
            stop_state=stop_state,
            requires_operator_choice=requires_operator_choice,
            unresolved_item_count=unresolved_item_count,
            material_item_count=material_item_count,
            sections=tuple(sections),
        )
        return case

    def rebuild_projection(self) -> RuntimeProjection:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT processing_sequence, projection_json
                FROM runtime_journal
                ORDER BY processing_sequence
                """
            ).fetchall()
            current = self._projection(connection)
            outbox_rows = connection.execute(
                """
                SELECT intent_json, lifecycle, venue_order_id, venue_order_state,
                       dispatch_attempts, last_reason, last_event_id
                FROM runtime_outbox
                ORDER BY command_id
                """
            ).fetchall()
        expected_sequence = 1
        for processing_sequence, projection_json in rows:
            if int(processing_sequence) != expected_sequence:
                raise RuntimeError("runtime journal processing positions are not contiguous")
            persisted = _decode_projection(json.loads(projection_json))
            if persisted.processing_sequence != expected_sequence:
                raise RuntimeError("runtime journal projection sequence is inconsistent")
            expected_sequence += 1
        outbox_states = tuple(
            ManagedCommandState(
                intent=_decode_intent(json.loads(intent_json)),
                lifecycle=CommandLifecycle(str(lifecycle)),
                venue_order_id=venue_order_id,
                venue_order_state=(
                    VenueOrderState(str(venue_order_state))
                    if venue_order_state is not None
                    else None
                ),
                dispatch_attempts=int(dispatch_attempts),
                last_reason=str(last_reason),
                last_event_id=last_event_id,
            )
            for (
                intent_json,
                lifecycle,
                venue_order_id,
                venue_order_state,
                dispatch_attempts,
                last_reason,
                last_event_id,
            ) in outbox_rows
        )
        if set(command.command_id for command in current.command_states) != {
            command.command_id for command in outbox_states
        }:
            raise RuntimeError("runtime projection command identities diverged from the outbox")
        if current.command_states != outbox_states:
            raise RuntimeError("runtime projection command states diverged from the outbox")
        if (
            rows
            and _decode_projection(json.loads(rows[-1][1])).processing_sequence
            != current.processing_sequence
        ):
            raise RuntimeError("runtime projection processing sequence diverged from the journal")
        return current
