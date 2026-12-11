from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.isolated import CommandAcknowledgement, CommandIntentKind, ManagedCommandIntent
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket108_engineering_context import _context, _exact_intent, _intent, _profile


def _policy() -> EngineeringPaperExecutionPolicy:
    return EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="BTC",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.05"),
        queue_ahead=Decimal("0"),
        max_open_orders=20,
        initial_roles=("BUY",),
    )


def _profile_for(policy: EngineeringPaperExecutionPolicy) -> EngineeringPaperProfile:
    return replace(_profile(), simulator_identity=policy.identity)


def _command(profile: EngineeringPaperProfile) -> ManagedCommandIntent:
    context = _context(profile)
    provisional = _intent(context)
    exact = _exact_intent(provisional)
    managed_order_id = content_identity(
        "managed-order-identity/v2",
        {"run_context_id": context.identity, "strategy_intent_id": exact.strategy_intent_id},
    )
    online = _intent(context, managed_order_id=managed_order_id)
    return ManagedCommandIntent(
        schema_version="runtime-command-intent/v2",
        environment="ENGINEERING_PAPER",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id=online.causation_id,
        correlation_id=online.correlation_id,
        active_epoch_id=online.grid_plan_epoch_id,
        proposed_epoch_id=None,
        managed_order_id=online.managed_order_id,
        side=online.side,
        quantity=online.base_quantity,
        price=online.limit_price,
        order_style="LIMIT",
        strategy_intent_id=exact.strategy_intent_id,
        online_order_intent=online,
        exact_order_intent=exact,
    )


def test_v2_adapter_returns_deterministic_exact_acknowledgement_without_mutating_simulator() -> (
    None
):
    policy = _policy()
    profile = _profile_for(policy)
    adapter = PaperModeAdapter(execution_policy=policy, profile=profile)

    assert adapter.execution_policy_identity == policy.identity
    with pytest.raises(AttributeError):
        adapter.execution_policy_identity = "sha256:changed"
    result = adapter.dispatch(
        _command(profile),
        attempt_number=1,
        dispatched_at=DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc)),
    )
    assert result.ingress_item is not None
    assert (
        result.ingress_item.command_observation.acknowledgement is CommandAcknowledgement.ACCEPTED
    )
    assert result.ingress_item.command_observation.venue_order_id.startswith("sha256:")


def test_v2_adapter_requires_policy_bound_to_profile_simulator_identity() -> None:
    policy = _policy()
    with pytest.raises(ValueError, match="simulator identity"):
        PaperModeAdapter(execution_policy=policy, profile=_profile())
    with pytest.raises(ValueError, match="both execution policy and profile"):
        PaperModeAdapter(execution_policy=policy)


def test_legacy_v1_dispatch_keeps_local_acknowledgement_behavior() -> None:
    policy = _policy()
    exact_command = _command(_profile_for(policy))
    command = replace(
        exact_command,
        schema_version="runtime-command-intent/v1",
        strategy_intent_id=None,
        online_order_intent=None,
        exact_order_intent=None,
    )
    result = PaperModeAdapter().dispatch(
        command,
        attempt_number=1,
        dispatched_at=DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc)),
    )

    assert result.transmitted is True
    assert result.ingress_item is not None
    assert (
        result.ingress_item.command_observation.acknowledgement is CommandAcknowledgement.ACCEPTED
    )
