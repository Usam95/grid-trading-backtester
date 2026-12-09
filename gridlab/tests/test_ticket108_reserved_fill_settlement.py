from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    AssetPosting,
    ManagedOrderState,
    PostingBatch,
    PostingCause,
    ReservationState,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    bind_replacement_order_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
    spot_fill_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal


RUN = "run:ticket108-reservation-settlement"
ALLOCATION = "allocation:ticket108-reservation-settlement"
EPOCH = "epoch:ticket108-reservation-settlement"
TIME = DomainTime(datetime(2026, 12, 6, tzinfo=timezone.utc))


def exact(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _funded() -> AllocationProjection:
    state = AllocationProjection.initial(RUN, ALLOCATION)
    funding = allocation_funding_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:funding",
        event_time=TIME,
        processing_position=1,
        assets={"EUR": exact("1000"), "BTC": exact("10")},
        inventory_assets={"BTC"},
    )
    return apply_posting_batch(state, funding)


def _reserve(
    state: AllocationProjection,
    *,
    order_id: str,
    obligation_id: str,
    asset: str,
    quantity: str,
    source: Account,
    position: int = 2,
) -> AllocationProjection:
    amount = exact(quantity)
    common = dict(
        schema_version="asset-posting/v1",
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        native_asset=asset,
        cause=PostingCause.RESERVATION,
        source_event_id=f"event:reserve:{order_id}",
        event_time=TIME,
        processing_position=position,
        order_id=order_id,
        obligation_id=obligation_id,
        reservation_state=ReservationState.ACTIVE,
        lot_id="lot:bootstrap" if asset == "BTC" else None,
        origin_epoch_id=EPOCH if asset == "BTC" else None,
    )
    batch = PostingBatch(
        schema_version="posting-batch/v1",
        run_id=RUN,
        allocation_id=ALLOCATION,
        source_event_id=f"event:reserve:{order_id}",
        event_time=TIME,
        processing_position=position,
        postings=(
            AssetPosting(account=source, amount=exact(f"-{amount.decimal}"), **common),
            AssetPosting(account=Account.RESERVED, amount=amount, **common),
        ),
    )
    return apply_posting_batch(state, batch)


def _settlement_fill(
    *,
    side: str,
    base_quantity: str,
    quote_quantity: str,
    fee_asset: str,
    fee_quantity: str,
    reservation_obligation_id: str | None = "obligation:order",
    reservation_quantity: str | ExactDecimal | None = "120",
):
    reservation_kwargs = {}
    if reservation_obligation_id is not None or reservation_quantity is not None:
        reservation_kwargs = {
            "reservation_obligation_id": reservation_obligation_id,
            "reservation_quantity": (
                reservation_quantity
                if isinstance(reservation_quantity, ExactDecimal)
                else exact(reservation_quantity)
                if reservation_quantity is not None
                else None
            ),
        }
    return spot_fill_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:fill",
        event_time=TIME,
        processing_position=3,
        side=side,
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact(base_quantity),
        quote_quantity=exact(quote_quantity),
        fee_asset=fee_asset,
        fee_quantity=exact(fee_quantity),
        order_id="order:one",
        fill_id="fill:one",
        lot_id="lot:bootstrap" if side == "SELL" else "lot:buy",
        origin_epoch_id=EPOCH,
        cycle_id="cycle:one" if side == "SELL" else None,
        paired_lot_id="lot:bootstrap" if side == "SELL" else None,
        **reservation_kwargs,
    )


def test_buy_settlement_returns_unused_reserved_quote_and_terminates_reservation() -> None:
    state = _reserve(
        _funded(),
        order_id="order:one",
        obligation_id="obligation:order",
        asset="EUR",
        quantity="150",
        source=Account.AVAILABLE,
    )
    fill = _settlement_fill(
        side="BUY",
        base_quantity="1",
        quote_quantity="120",
        fee_asset="EUR",
        fee_quantity="0.2",
        reservation_quantity="150",
    )

    settled = apply_posting_batch(state, fill)

    assert settled.balance("EUR", Account.RESERVED) == 0
    assert settled.balance("EUR", Account.AVAILABLE) == exact("879.8").decimal
    assert settled.balance("EUR", Account.EXTERNAL) == exact("-880").decimal
    reservation = settled.reservation("obligation:order")
    assert reservation.order_id == "order:one"
    assert reservation.quantity == 0
    assert reservation.state is ReservationState.RECONCILED_TERMINAL
    assert any(
        posting.account is Account.AVAILABLE
        and posting.amount.decimal == exact("30").decimal
        and posting.order_id == "order:one"
        and posting.fill_id == "fill:one"
        for posting in fill.postings
    )


def test_buy_settlement_consumes_exact_quote_reservation_and_keeps_fill_evidence() -> None:
    _reserve(
        _funded(),
        order_id="order:one",
        obligation_id="obligation:order",
        asset="EUR",
        quantity="120",
        source=Account.AVAILABLE,
    )
    fill = cumulative_grid_fill_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:fill",
        event_time=TIME,
        processing_position=3,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1"),
        quote_quantity=exact("120"),
        fee_asset="BTC",
        fee_quantity=exact("0.01"),
        order_id="order:one",
        fill_id="fill:one",
        lot_id="lot:bootstrap",
        origin_epoch_id=EPOCH,
        order_state=ManagedOrderState.FILLED,
        reservation_obligation_id="obligation:order",
        reservation_quantity=exact("120"),
    )

    assert fill.fill_evidence is not None
    assert fill.fill_evidence.net_base_quantity == exact("0.99").decimal
    assert any(
        posting.account is Account.RESERVED
        and posting.amount.decimal == exact("-120").decimal
        and posting.order_id == "order:one"
        and posting.fill_id == "fill:one"
        and posting.obligation_id == "obligation:order"
        and posting.reservation_state is ReservationState.RECONCILED_TERMINAL
        for posting in fill.postings
    )


def test_quote_fee_sell_settles_exact_reserved_base_and_keeps_quote_fee_debit() -> None:
    state = _reserve(
        _funded(),
        order_id="order:one",
        obligation_id="obligation:order",
        asset="BTC",
        quantity="1",
        source=Account.INVENTORY,
    )
    fill = _settlement_fill(
        side="SELL",
        base_quantity="1",
        quote_quantity="120",
        fee_asset="EUR",
        fee_quantity="0.2",
        reservation_quantity="1",
    )

    settled = apply_posting_batch(state, fill)

    assert settled.balance("BTC", Account.RESERVED) == 0
    assert settled.balance("BTC", Account.INVENTORY) == exact("9").decimal
    assert settled.balance("EUR", Account.AVAILABLE) == exact("1119.8").decimal
    assert settled.balance("EUR", Account.EXTERNAL) == exact("-1120").decimal
    assert settled.reservation("obligation:order").state is ReservationState.RECONCILED_TERMINAL


def test_base_fee_sell_consumes_reserved_fee_headroom_without_second_inventory_debit() -> None:
    state = _reserve(
        _funded(),
        order_id="order:one",
        obligation_id="obligation:order",
        asset="BTC",
        quantity="1.1",
        source=Account.INVENTORY,
    )
    fill = _settlement_fill(
        side="SELL",
        base_quantity="1",
        quote_quantity="120",
        fee_asset="BTC",
        fee_quantity="0.1",
        reservation_quantity="1.1",
    )

    settled = apply_posting_batch(state, fill)

    assert settled.balance("BTC", Account.RESERVED) == 0
    assert settled.balance("BTC", Account.INVENTORY) == exact("8.9").decimal
    assert settled.balance("BTC", Account.FEE_EXPENSE) == exact("0.1").decimal
    assert settled.reservation("obligation:order").quantity == 0


@pytest.mark.parametrize(
    ("side", "base", "quote", "fee_asset", "fee", "reservation", "message"),
    [
        ("BUY", "1", "121", "EUR", "0", "120", "reserved quote.*below"),
        ("SELL", "1", "120", "EUR", "0.1", "1.1", "quote-fee.*sold base"),
        ("SELL", "1", "120", "BTC", "0.1", "1", "base-fee.*sold base"),
    ],
)
def test_reserved_settlement_rejects_insufficient_or_inconsistent_quantity(
    side, base, quote, fee_asset, fee, reservation, message
) -> None:
    with pytest.raises(ValueError, match=message):
        _settlement_fill(
            side=side,
            base_quantity=base,
            quote_quantity=quote,
            fee_asset=fee_asset,
            fee_quantity=fee,
            reservation_quantity=reservation,
        )


def test_reserved_settlement_requires_both_metadata_fields() -> None:
    with pytest.raises(ValueError, match="reservation obligation and quantity"):
        _settlement_fill(
            side="BUY",
            base_quantity="1",
            quote_quantity="120",
            fee_asset="EUR",
            fee_quantity="0",
            reservation_quantity=None,
        )


def test_reserved_settlement_rejects_partial_fill_before_releasing_reservation() -> None:
    with pytest.raises(
        ValueError,
        match="terminal reserved settlement requires a filled order state",
    ):
        cumulative_grid_fill_batch(
            run_id=RUN,
            allocation_id=ALLOCATION,
            grid_plan_epoch_id=EPOCH,
            source_event_id="event:partial-fill",
            event_time=TIME,
            processing_position=3,
            side="BUY",
            base_asset="BTC",
            quote_asset="EUR",
            base_quantity=exact("0.5"),
            quote_quantity=exact("60"),
            fee_asset="EUR",
            fee_quantity=exact("0.1"),
            order_id="order:one",
            fill_id="fill:partial",
            lot_id="lot:buy",
            origin_epoch_id=EPOCH,
            order_state=ManagedOrderState.PARTIALLY_FILLED,
            reservation_obligation_id="obligation:order",
            reservation_quantity=exact("120"),
        )


@pytest.mark.parametrize("quantity", [exact("120", "price"), exact("-1")])
def test_reserved_settlement_requires_nonnegative_native_exact_quantity(quantity) -> None:
    with pytest.raises(ValueError, match="reservation quantity must be"):
        _settlement_fill(
            side="BUY",
            base_quantity="1",
            quote_quantity="120",
            fee_asset="EUR",
            fee_quantity="0",
            reservation_quantity=quantity,
        )


def test_legacy_fill_without_reservation_metadata_preserves_posting_golden() -> None:
    fill = _settlement_fill(
        side="BUY",
        base_quantity="1",
        quote_quantity="120",
        fee_asset="EUR",
        fee_quantity="0.2",
        reservation_obligation_id=None,
        reservation_quantity=None,
    )

    assert [
        (item.native_asset, item.account, item.amount.decimal, item.cause) for item in fill.postings
    ] == [
        ("EUR", Account.AVAILABLE, exact("-120").decimal, PostingCause.FILL_PRINCIPAL),
        ("EUR", Account.EXTERNAL, exact("120").decimal, PostingCause.FILL_PRINCIPAL),
        ("BTC", Account.EXTERNAL, exact("-1").decimal, PostingCause.FILL_RECEIPT),
        ("BTC", Account.INVENTORY, exact("1").decimal, PostingCause.FILL_RECEIPT),
        ("EUR", Account.AVAILABLE, exact("-0.2").decimal, PostingCause.FEE),
        ("EUR", Account.FEE_EXPENSE, exact("0.2").decimal, PostingCause.FEE),
    ]


def _paired_state_with_reservation(*, reserve_pair: bool = True):
    state = _funded()
    order = managed_order_state_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:origin-order",
        event_time=TIME,
        processing_position=2,
        order_id="order:origin",
        rung_id="rung:buy",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("1"),
        fixed_quote_principal=exact("120"),
        paired_rung_id="rung:sell",
        paired_price=exact("130"),
        venue_quantity_step=exact("0.1"),
        venue_minimum_quantity=exact("0.1"),
        lot_id="lot:bootstrap",
    )
    state = apply_posting_batch(state, order)
    state = _reserve(
        state,
        order_id="order:origin",
        obligation_id="obligation:origin-reserve",
        asset="EUR",
        quantity="120",
        source=Account.AVAILABLE,
        position=3,
    )
    buy_fill = cumulative_grid_fill_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:origin-fill",
        event_time=TIME,
        processing_position=4,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1"),
        quote_quantity=exact("120"),
        fee_asset="BTC",
        fee_quantity=exact("0.1"),
        order_id="order:origin",
        fill_id="fill:origin",
        lot_id="lot:bootstrap",
        origin_epoch_id=EPOCH,
        order_state=ManagedOrderState.FILLED,
        reservation_obligation_id="obligation:origin-reserve",
        reservation_quantity=exact("120"),
    )
    state = apply_posting_batch(state, buy_fill)
    pair = state.pair_obligations[0]
    virtual_order_id = pair.paired_order_id
    if not reserve_pair:
        return state, pair
    state = _reserve(
        state,
        order_id=virtual_order_id,
        obligation_id=pair.obligation_id,
        asset="BTC",
        quantity="0.9",
        source=Account.INVENTORY,
        position=5,
    )
    return state, pair


def test_paired_binding_rebinds_only_its_active_virtual_order_reservation() -> None:
    state, pair = _paired_state_with_reservation()

    binding = bind_paired_order_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:paired-order-accepted",
        event_time=TIME,
        processing_position=6,
        obligation_id=pair.obligation_id,
        accepted_order_id="venue:paired-order",
        accepted_rung_id="rung:sell",
        accepted_base_quantity=exact("0.9", "base_quantity"),
        accepted_price=exact("130", "price"),
    )
    bound = apply_posting_batch(state, binding)

    reservation = bound.reservation(pair.obligation_id)
    assert reservation.order_id == "venue:paired-order"
    assert reservation.quantity == exact("0.9").decimal
    assert reservation.state is ReservationState.ACTIVE
    assert bound.managed_order("venue:paired-order").state is ManagedOrderState.ACTIVE

    sell_fill = cumulative_grid_fill_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:paired-fill",
        event_time=TIME,
        processing_position=7,
        side="SELL",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("0.9"),
        quote_quantity=exact("117"),
        fee_asset="EUR",
        fee_quantity=exact("0"),
        order_id="venue:paired-order",
        fill_id="fill:paired",
        lot_id="lot:bootstrap",
        origin_epoch_id=EPOCH,
        order_state=ManagedOrderState.FILLED,
        paired_obligation_id=pair.obligation_id,
        reservation_obligation_id=pair.obligation_id,
        reservation_quantity=exact("0.9"),
    )
    cycled = apply_posting_batch(bound, sell_fill)
    cycle = cycled.completed_cycles[0]
    cycled = _reserve(
        cycled,
        order_id=cycle.replacement_order_id,
        obligation_id="obligation:replacement-reserve",
        asset="EUR",
        quantity="120",
        source=Account.AVAILABLE,
        position=8,
    )
    replacement_binding = bind_replacement_order_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:replacement-order-accepted",
        event_time=TIME,
        processing_position=9,
        cycle_id=cycle.cycle_id,
        accepted_order_id="venue:replacement-order",
        accepted_rung_id="rung:buy",
        accepted_base_quantity=exact("1", "base_quantity"),
        accepted_fixed_quote_principal=exact("120"),
    )
    replacement_bound = apply_posting_batch(cycled, replacement_binding)
    replacement_reservation = replacement_bound.reservation("obligation:replacement-reserve")
    assert replacement_reservation.order_id == "venue:replacement-order"
    assert replacement_reservation.quantity == exact("120").decimal
    assert replacement_reservation.state is ReservationState.ACTIVE


def test_virtual_binding_without_reservation_preserves_historical_projection() -> None:
    state, pair = _paired_state_with_reservation(reserve_pair=False)
    binding = bind_paired_order_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:legacy-paired-bind",
        event_time=TIME,
        processing_position=5,
        obligation_id=pair.obligation_id,
        accepted_order_id="venue:paired-order",
        accepted_rung_id="rung:sell",
        accepted_base_quantity=exact("0.9", "base_quantity"),
        accepted_price=exact("130", "price"),
    )

    bound = apply_posting_batch(state, binding)

    assert bound.reservations == state.reservations
    assert bound.managed_order("venue:paired-order").state is ManagedOrderState.ACTIVE


@pytest.mark.parametrize(
    ("destination_reservation", "message"),
    [(False, "ambiguous active reservations"), (True, "conflicting reservation")],
)
def test_virtual_binding_rejects_ambiguous_or_conflicting_reservations(
    destination_reservation: bool, message: str
) -> None:
    state, pair = _paired_state_with_reservation()
    order_id = "venue:paired-order" if destination_reservation else pair.paired_order_id
    obligation_id = "obligation:conflicting" if destination_reservation else "obligation:duplicate"
    state = _reserve(
        state,
        order_id=order_id,
        obligation_id=obligation_id,
        asset="BTC",
        quantity="0.1",
        source=Account.INVENTORY,
        position=6,
    )
    binding = bind_paired_order_batch(
        run_id=RUN,
        allocation_id=ALLOCATION,
        grid_plan_epoch_id=EPOCH,
        source_event_id="event:conflicting-paired-bind",
        event_time=TIME,
        processing_position=7,
        obligation_id=pair.obligation_id,
        accepted_order_id="venue:paired-order",
        accepted_rung_id="rung:sell",
        accepted_base_quantity=exact("0.9", "base_quantity"),
        accepted_price=exact("130", "price"),
    )

    with pytest.raises(ValueError, match=message):
        apply_posting_batch(state, binding)
