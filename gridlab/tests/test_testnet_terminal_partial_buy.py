"""Private Testnet cancellation with authenticated partial trades, using SQLite fixtures."""

from dataclasses import replace
from decimal import Decimal

import pytest
import test_testnet_epoch_coordinator as fixtures

from gridlab.accounting.allocation import ManagedOrderState
from gridlab.canonical.order_decisions import decide_fill_reaction, is_terminal_partial_buy
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
from gridlab.runtime.contracts import TestnetAssetBalance as Balance
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_campaign_strategy import (
    CampaignLossBaselines,
    build_campaign_fill_input,
)
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs as Inputs
from test_epoch_transition import exact
from test_ticket164_testnet_transport import order_row
from test_ticket167_testnet_symbol_decisions import _rules, _window
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_runner import _fill_reaction_input
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _n

campaign = fixtures.campaign


def _cancel_partial(campaign, *, tiny=False, split=False):
    _, proposal, owner, _, _, settlement, buy, store = campaign
    step = proposal.epoch.venue_rules.step_size.decimal
    quantity = step if tiny else buy.base_quantity.decimal - step
    first = Decimal(".001") if split else Decimal(0)
    if split:
        initial = _execution(
            owner,
            buy,
            trade_id=6,
            quantity=first,
            fee_asset="ETH",
            fee="0.000002",
            venue_order_id="123",
        )
        assert settlement.settle_execution(initial, recorded_at=NOW).status == "APPLIED"
    trade = replace(
        _execution(
            owner,
            buy,
            trade_id=7,
            quantity=quantity - first,
            fee_asset="ETH",
            fee="0.000001",
            venue_order_id="123",
        ),
        managed_order_id=owner.managed_order_id,
    )
    assert settlement.settle_execution(trade, recorded_at=NOW).status == "APPLIED"

    def request():
        allocation = store.allocation_projection(
            owner.campaign_id, owner.generation_id, owner.grid_id
        )
        return _fill_reaction_input(proposal, allocation, trade)

    assert not decide_fill_reaction(request()).intents
    terminal = decode_testnet_order_response(
        order_row(
            symbol=owner.symbol,
            orderId=123,
            clientOrderId=owner.client_order_id,
            status="CANCELED",
            updateTime=int(NOW.value.timestamp() * 1000),
            origQty=str(buy.base_quantity.decimal),
            executedQty=str(quantity),
            cummulativeQuoteQty=str(quantity * buy.price.decimal),
        ),
        account_scope_id=owner.account_scope_id,
        generation_id=owner.generation_id,
        received_at=NOW,
    )
    result = settlement.reconcile_terminal_order(
        owner.command_id,
        terminal,
        trade_history_complete=True,
        recorded_at=NOW,
    )
    assert result.status == "RECONCILED"
    return request(), trade


def test_reconciled_partial_buy_pairs_only_executable_net_inventory(campaign):
    request, trade = _cancel_partial(campaign)
    allocation = request.allocation
    (fill,) = allocation.fills
    assert fill.order_state is ManagedOrderState.PARTIALLY_FILLED
    decision = decide_fill_reaction(request)
    assert decision.intents, decision
    (sell,) = decision.intents
    assert sell.side == "SELL"
    assert sell.base_quantity.decimal == trade.last_base_quantity.decimal - Decimal(".00001")
    assert allocation.pair_obligations[0].residual_base_quantity == Decimal(".000009")
    assert not decide_fill_reaction(
        replace(request, cause=replace(request.cause, source_system="paper"))
    ).intents


def test_subminimum_partial_stays_unplaced(campaign):
    request, _ = _cancel_partial(campaign, tiny=True)
    assert not decide_fill_reaction(request).intents


def test_split_execution_has_one_anchor_and_exact_cumulative_net(campaign):
    request, _ = _cancel_partial(campaign, split=True)
    allocation = request.allocation
    anchor, other = allocation.fills
    assert is_terminal_partial_buy(allocation, anchor)
    assert not is_terminal_partial_buy(allocation, other)
    cause = replace(request.cause, event_id=anchor.fill_id, fill_id=anchor.fill_id)
    (sell,) = decide_fill_reaction(replace(request, cause=cause)).intents
    assert sell.base_quantity.decimal == campaign[6].base_quantity.decimal - Decimal(".00002")
    (pair,) = allocation.pair_obligations
    (reserve,) = allocation.reservations
    for altered in (
        replace(allocation, pair_obligations=(replace(pair, attributable_fees=()),)),
        replace(allocation, fills=(anchor,)),
        replace(allocation, fills=(anchor, other, other)),
        replace(allocation, reservations=(replace(reserve, quantity=Decimal(".001")),)),
        replace(
            allocation, reservations=(reserve, replace(reserve, order_id=pair.paired_order_id))
        ),
        replace(allocation, lots=()),
    ):
        assert not is_terminal_partial_buy(altered, anchor)


def test_campaign_reaction_requires_exact_trade_and_checkpoint(campaign):
    _, proposal, owner, _, _, settlement, _, store = campaign
    initial = store.allocation_projection(owner.campaign_id, owner.generation_id, owner.grid_id)
    request, trade = _cancel_partial(campaign)
    balances = (
        Balance(
            asset="USDT", free=_n(str(150 - trade.last_quote_quantity.decimal)), locked=_n("0")
        ),
        Balance(asset="ETH", free=_n(str(request.allocation.balance("ETH"))), locked=_n("0")),
    )
    checkpoint = settlement.checkpoint(
        observation=_account_state(owner, balances),
        cutoff=NOW,
        source_coverage_complete=True,
        open_orders=(),
    )
    market = Inputs(
        _window(owner.symbol, "fixture", NOW, 200),
        _rules(owner.symbol, NOW),
        BestBidOffer(
            "market-bbo/v1", "fixture", 1, owner.symbol, NOW, NOW, "1999", "1", "2001", "1"
        ),
    )
    clock = ClockEvidence(
        "clock-evidence/v1",
        EvidenceCondition.HEALTHY,
        NOW,
        NOW,
        NOW,
        exact("0", "duration_seconds"),
        False,
        "sha256:" + "a" * 64,
    )

    def build(execution, evidence=checkpoint):
        return build_campaign_fill_input(
            proposal,
            request.allocation,
            execution,
            market,
            evidence,
            loss_baselines=CampaignLossBaselines.open(
                replace(initial, managed_orders=(), reservations=()), NOW
            ),
            clock=clock,
            private_stream_observed_at=NOW,
            control_path_observed_at=NOW,
            at=NOW,
        )

    actual, _ = build(trade)
    assert actual.cause.fill_id == trade.execution_identity
    reaction = decide_fill_reaction(actual)
    assert reaction.intents, reaction.refusal_reason
    with pytest.raises(ValueError, match="exact committed"):
        build(replace(trade, managed_order_id=None))
    with pytest.raises(ValueError, match="exact committed"):
        build(replace(trade, commission_asset="USDT"))
    with pytest.raises(ValueError, match="reconciliation-ready"):
        build(trade, replace(checkpoint, source_coverage_complete=False))
