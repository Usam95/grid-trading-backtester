from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from gridlab.canonical.values import ExactDecimal
from gridlab.accounting.allocation import AllocationProjection
from gridlab.runtime.paper import PaperOrderRequest, PaperSimulationEngine
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_transaction import build_paper_accepted_order_transaction
from test_ticket108_paper_economics import _accepted
from test_ticket108_paper_mode_adapter import _command, _profile_for


def _prepared():
    policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="BTC",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("1"),
        queue_ahead=Decimal("0"),
        max_open_orders=10,
        initial_roles=("BUY",),
    )
    profile = _profile_for(policy)
    command = _command(profile)
    accepted = _accepted(command)
    context = command.online_order_intent.run_context
    simulator = PaperSimulationEngine(
        participation_cap=policy.participation_cap,
        initial_base=context.initial_base_holdings.decimal,
        initial_quote=context.initial_quote_holdings.decimal,
        execution_profile="ENGINEERING_PAPER",
        fee_rate=policy.fee_rate,
        fee_asset=policy.fee_asset,
        base_asset=policy.base_asset,
        quote_asset=policy.quote_asset,
        market_data_policy_identity=profile.market_data_policy_identity,
    )
    simulated_order = simulator.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id=command.managed_order_id,
            symbol=context.symbol,
            side=command.side,
            quantity=command.quantity.decimal,
            limit_price=command.price.decimal,
            submitted_at=accepted.accepted_at,
            queue_ahead=policy.queue_ahead,
            strategy_intent_id=command.strategy_intent_id,
            epoch_id=command.active_epoch_id,
            rung_id=command.online_order_intent.rung_id,
            paired_rung_id=command.online_order_intent.paired_rung_id,
        )
    )
    accepted = replace(accepted, venue_order_id=simulated_order.accepted_order_id)
    snapshot = simulator.snapshot()
    allocation = AllocationProjection.initial(context.run_id, context.allocation_id)
    return command, accepted, profile, policy, snapshot, allocation


def test_paper_transaction_binds_snapshot_and_allocation_without_mutation() -> None:
    command, accepted, profile, policy, snapshot, allocation = _prepared()

    transaction = build_paper_accepted_order_transaction(
        command=command,
        accepted=accepted,
        profile=profile,
        policy=policy,
        allocation=allocation,
        snapshot=snapshot,
        processing_position=1,
        venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
    )

    assert transaction.snapshot is snapshot
    assert transaction.accepted_terms_id == accepted.accepted_terms_id
    assert transaction.policy_identity == policy.identity
    assert (
        transaction.allocation_batches[0].managed_order_evidence.order_id == accepted.venue_order_id
    )
    assert transaction.transaction_id.startswith("sha256:")
    assert (
        snapshot.state.base_holdings
        == command.online_order_intent.run_context.initial_base_holdings.decimal
    )


def test_paper_transaction_rejects_snapshot_order_identity_mismatch() -> None:
    command, accepted, profile, policy, snapshot, allocation = _prepared()
    wrong_order = replace(snapshot.state.orders[0], epoch_id="sha256:wrong")
    wrong_snapshot = replace(
        snapshot,
        state=replace(snapshot.state, orders=(wrong_order,)),
    )

    with pytest.raises(ValueError, match="snapshot order"):
        build_paper_accepted_order_transaction(
            command=command,
            accepted=accepted,
            profile=profile,
            policy=policy,
            allocation=allocation,
            snapshot=wrong_snapshot,
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("venue_order_id", "sha256:wrong", "snapshot order"),
        ("symbol", "ETHEUR", "snapshot order"),
        ("side", "SELL", "snapshot order"),
    ],
)
def test_paper_transaction_rejects_order_identity_mismatches(field, value, message) -> None:
    command, accepted, profile, policy, snapshot, allocation = _prepared()
    if field == "venue_order_id":
        accepted = replace(accepted, venue_order_id=value)
        changed_snapshot = snapshot
    else:
        order = replace(snapshot.state.orders[0], **{field: value})
        changed_snapshot = replace(snapshot, state=replace(snapshot.state, orders=(order,)))

    with pytest.raises(ValueError, match=message):
        build_paper_accepted_order_transaction(
            command=command,
            accepted=accepted,
            profile=profile,
            policy=policy,
            allocation=allocation,
            snapshot=changed_snapshot,
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        )


def test_paper_transaction_rejects_wrong_profile_and_policy_binding() -> None:
    command, accepted, profile, policy, snapshot, allocation = _prepared()
    wrong_market_profile = replace(profile, market_data_policy_identity="sha256:other-market")

    with pytest.raises(ValueError, match="profile or policy"):
        build_paper_accepted_order_transaction(
            command=command,
            accepted=accepted,
            profile=wrong_market_profile,
            policy=policy,
            allocation=allocation,
            snapshot=snapshot,
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        )
