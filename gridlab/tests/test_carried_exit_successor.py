"""A terminal paired SELL from an older epoch needs proof before the next BUY."""

from dataclasses import replace
from decimal import Decimal

import pytest

from gridlab.canonical.epoch_transition import evaluate_flat_transition
from gridlab.canonical.order_decisions import (
    OrderDecisionInput,
    decide_initial_orders,
    decide_reconciled_successor,
)
from gridlab.runtime.testnet_epoch_facts import _orders
import test_testnet_epoch_coordinator as fixture
from test_testnet_epoch_coordinator import campaign as campaign
from test_testnet_epoch_facts import funded_manifest as funded_manifest


@pytest.fixture
def request_after_exit(campaign, tmp_path):
    make, proposal, owner, _, _, settlement, _, store = campaign
    sell, command, trade = fixture._working_sell(tmp_path / "campaign.sqlite3", campaign)
    at = fixture._time(0)
    state = fixture._account_state(
        sell,
        (
            fixture.TestnetAssetBalance(
                asset="USDT",
                free=fixture._n(str(Decimal(150) - trade.last_quote_quantity.decimal)),
                locked=fixture._n("0"),
            ),
            fixture.TestnetAssetBalance(
                asset="ETH", free=fixture._n("0"), locked=fixture._n(str(command.quantity.decimal))
            ),
        ),
    )
    update = fixture.decode_testnet_order_response(
        fixture.order_row(
            symbol="ETHUSDT",
            orderId=124,
            clientOrderId=sell.client_order_id,
            status="NEW",
            side="SELL",
            updateTime=int(at.value.timestamp() * 1000),
            origQty=str(command.quantity.decimal),
            executedQty="0",
            cummulativeQuoteQty="0",
        ),
        account_scope_id=sell.account_scope_id,
        generation_id=sell.generation_id,
        received_at=at,
    )
    make().begin(
        sell.epoch_id,
        fixture.EpochEvidence(replace(state, received_time=at), (update,), at, True),
    )
    execution = fixture._execution(
        sell,
        command.exact_order_intent,
        trade_id=10,
        quantity=command.quantity.decimal,
        fee_asset="USDT",
        fee="0.001",
        venue_order_id="124",
    )
    when = fixture._time(1)
    execution = replace(execution, received_time=when, exchange_transaction_time=when)
    assert settlement.settle_execution(execution, recorded_at=when).status == "APPLIED"
    allocation = store.allocation_projection(owner.campaign_id, owner.generation_id, owner.grid_id)
    # Model the next active epoch over this settled projection. The original
    # matched BUY, SELL, exact fee and suppressed replacement all come from SQLite.
    child = replace(proposal.epoch, predecessor_epoch_id=sell.epoch_id)
    orders, late, count = _orders(allocation, child, frozenset({trade.execution_identity}))
    assert count == 0 and len(orders) == len(late) == 1
    facts = replace(
        fixture._facts(replace(proposal, epoch=child), owner, 2),
        old_orders=orders,
        previous_epochs=(proposal.epoch,),
        late_fill_postings=late,
        activation_committed=True,
    )
    transition = evaluate_flat_transition(facts, available_quote=allocation.balance("USDT"))
    assert transition.proposed_epoch and not transition.refusal_reason
    (fee_id,) = {intent.fee_policy_id for intent in proposal.decision.intents}
    return OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=owner.run_id,
        allocation_id=owner.allocation_id,
        epoch=transition.proposed_epoch,
        allocation=allocation,
        cause=proposal.cause,
        fee_policy_id=fee_id,
        initial_roles=("BUY",),
        transition_evaluation=transition,
        safety_evaluation=facts.safety,
    )


def test_closed_carried_exit_is_retired_only_with_exact_late_fill(request_after_exit):
    request = request_after_exit
    assert not decide_initial_orders(request).intents
    result = decide_reconciled_successor(request)
    assert result.refusal_reason is None
    assert result.intents and all(order.side == "BUY" for order in result.intents)


def test_carried_exit_cannot_hide_missing_or_foreign_retirement_proof(request_after_exit):
    request = request_after_exit
    transition = request.transition_evaluation
    allocation = request.allocation
    (late,) = transition.late_fill_postings
    (order,) = transition.old_orders
    sell_fill = next(f for f in allocation.fills if f.fill_id == late.fill_id)
    buy_fill = next(f for f in allocation.fills if f.side == "BUY")
    for changed in (
        replace(transition, late_fill_postings=()),
        replace(transition, late_fill_postings=(late, late)),
        replace(transition, late_fill_postings=(replace(late, fill_id=buy_fill.fill_id),)),
        replace(
            transition,
            late_fill_postings=(replace(late, posting_epoch_id=transition.active_epoch_id),),
        ),
        replace(transition, old_orders=(replace(order, side="BUY"),)),
        replace(transition, old_orders=(replace(order, inventory_reducing=False),)),
    ):
        result = decide_reconciled_successor(replace(request, transition_evaluation=changed))
        assert result.refusal_reason == "carried_sell_retirement_unproven" and not result.intents
    for changed in (
        replace(allocation, completed_cycles=()),
        replace(allocation, pair_obligations=()),
        replace(allocation, reservations=()),
        replace(allocation, fills=(buy_fill, replace(sell_fill, base_quantity=Decimal("0")))),
        replace(
            allocation,
            managed_orders=tuple(
                o for o in allocation.managed_orders if o.state.value != "SUPPRESSED"
            ),
        ),
    ):
        result = decide_reconciled_successor(replace(request, allocation=changed))
        assert result.refusal_reason == "carried_sell_retirement_unproven" and not result.intents
