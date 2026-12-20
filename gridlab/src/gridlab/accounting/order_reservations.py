"""Pure canonical posting construction for admitted Spot orders."""

from decimal import Decimal, localcontext

from gridlab.accounting.allocation import (
    Account,
    AssetPosting,
    PostingBatch,
    PostingCause,
    ReservationState,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal


def build_order_reservation_batch(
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
    reservation_quote_amount: ExactDecimal | None = None,
    fee_asset: str,
    fee_rate: ExactDecimal,
    lot_id: str | None,
    origin_epoch_id: str | None,
) -> PostingBatch:
    """Build balanced postings reserving one admitted order.

    BUY reservation can use the venue-quantized price times base quantity while
    managed-order evidence retains its nominal fixed quote principal.
    """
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
    reserve_quote = (
        principal
        if reservation_quote_amount is None
        else _quantity(reservation_quote_amount, "reservation_quote_amount")
    )
    rate = _quantity(fee_rate, "fee_rate", kind="rate")
    if min(quantity, principal, reserve_quote, rate) < 0:
        raise ValueError("reservation quantities and fee rate must be non-negative")

    def posting(
        asset: str,
        account: Account,
        amount: Decimal,
        cause: PostingCause,
        *,
        reservation: bool = False,
    ) -> AssetPosting:
        return AssetPosting(
            schema_version="asset-posting/v1",
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id=source_event_id,
            event_time=event_time,
            processing_position=processing_position,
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

    postings: tuple[AssetPosting, ...]
    if side == "BUY":
        postings = (
            posting(
                quote_asset,
                Account.AVAILABLE,
                -reserve_quote,
                PostingCause.RESERVATION,
                reservation=True,
            ),
            posting(
                quote_asset,
                Account.RESERVED,
                reserve_quote,
                PostingCause.RESERVATION,
                reservation=True,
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


def _quantity(value: ExactDecimal, name: str, *, kind: str = "native_asset_quantity") -> Decimal:
    if not isinstance(value, ExactDecimal) or value.kind != kind:
        raise TypeError(f"{name} must be an ExactDecimal of kind {kind}")
    return value.decimal


def _exact(value: Decimal) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind="native_asset_quantity")
