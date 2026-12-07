from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from gridlab.accounting.allocation import Account, AccountBalance, AllocationProjection
from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecisionInput,
    decide_initial_orders,
    decide_fill_reaction,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import (
    AllowedCommandClass,
    EngineeringPaperLocalExecutionEvidenceV1,
    EngineeringPaperSafetyEvaluationV1,
    EvidenceCondition,
    LifecycleFacts,
    SafetyPosture,
)
from gridlab.runtime.engineering_context import (
    CanonicalOnlineOrderIntentV1,
    EngineeringPaperRunContext,
)
from gridlab.runtime.online_decisions import (
    decide_online_orders,
    to_managed_command_intents,
)
from test_ticket21_online_runtime import (
    engineering_profile,
    exact,
    runtime_seed,
)


def _request(seed, allocation_id: str) -> OrderDecisionInput:
    allocation = AllocationProjection.initial(seed.run_id, allocation_id)
    allocation = replace(
        allocation,
        balances=(AccountBalance("EUR", Account.AVAILABLE, 250),),
    )
    return OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=seed.run_id,
        allocation_id=allocation_id,
        epoch=seed.active_epoch,
        allocation=allocation,
        cause=DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id=content_identity("ticket108-online-cause/v1", "initial"),
            source_system="binance-public",
            source_stream="aggTrade",
            source_sequence=1,
            generation_id=content_identity("ticket108-online-generation/v1", "one"),
        ),
        fee_policy_id="fee-policy/v1",
        initial_roles=("BUY",),
        safety_evaluation=seed.safety,
    )


def _context(seed, profile, allocation_id: str) -> EngineeringPaperRunContext:
    configuration = seed.active_epoch.configuration
    return EngineeringPaperRunContext(
        run_id=seed.run_id,
        profile_identity=profile.profile_identity,
        strategy_configuration_identity=profile.strategy_configuration_identity,
        symbol=configuration.symbol,
        base_asset=configuration.base_asset,
        quote_asset=configuration.quote_asset,
        allocation_id=allocation_id,
        allocation_source_identity=content_identity(
            "ticket108-online-allocation-source/v1", "admitted"
        ),
        base_allocation_commitment=exact("0.6", "base_quantity"),
        quote_allocation_commitment=exact("250", "quote_quantity"),
        initial_base_holdings=exact("0.5", "base_quantity"),
        initial_quote_holdings=exact("250", "quote_quantity"),
    )


def _paper_seed():
    return replace(runtime_seed(), environment="ENGINEERING_PAPER")


def _assert_non_qualifying_refusal(result, expected: str) -> None:
    assert result.refusal_reason == expected
    assert result.decision.refusal_reason == expected
    assert result.decision.schema_version == "order-decision/v2"
    assert result.decision.evidence_authority == "NON_QUALIFYING"
    assert result.decision.profile_kind == "ENGINEERING_PAPER"
    assert result.decision.input_schema_version == "order-decision-input/v3"
    assert type(result.decision).from_payload(result.decision.to_payload()) == result.decision


def _paper_safety(seed, profile, context, request, *, journal_position: int = 4):
    at = DomainTime(seed.safety.decision_time.value)
    evidence = EngineeringPaperLocalExecutionEvidenceV1(
        schema_version="engineering-paper-local-execution-evidence/v1",
        run_context_fingerprint=context.identity,
        profile_fingerprint=profile.profile_identity,
        policy_fingerprint=profile.simulator_identity,
        allocation_fingerprint=request.allocation.fingerprint,
        allocation_processing_position=request.allocation.processing_position,
        runtime_journal_position=journal_position,
        paper_snapshot_fingerprint=content_identity("ticket108-paper-snapshot/v1", "snapshot"),
        accepted_order_ids=(),
        outcome_unknown_ids=(),
        market_policy_fingerprint=profile.market_data_policy_identity,
        market_generation=request.cause.generation_id,
        observed_at=at,
        committed_at=at,
        max_age=timedelta(minutes=5),
        freshness=EvidenceCondition.HEALTHY,
    )
    return EngineeringPaperSafetyEvaluationV1(
        schema_version="engineering-paper-safety-evaluation/v1",
        environment="ENGINEERING_PAPER",
        authority="NON_QUALIFYING",
        execution_evidence=evidence,
        paper_decision_time=at,
        paper_input_fingerprint=content_identity("ticket108-paper-safety-input/v1", "input"),
        paper_posture=SafetyPosture.NORMAL,
        paper_hazards=(),
        paper_reason_codes=(),
        paper_loss_warning=False,
        paper_daily_loss_latched=False,
        paper_run_drawdown_latched=False,
        paper_global_stop_latched=False,
        paper_allowed_command_classes=(AllowedCommandClass.EXPOSURE_INCREASING,),
        paper_placement_allowed=True,
        paper_replacement_allowed=True,
        paper_downward_bound_shift_allowed=False,
        paper_fixed_quote_sizing_increase_allowed=False,
        paper_permitted_recovery_obligation_ids=(),
        paper_clock_offset=exact("0", "duration_seconds"),
        paper_scheduling_delay=exact("0", "duration_seconds"),
        paper_round_trip_latency=exact("0", "duration_seconds"),
        paper_lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=seed.active_epoch.decision.state,
            epoch_transition_state="ACTIVE",
            runtime_lifecycle="ACTIVE",
            reconciliation_state="COMPLETE",
        ),
        paper_freshness=(),
        paper_venue_evidence_id=content_identity("ticket108-paper-venue/v1", "venue"),
        paper_wind_down_deadline=None,
    )


def test_v3_paper_decision_binds_live_context_and_external_journal_position() -> None:
    seed = _paper_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    request = replace(
        request,
        schema_version="order-decision-input/v3",
        safety_evaluation=_paper_safety(seed, profile, context, request),
    )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "paper"),
        decision_time=request.safety_evaluation.paper_decision_time,
        journal_position=4,
    )

    assert result.refusal_reason is None
    assert result.intents
    assert result.decision.input_fingerprint == request.fingerprint


@pytest.mark.parametrize(
    ("decision_time", "journal_position", "expected"),
    [
        (None, 4, "online_paper_safety_position_required"),
        (
            DomainTime(runtime_seed().safety.decision_time.value),
            None,
            "online_paper_safety_position_required",
        ),
        (
            DomainTime(runtime_seed().safety.decision_time.value),
            5,
            "online_paper_journal_position_mismatch",
        ),
        (
            DomainTime(runtime_seed().safety.decision_time.value + timedelta(seconds=1)),
            4,
            "online_paper_decision_time_mismatch",
        ),
    ],
)
def test_v3_paper_decision_requires_current_time_and_exact_journal_position(
    decision_time, journal_position, expected
) -> None:
    seed = _paper_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    request = replace(
        request,
        schema_version="order-decision-input/v3",
        safety_evaluation=_paper_safety(seed, profile, context, request),
    )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "paper"),
        decision_time=decision_time,
        journal_position=journal_position,
    )

    _assert_non_qualifying_refusal(result, expected)
    assert result.intents == ()


@pytest.mark.parametrize(
    ("evidence_field", "expected"),
    [
        ("run_context_fingerprint", "online_paper_run_context_mismatch"),
        ("profile_fingerprint", "online_paper_profile_mismatch"),
        ("policy_fingerprint", "online_paper_policy_mismatch"),
        ("market_policy_fingerprint", "online_paper_market_policy_mismatch"),
        ("market_generation", "online_paper_market_generation_mismatch"),
        ("allocation_fingerprint", "online_paper_allocation_mismatch"),
    ],
)
def test_v3_paper_decision_rejects_mismatched_execution_evidence(evidence_field, expected) -> None:
    seed = _paper_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    safety = _paper_safety(seed, profile, context, request)
    evidence = replace(
        safety.execution_evidence,
        **{evidence_field: content_identity("ticket108-paper-mismatch/v1", evidence_field)},
    )
    request = replace(
        request,
        schema_version="order-decision-input/v3",
        safety_evaluation=replace(safety, execution_evidence=evidence),
    )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "paper"),
        decision_time=request.safety_evaluation.paper_decision_time,
        journal_position=4,
    )

    _assert_non_qualifying_refusal(result, expected)
    assert result.intents == ()


def test_v3_paper_decision_rejects_non_paper_seed_environment_as_paper_evidence() -> None:
    seed = runtime_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    request = replace(
        request,
        schema_version="order-decision-input/v3",
        safety_evaluation=_paper_safety(seed, profile, context, request),
    )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "paper"),
        decision_time=request.safety_evaluation.paper_decision_time,
        journal_position=4,
    )

    _assert_non_qualifying_refusal(result, "online_paper_environment_mismatch")
    assert result.intents == ()


def test_initial_decision_matches_direct_exact_producer_and_maps_exact_terms() -> None:
    seed = runtime_seed()
    configuration = seed.active_epoch.configuration
    profile = engineering_profile()
    profile = replace(
        profile,
        strategy_configuration_identity=configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    direct = decide_initial_orders(request)
    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "initial"),
    )

    assert direct.refusal_reason is None
    assert result.decision.decision_id == direct.decision_id
    assert result.decision.intents == direct.intents
    assert result.refusal_reason is None
    assert len(result.intents) == len(direct.intents)
    commands = to_managed_command_intents(result)
    assert len(commands) == len(result.intents)
    for requested, binding in zip(direct.intents, result.intents, strict=True):
        assert binding.strategy_intent_id == requested.strategy_intent_id
        mapped = binding.intent
        assert isinstance(mapped, CanonicalOnlineOrderIntentV1)
        assert mapped.managed_order_id == content_identity(
            "managed-order-identity/v2",
            {
                "run_context_id": context.identity,
                "strategy_intent_id": requested.strategy_intent_id,
            },
        )
        assert mapped.grid_plan_epoch_id == requested.epoch_id
        assert mapped.rung_id == requested.rung_id
        assert mapped.paired_rung_id == requested.paired_rung_id
        assert mapped.side == requested.side
        assert mapped.base_quantity == requested.base_quantity
        assert mapped.limit_price == requested.price
        assert mapped.fixed_quote_principal == requested.fixed_quote_principal
        assert mapped.venue_quantity_step == seed.active_epoch.venue_rules.step_size
        assert mapped.causation_id == request.cause.event_id
    for binding, command in zip(result.intents, commands, strict=True):
        assert command.schema_version == "runtime-command-intent/v2"
        assert command.environment == "ENGINEERING_PAPER"
        assert command.command_kind.value == "PLACE_RUNG_ORDER"
        assert command.strategy_intent_id == binding.strategy_intent_id
        assert command.online_order_intent == binding.intent
        assert command.managed_order_id == binding.intent.managed_order_id
        assert command.active_epoch_id == binding.intent.grid_plan_epoch_id
        assert command.quantity == binding.intent.base_quantity
        assert command.price == binding.intent.limit_price


def test_online_decision_uses_explicit_durable_active_epoch() -> None:
    seed = runtime_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    active_epoch = replace(
        seed.active_epoch,
        venue_rules=replace(
            seed.active_epoch.venue_rules,
            observed_at=DomainTime(
                seed.active_epoch.venue_rules.observed_at.value + timedelta(seconds=1)
            ),
        ),
    )
    request = replace(_request(seed, allocation_id), epoch=active_epoch)

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "new-epoch"),
        active_epoch=active_epoch,
    )

    assert result.refusal_reason is None
    assert result.epoch_identity == active_epoch.epoch_id
    assert result.intents
    assert all(
        binding.intent.grid_plan_epoch_id == active_epoch.epoch_id
        and binding.intent.venue_quantity_step == active_epoch.venue_rules.step_size
        for binding in result.intents
    )


def test_online_decision_rejects_request_epoch_different_from_explicit_active_epoch() -> None:
    seed = runtime_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    active_epoch = replace(
        seed.active_epoch,
        venue_rules=replace(
            seed.active_epoch.venue_rules,
            observed_at=DomainTime(
                seed.active_epoch.venue_rules.observed_at.value + timedelta(seconds=1)
            ),
        ),
    )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=_context(seed, profile, allocation_id),
        request=_request(seed, allocation_id),
        correlation_id=content_identity("ticket108-online-correlation/v1", "epoch-mismatch"),
        active_epoch=active_epoch,
    )

    assert result.refusal_reason == "online_active_epoch_mismatch"
    assert result.intents == ()
    assert result.epoch_identity == active_epoch.epoch_id


def test_online_decision_refuses_missing_correlation_id() -> None:
    seed = runtime_seed()
    configuration = seed.active_epoch.configuration
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=_context(seed, profile, allocation_id),
        request=_request(seed, allocation_id),
        correlation_id=None,
    )

    assert result.decision.refusal_reason is None
    assert result.refusal_reason == "online_correlation_identity_required"
    assert result.intents == ()


@pytest.mark.parametrize("mismatch", ["schema", "safety"])
def test_online_decision_requires_seed_bound_v2_safety(mismatch: str) -> None:
    seed = runtime_seed()
    configuration = seed.active_epoch.configuration
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    request = _request(seed, allocation_id)
    if mismatch == "schema":
        request = replace(
            request,
            schema_version="order-decision-input/v1",
            safety_evaluation=None,
        )
        expected = "online_safety_evaluation_required"
    else:
        request = replace(
            request,
            safety_evaluation=replace(
                seed.safety,
                input_fingerprint=content_identity("ticket108-online-safety/v1", "other"),
            ),
        )
        expected = "online_safety_evaluation_mismatch"

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=_context(seed, profile, allocation_id),
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "initial"),
    )

    assert result.refusal_reason == expected
    assert result.intents == ()


def test_fill_decision_matches_direct_exact_producer_and_preserves_refusal() -> None:
    seed = runtime_seed()
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    request = _request(seed, allocation_id)
    request = replace(
        request,
        cause=replace(
            request.cause,
            kind=DecisionKind.FILL,
            fill_id=content_identity("ticket108-online-fill/v1", "missing"),
        ),
    )
    context = _context(seed, profile, allocation_id)
    direct = decide_fill_reaction(request)
    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "fill"),
    )

    assert direct.refusal_reason == "fill_decision_transition_evidence_required"
    assert result.decision.decision_id == direct.decision_id
    assert result.decision.intents == direct.intents
    assert result.refusal_reason == direct.refusal_reason
    assert result.intents == ()
    with pytest.raises(ValueError, match="refused"):
        to_managed_command_intents(result)


def test_full_cycle_replacement_order_maps_with_provenance() -> None:
    from gridlab.canonical.order_decisions import ExactOrderIntent
    from gridlab.runtime.online_decisions import _map_intent

    seed = runtime_seed()
    configuration = seed.active_epoch.configuration
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    base = decide_initial_orders(_request(seed, allocation_id)).intents[0]
    original_order_id = content_identity("ticket108-online-origin-order/v1", "one")
    lot_id = content_identity("ticket108-online-lot/v1", "one")
    obligation_id = content_identity("ticket108-online-obligation/v1", "one")
    cycle_id = content_identity("ticket108-online-cycle/v1", "one")
    replacement = ExactOrderIntent(
        schema_version=base.schema_version,
        strategy_intent_id=content_identity("ticket108-online-replacement/v1", "one"),
        run_id=base.run_id,
        allocation_id=base.allocation_id,
        epoch_id=base.epoch_id,
        rung_id=base.rung_id,
        paired_rung_id=base.paired_rung_id,
        role="replacement_buy",
        side="BUY",
        price=base.price,
        paired_price=base.paired_price,
        base_quantity=base.base_quantity,
        fixed_quote_principal=base.fixed_quote_principal,
        fee_asset=base.fee_asset,
        fee_quantity=base.fee_quantity,
        net_base_quantity=base.net_base_quantity,
        venue_rules_id=base.venue_rules_id,
        fee_policy_id=base.fee_policy_id,
        cause_id=base.cause_id,
        origin_order_id=original_order_id,
        lot_id=lot_id,
        paired_obligation_id=obligation_id,
        cycle_id=cycle_id,
    )

    mapped = _map_intent(
        replacement,
        context=context,
        quantity_step=seed.active_epoch.venue_rules.step_size,
        correlation_id=content_identity("ticket108-online-correlation/v1", "cycle"),
    )

    assert mapped.intent.role == "origin_buy"
    assert mapped.intent.origin_order_id == original_order_id
    assert mapped.intent.inventory_lot_id == lot_id
    assert mapped.intent.paired_obligation_id == obligation_id
    assert mapped.intent.paired_cycle_id == cycle_id


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ("run", "online_run_identity_mismatch"),
        ("epoch", "online_active_epoch_mismatch"),
        ("configuration", "online_profile_configuration_identity_mismatch"),
        ("allocation", "online_allocation_identity_mismatch"),
    ],
)
def test_online_decision_fails_closed_on_context_binding_mismatch(binding, expected) -> None:
    seed = runtime_seed()
    configuration = seed.active_epoch.configuration
    profile = replace(
        engineering_profile(),
        strategy_configuration_identity=configuration.configuration_id,
    )
    allocation_id = content_identity("ticket108-online-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    request = _request(seed, allocation_id)
    if binding == "run":
        context = replace(
            context,
            run_id=content_identity("ticket108-online-run/v1", "other"),
        )
    elif binding == "epoch":
        request = replace(request, epoch=replace(request.epoch, predecessor_epoch_id="wrong"))
    elif binding == "configuration":
        context = replace(
            context,
            strategy_configuration_identity=content_identity("ticket108-online-config/v1", "other"),
        )
    else:
        context = replace(
            context,
            allocation_id=content_identity("ticket108-online-allocation/v1", "other"),
        )

    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("ticket108-online-correlation/v1", "initial"),
    )

    assert result.refusal_reason == expected
    assert result.intents == ()
