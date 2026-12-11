"""Translate exact Paper acceptance into canonical allocation evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    PostingBatch,
    bind_paired_order_batch,
    bind_replacement_order_batch,
    managed_order_state_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import ManagedCommandIntent
from gridlab.runtime.paper_acceptance import PaperOrderAcceptedTermsV1
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_reservations import build_paper_order_reservation_batch


def _allocation_quantity(value: ExactDecimal) -> ExactDecimal:
    """Preserve the exact decimal while adapting allocation's legacy unit tag."""
    return ExactDecimal.parse(format(value.decimal, "f"), kind="native_asset_quantity")


@dataclass(frozen=True, slots=True)
class PaperAcceptedOrderPosting:
    """Allocation batches plus the Paper identity kept outside allocation IDs."""

    managed_order_id: str
    paper_venue_order_id: str
    accepted_terms_id: str
    managed_order_batch: PostingBatch | None
    binding_batch: PostingBatch | None


def accepted_order_posting(
    *,
    command: ManagedCommandIntent,
    accepted: PaperOrderAcceptedTermsV1,
    allocation: AllocationProjection,
    policy: EngineeringPaperExecutionPolicy,
    processing_position: int,
    venue_minimum_quantity: ExactDecimal,
) -> PaperAcceptedOrderPosting:
    """Build exact managed-order and optional paired/replacement binding batches.

    The venue minimum is explicit because it is not represented by the persisted
    v2 intent. Fee policy and fill evidence are deliberately outside this
    accepted-order translation.
    """
    if command.schema_version != "runtime-command-intent/v2":
        raise ValueError("Paper allocation translation requires persisted exact v2 intent")
    online = command.online_order_intent
    exact = command.exact_order_intent
    if online is None or exact is None:
        raise ValueError("Paper allocation translation requires exact canonical provenance")
    if (
        accepted.command_id != command.command_id
        or accepted.strategy_intent_id != command.strategy_intent_id
        or accepted.managed_order_id != command.managed_order_id
        or accepted.online_order_intent != online
    ):
        raise ValueError("accepted Paper terms do not bind the exact managed command")
    if (
        accepted.accepted_price != command.price
        or accepted.accepted_base_quantity != command.quantity
    ):
        raise ValueError("accepted Paper price or quantity differs from the exact command")
    if venue_minimum_quantity.kind != "native_asset_quantity" or venue_minimum_quantity.decimal < 0:
        raise ValueError("venue minimum quantity must be an explicit non-negative native quantity")
    if processing_position <= 0:
        raise ValueError("allocation processing position must be positive")
    if not isinstance(allocation, AllocationProjection) or not allocation.last_invariants.passed:
        raise ValueError("accepted Paper order requires a valid canonical allocation projection")
    if not isinstance(policy, EngineeringPaperExecutionPolicy):
        raise TypeError("accepted Paper order requires the exact execution policy")

    context = online.run_context
    if (allocation.run_id, allocation.allocation_id) != (
        context.run_id,
        context.allocation_id,
    ):
        raise ValueError("accepted Paper order allocation differs from its run context")
    lot_id = online.inventory_lot_id or content_identity(
        "engineering-paper-inventory-lot/v1",
        {"paper_venue_order_id": accepted.venue_order_id},
    )
    managed_batch: PostingBatch | None = None
    binding_batch: PostingBatch | None = None
    if online.role != "paired_sell" and online.paired_cycle_id is None:
        managed_source = content_identity(
            "engineering-paper-accepted-managed-order-event/v1", accepted.accepted_terms_id
        )
        managed_batch = managed_order_state_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=online.grid_plan_epoch_id,
            source_event_id=managed_source,
            event_time=accepted.accepted_at,
            processing_position=processing_position,
            order_id=accepted.venue_order_id,
            rung_id=online.rung_id,
            side=online.side,
            state=ManagedOrderState.ACTIVE,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            requested_base_quantity=_allocation_quantity(accepted.accepted_base_quantity),
            fixed_quote_principal=_allocation_quantity(online.fixed_quote_principal),
            paired_rung_id=online.paired_rung_id,
            paired_price=_allocation_quantity(exact.paired_price),
            venue_quantity_step=_allocation_quantity(online.venue_quantity_step),
            venue_minimum_quantity=_allocation_quantity(venue_minimum_quantity),
            lot_id=lot_id,
            paired_obligation_id=online.paired_obligation_id,
        )
        lot_origin_epoch_id = None
        if online.side == "SELL":
            lot_matches = [item for item in allocation.lots if item.lot_id == lot_id]
            if len(lot_matches) != 1 or lot_matches[0].inventory_quantity <= 0:
                raise ValueError("initial Paper sell requires one explicitly owned inventory lot")
            lot_origin_epoch_id = lot_matches[0].origin_epoch_id
        reservation = build_paper_order_reservation_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            epoch_id=online.grid_plan_epoch_id,
            source_event_id=managed_source,
            event_time=accepted.accepted_at,
            processing_position=processing_position,
            order_id=accepted.venue_order_id,
            reservation_id=content_identity(
                "engineering-paper-order-reservation/v1",
                {"paper_venue_order_id": accepted.venue_order_id},
            ),
            side=online.side,
            base_asset=context.base_asset,
            quote_asset=context.quote_asset,
            requested_base_quantity=_allocation_quantity(accepted.accepted_base_quantity),
            fixed_quote_principal=_allocation_quantity(online.fixed_quote_principal),
            fee_asset=policy.fee_asset,
            fee_rate=ExactDecimal.parse(format(policy.fee_rate, "f"), kind="rate"),
            lot_id=lot_id if online.side == "SELL" else None,
            origin_epoch_id=lot_origin_epoch_id,
        )
        managed_batch = replace(
            managed_batch,
            postings=(*managed_batch.postings, *reservation.postings),
        )

    if online.role == "paired_sell":
        assert online.paired_obligation_id is not None
        binding_batch = bind_paired_order_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=online.grid_plan_epoch_id,
            source_event_id=content_identity(
                "engineering-paper-accepted-paired-binding-event/v1", accepted.accepted_terms_id
            ),
            event_time=accepted.accepted_at,
            processing_position=processing_position,
            obligation_id=online.paired_obligation_id,
            accepted_order_id=accepted.venue_order_id,
            accepted_rung_id=online.rung_id,
            accepted_base_quantity=accepted.accepted_base_quantity,
            accepted_price=accepted.accepted_price,
        )
    elif online.paired_cycle_id is not None:
        binding_batch = bind_replacement_order_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=online.grid_plan_epoch_id,
            source_event_id=content_identity(
                "engineering-paper-accepted-replacement-binding-event/v1",
                accepted.accepted_terms_id,
            ),
            event_time=accepted.accepted_at,
            processing_position=processing_position,
            cycle_id=online.paired_cycle_id,
            accepted_order_id=accepted.venue_order_id,
            accepted_rung_id=online.rung_id,
            accepted_base_quantity=accepted.accepted_base_quantity,
            accepted_fixed_quote_principal=online.fixed_quote_principal,
        )

    return PaperAcceptedOrderPosting(
        managed_order_id=command.managed_order_id,
        paper_venue_order_id=accepted.venue_order_id,
        accepted_terms_id=accepted.accepted_terms_id,
        managed_order_batch=managed_batch,
        binding_batch=binding_batch,
    )
