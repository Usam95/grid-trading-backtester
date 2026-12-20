"""Independent per-event conservation and multi-grid admission checks."""

from __future__ import annotations

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import sqlite3
from threading import Barrier

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    _sum_active_buy_reservations,
)
from test_ticket168_testnet_shared_admission import (
    NOW,
    _manifest,
    _open_store,
    _profile,
    _proposals,
    _quote,
    _submit,
)
from test_ticket167_testnet_symbol_decisions import _policy, _rules, _safety, _window
from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
from test_ticket169_testnet_campaign_settlement import _execution


ASSET_BUCKETS = (Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED)


def _owned_total(projection, asset: str) -> Decimal:
    return sum((projection.balance(asset, account) for account in ASSET_BUCKETS), Decimal(0))


def _five_grid_proposals(manifest, admission):
    proposals = {}
    for profile in manifest.grids:
        binding = admission.account_store.load_grid_run(
            "campaign-v1", "generation-v1", profile.grid_id,
        )
        rules = _rules(profile.symbol, NOW)
        rules = replace(rules, evidence=replace(
            rules.evidence,
            # Synthetic five-grid symbols share one compatible price grid.
            tick_size=type(rules.evidence.tick_size).parse("0.01", kind="price_increment"),
        ))
        proposal = build_testnet_grid_proposal(
            profile=profile,
            policy=_policy(),
            candles=_window(profile.symbol, f"stream-{profile.symbol}", NOW, 100),
            venue_rules=rules,
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=type(rules.evidence.minimum_quantity).parse("0", kind="base_quantity"),
                evidence_id=f"bootstrap-{profile.grid_id}",
            ),
            allocation=admission.allocation_projection(
                "campaign-v1", "generation-v1", profile.grid_id,
            ),
            safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
            run_id=binding.run_id,
            allocation_id=binding.canonical_allocation_id,
            decision_time=NOW,
        )
        proposals[profile.grid_id] = (
            proposal,
            next(intent for intent in proposal.decision.intents if intent.side == "BUY"),
        )
    return proposals


def test_five_grid_cap_and_grid_local_limit_hold_after_reopen(tmp_path):
    path = tmp_path / "five-grid.sqlite3"
    template = _manifest(shared_cap="20")
    symbols = ("ETHUSDT", "BTCUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
    grids = tuple(
        _profile(
            grid_id=f"eth-{index}",
            symbol=symbol,
            allocation_id=f"allocation-eth-{index}",
            allocated="57",
            principal="10",
            fee_reserve="1",
            local_cap="15",
        )
        for index, symbol in enumerate(symbols)
    )
    manifest = replace(
        template,
        total_quote=_quote("300"),
        unallocated_quote=_quote("15"),
        grids=grids,
    )
    _, admission = _open_store(path, manifest)
    proposals = _five_grid_proposals(manifest, admission)
    initial = {
        grid.grid_id: admission.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        for grid in grids
    }

    barrier = Barrier(len(grids))

    def contend(grid_id):
        barrier.wait()
        return _submit(admission, proposals, grid_id)

    with ThreadPoolExecutor(max_workers=len(grids)) as pool:
        receipts = tuple(pool.map(contend, (grid.grid_id for grid in grids)))
    assert sum(receipt.admitted for receipt in receipts) == 2
    reopened = SQLiteTestnetAdmissionStore(path)
    allocations = tuple(
        reopened.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        for grid in grids
    )
    assert _sum_active_buy_reservations(allocations) <= manifest.max_open_buy_notional.decimal
    assert len(reopened.pending_commands()) == 2

    winners = [grid for grid, receipt in zip(grids, receipts) if receipt.admitted]
    losers = [grid for grid, receipt in zip(grids, receipts) if not receipt.admitted]
    for grid in winners:
        projection = reopened.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        assert projection.balance("USDT", Account.RESERVED) == proposals[grid.grid_id][1].price.decimal * (
            proposals[grid.grid_id][1].base_quantity.decimal
        )
        assert projection.balance("USDT", Account.RESERVED) <= (
            grid.local_max_open_buy_notional.decimal
        )
    for grid in losers:
        assert reopened.allocation_projection("campaign-v1", "generation-v1", grid.grid_id) == initial[grid.grid_id]


def test_stop_does_not_discard_late_partial_and_each_asset_conserves(tmp_path):
    path = tmp_path / "stop-late-partial.sqlite3"
    manifest, admission = _open_store(path, _manifest(shared_cap="30"))
    proposals = _proposals(manifest, admission)
    receipt = _submit(admission, proposals, "eth-a")
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    owner = settlement.order_owner(receipt.command.command_id)
    intent = proposals["eth-a"][1]
    before = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    quote_start = _owned_total(before, manifest.quote_asset)
    base_start = _owned_total(before, "ETH")
    reserved_start = before.balance(manifest.quote_asset, Account.RESERVED)

    stop = admission.request_stop(grid_id="eth-a", requested_at=NOW)
    assert stop.grid_id == "eth-a"
    step = proposals["eth-a"][0].epoch.venue_rules.step_size.decimal
    # Leave exactly one venue quantity step in flight. Its notional is below
    # minimum, so STOP must preserve ownership and its residual reservation
    # until authoritative terminal reconciliation.
    fill_qty = intent.base_quantity.decimal - step
    fee = Decimal("0.00001")
    execution = _execution(
        owner,
        intent,
        trade_id=99001,
        quantity=fill_qty,
        fee_asset="ETH",
        fee=format(fee, "f"),
    )
    applied = settlement.settle_execution(execution, recorded_at=NOW)
    assert applied.status == "APPLIED"

    reopened_admission = SQLiteTestnetAdmissionStore(path)
    reopened_settlement = SQLiteTestnetCampaignSettlementStore(path)
    after = reopened_admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert reopened_settlement.settle_execution(execution, recorded_at=NOW).status == "DUPLICATE"
    assert reopened_admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == after
    assert _owned_total(after, "ETH") - base_start == fill_qty - fee
    assert _owned_total(after, manifest.quote_asset) - quote_start == -execution.last_quote_quantity.decimal
    assert after.balance(manifest.quote_asset, Account.RESERVED) == (
        reserved_start - execution.last_quote_quantity.decimal
    )
    assert after.balance("ETH", Account.INVENTORY) == fill_qty - fee
    residual_reservation = after.balance(manifest.quote_asset, Account.RESERVED)
    assert residual_reservation == step * intent.price.decimal
    assert residual_reservation < proposals["eth-a"][0].epoch.venue_rules.minimum_notional.decimal


@pytest.mark.parametrize("column", ["projection_json", "fingerprint"])
def test_batch_reuses_only_exact_durable_rows_and_detects_tamper(tmp_path, monkeypatch, column):
    import gridlab.runtime.testnet_campaign_settlement as module

    path = tmp_path / "cache.sqlite3"
    manifest, admission = _open_store(path, _manifest(shared_cap="30"))
    proposals = _proposals(manifest, admission)
    admitted = _submit(admission, proposals, "eth-a")
    store = SQLiteTestnetCampaignSettlementStore(path)
    owner = store.order_owner(admitted.command.command_id)
    intent = proposals["eth-a"][1]
    original = module._decode_projection
    decoded = []

    def decode(payload):
        decoded.append(payload)
        return original(payload)

    monkeypatch.setattr(module, "_decode_projection", decode)
    def trade(number):
        return _execution(owner, intent, trade_id=number, quantity=Decimal("0.001"), fee_asset="ETH", fee="0")

    payload = module._encode_execution(trade(501))
    with pytest.raises(ValueError, match="unexpected"):
        module._decode_execution({**payload, "unexpected_field": True})
    payload.pop("managed_order_id")
    assert module._decode_execution(payload).managed_order_id is None

    with store.execution_batch() as settle:
        assert settle(trade(501), recorded_at=NOW).status == "APPLIED"
        assert settle(trade(502), recorded_at=NOW).status == "APPLIED"
        assert len(decoded) == 1
        with sqlite3.connect(path) as writer:
            writer.execute(
                f"UPDATE testnet_admission_allocations SET {column}=? WHERE allocation_id=?",
                ("broken", owner.allocation_id),
            )
        with pytest.raises((ValueError, RuntimeError)):
            settle(trade(503), recorded_at=NOW)
    assert store.proven_execution(trade(503).execution_identity) is None


def test_second_rung_hits_local_limit_without_blocking_other_grid(tmp_path):
    template = _manifest(shared_cap="40")
    eth, btc = template.grids
    eth = replace(eth, level_count_including_bounds=5, local_max_open_buy_notional=eth.principal_quote)
    manifest, store = _open_store(tmp_path / "local.sqlite3", replace(template, grids=(eth, btc)))
    proposals = _proposals(manifest, store)
    proposal, first = proposals[eth.grid_id]
    second = next(item for item in proposal.decision.intents if item.side == "BUY" and item != first)
    assert _submit(store, proposals, eth.grid_id).admitted
    before = store.allocation_projection("campaign-v1", "generation-v1", eth.grid_id)
    proposals[eth.grid_id] = (proposal, second)
    refused = _submit(store, proposals, eth.grid_id, key="second-rung")
    assert not refused.admitted and refused.reason == "local_open_buy_cap_exceeded"
    assert store.allocation_projection("campaign-v1", "generation-v1", eth.grid_id) == before
    assert _submit(store, proposals, btc.grid_id).admitted
