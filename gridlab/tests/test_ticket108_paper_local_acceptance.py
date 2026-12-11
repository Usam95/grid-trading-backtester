from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.accounting.allocation import AllocationProjection
from gridlab.runtime.paper import PaperSimulationEngine, PaperSimulationState
from gridlab.runtime.paper_local_acceptance import build_local_paper_acceptance
from test_ticket108_paper_mode_adapter import _command, _policy, _profile_for


def _prepared():
    policy = _policy()
    profile = _profile_for(policy)
    command = _command(profile)
    context = command.online_order_intent.run_context
    simulator = PaperSimulationEngine(
        participation_cap=policy.participation_cap,
        initial_base=context.initial_base_holdings.decimal,
        initial_quote=context.initial_quote_holdings.decimal,
        max_open_orders=policy.max_open_orders,
        execution_profile="ENGINEERING_PAPER",
        fee_rate=policy.fee_rate,
        fee_asset=policy.fee_asset,
        base_asset=policy.base_asset,
        quote_asset=policy.quote_asset,
        market_data_policy_identity=profile.market_data_policy_identity,
        state=PaperSimulationState(
            schema_version="paper-simulation-state/v1",
            queue_ahead=policy.queue_ahead,
            liquidity_budget=Decimal("0"),
            participation_cap=policy.participation_cap,
            base_holdings=context.initial_base_holdings.decimal,
            quote_holdings=context.initial_quote_holdings.decimal,
        ),
    )
    dispatch_time = DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc))
    allocation = AllocationProjection.initial(context.run_id, context.allocation_id)
    return policy, profile, context, command, simulator.snapshot(), dispatch_time, allocation


def _accept(prepared, *, snapshot=None, command=None):
    policy, profile, context, original_command, prior, dispatched_at, allocation = prepared
    return build_local_paper_acceptance(
        command=command or original_command,
        prior_snapshot=snapshot or prior,
        profile=profile,
        policy=policy,
        allocation=allocation,
        context=context,
        dispatched_at=dispatched_at,
        processing_position=1,
        venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
    )


def test_local_acceptance_builds_acknowledgement_terms_and_post_snapshot():
    prepared = _prepared()
    policy, _, _, command, prior, dispatched_at, _ = prepared

    result = _accept(prepared)

    assert result.observation.command_id == command.command_id
    assert result.observation.managed_order_id == command.managed_order_id
    assert result.observation.venue_order_state.value == "OPEN"
    assert result.observation.observed_at == dispatched_at
    assert result.accepted_terms.venue_order_id == result.observation.venue_order_id
    assert result.accepted_terms.accepted_price == command.price
    assert result.accepted_terms.accepted_base_quantity == command.quantity
    assert result.transaction.accepted_terms_id == result.accepted_terms.accepted_terms_id
    assert result.transaction.snapshot is not prior
    assert len(result.transaction.snapshot.state.orders) == 1
    assert (
        result.transaction.snapshot.state.orders[0].accepted_order_id
        == result.accepted_terms.venue_order_id
    )
    assert result.transaction.policy_identity == policy.identity
    assert result.transaction.allocation_batches
    assert prior.state.orders == ()


def test_local_acceptance_rejects_duplicate_managed_order_before_second_submit():
    prepared = _prepared()
    first = _accept(prepared)

    with pytest.raises(ValueError, match="duplicate managed order"):
        _accept(prepared, snapshot=first.transaction.snapshot)


def test_local_acceptance_rejects_a_different_explicit_context():
    prepared = _prepared()
    policy, profile, context, command, prior, dispatched_at, allocation = prepared
    wrong_context = replace(context, run_id="sha256:" + "f" * 64)
    # A command's own immutable context is authoritative for this binding.
    with pytest.raises(ValueError, match="command, context, profile, and policy"):
        build_local_paper_acceptance(
            command=command,
            prior_snapshot=prior,
            profile=profile,
            policy=policy,
            allocation=allocation,
            context=wrong_context,
            dispatched_at=dispatched_at,
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        )
