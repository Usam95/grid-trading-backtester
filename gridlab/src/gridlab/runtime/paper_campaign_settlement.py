"""Canonical posting adapters for trusted, owned Paper simulator outcomes.

The caller owns simulator transitions and persists their evidence atomically
with these batches. These helpers never infer fills from public prices.
"""

from dataclasses import dataclass, replace

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    PostingBatch,
    ReservationState,
    apply_posting_batch,
    cumulative_grid_fill_batch,
    reservation_release_batch,
)
from gridlab.accounting.order_reservations import build_order_reservation_batch
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal


@dataclass(frozen=True)
class PaperCampaignExecution:
    """Exact economic facts from an owned simulator transition, never a quote."""

    order_id: str
    fill_id: str
    source_event_id: str
    event_time: DomainTime
    base_quantity: ExactDecimal
    quote_quantity: ExactDecimal
    fee_asset: str
    fee_quantity: ExactDecimal
    terminal: bool


def reserve_paper_order(*, allocation: AllocationProjection, **accepted_terms) -> PostingBatch:
    """Use canonical reservation construction for already-admitted terms."""
    return build_order_reservation_batch(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        processing_position=allocation.processing_position + 1,
        **accepted_terms,
    )


def settle_paper_execution(
    *,
    allocation: AllocationProjection,
    execution: PaperCampaignExecution,
) -> PostingBatch:
    """Translate a trusted simulator execution into a canonical partial/full settlement."""
    if type(execution) is not PaperCampaignExecution or type(execution.terminal) is not bool:
        raise ValueError("expected an owned Paper execution")
    order = allocation.managed_order(execution.order_id)
    if order.state not in (ManagedOrderState.ACTIVE, ManagedOrderState.PARTIALLY_FILLED):
        raise ValueError("Paper order is not active")
    cumulative = order.cumulative_base_quantity + execution.base_quantity.decimal
    if (
        execution.base_quantity.decimal <= 0
        or cumulative > order.requested_base_quantity
        or (execution.terminal != (cumulative == order.requested_base_quantity))
    ):
        raise ValueError("Paper execution terminal state differs from cumulative quantity")
    reservations = [
        r
        for r in allocation.reservations
        if r.order_id == order.order_id and r.state is ReservationState.ACTIVE
    ]
    if len(reservations) != 1:
        raise ValueError("Paper execution requires one active reservation")
    reservation = reservations[0]
    if execution.fee_asset not in (order.base_asset, order.quote_asset):
        raise ValueError("unsupported Paper fee asset")
    # Reservation consumption is derived from the exact simulator amounts.
    # A terminal execution releases the remaining reservation, as in Ticket 108.
    if execution.terminal:
        consumed = reservation.quantity
    elif order.side == "BUY":
        consumed = execution.quote_quantity.decimal
    else:
        consumed = execution.base_quantity.decimal
        if execution.fee_asset == order.base_asset:
            consumed += execution.fee_quantity.decimal
    quantity = ExactDecimal.parse(format(consumed, "f"), kind="native_asset_quantity")
    return cumulative_grid_fill_batch(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        grid_plan_epoch_id=order.grid_plan_epoch_id,
        source_event_id=execution.source_event_id,
        event_time=execution.event_time,
        processing_position=allocation.processing_position + 1,
        side=order.side,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        base_quantity=execution.base_quantity,
        quote_quantity=execution.quote_quantity,
        fee_asset=execution.fee_asset,
        fee_quantity=execution.fee_quantity,
        order_id=order.order_id,
        fill_id=execution.fill_id,
        lot_id=order.lot_id,
        origin_epoch_id=order.grid_plan_epoch_id,
        order_state=ManagedOrderState.FILLED
        if execution.terminal
        else ManagedOrderState.PARTIALLY_FILLED,
        paired_obligation_id=order.paired_obligation_id,
        reservation_obligation_id=reservation.obligation_id,
        reservation_quantity=quantity,
        reservation_terminal=execution.terminal,
        bootstrap_requirement_release_quantity=quantity if order.side == "SELL" else None,
    )


def cancel_paper_order(
    *, allocation: AllocationProjection, order_id: str, source_event_id: str, event_time: DomainTime
) -> PostingBatch:
    """Release the remaining canonical reservation after simulator cancellation."""
    return reservation_release_batch(
        allocation=allocation,
        order_id=order_id,
        source_event_id=source_event_id,
        event_time=event_time,
    )


def reserve_follow_on_in_fill(
    *,
    allocation: AllocationProjection,
    batch: PostingBatch,
    fee_asset: str,
    fee_rate: ExactDecimal,
) -> PostingBatch:
    """Include the canonical newly created paired order reservation atomically.

    As in Ticket 108, reservation does not authorize simulated dispatch.
    """
    preview = apply_posting_batch(allocation, batch)
    evidence = batch.fill_evidence
    if evidence is None:
        raise ValueError("expected Paper fill evidence")
    # A partial BUY may resize its virtual paired SELL on the next fill.
    # Reserve only after the originating BUY has reached its terminal quantity.
    if evidence.side != "BUY" or evidence.order_state is not ManagedOrderState.FILLED:
        return batch
    pairs = [p for p in preview.pair_obligations if p.origin_order_id == evidence.order_id]
    if not pairs or pairs[0].paired_base_quantity == 0:
        return batch
    if len(pairs) != 1:
        raise ValueError("multiple Paper pair obligations")
    order_id = pairs[0].paired_order_id
    if any(
        r.order_id == order_id and r.state is ReservationState.ACTIVE for r in preview.reservations
    ):
        return batch
    new = [order for order in preview.managed_orders if order.order_id == order_id]
    if len(new) > 1:
        raise ValueError("multiple Paper follow-on orders")
    if not new:
        return batch
    order = new[0]
    if order.state is not ManagedOrderState.ACTIVE:
        raise ValueError("Paper follow-on order is not active")
    reservation = build_order_reservation_batch(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch_id=order.grid_plan_epoch_id,
        source_event_id=batch.source_event_id,
        event_time=batch.event_time,
        processing_position=batch.processing_position,
        order_id=order.order_id,
        reservation_id=content_identity(
            "engineering-paper-order-reservation/v1", {"paper_venue_order_id": order.order_id}
        ),
        side=order.side,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        requested_base_quantity=ExactDecimal.parse(
            format(order.requested_base_quantity, "f"), kind="native_asset_quantity"
        ),
        fixed_quote_principal=ExactDecimal.parse(
            format(order.fixed_quote_principal, "f"), kind="native_asset_quantity"
        ),
        fee_asset=fee_asset,
        fee_rate=fee_rate,
        lot_id=order.lot_id,
        origin_epoch_id=order.grid_plan_epoch_id,
    )
    combined = replace(batch, postings=(*batch.postings, *reservation.postings))
    apply_posting_batch(allocation, combined)
    return combined
