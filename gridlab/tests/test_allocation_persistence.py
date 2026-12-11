from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import replace
import sqlite3

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    bind_replacement_order_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
    spot_fill_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import (
    AccountingCrashBoundary,
    SQLiteAllocationJournal,
)


UTC = timezone.utc
EVENT_TIME = DomainTime(datetime(2025, 1, 2, tzinfo=UTC))
RUN_ID = "run:ticket-07"
ALLOCATION_ID = "allocation:ticket-07"
EPOCH_ID = "epoch:one"


def exact(value: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind="native_asset_quantity")


def funding():
    return allocation_funding_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:funding",
        event_time=EVENT_TIME,
        processing_position=1,
        assets={"EUR": exact("1000.00"), "BNB": exact("1.00000000")},
    )


def fill():
    return spot_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:fill",
        event_time=EVENT_TIME,
        processing_position=2,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("100.00"),
        fee_asset="BNB",
        fee_quantity=exact("0.01000000"),
        order_id="order:buy",
        fill_id="fill:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
    )


def test_atomic_journal_batch_rolls_back_on_injected_crash(tmp_path) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "allocation.db", RUN_ID, ALLOCATION_ID)
    journal.append(funding())
    before = journal.projection()

    with pytest.raises(RuntimeError, match="injected crash"):
        journal.append(fill(), crash_after=AccountingCrashBoundary.BATCH_WRITE)

    assert journal.projection() == before
    assert journal.replay() == (funding(),)


def test_allocation_batch_joins_callers_sqlite_transaction(tmp_path) -> None:
    path = tmp_path / "runtime.db"
    journal = SQLiteAllocationJournal(path, RUN_ID, ALLOCATION_ID)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE runtime_marker (value TEXT NOT NULL)")
        connection.execute("BEGIN IMMEDIATE")
        projected = journal.append_in_transaction(connection, funding())
        connection.execute("INSERT INTO runtime_marker VALUES ('first')")
        assert projected.processing_position == 1
        connection.rollback()

    assert journal.projection() == AllocationProjection.initial(RUN_ID, ALLOCATION_ID)
    assert journal.replay() == ()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT value FROM runtime_marker").fetchall() == []
        connection.execute("BEGIN IMMEDIATE")
        journal.append_in_transaction(connection, funding())
        connection.execute("INSERT INTO runtime_marker VALUES ('committed')")
        connection.commit()

    assert journal.replay() == (funding(),)
    assert journal.projection().processing_position == 1


def test_exact_replay_projection_rebuild_and_fingerprint_are_deterministic(tmp_path) -> None:
    first = SQLiteAllocationJournal(tmp_path / "first.db", RUN_ID, ALLOCATION_ID)
    second = SQLiteAllocationJournal(tmp_path / "second.db", RUN_ID, ALLOCATION_ID)

    for journal in (first, second):
        journal.append(funding())
        journal.append(fill())

    expected = apply_posting_batch(
        apply_posting_batch(
            AllocationProjection.initial(RUN_ID, ALLOCATION_ID),
            funding(),
        ),
        fill(),
    )
    assert first.replay() == (funding(), fill())
    assert first.projection() == expected
    assert first.rebuild_projection() == expected
    assert first.projection().fingerprint == second.projection().fingerprint
    assert first.journal_fingerprint == second.journal_fingerprint


def test_legacy_v1_batch_and_projection_fingerprints_remain_compatible() -> None:
    legacy_batch = funding()
    assert legacy_batch.batch_id == content_identity(
        "posting-batch/v1", legacy_batch.legacy_identity_payload()
    )
    projection = apply_posting_batch(
        AllocationProjection.initial(RUN_ID, ALLOCATION_ID),
        legacy_batch,
    )
    assert projection.fingerprint == content_identity(
        "allocation-projection/v1",
        {
            "schema_version": projection.schema_version,
            "run_id": projection.run_id,
            "allocation_id": projection.allocation_id,
            "processing_position": projection.processing_position,
            "balances": projection.balances,
            "reservations": projection.reservations,
            "lots": projection.lots,
            "replay_fingerprint": projection.replay_fingerprint,
            "last_batch": legacy_batch.legacy_identity_payload(),
            "last_invariants": projection.last_invariants,
        },
    )
    bar_tagged = replace(legacy_batch, source_bar_index=7)
    assert bar_tagged.batch_id == legacy_batch.batch_id
    assert apply_posting_batch(AllocationProjection.initial(RUN_ID, ALLOCATION_ID), bar_tagged).fingerprint == projection.fingerprint


def test_historical_managed_order_v2_identity_and_projection_fingerprint_remain_golden() -> None:
    order = managed_order_state_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:historical-managed-order",
        event_time=EVENT_TIME,
        processing_position=2,
        order_id="order:historical-buy",
        rung_id="rung:buy",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("1.00000000"),
        fixed_quote_principal=exact("100.00"),
        paired_rung_id="rung:sell",
        paired_price=exact("110.00"),
        venue_quantity_step=exact("0.01000000"),
        venue_minimum_quantity=exact("0.01000000"),
        lot_id="lot:historical-buy",
    )
    projection = apply_posting_batch(
        apply_posting_batch(AllocationProjection.initial(RUN_ID, ALLOCATION_ID), funding()),
        order,
    )

    assert order.batch_id == (
        "sha256:927605c372e86c8f8df4059c5415536221e5a5e5f7d95cd8064bdec7caadddf5"
    )
    assert projection.fingerprint == (
        "sha256:1e275295c37c55bf95850fa06e236360fc5063fa93d17644566f99ff009670f4"
    )


def test_journal_rejects_noncontiguous_positions_without_partial_write(tmp_path) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "allocation.db", RUN_ID, ALLOCATION_ID)
    misplaced = fill()

    with pytest.raises(ValueError, match="processing position"):
        journal.append(misplaced)

    assert journal.projection() == AllocationProjection.initial(RUN_ID, ALLOCATION_ID)
    assert journal.replay() == ()


def test_journal_rejects_conflicting_duplicate_source_event(tmp_path) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "allocation.db", RUN_ID, ALLOCATION_ID)
    journal.append(funding())
    conflicting = spot_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:funding",
        event_time=EVENT_TIME,
        processing_position=2,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("100.00"),
        fee_asset="BNB",
        fee_quantity=exact("0.01000000"),
        order_id="order:buy",
        fill_id="fill:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
    )

    with pytest.raises(ValueError, match="conflicting batch identity"):
        journal.append(conflicting)
    assert journal.replay() == (funding(),)


def test_journal_rejects_identity_and_projection_corruption(tmp_path) -> None:
    path = tmp_path / "allocation.db"
    journal = SQLiteAllocationJournal(path, RUN_ID, ALLOCATION_ID)
    journal.append(funding())
    assert SQLiteAllocationJournal(path, RUN_ID, ALLOCATION_ID).projection() == journal.projection()

    with pytest.raises(ValueError, match="identity"):
        SQLiteAllocationJournal(path, "run:other", ALLOCATION_ID)

    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE allocation_projection SET fingerprint = 'sha256:corrupt'")
    with pytest.raises(RuntimeError, match="snapshot fingerprint"):
        journal.projection()


def test_journal_detects_missing_projection_and_replay_divergence(tmp_path) -> None:
    missing_path = tmp_path / "missing.db"
    missing = SQLiteAllocationJournal(missing_path, RUN_ID, ALLOCATION_ID)
    with sqlite3.connect(missing_path) as connection:
        connection.execute("DELETE FROM allocation_projection")
    with pytest.raises(RuntimeError, match="not initialized"):
        missing.projection()

    replay_path = tmp_path / "replay.db"
    replay = SQLiteAllocationJournal(replay_path, RUN_ID, ALLOCATION_ID)
    replay.append(funding())
    with sqlite3.connect(replay_path) as connection:
        connection.execute("UPDATE posting_batches SET projection_fingerprint = 'sha256:corrupt'")
    with pytest.raises(RuntimeError, match="replay fingerprint"):
        replay.rebuild_projection()


def test_cumulative_cycle_projection_replays_with_identical_fingerprints(tmp_path) -> None:
    first = SQLiteAllocationJournal(tmp_path / "cycle-first.db", RUN_ID, ALLOCATION_ID)
    second = SQLiteAllocationJournal(tmp_path / "cycle-second.db", RUN_ID, ALLOCATION_ID)
    order = managed_order_state_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:order",
        event_time=EVENT_TIME,
        processing_position=2,
        order_id="order:buy",
        rung_id="rung:buy",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("1.00000000"),
        fixed_quote_principal=exact("100.00"),
        paired_rung_id="rung:sell",
        paired_price=exact("110.00"),
        venue_quantity_step=exact("0.01000000"),
        venue_minimum_quantity=exact("0.01000000"),
        lot_id="lot:buy",
    )
    fill_batch = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:fill",
        event_time=EVENT_TIME,
        processing_position=3,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("100.00"),
        fee_asset="BTC",
        fee_quantity=exact("0.00500000"),
        order_id="order:buy",
        fill_id="fill:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED,
    )

    for journal in (first, second):
        journal.append(funding())
        journal.append(order)
        assert journal.append(order) == journal.projection()
        journal.append(fill_batch)

    obligation = first.projection().pair_obligations[0]
    sell_batch = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:sell",
        event_time=EVENT_TIME,
        processing_position=4,
        side="SELL",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("0.99000000"),
        quote_quantity=exact("108.90"),
        fee_asset="EUR",
        fee_quantity=exact("0.1089"),
        order_id=obligation.paired_order_id,
        fill_id="fill:sell",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED,
        paired_obligation_id=obligation.obligation_id,
    )
    for journal in (first, second):
        journal.append(sell_batch)

    before = first.projection()
    assert first.rebuild_projection() == before
    assert len(before.completed_cycles) == 1
    assert before.completed_cycles[0].acquisition_quote_quantity == exact("99.49").decimal
    assert before.completed_cycles[0].attributable_fees == (
        ("BTC", exact("0.00497487").decimal),
        ("EUR", exact("0.1089").decimal),
    )
    assert before.fingerprint == second.projection().fingerprint
    assert first.journal_fingerprint == second.journal_fingerprint

    duplicate = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:duplicate",
        event_time=EVENT_TIME,
        processing_position=5,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("100.00"),
        fee_asset="BTC",
        fee_quantity=exact("0.00500000"),
        order_id="order:buy",
        fill_id="fill:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED,
    )
    assert first.append(duplicate) == before
    assert first.replay() == (funding(), order, fill_batch, sell_batch)


@pytest.mark.parametrize("partial", [False, True])
def test_accepted_paired_order_binding_round_trips_through_the_journal(tmp_path, partial) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "binding.db", RUN_ID, ALLOCATION_ID)
    order = managed_order_state_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:order",
        event_time=EVENT_TIME,
        processing_position=2,
        order_id="order:buy",
        rung_id="rung:buy",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("1.00000000"),
        fixed_quote_principal=exact("100.00"),
        paired_rung_id="rung:sell",
        paired_price=exact("110.00"),
        venue_quantity_step=exact("0.01000000"),
        venue_minimum_quantity=exact("0.01000000"),
        lot_id="lot:buy",
    )
    fill_terms = dict(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        event_time=EVENT_TIME,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        fee_asset="EUR",
        order_id="order:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
    )

    journal.append(funding())
    journal.append(order)
    if partial:
        initial_fill = cumulative_grid_fill_batch(
            **fill_terms,
            source_event_id="event:partial",
            processing_position=3,
            base_quantity=exact("0.40"),
            quote_quantity=exact("40.00"),
            fee_quantity=exact("0.01"),
            fill_id="fill:partial",
            order_state=ManagedOrderState.PARTIALLY_FILLED,
        )
        before = journal.append(initial_fill)
        provisional = before.pair_obligations[0].paired_order_id
    position = 4 if partial else 3
    fill_batch = cumulative_grid_fill_batch(
        **fill_terms,
        source_event_id="event:fill",
        processing_position=position,
        base_quantity=exact("0.60" if partial else "1.00"),
        quote_quantity=exact("60.00" if partial else "100.00"),
        fee_quantity=exact("0.02"),
        fill_id="fill:buy",
        order_state=ManagedOrderState.FILLED,
    )
    if partial:
        legacy = apply_posting_batch(before, fill_batch)
        fill_batch = replace(fill_batch, resize_virtual_pair_on_completion=True)
    filled = journal.append(fill_batch)
    if partial:
        assert filled.pair_obligations[0].paired_order_id != provisional
        assert all(order.order_id != provisional for order in filled.managed_orders)
        assert filled.balances == legacy.balances
        assert filled.fills == legacy.fills
        assert filled.reservations == legacy.reservations
        assert journal.rebuild_projection() == filled
    obligation = journal.projection().pair_obligations[0]
    binding = bind_paired_order_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:accepted-paired-sell",
        event_time=EVENT_TIME,
        processing_position=position + 1,
        obligation_id=obligation.obligation_id,
        accepted_order_id="engine:o17",
    )

    bound = journal.append(binding)
    assert bound.pair_obligations[0].paired_order_id == "engine:o17"
    replay_prefix = (funding(), order, initial_fill) if partial else (funding(), order)
    assert journal.replay() == (*replay_prefix, fill_batch, binding)
    assert journal.rebuild_projection() == bound


def test_accepted_replacement_order_binding_round_trips_through_the_journal(tmp_path) -> None:
    journal = SQLiteAllocationJournal(tmp_path / "replacement-binding.db", RUN_ID, ALLOCATION_ID)
    order = managed_order_state_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:order",
        event_time=EVENT_TIME,
        processing_position=2,
        order_id="order:buy",
        rung_id="rung:buy",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        base_asset="BTC",
        quote_asset="EUR",
        requested_base_quantity=exact("1.00000000"),
        fixed_quote_principal=exact("100.00"),
        paired_rung_id="rung:sell",
        paired_price=exact("110.00"),
        venue_quantity_step=exact("0.01000000"),
        venue_minimum_quantity=exact("0.01000000"),
        lot_id="lot:buy",
    )
    buy_fill = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:buy-fill",
        event_time=EVENT_TIME,
        processing_position=3,
        side="BUY",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("100.00"),
        fee_asset="EUR",
        fee_quantity=exact("0"),
        order_id="order:buy",
        fill_id="fill:buy",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED,
    )

    journal.append(funding())
    journal.append(order)
    journal.append(buy_fill)
    obligation = journal.projection().pair_obligations[0]
    sell_fill = cumulative_grid_fill_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:sell-fill",
        event_time=EVENT_TIME,
        processing_position=4,
        side="SELL",
        base_asset="BTC",
        quote_asset="EUR",
        base_quantity=exact("1.00000000"),
        quote_quantity=exact("110.00"),
        fee_asset="EUR",
        fee_quantity=exact("0.11"),
        order_id=obligation.paired_order_id,
        fill_id="fill:sell",
        lot_id="lot:buy",
        origin_epoch_id=EPOCH_ID,
        order_state=ManagedOrderState.FILLED,
        paired_obligation_id=obligation.obligation_id,
    )
    completed = journal.append(sell_fill)
    cycle = completed.completed_cycles[0]
    binding = bind_replacement_order_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id="event:accepted-replacement-buy",
        event_time=EVENT_TIME,
        processing_position=5,
        cycle_id=cycle.cycle_id,
        accepted_order_id="engine:o21",
    )

    bound = journal.append(binding)
    assert bound.completed_cycles[0].replacement_order_id == "engine:o21"
    assert journal.replay() == (funding(), order, buy_fill, sell_fill, binding)
    assert journal.rebuild_projection() == bound
