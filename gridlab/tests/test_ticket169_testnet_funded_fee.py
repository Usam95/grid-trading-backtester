from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.persistence.allocation_journal import _decode_batch, _encode_batch, _encode_projection
from gridlab.runtime.contracts import TestnetAssetBalance
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store, _proposals, _submit
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _n


def _seed_eth_allocation_with_bnb(
    store, manifest, *, campaign_id: str = "campaign-v1", generation_id: str = "generation-v1",
) -> None:
    profile = next(grid for grid in manifest.grids if grid.grid_id == "eth-a")
    binding = store.account_store.load_grid_run(campaign_id, generation_id, profile.grid_id)
    allocation_id = binding.canonical_allocation_id
    with sqlite3.connect(store._path) as connection:
        row = connection.execute(
            "SELECT batch_json FROM testnet_admission_posting_batches "
            "WHERE allocation_id=? AND processing_position=1",
            (allocation_id,),
        ).fetchone()
        assert row is not None
        original = _decode_batch(json.loads(row[0]))
        funding = allocation_funding_batch(
            run_id=binding.run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=original.postings[0].grid_plan_epoch_id,
            source_event_id=original.source_event_id,
            event_time=NOW,
            processing_position=1,
            assets={
                "USDT": _n(profile.allocated_quote.source),
                "BNB": _n("0.020"),
            },
        )
        projection = apply_posting_batch(
            AllocationProjection.initial(binding.run_id, allocation_id), funding
        )
        connection.execute(
            "UPDATE testnet_admission_posting_batches SET batch_id=?, batch_json=?, "
            "projection_fingerprint=? WHERE allocation_id=? AND processing_position=1",
            (
                funding.batch_id,
                json.dumps(_encode_batch(funding), separators=(",", ":"), sort_keys=True),
                projection.fingerprint,
                allocation_id,
            ),
        )
        connection.execute(
            "UPDATE testnet_admission_allocations SET projection_json=?, fingerprint=? "
            "WHERE allocation_id=?",
            (
                json.dumps(_encode_projection(projection), separators=(",", ":"), sort_keys=True),
                projection.fingerprint,
                allocation_id,
            ),
        )


def test_funded_bnb_buy_fee_is_settled_once_and_reconciles_natively(tmp_path: Path) -> None:
    source_manifest = _manifest(shared_cap="30")
    eth_profile = next(grid for grid in source_manifest.grids if grid.grid_id == "eth-a")
    eth_profile = replace(
        eth_profile,
        level_count_including_bounds=2,
        principal_quote=_n("20", "quote_quantity"),
        local_max_open_buy_notional=_n("24", "quote_quantity"),
    )
    manifest = replace(
        source_manifest,
        grids=tuple(eth_profile if grid.grid_id == "eth-a" else grid for grid in source_manifest.grids),
    )
    database = tmp_path / "funded-bnb.sqlite3"
    manifest, admission = _open_store(database, manifest)
    proposals = _proposals(manifest, admission)
    _seed_eth_allocation_with_bnb(admission, manifest)
    funded = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert funded.balance("USDT", Account.AVAILABLE) == Decimal("60.00")
    assert funded.balance("BNB", Account.AVAILABLE) == Decimal("0.020")

    receipt = _submit(admission, proposals, "eth-a")
    assert receipt.admitted is True
    settlement = SQLiteTestnetCampaignSettlementStore(database)
    owner = settlement.order_owner(receipt.command.command_id)
    intent = proposals["eth-a"][1]
    assert intent.base_quantity.decimal >= Decimal("0.010")
    assert intent.price.decimal >= Decimal("1500")
    execution = _execution(
        owner,
        intent,
        trade_id=404,
        quantity=Decimal("0.010"),
        fee_asset="BNB",
        fee="0.001",
    )
    execution = replace(
        execution,
        last_price=_n("1500", "price"),
        last_quote_quantity=_n("15"),
    )

    applied = settlement.settle_execution(execution, recorded_at=NOW)
    after_fill = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    rest_duplicate = replace(
        execution,
        client_order_id=None,
        source_channel="recorded-rest-my-trades",
        source_event_identity="sha256:" + "a" * 64,
        source_payload_sha256="sha256:" + "b" * 64,
    )
    duplicate = settlement.settle_execution(rest_duplicate, recorded_at=NOW)
    assert applied.status == "APPLIED"
    assert duplicate.status == "DUPLICATE"
    assert after_fill.balance("BNB", Account.AVAILABLE) == Decimal("0.019")
    assert len(after_fill.fills) == 1
    assert after_fill.fills[0].fee_asset == "BNB"
    assert after_fill.fills[0].fee_quantity == Decimal("0.001")
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == after_fill

    account_balances: dict[str, Decimal] = {}
    for grid in manifest.grids:
        projection = admission.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        for asset in {item.native_asset for item in projection.balances}:
            account_balances[asset] = account_balances.get(asset, Decimal("0")) + projection.balance(asset)
    account_balances[manifest.quote_asset] += manifest.unallocated_quote.decimal
    account_observation = _account_state(
        owner,
        tuple(
            TestnetAssetBalance(
                asset=asset,
                free=_n(format(amount, "f")),
                locked=_n("0"),
            )
            for asset, amount in account_balances.items()
            if amount
        ),
    )
    checkpoint = settlement.checkpoint(
        cutoff=NOW,
        observation=account_observation,
        source_coverage_complete=True,
    )

    assert dict(checkpoint.canonical_account_balances)["BNB"] == _n("0.019")
    assert dict(checkpoint.observed_account_balances)["BNB"] == _n("0.019")
    assert dict(checkpoint.unallocated_account_balances)["USDT"] == _n("15.00")
    assert checkpoint.unexplained_native_differences == ()
    assert checkpoint.ready_for_admission is True
