"""Atomic restoration of a cancelled paired SELL from an unchanged lot."""

from dataclasses import replace
from decimal import Decimal
import json

import pytest

from gridlab.accounting.allocation import (
    ManagedOrderState,
    ReservationState,
    apply_posting_batch,
    bind_paired_order_batch,
    cumulative_grid_fill_batch,
    reservation_release_batch,
    restore_paired_sell_batch,
)
from gridlab.accounting.order_reservations import build_order_reservation_batch
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import _decode_batch, _encode_batch
from test_cumulative_cycles import (
    ALLOCATION_ID,
    EPOCH_ID,
    EVENT_TIME,
    RUN_ID,
    buy_fill,
    exact,
    with_buy_order,
)


def _initial_sell():
    state = apply_posting_batch(
        with_buy_order(),
        buy_fill(
            position=3,
            fill_id="fill:buy",
            source_event_id="fill:buy",
            base_quantity="1",
            quote_quantity="100",
            fee_asset="BTC",
            fee_quantity="0.0005",
            state=ManagedOrderState.FILLED,
        ),
    )
    pair = state.pair_obligations[0]
    state = apply_posting_batch(
        state,
        bind_paired_order_batch(
            run_id=RUN_ID,
            allocation_id=ALLOCATION_ID,
            grid_plan_epoch_id=EPOCH_ID,
            source_event_id="accept-sell",
            event_time=EVENT_TIME,
            processing_position=4,
            obligation_id=pair.obligation_id,
            accepted_order_id="sell:1",
        ),
    )
    return apply_posting_batch(
        state,
        build_order_reservation_batch(
            run_id=RUN_ID,
            allocation_id=ALLOCATION_ID,
            epoch_id=EPOCH_ID,
            source_event_id="reserve",
            event_time=EVENT_TIME,
            processing_position=5,
            order_id="sell:1",
            reservation_id="reserve:1",
            side="SELL",
            base_asset="BTC",
            quote_asset="EUR",
            requested_base_quantity=exact("0.999"),
            fixed_quote_principal=exact("100"),
            fee_asset="EUR",
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id=pair.lot_id,
            origin_epoch_id=EPOCH_ID,
        ),
    )


def _cancel(state, number):
    return apply_posting_batch(
        state,
        reservation_release_batch(
            allocation=state,
            order_id=f"sell:{number}",
            source_event_id=f"cancel:{number}",
            event_time=EVENT_TIME,
        ),
    )


def _restore(state, old=1, new=2):
    return restore_paired_sell_batch(
        allocation=state,
        cancelled_order_id=f"sell:{old}",
        order_id=f"sell:{new}",
        reservation_id=f"reserve:{new}",
        source_event_id=f"restore:{new}",
        event_time=EVENT_TIME,
    )


def _fill(state, number, quantity, terminal):
    pair = state.pair_obligations[0]
    batch = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id=f"fill:{number}",
        event_time=EVENT_TIME,
        processing_position=state.processing_position + 1,
        side="SELL",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact(quantity),
        quote_quantity=exact(str(Decimal(quantity) * 110)),
        fee_asset="EUR",
        fee_quantity=exact("0.01"),
        order_id=f"sell:{number}",
        fill_id=f"fill:{number}",
        lot_id=pair.lot_id,
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED if terminal else ManagedOrderState.PARTIALLY_FILLED,
        paired_obligation_id=pair.obligation_id,
        reservation_obligation_id=f"reserve:{number}",
        reservation_quantity=exact(quantity),
        reservation_terminal=terminal,
        bootstrap_requirement_release_quantity=exact(quantity),
    )
    if terminal:
        batch = replace(batch, retiring_epoch_checkpoint="sha256:" + "1" * 64)
    return apply_posting_batch(state, batch)


def test_partial_original_sell_replay_restores_only_outstanding_base_and_keeps_dust():
    cancelled = _cancel(_fill(_initial_sell(), 1, "0.2", False), 1)
    original = cancelled.managed_order("sell:1")
    batch = _restore(cancelled)
    replayed = _decode_batch(json.loads(json.dumps(_encode_batch(batch))))
    assert replayed.batch_id == batch.batch_id
    state = apply_posting_batch(cancelled, replayed)
    assert state.managed_order("sell:1") == original
    assert state.managed_order("sell:2").paired_price == Decimal("110")
    assert state.reservation("reserve:2").quantity == Decimal("0.799")
    assert state.lots[0].inventory_quantity == Decimal("0.0005")
    assert state.balance("BTC") == cancelled.balance("BTC")
    assert state.pair_obligations[0] == replace(
        cancelled.pair_obligations[0], paired_order_id="sell:2"
    )
    settled = _fill(state, 2, "0.799", True)
    assert settled.balance("BTC") == Decimal("0.0005")
    assert settled.balance("EUR") == Decimal("1009.87")
    assert settled.reservation("reserve:2").state is ReservationState.RECONCILED_TERMINAL
    (cycle,) = settled.completed_cycles
    assert settled.managed_order(cycle.replacement_order_id).state is ManagedOrderState.SUPPRESSED
    assert settled.pair_obligations[0].cumulative_sold_base_quantity == Decimal("0.999")


def test_second_cancel_requires_fresh_claim_and_cannot_reuse_old_reservations():
    active = _initial_sell()
    with pytest.raises(ValueError):
        _restore(active)
    cancelled = _cancel(active, 1)
    batch = _restore(cancelled)
    restored = apply_posting_batch(cancelled, batch)
    with pytest.raises(ValueError):
        _restore(restored, 1, 3)
    with pytest.raises(ValueError):
        apply_posting_batch(restored, batch)
    with pytest.raises(ValueError):
        apply_posting_batch(cancelled, replace(batch, postings=batch.postings[:-2]))
    again = _cancel(restored, 2)
    assert again.lots[0].inventory_quantity == Decimal("0.9995")
    with pytest.raises(ValueError):
        _restore(again, 2, 1)
    final = apply_posting_batch(again, _restore(again, 2, 3))
    assert final.reservation("reserve:3").quantity == Decimal("0.999")
    assert final.last_invariants.passed
