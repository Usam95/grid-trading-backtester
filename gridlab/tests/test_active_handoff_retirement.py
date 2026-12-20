"""Offline regression for a retiring SELL across two active Testnet handoffs."""

from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3

import pytest

from gridlab.runtime.testnet_campaign_settlement import (
    SQLiteTestnetCampaignSettlementStore as Store,
    _decode_execution,
)
from gridlab.runtime.testnet_epoch_retirement import retiring_checkpoint


def test_replay_stopped_exit_on_disposable_database(tmp_path):
    source = os.environ.get("GRIDLAB_R4B_SOURCE")
    if not source:
        pytest.skip("requires stopped r4b Testnet evidence")
    database = Path(source) / "campaign.sqlite3"
    for suffix in ("-wal", "-journal"):
        journal = Path(str(database) + suffix)
        assert not journal.exists() or not journal.stat().st_size
    path = tmp_path / "replay.sqlite3"
    uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
    with (
        closing(sqlite3.connect(uri, uri=True)) as src,
        closing(sqlite3.connect(path)) as dst,
    ):
        src.backup(dst)
    store = Store(path)
    with closing(sqlite3.connect(path)) as db:
        ((raw,),) = db.execute(
            "SELECT execution_json FROM testnet_campaign_executions WHERE status='UNRESOLVED'"
        )
        execution = _decode_execution(json.loads(raw))
        assert execution.trade_id == 229741 and execution.side == "SELL"
        ((command,),) = db.execute(
            "SELECT command_id FROM testnet_admission_order_owners WHERE venue_order_id='3337474'"
        )
        owner = store._owner_by_command(db, command)
        checkpoint = retiring_checkpoint(db, owner)
        assert checkpoint
        for mutation in (
            "UPDATE testnet_epoch_assessments SET decision='{}' WHERE sequence=8",
            "UPDATE testnet_epoch_assessments SET report='{}' WHERE sequence=8",
            "UPDATE testnet_epoch_assessments SET decision='{}' WHERE sequence=9",
            "UPDATE testnet_epoch_handoffs SET evidence='foreign' WHERE phase='ACTIVE'",
        ):
            db.execute(mutation)
            with pytest.raises(ValueError):
                retiring_checkpoint(db, owner)
            db.rollback()
        before = store._allocation_projection(db, owner.allocation_id)
    receipt = store.settle_execution(execution, recorded_at=execution.received_time)
    assert receipt.status == "APPLIED"
    replay = store.settle_execution(execution, recorded_at=execution.received_time)
    assert replay.status == "DUPLICATE"
    with closing(sqlite3.connect(path)) as db:
        after = store._allocation_projection(db, owner.allocation_id)
        assert after.last_invariants.passed
        assert after.last_batch.retiring_epoch_checkpoint == checkpoint
        assert after.processing_position == before.processing_position + 1
        assert before.balance("ETH") - after.balance("ETH") == Decimal("0.0072")
        assert after.balance("USDT") - before.balance("USDT") == Decimal("9.9288")
        assert len(after.completed_cycles) == len(before.completed_cycles) + 1
        assert sum(o.state.value == "SUPPRESSED" for o in after.managed_orders) == 1
        assert not any(r.quantity for r in after.reservations)
