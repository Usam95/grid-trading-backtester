"""Verify exact SQLite journal reads and transaction ownership during SELL recovery."""

from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

from gridlab.accounting.allocation import ManagedOrderState, bind_paired_order_batch
from gridlab.persistence.allocation_journal import SQLiteAllocationJournal
from test_cumulative_cycles import (
    ALLOCATION_ID,
    EPOCH_ID,
    EVENT_TIME,
    RUN_ID,
    buy_fill,
    funded,
    with_buy_order,
)
from test_restored_paired_sell import _cancel, _fill, _initial_sell, _restore


def _cancelled_sell(path):
    journal = SQLiteAllocationJournal(path, RUN_ID, ALLOCATION_ID)
    journal.append(funded().last_batch)
    journal.append(with_buy_order().last_batch)
    bought = journal.append(
        buy_fill(
            position=3,
            fill_id="fill:buy",
            source_event_id="fill:buy",
            base_quantity="1",
            quote_quantity="100",
            fee_asset="BTC",
            fee_quantity="0.0005",
            state=ManagedOrderState.FILLED,
        )
    )
    journal.append(
        bind_paired_order_batch(
            run_id=RUN_ID,
            allocation_id=ALLOCATION_ID,
            grid_plan_epoch_id=EPOCH_ID,
            source_event_id="accept-sell",
            event_time=EVENT_TIME,
            processing_position=4,
            obligation_id=bought.pair_obligations[0].obligation_id,
            accepted_order_id="sell:1",
        )
    )
    active = journal.append(_initial_sell().last_batch)
    partial = journal.append(_fill(active, 1, "0.2", False).last_batch)
    cancelled = journal.append(_cancel(partial, 1).last_batch)
    return journal, cancelled


def test_restoration_requires_the_correct_caller_transaction(tmp_path):
    path = tmp_path / "source.sqlite3"
    journal, cancelled = _cancelled_sell(path)
    other_path = tmp_path / "unrelated.sqlite3"
    other, unrelated = _cancelled_sell(other_path)
    restore = _restore(cancelled)
    with closing(sqlite3.connect(path)) as con, closing(sqlite3.connect(other_path)) as foreign:
        with pytest.raises(ValueError, match="active caller transaction"):
            journal.append_in_transaction(con, restore)
        foreign.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="different database"):
            journal.append_in_transaction(foreign, restore)
        foreign.commit()
        con.execute("BEGIN IMMEDIATE")
        provisional = journal.append_in_transaction(con, restore)
        assert provisional.reservation("reserve:2").quantity == Decimal("0.799")
        con.rollback()
        assert journal._batch_at(con, restore.processing_position) is None
    assert other.projection() == unrelated
    assert journal.projection() == cancelled
    assert journal.rebuild_projection() == cancelled
    assert journal.append(restore) == provisional
    assert journal.rebuild_projection() == provisional


@pytest.mark.parametrize("damage", ["missing_funding", "changed_batch_id", "missing_checkpoint"])
def test_restoration_detects_missing_or_changed_history(tmp_path, damage):
    path = tmp_path / "replay.sqlite3"
    journal, cancelled = _cancelled_sell(path)
    restored = journal.append(_restore(cancelled))
    settled = journal.append(_fill(restored, 2, "0.799", True).last_batch)
    (cycle,) = settled.completed_cycles
    assert settled.managed_order(cycle.replacement_order_id).state is ManagedOrderState.SUPPRESSED
    assert settled.balance("BTC") == Decimal("0.0005")
    assert settled.balance("EUR") == Decimal("1009.87")
    assert journal.rebuild_projection() == settled
    with closing(sqlite3.connect(path)) as con:
        assert journal._batch_at(con, 1) == funded().last_batch
        assert journal._batch_at(con, settled.processing_position) == settled.last_batch
        if damage == "missing_funding":
            con.execute("DELETE FROM posting_batches WHERE processing_position=1")
            con.commit()
            assert journal._batch_at(con, 1) is None
        else:
            if damage == "changed_batch_id":
                con.execute(
                    "UPDATE posting_batches SET batch_id=? WHERE processing_position=?",
                    ("sha256:" + "0" * 64, settled.processing_position),
                )
            else:
                con.execute(
                    "UPDATE posting_batches SET batch_json=json_remove(batch_json, "
                    "'$.retiring_epoch_checkpoint') WHERE processing_position=?",
                    (settled.processing_position,),
                )
            con.commit()
            with pytest.raises(RuntimeError, match="posting identity diverged"):
                journal._batch_at(con, settled.processing_position)
    if damage == "missing_checkpoint":
        with pytest.raises(RuntimeError, match="replay fingerprint diverged"):
            journal.rebuild_projection()
    assert journal.projection() == settled
