from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from gridlab.accounting.allocation import Account, ManagedOrderState
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import TestnetAccountState, TestnetAssetBalance, TestnetExecution
from gridlab.runtime.testnet_account_store import testnet_account_scope_id as account_scope_id_for_manifest
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store, _proposals, _submit


def _n(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _execution(owner, intent, *, trade_id: int, quantity: Decimal, fee_asset: str, fee: str,
               client_order_id: str | None = None, venue_order_id: str = "venue-9001") -> TestnetExecution:
    quote = quantity * intent.price.decimal
    return TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        symbol=owner.symbol,
        client_order_id=owner.client_order_id if client_order_id is None else client_order_id,
        venue_order_id=venue_order_id,
        trade_id=trade_id,
        side=intent.side,
        last_base_quantity=_n(format(quantity, "f")),
        last_quote_quantity=_n(format(quote, "f")),
        last_price=intent.price,
        commission_quantity=_n(fee),
        commission_asset=fee_asset,
        exchange_transaction_time=NOW,
        received_time=NOW,
        source_channel="recorded-testnet-user-stream",
        source_event_identity=f"sha256:{trade_id:064d}",
        source_payload_sha256=f"sha256:{trade_id + 100:064d}",
    )


def _account_state(owner, balances=()) -> TestnetAccountState:
    return TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        observation_kind="account_snapshot",
        balances=tuple(balances),
        exchange_update_time=NOW,
        received_time=NOW,
        source_channel="recorded-testnet-rest-account-snapshot",
        source_event_identity="sha256:" + "e" * 64,
        source_payload_sha256="sha256:" + "f" * 64,
    )


def _admitted(path: Path, *, shared_cap: str = "30"):
    manifest, admission = _open_store(path, _manifest(shared_cap=shared_cap))
    proposals = _proposals(manifest, admission)
    receipts = {grid_id: _submit(admission, proposals, grid_id) for grid_id in ("eth-a", "btc-b")}
    assert all(receipt.admitted for receipt in receipts.values())
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    return manifest, admission, settlement, proposals, receipts


def test_shared_reconciliation_hold_requires_a_new_complete_rest_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "holds.sqlite3"
    manifest, _ = _open_store(path)
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    settlement.require_account_reconciliation("private_balance_delta", recorded_at=NOW)
    old = _account_state(
        SimpleNamespace(
            account_scope_id=account_scope_id_for_manifest(manifest), generation_id="generation-v1",
        ),
        (TestnetAssetBalance(asset="USDT", free=_n("150"), locked=_n("0")),),
    )
    after = DomainTime(NOW.value + timedelta(seconds=1))
    stale = settlement.checkpoint(
        observation=replace(old, received_time=after), cutoff=after,
        source_coverage_complete=False, open_orders=(),
    )
    assert stale.reconciliation_hold_reasons == ("private_balance_delta",)
    assert settlement.requires_reconciliation()
    complete = settlement.checkpoint(
        observation=replace(old, received_time=after, exchange_update_time=after), cutoff=after,
        source_coverage_complete=True, open_orders=(),
    )
    assert complete.ready_for_admission and complete.reconciliation_hold_reasons == ()
    assert not SQLiteTestnetCampaignSettlementStore(path).requires_reconciliation()


def test_early_partial_fill_binds_native_order_and_rest_duplicate_has_one_effect(
    tmp_path: Path,
) -> None:
    manifest, admission = _open_store(tmp_path / "campaign.sqlite3", _manifest(shared_cap="30"))
    proposals = _proposals(manifest, admission)
    receipt = _submit(admission, proposals, "eth-a")
    settlement = SQLiteTestnetCampaignSettlementStore(tmp_path / "campaign.sqlite3")
    owner_before = settlement.order_owner(receipt.command.command_id)
    assert owner_before is not None and owner_before.venue_order_id is None
    execution = _execution(
        owner_before, proposals["eth-a"][1], trade_id=1,
        quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001",
    )
    reserved_before = admission.allocation_projection(
        "campaign-v1", "generation-v1", "eth-a"
    ).balance("USDT", Account.RESERVED)

    applied = settlement.settle_execution(execution, recorded_at=NOW)
    projection = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert applied.status == "APPLIED"
    assert settlement.order_owner(receipt.command.command_id).venue_order_id == "venue-9001"
    assert projection.managed_orders[0].state is ManagedOrderState.PARTIALLY_FILLED
    assert projection.balance("ETH", Account.INVENTORY) == Decimal("0.00099")
    assert projection.balance("USDT", Account.RESERVED) == (
        reserved_before - execution.last_quote_quantity.decimal
    )

    rest_duplicate = replace(
        execution,
        client_order_id=None,
        source_channel="recorded-rest-my-trades",
        source_event_identity="sha256:" + "a" * 64,
        source_payload_sha256="sha256:" + "b" * 64,
    )
    duplicated = settlement.settle_execution(rest_duplicate, recorded_at=NOW)
    assert duplicated.status == "DUPLICATE"
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == projection
    assert settlement.bind_venue_order(receipt.command.command_id, "venue-9001").venue_order_id == "venue-9001"

    remaining = proposals["eth-a"][1].base_quantity.decimal - Decimal("0.001")
    terminal_execution = _execution(
        settlement.order_owner(receipt.command.command_id), proposals["eth-a"][1], trade_id=2,
        quantity=remaining, fee_asset="USDT", fee="0.01", venue_order_id="venue-9001",
    )
    terminal = settlement.settle_execution(terminal_execution, recorded_at=NOW)
    final = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert terminal.status == "APPLIED"
    assert final.managed_orders[0].state is ManagedOrderState.FILLED
    assert final.balance("USDT", Account.RESERVED) == 0


def test_foreign_symbol_and_generation_remain_unresolved_without_postings(tmp_path: Path) -> None:
    _, admission, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    before = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    foreign_symbol = replace(
        _execution(owner, proposals["eth-a"][1], trade_id=5, quantity=Decimal("0.001"),
                   fee_asset="USDT", fee="0"),
        symbol="DOGEUSDT",
    )
    wrong_generation = replace(
        _execution(owner, proposals["eth-a"][1], trade_id=6, quantity=Decimal("0.001"),
                   fee_asset="USDT", fee="0"),
        generation_id="other-generation",
    )

    assert settlement.settle_execution(foreign_symbol, recorded_at=NOW).status == "UNRESOLVED"
    assert settlement.settle_execution(wrong_generation, recorded_at=NOW).status == "UNRESOLVED"
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == before
    checkpoint = settlement.checkpoint(cutoff=NOW, observation=_account_state(owner))
    assert foreign_symbol.execution_identity in checkpoint.pending_execution_ids
    assert wrong_generation.execution_identity in checkpoint.pending_execution_ids
    assert dict(checkpoint.unsettled_native_deltas) == {
        "DOGE": _n("0.001"),
        "USDT": _n("-1.95000"),
    }


def test_native_trade_without_client_id_settles_after_late_ack_binding(tmp_path: Path) -> None:
    manifest, admission = _open_store(tmp_path / "campaign.sqlite3", _manifest(shared_cap="30"))
    proposals = _proposals(manifest, admission)
    receipt = _submit(admission, proposals, "eth-a")
    settlement = SQLiteTestnetCampaignSettlementStore(tmp_path / "campaign.sqlite3")
    owner = settlement.order_owner(receipt.command.command_id)
    execution = replace(
        _execution(owner, proposals["eth-a"][1], trade_id=7, quantity=Decimal("0.001"),
                   fee_asset="USDT", fee="0", venue_order_id="late-ack-order"),
        client_order_id=None,
    )

    pending = settlement.settle_execution(execution, recorded_at=NOW)
    assert pending.status == "UNRESOLVED"
    bound = settlement.bind_venue_order(receipt.command.command_id, "late-ack-order")
    projection = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")

    assert bound.venue_order_id == "late-ack-order"
    assert projection.managed_orders[0].cumulative_base_quantity == Decimal("0.001")
    assert settlement.pending_execution_ids() == ()


def test_unallocated_third_asset_fee_stays_unsettled_and_blocks_checkpoint(tmp_path: Path) -> None:
    _, admission, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    execution = _execution(
        owner, proposals["eth-a"][1], trade_id=8, quantity=Decimal("0.001"),
        fee_asset="BNB", fee="0.00001",
    )

    result = settlement.settle_execution(execution, recorded_at=NOW)
    checkpoint = settlement.checkpoint(cutoff=NOW, observation=_account_state(owner))

    assert result.status == "UNRESOLVED"
    assert checkpoint.ready_for_admission is False
    assert dict(checkpoint.unsettled_native_deltas)["BNB"] == _n("-0.00001")
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a").fills == ()
    with sqlite3.connect(tmp_path / "campaign.sqlite3") as connection:
        assert SQLiteTestnetCampaignSettlementStore.has_unresolved_evidence(connection) is True


def test_conflicting_native_economics_quarantine_owner_without_second_posting(tmp_path: Path) -> None:
    _, admission, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    intent = proposals["eth-a"][1]
    first = _execution(owner, intent, trade_id=9, quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001")
    assert settlement.settle_execution(first, recorded_at=NOW).status == "APPLIED"
    after_first = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    conflict = replace(
        first,
        last_quote_quantity=_n("999"),
        source_channel="recorded-rest-my-trades",
        source_event_identity="sha256:" + "c" * 64,
        source_payload_sha256="sha256:" + "d" * 64,
    )

    quarantined = settlement.settle_execution(conflict, recorded_at=NOW)
    assert quarantined.status == "QUARANTINED"
    assert settlement.quarantined_command_ids() == (owner.command_id,)
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == after_first
    checkpoint = settlement.checkpoint(cutoff=NOW, observation=_account_state(owner))
    assert checkpoint.quarantined_command_ids == (owner.command_id,)


@pytest.mark.parametrize("conflict_kind", ("wrong_client", "wrong_native_id", "wrong_limit"))
def test_native_client_order_disagreement_and_limit_violation_never_post(
    tmp_path: Path, conflict_kind: str,
) -> None:
    _, admission, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    intent = proposals["eth-a"][1]
    first = _execution(owner, intent, trade_id=30, quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001")
    assert settlement.settle_execution(first, recorded_at=NOW).status == "APPLIED"
    before = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    bad = _execution(
        owner, intent, trade_id=31, quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001",
    )
    if conflict_kind == "wrong_client":
        bad = replace(bad, client_order_id="another-client-id", venue_order_id="venue-9001")
    elif conflict_kind == "wrong_native_id":
        bad = replace(bad, venue_order_id="different-native-id")
    else:
        bad = replace(
            bad,
            last_price=_n(format(intent.price.decimal + Decimal("1"), "f"), kind="price"),
            venue_order_id="venue-9001",
        )

    result = settlement.settle_execution(bad, recorded_at=NOW)
    assert result.status == "QUARANTINED"
    assert admission.allocation_projection("campaign-v1", "generation-v1", "eth-a") == before
    assert settlement.quarantined_command_ids() == (owner.command_id,)
    checkpoint = settlement.checkpoint(cutoff=NOW, observation=_account_state(owner))
    assert checkpoint.ready_for_admission is False


def test_two_grid_native_fills_checkpoint_as_one_account_snapshot(tmp_path: Path) -> None:
    manifest, admission, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    executions = (
        _execution(settlement.order_owner(receipts["eth-a"].command.command_id), proposals["eth-a"][1],
                   trade_id=21, quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001"),
        _execution(settlement.order_owner(receipts["btc-b"].command.command_id), proposals["btc-b"][1],
                   trade_id=22, quantity=Decimal("0.0001"), fee_asset="USDT", fee="0.02",
                   venue_order_id="venue-9002"),
    )
    assert all(settlement.settle_execution(item, recorded_at=NOW).status == "APPLIED" for item in executions)
    projections = {
        grid_id: admission.allocation_projection("campaign-v1", "generation-v1", grid_id)
        for grid_id in ("eth-a", "btc-b")
    }
    expected: dict[str, Decimal] = {}
    for projection in projections.values():
        for balance in projection.balances:
            if balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED}:
                expected[balance.native_asset] = expected.get(balance.native_asset, Decimal("0")) + balance.quantity
    expected[manifest.quote_asset] += manifest.unallocated_quote.decimal

    account_owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    account_observation = _account_state(
        account_owner,
        tuple(
            TestnetAssetBalance(
                asset=asset,
                free=_n(format(amount, "f")),
                locked=_n("0"),
            )
            for asset, amount in expected.items() if amount
        ),
    )
    checkpoint = settlement.checkpoint(
        cutoff=NOW, observation=account_observation, source_coverage_complete=True
    )
    assert tuple(grid_id for grid_id, _ in checkpoint.grid_balances) == ("btc-b", "eth-a")
    assert dict(checkpoint.unallocated_account_balances) == {
        "USDT": _n(manifest.unallocated_quote.source),
    }
    assert dict(checkpoint.canonical_account_balances) == {
        asset: _n(format(amount, "f")) for asset, amount in expected.items() if amount
    }
    assert checkpoint.unexplained_native_differences == ()
    assert checkpoint.ready_for_admission is True


def test_checkpoint_refuses_cutoff_before_current_ledger_effects(tmp_path: Path) -> None:
    _, admission = _open_store(tmp_path / "campaign.sqlite3", _manifest(shared_cap="30"))
    proposals = _proposals(_manifest(shared_cap="30"), admission)
    receipt = _submit(admission, proposals, "eth-a")
    settlement = SQLiteTestnetCampaignSettlementStore(tmp_path / "campaign.sqlite3")
    owner = settlement.order_owner(receipt.command.command_id)
    earlier = DomainTime(NOW.value - timedelta(minutes=1))
    observation = replace(
        _account_state(owner), exchange_update_time=earlier, received_time=earlier,
    )

    with pytest.raises(ValueError, match="predates a committed ledger effect"):
        settlement.checkpoint(cutoff=earlier, observation=observation)
