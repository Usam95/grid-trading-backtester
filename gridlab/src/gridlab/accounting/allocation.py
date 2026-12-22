from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from functools import cached_property
from typing import Iterable, Mapping, TypedDict

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal


class Account(str, Enum):
    EXTERNAL = "EXTERNAL"
    AVAILABLE = "AVAILABLE"
    INVENTORY = "INVENTORY"
    RESERVED = "RESERVED"
    RETAINED = "RETAINED"
    FEE_EXPENSE = "FEE_EXPENSE"
    BOOTSTRAP_REQUIREMENT = "BOOTSTRAP_REQUIREMENT"
    MEMO_OFFSET = "MEMO_OFFSET"


class PostingCause(str, Enum):
    ALLOCATION_FUNDING = "ALLOCATION_FUNDING"
    FILL_PRINCIPAL = "FILL_PRINCIPAL"
    FILL_RECEIPT = "FILL_RECEIPT"
    FEE = "FEE"
    RESERVATION = "RESERVATION"
    RESERVATION_RELEASE = "RESERVATION_RELEASE"
    RESERVATION_STATUS = "RESERVATION_STATUS"
    BOOTSTRAP_REQUIREMENT = "BOOTSTRAP_REQUIREMENT"
    RETAIN_INVENTORY = "RETAIN_INVENTORY"
    MANAGED_ORDER_STATE = "MANAGED_ORDER_STATE"


class ReservationState(str, Enum):
    ACTIVE = "ACTIVE"
    CANCELLATION_PENDING = "CANCELLATION_PENDING"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    RECONCILED_TERMINAL = "RECONCILED_TERMINAL"


class ManagedOrderState(str, Enum):
    ACTIVE = "ACTIVE"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CANCELLATION_PENDING = "CANCELLATION_PENDING"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    RECONCILED_TERMINAL = "RECONCILED_TERMINAL"
    SUPPRESSED = "SUPPRESSED"


_EFFECTIVE_ORDER_STATES = (
    ManagedOrderState.ACTIVE,
    ManagedOrderState.PARTIALLY_FILLED,
    ManagedOrderState.CANCELLATION_PENDING,
    ManagedOrderState.OUTCOME_UNKNOWN,
)
_TERMINAL_ORDER_STATES = (
    ManagedOrderState.FILLED,
    ManagedOrderState.CANCELLED,
    ManagedOrderState.RECONCILED_TERMINAL,
    ManagedOrderState.SUPPRESSED,
)


class _OrderPostingCommon(TypedDict):
    run_id: str
    allocation_id: str
    grid_plan_epoch_id: str
    source_event_id: str
    event_time: DomainTime
    processing_position: int
    order_id: str


class _PostingCommon(_OrderPostingCommon):
    fill_id: str


class _ReleaseCommon(_OrderPostingCommon):
    obligation_id: str


_OWNED_ACCOUNTS = (
    Account.AVAILABLE,
    Account.INVENTORY,
    Account.RESERVED,
    Account.RETAINED,
)
_LOT_ACCOUNTS = (Account.INVENTORY, Account.RETAINED)
_INVARIANT_CHECKS = (
    "native_asset_conservation",
    "posting_balance",
    "allocation_ownership",
    "reservation_coverage",
    "bootstrap_backing",
    "managed_order_occupancy",
    "order_fill_monotonicity",
    "paired_cycle_provenance",
    "retained_residual_ownership",
)


@dataclass(frozen=True, slots=True)
class AssetPosting:
    schema_version: str
    run_id: str
    allocation_id: str
    grid_plan_epoch_id: str
    native_asset: str
    account: Account
    amount: ExactDecimal
    cause: PostingCause
    source_event_id: str
    event_time: DomainTime
    processing_position: int
    transition_id: str | None = None
    order_id: str | None = None
    fill_id: str | None = None
    cycle_id: str | None = None
    obligation_id: str | None = None
    reservation_state: ReservationState | None = None
    lot_id: str | None = None
    origin_epoch_id: str | None = None
    paired_lot_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "asset-posting/v1":
            raise ValueError("unsupported asset posting schema")
        if not all(
            (
                self.run_id,
                self.allocation_id,
                self.grid_plan_epoch_id,
                self.native_asset,
                self.source_event_id,
            )
        ):
            raise ValueError("posting canonical identities are required")
        if self.native_asset != self.native_asset.upper() or not self.native_asset.isalnum():
            raise ValueError("native asset must be an uppercase alphanumeric symbol")
        if self.amount.kind != "native_asset_quantity":
            raise ValueError("posting amount must use native_asset_quantity")
        if self.processing_position <= 0:
            raise ValueError("posting processing position must be positive")
        if self.cause in {
            PostingCause.FILL_PRINCIPAL,
            PostingCause.FILL_RECEIPT,
            PostingCause.FEE,
        } and (not self.order_id or not self.fill_id):
            raise ValueError("fill postings require order and fill identity")
        if self.account is Account.RESERVED and (
            not self.obligation_id or self.reservation_state is None or not self.order_id
        ):
            raise ValueError("reserved postings require reservation metadata")
        if self.cause is PostingCause.RESERVATION_STATUS and self.amount.decimal != 0:
            raise ValueError("reservation status postings must have zero amount")
        if self.account in _LOT_ACCOUNTS and (not self.lot_id or not self.origin_epoch_id):
            raise ValueError("inventory postings require lot and origin epoch provenance")
        if self.origin_epoch_id is not None and self.lot_id is None:
            raise ValueError("lot origin cannot exist without lot identity")
        if self.paired_lot_id is not None and (
            self.cycle_id is None or self.paired_lot_id != self.lot_id
        ):
            raise ValueError("paired-lot identity must match the consumed cycle lot")
        if self.cause is PostingCause.RETAIN_INVENTORY and not self.transition_id:
            raise ValueError("retained inventory classification requires transition identity")


@dataclass(frozen=True, slots=True)
class ManagedOrderEvidence:
    order_id: str
    grid_plan_epoch_id: str
    rung_id: str
    side: str
    state: ManagedOrderState
    base_asset: str
    quote_asset: str
    requested_base_quantity: ExactDecimal
    fixed_quote_principal: ExactDecimal
    paired_rung_id: str
    paired_price: ExactDecimal
    venue_quantity_step: ExactDecimal
    venue_minimum_quantity: ExactDecimal
    lot_id: str
    paired_obligation_id: str | None = None

    def __post_init__(self) -> None:
        if not all(
            (
                self.order_id,
                self.grid_plan_epoch_id,
                self.rung_id,
                self.base_asset,
                self.quote_asset,
                self.paired_rung_id,
                self.lot_id,
            )
        ):
            raise ValueError("managed order canonical identities are required")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("managed order side must be BUY or SELL")
        if self.base_asset == self.quote_asset:
            raise ValueError("managed order assets must differ")
        quantities = (
            self.requested_base_quantity,
            self.fixed_quote_principal,
            self.paired_price,
            self.venue_quantity_step,
            self.venue_minimum_quantity,
        )
        if any(item.kind != "native_asset_quantity" or item.decimal < 0 for item in quantities):
            raise ValueError("managed order quantities must be non-negative native assets")
        if self.venue_quantity_step.decimal <= 0:
            raise ValueError("managed order venue quantity step must be positive")


@dataclass(frozen=True, slots=True)
class FillEvidence:
    fill_id: str
    order_id: str
    grid_plan_epoch_id: str
    side: str
    base_asset: str
    quote_asset: str
    base_quantity: ExactDecimal
    quote_quantity: ExactDecimal
    fee_asset: str
    fee_quantity: ExactDecimal
    lot_id: str
    origin_epoch_id: str
    order_state: ManagedOrderState
    paired_obligation_id: str | None = None

    def __post_init__(self) -> None:
        if not all(
            (
                self.fill_id,
                self.order_id,
                self.grid_plan_epoch_id,
                self.base_asset,
                self.quote_asset,
                self.fee_asset,
                self.lot_id,
                self.origin_epoch_id,
            )
        ):
            raise ValueError("fill evidence canonical identities are required")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("fill evidence side must be BUY or SELL")
        if self.order_state not in {
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.FILLED,
        }:
            raise ValueError("fill evidence requires a filled order state")

    @property
    def net_base_quantity(self) -> Decimal:
        if self.side == "BUY" and self.fee_asset == self.base_asset:
            return self.base_quantity.decimal - self.fee_quantity.decimal
        return self.base_quantity.decimal

    def economic_identity(self) -> tuple[object, ...]:
        return (
            self.fill_id,
            self.order_id,
            self.grid_plan_epoch_id,
            self.side,
            self.base_asset,
            self.quote_asset,
            self.base_quantity,
            self.quote_quantity,
            self.fee_asset,
            self.fee_quantity,
            self.lot_id,
            self.origin_epoch_id,
            self.order_state,
            self.paired_obligation_id,
        )


@dataclass(frozen=True, slots=True)
class PairedOrderBindingEvidence:
    obligation_id: str
    accepted_order_id: str
    grid_plan_epoch_id: str
    accepted_rung_id: str | None = None
    accepted_base_quantity: ExactDecimal | None = None
    accepted_price: ExactDecimal | None = None

    def __post_init__(self) -> None:
        if not self.obligation_id or not self.accepted_order_id or not self.grid_plan_epoch_id:
            raise ValueError("paired order binding identities are required")
        contract = (
            self.accepted_rung_id,
            self.accepted_base_quantity,
            self.accepted_price,
        )
        if any(item is not None for item in contract) and not all(
            item is not None for item in contract
        ):
            raise ValueError("accepted paired order contract must be complete")


@dataclass(frozen=True, slots=True)
class ReplacementOrderBindingEvidence:
    cycle_id: str
    accepted_order_id: str
    grid_plan_epoch_id: str
    accepted_rung_id: str | None = None
    accepted_base_quantity: ExactDecimal | None = None
    accepted_fixed_quote_principal: ExactDecimal | None = None

    def __post_init__(self) -> None:
        if not self.cycle_id or not self.accepted_order_id or not self.grid_plan_epoch_id:
            raise ValueError("replacement order binding identities are required")
        contract = (
            self.accepted_rung_id,
            self.accepted_base_quantity,
            self.accepted_fixed_quote_principal,
        )
        if any(item is not None for item in contract) and not all(
            item is not None for item in contract
        ):
            raise ValueError("accepted replacement order contract must be complete")


@dataclass(frozen=True, slots=True)
class ReplacementSuppressionEvidence:
    """Explicit policy denial for a completed cycle's virtual replacement."""

    cycle_id: str
    replacement_order_id: str
    causal_fill_id: str
    causal_order_id: str
    grid_plan_epoch_id: str
    policy_decision_id: str
    policy_id: str
    reason: str
    observed_state: str
    classifier_version: str
    policy_config_id: str
    snapshot_identity: str
    bar_index: int
    action_batch_id: str
    action_batch_fill_ids: tuple[str, ...]
    processing_position: int

    def __post_init__(self) -> None:
        if not all(
            (
                self.cycle_id,
                self.replacement_order_id,
                self.causal_fill_id,
                self.causal_order_id,
                self.grid_plan_epoch_id,
                self.policy_decision_id,
                self.policy_id,
                self.reason,
                self.observed_state,
                self.classifier_version,
                self.policy_config_id,
                self.snapshot_identity,
            )
        ):
            raise ValueError("replacement suppression requires complete causal decision evidence")
        if self.processing_position <= 0 or self.bar_index < 0:
            raise ValueError("replacement suppression position must be positive")
        object.__setattr__(
            self, "action_batch_fill_ids", tuple(sorted(set(self.action_batch_fill_ids)))
        )
        if self.causal_fill_id not in self.action_batch_fill_ids:
            raise ValueError("replacement suppression causal fill is outside its action batch")
        expected_batch_id = content_identity(
            "strategy-action-batch/v1",
            {"bar_index": self.bar_index, "fill_ids": self.action_batch_fill_ids},
        )
        if self.action_batch_id != expected_batch_id:
            raise ValueError("replacement suppression action batch identity is invalid")
        if (
            self.policy_id != "regime-aware-filter/v1"
            or self.reason != "adaptation_policy_blocks_exposure_increasing_buy"
            or self.observed_state not in {"UNCERTAIN", "TREND_DOWN"}
        ):
            raise ValueError("replacement suppression must record a canonical regime BUY refusal")
        expected_decision_id = content_identity(
            "regime-filter-decision/v1",
            {
                "policy_id": self.policy_id,
                "reason": self.reason,
                "observed_state": self.observed_state,
                "bar_index": self.bar_index,
                "classifier_version": self.classifier_version,
                "policy_config_id": self.policy_config_id,
                "snapshot_identity": self.snapshot_identity,
                "side": "BUY",
            },
        )
        if self.policy_decision_id != expected_decision_id:
            raise ValueError("replacement suppression policy decision identity is invalid")


@dataclass(frozen=True, slots=True)
class PairedSellRestoration:
    """Reserve a successor order against one previously released obligation."""

    projection_fingerprint: str
    cancelled_order_id: str
    order_id: str
    reservation_id: str


@dataclass(frozen=True, slots=True)
class PostingBatch:
    schema_version: str
    run_id: str
    allocation_id: str
    source_event_id: str
    event_time: DomainTime
    processing_position: int
    postings: tuple[AssetPosting, ...]
    managed_order_evidence: ManagedOrderEvidence | None = None
    fill_evidence: FillEvidence | None = None
    paired_order_binding_evidence: PairedOrderBindingEvidence | None = None
    replacement_order_binding_evidence: ReplacementOrderBindingEvidence | None = None
    replacement_suppression_evidence: ReplacementSuppressionEvidence | None = None
    source_bar_index: int | None = None
    resize_virtual_pair_on_completion: bool = False
    retiring_epoch_checkpoint: str | None = None
    paired_sell_restoration: PairedSellRestoration | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "postings", tuple(self.postings))
        if self.schema_version != "posting-batch/v1":
            raise ValueError("unsupported posting batch schema")
        if not self.run_id or not self.allocation_id or not self.source_event_id:
            raise ValueError("posting batch identities are required")
        if self.processing_position <= 0 or (
            not self.postings
            and self.paired_order_binding_evidence is None
            and self.replacement_order_binding_evidence is None
            and self.replacement_suppression_evidence is None
        ):
            raise ValueError("posting batch position and postings are required")
        if self.source_bar_index is not None and self.source_bar_index < 0:
            raise ValueError("source bar index must be non-negative")
        if self.retiring_epoch_checkpoint is not None:
            checkpoint = self.retiring_epoch_checkpoint
            fill = self.fill_evidence
            if not (
                isinstance(checkpoint, str)
                and checkpoint.startswith("sha256:")
                and len(checkpoint) == 71
                and all(c in "0123456789abcdef" for c in checkpoint[7:])
                and self.source_bar_index is None
                and fill is not None
                and fill.side == "SELL"
                and fill.order_state is ManagedOrderState.FILLED
                and fill.origin_epoch_id == fill.grid_plan_epoch_id
                and fill.paired_obligation_id
                and self.source_event_id == fill.fill_id
            ):
                raise ValueError("epoch retirement requires a terminal paired SELL execution")
        if type(self.resize_virtual_pair_on_completion) is not bool or (
            self.resize_virtual_pair_on_completion
            and (
                self.fill_evidence is None
                or self.fill_evidence.side != "BUY"
                or self.fill_evidence.order_state
                not in (ManagedOrderState.PARTIALLY_FILLED, ManagedOrderState.FILLED)
            )
        ):
            raise ValueError("virtual paired order resize requires a partial or terminal BUY fill")
        if any(
            (
                item.run_id != self.run_id
                or item.allocation_id != self.allocation_id
                or item.source_event_id != self.source_event_id
                or item.event_time != self.event_time
                or item.processing_position != self.processing_position
            )
            for item in self.postings
        ):
            raise ValueError("posting metadata conflicts with its atomic batch")
        binding_count = sum(
            item is not None
            for item in (
                self.paired_order_binding_evidence,
                self.replacement_order_binding_evidence,
            )
        )
        if self.paired_sell_restoration is not None and (
            type(self.paired_sell_restoration) is not PairedSellRestoration
            or binding_count
            or self.managed_order_evidence is not None
            or self.fill_evidence is not None
            or self.source_bar_index is not None
            or self.replacement_suppression_evidence is not None
        ):
            raise ValueError("paired SELL restoration requires its own reservation batch")
        if self.replacement_suppression_evidence is not None and (
            self.managed_order_evidence is not None
            or self.fill_evidence is not None
            or self.paired_order_binding_evidence is not None
            or self.replacement_order_binding_evidence is not None
            or self.postings
        ):
            raise ValueError("replacement suppression requires its own atomic batch")
        if (
            self.replacement_suppression_evidence is not None
            and self.replacement_suppression_evidence.processing_position
            != self.processing_position
        ):
            raise ValueError("replacement suppression event position conflicts with its batch")
        if (
            self.replacement_suppression_evidence is not None
            and self.source_bar_index != self.replacement_suppression_evidence.bar_index
        ):
            raise ValueError("replacement suppression event bar conflicts with its batch")
        if binding_count and (
            self.managed_order_evidence is not None
            or self.fill_evidence is not None
            or binding_count != 1
        ):
            raise ValueError("virtual order binding requires its own atomic batch")
        if (
            self.managed_order_evidence is not None
            and self.managed_order_evidence.grid_plan_epoch_id
            != self.postings[0].grid_plan_epoch_id
        ):
            raise ValueError("managed order evidence epoch conflicts with its atomic batch")
        if self.fill_evidence is not None and (
            self.fill_evidence.grid_plan_epoch_id != self.postings[0].grid_plan_epoch_id
            or self.fill_evidence.fill_id != self.postings[0].fill_id
            or self.fill_evidence.order_id != self.postings[0].order_id
        ):
            raise ValueError("fill evidence identity conflicts with its atomic batch")

    @property
    def batch_id(self) -> str:
        if self.paired_sell_restoration is not None:
            return content_identity("posting-batch/v4", self.identity_payload())
        if (
            self.managed_order_evidence is None
            and self.fill_evidence is None
            and self.paired_order_binding_evidence is None
            and self.replacement_order_binding_evidence is None
            and self.replacement_suppression_evidence is None
        ):
            return content_identity("posting-batch/v1", self.legacy_identity_payload())
        version = (
            "posting-batch/v3" if self.replacement_suppression_evidence else "posting-batch/v2"
        )
        return content_identity(version, self.identity_payload())

    def legacy_identity_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "source_event_id": self.source_event_id,
            "event_time": self.event_time,
            "processing_position": self.processing_position,
            "postings": self.postings,
        }

    def identity_payload(self) -> dict[str, object]:
        """Keep pre-Ticket-48 v2 identities stable when no binding is present."""
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "source_event_id": self.source_event_id,
            "event_time": self.event_time,
            "processing_position": self.processing_position,
            "postings": self.postings,
            "managed_order_evidence": self.managed_order_evidence,
            "fill_evidence": self.fill_evidence,
        }
        if self.paired_order_binding_evidence is not None:
            payload["paired_order_binding_evidence"] = self.paired_order_binding_evidence
        if self.replacement_order_binding_evidence is not None:
            payload["replacement_order_binding_evidence"] = self.replacement_order_binding_evidence
        if self.replacement_suppression_evidence is not None:
            payload["replacement_suppression_evidence"] = self.replacement_suppression_evidence
        if self.resize_virtual_pair_on_completion:
            payload["resize_virtual_pair_on_completion"] = True
        if self.retiring_epoch_checkpoint is not None:
            payload["retiring_epoch_checkpoint"] = self.retiring_epoch_checkpoint
        if self.paired_sell_restoration is not None:
            payload["paired_sell_restoration"] = self.paired_sell_restoration
        normalized = identity_payload(payload)
        if not isinstance(normalized, dict):
            raise TypeError("posting batch identity payload must be a mapping")
        return normalized


@dataclass(frozen=True, slots=True)
class InvariantResult:
    schema_version: str
    checks: tuple[str, ...]
    passed: bool

    def __post_init__(self) -> None:
        if self.schema_version != "allocation-invariants/v1":
            raise ValueError("unsupported allocation invariant schema")
        object.__setattr__(self, "checks", tuple(self.checks))


@dataclass(frozen=True, slots=True)
class AccountBalance:
    native_asset: str
    account: Account
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class ReservationRecord:
    obligation_id: str
    order_id: str
    grid_plan_epoch_id: str
    native_asset: str
    quantity: Decimal
    state: ReservationState
    transition_id: str | None


@dataclass(frozen=True, slots=True)
class InventoryLot:
    lot_id: str
    native_asset: str
    origin_epoch_id: str
    inventory_quantity: Decimal
    retained_quantity: Decimal


@dataclass(frozen=True, slots=True)
class ManagedOrderRecord:
    order_id: str
    grid_plan_epoch_id: str
    rung_id: str
    side: str
    state: ManagedOrderState
    base_asset: str
    quote_asset: str
    requested_base_quantity: Decimal
    fixed_quote_principal: Decimal
    paired_rung_id: str
    paired_price: Decimal
    venue_quantity_step: Decimal
    venue_minimum_quantity: Decimal
    lot_id: str
    paired_obligation_id: str | None
    cumulative_base_quantity: Decimal
    cumulative_net_base_quantity: Decimal


@dataclass(frozen=True, slots=True)
class FillRecord:
    fill_id: str
    order_id: str
    grid_plan_epoch_id: str
    side: str
    base_asset: str
    quote_asset: str
    base_quantity: Decimal
    quote_quantity: Decimal
    fee_asset: str
    fee_quantity: Decimal
    net_base_quantity: Decimal
    lot_id: str
    origin_epoch_id: str
    order_state: ManagedOrderState
    paired_obligation_id: str | None


@dataclass(frozen=True, slots=True)
class PairObligation:
    obligation_id: str
    origin_order_id: str
    origin_epoch_id: str
    origin_rung_id: str
    paired_rung_id: str
    paired_order_id: str
    lot_id: str
    base_asset: str
    quote_asset: str
    fixed_quote_principal: Decimal
    cumulative_net_base_quantity: Decimal
    paired_base_quantity: Decimal
    residual_base_quantity: Decimal
    cumulative_sold_base_quantity: Decimal
    acquisition_quote_quantity: Decimal
    proceeds_quote_quantity: Decimal
    attributable_fees: tuple[tuple[str, Decimal], ...]


@dataclass(frozen=True, slots=True)
class CompletedCycle:
    cycle_id: str
    pair_obligation_id: str
    origin_epoch_id: str
    lot_id: str
    acquisition_quote_quantity: Decimal
    proceeds_quote_quantity: Decimal
    attributable_fees: tuple[tuple[str, Decimal], ...]
    realized_quote_result: Decimal
    replacement_order_id: str
    fixed_quote_principal: Decimal


@dataclass(frozen=True, slots=True)
class ResidualInventory:
    residual_id: str
    pair_obligation_id: str
    lot_id: str
    origin_epoch_id: str
    native_asset: str
    quantity: Decimal
    classification: str


@dataclass(frozen=True)
class AllocationProjection:
    schema_version: str
    run_id: str
    allocation_id: str
    processing_position: int
    balances: tuple[AccountBalance, ...]
    reservations: tuple[ReservationRecord, ...]
    lots: tuple[InventoryLot, ...]
    replay_fingerprint: str
    last_batch: PostingBatch | None
    last_invariants: InvariantResult
    managed_orders: tuple[ManagedOrderRecord, ...] = ()
    fills: tuple[FillRecord, ...] = ()
    pair_obligations: tuple[PairObligation, ...] = ()
    completed_cycles: tuple[CompletedCycle, ...] = ()
    residuals: tuple[ResidualInventory, ...] = ()
    replacement_suppressions: tuple[ReplacementSuppressionEvidence, ...] = ()
    fill_event_contexts: tuple[tuple[str, int, int, DomainTime], ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != "allocation-projection/v1":
            raise ValueError("unsupported allocation projection schema")
        for field_name in (
            "balances",
            "reservations",
            "lots",
            "managed_orders",
            "fills",
            "pair_obligations",
            "completed_cycles",
            "residuals",
            "replacement_suppressions",
            "fill_event_contexts",
        ):
            object.__setattr__(self, field_name, tuple(getattr(self, field_name)))
        if not self.replay_fingerprint:
            raise ValueError("allocation replay fingerprint is required")

    @classmethod
    def initial(cls, run_id: str, allocation_id: str) -> AllocationProjection:
        if not run_id or not allocation_id:
            raise ValueError("run and allocation identity are required")
        return cls(
            schema_version="allocation-projection/v1",
            run_id=run_id,
            allocation_id=allocation_id,
            processing_position=0,
            balances=(),
            reservations=(),
            lots=(),
            replay_fingerprint=content_identity(
                "allocation-replay/v1",
                {"run_id": run_id, "allocation_id": allocation_id, "batches": ()},
            ),
            last_batch=None,
            last_invariants=InvariantResult(
                schema_version="allocation-invariants/v1",
                checks=_INVARIANT_CHECKS,
                passed=True,
            ),
            managed_orders=(),
            fills=(),
            pair_obligations=(),
            completed_cycles=(),
            residuals=(),
        )

    @cached_property
    def fingerprint(self) -> str:
        if not any(
            (
                self.managed_orders,
                self.fills,
                self.pair_obligations,
                self.completed_cycles,
                self.residuals,
                self.replacement_suppressions,
            )
        ):
            return content_identity(
                "allocation-projection/v1",
                {
                    "schema_version": self.schema_version,
                    "run_id": self.run_id,
                    "allocation_id": self.allocation_id,
                    "processing_position": self.processing_position,
                    "balances": self.balances,
                    "reservations": self.reservations,
                    "lots": self.lots,
                    "replay_fingerprint": self.replay_fingerprint,
                    "last_batch": (
                        self.last_batch.legacy_identity_payload()
                        if self.last_batch is not None
                        else None
                    ),
                    "last_invariants": self.last_invariants,
                },
            )
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "processing_position": self.processing_position,
            "balances": self.balances,
            "reservations": self.reservations,
            "lots": self.lots,
            "replay_fingerprint": self.replay_fingerprint,
            "last_batch": (
                self.last_batch.identity_payload() if self.last_batch is not None else None
            ),
            "last_invariants": self.last_invariants,
            "managed_orders": self.managed_orders,
            "fills": self.fills,
            "pair_obligations": self.pair_obligations,
            "completed_cycles": self.completed_cycles,
            "residuals": self.residuals,
        }
        if self.replacement_suppressions:
            payload["replacement_suppressions"] = self.replacement_suppressions
            payload["fill_event_contexts"] = self.fill_event_contexts
        return content_identity(
            "allocation-projection/v3"
            if self.replacement_suppressions
            else "allocation-projection/v2",
            payload,
        )

    def balance(self, native_asset: str, account: Account | None = None) -> Decimal:
        accounts = _OWNED_ACCOUNTS if account is None else (account,)
        return sum(
            (
                item.quantity
                for item in self.balances
                if item.native_asset == native_asset and item.account in accounts
            ),
            Decimal("0"),
        )

    def fee_paid(self, native_asset: str) -> Decimal:
        return self.balance(native_asset, Account.FEE_EXPENSE)

    def reservation(self, obligation_id: str) -> ReservationRecord:
        matches = [item for item in self.reservations if item.obligation_id == obligation_id]
        if len(matches) != 1:
            raise KeyError(obligation_id)
        return matches[0]

    def lot(self, lot_id: str) -> InventoryLot:
        matches = [item for item in self.lots if item.lot_id == lot_id]
        if len(matches) != 1:
            raise KeyError(lot_id)
        return matches[0]

    def managed_order(self, order_id: str) -> ManagedOrderRecord:
        matches = [item for item in self.managed_orders if item.order_id == order_id]
        if len(matches) != 1:
            raise KeyError(order_id)
        return matches[0]


def _sorted_balances(
    balances: Mapping[tuple[str, Account], Decimal],
) -> tuple[AccountBalance, ...]:
    return tuple(
        AccountBalance(asset, account, quantity)
        for (asset, account), quantity in sorted(
            balances.items(), key=lambda item: (item[0][0], item[0][1].value)
        )
        if quantity != 0
    )


def _reservation_transition_allowed(previous: ReservationState, current: ReservationState) -> bool:
    if previous is current:
        return True
    allowed = {
        ReservationState.ACTIVE: {
            ReservationState.CANCELLATION_PENDING,
            ReservationState.OUTCOME_UNKNOWN,
            ReservationState.RECONCILED_TERMINAL,
        },
        ReservationState.CANCELLATION_PENDING: {
            ReservationState.OUTCOME_UNKNOWN,
            ReservationState.RECONCILED_TERMINAL,
        },
        ReservationState.OUTCOME_UNKNOWN: {ReservationState.RECONCILED_TERMINAL},
        ReservationState.RECONCILED_TERMINAL: set(),
    }
    return current in allowed[previous]


def _apply_reservations(
    prior: AllocationProjection,
    postings: tuple[AssetPosting, ...],
) -> tuple[ReservationRecord, ...]:
    records = {item.obligation_id: item for item in prior.reservations}
    pending_states = {
        ReservationState.CANCELLATION_PENDING,
        ReservationState.OUTCOME_UNKNOWN,
    }
    for item in postings:
        if item.account is not Account.RESERVED:
            continue
        if item.obligation_id is None or item.reservation_state is None or item.order_id is None:
            raise ValueError("reserved posting lacks reservation metadata")
        existing = records.get(item.obligation_id)
        if existing is not None:
            if (
                existing.grid_plan_epoch_id != item.grid_plan_epoch_id
                or existing.native_asset != item.native_asset
                or existing.order_id != item.order_id
            ):
                raise ValueError("committed obligation identity cannot be reassigned")
            if not _reservation_transition_allowed(existing.state, item.reservation_state):
                raise ValueError("reservation state transition is invalid")
            if (
                item.amount.decimal < 0
                and existing.state in pending_states
                and item.reservation_state is not ReservationState.RECONCILED_TERMINAL
            ):
                raise ValueError("pending old-epoch obligation remains committed")
            quantity = existing.quantity + item.amount.decimal
        else:
            if item.amount.decimal < 0:
                raise ValueError("reservation cannot release an unknown obligation")
            quantity = item.amount.decimal
        if quantity < 0:
            raise ValueError("reservation quantity cannot be negative")
        if quantity == 0 and item.reservation_state is not ReservationState.RECONCILED_TERMINAL:
            raise ValueError("non-terminal reservation must remain committed")
        records[item.obligation_id] = ReservationRecord(
            obligation_id=item.obligation_id,
            order_id=item.order_id,
            grid_plan_epoch_id=item.grid_plan_epoch_id,
            native_asset=item.native_asset,
            quantity=quantity,
            state=item.reservation_state,
            transition_id=item.transition_id,
        )
    return tuple(
        sorted(records.values(), key=lambda item: (item.grid_plan_epoch_id, item.obligation_id))
    )


def _apply_lots(
    prior: AllocationProjection,
    postings: tuple[AssetPosting, ...],
) -> tuple[InventoryLot, ...]:
    lots = {item.lot_id: item for item in prior.lots}
    for item in postings:
        if item.account not in _LOT_ACCOUNTS:
            continue
        if item.lot_id is None or item.origin_epoch_id is None:
            raise ValueError("lot posting lacks provenance")
        existing = lots.get(item.lot_id)
        if existing is None:
            inventory = Decimal("0")
            retained = Decimal("0")
            native_asset = item.native_asset
            origin_epoch_id = item.origin_epoch_id
        else:
            inventory = existing.inventory_quantity
            retained = existing.retained_quantity
            native_asset = existing.native_asset
            origin_epoch_id = existing.origin_epoch_id
            if native_asset != item.native_asset or origin_epoch_id != item.origin_epoch_id:
                raise ValueError("inventory lot provenance cannot be rewritten")
        if item.account is Account.INVENTORY:
            inventory += item.amount.decimal
        else:
            retained += item.amount.decimal
        if inventory < 0 or retained < 0:
            raise ValueError("inventory lot quantity cannot be negative")
        lots[item.lot_id] = InventoryLot(
            lot_id=item.lot_id,
            native_asset=native_asset,
            origin_epoch_id=origin_epoch_id,
            inventory_quantity=inventory,
            retained_quantity=retained,
        )
    return tuple(sorted(lots.values(), key=lambda item: item.lot_id))


def _order_transition_allowed(previous: ManagedOrderState, current: ManagedOrderState) -> bool:
    if previous is current:
        return True
    allowed = {
        ManagedOrderState.ACTIVE: {
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.CANCELLATION_PENDING,
            ManagedOrderState.OUTCOME_UNKNOWN,
            ManagedOrderState.FILLED,
            ManagedOrderState.CANCELLED,
            ManagedOrderState.RECONCILED_TERMINAL,
        },
        ManagedOrderState.PARTIALLY_FILLED: {
            ManagedOrderState.CANCELLATION_PENDING,
            ManagedOrderState.OUTCOME_UNKNOWN,
            ManagedOrderState.FILLED,
            ManagedOrderState.CANCELLED,
            ManagedOrderState.RECONCILED_TERMINAL,
        },
        ManagedOrderState.CANCELLATION_PENDING: {
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.OUTCOME_UNKNOWN,
            ManagedOrderState.FILLED,
            ManagedOrderState.CANCELLED,
            ManagedOrderState.RECONCILED_TERMINAL,
        },
        ManagedOrderState.OUTCOME_UNKNOWN: {
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.FILLED,
            ManagedOrderState.CANCELLED,
            ManagedOrderState.RECONCILED_TERMINAL,
        },
        ManagedOrderState.FILLED: set(),
        ManagedOrderState.CANCELLED: set(),
        ManagedOrderState.RECONCILED_TERMINAL: set(),
        ManagedOrderState.SUPPRESSED: set(),
    }
    return current in allowed.get(previous, set())


def _record_from_evidence(evidence: ManagedOrderEvidence) -> ManagedOrderRecord:
    return ManagedOrderRecord(
        order_id=evidence.order_id,
        grid_plan_epoch_id=evidence.grid_plan_epoch_id,
        rung_id=evidence.rung_id,
        side=evidence.side,
        state=evidence.state,
        base_asset=evidence.base_asset,
        quote_asset=evidence.quote_asset,
        requested_base_quantity=evidence.requested_base_quantity.decimal,
        fixed_quote_principal=evidence.fixed_quote_principal.decimal,
        paired_rung_id=evidence.paired_rung_id,
        paired_price=evidence.paired_price.decimal,
        venue_quantity_step=evidence.venue_quantity_step.decimal,
        venue_minimum_quantity=evidence.venue_minimum_quantity.decimal,
        lot_id=evidence.lot_id,
        paired_obligation_id=evidence.paired_obligation_id,
        cumulative_base_quantity=Decimal("0"),
        cumulative_net_base_quantity=Decimal("0"),
    )


def _same_order_contract(record: ManagedOrderRecord, evidence: ManagedOrderEvidence) -> bool:
    return (
        record.grid_plan_epoch_id == evidence.grid_plan_epoch_id
        and record.rung_id == evidence.rung_id
        and record.side == evidence.side
        and record.base_asset == evidence.base_asset
        and record.quote_asset == evidence.quote_asset
        and record.requested_base_quantity == evidence.requested_base_quantity.decimal
        and record.fixed_quote_principal == evidence.fixed_quote_principal.decimal
        and record.paired_rung_id == evidence.paired_rung_id
        and record.paired_price == evidence.paired_price.decimal
        and record.venue_quantity_step == evidence.venue_quantity_step.decimal
        and record.venue_minimum_quantity == evidence.venue_minimum_quantity.decimal
        and record.lot_id == evidence.lot_id
        and record.paired_obligation_id == evidence.paired_obligation_id
    )


def _assert_rung_occupancy(
    orders: Mapping[str, ManagedOrderRecord],
    candidate: ManagedOrderRecord,
) -> None:
    if candidate.state not in _EFFECTIVE_ORDER_STATES:
        return
    for item in orders.values():
        if (
            item.order_id != candidate.order_id
            and item.grid_plan_epoch_id == candidate.grid_plan_epoch_id
            and item.rung_id == candidate.rung_id
            and item.state in _EFFECTIVE_ORDER_STATES
        ):
            raise ValueError("epoch rung already has an effective managed order")


def _apply_managed_order_evidence(
    prior: AllocationProjection,
    evidence: ManagedOrderEvidence | None,
    orders: dict[str, ManagedOrderRecord] | None = None,
) -> dict[str, ManagedOrderRecord]:
    orders = {item.order_id: item for item in prior.managed_orders} if orders is None else orders
    if evidence is None:
        return orders
    existing = orders.get(evidence.order_id)
    if existing is None:
        candidate = _record_from_evidence(evidence)
    else:
        if not _same_order_contract(existing, evidence):
            raise ValueError("managed order immutable contract cannot be rewritten")
        if not _order_transition_allowed(existing.state, evidence.state):
            raise ValueError("managed order state transition is invalid")
        candidate = _replace_order(existing, state=evidence.state)
    _assert_rung_occupancy(orders, candidate)
    orders[candidate.order_id] = candidate
    return orders


def _virtual_pair_identity(obligation: PairObligation) -> str:
    return content_identity(
        "cumulative-paired-order/v2",
        {
            "obligation_id": obligation.obligation_id,
            "remaining_quantity": format(
                obligation.paired_base_quantity - obligation.cumulative_sold_base_quantity,
                "f",
            ),
        },
    )


def _binding_is_idempotent(
    projection: AllocationProjection,
    evidence: PairedOrderBindingEvidence,
) -> bool:
    obligation = next(
        (
            item
            for item in projection.pair_obligations
            if item.obligation_id == evidence.obligation_id
        ),
        None,
    )
    return (
        obligation is not None
        and obligation.paired_order_id == evidence.accepted_order_id
        and evidence.accepted_order_id != _virtual_pair_identity(obligation)
        and evidence.grid_plan_epoch_id == obligation.origin_epoch_id
        and any(
            item.order_id == evidence.accepted_order_id
            and item.paired_obligation_id == evidence.obligation_id
            and item.side == "SELL"
            and (
                evidence.accepted_rung_id is None
                or (
                    evidence.accepted_rung_id == item.rung_id
                    and evidence.accepted_base_quantity is not None
                    and evidence.accepted_base_quantity.decimal == item.requested_base_quantity
                    and evidence.accepted_price is not None
                    and evidence.accepted_price.decimal == item.paired_price
                )
            )
            for item in projection.managed_orders
        )
    )


def _apply_paired_order_binding(
    projection: AllocationProjection,
    evidence: PairedOrderBindingEvidence | None,
    orders: dict[str, ManagedOrderRecord],
) -> dict[str, PairObligation]:
    obligations = {item.obligation_id: item for item in projection.pair_obligations}
    if evidence is None:
        return obligations

    obligation = obligations.get(evidence.obligation_id)
    if obligation is None:
        raise ValueError("paired order binding references an unknown obligation")
    if evidence.grid_plan_epoch_id != obligation.origin_epoch_id:
        raise ValueError("paired order binding conflicts with its origin epoch")
    virtual_order = orders.get(obligation.paired_order_id)
    if virtual_order is None:
        raise ValueError("paired order binding requires an active virtual paired order")
    expected_virtual_order_id = _virtual_pair_identity(obligation)
    if virtual_order.order_id != expected_virtual_order_id:
        raise ValueError("paired order binding collides with an already bound obligation")
    if evidence.accepted_order_id == virtual_order.order_id:
        raise ValueError("paired order binding requires an accepted order identity")
    if evidence.accepted_order_id in orders:
        raise ValueError("accepted paired order identity collides with a managed order")
    if any(
        item.obligation_id != obligation.obligation_id
        and item.paired_order_id == evidence.accepted_order_id
        for item in obligations.values()
    ):
        raise ValueError("accepted paired order identity collides with another obligation")
    remaining_quantity = obligation.paired_base_quantity - obligation.cumulative_sold_base_quantity
    if (
        virtual_order.side != "SELL"
        or virtual_order.state not in _EFFECTIVE_ORDER_STATES
        or virtual_order.grid_plan_epoch_id != obligation.origin_epoch_id
        or virtual_order.rung_id != obligation.paired_rung_id
        or virtual_order.base_asset != obligation.base_asset
        or virtual_order.quote_asset != obligation.quote_asset
        or virtual_order.requested_base_quantity != remaining_quantity
        or virtual_order.fixed_quote_principal != obligation.fixed_quote_principal
        or virtual_order.lot_id != obligation.lot_id
        or virtual_order.paired_obligation_id != obligation.obligation_id
    ):
        raise ValueError("paired order binding immutable contract conflicts with its obligation")
    if evidence.accepted_rung_id is not None and (
        evidence.accepted_rung_id != virtual_order.rung_id
        or evidence.accepted_base_quantity is None
        or evidence.accepted_base_quantity.decimal != virtual_order.requested_base_quantity
        or evidence.accepted_price is None
        or evidence.accepted_price.decimal != virtual_order.paired_price
    ):
        raise ValueError("accepted paired order contract conflicts with its obligation")

    orders.pop(virtual_order.order_id)
    orders[evidence.accepted_order_id] = replace(
        virtual_order,
        order_id=evidence.accepted_order_id,
    )
    obligations[obligation.obligation_id] = replace(
        obligation,
        paired_order_id=evidence.accepted_order_id,
    )
    return obligations


def _replacement_binding_is_idempotent(
    projection: AllocationProjection,
    evidence: ReplacementOrderBindingEvidence,
) -> bool:
    cycle = next(
        (item for item in projection.completed_cycles if item.cycle_id == evidence.cycle_id),
        None,
    )
    return (
        cycle is not None
        and cycle.replacement_order_id == evidence.accepted_order_id
        and evidence.accepted_order_id
        != content_identity("fixed-principal-replacement/v1", cycle.pair_obligation_id)
        and evidence.grid_plan_epoch_id == cycle.origin_epoch_id
        and any(
            item.order_id == evidence.accepted_order_id
            and item.side == "BUY"
            and (
                evidence.accepted_rung_id is None
                or (
                    evidence.accepted_rung_id == item.rung_id
                    and evidence.accepted_base_quantity is not None
                    and evidence.accepted_base_quantity.decimal == item.requested_base_quantity
                    and evidence.accepted_fixed_quote_principal is not None
                    and evidence.accepted_fixed_quote_principal.decimal
                    == item.fixed_quote_principal
                )
            )
            for item in projection.managed_orders
        )
    )


def _apply_replacement_suppression(
    projection: AllocationProjection,
    evidence: ReplacementSuppressionEvidence | None,
    orders: dict[str, ManagedOrderRecord],
    event_time: DomainTime,
) -> tuple[ReplacementSuppressionEvidence, ...]:
    existing = projection.replacement_suppressions
    if evidence is None:
        return existing
    if evidence in existing:
        return existing
    if any(item.cycle_id == evidence.cycle_id for item in existing):
        raise ValueError("completed cycle already has a suppression decision")
    cycle = next(
        (item for item in projection.completed_cycles if item.cycle_id == evidence.cycle_id), None
    )
    if cycle is None or cycle.replacement_order_id != evidence.replacement_order_id:
        raise ValueError("replacement suppression references an unknown or rebound cycle")
    expected_virtual_id = content_identity(
        "fixed-principal-replacement/v1", cycle.pair_obligation_id
    )
    if (
        cycle.replacement_order_id != expected_virtual_id
        or evidence.replacement_order_id != expected_virtual_id
    ):
        raise ValueError("replacement suppression cannot terminalize a bound accepted order")
    if cycle.origin_epoch_id != evidence.grid_plan_epoch_id:
        raise ValueError("replacement suppression conflicts with its origin epoch")
    if not evidence.action_batch_fill_ids:
        raise ValueError("replacement suppression action batch has no causal fills")
    contexts = {item[0]: item[1:] for item in projection.fill_event_contexts}
    if any(
        fill_id not in contexts
        or contexts[fill_id][0] >= evidence.processing_position
        or contexts[fill_id][1] != evidence.bar_index
        or contexts[fill_id][2] != event_time
        for fill_id in evidence.action_batch_fill_ids
    ):
        raise ValueError("replacement suppression includes fills outside its canonical bar/time")
    obligation = next(
        (
            item
            for item in projection.pair_obligations
            if item.obligation_id == cycle.pair_obligation_id
        ),
        None,
    )
    if obligation is None or obligation.paired_order_id != evidence.causal_order_id:
        raise ValueError(
            "replacement suppression causal order does not match the paired obligation"
        )
    matching_fills = [
        item
        for item in projection.fills
        if item.fill_id == evidence.causal_fill_id
        and item.order_id == evidence.causal_order_id
        and item.side == "SELL"
        and item.paired_obligation_id == obligation.obligation_id
    ]
    if len(matching_fills) != 1:
        raise ValueError("replacement suppression requires one exact paired sell fill")
    replacement = orders.get(cycle.replacement_order_id)
    if replacement is None or replacement.state is not ManagedOrderState.ACTIVE:
        raise ValueError("replacement suppression requires an active virtual replacement order")
    if replacement.grid_plan_epoch_id != cycle.origin_epoch_id or replacement.side != "BUY":
        raise ValueError("replacement suppression virtual order contract conflicts with its cycle")
    orders[replacement.order_id] = _replace_order(replacement, state=ManagedOrderState.SUPPRESSED)
    return tuple(
        sorted((*existing, evidence), key=lambda item: (item.processing_position, item.cycle_id))
    )


def _apply_replacement_order_binding(
    projection: AllocationProjection,
    evidence: ReplacementOrderBindingEvidence | None,
    orders: dict[str, ManagedOrderRecord],
) -> dict[str, CompletedCycle]:
    cycles = {item.cycle_id: item for item in projection.completed_cycles}
    if evidence is None:
        return cycles

    cycle = cycles.get(evidence.cycle_id)
    if cycle is None:
        raise ValueError("replacement order binding references an unknown completed cycle")
    if evidence.grid_plan_epoch_id != cycle.origin_epoch_id:
        raise ValueError("replacement order binding conflicts with its origin epoch")
    virtual_order = orders.get(cycle.replacement_order_id)
    if virtual_order is None:
        raise ValueError("replacement order binding requires an active virtual replacement order")
    expected_virtual_order_id = content_identity(
        "fixed-principal-replacement/v1", cycle.pair_obligation_id
    )
    if virtual_order.order_id != expected_virtual_order_id:
        raise ValueError("replacement order binding collides with an already bound cycle")
    if evidence.accepted_order_id == virtual_order.order_id:
        raise ValueError("replacement order binding requires an accepted order identity")
    if evidence.accepted_order_id in orders:
        raise ValueError("accepted replacement order identity collides with a managed order")

    obligation = next(
        (
            item
            for item in projection.pair_obligations
            if item.obligation_id == cycle.pair_obligation_id
        ),
        None,
    )
    origin_order = orders.get(obligation.origin_order_id) if obligation is not None else None
    expected_lot_id = content_identity("replacement-lot/v1", cycle.pair_obligation_id)
    if (
        obligation is None
        or origin_order is None
        or virtual_order.side != "BUY"
        or virtual_order.state not in _EFFECTIVE_ORDER_STATES
        or virtual_order.grid_plan_epoch_id != cycle.origin_epoch_id
        or virtual_order.rung_id != origin_order.rung_id
        or virtual_order.base_asset != origin_order.base_asset
        or virtual_order.quote_asset != origin_order.quote_asset
        or virtual_order.requested_base_quantity != origin_order.requested_base_quantity
        or virtual_order.fixed_quote_principal != cycle.fixed_quote_principal
        or virtual_order.paired_rung_id != origin_order.paired_rung_id
        or virtual_order.paired_price != origin_order.paired_price
        or virtual_order.venue_quantity_step != origin_order.venue_quantity_step
        or virtual_order.venue_minimum_quantity != origin_order.venue_minimum_quantity
        or virtual_order.lot_id != expected_lot_id
        or virtual_order.paired_obligation_id is not None
        or virtual_order.cumulative_base_quantity != 0
        or virtual_order.cumulative_net_base_quantity != 0
    ):
        raise ValueError("replacement order binding immutable contract conflicts with its cycle")
    if evidence.accepted_rung_id is not None and (
        evidence.accepted_rung_id != virtual_order.rung_id
        or evidence.accepted_base_quantity is None
        or evidence.accepted_base_quantity.decimal != virtual_order.requested_base_quantity
        or evidence.accepted_fixed_quote_principal is None
        or evidence.accepted_fixed_quote_principal.decimal != virtual_order.fixed_quote_principal
    ):
        raise ValueError("accepted replacement order contract conflicts with its cycle")

    orders.pop(virtual_order.order_id)
    orders[evidence.accepted_order_id] = replace(
        virtual_order,
        order_id=evidence.accepted_order_id,
    )
    cycles[cycle.cycle_id] = replace(
        cycle,
        replacement_order_id=evidence.accepted_order_id,
    )
    return cycles


def _replace_order(
    order: ManagedOrderRecord,
    *,
    state: ManagedOrderState | None = None,
    requested_base_quantity: Decimal | None = None,
    cumulative_base_quantity: Decimal | None = None,
    cumulative_net_base_quantity: Decimal | None = None,
) -> ManagedOrderRecord:
    return ManagedOrderRecord(
        order_id=order.order_id,
        grid_plan_epoch_id=order.grid_plan_epoch_id,
        rung_id=order.rung_id,
        side=order.side,
        state=order.state if state is None else state,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        requested_base_quantity=(
            order.requested_base_quantity
            if requested_base_quantity is None
            else requested_base_quantity
        ),
        fixed_quote_principal=order.fixed_quote_principal,
        paired_rung_id=order.paired_rung_id,
        paired_price=order.paired_price,
        venue_quantity_step=order.venue_quantity_step,
        venue_minimum_quantity=order.venue_minimum_quantity,
        lot_id=order.lot_id,
        paired_obligation_id=order.paired_obligation_id,
        cumulative_base_quantity=(
            order.cumulative_base_quantity
            if cumulative_base_quantity is None
            else cumulative_base_quantity
        ),
        cumulative_net_base_quantity=(
            order.cumulative_net_base_quantity
            if cumulative_net_base_quantity is None
            else cumulative_net_base_quantity
        ),
    )


def _fee_map(
    fees: Iterable[tuple[str, Decimal]],
) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for asset, quantity in fees:
        result[asset] = result.get(asset, Decimal("0")) + quantity
    return result


def _sorted_fees(fees: Mapping[str, Decimal]) -> tuple[tuple[str, Decimal], ...]:
    return tuple((asset, quantity) for asset, quantity in sorted(fees.items()) if quantity != 0)


def _quantize_down(quantity: Decimal, step: Decimal) -> Decimal:
    units = Fraction(quantity) // Fraction(step)
    step_tuple = step.as_tuple()
    coefficient = int("".join(str(digit) for digit in step_tuple.digits))
    return _decimal_units(units * coefficient, step_tuple.exponent)


def _decimal_units(units: int, exponent: int | str) -> Decimal:
    if not isinstance(exponent, int):
        raise ValueError("exact decimal operation requires finite operands")
    sign = 1 if units < 0 else 0
    digits = tuple(int(character) for character in str(abs(units))) or (0,)
    return Decimal((sign, digits, exponent))


def _cumulative_paired_order_id(obligation_id: str, quantity: Decimal) -> str:
    return content_identity(
        "cumulative-paired-order/v2",
        {"obligation_id": obligation_id, "remaining_quantity": format(quantity, "f")},
    )


def _is_unbound_buy_fill_pair(
    prior: AllocationProjection,
    obligation: PairObligation,
    paired_order: ManagedOrderRecord,
) -> bool:
    if (
        obligation.cumulative_sold_base_quantity != 0
        or paired_order.cumulative_base_quantity != 0
        or any(reservation.order_id == paired_order.order_id for reservation in prior.reservations)
    ):
        return False
    net = Decimal("0")
    for fill in prior.fills:
        if fill.order_id != obligation.origin_order_id or fill.side != "BUY":
            continue
        net += fill.net_base_quantity
        quantity = _quantize_down(net, paired_order.venue_quantity_step)
        if quantity >= paired_order.venue_minimum_quantity and paired_order.order_id == (
            _cumulative_paired_order_id(obligation.obligation_id, quantity)
        ):
            return True
    return False


def _apply_fill_evidence(
    prior: AllocationProjection,
    evidence: FillEvidence | None,
    orders: dict[str, ManagedOrderRecord],
    *,
    resize_virtual_pair_on_completion: bool = False,
) -> tuple[
    tuple[FillRecord, ...],
    dict[str, PairObligation],
    dict[str, CompletedCycle],
    dict[str, ResidualInventory],
]:
    fills = list(prior.fills)
    obligations = {item.obligation_id: item for item in prior.pair_obligations}
    cycles = {item.cycle_id: item for item in prior.completed_cycles}
    residuals = {item.residual_id: item for item in prior.residuals}
    if evidence is None:
        return tuple(fills), obligations, cycles, residuals
    order = orders.get(evidence.order_id)
    if order is None:
        raise ValueError("fill references an unknown managed order")
    if (
        order.grid_plan_epoch_id != evidence.grid_plan_epoch_id
        or order.side != evidence.side
        or order.base_asset != evidence.base_asset
        or order.quote_asset != evidence.quote_asset
        or order.lot_id != evidence.lot_id
        or evidence.origin_epoch_id != order.grid_plan_epoch_id
    ):
        raise ValueError("fill cannot rewrite managed order or epoch provenance")
    if order.state not in _TERMINAL_ORDER_STATES and not _order_transition_allowed(
        order.state, evidence.order_state
    ):
        raise ValueError("fill order state transition is invalid")

    fills.append(
        FillRecord(
            fill_id=evidence.fill_id,
            order_id=evidence.order_id,
            grid_plan_epoch_id=evidence.grid_plan_epoch_id,
            side=evidence.side,
            base_asset=evidence.base_asset,
            quote_asset=evidence.quote_asset,
            base_quantity=evidence.base_quantity.decimal,
            quote_quantity=evidence.quote_quantity.decimal,
            fee_asset=evidence.fee_asset,
            fee_quantity=evidence.fee_quantity.decimal,
            net_base_quantity=evidence.net_base_quantity,
            lot_id=evidence.lot_id,
            origin_epoch_id=evidence.origin_epoch_id,
            order_state=evidence.order_state,
            paired_obligation_id=evidence.paired_obligation_id,
        )
    )
    order = _replace_order(
        order,
        state=(order.state if order.state in _TERMINAL_ORDER_STATES else evidence.order_state),
        cumulative_base_quantity=order.cumulative_base_quantity + evidence.base_quantity.decimal,
        cumulative_net_base_quantity=order.cumulative_net_base_quantity
        + evidence.net_base_quantity,
    )
    if order.cumulative_base_quantity > order.requested_base_quantity:
        raise ValueError("cumulative fill exceeds managed order quantity")
    orders[order.order_id] = order

    if evidence.side == "BUY":
        obligation_id = content_identity(
            "cumulative-pair-obligation/v1",
            {
                "run_id": prior.run_id,
                "allocation_id": prior.allocation_id,
                "origin_epoch_id": order.grid_plan_epoch_id,
                "origin_rung_id": order.rung_id,
                "origin_order_id": order.order_id,
            },
        )
        existing = obligations.get(obligation_id)
        paired_order_id = (
            content_identity("cumulative-paired-order/v1", obligation_id)
            if existing is None
            else existing.paired_order_id
        )
        fees = _fee_map(existing.attributable_fees if existing is not None else ())
        fees[evidence.fee_asset] = fees.get(evidence.fee_asset, Decimal("0")) + (
            evidence.fee_quantity.decimal
        )
        net_quantity = (
            evidence.net_base_quantity
            if existing is None
            else existing.cumulative_net_base_quantity + evidence.net_base_quantity
        )
        paired_quantity = _quantize_down(net_quantity, order.venue_quantity_step)
        if paired_quantity < order.venue_minimum_quantity:
            paired_quantity = Decimal("0")
        residual_quantity = net_quantity - paired_quantity
        obligation = PairObligation(
            obligation_id=obligation_id,
            origin_order_id=order.order_id,
            origin_epoch_id=order.grid_plan_epoch_id,
            origin_rung_id=order.rung_id,
            paired_rung_id=order.paired_rung_id,
            paired_order_id=paired_order_id,
            lot_id=order.lot_id,
            base_asset=order.base_asset,
            quote_asset=order.quote_asset,
            fixed_quote_principal=order.fixed_quote_principal,
            cumulative_net_base_quantity=net_quantity,
            paired_base_quantity=paired_quantity,
            residual_base_quantity=residual_quantity,
            cumulative_sold_base_quantity=(
                Decimal("0") if existing is None else existing.cumulative_sold_base_quantity
            ),
            acquisition_quote_quantity=(
                evidence.quote_quantity.decimal
                if existing is None
                else existing.acquisition_quote_quantity + evidence.quote_quantity.decimal
            ),
            proceeds_quote_quantity=(
                Decimal("0") if existing is None else existing.proceeds_quote_quantity
            ),
            attributable_fees=_sorted_fees(fees),
        )
        obligations[obligation_id] = obligation
        if residual_quantity > 0:
            residual_id = content_identity("paired-residual/v1", obligation_id)
            residuals[residual_id] = ResidualInventory(
                residual_id=residual_id,
                pair_obligation_id=obligation_id,
                lot_id=order.lot_id,
                origin_epoch_id=order.grid_plan_epoch_id,
                native_asset=order.base_asset,
                quantity=residual_quantity,
                classification=(
                    "PENDING_PAIR"
                    if order.state in _EFFECTIVE_ORDER_STATES
                    else "RETAINED_RESIDUAL"
                ),
            )
        else:
            residuals.pop(content_identity("paired-residual/v1", obligation_id), None)
        if paired_quantity > 0:
            paired_order = orders.get(paired_order_id)
            remaining_quantity = paired_quantity - obligation.cumulative_sold_base_quantity
            resized_id = _cumulative_paired_order_id(obligation_id, remaining_quantity)
            if (
                resize_virtual_pair_on_completion
                and evidence.order_state is ManagedOrderState.PARTIALLY_FILLED
                and existing is not None
                and existing.paired_base_quantity > 0
                and not (
                    paired_order is not None
                    and paired_order.state is ManagedOrderState.ACTIVE
                    and paired_order.side == "SELL"
                    and paired_order.paired_obligation_id == obligation_id
                    and paired_order.lot_id == existing.lot_id
                    and paired_order.requested_base_quantity == existing.paired_base_quantity
                    and _is_unbound_buy_fill_pair(prior, existing, paired_order)
                    and (resized_id == paired_order_id or resized_id not in orders)
                )
            ):
                raise ValueError("partial BUY cannot resize a bound or inconsistent paired SELL")
            if (
                resize_virtual_pair_on_completion
                and existing is not None
                and paired_order is not None
                and paired_order.state in _EFFECTIVE_ORDER_STATES
                and paired_order_id != resized_id
                and _is_unbound_buy_fill_pair(prior, existing, paired_order)
            ):
                # Resize only the unreserved virtual record, before it can
                # become a managed venue order. The BUY postings stay intact.
                del orders[paired_order_id]
                paired_order = None
            if paired_order is None or paired_order.state in _TERMINAL_ORDER_STATES:
                paired_order_id = resized_id
                obligation = PairObligation(
                    obligation_id=obligation.obligation_id,
                    origin_order_id=obligation.origin_order_id,
                    origin_epoch_id=obligation.origin_epoch_id,
                    origin_rung_id=obligation.origin_rung_id,
                    paired_rung_id=obligation.paired_rung_id,
                    paired_order_id=paired_order_id,
                    lot_id=obligation.lot_id,
                    base_asset=obligation.base_asset,
                    quote_asset=obligation.quote_asset,
                    fixed_quote_principal=obligation.fixed_quote_principal,
                    cumulative_net_base_quantity=obligation.cumulative_net_base_quantity,
                    paired_base_quantity=obligation.paired_base_quantity,
                    residual_base_quantity=obligation.residual_base_quantity,
                    cumulative_sold_base_quantity=obligation.cumulative_sold_base_quantity,
                    acquisition_quote_quantity=obligation.acquisition_quote_quantity,
                    proceeds_quote_quantity=obligation.proceeds_quote_quantity,
                    attributable_fees=obligation.attributable_fees,
                )
                obligations[obligation_id] = obligation
                paired_order = ManagedOrderRecord(
                    order_id=paired_order_id,
                    grid_plan_epoch_id=order.grid_plan_epoch_id,
                    rung_id=order.paired_rung_id,
                    side="SELL",
                    state=ManagedOrderState.ACTIVE,
                    base_asset=order.base_asset,
                    quote_asset=order.quote_asset,
                    requested_base_quantity=remaining_quantity,
                    fixed_quote_principal=order.fixed_quote_principal,
                    paired_rung_id=order.rung_id,
                    paired_price=order.paired_price,
                    venue_quantity_step=order.venue_quantity_step,
                    venue_minimum_quantity=order.venue_minimum_quantity,
                    lot_id=order.lot_id,
                    paired_obligation_id=obligation_id,
                    cumulative_base_quantity=Decimal("0"),
                    cumulative_net_base_quantity=Decimal("0"),
                )
            else:
                paired_order = _replace_order(
                    paired_order, requested_base_quantity=remaining_quantity
                )
            _assert_rung_occupancy(orders, paired_order)
            orders[paired_order_id] = paired_order
    else:
        if evidence.paired_obligation_id is None:
            raise ValueError("paired sell fill requires its cumulative obligation identity")
        sell_obligation = obligations.get(evidence.paired_obligation_id)
        if sell_obligation is None or sell_obligation.paired_order_id != evidence.order_id:
            raise ValueError("paired sell fill references an unknown cumulative obligation")
        obligation = sell_obligation
        fees = _fee_map(obligation.attributable_fees)
        fees[evidence.fee_asset] = fees.get(evidence.fee_asset, Decimal("0")) + (
            evidence.fee_quantity.decimal
        )
        sold_quantity = obligation.cumulative_sold_base_quantity + evidence.base_quantity.decimal
        if sold_quantity > obligation.paired_base_quantity:
            raise ValueError("paired sell exceeds its cumulative obligation")
        obligation = PairObligation(
            obligation_id=obligation.obligation_id,
            origin_order_id=obligation.origin_order_id,
            origin_epoch_id=obligation.origin_epoch_id,
            origin_rung_id=obligation.origin_rung_id,
            paired_rung_id=obligation.paired_rung_id,
            paired_order_id=obligation.paired_order_id,
            lot_id=obligation.lot_id,
            base_asset=obligation.base_asset,
            quote_asset=obligation.quote_asset,
            fixed_quote_principal=obligation.fixed_quote_principal,
            cumulative_net_base_quantity=obligation.cumulative_net_base_quantity,
            paired_base_quantity=obligation.paired_base_quantity,
            residual_base_quantity=obligation.residual_base_quantity,
            cumulative_sold_base_quantity=sold_quantity,
            acquisition_quote_quantity=obligation.acquisition_quote_quantity,
            proceeds_quote_quantity=obligation.proceeds_quote_quantity
            + evidence.quote_quantity.decimal,
            attributable_fees=_sorted_fees(fees),
        )
        obligations[obligation.obligation_id] = obligation
    return tuple(fills), obligations, cycles, residuals


def _proportional_part(
    quantity: Decimal,
    numerator: Decimal,
    denominator: Decimal,
) -> Decimal:
    if quantity == 0 or numerator == 0:
        return Decimal("0")
    if denominator <= 0 or numerator > denominator:
        raise ValueError("proportional allocation bounds are invalid")
    exponent = quantity.as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError("proportional allocation requires a finite decimal")
    exact_units = (
        Fraction(quantity)
        * Fraction(numerator)
        / Fraction(denominator)
        / Fraction(Decimal((0, (1,), exponent)))
    )
    return _decimal_units(exact_units.numerator // exact_units.denominator, exponent)


def _complete_ready_cycles(
    orders: dict[str, ManagedOrderRecord],
    fills: tuple[FillRecord, ...],
    obligations: Mapping[str, PairObligation],
    cycles: dict[str, CompletedCycle],
    residuals: dict[str, ResidualInventory],
) -> None:
    for obligation in obligations.values():
        origin_order = orders[obligation.origin_order_id]
        paired_order = orders.get(obligation.paired_order_id)
        residual_id = content_identity("paired-residual/v1", obligation.obligation_id)
        residual = residuals.get(residual_id)
        if residual is not None and origin_order.state in _TERMINAL_ORDER_STATES:
            residuals[residual_id] = ResidualInventory(
                residual_id=residual.residual_id,
                pair_obligation_id=residual.pair_obligation_id,
                lot_id=residual.lot_id,
                origin_epoch_id=residual.origin_epoch_id,
                native_asset=residual.native_asset,
                quantity=residual.quantity,
                classification="RETAINED_RESIDUAL",
            )
        if (
            obligation.paired_base_quantity <= 0
            or paired_order is None
            or origin_order.state not in _TERMINAL_ORDER_STATES
            or paired_order.state not in _TERMINAL_ORDER_STATES
            or obligation.cumulative_sold_base_quantity != obligation.paired_base_quantity
        ):
            continue
        cycle_id = content_identity("completed-grid-cycle/v1", obligation.obligation_id)
        if cycle_id in cycles:
            continue
        acquisition = sum(
            (
                _proportional_part(
                    item.quote_quantity,
                    obligation.paired_base_quantity,
                    obligation.cumulative_net_base_quantity,
                )
                for item in fills
                if item.order_id == obligation.origin_order_id
            ),
            Decimal("0"),
        )
        attributable_map: dict[str, Decimal] = {}
        for item in fills:
            if item.order_id == obligation.origin_order_id:
                fee = _proportional_part(
                    item.fee_quantity,
                    obligation.paired_base_quantity,
                    obligation.cumulative_net_base_quantity,
                )
            elif item.paired_obligation_id == obligation.obligation_id:
                fee = item.fee_quantity
            else:
                continue
            attributable_map[item.fee_asset] = (
                attributable_map.get(item.fee_asset, Decimal("0")) + fee
            )
        attributable = _sorted_fees(attributable_map)
        quote_fees = sum(
            (quantity for asset, quantity in attributable if asset == obligation.quote_asset),
            Decimal("0"),
        )
        replacement_order_id = content_identity(
            "fixed-principal-replacement/v1", obligation.obligation_id
        )
        cycles[cycle_id] = CompletedCycle(
            cycle_id=cycle_id,
            pair_obligation_id=obligation.obligation_id,
            origin_epoch_id=obligation.origin_epoch_id,
            lot_id=obligation.lot_id,
            acquisition_quote_quantity=acquisition,
            proceeds_quote_quantity=obligation.proceeds_quote_quantity,
            attributable_fees=attributable,
            realized_quote_result=obligation.proceeds_quote_quantity - acquisition - quote_fees,
            replacement_order_id=replacement_order_id,
            fixed_quote_principal=obligation.fixed_quote_principal,
        )
        replacement = ManagedOrderRecord(
            order_id=replacement_order_id,
            grid_plan_epoch_id=origin_order.grid_plan_epoch_id,
            rung_id=origin_order.rung_id,
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset=origin_order.base_asset,
            quote_asset=origin_order.quote_asset,
            requested_base_quantity=origin_order.requested_base_quantity,
            fixed_quote_principal=origin_order.fixed_quote_principal,
            paired_rung_id=origin_order.paired_rung_id,
            paired_price=origin_order.paired_price,
            venue_quantity_step=origin_order.venue_quantity_step,
            venue_minimum_quantity=origin_order.venue_minimum_quantity,
            lot_id=content_identity("replacement-lot/v1", obligation.obligation_id),
            paired_obligation_id=None,
            cumulative_base_quantity=Decimal("0"),
            cumulative_net_base_quantity=Decimal("0"),
        )
        _assert_rung_occupancy(orders, replacement)
        orders[replacement_order_id] = replacement


def _validate_batch_balance(postings: Iterable[AssetPosting]) -> None:
    totals: dict[str, Decimal] = {}
    for item in postings:
        totals[item.native_asset] = (
            totals.get(item.native_asset, Decimal("0")) + item.amount.decimal
        )
    if any(total != 0 for total in totals.values()):
        raise ValueError("posting balance invariant failed")


def _validate_projection(
    *,
    balances: Mapping[tuple[str, Account], Decimal],
    reservations: tuple[ReservationRecord, ...],
    lots: tuple[InventoryLot, ...],
) -> None:
    assets = {asset for asset, _ in balances}
    for asset in assets:
        total = sum(
            (quantity for (candidate, _), quantity in balances.items() if candidate == asset),
            Decimal("0"),
        )
        if total != 0:
            raise ValueError("native asset conservation invariant failed")
    if any(
        quantity < 0 for (_, account), quantity in balances.items() if account in _OWNED_ACCOUNTS
    ):
        raise ValueError("allocation ownership invariant failed")

    reservation_totals: dict[str, Decimal] = {}
    for item in reservations:
        reservation_totals[item.native_asset] = (
            reservation_totals.get(item.native_asset, Decimal("0")) + item.quantity
        )
    for asset in assets | set(reservation_totals):
        reserved_balance = balances.get((asset, Account.RESERVED), Decimal("0"))
        if reserved_balance != reservation_totals.get(asset, Decimal("0")):
            raise ValueError("reservation coverage invariant failed")

    for account in _LOT_ACCOUNTS:
        lot_totals: dict[str, Decimal] = {}
        for lot in lots:
            quantity = (
                lot.inventory_quantity if account is Account.INVENTORY else lot.retained_quantity
            )
            lot_totals[lot.native_asset] = lot_totals.get(lot.native_asset, Decimal("0")) + quantity
        for asset in assets | set(lot_totals):
            if balances.get((asset, account), Decimal("0")) != lot_totals.get(asset, Decimal("0")):
                raise ValueError("allocation ownership lot provenance invariant failed")

    for asset in assets:
        required = balances.get((asset, Account.BOOTSTRAP_REQUIREMENT), Decimal("0"))
        backing = balances.get((asset, Account.INVENTORY), Decimal("0")) + balances.get(
            (asset, Account.RESERVED), Decimal("0")
        )
        if required < 0 or backing < required:
            raise ValueError("bootstrap backing invariant failed")


def _validate_cycle_projection(
    *,
    orders: Mapping[str, ManagedOrderRecord],
    fills: tuple[FillRecord, ...],
    obligations: Mapping[str, PairObligation],
    cycles: Mapping[str, CompletedCycle],
    residuals: Mapping[str, ResidualInventory],
    lots: tuple[InventoryLot, ...],
) -> None:
    effective_slots = [
        (item.grid_plan_epoch_id, item.rung_id)
        for item in orders.values()
        if item.state in _EFFECTIVE_ORDER_STATES
    ]
    if len(effective_slots) != len(set(effective_slots)):
        raise ValueError("managed order occupancy invariant failed")
    if len({item.fill_id for item in fills}) != len(fills):
        raise ValueError("fill identity invariant failed")
    for order in orders.values():
        order_fills = [item for item in fills if item.order_id == order.order_id]
        cumulative = sum((item.base_quantity for item in order_fills), Decimal("0"))
        cumulative_net = sum((item.net_base_quantity for item in order_fills), Decimal("0"))
        if (
            cumulative != order.cumulative_base_quantity
            or cumulative_net != order.cumulative_net_base_quantity
            or cumulative < 0
            or cumulative > order.requested_base_quantity
        ):
            raise ValueError("order fill monotonicity invariant failed")
        if any(
            item.grid_plan_epoch_id != order.grid_plan_epoch_id
            or item.origin_epoch_id != order.grid_plan_epoch_id
            or item.lot_id != order.lot_id
            for item in order_fills
        ):
            raise ValueError("order fill epoch provenance invariant failed")
    lot_map = {item.lot_id: item for item in lots}
    for obligation in obligations.values():
        origin = orders.get(obligation.origin_order_id)
        paired = orders.get(obligation.paired_order_id)
        paired_fills = [
            item for item in fills if item.paired_obligation_id == obligation.obligation_id
        ]
        if (
            origin is None
            or origin.grid_plan_epoch_id != obligation.origin_epoch_id
            or origin.lot_id != obligation.lot_id
            or obligation.cumulative_net_base_quantity
            != obligation.paired_base_quantity + obligation.residual_base_quantity
            or obligation.cumulative_sold_base_quantity > obligation.paired_base_quantity
            or (obligation.paired_base_quantity > 0 and paired is None)
            or (
                paired is not None
                and (
                    paired.paired_obligation_id != obligation.obligation_id
                    or paired.grid_plan_epoch_id != obligation.origin_epoch_id
                )
            )
            or sum((item.base_quantity for item in paired_fills), Decimal("0"))
            != obligation.cumulative_sold_base_quantity
        ):
            raise ValueError("paired cycle provenance invariant failed")
    for cycle in cycles.values():
        cycle_obligation = obligations.get(cycle.pair_obligation_id)
        if (
            cycle_obligation is None
            or cycle.origin_epoch_id != cycle_obligation.origin_epoch_id
            or cycle.lot_id != cycle_obligation.lot_id
            or cycle.fixed_quote_principal != cycle_obligation.fixed_quote_principal
        ):
            raise ValueError("completed cycle provenance invariant failed")
    for residual in residuals.values():
        residual_obligation = obligations.get(residual.pair_obligation_id)
        lot = lot_map.get(residual.lot_id)
        if (
            residual_obligation is None
            or lot is None
            or residual.origin_epoch_id != residual_obligation.origin_epoch_id
            or residual.native_asset != residual_obligation.base_asset
            or residual.quantity != residual_obligation.residual_base_quantity
            or residual.quantity <= 0
            or lot.inventory_quantity + lot.retained_quantity < residual.quantity
        ):
            raise ValueError("retained residual ownership invariant failed")


def _rebind_virtual_order_reservation(
    reservations: tuple[ReservationRecord, ...],
    *,
    virtual_order_id: str,
    accepted_order_id: str,
) -> tuple[ReservationRecord, ...]:
    matches = [item for item in reservations if item.order_id == virtual_order_id]
    if len(matches) > 1:
        raise ValueError("virtual order has ambiguous active reservations")
    destinations = [item for item in reservations if item.order_id == accepted_order_id]
    if destinations:
        raise ValueError("accepted order already has a conflicting reservation")
    if not matches:
        return reservations
    reservation = matches[0]
    if reservation.state is not ReservationState.ACTIVE:
        raise ValueError("virtual order reservation is not active")
    return tuple(
        replace(item, order_id=accepted_order_id)
        if item.obligation_id == reservation.obligation_id
        else item
        for item in reservations
    )


def apply_posting_batch(
    projection: AllocationProjection, batch: PostingBatch
) -> AllocationProjection:
    if batch.run_id != projection.run_id or batch.allocation_id != projection.allocation_id:
        raise ValueError("posting batch run or allocation does not own this subledger")
    if batch.paired_order_binding_evidence is not None and _binding_is_idempotent(
        projection, batch.paired_order_binding_evidence
    ):
        return projection
    if batch.replacement_order_binding_evidence is not None and _replacement_binding_is_idempotent(
        projection, batch.replacement_order_binding_evidence
    ):
        return projection
    if (
        batch.replacement_suppression_evidence is not None
        and batch.replacement_suppression_evidence in projection.replacement_suppressions
    ):
        return projection
    if batch.fill_evidence is not None:
        duplicate = next(
            (item for item in projection.fills if item.fill_id == batch.fill_evidence.fill_id),
            None,
        )
        if duplicate is not None:
            evidence = batch.fill_evidence
            if (
                duplicate.order_id,
                duplicate.grid_plan_epoch_id,
                duplicate.side,
                duplicate.base_asset,
                duplicate.quote_asset,
                duplicate.base_quantity,
                duplicate.quote_quantity,
                duplicate.fee_asset,
                duplicate.fee_quantity,
                duplicate.lot_id,
                duplicate.origin_epoch_id,
                duplicate.order_state,
                duplicate.paired_obligation_id,
            ) != (
                evidence.order_id,
                evidence.grid_plan_epoch_id,
                evidence.side,
                evidence.base_asset,
                evidence.quote_asset,
                evidence.base_quantity.decimal,
                evidence.quote_quantity.decimal,
                evidence.fee_asset,
                evidence.fee_quantity.decimal,
                evidence.lot_id,
                evidence.origin_epoch_id,
                evidence.order_state,
                evidence.paired_obligation_id,
            ):
                raise ValueError("duplicate fill identity has conflicting economics")
            return projection
    if batch.processing_position != projection.processing_position + 1:
        raise ValueError("posting batch processing position is not contiguous")
    if (
        any(item.cause is PostingCause.ALLOCATION_FUNDING for item in batch.postings)
        and projection.processing_position != 0
    ):
        raise ValueError("allocation funding is allowed only in the initial atomic batch")

    _validate_batch_balance(batch.postings)
    balances = {(item.native_asset, item.account): item.quantity for item in projection.balances}
    for item in batch.postings:
        key = (item.native_asset, item.account)
        balances[key] = balances.get(key, Decimal("0")) + item.amount.decimal
    reservations = _apply_reservations(projection, batch.postings)
    lots = _apply_lots(projection, batch.postings)
    _validate_projection(balances=balances, reservations=reservations, lots=lots)
    orders = {item.order_id: item for item in projection.managed_orders}
    paired_virtual_order_id = None
    if batch.paired_order_binding_evidence is not None:
        obligation = next(
            (
                item
                for item in projection.pair_obligations
                if item.obligation_id == batch.paired_order_binding_evidence.obligation_id
            ),
            None,
        )
        paired_virtual_order_id = obligation.paired_order_id if obligation is not None else None
    obligations = _apply_paired_order_binding(
        projection,
        batch.paired_order_binding_evidence,
        orders,
    )
    restoration = batch.paired_sell_restoration
    if restoration is not None:
        expected, successor, obligation = _restored_sell(
            projection, restoration, batch.source_event_id, batch.event_time
        )
        if batch != expected:
            raise ValueError("paired SELL reservation differs from released obligation")
        orders[successor.order_id] = successor
        obligations[obligation.obligation_id] = obligation
    if paired_virtual_order_id is not None and batch.paired_order_binding_evidence is not None:
        reservations = _rebind_virtual_order_reservation(
            reservations,
            virtual_order_id=paired_virtual_order_id,
            accepted_order_id=batch.paired_order_binding_evidence.accepted_order_id,
        )
    replacement_virtual_order_id = None
    if batch.replacement_order_binding_evidence is not None:
        cycle = next(
            (
                item
                for item in projection.completed_cycles
                if item.cycle_id == batch.replacement_order_binding_evidence.cycle_id
            ),
            None,
        )
        replacement_virtual_order_id = cycle.replacement_order_id if cycle is not None else None
    cycles = _apply_replacement_order_binding(
        projection,
        batch.replacement_order_binding_evidence,
        orders,
    )
    if (
        replacement_virtual_order_id is not None
        and batch.replacement_order_binding_evidence is not None
    ):
        reservations = _rebind_virtual_order_reservation(
            reservations,
            virtual_order_id=replacement_virtual_order_id,
            accepted_order_id=batch.replacement_order_binding_evidence.accepted_order_id,
        )
    suppressions = _apply_replacement_suppression(
        projection, batch.replacement_suppression_evidence, orders, batch.event_time
    )
    orders = _apply_managed_order_evidence(
        projection,
        batch.managed_order_evidence,
        orders,
    )
    fills, obligations, cycles, residuals = _apply_fill_evidence(
        replace(
            projection,
            pair_obligations=tuple(obligations.values()),
            completed_cycles=tuple(cycles.values()),
        ),
        batch.fill_evidence,
        orders,
        resize_virtual_pair_on_completion=batch.resize_virtual_pair_on_completion,
    )
    fill_event_contexts = projection.fill_event_contexts
    if batch.fill_evidence is not None and batch.source_bar_index is not None:
        fill_event_contexts = tuple(
            sorted(
                (
                    *fill_event_contexts,
                    (
                        batch.fill_evidence.fill_id,
                        batch.processing_position,
                        batch.source_bar_index,
                        batch.event_time,
                    ),
                ),
                key=lambda item: item[0],
            )
        )
    _complete_ready_cycles(orders, fills, obligations, cycles, residuals)
    if batch.retiring_epoch_checkpoint is not None:
        # A retiring epoch cannot create new exposure. Only the virtual order
        # created by this exact completed cycle is eligible for suppression.
        fill = batch.fill_evidence
        if fill is None or not fill.paired_obligation_id:
            raise ValueError("missing retirement execution")
        pair = obligations[fill.paired_obligation_id]
        cycle_id = content_identity("completed-grid-cycle/v1", pair.obligation_id)
        cycle = cycles.get(cycle_id)
        virtual_id = content_identity("fixed-principal-replacement/v1", pair.obligation_id)
        virtual = orders.get(virtual_id)
        if not (
            cycle
            and cycle.replacement_order_id == virtual_id
            and pair.paired_order_id == fill.order_id
            and pair.origin_epoch_id == fill.grid_plan_epoch_id
            and virtual
            and virtual.state is ManagedOrderState.ACTIVE
            and virtual.side == "BUY"
            and not virtual.cumulative_base_quantity
            and all(o.order_id != virtual_id for o in projection.managed_orders)
            and all(r.order_id != virtual_id for r in reservations)
        ):
            raise ValueError("epoch retirement requires an unbound new replacement")
        orders[virtual_id] = _replace_order(virtual, state=ManagedOrderState.SUPPRESSED)
    _validate_cycle_projection(
        orders=orders,
        fills=fills,
        obligations=obligations,
        cycles=cycles,
        residuals=residuals,
        lots=lots,
    )
    return AllocationProjection(
        schema_version="allocation-projection/v1",
        run_id=projection.run_id,
        allocation_id=projection.allocation_id,
        processing_position=batch.processing_position,
        balances=_sorted_balances(balances),
        reservations=reservations,
        lots=lots,
        replay_fingerprint=content_identity(
            "allocation-replay/v1",
            {
                "prior_fingerprint": projection.replay_fingerprint,
                "batch_id": batch.batch_id,
            },
        ),
        last_batch=batch,
        last_invariants=InvariantResult(
            schema_version="allocation-invariants/v1",
            checks=_INVARIANT_CHECKS,
            passed=True,
        ),
        managed_orders=tuple(
            sorted(
                orders.values(),
                key=lambda item: (
                    item.grid_plan_epoch_id,
                    item.rung_id,
                    item.order_id,
                ),
            )
        ),
        fills=tuple(sorted(fills, key=lambda item: item.fill_id)),
        pair_obligations=tuple(sorted(obligations.values(), key=lambda item: item.obligation_id)),
        completed_cycles=tuple(sorted(cycles.values(), key=lambda item: item.cycle_id)),
        residuals=tuple(sorted(residuals.values(), key=lambda item: item.residual_id)),
        replacement_suppressions=suppressions,
        fill_event_contexts=fill_event_contexts,
    )


def _posting(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    native_asset: str,
    account: Account,
    amount: ExactDecimal,
    cause: PostingCause,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    transition_id: str | None = None,
    order_id: str | None = None,
    fill_id: str | None = None,
    cycle_id: str | None = None,
    obligation_id: str | None = None,
    reservation_state: ReservationState | None = None,
    lot_id: str | None = None,
    origin_epoch_id: str | None = None,
    paired_lot_id: str | None = None,
) -> AssetPosting:
    return AssetPosting(
        schema_version="asset-posting/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        grid_plan_epoch_id=grid_plan_epoch_id,
        native_asset=native_asset,
        account=account,
        amount=amount,
        cause=cause,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        transition_id=transition_id,
        order_id=order_id,
        fill_id=fill_id,
        cycle_id=cycle_id,
        obligation_id=obligation_id,
        reservation_state=reservation_state,
        lot_id=lot_id,
        origin_epoch_id=origin_epoch_id,
        paired_lot_id=paired_lot_id,
    )


def allocation_funding_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    assets: Mapping[str, ExactDecimal],
    inventory_assets: set[str] | frozenset[str] = frozenset(),
) -> PostingBatch:
    postings: list[AssetPosting] = []
    for asset, amount in sorted(assets.items()):
        owned_account = Account.INVENTORY if asset in inventory_assets else Account.AVAILABLE
        lot_id = "lot:bootstrap" if owned_account is Account.INVENTORY else None
        origin_epoch_id = grid_plan_epoch_id if lot_id is not None else None
        postings.extend(
            (
                _posting(
                    run_id=run_id,
                    allocation_id=allocation_id,
                    grid_plan_epoch_id=grid_plan_epoch_id,
                    native_asset=asset,
                    account=Account.EXTERNAL,
                    amount=ExactDecimal.parse(
                        format(-amount.decimal, "f"), kind="native_asset_quantity"
                    ),
                    cause=PostingCause.ALLOCATION_FUNDING,
                    source_event_id=source_event_id,
                    event_time=event_time,
                    processing_position=processing_position,
                ),
                _posting(
                    run_id=run_id,
                    allocation_id=allocation_id,
                    grid_plan_epoch_id=grid_plan_epoch_id,
                    native_asset=asset,
                    account=owned_account,
                    amount=amount,
                    cause=PostingCause.ALLOCATION_FUNDING,
                    source_event_id=source_event_id,
                    event_time=event_time,
                    processing_position=processing_position,
                    lot_id=lot_id,
                    origin_epoch_id=origin_epoch_id,
                ),
            )
        )
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=tuple(postings),
    )


def _negated(value: ExactDecimal) -> ExactDecimal:
    return ExactDecimal.parse(format(-value.decimal, "f"), kind="native_asset_quantity")


def managed_order_state_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    order_id: str,
    rung_id: str,
    side: str,
    state: ManagedOrderState,
    base_asset: str,
    quote_asset: str,
    requested_base_quantity: ExactDecimal,
    fixed_quote_principal: ExactDecimal,
    paired_rung_id: str,
    paired_price: ExactDecimal,
    venue_quantity_step: ExactDecimal,
    venue_minimum_quantity: ExactDecimal,
    lot_id: str,
    paired_obligation_id: str | None = None,
) -> PostingBatch:
    evidence = ManagedOrderEvidence(
        order_id=order_id,
        grid_plan_epoch_id=grid_plan_epoch_id,
        rung_id=rung_id,
        side=side,
        state=state,
        base_asset=base_asset,
        quote_asset=quote_asset,
        requested_base_quantity=requested_base_quantity,
        fixed_quote_principal=fixed_quote_principal,
        paired_rung_id=paired_rung_id,
        paired_price=paired_price,
        venue_quantity_step=venue_quantity_step,
        venue_minimum_quantity=venue_minimum_quantity,
        lot_id=lot_id,
        paired_obligation_id=paired_obligation_id,
    )
    zero = ExactDecimal.parse("0", kind="native_asset_quantity")
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=(
            _posting(
                run_id=run_id,
                allocation_id=allocation_id,
                grid_plan_epoch_id=grid_plan_epoch_id,
                native_asset=base_asset,
                account=Account.MEMO_OFFSET,
                amount=zero,
                cause=PostingCause.MANAGED_ORDER_STATE,
                source_event_id=source_event_id,
                event_time=event_time,
                processing_position=processing_position,
                order_id=order_id,
            ),
        ),
        managed_order_evidence=evidence,
    )


def bind_paired_order_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    obligation_id: str,
    accepted_order_id: str,
    accepted_rung_id: str | None = None,
    accepted_base_quantity: ExactDecimal | None = None,
    accepted_price: ExactDecimal | None = None,
) -> PostingBatch:
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=(),
        paired_order_binding_evidence=PairedOrderBindingEvidence(
            obligation_id=obligation_id,
            accepted_order_id=accepted_order_id,
            grid_plan_epoch_id=grid_plan_epoch_id,
            accepted_rung_id=accepted_rung_id,
            accepted_base_quantity=accepted_base_quantity,
            accepted_price=accepted_price,
        ),
    )


def bind_replacement_order_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    cycle_id: str,
    accepted_order_id: str,
    accepted_rung_id: str | None = None,
    accepted_base_quantity: ExactDecimal | None = None,
    accepted_fixed_quote_principal: ExactDecimal | None = None,
) -> PostingBatch:
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=(),
        replacement_order_binding_evidence=ReplacementOrderBindingEvidence(
            cycle_id=cycle_id,
            accepted_order_id=accepted_order_id,
            grid_plan_epoch_id=grid_plan_epoch_id,
            accepted_rung_id=accepted_rung_id,
            accepted_base_quantity=accepted_base_quantity,
            accepted_fixed_quote_principal=accepted_fixed_quote_principal,
        ),
    )


def suppress_replacement_order_batch(
    *,
    run_id: str,
    allocation_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    evidence: ReplacementSuppressionEvidence,
) -> PostingBatch:
    if evidence.processing_position != processing_position:
        raise ValueError("replacement suppression evidence position conflicts with its batch")
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=(),
        replacement_suppression_evidence=evidence,
        source_bar_index=evidence.bar_index,
    )


def spot_fill_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    side: str,
    base_asset: str,
    quote_asset: str,
    base_quantity: ExactDecimal,
    quote_quantity: ExactDecimal,
    fee_asset: str,
    fee_quantity: ExactDecimal,
    order_id: str,
    fill_id: str,
    lot_id: str,
    origin_epoch_id: str,
    cycle_id: str | None = None,
    paired_lot_id: str | None = None,
    reservation_obligation_id: str | None = None,
    reservation_quantity: ExactDecimal | None = None,
    reservation_terminal: bool = True,
    bootstrap_requirement_release_quantity: ExactDecimal | None = None,
) -> PostingBatch:
    if side not in {"BUY", "SELL"}:
        raise ValueError("spot fill side must be BUY or SELL")
    if any(
        value.kind != "native_asset_quantity" or value.decimal < 0
        for value in (base_quantity, quote_quantity, fee_quantity)
    ):
        raise ValueError("spot fill quantities must be non-negative native assets")
    if (reservation_obligation_id is None) != (reservation_quantity is None):
        raise ValueError("reservation obligation and quantity must be supplied together")
    if reservation_obligation_id is not None:
        if not isinstance(reservation_obligation_id, str) or not reservation_obligation_id:
            raise ValueError("reservation obligation identity is required")
        if (
            not isinstance(reservation_quantity, ExactDecimal)
            or reservation_quantity.kind != "native_asset_quantity"
            or reservation_quantity.decimal < 0
        ):
            raise ValueError("reservation quantity must be a non-negative native asset quantity")
        if side == "BUY" and reservation_quantity.decimal < quote_quantity.decimal:
            raise ValueError("reserved quote is below actual quote fill")
        if side == "SELL":
            expected_reservation = base_quantity.decimal
            if fee_asset == base_asset:
                expected_reservation += fee_quantity.decimal
                if reservation_quantity.decimal != expected_reservation:
                    raise ValueError("base-fee reservation must equal sold base plus fee")
            elif reservation_quantity.decimal != expected_reservation:
                raise ValueError("quote-fee reservation must equal sold base")
    if bootstrap_requirement_release_quantity is not None:
        if (
            side != "SELL"
            or reservation_obligation_id is None
            or reservation_quantity is None
            or not isinstance(bootstrap_requirement_release_quantity, ExactDecimal)
            or bootstrap_requirement_release_quantity.kind != "native_asset_quantity"
            or bootstrap_requirement_release_quantity.decimal != reservation_quantity.decimal
        ):
            raise ValueError(
                "bootstrap requirement release must match a reserved Spot SELL quantity"
            )
    common: _PostingCommon = {
        "run_id": run_id,
        "allocation_id": allocation_id,
        "grid_plan_epoch_id": grid_plan_epoch_id,
        "source_event_id": source_event_id,
        "event_time": event_time,
        "processing_position": processing_position,
        "order_id": order_id,
        "fill_id": fill_id,
    }
    postings: list[AssetPosting]
    if side == "BUY":
        postings = []
        if reservation_obligation_id is not None:
            assert reservation_quantity is not None
            postings.append(
                _posting(
                    **common,
                    native_asset=quote_asset,
                    account=Account.RESERVED,
                    amount=_negated(reservation_quantity),
                    cause=PostingCause.RESERVATION_RELEASE,
                    obligation_id=reservation_obligation_id,
                    reservation_state=(
                        ReservationState.RECONCILED_TERMINAL
                        if reservation_terminal
                        else ReservationState.ACTIVE
                    ),
                )
            )
            unused_reservation = reservation_quantity.decimal - quote_quantity.decimal
            if reservation_terminal and unused_reservation > 0:
                postings.append(
                    _posting(
                        **common,
                        native_asset=quote_asset,
                        account=Account.AVAILABLE,
                        amount=ExactDecimal.parse(
                            format(unused_reservation, "f"), kind="native_asset_quantity"
                        ),
                        cause=PostingCause.RESERVATION_RELEASE,
                        obligation_id=reservation_obligation_id,
                        reservation_state=ReservationState.RECONCILED_TERMINAL,
                    )
                )
        else:
            postings.append(
                _posting(
                    **common,
                    native_asset=quote_asset,
                    account=Account.AVAILABLE,
                    amount=_negated(quote_quantity),
                    cause=PostingCause.FILL_PRINCIPAL,
                )
            )
        postings.extend(
            (
                _posting(
                    **common,
                    native_asset=quote_asset,
                    account=Account.EXTERNAL,
                    amount=quote_quantity,
                    cause=PostingCause.FILL_PRINCIPAL,
                ),
                _posting(
                    **common,
                    native_asset=base_asset,
                    account=Account.EXTERNAL,
                    amount=_negated(base_quantity),
                    cause=PostingCause.FILL_RECEIPT,
                ),
                _posting(
                    **common,
                    native_asset=base_asset,
                    account=Account.INVENTORY,
                    amount=base_quantity,
                    cause=PostingCause.FILL_RECEIPT,
                    lot_id=lot_id,
                    origin_epoch_id=origin_epoch_id,
                ),
            )
        )
        fee_account = Account.INVENTORY if fee_asset == base_asset else Account.AVAILABLE
        fee_lot_id = lot_id if fee_account is Account.INVENTORY else None
        fee_origin = origin_epoch_id if fee_lot_id is not None else None
    else:
        postings = []
        if reservation_obligation_id is not None:
            assert reservation_quantity is not None
            postings.append(
                _posting(
                    **common,
                    native_asset=base_asset,
                    account=Account.RESERVED,
                    amount=_negated(reservation_quantity),
                    cause=PostingCause.RESERVATION_RELEASE,
                    cycle_id=cycle_id,
                    obligation_id=reservation_obligation_id,
                    reservation_state=(
                        ReservationState.RECONCILED_TERMINAL
                        if reservation_terminal
                        else ReservationState.ACTIVE
                    ),
                    lot_id=lot_id,
                    origin_epoch_id=origin_epoch_id,
                    paired_lot_id=paired_lot_id,
                )
            )
            if bootstrap_requirement_release_quantity is not None:
                postings.extend(
                    (
                        _posting(
                            **common,
                            native_asset=base_asset,
                            account=Account.BOOTSTRAP_REQUIREMENT,
                            amount=_negated(bootstrap_requirement_release_quantity),
                            cause=PostingCause.BOOTSTRAP_REQUIREMENT,
                        ),
                        _posting(
                            **common,
                            native_asset=base_asset,
                            account=Account.MEMO_OFFSET,
                            amount=bootstrap_requirement_release_quantity,
                            cause=PostingCause.BOOTSTRAP_REQUIREMENT,
                        ),
                    )
                )
        else:
            postings.append(
                _posting(
                    **common,
                    native_asset=base_asset,
                    account=Account.INVENTORY,
                    amount=_negated(base_quantity),
                    cause=PostingCause.FILL_PRINCIPAL,
                    cycle_id=cycle_id,
                    lot_id=lot_id,
                    origin_epoch_id=origin_epoch_id,
                    paired_lot_id=paired_lot_id,
                )
            )
        postings.extend(
            (
                _posting(
                    **common,
                    native_asset=base_asset,
                    account=Account.EXTERNAL,
                    amount=base_quantity,
                    cause=PostingCause.FILL_PRINCIPAL,
                ),
                _posting(
                    **common,
                    native_asset=quote_asset,
                    account=Account.EXTERNAL,
                    amount=_negated(quote_quantity),
                    cause=PostingCause.FILL_RECEIPT,
                ),
                _posting(
                    **common,
                    native_asset=quote_asset,
                    account=Account.AVAILABLE,
                    amount=quote_quantity,
                    cause=PostingCause.FILL_RECEIPT,
                ),
            )
        )
        fee_account = Account.INVENTORY if fee_asset == base_asset else Account.AVAILABLE
        fee_lot_id = lot_id if fee_account is Account.INVENTORY else None
        fee_origin = origin_epoch_id if fee_lot_id is not None else None
        if reservation_obligation_id is not None and fee_asset == base_asset:
            fee_account = None
            fee_lot_id = None
            fee_origin = None
    if fee_account is not None:
        postings.append(
            _posting(
                **common,
                native_asset=fee_asset,
                account=fee_account,
                amount=_negated(fee_quantity),
                cause=PostingCause.FEE,
                cycle_id=cycle_id,
                lot_id=fee_lot_id,
                origin_epoch_id=fee_origin,
                paired_lot_id=(paired_lot_id if fee_account is Account.INVENTORY else None),
            )
        )
    postings.append(
        _posting(
            **common,
            native_asset=fee_asset,
            account=Account.FEE_EXPENSE,
            amount=fee_quantity,
            cause=PostingCause.FEE,
            cycle_id=cycle_id,
        )
    )
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=tuple(postings),
    )


def cumulative_grid_fill_batch(
    *,
    run_id: str,
    allocation_id: str,
    grid_plan_epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    side: str,
    base_asset: str,
    quote_asset: str,
    base_quantity: ExactDecimal,
    quote_quantity: ExactDecimal,
    fee_asset: str,
    fee_quantity: ExactDecimal,
    order_id: str,
    fill_id: str,
    lot_id: str,
    origin_epoch_id: str,
    order_state: ManagedOrderState,
    paired_obligation_id: str | None = None,
    source_bar_index: int | None = None,
    reservation_obligation_id: str | None = None,
    reservation_quantity: ExactDecimal | None = None,
    reservation_terminal: bool = True,
    bootstrap_requirement_release_quantity: ExactDecimal | None = None,
) -> PostingBatch:
    if (
        reservation_obligation_id is not None
        and reservation_terminal
        and order_state is not ManagedOrderState.FILLED
    ):
        raise ValueError("terminal reserved settlement requires a filled order state")
    if (
        reservation_obligation_id is not None
        and not reservation_terminal
        and order_state
        not in {
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.FILLED,
        }
    ):
        raise ValueError("partial reserved settlement requires a filled order state")
    cycle_id = (
        content_identity("completed-grid-cycle/v1", paired_obligation_id)
        if side == "SELL" and paired_obligation_id is not None
        else None
    )
    posting_batch = spot_fill_batch(
        run_id=run_id,
        allocation_id=allocation_id,
        grid_plan_epoch_id=grid_plan_epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        side=side,
        base_asset=base_asset,
        quote_asset=quote_asset,
        base_quantity=base_quantity,
        quote_quantity=quote_quantity,
        fee_asset=fee_asset,
        fee_quantity=fee_quantity,
        order_id=order_id,
        fill_id=fill_id,
        lot_id=lot_id,
        origin_epoch_id=origin_epoch_id,
        cycle_id=cycle_id,
        paired_lot_id=lot_id if cycle_id is not None else None,
        reservation_obligation_id=reservation_obligation_id,
        reservation_quantity=reservation_quantity,
        reservation_terminal=reservation_terminal,
        bootstrap_requirement_release_quantity=bootstrap_requirement_release_quantity,
    )
    return PostingBatch(
        schema_version=posting_batch.schema_version,
        run_id=posting_batch.run_id,
        allocation_id=posting_batch.allocation_id,
        source_event_id=posting_batch.source_event_id,
        event_time=posting_batch.event_time,
        processing_position=posting_batch.processing_position,
        postings=posting_batch.postings,
        fill_evidence=FillEvidence(
            fill_id=fill_id,
            order_id=order_id,
            grid_plan_epoch_id=grid_plan_epoch_id,
            side=side,
            base_asset=base_asset,
            quote_asset=quote_asset,
            base_quantity=base_quantity,
            quote_quantity=quote_quantity,
            fee_asset=fee_asset,
            fee_quantity=fee_quantity,
            lot_id=lot_id,
            origin_epoch_id=origin_epoch_id,
            order_state=order_state,
            paired_obligation_id=paired_obligation_id,
        ),
        source_bar_index=source_bar_index,
    )


def restore_paired_sell_batch(
    *,
    allocation: AllocationProjection,
    cancelled_order_id: str,
    order_id: str,
    reservation_id: str,
    source_event_id: str,
    event_time: DomainTime,
) -> PostingBatch:
    """Reserve only unsold paired base. This event grants no dispatch authority."""
    evidence = PairedSellRestoration(
        allocation.fingerprint, cancelled_order_id, order_id, reservation_id
    )
    return _restored_sell(allocation, evidence, source_event_id, event_time)[0]


def _restored_sell(
    allocation: AllocationProjection,
    evidence: PairedSellRestoration,
    source_event_id: str,
    event_time: DomainTime,
) -> tuple[PostingBatch, ManagedOrderRecord, PairObligation]:
    if not all(
        isinstance(value, str) and value.strip()
        for value in (evidence.order_id, evidence.reservation_id, source_event_id)
    ) or not isinstance(event_time, DomainTime):
        raise ValueError("paired SELL restoration requires command and reservation identity")
    if (
        not allocation.last_invariants.passed
        or evidence.projection_fingerprint != allocation.fingerprint
    ):
        raise ValueError("paired SELL restoration requires the exact source projection")
    (old,) = [o for o in allocation.managed_orders if o.order_id == evidence.cancelled_order_id]
    (pair,) = [p for p in allocation.pair_obligations if p.paired_order_id == old.order_id]
    (released,) = [r for r in allocation.reservations if r.order_id == old.order_id]
    lot = allocation.lot(pair.lot_id)
    buy = allocation.managed_order(pair.origin_order_id)
    quantity = pair.paired_base_quantity - pair.cumulative_sold_base_quantity
    if not (
        old.side == "SELL"
        and old.state is ManagedOrderState.CANCELLED
        and old.paired_obligation_id == pair.obligation_id
        and old.rung_id == pair.paired_rung_id == buy.paired_rung_id
        and old.paired_rung_id == pair.origin_rung_id == buy.rung_id
        and old.paired_price == buy.paired_price > 0
        and old.fixed_quote_principal == pair.fixed_quote_principal == buy.fixed_quote_principal
        and lot.lot_id == old.lot_id == buy.lot_id
        and old.base_asset
        == buy.base_asset
        == pair.base_asset
        == lot.native_asset
        == released.native_asset
        and old.quote_asset == buy.quote_asset == pair.quote_asset
        and lot.origin_epoch_id
        == old.grid_plan_epoch_id
        == pair.origin_epoch_id
        == buy.grid_plan_epoch_id
        == released.grid_plan_epoch_id
        and buy.side == "BUY"
        and buy.state in _TERMINAL_ORDER_STATES
        and released.state is ReservationState.RECONCILED_TERMINAL
        and not released.quantity
        and not lot.retained_quantity
        and Fraction(lot.inventory_quantity)
        == Fraction(quantity) + Fraction(pair.residual_base_quantity)
        and Fraction(old.requested_base_quantity) - Fraction(old.cumulative_base_quantity)
        == Fraction(quantity)
        and quantity >= old.venue_minimum_quantity
        and quantity > 0
        and old.venue_quantity_step > 0
        and not Fraction(quantity) % Fraction(old.venue_quantity_step)
        and not any(
            r.obligation_id == evidence.reservation_id or r.order_id == evidence.order_id
            for r in allocation.reservations
        )
        and not any(o.order_id == evidence.order_id for o in allocation.managed_orders)
    ):
        raise ValueError("paired SELL restoration conflicts with released order or lot")
    successor = replace(
        old,
        order_id=evidence.order_id,
        state=ManagedOrderState.ACTIVE,
        requested_base_quantity=quantity,
        cumulative_base_quantity=Decimal(0),
        cumulative_net_base_quantity=Decimal(0),
    )
    _assert_rung_occupancy({o.order_id: o for o in allocation.managed_orders}, successor)
    # Reverse the terminal release into a new reservation. The original
    # reservation and any untradeable residual remain untouched.
    amount = ExactDecimal.parse(format(quantity, "f"), kind="native_asset_quantity")
    position = allocation.processing_position + 1

    def entry(account: Account, units: ExactDecimal) -> AssetPosting:
        reserve = account in (Account.INVENTORY, Account.RESERVED)
        return _posting(
            run_id=allocation.run_id,
            allocation_id=allocation.allocation_id,
            grid_plan_epoch_id=pair.origin_epoch_id,
            source_event_id=source_event_id,
            event_time=event_time,
            processing_position=position,
            native_asset=pair.base_asset,
            account=account,
            amount=units,
            cause=PostingCause.RESERVATION if reserve else PostingCause.BOOTSTRAP_REQUIREMENT,
            order_id=successor.order_id if reserve else None,
            obligation_id=evidence.reservation_id if reserve else None,
            reservation_state=ReservationState.ACTIVE if reserve else None,
            lot_id=pair.lot_id if reserve else None,
            origin_epoch_id=pair.origin_epoch_id if reserve else None,
        )

    batch = PostingBatch(
        schema_version="posting-batch/v1",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=position,
        postings=(
            entry(Account.INVENTORY, _negated(amount)),
            entry(Account.RESERVED, amount),
            entry(Account.BOOTSTRAP_REQUIREMENT, amount),
            entry(Account.MEMO_OFFSET, _negated(amount)),
        ),
        paired_sell_restoration=evidence,
    )
    return (
        batch,
        successor,
        replace(pair, paired_order_id=successor.order_id),
    )


def reservation_release_batch(
    *,
    allocation: AllocationProjection,
    order_id: str,
    source_event_id: str,
    event_time: DomainTime,
    terminal_order_state: ManagedOrderState = ManagedOrderState.CANCELLED,
) -> PostingBatch:
    """Release an order's remaining reservation after a confirmed terminal update.

    The release is derived from the durable allocation projection and carries
    managed-order state in the same posting batch. This supports partial-fill
    cancellation without replaying or inventing a fill.
    """
    if type(allocation) is not AllocationProjection or not allocation.last_invariants.passed:
        raise ValueError("reservation release requires a passing allocation projection")
    if terminal_order_state not in {
        ManagedOrderState.CANCELLED,
        ManagedOrderState.FILLED,
        ManagedOrderState.RECONCILED_TERMINAL,
    }:
        raise ValueError("reservation release requires a terminal managed-order state")
    orders = [item for item in allocation.managed_orders if item.order_id == order_id]
    reservations = [item for item in allocation.reservations if item.order_id == order_id]
    if len(orders) != 1 or len(reservations) != 1:
        raise ValueError("reservation release requires one managed order and reservation")
    order = orders[0]
    reservation = reservations[0]
    if order.state not in _EFFECTIVE_ORDER_STATES or reservation.state not in {
        ReservationState.ACTIVE,
        ReservationState.CANCELLATION_PENDING,
        ReservationState.OUTCOME_UNKNOWN,
    }:
        if (
            order.state is terminal_order_state
            and reservation.state is ReservationState.RECONCILED_TERMINAL
        ):
            raise ValueError("reservation release already reconciled")
        raise ValueError("reservation release requires an effective order and unsettled reserve")
    if reservation.quantity < 0 or reservation.native_asset not in {
        order.base_asset,
        order.quote_asset,
    }:
        raise ValueError("reservation asset conflicts with the managed Spot order")

    processing_position = allocation.processing_position + 1
    quantity = ExactDecimal.parse(format(reservation.quantity, "f"), kind="native_asset_quantity")
    common: _ReleaseCommon = {
        "run_id": allocation.run_id,
        "allocation_id": allocation.allocation_id,
        "grid_plan_epoch_id": order.grid_plan_epoch_id,
        "source_event_id": source_event_id,
        "event_time": event_time,
        "processing_position": processing_position,
        "order_id": order.order_id,
        "obligation_id": reservation.obligation_id,
    }
    postings = [
        _posting(
            **common,
            native_asset=reservation.native_asset,
            account=Account.RESERVED,
            amount=_negated(quantity),
            cause=PostingCause.RESERVATION_RELEASE,
            reservation_state=ReservationState.RECONCILED_TERMINAL,
            lot_id=order.lot_id if order.side == "SELL" else None,
            origin_epoch_id=order.grid_plan_epoch_id if order.side == "SELL" else None,
        )
    ]
    if order.side == "BUY":
        postings.append(
            _posting(
                **common,
                native_asset=order.quote_asset,
                account=Account.AVAILABLE,
                amount=quantity,
                cause=PostingCause.RESERVATION_RELEASE,
            )
        )
    else:
        postings.extend(
            (
                _posting(
                    **common,
                    native_asset=order.base_asset,
                    account=Account.INVENTORY,
                    amount=quantity,
                    cause=PostingCause.RESERVATION_RELEASE,
                    lot_id=order.lot_id,
                    origin_epoch_id=order.grid_plan_epoch_id,
                ),
                _posting(
                    **common,
                    native_asset=order.base_asset,
                    account=Account.BOOTSTRAP_REQUIREMENT,
                    amount=_negated(quantity),
                    cause=PostingCause.BOOTSTRAP_REQUIREMENT,
                ),
                _posting(
                    **common,
                    native_asset=order.base_asset,
                    account=Account.MEMO_OFFSET,
                    amount=quantity,
                    cause=PostingCause.BOOTSTRAP_REQUIREMENT,
                ),
            )
        )
    state_batch = managed_order_state_batch(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        grid_plan_epoch_id=order.grid_plan_epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        order_id=order.order_id,
        rung_id=order.rung_id,
        side=order.side,
        state=terminal_order_state,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        requested_base_quantity=ExactDecimal.parse(
            format(order.requested_base_quantity, "f"), kind="native_asset_quantity"
        ),
        fixed_quote_principal=ExactDecimal.parse(
            format(order.fixed_quote_principal, "f"), kind="native_asset_quantity"
        ),
        paired_rung_id=order.paired_rung_id,
        paired_price=ExactDecimal.parse(
            format(order.paired_price, "f"), kind="native_asset_quantity"
        ),
        venue_quantity_step=ExactDecimal.parse(
            format(order.venue_quantity_step, "f"), kind="native_asset_quantity"
        ),
        venue_minimum_quantity=ExactDecimal.parse(
            format(order.venue_minimum_quantity, "f"), kind="native_asset_quantity"
        ),
        lot_id=order.lot_id,
        paired_obligation_id=order.paired_obligation_id,
    )
    return replace(state_batch, postings=tuple((*state_batch.postings, *postings)))


@dataclass(frozen=True, slots=True)
class ValuationObservation:
    schema_version: str
    native_asset: str
    quote_asset: str
    current_rate: ExactDecimal
    conservative_liquidation_rate: ExactDecimal

    def __post_init__(self) -> None:
        if self.schema_version != "valuation-observation/v1":
            raise ValueError("unsupported valuation observation schema")
        if self.native_asset == self.quote_asset:
            raise ValueError("quote asset does not require a valuation observation")
        if any(
            value.kind != "valuation_rate" or value.decimal < 0
            for value in (self.current_rate, self.conservative_liquidation_rate)
        ):
            raise ValueError("valuation rates must be non-negative exact rates")
        if self.conservative_liquidation_rate.decimal > self.current_rate.decimal:
            raise ValueError("conservative liquidation rate cannot exceed current rate")

    @classmethod
    def create(
        cls,
        native_asset: str,
        quote_asset: str,
        current_rate: str,
        conservative_liquidation_rate: str,
    ) -> ValuationObservation:
        return cls(
            schema_version="valuation-observation/v1",
            native_asset=native_asset,
            quote_asset=quote_asset,
            current_rate=ExactDecimal.parse(current_rate, kind="valuation_rate"),
            conservative_liquidation_rate=ExactDecimal.parse(
                conservative_liquidation_rate, kind="valuation_rate"
            ),
        )


@dataclass(frozen=True, slots=True)
class EquityProjection:
    schema_version: str
    projection: str
    quote_asset: str
    amount: Decimal | None
    unavailable_assets: tuple[str, ...]
    observation_fingerprints: tuple[str, ...]

    @property
    def fingerprint(self) -> str:
        return content_identity(self.schema_version, self)


@dataclass(frozen=True, slots=True)
class FeeQuoteValuation:
    native_asset: str
    native_amount: Decimal
    quote_asset: str
    amount: Decimal | None


def _valuation_map(
    quote_asset: str, observations: Iterable[ValuationObservation]
) -> dict[str, ValuationObservation]:
    values: dict[str, ValuationObservation] = {}
    for item in observations:
        if item.quote_asset != quote_asset:
            raise ValueError("valuation observation uses the wrong quote asset")
        if item.native_asset in values:
            raise ValueError("valuation observations must be unique per native asset")
        values[item.native_asset] = item
    return values


def _equity(
    projection: AllocationProjection,
    *,
    quote_asset: str,
    observations: Iterable[ValuationObservation],
    conservative: bool,
) -> EquityProjection:
    values = _valuation_map(quote_asset, observations)
    total = projection.balance(quote_asset)
    unavailable: list[str] = []
    used: list[str] = []
    owned_assets = sorted(
        {
            item.native_asset
            for item in projection.balances
            if item.account in _OWNED_ACCOUNTS and item.quantity != 0
        }
    )
    for asset in owned_assets:
        if asset == quote_asset:
            continue
        quantity = projection.balance(asset)
        observation = values.get(asset)
        if observation is None:
            unavailable.append(asset)
            continue
        rate = (
            observation.conservative_liquidation_rate if conservative else observation.current_rate
        )
        total += quantity * rate.decimal
        used.append(content_identity("valuation-observation/v1", observation))
    schema = "conservative-liquidation-equity/v1" if conservative else "current-grid-equity/v1"
    return EquityProjection(
        schema_version=schema,
        projection=("CONSERVATIVE_LIQUIDATION" if conservative else "CURRENT_GRID"),
        quote_asset=quote_asset,
        amount=None if unavailable else total,
        unavailable_assets=tuple(unavailable),
        observation_fingerprints=tuple(sorted(used)),
    )


def current_grid_equity(
    projection: AllocationProjection,
    *,
    quote_asset: str,
    observations: Iterable[ValuationObservation],
) -> EquityProjection:
    return _equity(
        projection,
        quote_asset=quote_asset,
        observations=observations,
        conservative=False,
    )


def conservative_liquidation_equity(
    projection: AllocationProjection,
    *,
    quote_asset: str,
    observations: Iterable[ValuationObservation],
) -> EquityProjection:
    return _equity(
        projection,
        quote_asset=quote_asset,
        observations=observations,
        conservative=True,
    )


def fee_quote_valuation(
    projection: AllocationProjection,
    *,
    quote_asset: str,
    observations: Iterable[ValuationObservation],
) -> dict[str, FeeQuoteValuation]:
    values = _valuation_map(quote_asset, observations)
    result: dict[str, FeeQuoteValuation] = {}
    fee_assets = sorted(
        {
            item.native_asset
            for item in projection.balances
            if item.account is Account.FEE_EXPENSE and item.quantity != 0
        }
    )
    for asset in fee_assets:
        native_amount = projection.fee_paid(asset)
        if asset == quote_asset:
            amount: Decimal | None = native_amount
        else:
            observation = values.get(asset)
            amount = (
                None if observation is None else native_amount * observation.current_rate.decimal
            )
        result[asset] = FeeQuoteValuation(
            native_asset=asset,
            native_amount=native_amount,
            quote_asset=quote_asset,
            amount=amount,
        )
    return result
