"""Exercise both event orders against durable Testnet accounting without network access."""

from decimal import Decimal

from gridlab.accounting.allocation import Account
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
from test_ticket164_testnet_transport import order_row
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_settlement import _admitted, _execution


def _race(path, *, cancel_first):
    _, store, journal, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command.command_id
    owner = journal.bind_venue_order(command, "123", bound_at=NOW)
    initial = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    btc = store.allocation_projection("campaign-v1", "generation-v1", "btc-b")
    buy = proposals["eth-a"][1]
    fill = _execution(
        owner,
        buy,
        trade_id=7,
        quantity=Decimal("0.001"),
        fee_asset="ETH",
        fee="0.000001",
        venue_order_id="123",
    )
    store.request_stop(grid_id="eth-a", requested_at=NOW)
    cancelled = decode_testnet_order_response(
        order_row(
            symbol="ETHUSDT",
            orderId=123,
            clientOrderId=owner.client_order_id,
            status="CANCELED",
            updateTime=int(NOW.value.timestamp() * 1000),
            origQty=str(buy.base_quantity.decimal),
            executedQty="0.001",
            cummulativeQuoteQty=str(fill.last_quote_quantity.decimal),
        ),
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        received_at=NOW,
    )

    def reconcile():
        return (
            SQLiteTestnetCampaignSettlementStore(path)
            .reconcile_terminal_order(
                command, cancelled, trade_history_complete=True, recorded_at=NOW
            )
            .status
        )

    if cancel_first:
        assert reconcile() == "AWAITING_TRADE_DETAILS"
        assert store.allocation_projection("campaign-v1", "generation-v1", "eth-a") == initial
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    assert reopened.settle_execution(fill, recorded_at=NOW).status == "APPLIED"
    assert reconcile() == "RECONCILED"
    recovered = SQLiteTestnetCampaignSettlementStore(path)
    assert recovered.settle_execution(fill, recorded_at=NOW).status == "DUPLICATE"
    assert reconcile() == "ALREADY_RECONCILED"
    store = SQLiteTestnetAdmissionStore(path)
    assert store.allocation_projection("campaign-v1", "generation-v1", "btc-b") == btc
    state = store.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert state.balance("USDT", Account.RESERVED) == 0
    assert state.balance("USDT") == Decimal("60") - fill.last_quote_quantity.decimal
    assert state.balance("ETH") == Decimal("0.000999")
    assert len(state.lots) == len(state.pair_obligations) == len(state.fills) == 1
    assert state.last_invariants.passed
    return state


def test_fill_and_cancel_arrival_order_converges_across_reopen(tmp_path):
    late = _race(tmp_path / "late.sqlite3", cancel_first=True)
    early = _race(tmp_path / "early.sqlite3", cancel_first=False)
    assert late == early
    assert late.fingerprint == early.fingerprint
