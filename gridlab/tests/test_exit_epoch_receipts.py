"""Replay a real post-rotation SELL without changing its evidence."""

import json
import os
from pathlib import Path
import shutil
import sqlite3

import pytest
from gridlab.runtime.testnet_stopped_exit import stopped_exit
from gridlab.runtime.testnet import TestnetPlanPreview


def test_replay_successor_sell_and_refuse_changed_rotation(tmp_path):
    from gridlab.runtime.testnet_exit_epoch import successor_exit_preview

    location = os.environ.get("GRIDLAB_EXIT_EPOCH_SOURCE")
    if not location:
        pytest.skip("requires a closed Testnet successor with a stopped paired SELL")
    source = Path(location)
    lot = stopped_exit(source)
    for name in (
        "campaign.sqlite3",
        "authorization.json",
        "preview.json",
        "status.json",
        "financial-terminal.json",
    ):
        shutil.copyfile(source / name, tmp_path / name)
    initial = TestnetPlanPreview.from_payload(
        json.loads((tmp_path / "preview.json").read_bytes())["grids"][0]["preview"]
    )
    assert initial.epoch_id != lot.pair.origin_epoch_id
    plan, auth = successor_exit_preview(tmp_path, lot, initial)
    assert plan.epoch_id == lot.pair.origin_epoch_id and plan.preview_digest == auth.preview_digest
    assert plan.order_intents[0].side == "BUY"
    assert plan.order_intents[0].managed_order_id == lot.pair.origin_order_id
    db = tmp_path / "campaign.sqlite3"
    for statement in (
        "UPDATE testnet_campaign_epoch_rotations SET successor_authorization='foreign'",
        "UPDATE testnet_epoch_handoffs SET phase='CANCELLING'",
        "UPDATE testnet_admission_follow_on_proofs SET consequence_json='{}'",
        "DELETE FROM testnet_campaign_adaptation_consent",
    ):
        shutil.copyfile(source / db.name, db)
        with sqlite3.connect(db) as con:
            con.execute(statement)
        con.close()
        with pytest.raises((ValueError, KeyError)):
            successor_exit_preview(tmp_path, lot, initial)
