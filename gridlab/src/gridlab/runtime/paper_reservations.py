"""Pure posting construction for accepted Paper order reservations."""

from dataclasses import replace
from decimal import Decimal, localcontext

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    managed_order_state_batch,
)
from gridlab.accounting.allocation import (
    Account,
    AssetPosting,
    PostingBatch,
    PostingCause,
    ReservationState,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal


def build_paper_order_reservation_batch(
    *,
    run_id: str,
    allocation_id: str,
    epoch_id: str,
    source_event_id: str,
    event_time: DomainTime,
    processing_position: int,
    order_id: str,
    reservation_id: str,
    side: str,
    base_asset: str,
    quote_asset: str,
    requested_base_quantity: ExactDecimal,
    fixed_quote_principal: ExactDecimal,
    fee_asset: str,
    fee_rate: ExactDecimal,
    lot_id: str | None,
    origin_epoch_id: str | None,
) -> PostingBatch:
    """Build balanced postings reserving one accepted Paper order."""
    identities = (run_id, allocation_id, epoch_id, source_event_id, order_id, reservation_id)
    if any(not isinstance(value, str) or not value.strip() for value in identities):
        raise ValueError("reservation identities must be non-empty strings")
    if not isinstance(event_time, DomainTime):
        raise TypeError("event_time must be DomainTime")
    if type(processing_position) is not int or processing_position <= 0:
        raise ValueError("processing position must be positive")
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    for asset in (base_asset, quote_asset, fee_asset):
        if not isinstance(asset, str) or asset != asset.upper() or not asset.isalnum():
            raise ValueError("assets must be uppercase alphanumeric symbols")
    if base_asset == quote_asset:
        raise ValueError("base and quote assets must differ")
    quantity = _quantity(requested_base_quantity, "requested_base_quantity")
    principal = _quantity(fixed_quote_principal, "fixed_quote_principal")
    rate = _quantity(fee_rate, "fee_rate", kind="rate")
    if min(quantity, principal, rate) < 0:
        raise ValueError("reservation quantities and fee rate must be non-negative")

    common = dict(
        schema_version="asset-posting/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        grid_plan_epoch_id=epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
    )

    def posting(asset, account, amount, cause, *, reservation=False):
        return AssetPosting(
            **common,
            native_asset=asset,
            account=account,
            amount=_exact(amount),
            cause=cause,
            order_id=order_id if reservation else None,
            obligation_id=reservation_id if reservation else None,
            reservation_state=ReservationState.ACTIVE if reservation else None,
            lot_id=lot_id if reservation and side == "SELL" else None,
            origin_epoch_id=origin_epoch_id if reservation and side == "SELL" else None,
        )

    if side == "BUY":
        postings = (
            posting(
                quote_asset,
                Account.AVAILABLE,
                -principal,
                PostingCause.RESERVATION,
                reservation=True,
            ),
            posting(
                quote_asset, Account.RESERVED, principal, PostingCause.RESERVATION, reservation=True
            ),
        )
    else:
        if not lot_id or not origin_epoch_id:
            raise ValueError("SELL reservation requires lot and origin epoch provenance")
        with localcontext() as context:
            context.prec = max(28, len(quantity.as_tuple().digits) + len(rate.as_tuple().digits))
            reserve = quantity + quantity * rate if fee_asset == base_asset else quantity
        postings = (
            posting(
                base_asset, Account.INVENTORY, -reserve, PostingCause.RESERVATION, reservation=True
            ),
            posting(
                base_asset, Account.RESERVED, reserve, PostingCause.RESERVATION, reservation=True
            ),
            posting(
                base_asset,
                Account.BOOTSTRAP_REQUIREMENT,
                reserve,
                PostingCause.BOOTSTRAP_REQUIREMENT,
            ),
            posting(base_asset, Account.MEMO_OFFSET, -reserve, PostingCause.BOOTSTRAP_REQUIREMENT),
        )
    return PostingBatch(
        schema_version="posting-batch/v1",
        run_id=run_id,
        allocation_id=allocation_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        postings=postings,
    )


def build_paper_order_cancellation_batch(
    *,
    allocation: AllocationProjection,
    order_id: str,
    transition_id: str,
    event_time: DomainTime,
) -> PostingBatch:
    """Build the exact Paper-local cancellation settlement for one open order.

    Order, reservation, and SELL lot provenance are derived from the supplied
    canonical allocation projection. The resulting batch records terminal
    managed-order evidence and releases the complete reservation atomically.
    Orders linked to unresolved paired obligations are refused until the
    allocation contract supports carrying those obligations across epochs.
    """
    if type(allocation) is not AllocationProjection:
        raise TypeError("Paper cancellation requires a canonical allocation projection")
    if not allocation.last_invariants.passed:
        raise ValueError("Paper cancellation requires a passing allocation projection")
    if not isinstance(order_id, str) or not order_id:
        raise ValueError("Paper cancellation requires an order identity")
    if (
        not isinstance(transition_id, str)
        or len(transition_id) != 71
        or not transition_id.startswith("sha256:")
        or any(character not in "0123456789abcdef" for character in transition_id[7:])
    ):
        raise ValueError("Paper cancellation requires a canonical transition identity")
    if not isinstance(event_time, DomainTime):
        raise TypeError("Paper cancellation event time must be DomainTime")

    matching_orders = [item for item in allocation.managed_orders if item.order_id == order_id]
    if len(matching_orders) != 1:
        raise ValueError("Paper cancellation requires exactly one known managed order")
    order = matching_orders[0]
    if order.state is not ManagedOrderState.ACTIVE:
        raise ValueError("Paper cancellation requires an active, unfilled managed order")
    if order.cumulative_base_quantity != 0 or order.cumulative_net_base_quantity != 0:
        raise ValueError("Paper cancellation does not support partially filled orders")

    matching_reservations = [item for item in allocation.reservations if item.order_id == order_id]
    if len(matching_reservations) != 1:
        raise ValueError("Paper cancellation requires exactly one order reservation")
    reservation = matching_reservations[0]
    if (
        reservation.state is not ReservationState.ACTIVE
        or reservation.grid_plan_epoch_id != order.grid_plan_epoch_id
        or reservation.quantity <= 0
    ):
        raise ValueError("Paper cancellation reservation is not active or order-bound")

    linked_obligations = [
        item
        for item in allocation.pair_obligations
        if item.paired_order_id == order_id or item.obligation_id == order.paired_obligation_id
    ]
    if order.paired_obligation_id is not None:
        if (
            len(linked_obligations) != 1
            or linked_obligations[0].paired_order_id != order_id
            or linked_obligations[0].obligation_id != order.paired_obligation_id
        ):
            raise ValueError("Paper cancellation paired-obligation identity is inconsistent")
        obligation = linked_obligations[0]
        if (
            obligation.cumulative_sold_base_quantity < obligation.paired_base_quantity
            or obligation.residual_base_quantity > 0
        ):
            raise ValueError("Paper cancellation is blocked by an unresolved paired obligation")
        raise ValueError("active Paper order conflicts with its resolved paired obligation")
    if linked_obligations:
        raise ValueError("Paper cancellation order conflicts with a paired obligation")

    if order.side == "BUY":
        if (
            reservation.native_asset != order.quote_asset
            or reservation.quantity != order.fixed_quote_principal
        ):
            raise ValueError("Paper BUY reservation does not match the exact quote principal")
        lot = None
    elif order.side == "SELL":
        if (
            reservation.native_asset != order.base_asset
            or reservation.quantity != order.requested_base_quantity
        ):
            raise ValueError(
                "Paper SELL cancellation requires the exact base order quantity; "
                "unverified base-fee headroom is unsupported"
            )
        matching_lots = [item for item in allocation.lots if item.lot_id == order.lot_id]
        if len(matching_lots) != 1 or matching_lots[0].native_asset != order.base_asset:
            raise ValueError("Paper SELL reservation does not resolve to one owned base lot")
        lot = matching_lots[0]
    else:
        raise ValueError("Paper cancellation supports only Spot BUY and SELL orders")

    source_event_id = content_identity(
        "engineering-paper-order-cancellation/v1",
        {
            "allocation_id": allocation.allocation_id,
            "grid_plan_epoch_id": order.grid_plan_epoch_id,
            "order_id": order.order_id,
            "reservation_id": reservation.obligation_id,
            "run_id": allocation.run_id,
            "transition_id": transition_id,
        },
    )
    processing_position = allocation.processing_position + 1
    common = {
        "schema_version": "asset-posting/v1",
        "run_id": allocation.run_id,
        "allocation_id": allocation.allocation_id,
        "grid_plan_epoch_id": order.grid_plan_epoch_id,
        "source_event_id": source_event_id,
        "event_time": event_time,
        "processing_position": processing_position,
        "transition_id": transition_id,
    }

    def posting(
        *,
        native_asset: str,
        account: Account,
        amount: Decimal,
        reservation_metadata: bool = False,
        lot_metadata: bool = False,
    ) -> AssetPosting:
        return AssetPosting(
            **common,
            native_asset=native_asset,
            account=account,
            amount=_exact(amount),
            cause=PostingCause.RESERVATION_RELEASE,
            order_id=order.order_id if reservation_metadata else None,
            obligation_id=reservation.obligation_id if reservation_metadata else None,
            reservation_state=(
                ReservationState.RECONCILED_TERMINAL if reservation_metadata else None
            ),
            lot_id=order.lot_id if lot_metadata else None,
            origin_epoch_id=lot.origin_epoch_id if lot_metadata and lot is not None else None,
        )

    quantity = reservation.quantity
    if order.side == "BUY":
        settlement_postings = (
            posting(
                native_asset=reservation.native_asset,
                account=Account.RESERVED,
                amount=-quantity,
                reservation_metadata=True,
            ),
            posting(
                native_asset=order.quote_asset,
                account=Account.AVAILABLE,
                amount=quantity,
            ),
        )
    else:
        assert lot is not None
        settlement_postings = (
            posting(
                native_asset=reservation.native_asset,
                account=Account.RESERVED,
                amount=-quantity,
                reservation_metadata=True,
                lot_metadata=True,
            ),
            posting(
                native_asset=order.base_asset,
                account=Account.INVENTORY,
                amount=quantity,
                lot_metadata=True,
            ),
            posting(
                native_asset=order.base_asset,
                account=Account.BOOTSTRAP_REQUIREMENT,
                amount=-quantity,
            ),
            posting(
                native_asset=order.base_asset,
                account=Account.MEMO_OFFSET,
                amount=quantity,
            ),
        )

    order_state_batch = managed_order_state_batch(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        grid_plan_epoch_id=order.grid_plan_epoch_id,
        source_event_id=source_event_id,
        event_time=event_time,
        processing_position=processing_position,
        order_id=order.order_id,
        rung_id=order.rung_id,
        side=order.side,
        state=ManagedOrderState.CANCELLED,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        requested_base_quantity=_exact(order.requested_base_quantity),
        fixed_quote_principal=_exact(order.fixed_quote_principal),
        paired_rung_id=order.paired_rung_id,
        paired_price=_exact(order.paired_price),
        venue_quantity_step=_exact(order.venue_quantity_step),
        venue_minimum_quantity=_exact(order.venue_minimum_quantity),
        lot_id=order.lot_id,
        paired_obligation_id=order.paired_obligation_id,
    )
    return replace(
        order_state_batch,
        postings=(*order_state_batch.postings, *settlement_postings),
    )


def _quantity(value: ExactDecimal, name: str, *, kind: str = "native_asset_quantity") -> Decimal:
    if not isinstance(value, ExactDecimal) or value.kind != kind:
        raise TypeError(f"{name} must be an ExactDecimal of kind {kind}")
    return value.decimal


def _exact(value: Decimal) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind="native_asset_quantity")
