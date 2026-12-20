"""Replay two closed pairs and two independent Testnet rotations without venue access."""

from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3

import pytest

from gridlab.runtime.testnet_epoch_finance import validate_transition


@pytest.fixture
def history():
    path = os.environ.get("GRIDLAB_DUAL_ROTATION_EVIDENCE")
    if not path:
        pytest.skip("requires private dual-rotation Testnet receipts")
    root = Path(path)
    uri = (root / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(sqlite3.connect(uri, uri=True)) as source:
            source.backup(db)
        after = json.loads((root / "financial-01200.json").read_text(encoding="utf-8"))
        rotations = db.execute(
            """SELECT r.grid_id,r.successor_epoch,a.report
               FROM testnet_campaign_epoch_rotations r
               JOIN testnet_epoch_assessments a ON a.checkpoint=r.checkpoint
               ORDER BY r.rowid"""
        ).fetchall()
        assert [r[0] for r in rotations] == ["diagnostic-eth", "diagnostic-btc"]
        assert all(len(g["completed_cycles"]) == 1 for g in after["grids"])
        yield db, rotations, after


@pytest.mark.parametrize("index", [0, 1])
def test_peer_progress_needs_post_activation_proof(history, index):
    db, rows, after = history
    grid, successor, raw = rows[index]
    before = json.loads(raw)
    args = dict(grid_id=grid, successor_epoch_id=successor)
    with pytest.raises(ValueError, match="processing_position changed"):
        validate_transition(before, after, **args)
    with pytest.raises(ValueError, match="processing_position changed"):
        validate_transition(before, after, grid_id=grid, rotation_db=db)
    validate_transition(before, after, rotation_db=db, **args)


@pytest.mark.parametrize("tamper", ["rotation", "owner", "posting", "fill", "order", "epoch"])
def test_peer_progress_rejects_unproven_changes(history, tamper):
    db, rows, original = history
    grid, successor, raw = rows[0]
    after = deepcopy(original)
    peer = next(g for g in after["grids"] if g["grid_id"] != grid)
    if tamper == "rotation":
        db.execute(
            "UPDATE testnet_campaign_epoch_rotations SET checkpoint='bad' WHERE grid_id!=?", (grid,)
        )
    elif tamper == "owner":
        db.execute(
            "UPDATE testnet_admission_order_owners SET venue_order_id='bad' WHERE command_id=?",
            (peer["orders"][0]["command_id"],),
        )
    elif tamper == "posting":
        db.execute(
            "UPDATE testnet_admission_posting_batches SET projection_fingerprint='bad' WHERE allocation_id=? AND processing_position=6",
            (peer["allocation_id"],),
        )
    elif tamper == "fill":
        peer["fills"][0]["fee_quantity"] = "0.001"
    elif tamper == "order":
        peer["orders"][0]["venue_order_id"] = "bad"
    else:
        peer["epoch_ids"].append("foreign")
    with pytest.raises(ValueError):
        validate_transition(
            json.loads(raw), after, grid_id=grid, successor_epoch_id=successor, rotation_db=db
        )
