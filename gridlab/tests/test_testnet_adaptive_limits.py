"""No external calls. Check the isolated ETH campaign against its authorized envelope."""

import hashlib
import json
import os
from copy import deepcopy
from decimal import Decimal
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import testnet_private_policy as policy
from gridlab.runtime.testnet_campaign_session import ADAPTATION_POLICY
from gridlab.runtime.testnet_account_store import testnet_account_scope_id as scope_id
from test_private_testnet_campaigns import _prior_files
from gridlab.runtime.testnet_campaign_application import (
    CampaignBlocked,
    _require_previous_stage,
    _validated_stage,
)
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest


@pytest.fixture
def manifest():
    path = (
        Path(__file__).resolve().parents[1]
        / "examples/testnet-multi-grid/supervised/private-eth-adaptive.json"
    )
    return load_testnet_account_manifest(path, executable_campaign=True)


def test_rehearsal_limits_and_ancestor(tmp_path, manifest):
    (grid,) = manifest.grids
    _validated_stage("t07auto", manifest, 1800)
    for field, value in (
        ("local_max_open_buy_notional", "21"),
        ("principal_quote", "11"),
        ("fee_reserve_quote", "4"),
    ):
        changed = replace(grid, **{field: ExactDecimal.parse(value, kind="quote_quantity")})
        with pytest.raises(CampaignBlocked):
            _validated_stage("t07auto", replace(manifest, grids=(changed,)), 1800)
    with pytest.raises(CampaignBlocked):
        _validated_stage("t07auto", manifest, 1799)
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t07auto", tmp_path / "missing")
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t07auto", tmp_path / "missing", retry=(tmp_path, tmp_path))


@pytest.mark.parametrize("stage", ["t07auto2", "t07auto3", "t07auto4", "t07auto5"])
def test_follow_on_exact_limits(manifest, stage):
    (grid,) = manifest.grids
    _validated_stage(stage, manifest, 1800)
    for field, value in (
        ("allocated_quote", "46"),
        ("principal_quote", "9"),
        ("principal_quote", "11"),
        ("local_max_open_buy_notional", "21"),
        ("fee_reserve_quote", "4"),
        ("level_count_including_bounds", 5),
    ):
        if isinstance(value, str):
            value = ExactDecimal.parse(value, kind="quote_quantity")
        changed = replace(grid, **{field: value})
        with pytest.raises(CampaignBlocked):
            total = manifest.unallocated_quote.decimal + changed.allocated_quote.decimal
            proposed = replace(
                manifest,
                grids=(changed,),
                total_quote=ExactDecimal.parse(format(total, "f"), kind="quote_quantity"),
            )
            _validated_stage(stage, proposed, 1800)


def test_restored_handoff_rejects_foreign_or_missing_evidence(tmp_path):
    from gridlab.runtime.testnet_exit_closeout import verify_opening

    path = tmp_path / "marker.json"
    for fields in (
        {},
        {"stage": "RESTORED_EXIT", "active": True},
        {"stage": "t07auto3", "qualified": True},
    ):
        path.write_text(json.dumps(fields))
        with pytest.raises(CampaignBlocked):
            _require_previous_stage("t07auto4", path, owner="owner")
    handoff = dict(
        source_campaign="previous", exit_cursor=91, observed_account_balances={"ETH": "0"}
    )
    rows = [{"asset": "ETH"}]
    verify_opening(handoff, "new", {"ETHUSDT": 91}, rows)
    for campaign, cursor, assets in (
        ("previous", 91, rows),
        ("new", 92, rows),
        ("new", 90, rows),
        ("new", 91, []),
    ):
        with pytest.raises(ValueError):
            verify_opening(handoff, campaign, {"ETHUSDT": cursor}, assets)


def test_exact_zero_fill_predecessor(tmp_path, manifest):
    path = tmp_path / "prior"
    prior = _prior_files(path, "t07auto", 1800, "owner", manifest=manifest.to_payload())
    marker = tmp_path / "marker.json"
    authority = dict(
        **prior,
        stage="t07auto",
        active=False,
        qualified=True,
        readiness_passed=True,
        duration_seconds=1800,
    )
    marker.write_text(json.dumps(authority))
    payload = manifest.to_payload()
    (profile,) = payload["grids"]
    scope = scope_id(manifest)
    deadline = "2026-12-14T00:30:00+00:00"

    def update(name, **changes):
        file = path / (name + ".json")
        row = json.loads(file.read_text()) | changes
        if name == "financial-terminal":
            row.pop("source_checkpoint_id", None)
            row["source_checkpoint_id"] = content_identity(
                "testnet-offline-source-checkpoint/v1", row
            )
        file.write_text(json.dumps(row))

    update("opening", manifest=payload)
    order = dict(
        command_id="c",
        client_order_id="client",
        venue_order_id="123",
        epoch_id="epoch",
        execution_state="CANCELLED",
        side="BUY",
        state="CANCELLED",
        dispatch_state="ACKNOWLEDGED",
        symbol="ETHUSDT",
        managed_order_id="order",
        fixed_quote_principal="10",
        paired_obligation=None,
        requested_base_quantity="0.003",
        cumulative_base_quantity="0",
        cumulative_net_base_quantity="0",
        reservations=[dict(state="RECONCILED_TERMINAL", quantity="0", asset="USDT")],
    )
    update(
        "status",
        manifest_id=manifest.manifest_id,
        adaptation_policy=ADAPTATION_POLICY,
        private_policy=policy.VERSION,
        qualification_failures=[],
        financial_checkpoint=dict(cutoff=deadline),
        deadline=deadline,
        preview_set_digest="preview",
        orders=[order | dict(status="ACKNOWLEDGED")],
    )
    grid = dict(
        symbol="ETHUSDT",
        profile=profile,
        grid_id="eth",
        run_id="run",
        allocation_id="allocation",
        fills=[],
        inventory_lots=[],
        completed_cycles=[],
        fees_by_asset={},
        stop_state=dict(status="STOPPED"),
        orders=[order],
        epoch_ids=["epoch"],
        balances={"USDT": "45"},
        balance_breakdown={
            "USDT": {
                "available": "45",
                "owned": "45",
                "inventory": "0",
                "reserved": "0",
                "retained": "0",
            }
        },
        history_limits=dict(
            orders_total=1,
            orders_truncated=False,
            fills_total=0,
            fills_truncated=False,
            inventory_lots_total=0,
            inventory_lots_truncated=False,
            completed_cycles_total=0,
            completed_cycles_truncated=False,
        ),
    )
    holdings = {"USDT": payload["total_quote"]["value"], "BTC": "0.001"}
    body = json.dumps(
        {"balances": [dict(asset=key, free=amount, locked="0") for key, amount in holdings.items()]}
    )
    raw = json.dumps(
        dict(
            kind="account_snapshot",
            source_channel="binance-testnet-rest-account",
            source_payload_sha256="a" * 64,
        )
    )
    update(
        "financial-terminal",
        manifest=payload,
        manifest_id=manifest.manifest_id,
        account_scope_id=scope,
        cutoff=deadline,
        grids=[grid],
        executions=[],
        fees=dict(complete=True, by_asset={}),
        source_positions=dict(execution_count=0),
        canonical_account_balances=holdings,
        observed_account_balances=holdings,
        expected_unallocated_balances={
            "USDT": payload["unallocated_quote"]["value"],
            "BTC": "0.001",
        },
        source_times=dict(
            received=deadline,
            source_channel="binance-testnet-rest-account-snapshot",
            source_payload_sha256="sha256:" + "a" * 64,
        ),
    )
    with closing(sqlite3.connect(path / "campaign.sqlite3")) as db, db:
        db.executescript("""
            CREATE TABLE testnet_admission_order_owners(campaign_id,generation_id,grid_id,run_id,allocation_id,symbol,epoch_id,command_id,managed_order_id,client_order_id,venue_order_id);
            INSERT INTO testnet_admission_order_owners VALUES ('prior','g','eth','run','allocation','ETHUSDT','epoch','c','order','client','123');
            CREATE TABLE testnet_campaign_executions(execution_identity);
            CREATE TABLE testnet_campaign_epoch_rotations(id);
            CREATE TABLE testnet_campaign_cancellations(placement_command_id,state);
            INSERT INTO testnet_campaign_cancellations VALUES ('c','RECONCILED');
            CREATE TABLE testnet_campaign_adaptation_consent(policy,manifest_id,original_preview,deadline);
            CREATE TABLE testnet_balance_observations(sequence,account_scope_id,generation_id,receipt_id,received_at,metadata_json,metadata_sha256,balance_body_sha256);
            CREATE TABLE testnet_balance_observation_bodies(account_scope_id,generation_id,balance_body_sha256,balance_body_json);
        """)
        db.execute(
            "INSERT INTO testnet_campaign_adaptation_consent VALUES (?,?,?,?)",
            (ADAPTATION_POLICY, manifest.manifest_id, "preview", deadline),
        )
        digest = hashlib.sha256(body.encode()).hexdigest()
        db.execute(
            "INSERT INTO testnet_balance_observations VALUES (1,?,'g','prior/account/1',?,?,?,?)",
            (scope, deadline, raw, hashlib.sha256(raw.encode()).hexdigest(), digest),
        )
        db.execute(
            "INSERT INTO testnet_balance_observation_bodies VALUES (?,'g',?,?)",
            (scope, digest, body),
        )

    def require(**kw):
        return _require_previous_stage("t07auto2", marker, owner="owner", **kw)

    assert require()["observed_account_balances"] == holdings
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t07auto3", marker, owner="owner")
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t07auto3", marker, owner="owner", retry=(path, path))
    with pytest.raises(CampaignBlocked):
        require(retry=(path, path))
    with pytest.raises(CampaignBlocked):
        _require_previous_stage("t07auto2", marker, owner="foreign")
    for change in (
        dict(stage="t07btc3"),
        dict(campaign_id="stale"),
        dict(active=True),
        dict(qualified=False),
    ):
        marker.write_text(json.dumps(authority | change))
        with pytest.raises(CampaignBlocked):
            require()
    marker.write_text(json.dumps(authority))
    for change in (
        dict(executions=[{}]),
        dict(grids=[grid | dict(fills=[{}])]),
        dict(grids=[grid | dict(orders=[order | dict(state="ACTIVE")])]),
        dict(canonical_account_balances={"USDT": "100"}, observed_account_balances={"USDT": "100"}),
        dict(unexplained_native_differences={"BTC": "0.00000001"}),
    ):
        original = (path / "financial-terminal.json").read_text()
        update("financial-terminal", **change)
        with pytest.raises(CampaignBlocked):
            require()
        (path / "financial-terminal.json").write_text(original)
    with closing(sqlite3.connect(path / "campaign.sqlite3")) as db, db:
        db.execute("INSERT INTO testnet_campaign_epoch_rotations VALUES (1)")
    with pytest.raises(CampaignBlocked):
        require()


def test_recorded_two_cycle_predecessor(tmp_path, manifest):
    """Run on recorded evidence when explicitly provided. Never modify that directory."""
    location = os.environ.get("GRIDLAB_T07AUTO2_EVIDENCE")
    if not location:
        pytest.skip("requires local immutable t07auto2 evidence")
    directory = Path(location).resolve()
    opening = json.loads((directory / "opening.json").read_text(encoding="utf-8"))
    marker = tmp_path / "authority.json"
    prior = dict(
        active=False,
        qualified=True,
        readiness_passed=True,
        duration_seconds=1800,
        stage="t07auto2",
        campaign_id=opening["campaign_id"],
        evidence_directory=str(directory),
    )
    marker.write_text(json.dumps(prior), encoding="utf-8")

    def require():
        return _require_previous_stage("t07auto3", marker, owner=opening["account_owner"])

    report = json.loads((directory / "readiness.json").read_text(encoding="utf-8"))
    if "campaign_id" in report:
        ledger = require()
    else:
        # The archived two-cycle monitor predates identity binding. Keep the
        # economics independently replayable while rejecting current admission.
        with pytest.raises(CampaignBlocked, match="lacks terminal evidence"):
            require()
        ledger = policy.flat_predecessor(
            directory, opening["campaign_id"], opening["account_owner"], stage="t07auto2"
        )
    assert ledger["manifest"]["grids"] == [manifest.grids[0].to_payload()]
    assert ledger["account_scope_id"] == scope_id(manifest)
    (grid,) = ledger["grids"]
    assert len(grid["completed_cycles"]) == 2 and len(grid["fills"]) == 4
    assert Decimal(grid["balances"]["USDT"]) == Decimal("45.020016")
    assert Decimal(ledger["observed_account_balances"]["USDT"]) - manifest.grids[
        0
    ].allocated_quote.decimal == Decimal(ledger["expected_unallocated_balances"]["USDT"]) + Decimal(
        "0.020016"
    )
    assert all(
        Decimal(c["realized_quote_result"]) == Decimal("0.010008") for c in grid["completed_cycles"]
    )
    uri = (directory / "campaign.sqlite3").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for field in (
            "realized_quote_result",
            "acquisition_quote_quantity",
            "proceeds_quote_quantity",
        ):
            altered = deepcopy(grid)
            altered["completed_cycles"][0][field] = "0.00000001"
            with pytest.raises(ValueError, match="cycle differs"):
                policy._replay_closed_cycles(db, ledger, altered)
        altered = deepcopy(grid)
        altered["inventory_lots"][0]["retained"] = "0.00000001"
        with pytest.raises(ValueError, match="cycle differs"):
            policy._replay_closed_cycles(db, ledger, altered)
        altered = deepcopy(grid)
        altered["fees_by_asset"]["ETH"] = "0.00000001"
        with pytest.raises(ValueError, match="fees differ"):
            policy._replay_closed_cycles(db, ledger, altered)
        altered = deepcopy(ledger)
        altered["posting_references"][0]["batch_id"] = "bad"
        with pytest.raises(ValueError, match="posting history"):
            policy._replay_closed_cycles(db, altered, grid)
    for changed in (
        dict(campaign_id="stale"),
        dict(active=True),
        dict(stage="t07auto"),
        dict(qualified=False),
    ):
        marker.write_text(json.dumps(prior | changed), encoding="utf-8")
        with pytest.raises(CampaignBlocked):
            require()
