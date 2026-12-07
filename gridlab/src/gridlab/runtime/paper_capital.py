"""Build source-bound capital facts for the non-qualifying Paper profile.

This module adapts the canonical allocation projection to safety facts. It does
not admit orders or grant runtime authority. Unsupported allocation states are
rejected instead of being estimated.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderRecord,
    ManagedOrderState,
    ReservationRecord,
    ReservationState,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.safety import CapitalCommitmentFacts
from gridlab.canonical.values import ExactDecimal


_EFFECTIVE_ORDER_STATES = {
    ManagedOrderState.ACTIVE,
    ManagedOrderState.CANCELLATION_PENDING,
}


@dataclass(frozen=True, slots=True)
class PaperCapitalCommitmentEvidenceV1:
    """Bind current effective commitment evidence to one allocation projection.

    ``source_identity`` and ``source_quote_commitment`` describe the current
    effective commitment. The source identity is derived from the immutable
    initial policy provenance, current allocation fingerprint, and amount.
    """

    schema_version: str
    run_id: str
    allocation_id: str
    epoch_id: str
    allocation_fingerprint: str
    source_identity: str
    source_quote_commitment: ExactDecimal
    capital_facts: CapitalCommitmentFacts

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-capital-commitment-evidence/v1":
            raise ValueError("unsupported Paper capital commitment evidence schema")
        if not self.run_id or not self.allocation_id:
            raise ValueError("Paper capital commitment evidence requires run binding")
        if not _is_sha256_identity(self.epoch_id):
            raise ValueError("Paper capital commitment evidence requires epoch identity")
        if not _is_sha256_identity(self.allocation_fingerprint):
            raise ValueError("Paper capital commitment evidence requires allocation identity")
        if not _is_sha256_identity(self.source_identity):
            raise ValueError("Paper capital commitment source identity must be sha256")
        _require_nonnegative_exact(
            self.source_quote_commitment, "quote_quantity", "source quote commitment"
        )
        if (
            self.capital_facts.allocation_fingerprint != self.allocation_fingerprint
            or self.capital_facts.epoch_id != self.epoch_id
            or self.capital_facts.committed_principal != self.source_quote_commitment
        ):
            raise ValueError("Paper capital facts conflict with their bound source evidence")

    @property
    def identity(self) -> str:
        return content_identity("engineering-paper-capital-commitment-evidence/v1", self)


def current_paper_capital_source_identity(
    *,
    initial_source_identity: str,
    initial_source_value: ExactDecimal,
    allocation_fingerprint: str,
    current_quote_commitment: ExactDecimal,
) -> str:
    """Identify a current commitment while retaining immutable initial provenance."""
    if not _is_sha256_identity(initial_source_identity):
        raise ValueError("initial Paper capital source identity must be sha256")
    _require_nonnegative_exact(initial_source_value, "quote_quantity", "initial quote commitment")
    if not _is_sha256_identity(allocation_fingerprint):
        raise ValueError("current allocation fingerprint must be sha256")
    _require_nonnegative_exact(
        current_quote_commitment, "quote_quantity", "current quote commitment"
    )
    return content_identity(
        "engineering-paper-current-capital-source/v1",
        {
            "initial_source_identity": initial_source_identity,
            "initial_source_value": initial_source_value,
            "allocation_fingerprint": allocation_fingerprint,
            "current_quote_commitment": current_quote_commitment,
        },
    )


def build_paper_capital_commitment_facts(
    *,
    allocation: AllocationProjection,
    expected_run_id: str,
    expected_allocation_id: str,
    epoch_id: str,
    base_asset: str,
    quote_asset: str,
    capital_envelope: ExactDecimal,
    still_effective_quote_commitment: ExactDecimal,
    still_effective_quote_commitment_source_identity: str,
    fee_reserve: ExactDecimal,
    projected_obligation_fees: ExactDecimal,
    projected_terminal_fees: ExactDecimal,
    authenticated_order_limit: int,
    foreign_open_orders: int,
    transition_active: bool,
    bootstrap_active: bool,
    transition_bootstrap_inventory: ExactDecimal,
    proposed_maximum_inventory: ExactDecimal,
    maximum_planned_inventory: ExactDecimal,
    pending_buy_decisions: tuple[ExactOrderIntent, ...],
    fee_asset: str | None = None,
    fee_rate: ExactDecimal | None = None,
) -> PaperCapitalCommitmentEvidenceV1:
    """Derive conservative capital facts from canonical projection and explicit policy.

    The explicit source-bound quote commitment must include already allocated
    inventory and every still-effective or replaceable obligation. Active buy
    orders and pending buy decisions are independently summed as a lower bound;
    the full source value is used as committed principal without adding those
    order amounts a second time. This module records the source identity but
    cannot establish that the caller selected an authoritative persisted source.
    """
    if not isinstance(allocation, AllocationProjection):
        raise TypeError("Paper capital facts require a canonical AllocationProjection")
    if not allocation.run_id or not allocation.allocation_id:
        raise ValueError("allocation projection identity is incomplete")
    if (allocation.run_id, allocation.allocation_id) != (
        expected_run_id,
        expected_allocation_id,
    ):
        raise ValueError("allocation projection does not match the persisted run binding")
    if not allocation.last_invariants.passed:
        raise ValueError("allocation projection invariants are not satisfied")
    if not all((base_asset, quote_asset)) or base_asset == quote_asset:
        raise ValueError("distinct base and quote assets are required")
    if not _is_sha256_identity(epoch_id):
        raise ValueError("active grid plan epoch identity is required")
    for name, value in (
        ("capital envelope", capital_envelope),
        ("still-effective quote commitment", still_effective_quote_commitment),
        ("fee reserve", fee_reserve),
        ("projected obligation fees", projected_obligation_fees),
        ("projected terminal fees", projected_terminal_fees),
    ):
        _require_nonnegative_exact(value, "quote_quantity", name)
    if not _is_sha256_identity(still_effective_quote_commitment_source_identity):
        raise ValueError("still-effective quote commitment source identity is required")
    for name, value in (
        ("transition bootstrap inventory", transition_bootstrap_inventory),
        ("proposed maximum inventory", proposed_maximum_inventory),
        ("maximum planned inventory", maximum_planned_inventory),
    ):
        _require_nonnegative_exact(value, "base_quantity", name)
    if type(transition_active) is not bool or type(bootstrap_active) is not bool:
        raise TypeError("Paper transition and bootstrap states must be explicit booleans")
    if transition_active or bootstrap_active or transition_bootstrap_inventory.decimal != 0:
        raise ValueError("Paper capital facts are unavailable during transition or bootstrap")
    if type(authenticated_order_limit) is not int or authenticated_order_limit < 0:
        raise ValueError("authenticated venue order limit must be an explicit non-negative integer")
    if type(foreign_open_orders) is not int or foreign_open_orders < 0:
        raise ValueError("foreign open order count must be an explicit non-negative integer")
    if not isinstance(pending_buy_decisions, tuple):
        raise TypeError("pending buy decisions must be an explicit tuple")
    if (fee_asset is None) != (fee_rate is None):
        raise ValueError("Paper sell fee headroom requires both fee asset and exact rate")
    if fee_asset is not None:
        if fee_asset not in {base_asset, quote_asset}:
            raise ValueError("Paper fee asset must match the run-bound base or quote asset")
        assert fee_rate is not None
        _require_nonnegative_exact(fee_rate, "rate", "fee rate")

    orders_by_id: dict[str, ManagedOrderRecord] = {}
    effective_orders: list[ManagedOrderRecord] = []
    effective_rungs: set[tuple[str, str]] = set()
    for order in allocation.managed_orders:
        if order.order_id in orders_by_id:
            raise ValueError("allocation contains conflicting managed order identities")
        orders_by_id[order.order_id] = order
        if order.state is ManagedOrderState.OUTCOME_UNKNOWN:
            raise ValueError("outcome-unknown managed orders are unsupported")
        if order.state is ManagedOrderState.PARTIALLY_FILLED:
            raise ValueError("partially filled managed orders are unsupported")
        if order.state in _EFFECTIVE_ORDER_STATES and (
            order.cumulative_base_quantity != 0 or order.cumulative_net_base_quantity != 0
        ):
            raise ValueError("partially filled managed orders are unsupported")
        if order.cumulative_base_quantity != 0 and order.state is not ManagedOrderState.FILLED:
            raise ValueError("partially filled managed orders are unsupported")
        if order.state is ManagedOrderState.FILLED and (
            order.cumulative_base_quantity != order.requested_base_quantity
        ):
            raise ValueError("filled managed order has incomplete fill quantity")
        if order.state not in _EFFECTIVE_ORDER_STATES:
            continue
        if order.grid_plan_epoch_id != epoch_id:
            raise ValueError("effective managed order belongs to a different grid plan epoch")
        if (order.base_asset, order.quote_asset) != (base_asset, quote_asset):
            raise ValueError("effective managed order assets conflict with the run binding")
        if order.side not in {"BUY", "SELL"}:
            raise ValueError("effective managed order has an unsupported side")
        rung_identity = (order.grid_plan_epoch_id, order.rung_id)
        if rung_identity in effective_rungs:
            raise ValueError("effective managed orders duplicate an epoch rung")
        effective_rungs.add(rung_identity)
        if order.requested_base_quantity <= 0 or order.fixed_quote_principal <= 0:
            raise ValueError("effective managed order has unsupported non-positive terms")
        effective_orders.append(order)

    reservations_by_order: dict[str, list[ReservationRecord]] = {}
    for reservation in allocation.reservations:
        if reservation.quantity < 0:
            raise ValueError("allocation contains a negative reservation")
        if reservation.state is ReservationState.OUTCOME_UNKNOWN:
            raise ValueError("outcome-unknown reservations are unsupported")
        if reservation.state is ReservationState.RECONCILED_TERMINAL:
            if reservation.quantity != 0:
                raise ValueError("terminal reservation retains a committed quantity")
            continue
        if reservation.state not in {
            ReservationState.ACTIVE,
            ReservationState.CANCELLATION_PENDING,
        }:
            raise ValueError("unsupported reservation state")
        if reservation.order_id not in orders_by_id:
            raise ValueError("reservation is not bound to a canonical managed order")
        reservations_by_order.setdefault(reservation.order_id, []).append(reservation)

    reserved_assets = {item.native_asset for item in allocation.reservations} | {
        item.native_asset for item in allocation.balances if item.account is Account.RESERVED
    }
    for asset in reserved_assets:
        projection_reservations = sum(
            (item.quantity for item in allocation.reservations if item.native_asset == asset),
            Decimal("0"),
        )
        if allocation.balance(asset, Account.RESERVED) != projection_reservations:
            raise ValueError("allocation reservation coverage conflicts with its projection")

    exposure_buy_principals: list[ExactDecimal] = []
    pending_buy_inventory = Decimal("0")
    committed_principal = Decimal("0")
    for order in effective_orders:
        linked = reservations_by_order.pop(order.order_id, [])
        if len(linked) != 1:
            raise ValueError("effective managed order lacks one-to-one reservation identity")
        reservation = linked[0]
        expected_asset = quote_asset if order.side == "BUY" else base_asset
        if (
            reservation.order_id != order.order_id
            or reservation.grid_plan_epoch_id != order.grid_plan_epoch_id
            or reservation.native_asset != expected_asset
        ):
            raise ValueError("reservation identity conflicts with its managed order")
        if reservation.state is not ReservationState.ACTIVE:
            raise ValueError("cancellation-pending reservations are unsupported")
        if order.side == "BUY":
            if reservation.quantity > order.fixed_quote_principal:
                raise ValueError("reserved quote exceeds the managed order principal")
            principal = _exact(order.fixed_quote_principal, "quote_quantity")
            exposure_buy_principals.append(principal)
            committed_principal += order.fixed_quote_principal
            pending_buy_inventory += order.requested_base_quantity
        else:
            expected_reservation = order.requested_base_quantity
            if fee_asset == base_asset:
                assert fee_rate is not None
                with localcontext() as decimal_context:
                    decimal_context.prec = max(
                        28,
                        len(order.requested_base_quantity.as_tuple().digits)
                        + len(fee_rate.decimal.as_tuple().digits),
                    )
                    expected_reservation += order.requested_base_quantity * fee_rate.decimal
            if reservation.quantity != expected_reservation:
                raise ValueError("sell reservation does not exactly back its managed order and fee")

    if reservations_by_order:
        raise ValueError("active reservation is not one-to-one bound to an effective order")

    seen_pending_ids: set[str] = set()
    seen_pending_rungs: set[tuple[str, str]] = set()
    for intent in pending_buy_decisions:
        if type(intent) is not ExactOrderIntent:
            raise TypeError("pending buy decisions must use canonical ExactOrderIntent values")
        try:
            ExactOrderIntent.from_payload(intent.to_payload())
        except (TypeError, ValueError) as exc:
            raise ValueError("pending buy decision has invalid canonical identity") from exc
        if intent.strategy_intent_id in seen_pending_ids:
            raise ValueError("pending buy decisions contain duplicate identities")
        if not _is_sha256_identity(intent.strategy_intent_id):
            raise ValueError("pending buy decision identity must be sha256")
        seen_pending_ids.add(intent.strategy_intent_id)
        if (intent.run_id, intent.allocation_id, intent.epoch_id) != (
            expected_run_id,
            expected_allocation_id,
            epoch_id,
        ):
            raise ValueError("pending buy decision does not match the run and epoch binding")
        if intent.side != "BUY":
            raise ValueError("pending buy decisions contain a non-buy intent")
        if intent.fee_quantity is not None:
            raise ValueError("filled order intents are not pending buy decisions")
        rung_identity = (intent.epoch_id, intent.rung_id)
        if rung_identity in effective_rungs or rung_identity in seen_pending_rungs:
            raise ValueError("pending buy decision duplicates an effective or pending epoch rung")
        seen_pending_rungs.add(rung_identity)
        exposure_buy_principals.append(intent.fixed_quote_principal)
        committed_principal += intent.fixed_quote_principal.decimal
        pending_buy_inventory += intent.base_quantity.decimal

    quote_reservation_total = sum(
        (
            reservation.quantity
            for reservation in allocation.reservations
            if reservation.native_asset == quote_asset
            and reservation.state is not ReservationState.RECONCILED_TERMINAL
        ),
        Decimal("0"),
    )
    if quote_reservation_total > committed_principal:
        raise ValueError("reserved quote exceeds computed principal commitments")
    if still_effective_quote_commitment.decimal < committed_principal:
        raise ValueError("source quote commitment is below active and pending buy principals")

    facts = CapitalCommitmentFacts(
        schema_version="capital-commitment-facts/v1",
        allocation_fingerprint=allocation.fingerprint,
        epoch_id=epoch_id,
        capital_envelope=capital_envelope,
        committed_principal=still_effective_quote_commitment,
        fee_reserve=fee_reserve,
        projected_obligation_fees=projected_obligation_fees,
        projected_terminal_fees=projected_terminal_fees,
        exposure_increasing_buy_principals=tuple(exposure_buy_principals),
        effective_managed_orders=len(effective_orders),
        foreign_open_orders=foreign_open_orders,
        authenticated_order_limit=authenticated_order_limit,
        current_inventory=_exact(allocation.balance(base_asset), "base_quantity"),
        pending_buy_inventory=_exact(pending_buy_inventory, "base_quantity"),
        transition_bootstrap_inventory=transition_bootstrap_inventory,
        proposed_maximum_inventory=proposed_maximum_inventory,
        maximum_planned_inventory=maximum_planned_inventory,
    )
    return PaperCapitalCommitmentEvidenceV1(
        schema_version="engineering-paper-capital-commitment-evidence/v1",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch_id=epoch_id,
        allocation_fingerprint=allocation.fingerprint,
        source_identity=still_effective_quote_commitment_source_identity,
        source_quote_commitment=still_effective_quote_commitment,
        capital_facts=facts,
    )


def _require_nonnegative_exact(value: ExactDecimal, kind: str, label: str) -> None:
    if not isinstance(value, ExactDecimal) or value.kind != kind or value.decimal < 0:
        raise ValueError(f"{label} must be a non-negative exact {kind}")


def _exact(value: Decimal, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind=kind)


def _is_sha256_identity(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in value[7:])
    )
