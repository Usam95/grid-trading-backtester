from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    PostingCause,
    ReservationState,
    allocation_funding_batch,
    apply_posting_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
    reservation_release_batch,
    spot_fill_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import SQLiteAllocationJournal
from gridlab.runtime.paper_reservations import (
    build_paper_order_cancellation_batch,
    build_paper_order_reservation_batch,
)


def exact(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def build(**overrides):
    values = {
        "run_id": "run:1",
        "allocation_id": "allocation:1",
        "epoch_id": "epoch:1",
        "source_event_id": "event:accepted-order",
        "event_time": DomainTime(datetime(2026, 12, 6, tzinfo=timezone.utc)),
        "processing_position": 3,
        "order_id": "paper-order:1",
        "reservation_id": "reservation:1",
        "side": "BUY",
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "requested_base_quantity": exact("0.250"),
        "fixed_quote_principal": exact("100.00"),
        "fee_asset": "EUR",
        "fee_rate": exact("0.001", "rate"),
        "lot_id": "lot:1",
        "origin_epoch_id": "epoch:origin",
    }
    values.update(overrides)
    return build_paper_order_reservation_batch(**values)


def open_order_projection(*, side: str = "BUY", fee_asset: str = "EUR", fee_rate: str = "0.001"):
    funding, accepted, order_id = open_order_batches(
        side=side,
        fee_asset=fee_asset,
        fee_rate=fee_rate,
    )
    projection = apply_posting_batch(AllocationProjection.initial("run:1", "allocation:1"), funding)
    return apply_posting_batch(projection, accepted), order_id


def open_order_batches(*, side: str = "BUY", fee_asset: str = "EUR", fee_rate: str = "0.001"):
    run_id = "run:1"
    allocation_id = "allocation:1"
    epoch_id = "epoch:1"
    event_time = DomainTime(datetime(2026, 12, 6, tzinfo=timezone.utc))
    funding = allocation_funding_batch(
        run_id=run_id,
        allocation_id=allocation_id,
        grid_plan_epoch_id=epoch_id,
        source_event_id="event:funding",
        event_time=event_time,
        processing_position=1,
        assets={"BTC": exact("2"), "EUR": exact("1000")},
        inventory_assets={"BTC"},
    )
    order_id = "paper-order:1"
    accepted = managed_order_state_batch(
        run_id=run_id,
        allocation_id=allocation_id,
        grid_plan_epoch_id=epoch_id,
        source_event_id="event:accepted-order",
        event_time=event_time,
        processing_position=2,
        order_id=order_id,
        rung_id="rung:1",
        side=side,
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("0.25"),
        fixed_quote_principal=exact("100"),
        paired_rung_id="rung:2",
        paired_price=exact("110"),
        venue_quantity_step=exact("0.001"),
        venue_minimum_quantity=exact("0.001"),
        lot_id="lot:bootstrap",
    )
    reservation = build_paper_order_reservation_batch(
        run_id=run_id,
        allocation_id=allocation_id,
        epoch_id=epoch_id,
        source_event_id="event:accepted-order",
        event_time=event_time,
        processing_position=2,
        order_id=order_id,
        reservation_id="reservation:1",
        side=side,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("0.25"),
        fixed_quote_principal=exact("100"),
        fee_asset=fee_asset,
        fee_rate=exact(fee_rate, "rate"),
        lot_id="lot:bootstrap" if side == "SELL" else None,
        origin_epoch_id=epoch_id if side == "SELL" else None,
    )
    accepted = replace(accepted, postings=(*accepted.postings, *reservation.postings))
    return funding, accepted, order_id


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_terminal_reservation_cannot_be_released_twice(side: str) -> None:
    projection, order_id = open_order_projection(side=side)
    at = DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc))
    release = reservation_release_batch(
        allocation=projection, order_id=order_id, source_event_id="cancel", event_time=at,
    )
    settled = apply_posting_batch(projection, release)
    assert settled.last_invariants.passed
    assert settled.reservation("reservation:1").state is ReservationState.RECONCILED_TERMINAL
    assert settled.balance("EUR", Account.AVAILABLE) == Decimal("1000")
    assert settled.balance("BTC", Account.INVENTORY) == Decimal("2")
    with pytest.raises(ValueError, match="already reconciled"):
        reservation_release_batch(
            allocation=settled, order_id=order_id, source_event_id="cancel-repeat", event_time=at,
        )


def test_buy_cancellation_releases_the_exact_quote_reservation() -> None:
    projection, order_id = open_order_projection()

    batch = build_paper_order_cancellation_batch(
        allocation=projection,
        order_id=order_id,
        transition_id="sha256:" + "a" * 64,
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
    )
    settled = apply_posting_batch(projection, batch)

    assert batch.managed_order_evidence is not None
    assert batch.managed_order_evidence.state is ManagedOrderState.CANCELLED
    assert settled.managed_order(order_id).state is ManagedOrderState.CANCELLED
    reservation = settled.reservation("reservation:1")
    assert reservation.quantity == Decimal("0")
    assert reservation.state is ReservationState.RECONCILED_TERMINAL
    assert settled.balance("EUR", Account.AVAILABLE) == Decimal("1000")
    assert settled.balance("EUR", Account.RESERVED) == Decimal("0")


def test_sell_cancellation_restores_base_to_its_lot_and_reverses_backing() -> None:
    projection, order_id = open_order_projection(side="SELL", fee_asset="EUR", fee_rate="0.01")

    batch = build_paper_order_cancellation_batch(
        allocation=projection,
        order_id=order_id,
        transition_id="sha256:" + "a" * 64,
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
    )
    settled = apply_posting_batch(projection, batch)

    assert settled.managed_order(order_id).state is ManagedOrderState.CANCELLED
    assert settled.reservation("reservation:1").state is ReservationState.RECONCILED_TERMINAL
    assert settled.reservation("reservation:1").quantity == Decimal("0")
    assert settled.balance("BTC", Account.INVENTORY) == Decimal("2")
    assert settled.balance("BTC", Account.RESERVED) == Decimal("0")
    assert settled.balance("BTC", Account.BOOTSTRAP_REQUIREMENT) == Decimal("0")
    assert settled.balance("BTC", Account.MEMO_OFFSET) == Decimal("0")
    lot = settled.lot("lot:bootstrap")
    assert lot.native_asset == "BTC"
    assert lot.origin_epoch_id == "epoch:1"
    assert lot.inventory_quantity == Decimal("2")


def test_sell_fill_consumes_its_reserved_base_and_releases_bootstrap_backing() -> None:
    projection, order_id = open_order_projection(side="SELL", fee_asset="EUR", fee_rate="0.01")
    reservation = projection.reservation("reservation:1")
    fill = spot_fill_batch(
        run_id="run:1",
        allocation_id="allocation:1",
        grid_plan_epoch_id="epoch:1",
        source_event_id="event:sell-fill",
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        processing_position=projection.processing_position + 1,
        side="SELL",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("0.25"),
        quote_quantity=exact("30"),
        fee_asset="EUR",
        fee_quantity=exact("0.3"),
        order_id=order_id,
        fill_id="fill:sell-order",
        lot_id="lot:bootstrap",
        origin_epoch_id="epoch:1",
        reservation_obligation_id=reservation.obligation_id,
        reservation_quantity=exact("0.25"),
        bootstrap_requirement_release_quantity=exact("0.25"),
    )

    settled = apply_posting_batch(projection, fill)

    assert settled.balance("BTC", Account.INVENTORY) == Decimal("1.75")
    assert settled.balance("BTC", Account.RESERVED) == Decimal("0")
    assert settled.balance("BTC", Account.BOOTSTRAP_REQUIREMENT) == Decimal("0")
    assert settled.balance("BTC", Account.MEMO_OFFSET) == Decimal("0")
    assert settled.balance("EUR", Account.AVAILABLE) == Decimal("1029.7")
    assert settled.reservation(reservation.obligation_id).state is ReservationState.RECONCILED_TERMINAL


def test_sell_cancellation_refuses_unverified_base_fee_reservation() -> None:
    projection, order_id = open_order_projection(side="SELL", fee_asset="BTC", fee_rate="0.01")

    with pytest.raises(ValueError, match="exact base order quantity"):
        build_paper_order_cancellation_batch(
            allocation=projection,
            order_id=order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        )


def test_cancellation_batch_application_is_idempotent_in_allocation_journal(tmp_path) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "allocation.sqlite3", "run:1", "allocation:1")
    funding, accepted, order_id = open_order_batches()
    journal.append(funding)
    journal.append(accepted)
    batch = build_paper_order_cancellation_batch(
        allocation=journal.projection(),
        order_id=order_id,
        transition_id="sha256:" + "a" * 64,
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
    )

    first = journal.append(batch)
    replay = journal.append(batch)

    assert replay == first
    assert journal.projection() == first
    assert len(journal.replay()) == 3


@pytest.mark.parametrize(
    "state",
    [
        ManagedOrderState.PARTIALLY_FILLED,
        ManagedOrderState.CANCELLATION_PENDING,
        ManagedOrderState.OUTCOME_UNKNOWN,
    ],
)
def test_cancellation_refuses_non_active_or_uncertain_orders(state) -> None:
    projection, order_id = open_order_projection()
    order = projection.managed_order(order_id)
    changed = managed_order_state_batch(
        run_id=projection.run_id,
        allocation_id=projection.allocation_id,
        grid_plan_epoch_id=order.grid_plan_epoch_id,
        source_event_id="event:order-state-update",
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        processing_position=projection.processing_position + 1,
        order_id=order_id,
        rung_id=order.rung_id,
        side=order.side,
        state=state,
        base_asset=order.base_asset,
        quote_asset=order.quote_asset,
        requested_base_quantity=exact("0.25"),
        fixed_quote_principal=exact("100"),
        paired_rung_id=order.paired_rung_id,
        paired_price=exact("110"),
        venue_quantity_step=exact("0.001"),
        venue_minimum_quantity=exact("0.001"),
        lot_id=order.lot_id,
    )
    projection = apply_posting_batch(projection, changed)

    with pytest.raises(ValueError, match="active, unfilled"):
        build_paper_order_cancellation_batch(
            allocation=projection,
            order_id=order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 2, tzinfo=timezone.utc)),
        )


def test_cancellation_refuses_unknown_and_mismatched_reservations() -> None:
    projection, order_id = open_order_projection()
    with pytest.raises(ValueError, match="exactly one known managed order"):
        build_paper_order_cancellation_batch(
            allocation=projection,
            order_id="paper-order:missing",
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        )

    mismatched_reservation = replace(projection.reservations[0], order_id="paper-order:other")
    mismatched_projection = replace(projection, reservations=(mismatched_reservation,))
    with pytest.raises(ValueError, match="exactly one order reservation"):
        build_paper_order_cancellation_batch(
            allocation=mismatched_projection,
            order_id=order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        )


def test_cancellation_refuses_ambiguous_orders_and_reservations() -> None:
    projection, order_id = open_order_projection()
    ambiguous_orders = replace(
        projection,
        managed_orders=(*projection.managed_orders, projection.managed_orders[0]),
    )
    with pytest.raises(ValueError, match="exactly one known managed order"):
        build_paper_order_cancellation_batch(
            allocation=ambiguous_orders,
            order_id=order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        )

    reservation = projection.reservations[0]
    ambiguous_reservations = replace(
        projection,
        reservations=(reservation, replace(reservation, obligation_id="reservation:2")),
    )
    with pytest.raises(ValueError, match="exactly one order reservation"):
        build_paper_order_cancellation_batch(
            allocation=ambiguous_reservations,
            order_id=order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        )


def test_cancellation_refuses_order_with_unresolved_paired_obligation() -> None:
    projection, order_id = open_order_projection()
    fill = cumulative_grid_fill_batch(
        run_id=projection.run_id,
        allocation_id=projection.allocation_id,
        grid_plan_epoch_id="epoch:1",
        source_event_id="event:buy-fill",
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        processing_position=projection.processing_position + 1,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("0.25"),
        quote_quantity=exact("25"),
        fee_asset="EUR",
        fee_quantity=exact("0.025"),
        order_id=order_id,
        fill_id="fill:1",
        lot_id="lot:bootstrap",
        origin_epoch_id="epoch:1",
        order_state=ManagedOrderState.FILLED,
        reservation_obligation_id="reservation:1",
        reservation_quantity=exact("100"),
    )
    projection = apply_posting_batch(projection, fill)
    obligation = projection.pair_obligations[0]
    paired_order = projection.managed_order(obligation.paired_order_id)
    paired_reservation = build_paper_order_reservation_batch(
        run_id=projection.run_id,
        allocation_id=projection.allocation_id,
        epoch_id=paired_order.grid_plan_epoch_id,
        source_event_id="event:paired-order-reservation",
        event_time=DomainTime(datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)),
        processing_position=projection.processing_position + 1,
        order_id=paired_order.order_id,
        reservation_id="reservation:paired",
        side="SELL",
        base_asset=paired_order.base_asset,
        quote_asset=paired_order.quote_asset,
        requested_base_quantity=exact("0.25"),
        fixed_quote_principal=exact("100"),
        fee_asset="EUR",
        fee_rate=exact("0.001", "rate"),
        lot_id=paired_order.lot_id,
        origin_epoch_id=obligation.origin_epoch_id,
    )
    projection = apply_posting_batch(projection, paired_reservation)

    with pytest.raises(ValueError, match="unresolved paired obligation"):
        build_paper_order_cancellation_batch(
            allocation=projection,
            order_id=paired_order.order_id,
            transition_id="sha256:" + "a" * 64,
            event_time=DomainTime(datetime(2026, 12, 6, 0, 2, tzinfo=timezone.utc)),
        )


def test_buy_reserves_fixed_quote_principal_without_fee_headroom() -> None:
    batch = build(side="BUY", fee_asset="BTC")
    assert batch.schema_version == "posting-batch/v1"
    assert batch.managed_order_evidence is None and batch.fill_evidence is None
    assert [(p.native_asset, p.account, p.amount.decimal) for p in batch.postings] == [
        ("EUR", Account.AVAILABLE, Decimal("-100.00")),
        ("EUR", Account.RESERVED, Decimal("100.00")),
    ]
    assert all(p.order_id == "paper-order:1" for p in batch.postings)
    assert all(p.obligation_id == "reservation:1" for p in batch.postings)


def test_sell_reserves_base_plus_base_fee_and_bootstrap_backing() -> None:
    batch = build(
        side="SELL",
        fee_asset="BTC",
        requested_base_quantity=exact("2.00"),
        fee_rate=exact("0.01", "rate"),
    )
    assert [(p.native_asset, p.account, p.amount.decimal, p.cause) for p in batch.postings] == [
        ("BTC", Account.INVENTORY, Decimal("-2.0200"), PostingCause.RESERVATION),
        ("BTC", Account.RESERVED, Decimal("2.0200"), PostingCause.RESERVATION),
        (
            "BTC",
            Account.BOOTSTRAP_REQUIREMENT,
            Decimal("2.0200"),
            PostingCause.BOOTSTRAP_REQUIREMENT,
        ),
        ("BTC", Account.MEMO_OFFSET, Decimal("-2.0200"), PostingCause.BOOTSTRAP_REQUIREMENT),
    ]
    for posting in batch.postings[:2]:
        assert posting.reservation_state is ReservationState.ACTIVE
        assert posting.order_id == "paper-order:1"
        assert posting.obligation_id == "reservation:1"
        assert posting.lot_id == "lot:1" and posting.origin_epoch_id == "epoch:origin"


def test_quote_fee_sell_does_not_add_base_fee_headroom() -> None:
    batch = build(side="SELL", fee_asset="EUR", requested_base_quantity=exact("2"))
    assert [p.amount.decimal for p in batch.postings] == [
        Decimal("-2"),
        Decimal("2"),
        Decimal("2"),
        Decimal("-2"),
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"side": "BUY", "fixed_quote_principal": exact("-1")},
        {"side": "SELL", "requested_base_quantity": exact("-1")},
        {"base_asset": "btc"},
        {"processing_position": 0},
        {"order_id": ""},
        {"side": "SELL", "lot_id": None},
        {"side": "SELL", "origin_epoch_id": None},
    ],
)
def test_invalid_or_incomplete_reservation_inputs_fail_closed(overrides) -> None:
    with pytest.raises((TypeError, ValueError)):
        build(**overrides)
