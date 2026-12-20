from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.accounting.allocation import Account
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_campaign_cancellation import SQLiteTestnetCampaignCancellation
from gridlab.runtime.testnet_campaign_dispatch import DispatchState, SQLiteTestnetDispatchJournal
from gridlab.runtime.testnet_reconciliation import BOUND_ORDER_QUERY_CHANNEL
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from test_ticket164_testnet_transport import order_row
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store, _proposals, _submit
from test_ticket169_testnet_campaign_settlement import _admitted, _execution


def test_readiness_reads_all_stops_once_and_never_reuses_an_old_snapshot(tmp_path, monkeypatch):
    _, store = _open_store(tmp_path / "campaign.sqlite3", _manifest(shared_cap="40"))
    grids = ("eth-a", "btc-b")
    connections = []
    connect = store._connect

    def counted():
        connections.append(1)
        return connect()

    monkeypatch.setattr(store, "_connect", counted)
    assert store.stopped_grids(grids) == frozenset()
    assert len(connections) == 1
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    assert store.stopped_grids(grids) == {"eth-a"}
    store.request_stop(grid_id=None, requested_at=NOW)
    assert store.stopped_grids(grids) == set(grids)


def test_grid_and_account_stop_are_idempotent_and_keep_other_grid_reserved(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite3"
    manifest, store = _open_store(path, _manifest(shared_cap="40"))
    proposals = _proposals(manifest, store)
    eth_before = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")

    grid_stop = store.request_stop(grid_id="eth-a", requested_at=NOW)
    later = DomainTime(NOW.value + timedelta(seconds=1))
    assert store.request_stop(grid_id="eth-a", requested_at=later) == grid_stop
    with pytest.raises(ValueError, match="grid STOP"):
        _submit(store, proposals, "eth-a")
    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == eth_before
    assert _submit(store, proposals, "btc-b").admitted
    btc = store.allocation_projection("campaign-v1", "generation-v1", "btc-b")

    account_stop = store.request_stop(grid_id=None, requested_at=later)
    reopened = SQLiteTestnetAdmissionStore(path)
    assert reopened.request_stop(grid_id=None, requested_at=later) == account_stop
    assert reopened.stop_for_grid("eth-a") == account_stop
    assert reopened.stop_for_grid("btc-b") == account_stop
    with pytest.raises(ValueError, match="account STOP"):
        _submit(reopened, proposals, "btc-b", key="extra")
    assert reopened.allocation_projection("campaign-v1", "generation-v1", "btc-b") == btc
    assert len(reopened.pending_commands()) == 1


def test_terminal_cancel_waits_for_last_trade_and_releases_only_the_stopped_grid(tmp_path: Path) -> None:
    _, store, settlement, proposals, receipts = _admitted(tmp_path / "campaign.sqlite3")
    eth_command = receipts["eth-a"].command.command_id
    btc_command = receipts["btc-b"].command.command_id
    eth_owner = settlement.bind_venue_order(eth_command, "123", bound_at=NOW)
    settlement.bind_venue_order(btc_command, "123", bound_at=NOW)
    started_eth = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    started_btc = store.allocation_projection("campaign-v1", "generation-v1", "btc-b")
    late = _execution(
        eth_owner, proposals["eth-a"][1], trade_id=7, quantity=Decimal("0.001"),
        fee_asset="ETH", fee="0.000001", venue_order_id="123",
    )
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    at_ms = int(NOW.value.timestamp() * 1000)
    eth_cancel = decode_testnet_order_response(
        order_row(
            symbol="ETHUSDT", orderId=123, clientOrderId=eth_owner.client_order_id,
            status="CANCELED", updateTime=at_ms,
            origQty=str(proposals["eth-a"][1].base_quantity.decimal),
            executedQty="0.001", cummulativeQuoteQty=str(late.last_quote_quantity.decimal),
        ),
        account_scope_id=eth_owner.account_scope_id, generation_id=eth_owner.generation_id,
        received_at=NOW,
    )
    first = settlement.reconcile_terminal_order(
        eth_command, eth_cancel, trade_history_complete=True, recorded_at=NOW,
    )
    assert first.status == "AWAITING_TRADE_DETAILS"
    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == started_eth
    assert settlement.settle_execution(late, recorded_at=NOW).status == "APPLIED"
    incomplete = settlement.reconcile_terminal_order(
        eth_command, eth_cancel, trade_history_complete=False, recorded_at=NOW,
    )
    assert incomplete.status == "AWAITING_TRADE_DETAILS"
    assert settlement.reconcile_terminal_order(
        eth_command, eth_cancel, trade_history_complete=True, recorded_at=NOW,
    ).status == "RECONCILED"
    assert settlement.reconcile_terminal_order(
        eth_command, eth_cancel, trade_history_complete=True, recorded_at=NOW,
    ).status == "ALREADY_RECONCILED"
    eth = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert eth.balance("USDT", Account.RESERVED) == 0
    assert eth.balance("ETH") == Decimal("0.000999")
    assert eth.balance("USDT") == Decimal("60") - late.last_quote_quantity.decimal
    assert store.allocation_projection("campaign-v1", "generation-v1", "btc-b") == started_btc

    store.request_stop(grid_id=None, requested_at=NOW)
    btc_owner = settlement.order_owner(btc_command)
    btc_cancel = decode_testnet_order_response(
        order_row(
            symbol="BTCUSDT", orderId=123, clientOrderId=btc_owner.client_order_id,
            status="CANCELED", updateTime=at_ms, origQty=str(proposals["btc-b"][1].base_quantity.decimal),
        ),
        account_scope_id=btc_owner.account_scope_id, generation_id=btc_owner.generation_id,
        received_at=NOW,
    )
    assert settlement.reconcile_terminal_order(
        btc_command, btc_cancel, trade_history_complete=True, recorded_at=NOW,
    ).status == "RECONCILED"
    assert store.allocation_projection("campaign-v1", "generation-v1", "btc-b").balance(
        "USDT", Account.RESERVED
    ) == 0
    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == eth


def test_stopped_unsent_order_closes_locally_and_other_grid_remains_pending(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite3"
    _, store, settlement, _, receipts = _admitted(path)
    held_btc = store.allocation_projection("campaign-v1", "generation-v1", "btc-b")
    cancellations = SQLiteTestnetCampaignCancellation(path, store, settlement)
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    assert cancellations.dispatch_stopped_orders((), at=NOW) == ()
    assert [command.command_id for command in store.pending_commands()] == [receipts["btc-b"].command.command_id]
    eth = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert eth.balance("USDT", Account.AVAILABLE) == 60
    assert eth.balance("USDT", Account.RESERVED) == 0
    assert cancellations.dispatch_stopped_orders((), at=NOW) == ()
    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == eth
    assert store.allocation_projection("campaign-v1", "generation-v1", "btc-b") == held_btc


def test_bound_terminal_lookup_cannot_replace_the_client_id_without_durable_cancel(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite3"
    _, store, settlement, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command.command_id
    owner = settlement.bind_venue_order(command, "123", bound_at=NOW)
    SQLiteTestnetCampaignCancellation(path, store, settlement)
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    unrelated = decode_testnet_order_response(
        order_row(symbol="ETHUSDT", orderId=123, clientOrderId="unowned-cancel", status="CANCELED",
                  updateTime=int(NOW.value.timestamp() * 1000), origQty=str(proposals["eth-a"][1].base_quantity.decimal)),
        account_scope_id=owner.account_scope_id, generation_id=owner.generation_id,
        received_at=NOW, source_channel=BOUND_ORDER_QUERY_CHANNEL,
    )

    with pytest.raises(ValueError, match="without a bound STOP cancellation"):
        settlement.reconcile_terminal_order(command, unrelated, trade_history_complete=True, recorded_at=NOW)
    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a").balance("USDT", Account.RESERVED) > 0


@pytest.mark.parametrize("dispatch_state", [DispatchState.IN_FLIGHT, DispatchState.AMBIGUOUS])
def test_stop_preserves_reservation_without_a_venue_id_when_send_is_unresolved(
    tmp_path: Path, dispatch_state: DispatchState,
) -> None:
    path = tmp_path / "campaign.sqlite3"
    _, store, settlement, _, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    journal = SQLiteTestnetDispatchJournal(path)
    journal.claim(
        command_id=command.command_id, campaign_id=owner.campaign_id,
        account_generation_id=owner.generation_id, grid_id=owner.grid_id, symbol=owner.symbol,
        claimed_at=NOW, transactional_gate=lambda _connection: None,
    )
    if dispatch_state is DispatchState.AMBIGUOUS:
        journal.complete(
            command_id=command.command_id, state=dispatch_state, completed_at=NOW,
            venue_order_id=None, reason="recorded_lost_ack",
        )
    held_eth = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert held_eth.balance("USDT", Account.RESERVED) > 0

    cancellations = SQLiteTestnetCampaignCancellation(path, store, settlement)
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    assert cancellations.dispatch_stopped_orders((), at=NOW) == ()

    assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == held_eth
    assert command.command_id not in {pending.command_id for pending in store.pending_commands()}
    assert journal.fact(command.command_id).state is dispatch_state
