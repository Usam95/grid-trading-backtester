"""No transport. Exercise the exact stopped Testnet predecessor and corrupt copies."""

from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sqlite3

import pytest

from gridlab.runtime.testnet_retained_handoff import verify_retained


def test_absent_predecessor_cannot_be_used(tmp_path):
    with pytest.raises(ValueError):
        verify_retained(tmp_path, "campaign", "owner")


def test_two_stopped_pairs_remain_outside_the_successor(tmp_path):
    location = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not location:
        pytest.skip("requires stopped two-epoch receipts")
    source = Path(location)
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    result = verify_retained(source, campaign, owner)
    assert result == json.loads((source / "financial-terminal.json").read_bytes())
    assert Decimal(result["observed_account_balances"]["ETH"]) == (
        Decimal(result["expected_unallocated_balances"]["ETH"]) + Decimal("0.0142")
    )
    with pytest.raises(ValueError):
        verify_retained(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_retained(source, "other", owner)

    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    db = tmp_path / "campaign.sqlite3"
    shutil.copyfile(source / db.name, db)
    with sqlite3.connect(db) as connection:
        connection.execute("DELETE FROM testnet_campaign_cancellations")
    connection.close()
    with pytest.raises(ValueError, match="cancellation"):
        verify_retained(tmp_path, campaign, owner)
    shutil.copyfile(source / db.name, db)
    result["grids"][0]["balances"]["ETH"] = "0.0071"
    (tmp_path / "financial-terminal.json").write_text(json.dumps(result), encoding="utf-8")
    with pytest.raises(ValueError):
        verify_retained(tmp_path, campaign, owner)
