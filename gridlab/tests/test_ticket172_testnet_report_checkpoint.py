from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _admitted


def test_latest_buy_follows_ledger_when_fill_ids_sort_backwards(tmp_path):
    path = tmp_path / "campaign.sqlite3"
    _, _, settlement, proposals, receipts = _admitted(path)
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    settlement.bind_venue_order(owner.command_id, "venue-172", bound_at=NOW)
    intent = proposals["eth-a"][1]
    trades = [
        _execution(owner, intent, trade_id=number, quantity=intent.base_quantity.decimal / 2,
                   fee_asset="ETH", fee="0", venue_order_id="venue-172")
        for number in range(1, 21)
    ]
    first, last = next((a, b) for a, b in zip(trades, trades[1:])
                       if a.execution_identity > b.execution_identity)
    for trade in (first, last):
        assert settlement.settle_execution(trade, recorded_at=NOW).status == "APPLIED"
    report = read_testnet_report_checkpoint(
        path, observation=_account_state(owner), cutoff=DomainTime(NOW.value + timedelta(seconds=2)),
        source_revision="private-use", source_coverage_complete=True, fill_reactions={
            first.execution_identity: dict(state="PARTIAL", reason="await_terminal_fill"),
            last.execution_identity: dict(state="BLOCKED", reason="maker_would_cross"),
        },
    ).to_payload()
    grid = next(g for g in report["grids"] if g["grid_id"] == "eth-a")
    lot, = grid["inventory_lots"]
    assert lot["latest_buy_fill_id"] == last.execution_identity
    assert (lot["reaction_state"], lot["reaction_reason"]) == ("BLOCKED", "maker_would_cross")


def test_report_projection_exposes_bounded_grid_state_without_granting_placement(
    tmp_path: Path,
) -> None:
    path = tmp_path / "campaign.sqlite3"
    _, admission, settlement, proposals, receipts = _admitted(path)
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    assert owner is not None
    settlement.bind_venue_order(owner.command_id, "venue-172", bound_at=NOW)
    execution = _execution(
        owner, proposals["eth-a"][1], trade_id=1721,
        quantity=proposals["eth-a"][1].base_quantity.decimal / 10,
        fee_asset="ETH", fee="0.00001", venue_order_id="venue-172",
    )
    settled = settlement.settle_execution(execution, recorded_at=NOW)
    assert settled.status == "APPLIED", settled.reason

    proposal, intent = proposals["eth-a"]
    refused = admission.admit(
        proposal, intent, campaign_id="campaign-v1", account_generation_id="generation-v1",
        idempotency_key="ticket172-repeat", admitted_at=NOW,
    )
    assert not refused.admitted and refused.reason == "exact_intent_already_admitted"
    admission.request_stop(grid_id=None, requested_at=DomainTime(NOW.value + timedelta(seconds=1)))
    checkpoint = read_testnet_report_checkpoint(
        path,
        observation=_account_state(owner),
        cutoff=DomainTime(NOW.value + timedelta(seconds=2)),
        source_revision="ticket172-offline-test",
        source_coverage_complete=True,
    ).to_payload()

    grids = {grid["grid_id"]: grid for grid in checkpoint["grids"]}
    eth = grids["eth-a"]
    assert set(eth["balance_breakdown"]["USDT"]) == {
        "available", "reserved", "inventory", "retained", "owned",
    }
    assert all(isinstance(value, str) for value in eth["balance_breakdown"]["USDT"].values())
    assert eth["fees_by_asset"]["ETH"] == "0.00001"
    assert len(eth["fills"]) == 1
    assert eth["fills"][0]["fill_id"] == execution.execution_identity
    assert eth["fills"][0]["posting_batch_id"] == settled.posting_batch_id
    assert eth["orders"] and any(order["venue_order_id"] == "venue-172" for order in eth["orders"])
    assert eth["completed_cycles"] == []
    assert eth["stop_state"]["status"] == "STOPPED"
    assert eth["stop_state"]["scope"] == "account"

    assert any(
        item["allocation_id"] == eth["allocation_id"] and not item["admitted"]
        and item["reason"] == "exact_intent_already_admitted"
        for item in checkpoint["admission_decisions"]
    )
    assert checkpoint["admission_decision_history"]["keyed_by"] == "allocation_id"
    assert checkpoint["placement_eligibility"]["status"] == "NOT_EVALUATED"
    assert eth["placement_eligibility"]["status"] == "NOT_EVALUATED"
    assert checkpoint["report_readiness"]["status"] in {"CONSISTENT", "INCOMPLETE"}
    assert checkpoint["valuation"]["complete"] is False
