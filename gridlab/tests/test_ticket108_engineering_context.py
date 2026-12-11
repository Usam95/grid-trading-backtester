from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import ExactOrderIntent, _strategy_intent_id
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import (
    CanonicalOnlineOrderIntentV1,
    EngineeringPaperProfile,
    EngineeringPaperRunContext,
)
from gridlab.runtime.isolated import (
    CommandIntentKind,
    ManagedCommandIntent,
    SQLiteModeIsolatedRuntime,
    _decode_intent,
    _encode_intent,
)


def _exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _exact_intent(online: CanonicalOnlineOrderIntentV1) -> ExactOrderIntent:
    intent = ExactOrderIntent(
        schema_version="exact-order-intent/v1",
        strategy_intent_id="sha256:provisional",
        run_id=online.run_id,
        allocation_id=online.allocation_id,
        epoch_id=online.grid_plan_epoch_id,
        rung_id=online.rung_id,
        paired_rung_id=online.paired_rung_id,
        role="initial_buy",
        side=online.side,
        price=online.limit_price,
        paired_price=_exact("4", "price"),
        base_quantity=online.base_quantity,
        fixed_quote_principal=online.fixed_quote_principal,
        fee_asset=None,
        fee_quantity=None,
        net_base_quantity=None,
        venue_rules_id="test-venue-rules",
        fee_policy_id="test-fee-policy",
        cause_id=online.causation_id,
    )
    return replace(intent, strategy_intent_id=_strategy_intent_id(intent))


def _profile() -> EngineeringPaperProfile:
    return EngineeringPaperProfile(
        strategy_configuration_identity="sha256:configuration",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity="sha256:simulator",
        market_data_policy_identity="sha256:market-data-policy",
    )


def _context(
    profile: EngineeringPaperProfile | None = None,
    **changes: object,
) -> EngineeringPaperRunContext:
    profile = _profile() if profile is None else profile
    fields: dict[str, object] = {
        "run_id": content_identity("ticket108-test-run/v1", {"run": "one"}),
        "profile_identity": profile.profile_identity,
        "strategy_configuration_identity": profile.strategy_configuration_identity,
        "symbol": "BTCEUR",
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "allocation_id": content_identity("ticket108-test-allocation/v1", {"run": "one"}),
        "allocation_source_identity": content_identity(
            "ticket108-test-allocation-source/v1", {"source": "operator-admission"}
        ),
        "base_allocation_commitment": _exact("0.60000000", "base_quantity"),
        "quote_allocation_commitment": _exact("250", "quote_quantity"),
        "initial_base_holdings": _exact("0.50000000", "base_quantity"),
        "initial_quote_holdings": _exact("200", "quote_quantity"),
    }
    fields.update(changes)
    return EngineeringPaperRunContext(**fields)


def _intent(
    context: EngineeringPaperRunContext,
    **changes: object,
) -> CanonicalOnlineOrderIntentV1:
    fields: dict[str, object] = {
        "run_context": context,
        "grid_plan_epoch_id": content_identity("ticket108-test-epoch/v1", {"epoch": "one"}),
        "rung_id": "rung:3",
        "paired_rung_id": "rung:4",
        "managed_order_id": content_identity("ticket108-test-managed-order/v1", {"order": "one"}),
        "role": "origin_buy",
        "side": "BUY",
        "base_quantity": _exact("3.3", "base_quantity"),
        "limit_price": _exact("3", "price"),
        "fixed_quote_principal": _exact("10", "quote_quantity"),
        "venue_quantity_step": _exact("0.1", "quantity_increment"),
        "causation_id": content_identity("ticket108-test-causation/v1", {"event": "one"}),
        "correlation_id": content_identity("ticket108-test-correlation/v1", {"lifecycle": "one"}),
        "origin_order_id": None,
        "inventory_lot_id": None,
        "paired_obligation_id": None,
        "paired_cycle_id": None,
    }
    fields.update(changes)
    return CanonicalOnlineOrderIntentV1(**fields)


def test_v2_managed_command_retains_exact_canonical_order_provenance() -> None:
    context = _context()
    provisional = _intent(context)
    exact_intent = _exact_intent(provisional)
    strategy_intent_id = exact_intent.strategy_intent_id
    managed_order_id = content_identity(
        "managed-order-identity/v2",
        {"run_context_id": context.identity, "strategy_intent_id": strategy_intent_id},
    )
    online = _intent(context, managed_order_id=managed_order_id)
    command = ManagedCommandIntent(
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

    assert _decode_intent(_encode_intent(command)) == command
    assert command.command_id.startswith("sha256:")
    with pytest.raises(ValueError, match="managed order identity"):
        replace(command, managed_order_id="sha256:wrong")
    with pytest.raises(ValueError, match="canonical online order"):
        replace(command, quantity=_exact("3.2", "base_quantity"))

    runtime = object.__new__(SQLiteModeIsolatedRuntime)
    runtime._engineering_profile = _profile()
    runtime._engineering_run_context = context
    runtime._seed = SimpleNamespace(
        active_epoch=SimpleNamespace(epoch_id=online.grid_plan_epoch_id)
    )
    runtime._reject_unprovenanced_engineering_placements(
        (command,), active_epoch_id=online.grid_plan_epoch_id
    )
    runtime._engineering_run_context = _context(
        allocation_source_identity="sha256:other-allocation-source"
    )
    with pytest.raises(ValueError, match="validated exact canonical"):
        runtime._reject_unprovenanced_engineering_placements(
            (command,), active_epoch_id=online.grid_plan_epoch_id
        )


def test_v1_managed_command_identity_uses_unchanged_payload() -> None:
    context = _context()
    online = _intent(context)
    command = ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment="PAPER_SIMULATED",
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
    )
    original_payload = {
        name: getattr(command, name)
        for name in (
            "schema_version",
            "environment",
            "command_kind",
            "causation_id",
            "correlation_id",
            "active_epoch_id",
            "proposed_epoch_id",
            "managed_order_id",
            "side",
            "quantity",
            "price",
            "order_style",
        )
    }
    assert command.command_id == content_identity("runtime-command-intent/v1", original_payload)


def test_run_context_identity_is_stable_outside_epoch_and_generation_lifetimes() -> None:
    profile = _profile()
    context = _context(profile)
    first_generation = profile.bind_run(
        run_id=context.run_id,
        market_data_generation_identity="generation:first",
    )
    next_generation = profile.bind_run(
        run_id=context.run_id,
        market_data_generation_identity="generation:next",
    )

    assert first_generation.identity != next_generation.identity
    assert context.identity == _context(profile).identity
    assert "market_data_generation_identity" not in context.to_payload()
    assert "active_epoch_id" not in context.to_payload()
    assert "seed_id" not in context.to_payload()
    assert (
        replace(
            context,
            allocation_source_identity="sha256:other-allocation-source",
        ).identity
        != context.identity
    )


def test_run_context_serialization_is_versioned_and_identity_checked() -> None:
    context = _context()
    payload = context.evidence_metadata()

    assert payload["schema"] == "engineering-paper-run-context/v1"
    assert payload["profile_kind"] == "ENGINEERING_PAPER"
    assert payload["evidence_authority"] == "NON_QUALIFYING"
    assert EngineeringPaperRunContext.from_payload(payload) == context
    assert payload["identity"] == context.identity
    assert payload["identity"] == content_identity(
        context.schema_version, {k: v for k, v in payload.items() if k != "identity"}
    )

    changed = dict(payload)
    changed["identity"] = "sha256:conflicting-context-identity"
    with pytest.raises(ValueError, match="identity"):
        EngineeringPaperRunContext.from_payload(changed)


def test_run_context_requires_explicit_consistent_native_asset_commitments() -> None:
    context = _context()

    with pytest.raises(ValueError, match="initial base holdings exceed"):
        replace(
            context,
            initial_base_holdings=_exact("0.70000000", "base_quantity"),
        )
    with pytest.raises(ValueError, match="base_allocation_commitment"):
        replace(
            context,
            base_allocation_commitment=_exact("0.6", "quote_quantity"),
        )
    with pytest.raises(ValueError, match="allocation_source_identity is required"):
        replace(context, allocation_source_identity="")


def test_origin_buy_intent_binds_context_and_exact_fixed_principal_floor() -> None:
    context = _context()
    intent = _intent(context)

    assert intent.run_id == context.run_id
    assert intent.allocation_id == context.allocation_id
    assert intent.run_context_identity == context.identity
    assert (
        intent.base_quantity.decimal * intent.limit_price.decimal
        == _exact("9.9", "quote_quantity").decimal
    )
    assert intent.identity.startswith("sha256:")
    assert CanonicalOnlineOrderIntentV1.from_payload(intent.evidence_metadata()) == intent

    with pytest.raises(ValueError, match="fixed quote principal"):
        replace(intent, base_quantity=_exact("3.4", "base_quantity"))
    with pytest.raises(ValueError, match="quantity step"):
        replace(intent, base_quantity=_exact("3.35", "base_quantity"))
    with pytest.raises(ValueError, match="unsupported"):
        replace(intent, role="bootstrap_buy")


def test_paired_sell_requires_origin_lot_and_obligation_without_reusing_origin_notional() -> None:
    context = _context()
    with pytest.raises(ValueError, match="paired sell requires"):
        _intent(context, role="paired_sell", side="SELL")

    intent = _intent(
        context,
        role="paired_sell",
        side="SELL",
        limit_price=_exact("4", "price"),
        origin_order_id=content_identity("ticket108-test-origin-order/v1", {"order": "origin"}),
        inventory_lot_id=content_identity("ticket108-test-lot/v1", {"lot": "origin"}),
        paired_obligation_id=content_identity(
            "ticket108-test-paired-obligation/v1", {"obligation": "one"}
        ),
    )

    assert intent.base_quantity.decimal * intent.limit_price.decimal > (
        intent.fixed_quote_principal.decimal
    )
    assert intent.origin_order_id is not None
    assert intent.inventory_lot_id is not None
    assert intent.paired_obligation_id is not None


def test_replacement_buy_retains_explicit_paired_cycle_provenance() -> None:
    intent = _intent(
        _context(),
        paired_cycle_id=content_identity("ticket108-test-cycle/v1", {"cycle": "one"}),
        inventory_lot_id=content_identity("ticket108-test-lot/v1", {"lot": "cycle"}),
        paired_obligation_id=content_identity(
            "ticket108-test-paired-obligation/v1", {"obligation": "cycle"}
        ),
    )

    assert intent.paired_cycle_id is not None
    assert intent.inventory_lot_id is not None
    assert intent.paired_obligation_id is not None
