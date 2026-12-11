from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import _strategy_intent_id
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_acceptance import accept_exact_paper_order
from gridlab.runtime.paper_economics import accepted_order_posting
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.isolated import (
    CommandAcknowledgement,
    CommandDispatchObservation,
    VenueOrderState,
)
from test_ticket108_paper_acceptance import _command


def _policy():
    return EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("1"),
        queue_ahead=Decimal("0"),
        max_open_orders=10,
        initial_roles=("BUY",),
    )


def _allocation(command):
    context = command.online_order_intent.run_context
    return AllocationProjection.initial(context.run_id, context.allocation_id)


def _accepted(command):
    observation = CommandDispatchObservation(
        schema_version="runtime-command-dispatch-observation/v1",
        command_id=command.command_id,
        managed_order_id=command.managed_order_id,
        acknowledgement=CommandAcknowledgement.ACCEPTED,
        venue_order_id="paper-order:distinct-venue-id",
        venue_order_state=VenueOrderState.OPEN,
        observed_at=DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc)),
        reason="paper_accepted",
        attempt_number=1,
    )
    return accept_exact_paper_order(
        command=command,
        observation=observation,
        accepted_price=command.price,
        accepted_base_quantity=command.quantity,
    )


def test_accepted_terms_translate_to_managed_order_with_distinct_identities() -> None:
    command = _command()
    accepted = _accepted(command)

    translated = accepted_order_posting(
        command=command,
        accepted=accepted,
        allocation=_allocation(command),
        policy=_policy(),
        processing_position=7,
        venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
    )

    evidence = translated.managed_order_batch.managed_order_evidence
    assert evidence is not None
    assert evidence.order_id == accepted.venue_order_id
    assert evidence.lot_id == content_identity(
        "engineering-paper-inventory-lot/v1",
        {"paper_venue_order_id": accepted.venue_order_id},
    )
    assert translated.managed_order_id == command.managed_order_id
    assert translated.paper_venue_order_id == accepted.venue_order_id
    assert translated.accepted_terms_id == accepted.accepted_terms_id
    assert evidence.state is ManagedOrderState.ACTIVE
    assert evidence.requested_base_quantity.decimal == accepted.accepted_base_quantity.decimal
    assert evidence.paired_price.decimal == command.exact_order_intent.paired_price.decimal
    assert translated.binding_batch is None

    context = command.online_order_intent.run_context
    funded = apply_posting_batch(
        AllocationProjection.initial(context.run_id, context.allocation_id),
        allocation_funding_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=command.active_epoch_id,
            source_event_id="sha256:funding-event",
            event_time=accepted.accepted_at,
            processing_position=1,
            assets={
                context.base_asset: ExactDecimal.parse("0.5", kind="native_asset_quantity"),
                context.quote_asset: ExactDecimal.parse("200", kind="native_asset_quantity"),
            },
            inventory_assets=frozenset({context.base_asset}),
        ),
    )
    committed = apply_posting_batch(
        funded,
        accepted_order_posting(
            command=command,
            accepted=accepted,
            allocation=funded,
            policy=_policy(),
            processing_position=2,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        ).managed_order_batch,
    )
    assert committed.managed_orders[0].order_id == accepted.venue_order_id


def _bound_command(role: str):
    from dataclasses import replace

    command = _command()
    online = command.online_order_intent
    exact = command.exact_order_intent
    assert online is not None and exact is not None
    obligation_id = "sha256:paired-obligation"
    origin_order_id = "sha256:origin-order"
    if role == "paired_sell":
        changes = {
            "role": role,
            "side": "SELL",
            "rung_id": online.paired_rung_id,
            "paired_rung_id": online.rung_id,
            "origin_order_id": origin_order_id,
            "inventory_lot_id": "sha256:inventory-lot",
            "paired_obligation_id": obligation_id,
        }
        exact_changes = {
            "role": role,
            "side": "SELL",
            "rung_id": online.paired_rung_id,
            "paired_rung_id": online.rung_id,
            "origin_order_id": origin_order_id,
            "lot_id": "sha256:inventory-lot",
            "paired_obligation_id": obligation_id,
        }
    else:
        cycle_id = "sha256:completed-cycle"
        replacement_lot_id = content_identity("replacement-lot/v1", obligation_id)
        changes = {
            "role": "origin_buy",
            "side": "BUY",
            "origin_order_id": origin_order_id,
            "inventory_lot_id": replacement_lot_id,
            "paired_obligation_id": obligation_id,
            "paired_cycle_id": cycle_id,
        }
        exact_changes = {
            "role": "replacement_buy",
            "side": "BUY",
            "origin_order_id": origin_order_id,
            "lot_id": replacement_lot_id,
            "paired_obligation_id": obligation_id,
            "cycle_id": cycle_id,
        }
    online = replace(online, **changes)
    exact = replace(exact, strategy_intent_id="sha256:pending", **exact_changes)
    strategy_id = _strategy_intent_id(exact)
    exact = replace(exact, strategy_intent_id=strategy_id)
    managed_id = content_identity(
        "managed-order-identity/v2",
        {"run_context_id": online.run_context_identity, "strategy_intent_id": strategy_id},
    )
    online = replace(online, managed_order_id=managed_id)
    return replace(
        command,
        managed_order_id=managed_id,
        strategy_intent_id=strategy_id,
        online_order_intent=online,
        exact_order_intent=exact,
        side=online.side,
    )


@pytest.mark.parametrize("role", ["paired_sell", "replacement_buy"])
def test_paired_and_replacement_orders_bind_venue_id_without_duplicate_order(role: str) -> None:
    command = _bound_command(role)
    accepted = _accepted(command)

    translated = accepted_order_posting(
        command=command,
        accepted=accepted,
        allocation=_allocation(command),
        policy=_policy(),
        processing_position=11,
        venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
    )

    assert translated.managed_order_batch is None
    assert translated.binding_batch is not None
    assert translated.binding_batch.managed_order_evidence is None
    assert translated.binding_batch.processing_position == 11
    if role == "paired_sell":
        binding = translated.binding_batch.paired_order_binding_evidence
        assert binding is not None
        assert binding.accepted_order_id == accepted.venue_order_id
        assert binding.accepted_order_id != command.managed_order_id
        assert binding.obligation_id == command.online_order_intent.paired_obligation_id
    else:
        binding = translated.binding_batch.replacement_order_binding_evidence
        assert binding is not None
        assert binding.accepted_order_id == accepted.venue_order_id
        assert binding.accepted_order_id != command.managed_order_id
        assert binding.cycle_id == command.online_order_intent.paired_cycle_id


def test_translation_rejects_accepted_terms_from_another_exact_command() -> None:
    command = _command()
    other_command = _command()

    with pytest.raises(ValueError, match="do not bind"):
        accepted_order_posting(
            command=command,
            accepted=replace(_accepted(other_command), command_id="sha256:wrong-command"),
            allocation=_allocation(command),
            policy=_policy(),
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
        )


def test_translation_requires_explicit_venue_minimum_quantity() -> None:
    command = _command()

    with pytest.raises(ValueError, match="explicit non-negative"):
        accepted_order_posting(
            command=command,
            accepted=_accepted(command),
            allocation=_allocation(command),
            policy=_policy(),
            processing_position=1,
            venue_minimum_quantity=ExactDecimal.parse("0.1", kind="quantity_increment"),
        )
