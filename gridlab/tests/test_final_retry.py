"""Offline replay of the failed dual attempt and both original stopped lots."""

from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sqlite3

import pytest

from gridlab.runtime.testnet_final_retry import (
    verify_cycle_retry,
    verify_expiry_retry,
    verify_flat_retry,
    verify_peer_retry,
    verify_recovered_retry,
    verify_retry,
)


def test_unreviewed_attempt_refused(tmp_path):
    with pytest.raises(ValueError):
        verify_peer_retry(tmp_path, "campaign", "owner")
    with pytest.raises(ValueError):
        verify_recovered_retry(tmp_path, "campaign", "owner")
    with pytest.raises(ValueError):
        verify_expiry_retry(tmp_path, "campaign", "owner")
    with pytest.raises(ValueError):
        verify_cycle_retry(tmp_path, "campaign", "owner")
    with pytest.raises(ValueError):
        verify_retry(tmp_path, "campaign", "owner")
    with pytest.raises(ValueError):
        verify_flat_retry(tmp_path, "campaign", "owner")


def test_zero_fill_retry_retains_exact_previous_cutoff(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    previous = Path(location)
    source = previous.with_name(previous.name + "-r1")
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    result = verify_flat_retry(source, campaign, owner)
    original = json.loads((previous / "financial-terminal.json").read_bytes())
    assert result["executions"] == []
    assert result["observed_account_balances"] == original["observed_account_balances"]
    assert result["source_checkpoint_id"] != original["source_checkpoint_id"]
    with pytest.raises(ValueError):
        verify_flat_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_flat_retry(source, original["campaign_id"], owner)
    with pytest.raises(ValueError):
        verify_flat_retry(previous, original["campaign_id"], owner)

    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    shutil.copyfile(source / "campaign.sqlite3", tmp_path / "campaign.sqlite3")
    (tmp_path / "retained-custody.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="retained-custody"):
        verify_flat_retry(tmp_path, campaign, owner)


def test_halted_dual_preserves_all_four_lots(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    source = Path(location)
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    result = verify_retry(source, campaign, owner)
    assert result == json.loads((source / "financial-terminal.json").read_bytes())
    assert result["expected_unallocated_balances"]["ETH"] == "1.13290000"
    assert Decimal(result["observed_account_balances"]["ETH"]) == Decimal("1.1401")
    assert Decimal(result["observed_account_balances"]["BTC"]) == Decimal("1.00337")
    with pytest.raises(ValueError):
        verify_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_retry(source, "other", owner)

    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    shutil.copyfile(source / "campaign.sqlite3", tmp_path / "campaign.sqlite3")
    with pytest.raises(ValueError, match="predecessor"):
        verify_retry(tmp_path, campaign, owner)
    retained = json.loads((tmp_path / "retained-custody.json").read_bytes())
    retained["inventory_lots"].pop()
    (tmp_path / "retained-custody.json").write_text(json.dumps(retained), encoding="utf-8")
    with pytest.raises(ValueError, match="retained-custody"):
        verify_retry(tmp_path, campaign, owner)
    (tmp_path / "campaign.sqlite3-wal").write_bytes(b"uncheckpointed")
    with pytest.raises(ValueError, match="journal"):
        verify_retry(tmp_path, campaign, owner)


def test_closed_cycle_retry_preserves_prior_inventory_and_realized_quote(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    base = Path(location)
    source = base.with_name(base.name + "-r2")
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    result = verify_cycle_retry(source, campaign, owner)
    prior = json.loads((base.with_name(base.name + "-r1") / "financial-terminal.json").read_bytes())
    before = prior["observed_account_balances"]
    after = result["observed_account_balances"]
    assert Decimal(after["USDT"]) - Decimal(before["USDT"]) == Decimal("0.0196194")
    assert all(Decimal(before[a]) == Decimal(after[a]) for a in before if a != "USDT")
    assert [len(g["completed_cycles"]) for g in result["grids"]] == [1, 1]
    with pytest.raises(ValueError):
        verify_cycle_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_cycle_retry(source, prior["campaign_id"], owner)
    with pytest.raises(ValueError):
        verify_cycle_retry(base, campaign, owner)
    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    db = tmp_path / "campaign.sqlite3"
    shutil.copyfile(source / db.name, db)
    with sqlite3.connect(db) as connection:
        connection.execute("DELETE FROM testnet_campaign_cancellations")
    connection.close()
    with pytest.raises(ValueError, match="campaign.sqlite3"):
        verify_cycle_retry(tmp_path, campaign, owner)


def test_expiry_retry_segregates_fifth_lot_and_three_completed_cycles(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    base = Path(location)
    source = base.with_name(base.name + "-r3")
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    ledger = verify_expiry_retry(source, campaign, owner)
    assert ledger == json.loads((source / "financial-terminal.json").read_bytes())
    prior = json.loads((base.with_name(base.name + "-r2") / "financial-terminal.json").read_bytes())
    before = prior["observed_account_balances"]
    after = ledger["observed_account_balances"]
    assert Decimal(after["USDT"]) - Decimal(before["USDT"]) == (
        Decimal("0.0290334") - Decimal("9.920952")
    )
    assert Decimal(after["ETH"]) - Decimal(before["ETH"]) == Decimal("0.0072")
    assert all(Decimal(before[a]) == Decimal(after[a]) for a in before if a not in ("ETH", "USDT"))
    assert [len(g["completed_cycles"]) for g in ledger["grids"]] == [3, 0]
    with pytest.raises(ValueError):
        verify_expiry_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_expiry_retry(source, prior["campaign_id"], owner)
    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    shutil.copyfile(source / "campaign.sqlite3", tmp_path / "campaign.sqlite3")
    ledger["grids"][1]["inventory_lots"][0]["inventory"] = "0"
    (tmp_path / "financial-terminal.json").write_text(json.dumps(ledger), encoding="utf-8")
    with pytest.raises(ValueError, match="financial-terminal.json"):
        verify_expiry_retry(tmp_path, campaign, owner)


def test_recovery_requires_prior_stop_and_reconciliation_of_one_ambiguous_sell(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    base = Path(location)
    source = base.with_name(base.name + "-r4b")
    frozen = source / "frozen-unresolved"
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    original = json.loads((frozen / "financial-terminal.json").read_bytes())
    with pytest.raises(ValueError):
        verify_recovered_retry(frozen, campaign, owner)
    recovered = verify_recovered_retry(source, campaign, owner)
    assert recovered == json.loads((source / "financial-terminal.json").read_bytes())
    assert original["unresolved_execution_ids"] == [
        original["executions"][-1]["execution_identity"]
    ]
    assert recovered["unresolved_execution_ids"] == []
    assert recovered["executions"][-1]["trade_id"] == 229741
    assert recovered["executions"][-1]["status"] == "APPLIED"
    assert [len(g["completed_cycles"]) for g in recovered["grids"]] == [0, 2]
    assert Decimal(recovered["grids"][0]["balances"]["BTC"]) == Decimal("0.00044")
    assert Decimal(recovered["grids"][1]["balances"]["USDT"]) == Decimal("45.019872")
    assert recovered["observed_account_balances"] == original["observed_account_balances"]
    with pytest.raises(ValueError):
        verify_recovered_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_recovered_retry(source, "other", owner)
    archive = tmp_path / "frozen-unresolved"
    archive.mkdir()
    for path in frozen.glob("*.json"):
        shutil.copyfile(path, archive / path.name)
    shutil.copyfile(frozen / "campaign.sqlite3", archive / "campaign.sqlite3")
    shutil.copyfile(source / "financial-terminal.json", archive / "financial-terminal.json")
    with pytest.raises(ValueError, match="financial-terminal.json"):
        verify_recovered_retry(tmp_path, campaign, owner)


def test_peer_retry_keeps_seven_lots_and_two_closed_cycles(tmp_path):
    location = os.environ.get("GRIDLAB_FINAL_RETRY_SOURCE")
    if not location:
        pytest.skip("requires reviewed halted dual receipts")
    base = Path(location)
    source = base.with_name(base.name + "-r5")
    opening = json.loads((source / "opening.json").read_bytes())
    owner = opening["account_owner"]
    campaign = opening["campaign_id"]
    ledger = verify_peer_retry(source, campaign, owner)
    assert ledger == json.loads((source / "financial-terminal.json").read_bytes())
    previous = base.with_name(base.name + "-r4b")
    prior = json.loads((previous / "financial-terminal.json").read_bytes())
    before = prior["observed_account_balances"]
    after = ledger["observed_account_balances"]
    assert Decimal(after["USDT"]) - Decimal(before["USDT"]) == Decimal("0.019316")
    assert all(Decimal(before[a]) == Decimal(after[a]) for a in before if a != "USDT")
    assert [len(g["completed_cycles"]) for g in ledger["grids"]] == [2, 0]
    with pytest.raises(ValueError):
        verify_peer_retry(source, campaign, "other")
    with pytest.raises(ValueError):
        verify_peer_retry(source, prior["campaign_id"], owner)
    for path in source.glob("*.json"):
        shutil.copyfile(path, tmp_path / path.name)
    db = tmp_path / "campaign.sqlite3"
    shutil.copyfile(source / db.name, db)
    with sqlite3.connect(db) as connection:
        connection.execute("DELETE FROM testnet_epoch_handoffs")
    connection.close()
    with pytest.raises(ValueError, match="campaign.sqlite3"):
        verify_peer_retry(tmp_path, campaign, owner)
