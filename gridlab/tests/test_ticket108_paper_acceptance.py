from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.engineering_context import CanonicalOnlineOrderIntentV1
from gridlab.runtime.isolated import (
    CommandAcknowledgement,
    CommandDispatchObservation,
    CommandIntentKind,
    ManagedCommandIntent,
    VenueOrderState,
)
from gridlab.runtime.paper_acceptance import PaperOrderAcceptedTermsV1, accept_exact_paper_order
from test_ticket108_engineering_context import _context, _exact_intent, _intent


def _command() -> ManagedCommandIntent:
    context = _context()
    provisional = _intent(context)
    exact_intent = _exact_intent(provisional)
    strategy_intent_id = exact_intent.strategy_intent_id
    order_id = content_identity(
        "managed-order-identity/v2",
        {"run_context_id": context.identity, "strategy_intent_id": strategy_intent_id},
    )
    online = _intent(context, managed_order_id=order_id)
    assert isinstance(online, CanonicalOnlineOrderIntentV1)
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
        strategy_intent_id=strategy_intent_id,
        online_order_intent=online,
        exact_order_intent=exact_intent,
    )


def test_paper_acceptance_binds_exact_requested_terms_and_acknowledgement() -> None:
    command = _command()
    observation = CommandDispatchObservation(
        schema_version="runtime-command-dispatch-observation/v1",
        command_id=command.command_id,
        managed_order_id=command.managed_order_id,
        acknowledgement=CommandAcknowledgement.ACCEPTED,
        venue_order_id="paper-order:one",
        venue_order_state=VenueOrderState.OPEN,
        observed_at=DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc)),
        reason="paper_accepted",
        attempt_number=1,
    )
    accepted = accept_exact_paper_order(
        command=command,
        observation=observation,
        accepted_price=command.price,
        accepted_base_quantity=command.quantity,
    )
    assert accepted.managed_order_id == command.managed_order_id
    assert accepted.strategy_intent_id == command.strategy_intent_id
    assert accepted.venue_order_id == observation.venue_order_id
    assert accepted.accepted_price == command.price
    assert accepted.accepted_base_quantity == command.quantity
    assert PaperOrderAcceptedTermsV1.from_payload(accepted.to_payload()) == accepted
    tampered = accepted.to_payload()
    tampered["accepted_terms_id"] = "sha256:wrong"
    with pytest.raises(ValueError, match="identity"):
        PaperOrderAcceptedTermsV1.from_payload(tampered)

    with pytest.raises(ValueError, match="accepted price"):
        accept_exact_paper_order(
            command=command,
            observation=observation,
            accepted_price=ExactDecimal.parse("4", kind="price"),
            accepted_base_quantity=command.quantity,
        )
    with pytest.raises(ValueError, match="accepted quantity"):
        accept_exact_paper_order(
            command=command,
            observation=observation,
            accepted_price=command.price,
            accepted_base_quantity=ExactDecimal.parse("3.2", kind="base_quantity"),
        )
    with pytest.raises(ValueError, match="command"):
        accept_exact_paper_order(
            command=command,
            observation=replace(observation, command_id="sha256:wrong"),
            accepted_price=command.price,
            accepted_base_quantity=command.quantity,
        )
