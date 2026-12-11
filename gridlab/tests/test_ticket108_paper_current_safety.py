from __future__ import annotations

import pytest
from dataclasses import replace
from datetime import timedelta
import hashlib
import json

from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import ExactOrderIntent, _strategy_intent_id
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import (
    EvidenceClass,
    EvidenceCondition,
    EngineeringPaperLocalExecutionEvidenceV1,
    FreshnessEvidence,
    LifecycleFacts,
    RangeCondition,
    SafetyRecoveryFacts,
    SafetyPosture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.online_decisions import decide_online_orders
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_current_safety import (
    PaperCurrentSafetyInputsV2,
    build_paper_current_safety_bundle,
)
from gridlab.runtime.binance_safety_source import (
    BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.paper_capital import (
    build_paper_capital_commitment_facts,
    current_paper_capital_source_identity,
)
from gridlab.runtime.paper_safety_inputs import (
    PaperMarketBindingV1,
)
from gridlab.runtime.paper_launch import _market_policy
from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from test_ticket108_online_decisions import (
    _context,
    _paper_safety,
    _paper_seed,
    _request,
)
from test_ticket21_online_runtime import engineering_profile
from test_ticket108_paper_safety_inputs import _baselines, _cost_policy
from test_ticket108_paper_clock_venue import NOW


def _current_safety_inputs(**overrides) -> PaperCurrentSafetyInputsV2:
    seed = _paper_seed()
    profile = replace(
        engineering_profile(
            simulator_identity=content_identity("current-safety-simulator/v1", "sim")
        ),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
        market_data_policy_identity=_market_policy().identity,
    )
    allocation_id = content_identity("current-safety-allocation/v1", seed.run_id)
    context = _context(seed, profile, allocation_id)
    allocation = AllocationProjection.initial(seed.run_id, allocation_id)
    allocation = apply_posting_batch(
        allocation,
        allocation_funding_batch(
            run_id=seed.run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=seed.active_epoch.epoch_id,
            source_event_id=content_identity("current-safety-funding/v1", "funded"),
            event_time=NOW,
            processing_position=1,
            assets={
                context.base_asset: ExactDecimal.parse("0.5", kind="native_asset_quantity"),
                context.quote_asset: ExactDecimal.parse("1000", kind="native_asset_quantity"),
            },
            inventory_assets={context.base_asset},
        ),
    )
    initial_source_identity = content_identity("current-safety-capital-source/v1", "commitment")
    source_identity = current_paper_capital_source_identity(
        initial_source_identity=initial_source_identity,
        initial_source_value=ExactDecimal.parse("100", kind="quote_quantity"),
        allocation_fingerprint=allocation.fingerprint,
        current_quote_commitment=ExactDecimal.parse("100", kind="quote_quantity"),
    )
    capital = build_paper_capital_commitment_facts(
        allocation=allocation,
        expected_run_id=seed.run_id,
        expected_allocation_id=allocation_id,
        epoch_id=seed.active_epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        capital_envelope=ExactDecimal.parse("250", kind="quote_quantity"),
        still_effective_quote_commitment=ExactDecimal.parse("100", kind="quote_quantity"),
        still_effective_quote_commitment_source_identity=source_identity,
        fee_reserve=ExactDecimal.parse("5", kind="quote_quantity"),
        projected_obligation_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        projected_terminal_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        authenticated_order_limit=10,
        foreign_open_orders=0,
        transition_active=False,
        bootstrap_active=False,
        transition_bootstrap_inventory=ExactDecimal.parse("0", kind="base_quantity"),
        proposed_maximum_inventory=ExactDecimal.parse("0.5", kind="base_quantity"),
        maximum_planned_inventory=ExactDecimal.parse("0.6", kind="base_quantity"),
        pending_buy_decisions=(),
    )
    capital_policy = PaperCapitalSafetyPolicy(
        run_id=seed.run_id,
        allocation_id=allocation_id,
        epoch_id=seed.active_epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        source_commitment_identity=initial_source_identity,
        source_commitment_value=ExactDecimal.parse("100", kind="quote_quantity"),
        capital_envelope=ExactDecimal.parse("250", kind="quote_quantity"),
        fee_reserve=ExactDecimal.parse("5", kind="quote_quantity"),
        projected_obligation_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        projected_terminal_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        proposed_maximum_inventory=ExactDecimal.parse("0.5", kind="base_quantity"),
        maximum_planned_inventory=ExactDecimal.parse("0.6", kind="base_quantity"),
        simulator_policy_identity=profile.simulator_identity,
        local_simulator_max_order_count=10,
    )
    market_generation = content_identity("current-safety-market-generation/v1", "generation")
    depth_generation = content_identity("current-safety-depth-generation/v1", "depth")
    market_binding = PaperMarketBindingV1(
        schema_version="engineering-paper-market-binding/v1",
        symbol=context.symbol,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        market_policy_identity=profile.market_data_policy_identity,
        market_generation_identity=market_generation,
        depth_generation_identity=depth_generation,
    )
    depth = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:{context.symbol}:{depth_generation}:11",
        source_sequence_scope=f"depth-derived:{depth_generation}",
        source_sequence=11,
        symbol=context.symbol,
        depth_generation_identity=depth_generation,
        transport_generation_identity=market_generation,
        snapshot_identity=content_identity("current-safety-depth-snapshot/v1", "snapshot"),
        snapshot_last_update_id=10,
        snapshot_limit=2,
        first_update_id=10,
        final_update_id=11,
        event_time=DomainTime(NOW.value - timedelta(seconds=1)),
        received_time=DomainTime(NOW.value - timedelta(milliseconds=500)),
        bid_price="99.00",
        bid_quantity="0.5",
        ask_price="101.00",
        ask_quantity="0.5",
        bid_coverage_bound="90.00",
        ask_coverage_bound="110.00",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity="a" * 64,
    )
    source_policy = BinanceSafetySourcePolicyV1(
        timeout_seconds=1.0,
        max_response_bytes=4096,
        max_clock_skew=timedelta(seconds=5),
        max_observation_age=timedelta(seconds=5),
    )
    request_at = DomainTime(NOW.value - timedelta(milliseconds=200))
    received_at = DomainTime(NOW.value - timedelta(milliseconds=100))
    server_at = DomainTime(NOW.value - timedelta(milliseconds=150))
    server_payload = json.dumps({"serverTime": int(server_at.value.timestamp() * 1000)}).encode()
    server_time = BinanceServerTimeEvidenceV1(
        policy_identity=source_policy.identity,
        endpoint=BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
        request_started_at=request_at,
        received_at=received_at,
        server_time=server_at,
        raw_payload=server_payload,
        payload_sha256=hashlib.sha256(server_payload).hexdigest(),
    )
    rules = seed.active_epoch.venue_rules
    exchange_payload = json.dumps(
        {
            "symbols": [
                {
                    "symbol": context.symbol,
                    "status": rules.symbol_status,
                    "baseAsset": context.base_asset,
                    "quoteAsset": context.quote_asset,
                    "isSpotTradingAllowed": rules.spot_trading_allowed,
                    "orderTypes": ["LIMIT"]
                    + (["LIMIT_MAKER"] if rules.limit_maker_supported else []),
                    "filters": [
                        {
                            "filterType": "PRICE_FILTER",
                            "tickSize": format(rules.tick_size.decimal, "f"),
                            "minPrice": format(rules.minimum_price.decimal, "f"),
                            "maxPrice": format(rules.maximum_price.decimal, "f")
                            if rules.maximum_price
                            else "0.00",
                        },
                        {
                            "filterType": "LOT_SIZE",
                            "stepSize": format(rules.step_size.decimal, "f"),
                            "minQty": format(rules.minimum_quantity.decimal, "f"),
                            "maxQty": format(rules.maximum_quantity.decimal, "f")
                            if rules.maximum_quantity
                            else "0.000",
                        },
                        {
                            "filterType": "MIN_NOTIONAL",
                            "minNotional": format(rules.minimum_notional.decimal, "f"),
                        },
                    ],
                }
            ]
        },
        separators=(",", ":"),
    ).encode()
    exchange_info = BinanceExchangeInfoEvidenceV1(
        policy_identity=source_policy.identity,
        endpoint=(f"https://data-api.binance.vision/api/v3/exchangeInfo?symbol={context.symbol}"),
        symbol=context.symbol,
        received_at=received_at,
        raw_payload=exchange_payload,
        payload_sha256=hashlib.sha256(exchange_payload).hexdigest(),
        symbol_status=rules.symbol_status,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        filter_types=("PRICE_FILTER", "LOT_SIZE", "MIN_NOTIONAL"),
    )
    snapshot_fingerprint = content_identity("current-safety-paper-snapshot/v1", "snapshot")
    journal_position = 4
    execution = EngineeringPaperLocalExecutionEvidenceV1(
        schema_version="engineering-paper-local-execution-evidence/v1",
        run_context_fingerprint=context.identity,
        profile_fingerprint=profile.profile_identity,
        policy_fingerprint=profile.simulator_identity,
        allocation_fingerprint=allocation.fingerprint,
        allocation_processing_position=allocation.processing_position,
        runtime_journal_position=journal_position,
        paper_snapshot_fingerprint=snapshot_fingerprint,
        accepted_order_ids=(),
        outcome_unknown_ids=(),
        market_policy_fingerprint=market_binding.market_policy_identity,
        market_generation=market_generation,
        observed_at=DomainTime(NOW.value - timedelta(seconds=1)),
        committed_at=DomainTime(NOW.value - timedelta(milliseconds=50)),
        max_age=timedelta(minutes=5),
        freshness=EvidenceCondition.HEALTHY,
    )
    inputs = PaperCurrentSafetyInputsV2(
        schema_version="engineering-paper-current-safety-inputs/v2",
        decision_time=NOW,
        allocation=allocation,
        active_epoch=seed.active_epoch,
        run_context=context,
        profile=profile,
        capital_policy=capital_policy,
        capital_evidence=capital,
        pending_buy_decisions=(),
        market_binding=market_binding,
        market_data_policy=_market_policy(),
        depth_observation=depth,
        loss_baselines=_baselines(),
        liquidation_cost_policy=_cost_policy(),
        maximum_valuation_age_seconds=5,
        server_time_evidence=server_time,
        exchange_info_evidence=exchange_info,
        clock_policy=source_policy,
        scheduling_delay=ExactDecimal.parse("0.025", kind="duration_seconds"),
        execution_evidence=execution,
        run_context_fingerprint=context.identity,
        profile_fingerprint=profile.profile_identity,
        paper_snapshot_fingerprint=snapshot_fingerprint,
        runtime_journal_position=journal_position,
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=seed.active_epoch.decision.state,
            epoch_transition_state="IDLE",
            runtime_lifecycle="OPERATING",
            reconciliation_state="RECONCILED",
        ),
        recovery=SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=False,
            frozen_recovery_approved=False,
        ),
        range_condition=RangeCondition.IN_RANGE,
        recovery_obligations=(),
        other_freshness=(
            FreshnessEvidence(
                schema_version="freshness-evidence/v1",
                evidence_class=EvidenceClass.STRATEGY_INPUT,
                condition=EvidenceCondition.HEALTHY,
                observed_at=DomainTime(NOW.value - timedelta(seconds=1)),
                evidence_id=content_identity("current-safety-strategy-freshness/v1", "fresh"),
            ),
            FreshnessEvidence(
                schema_version="freshness-evidence/v1",
                evidence_class=EvidenceClass.CONTROL_PATH,
                condition=EvidenceCondition.HEALTHY,
                observed_at=DomainTime(NOW.value - timedelta(seconds=1)),
                evidence_id=content_identity("current-safety-control-freshness/v1", "fresh"),
            ),
        ),
        prior_global_stop_latched=False,
    )
    return replace(inputs, **overrides) if overrides else inputs


def test_current_paper_safety_refuses_missing_typed_persisted_inputs() -> None:
    with pytest.raises(TypeError, match="typed persisted inputs"):
        build_paper_current_safety_bundle(None)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="typed allocation projection"):
        PaperCurrentSafetyInputsV2(
            schema_version="engineering-paper-current-safety-inputs/v2",
            decision_time=None,  # type: ignore[arg-type]
            allocation=None,  # type: ignore[arg-type]
            active_epoch=None,  # type: ignore[arg-type]
            run_context=None,  # type: ignore[arg-type]
            profile=None,  # type: ignore[arg-type]
            run_context_fingerprint="sha256:" + "1" * 64,
            profile_fingerprint="sha256:" + "2" * 64,
            paper_snapshot_fingerprint="sha256:" + "3" * 64,
            runtime_journal_position=0,
            capital_policy=None,  # type: ignore[arg-type]
            capital_evidence=None,  # type: ignore[arg-type]
            market_binding=None,  # type: ignore[arg-type]
            market_data_policy=None,  # type: ignore[arg-type]
            depth_observation=None,  # type: ignore[arg-type]
            loss_baselines=None,  # type: ignore[arg-type]
            liquidation_cost_policy=None,  # type: ignore[arg-type]
            maximum_valuation_age_seconds=5,
            server_time_evidence=None,  # type: ignore[arg-type]
            exchange_info_evidence=None,  # type: ignore[arg-type]
            clock_policy=None,  # type: ignore[arg-type]
            scheduling_delay=None,  # type: ignore[arg-type]
            execution_evidence=None,  # type: ignore[arg-type]
            lifecycle=None,  # type: ignore[arg-type]
            recovery=None,  # type: ignore[arg-type]
            range_condition=None,  # type: ignore[arg-type]
            recovery_obligations=(),
            other_freshness=(),
            prior_global_stop_latched=False,
        )


def test_current_paper_evaluation_binds_capital_policy_and_v3_simulator_identity() -> None:
    seed = _paper_seed()
    profile = replace(
        engineering_profile(
            simulator_identity=content_identity("current-safety-simulator/v1", "sim")
        ),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = _context(seed, profile, "sha256:" + "a" * 64)
    request = _request(seed, context.allocation_id)
    safety = _paper_safety(seed, profile, context, request, journal_position=4)
    request = replace(request, schema_version="order-decision-input/v3", safety_evaluation=safety)
    policy = PaperCapitalSafetyPolicy(
        run_id=seed.run_id,
        allocation_id=context.allocation_id,
        epoch_id=seed.active_epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        source_commitment_identity=content_identity("current-safety-source/v1", "source"),
        source_commitment_value=ExactDecimal.parse("250", kind="quote_quantity"),
        capital_envelope=ExactDecimal.parse("250", kind="quote_quantity"),
        fee_reserve=ExactDecimal.parse("5", kind="quote_quantity"),
        projected_obligation_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        projected_terminal_fees=ExactDecimal.parse("1", kind="quote_quantity"),
        proposed_maximum_inventory=ExactDecimal.parse("0.5", kind="base_quantity"),
        maximum_planned_inventory=ExactDecimal.parse("0.6", kind="base_quantity"),
        simulator_policy_identity=profile.simulator_identity,
        local_simulator_max_order_count=10,
    )

    assert policy.identity != policy.simulator_policy_identity
    assert safety.execution_evidence.policy_fingerprint == policy.simulator_policy_identity
    result = decide_online_orders(
        seed=seed,
        profile=profile,
        run_context=context,
        request=request,
        correlation_id=content_identity("current-safety-correlation/v1", "test"),
        decision_time=safety.paper_decision_time,
        journal_position=4,
    )

    assert result.refusal_reason is None
    assert result.intents


def test_current_safety_builder_returns_source_bound_normal_evaluation() -> None:
    inputs = _current_safety_inputs()

    bundle = build_paper_current_safety_bundle(inputs)

    assert bundle.schema_version == "engineering-paper-current-safety-bundle/v1"
    assert bundle.input_identity == content_identity(
        "engineering-paper-current-safety-input-identity/v2", inputs
    )
    assert bundle.capital_evidence == inputs.capital_evidence
    assert bundle.execution_evidence == inputs.execution_evidence
    assert bundle.valuation_evidence.allocation_fingerprint == inputs.allocation.fingerprint
    assert (
        bundle.valuation_evidence.depth_observation_identity
        == inputs.depth_observation.content_identity
    )
    assert bundle.safety.execution_evidence == inputs.execution_evidence
    assert bundle.safety.paper_decision_time == inputs.decision_time
    assert bundle.safety.paper_posture is SafetyPosture.NORMAL
    assert bundle.safety.paper_placement_allowed is True
    private_stream = next(
        item
        for item in bundle.safety.paper_freshness
        if item.evidence_class is EvidenceClass.PRIVATE_STREAM
    )
    assert private_stream.condition is EvidenceCondition.MISSING


def test_current_safety_accepts_source_time_ahead_of_receipt_within_bound() -> None:
    inputs = _current_safety_inputs()
    depth = replace(
        inputs.depth_observation,
        event_time=DomainTime(NOW.value + timedelta(milliseconds=200)),
        received_time=DomainTime(NOW.value + timedelta(milliseconds=100)),
    )

    bundle = build_paper_current_safety_bundle(
        replace(
            inputs,
            depth_observation=depth,
            decision_time=DomainTime(NOW.value + timedelta(milliseconds=150)),
        )
    )

    assert bundle.valuation_evidence.observed_at == depth.event_time
    assert bundle.valuation_evidence.received_at == depth.received_time
    assert bundle.valuation_evidence.maximum_future_skew == timedelta(seconds=1.5)


def test_current_safety_rejects_source_time_beyond_bound() -> None:
    inputs = _current_safety_inputs()
    depth = replace(
        inputs.depth_observation,
        event_time=DomainTime(NOW.value + timedelta(milliseconds=1700)),
        received_time=DomainTime(NOW.value + timedelta(milliseconds=100)),
    )

    with pytest.raises(ValueError, match="future skew"):
        build_paper_current_safety_bundle(
            replace(
                inputs,
                depth_observation=depth,
                decision_time=DomainTime(NOW.value + timedelta(milliseconds=200)),
            )
        )


def _pending_buy_intent(inputs: PaperCurrentSafetyInputsV2) -> ExactOrderIntent:
    intent = ExactOrderIntent(
        schema_version="exact-order-intent/v1",
        strategy_intent_id="sha256:" + "0" * 64,
        run_id=inputs.allocation.run_id,
        allocation_id=inputs.allocation.allocation_id,
        epoch_id=inputs.active_epoch.epoch_id,
        rung_id="pending-rung",
        paired_rung_id="paired-rung",
        role="initial_buy",
        side="BUY",
        price=ExactDecimal.parse("100", kind="price"),
        paired_price=ExactDecimal.parse("110", kind="price"),
        base_quantity=ExactDecimal.parse("0.1", kind="base_quantity"),
        fixed_quote_principal=ExactDecimal.parse("10", kind="quote_quantity"),
        fee_asset=None,
        fee_quantity=None,
        net_base_quantity=None,
        venue_rules_id=inputs.active_epoch.venue_rules.evidence_id,
        fee_policy_id=content_identity("current-safety-fee-policy/v1", "policy"),
        cause_id=content_identity("current-safety-pending-buy-cause/v1", "cause"),
    )
    return replace(intent, strategy_intent_id=_strategy_intent_id(intent))


def test_current_safety_recomputes_capital_with_current_pending_buy_intents() -> None:
    inputs = _current_safety_inputs()
    pending = (_pending_buy_intent(inputs),)
    facts = build_paper_capital_commitment_facts(
        allocation=inputs.allocation,
        expected_run_id=inputs.allocation.run_id,
        expected_allocation_id=inputs.allocation.allocation_id,
        epoch_id=inputs.active_epoch.epoch_id,
        base_asset=inputs.run_context.base_asset,
        quote_asset=inputs.run_context.quote_asset,
        capital_envelope=inputs.capital_policy.capital_envelope,
        still_effective_quote_commitment=inputs.capital_evidence.source_quote_commitment,
        still_effective_quote_commitment_source_identity=inputs.capital_evidence.source_identity,
        fee_reserve=inputs.capital_policy.fee_reserve,
        projected_obligation_fees=inputs.capital_policy.projected_obligation_fees,
        projected_terminal_fees=inputs.capital_policy.projected_terminal_fees,
        authenticated_order_limit=inputs.capital_policy.local_simulator_max_order_count,
        foreign_open_orders=0,
        transition_active=False,
        bootstrap_active=False,
        transition_bootstrap_inventory=ExactDecimal.parse("0", kind="base_quantity"),
        proposed_maximum_inventory=inputs.capital_policy.proposed_maximum_inventory,
        maximum_planned_inventory=inputs.capital_policy.maximum_planned_inventory,
        pending_buy_decisions=pending,
    )
    capital = replace(inputs.capital_evidence, capital_facts=facts.capital_facts)

    bundle = build_paper_current_safety_bundle(
        replace(inputs, capital_evidence=capital, pending_buy_decisions=pending)
    )

    assert bundle.capital_evidence.capital_facts == facts.capital_facts


def test_current_safety_rejects_pending_buy_mismatch_and_changed_current_holdings() -> None:
    inputs = _current_safety_inputs()
    pending = (_pending_buy_intent(inputs),)
    with pytest.raises(ValueError, match="canonical allocation projection"):
        build_paper_current_safety_bundle(replace(inputs, pending_buy_decisions=pending))

    changed_balances = tuple(
        replace(balance, quantity=ExactDecimal.parse("0.6", kind="native_asset_quantity"))
        if balance.native_asset == inputs.run_context.base_asset
        and balance.account is Account.INVENTORY
        else balance
        for balance in inputs.allocation.balances
    )
    changed_allocation = replace(inputs.allocation, balances=changed_balances)
    with pytest.raises(ValueError, match="stale for the current allocation projection"):
        build_paper_current_safety_bundle(replace(inputs, allocation=changed_allocation))


def test_current_safety_input_identity_covers_every_field_and_hashes_source_payloads() -> None:
    inputs = _current_safety_inputs()
    payload = inputs.identity_payload()
    identity = content_identity("engineering-paper-current-safety-input-identity/v2", inputs)

    assert set(payload) == set(PaperCurrentSafetyInputsV2.__dataclass_fields__)
    assert payload["server_time_evidence"] == inputs.server_time_evidence.identity
    assert payload["exchange_info_evidence"] == inputs.exchange_info_evidence.identity
    assert identity == content_identity(
        "engineering-paper-current-safety-input-identity/v2", payload
    )
    for field_name in payload:
        changed = dict(payload)
        changed[field_name] = content_identity("current-safety-input-change/v2", field_name)
        assert (
            content_identity("engineering-paper-current-safety-input-identity/v2", changed)
            != identity
        )


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        (
            "allocation",
            lambda value: replace(value, allocation_id=content_identity("other-allocation", "id")),
            "run context does not match",
        ),
        (
            "profile",
            lambda value: replace(
                value,
                simulator_identity=content_identity("other-simulator", "id"),
            ),
            "does not bind the supplied Paper profile",
        ),
        (
            "capital_policy",
            lambda value: replace(
                value,
                simulator_policy_identity=content_identity("other-simulator-policy", "id"),
            ),
            "simulator identity differs",
        ),
        (
            "depth_observation",
            lambda value: replace(
                value,
                transport_generation_identity=content_identity("other-market-generation", "id"),
            ),
            "market generation",
        ),
    ],
)
def test_current_safety_builder_rejects_allocation_profile_policy_and_generation_mismatches(
    field, replacement, message
) -> None:
    inputs = _current_safety_inputs()
    changed = replacement(getattr(inputs, field))

    with pytest.raises(ValueError, match=message):
        build_paper_current_safety_bundle(replace(inputs, **{field: changed}))


def test_current_safety_builder_rejects_stale_depth_valuation() -> None:
    inputs = _current_safety_inputs()
    stale_depth = replace(
        inputs.depth_observation,
        event_time=DomainTime(inputs.decision_time.value - timedelta(seconds=10)),
        received_time=DomainTime(inputs.decision_time.value - timedelta(seconds=9)),
    )

    with pytest.raises(ValueError, match="stale"):
        build_paper_current_safety_bundle(replace(inputs, depth_observation=stale_depth))


def test_paper_safety_requires_explicit_missing_control_path_evidence() -> None:
    inputs = _current_safety_inputs()
    without_control = replace(
        inputs,
        other_freshness=tuple(
            item
            for item in inputs.other_freshness
            if item.evidence_class is not EvidenceClass.CONTROL_PATH
        ),
    )

    with pytest.raises(ValueError, match="exactly one CONTROL_PATH"):
        build_paper_current_safety_bundle(without_control)


def test_paper_safety_ignores_caller_asserted_control_path_health() -> None:
    inputs = _current_safety_inputs()
    control = next(
        item for item in inputs.other_freshness if item.evidence_class is EvidenceClass.CONTROL_PATH
    )
    asserted_unhealthy_control = replace(
        inputs,
        other_freshness=tuple(
            replace(item, condition=EvidenceCondition.UNAVAILABLE)
            if item.evidence_class is EvidenceClass.CONTROL_PATH
            else item
            for item in inputs.other_freshness
        ),
    )

    bundle = build_paper_current_safety_bundle(asserted_unhealthy_control)

    assert control.condition is EvidenceCondition.HEALTHY
    assert bundle.safety.paper_posture is SafetyPosture.NORMAL
    assert "authenticated_control_path_unavailable" not in bundle.safety.paper_reason_codes


def test_paper_safety_freezes_for_stale_or_unknown_local_execution_evidence() -> None:
    inputs = _current_safety_inputs()
    stale = replace(
        inputs,
        execution_evidence=replace(
            inputs.execution_evidence,
            observed_at=DomainTime(inputs.decision_time.value - timedelta(minutes=10)),
            max_age=timedelta(seconds=5),
        ),
    )
    stale_bundle = build_paper_current_safety_bundle(stale)
    assert stale_bundle.safety.paper_posture is SafetyPosture.FROZEN
    assert "paper_local_execution_state_unhealthy" in stale_bundle.safety.paper_reason_codes

    unknown = replace(
        inputs,
        execution_evidence=replace(
            inputs.execution_evidence,
            outcome_unknown_ids=(content_identity("unknown-paper-order/v1", "order"),),
        ),
    )
    unknown_bundle = build_paper_current_safety_bundle(unknown)
    assert unknown_bundle.safety.paper_posture is SafetyPosture.FROZEN
    assert "paper_local_execution_state_unhealthy" in unknown_bundle.safety.paper_reason_codes


def test_paper_safety_rejects_mismatched_local_execution_evidence() -> None:
    inputs = _current_safety_inputs()
    mismatched = replace(
        inputs,
        execution_evidence=replace(
            inputs.execution_evidence,
            paper_snapshot_fingerprint=content_identity("other-paper-snapshot/v1", "snapshot"),
        ),
    )

    with pytest.raises(ValueError, match="stale for the current persisted run state"):
        build_paper_current_safety_bundle(mismatched)

    with pytest.raises(TypeError, match="typed execution evidence"):
        replace(inputs, execution_evidence=None)
