"""Exercise the final observation admission boundary without exchange access."""

import json
import os
from pathlib import Path

import pytest

from gridlab.runtime.testnet_campaign_application import (
    CampaignBlocked,
    _require_previous_stage,
    _retained_boundary,
    _retry_boundary,
    _validated_stage,
    load_testnet_account_manifest,
)


def test_final_manifest_and_deadline():
    path = Path(__file__).parents[1] / "examples/testnet-multi-grid/supervised/private-final.json"
    manifest = load_testnet_account_manifest(path, executable_campaign=True)
    _validated_stage("t07final", manifest, 10800)
    with pytest.raises(CampaignBlocked):
        _validated_stage("t07final", manifest, 10799)


def test_retention_rejects_movement_and_reuse():
    source = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not source:
        pytest.skip("private stopped ledger required")
    ledger = json.loads((Path(source) / "financial-terminal.json").read_bytes())
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = {"BTCUSDT": 1045618, "ETHUSDT": 226901}
    retained = _retained_boundary(ledger, rows, cursors)
    assert retained["outside_new_grids"] and not retained["order_authority"]
    for symbol in cursors:
        with pytest.raises(CampaignBlocked):
            _retained_boundary(ledger, rows, {**cursors, symbol: cursors[symbol] + 1})
    eth = next(row for row in rows if row["asset"] == "ETH")
    eth["free"] = "1.13289999"
    with pytest.raises(ValueError):
        _retained_boundary(ledger, rows, cursors)
    eth["free"] = "1.1329"
    ledger["grids"][0]["inventory_lots"].pop()
    with pytest.raises(CampaignBlocked):
        _retained_boundary(ledger, rows, cursors)


def test_stopped_dual_retry_requires_exact_lineage_and_four_distinct_lots(tmp_path):
    source = os.environ.get("GRIDLAB_DUAL_SOURCE")
    if not source:
        pytest.skip("private dual observation required")
    failed = Path(source).resolve()
    original = failed.parent / "private-t07auto5-r1-eth-20261216"
    opening = json.loads((failed / "opening.json").read_bytes())
    marker = dict(
        stage="t07final",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=10800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
        retained_custody=json.loads((failed / "retained-custody.json").read_bytes()),
    )
    authority = tmp_path / "authority.json"

    def review():
        authority.write_text(json.dumps(marker))
        return _require_previous_stage(
            "t07final", authority, retry=(original, failed), owner=opening["account_owner"]
        )

    ledger = review()
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = {"BTCUSDT": 1135773, "ETHUSDT": 228677}
    result = _retry_boundary(ledger, rows, cursors, marker)
    assert len(result["inventory_lots"]) == 4 and result["order_authority"] is False
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, {**cursors, "BTCUSDT": 1135774}, marker)
    marker["active"] = True
    with pytest.raises(CampaignBlocked):
        review()
    marker["active"] = False
    marker["retained_custody"]["inventory_lots"].pop()
    with pytest.raises(CampaignBlocked):
        review()
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, cursors, marker)


def test_zero_fill_retry_retains_exact_prior_custody(tmp_path):
    source = os.environ.get("GRIDLAB_FLAT_DUAL_SOURCE")
    if not source:
        pytest.skip("private flat dual observation required")
    failed = Path(source).resolve()
    original = failed.parent / "private-t07auto5-r1-eth-20261216"
    opening = json.loads((failed / "opening.json").read_bytes())
    custody = json.loads((failed / "retained-custody.json").read_bytes())
    marker = dict(
        stage="t07final",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=10800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
        retained_custody=custody,
    )
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps(marker))
    ledger = _require_previous_stage(
        "t07final", authority, retry=(original, failed), owner=opening["account_owner"]
    )
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = opening["opening_trade_cursors"]
    assert _retry_boundary(ledger, rows, cursors, marker) == custody
    with pytest.raises(CampaignBlocked):
        _retry_boundary({**ledger, "executions": [{}]}, rows, cursors, marker)
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, {**cursors, "ETHUSDT": 228678}, marker)
    rows[0]["locked"] = "0.001"
    with pytest.raises(ValueError):
        _retry_boundary(ledger, rows, cursors, marker)


def test_closed_pair_retry_keeps_only_the_prior_four_lots(tmp_path):
    source = os.environ.get("GRIDLAB_CYCLE_DUAL_SOURCE")
    if not source:
        pytest.skip("private dual cycles required")
    failed = Path(source).resolve()
    original = failed.parent / "private-t07auto5-r1-eth-20261216"
    opening = json.loads((failed / "opening.json").read_bytes())
    custody = json.loads((failed / "retained-custody.json").read_bytes())
    marker = dict(
        stage="t07final",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=10800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
        retained_custody=custody,
    )
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps(marker))
    ledger = _require_previous_stage(
        "t07final", authority, retry=(original, failed), owner=opening["account_owner"]
    )
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = {"BTCUSDT": 1138343, "ETHUSDT": 229035}
    verified = _retry_boundary(ledger, rows, cursors, marker)
    assert verified["inventory_lots"] == custody["inventory_lots"]
    assert verified["closed_cycle_checkpoint"] == ledger["source_checkpoint_id"]
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, opening["opening_trade_cursors"], marker)
    ledger["grids"][0]["inventory_lots"][0]["inventory"] = "0.00000001"
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, cursors, marker)


def test_expired_request_retry_protects_new_eth_lot(tmp_path):
    source = os.environ.get("GRIDLAB_EXPIRY_DUAL_SOURCE")
    if not source:
        pytest.skip("private expiry evidence required")
    failed = Path(source).resolve()
    original = failed.parent / "private-t07auto5-r1-eth-20261216"
    opening = json.loads((failed / "opening.json").read_bytes())
    custody = json.loads((failed / "retained-custody.json").read_bytes())
    marker = dict(
        stage="t07final",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=10800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
        retained_custody=custody,
    )
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps(marker))
    ledger = _require_previous_stage(
        "t07final", authority, retry=(original, failed), owner=opening["account_owner"]
    )
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = {"BTCUSDT": 1141995, "ETHUSDT": 229270}
    verified = _retry_boundary(ledger, rows, cursors, marker)
    assert verified["inventory_lots"][:-1] == custody["inventory_lots"]
    assert verified["inventory_lots"][-1]["asset"] == "ETH"
    assert not verified["order_authority"]
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, opening["opening_trade_cursors"], marker)
    lot = next(lot for g in ledger["grids"] for lot in g["inventory_lots"] if lot["asset"] == "ETH")
    lot["inventory"] = "0.00719999"
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, cursors, marker)


@pytest.mark.parametrize(
    ("source_key", "btc_cursor"),
    [("GRIDLAB_RECOVERED_SOURCE", 1144539), ("GRIDLAB_PEER_SOURCE", 1146212)],
)
def test_recovery_requires_settled_sell_and_two_backed_btc_lots(tmp_path, source_key, btc_cursor):
    source = os.environ.get(source_key)
    if not source:
        pytest.skip("recovered Testnet history required")
    failed = Path(source).resolve()
    original = failed.parent / "private-t07auto5-r1-eth-20261216"
    opening = json.loads((failed / "opening.json").read_bytes())
    custody = json.loads((failed / "retained-custody.json").read_bytes())
    marker = dict(
        stage="t07final",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=10800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
        retained_custody=custody,
    )
    authority = tmp_path / "authority.json"
    authority.write_text(json.dumps(marker))
    ledger = _require_previous_stage(
        "t07final", authority, retry=(original, failed), owner=opening["account_owner"]
    )
    rows = [
        {"asset": key, "free": value, "locked": "0"}
        for key, value in ledger["observed_account_balances"].items()
    ]
    cursors = {"BTCUSDT": btc_cursor, "ETHUSDT": 229741}
    verified = _retry_boundary(ledger, rows, cursors, marker)
    if source_key == "GRIDLAB_PEER_SOURCE":
        assert verified["inventory_lots"] == custody["inventory_lots"]
        assert len(verified["inventory_lots"]) == 7
        assert verified["peer_checkpoint"] == ledger["source_checkpoint_id"]
        with pytest.raises(CampaignBlocked):
            _retry_boundary(ledger, rows, opening["opening_trade_cursors"], marker)
        ledger["grids"][0]["inventory_lots"][0]["inventory"] = "0.00000001"
        with pytest.raises(CampaignBlocked):
            _retry_boundary(ledger, rows, cursors, marker)
        return
    assert verified["inventory_lots"][:-2] == custody["inventory_lots"]
    assert len(verified["inventory_lots"]) == 7
    assert not verified["order_authority"]
    unresolved = json.loads((failed / "frozen-unresolved" / "financial-terminal.json").read_bytes())
    with pytest.raises(CampaignBlocked):
        _retry_boundary(unresolved, rows, cursors, marker)
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, opening["opening_trade_cursors"], marker)
    lot = next(lot for g in ledger["grids"] for lot in g["inventory_lots"] if lot["asset"] == "BTC")
    lot["inventory"] = "0.00021999"
    with pytest.raises(CampaignBlocked):
        _retry_boundary(ledger, rows, cursors, marker)
