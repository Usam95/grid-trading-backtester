from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.api.canonical_translation import characterize_legacy_backtest
from gridlab.canonical.adaptation import AdaptationState, EvidenceQuality, PriorDecisionEvidence
from gridlab.canonical.epoch_transition import (
    EpochTransitionFacts,
    FakeTransitionRuntime,
    LateFillPosting,
    ManagedOrderState,
    OldEpochOrder,
    TransitionGate,
    TransitionGateOutcome,
    TransitionCrashBoundary,
    TransitionPhase,
    TransitionProgressStep,
    TransitionStepStatus,
    evaluate_epoch_transition,
    evaluate_flat_transition,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence, PlanAdmissionContext
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.safety import (
    CapitalCommitmentFacts,
    ClockEvidence,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    LossFacts,
    RangeCondition,
    SafetyRecoveryFacts,
    SymbolCondition,
    VenueConditionEvidence,
    evaluate_safety_posture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.transition_journal import SQLiteTransitionJournal


UTC = timezone.utc
BOUNDARY = datetime(2025, 1, 2, 8, 0, tzinfo=UTC)


def exact(value: str, kind: str = "quote_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def active_fixture():
    return characterize_legacy_backtest(
        symbol="BTCEUR",
        decision_time=DomainTime(datetime(2025, 1, 2, 0, 0, tzinfo=UTC)),
        quality=EvidenceQuality.ADMITTED,
    )


def safety() -> object:
    decision_time = DomainTime(BOUNDARY)
    freshness = tuple(
        FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=evidence_class,
            condition=EvidenceCondition.HEALTHY,
            observed_at=DomainTime(BOUNDARY - timedelta(seconds=1)),
            evidence_id=f"sha256:{evidence_class.value[0].lower() * 64}",
        )
        for evidence_class in EvidenceClass
    )
    return evaluate_safety_posture(
        decision_time=decision_time,
        capital=CapitalCommitmentFacts(
            schema_version="capital-commitment-facts/v1",
            allocation_fingerprint="sha256:" + "1" * 64,
            epoch_id="sha256:" + "2" * 64,
            capital_envelope=exact("250"),
            committed_principal=exact("40"),
            fee_reserve=exact("5"),
            projected_obligation_fees=exact("1"),
            projected_terminal_fees=exact("1"),
            exposure_increasing_buy_principals=(exact("20"),),
            effective_managed_orders=4,
            foreign_open_orders=0,
            authenticated_order_limit=100,
            current_inventory=exact("0.60000000", "base_quantity"),
            pending_buy_inventory=exact("0.00000000", "base_quantity"),
            transition_bootstrap_inventory=exact("0.00000000", "base_quantity"),
            proposed_maximum_inventory=exact("0.80000000", "base_quantity"),
            maximum_planned_inventory=exact("0.80000000", "base_quantity"),
        ),
        loss=LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=exact("250"),
            risk_day_baseline=exact("250"),
            run_high_water_mark=exact("250"),
            conservative_liquidation_equity=exact("249"),
            prior_daily_loss_latched=False,
            prior_run_drawdown_latched=False,
            guardrail_recovery_approved=False,
            global_stop_latched=False,
        ),
        freshness=freshness,
        clock=ClockEvidence(
            schema_version="clock-evidence/v1",
            condition=EvidenceCondition.HEALTHY,
            request_sent_at=DomainTime(BOUNDARY - timedelta(milliseconds=100)),
            response_received_at=decision_time,
            venue_time=DomainTime(BOUNDARY - timedelta(milliseconds=50)),
            scheduling_delay=exact("0.025000", "duration_seconds"),
            authenticated_timestamp_rejected=False,
            evidence_id="sha256:" + "c" * 64,
        ),
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=active_fixture().epoch.decision.state,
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
        venue=VenueConditionEvidence(
            schema_version="venue-condition-evidence/v1",
            condition=SymbolCondition.TRADING,
            observed_at=decision_time,
            evidence_id="sha256:" + "d" * 64,
            source="canonical-fixture",
            wind_down_deadline=None,
        ),
        prior_global_stop_latched=False,
    )


def inventory_basis() -> InventoryBasis:
    return InventoryBasis(
        basis_id="sha256:" + "3" * 64,
        source="canonical-reconciliation",
        base_asset="BTC",
        quantity=exact("0.60000000", "base_quantity"),
        authoritative=True,
        reconciled_at=DomainTime(BOUNDARY),
    )


def facts(**changes: object) -> EpochTransitionFacts:
    active = active_fixture()
    decision_time = DomainTime(BOUNDARY)
    observation = replace(
        active.observation,
        event_time=decision_time,
        window_start=DomainTime(BOUNDARY - timedelta(hours=24)),
        window_end=decision_time,
        volatility=ExactDecimal.parse("0.0300", kind="ratio"),
        prior_decision=PriorDecisionEvidence(
            state=active.epoch.decision.state,
            decision_id=active.epoch.decision.decision_id,
            decision_time=DomainTime(BOUNDARY - timedelta(hours=7)),
        ),
        confirmations=tuple(
            replace(
                confirmation,
                state=AdaptationState.RANGE_HIGH_VOLATILITY,
                decision_time=DomainTime(BOUNDARY - timedelta(minutes=3 - index)),
            )
            for index, confirmation in enumerate(active.observation.confirmations, start=1)
        ),
    )
    payload = {
        "schema_version": "epoch-transition-facts/v1",
        "decision_time": decision_time,
        "active_epoch": active.epoch,
        "active_epoch_started_at": DomainTime(BOUNDARY - timedelta(hours=8)),
        "last_transition_completed_at": DomainTime(BOUNDARY - timedelta(hours=12)),
        "transitions_in_current_day": 0,
        "observation": observation,
        "derivation_causation_id": active.event.event_id,
        "venue_rules": replace(
            active.epoch.venue_rules,
            observed_at=decision_time,
            foreign_open_orders=0,
        ),
        "bootstrap_evidence": BootstrapEvidence.incomplete(),
        "admission_context": PlanAdmissionContext(
            schema_version="plan-admission-context/v1",
            still_effective_quote_commitment=exact("40"),
            still_effective_inventory_commitment=exact("0.00000000", "base_quantity"),
            still_effective_order_count=2,
        ),
        "safety": safety(),
        "inventory_basis": inventory_basis(),
        "old_orders": (
            OldEpochOrder(
                order_id="sha256:" + "4" * 64,
                epoch_id=active.epoch.epoch_id,
                side="BUY",
                state=ManagedOrderState.CANCELLED,
                exposure_increasing=True,
                inventory_reducing=False,
                terminal_proven=True,
                outcome_unknown=False,
            ),
            OldEpochOrder(
                order_id="sha256:" + "5" * 64,
                epoch_id=active.epoch.epoch_id,
                side="SELL",
                state=ManagedOrderState.FILLED,
                exposure_increasing=False,
                inventory_reducing=True,
                terminal_proven=True,
                outcome_unknown=False,
            ),
        ),
        "late_fill_postings": (
            LateFillPosting(
                fill_id="sha256:" + "6" * 64,
                order_id="sha256:" + "5" * 64,
                original_epoch_id=active.epoch.epoch_id,
                posting_epoch_id=active.epoch.epoch_id,
            ),
        ),
        "request_submitted": True,
        "cancellation_submitted": True,
        "reconciliation_complete": True,
        "activation_committed": False,
        "replacement_order_ids": ("sha256:" + "7" * 64, "sha256:" + "8" * 64),
        "operator_preempted": False,
        "restart_boundaries": (
            TransitionCrashBoundary.CANCELLING,
            TransitionCrashBoundary.RECONCILING,
        ),
        "transition_requested_at": DomainTime(BOUNDARY - timedelta(minutes=5)),
    }
    payload.update(changes)
    return EpochTransitionFacts(**payload)


def _recenter_facts(price: str) -> EpochTransitionFacts:
    source = facts()
    plan = evaluate_epoch_transition(source).proposed_epoch.plan
    active = replace(source.active_epoch, schema_version="grid-plan-epoch/v2", plan=plan)
    closes = tuple(
        (DomainTime(BOUNDARY - timedelta(minutes=offset)), Decimal(price)) for offset in (1, 0)
    )
    observation = replace(
        source.observation,
        volatility=exact("0.010", "ratio"),
        reference_price=exact(price, "price"),
        prior_decision=replace(
            source.observation.prior_decision, decision_time=active.decision.decision_time
        ),
        confirmations=tuple(
            replace(c, decision_time=at, state=active.decision.state)
            for c, (at, _) in zip(source.observation.confirmations, closes, strict=True)
        ),
    )
    return replace(
        source,
        active_epoch=active,
        observation=observation,
        late_fill_postings=(),
        old_orders=tuple(replace(o, epoch_id=active.epoch_id) for o in source.old_orders),
        inventory_basis=replace(source.inventory_basis, quantity=exact("0", "base_quantity")),
        recenter_closes=closes,
    )


@pytest.mark.parametrize("price", ["100.10", "99.90"])
def test_same_regime_recenter_is_bounded_and_directional(price):
    source = _recenter_facts(price)
    legacy = replace(source, recenter_closes=())
    assert evaluate_epoch_transition(source) == evaluate_epoch_transition(legacy)
    assert (
        evaluate_flat_transition(legacy, available_quote=Decimal(500)).refusal_reason
        == "no_change_confirmed"
    )
    result = evaluate_flat_transition(source, available_quote=Decimal(500))
    assert result.refusal_reason is None
    assert result.proposed_epoch.plan.reference_price.decimal == Decimal(price)
    assert result.proposed_epoch.predecessor_epoch_id == source.active_epoch.epoch_id
    assert result.decision.state == source.active_epoch.decision.state
    assert result.gates[0].reason == (
        "recenter_confirmed_up" if Decimal(price) > 100 else "recenter_confirmed_down"
    )


def test_recenter_inclusive_exchange_closes_never_override_a_downtrend():
    source = _recenter_facts("99.80")
    closes = tuple(
        (DomainTime(at.value - timedelta(milliseconds=1)), price)
        for at, price in source.recenter_closes
    )
    observation = replace(
        source.observation,
        event_time=closes[-1][0],
        window_end=closes[-1][0],
        window_start=DomainTime(source.observation.window_start.value - timedelta(milliseconds=1)),
        confirmations=tuple(
            replace(c, decision_time=at)
            for c, (at, _) in zip(source.observation.confirmations, closes, strict=True)
        ),
    )
    admitted = replace(source, observation=observation, recenter_closes=closes)
    assert (
        evaluate_flat_transition(admitted, available_quote=Decimal(500)).proposed_epoch is not None
    )
    downtrend = replace(
        observation,
        trend=exact("-0.02", "ratio"),
        confirmations=tuple(
            replace(c, state=AdaptationState.TREND_DOWN) for c in observation.confirmations
        ),
    )
    refused = evaluate_flat_transition(
        replace(admitted, observation=downtrend), available_quote=Decimal(500)
    )
    assert refused.refusal_reason == "downtrend_recovery_only"
    assert refused.proposed_epoch is None


def test_recenter_requires_exact_fresh_matching_closed_minutes_and_existing_timing_gates():
    source = _recenter_facts("100.10")
    (first, high), (last, _) = source.recenter_closes
    for closes in (
        ((last, high),),
        ((first, Decimal("100.09999999")), (last, high)),
        ((first, Decimal("99.8")), (last, high)),
        ((first, high), (last, Decimal("100.11"))),
        ((last, high), (last, high)),
        ((first, high), (DomainTime(BOUNDARY + timedelta(minutes=1)), high)),
        ((DomainTime(BOUNDARY - timedelta(minutes=2)), high), (last, high)),
        ((first, Decimal("NaN")), (last, high)),
        ((first, Decimal("Infinity")), (last, high)),
    ):
        refused = evaluate_flat_transition(
            replace(source, recenter_closes=closes), available_quote=Decimal(500)
        )
        assert refused.refusal_reason == "no_change_confirmed"
        assert refused.proposed_epoch is None
    for change, reason in (
        (
            dict(active_epoch_started_at=DomainTime(BOUNDARY - timedelta(hours=1))),
            "minimum_residence_unsatisfied",
        ),
        (
            dict(last_transition_completed_at=DomainTime(BOUNDARY - timedelta(hours=1))),
            "transition_cooldown_unsatisfied",
        ),
        (dict(transitions_in_current_day=3), "transition_frequency_exceeded"),
        (dict(operator_preempted=True), "operator_preempted"),
        (dict(decision_time=DomainTime(BOUNDARY + timedelta(seconds=76))), "no_change_confirmed"),
        (
            dict(observation=replace(source.observation, complete=False)),
            "uncertain_transition_frozen",
        ),
    ):
        candidate = replace(source, **change)
        candidate = replace(
            candidate,
            inventory_basis=replace(
                candidate.inventory_basis, reconciled_at=candidate.decision_time
            ),
        )
        refused = evaluate_flat_transition(candidate, available_quote=Decimal(500))
        assert refused.refusal_reason == reason
        assert refused.proposed_epoch is None


def test_flat_transition_requires_reconciliation_and_a_funded_buy_only_plan() -> None:
    from decimal import Decimal
    from gridlab.canonical.epoch_transition import evaluate_flat_transition

    source = facts()
    plan = evaluate_epoch_transition(source).proposed_epoch.plan
    prior = replace(source.active_epoch, schema_version="grid-plan-epoch/v2", plan=plan)
    flat = replace(
        source,
        active_epoch=prior,
        late_fill_postings=(),
        old_orders=tuple(replace(order, epoch_id=prior.epoch_id) for order in source.old_orders),
        inventory_basis=replace(source.inventory_basis, quantity=exact("0", "base_quantity")),
    )
    result = evaluate_flat_transition(flat, available_quote=Decimal(500))
    assert result.proposed_epoch.predecessor_epoch_id == prior.epoch_id
    assert {order.role for order in result.proposed_epoch.plan.obligations} == {"BUY"}
    assert result.replacement_activation.bootstrap_obligation.gross_base_required.decimal == 0
    for invalid in (
        replace(flat, inventory_basis=source.inventory_basis),
        replace(flat, reconciliation_complete=False),
        replace(
            flat,
            inventory_basis=replace(flat.inventory_basis, authoritative=False, reconciled_at=None),
        ),
        replace(flat, old_orders=(replace(flat.old_orders[0], state=ManagedOrderState.OPEN),)),
        replace(flat, old_orders=flat.old_orders * 2),
    ):
        with pytest.raises(ValueError):
            evaluate_flat_transition(invalid, available_quote=Decimal(500))
    for amount in ("NaN", "Infinity", "0", "-1"):
        with pytest.raises(ValueError):
            evaluate_flat_transition(flat, available_quote=Decimal(amount))


def test_working_sell_requires_exact_reserved_custody_for_buy_only_successor() -> None:
    from decimal import Decimal
    from gridlab.canonical.epoch_transition import ReservedExit, evaluate_reserved_transition

    source = facts()
    plan = evaluate_epoch_transition(source).proposed_epoch.plan
    prior = replace(source.active_epoch, schema_version="grid-plan-epoch/v2", plan=plan)
    buy, sell = (replace(order, epoch_id=prior.epoch_id) for order in source.old_orders)
    working = replace(sell, terminal_proven=False, state=ManagedOrderState.OPEN)
    source = replace(
        source,
        old_orders=(buy, working),
        late_fill_postings=(),
        active_epoch=prior,
        inventory_basis=replace(source.inventory_basis, quantity=exact("0.001", "base_quantity")),
        admission_context=replace(
            source.admission_context,
            still_effective_inventory_commitment=exact("0.001", "base_quantity"),
        ),
    )
    proof = ReservedExit(
        sell.order_id,
        sell.epoch_id,
        "lot-1",
        "reservation-1",
        "BTC",
        Decimal("0.001"),
        Decimal("0.001"),
        Decimal("0.001"),
    )
    assert evaluate_epoch_transition(source).proposed_epoch is None
    same = _recenter_facts("105.00")
    recentered = evaluate_reserved_transition(
        replace(source, observation=same.observation, recenter_closes=same.recenter_closes),
        (proof,),
        available_quote=Decimal(500),
    )
    assert recentered.proposed_epoch is not None
    assert recentered.gates[0].reason == "recenter_confirmed_up"
    assert recentered.old_orders == source.old_orders
    excess = replace(
        source,
        admission_context=replace(
            source.admission_context,
            still_effective_inventory_commitment=exact("1.0", "base_quantity"),
        ),
    )
    assert evaluate_reserved_transition(
        excess, (proof,), available_quote=Decimal(500)
    ).refusal_reason
    source = replace(
        source, observation=replace(source.observation, reference_price=exact("105.00", "price"))
    )
    result = evaluate_reserved_transition(source, (proof,), available_quote=Decimal(500))
    assert result.proposed_epoch is not None
    assert {order.role for order in result.proposed_epoch.plan.obligations} == {"BUY"}
    assert result.proposed_epoch.plan.bootstrap_obligation.net_base_required.decimal == 0
    assert (
        result.proposed_epoch.plan.maximum_planned_inventory
        == result.replacement_activation.maximum_planned_inventory
    )
    with pytest.raises(ValueError):
        evaluate_reserved_transition(source, (proof,), available_quote=Decimal(0))
    with pytest.raises(ValueError):
        evaluate_reserved_transition(
            replace(source, inventory_basis=replace(source.inventory_basis, base_asset="ETH")),
            (replace(proof, asset="ETH"),),
            available_quote=Decimal(500),
        )
    assert result.old_orders == (buy, working)
    child = replace(prior, predecessor_epoch_id=prior.epoch_id)
    grandchild = replace(child, predecessor_epoch_id=child.epoch_id)
    carried = replace(
        source,
        active_epoch=grandchild,
        previous_epochs=(child, prior),
        old_orders=(replace(buy, epoch_id=grandchild.epoch_id), working),
    )
    repeated = evaluate_reserved_transition(carried, (proof,), available_quote=Decimal(500))
    assert repeated.proposed_epoch.predecessor_epoch_id == grandchild.epoch_id
    assert repeated.old_orders[-1].epoch_id == prior.epoch_id
    for chain in ((prior,), (prior, child), (child,), (child, prior, prior)):
        with pytest.raises(ValueError):
            replace(carried, previous_epochs=chain)
    with pytest.raises(ValueError):
        replace(carried, old_orders=(buy, working))
    with pytest.raises(ValueError):
        replace(
            carried,
            late_fill_postings=(
                LateFillPosting("sha256:" + "6" * 64, buy.order_id, prior.epoch_id, prior.epoch_id),
            ),
        )
    for invalid in (
        (),
        (proof, proof),
        (replace(proof, reserved=Decimal("0.0009")),),
        (replace(proof, lot_balance=Decimal("99")),),
        (replace(proof, lot_balance=Decimal("0.0009")),),
        (replace(proof, asset="ETH"),),
        (replace(proof, epoch_id="wrong"),),
    ):
        with pytest.raises(ValueError):
            evaluate_reserved_transition(source, invalid, available_quote=Decimal(500))
    with pytest.raises(ValueError):
        evaluate_reserved_transition(
            replace(
                source,
                old_orders=(
                    replace(buy, terminal_proven=False, state=ManagedOrderState.OPEN),
                    working,
                ),
            ),
            (proof,),
            available_quote=Decimal(500),
        )


def test_transition_progresses_through_guarded_bootstrap_without_old_new_overlap() -> None:
    evaluation = evaluate_epoch_transition(facts())

    assert evaluation.current_phase is TransitionPhase.BOOTSTRAPPING
    assert evaluation.refusal_reason is None
    assert evaluation.active_epoch_id == facts().active_epoch.epoch_id
    assert evaluation.proposed_epoch is not None
    assert evaluation.proposed_epoch.predecessor_epoch_id == evaluation.active_epoch_id
    assert evaluation.proposed_epoch_id == evaluation.proposed_epoch.epoch_id
    assert evaluation.permissions.placement_allowed is False
    assert evaluation.permissions.replacement_allowed is False
    assert evaluation.permissions.cancellation_allowed is True
    assert evaluation.permissions.reconciliation_allowed is True
    assert evaluation.permissions.inventory_reduction_allowed is True
    assert evaluation.replacement_activation is not None
    assert evaluation.replacement_activation.lifecycle.value == "BOOTSTRAPPING"
    assert (
        evaluation.replacement_activation.admission_context.still_effective_quote_commitment
        == exact("40")
    )
    assert all(
        posting.original_epoch_id == evaluation.active_epoch_id
        and posting.posting_epoch_id == evaluation.active_epoch_id
        for posting in evaluation.late_fill_postings
    )
    assert {step.phase: step.status for step in evaluation.progress}[
        TransitionPhase.OLD_EXPOSURE_BLOCKED
    ] is TransitionStepStatus.COMPLETED
    assert {step.phase: step.status for step in evaluation.progress}[
        TransitionPhase.BOOTSTRAPPING
    ] is TransitionStepStatus.CURRENT
    assert evaluation.crash_safe is False


@pytest.mark.parametrize(
    ("changes", "gate_name", "reason"),
    [
        (
            {"active_epoch_started_at": DomainTime(BOUNDARY - timedelta(hours=1))},
            "minimum_residence",
            "minimum_residence_unsatisfied",
        ),
        (
            {"last_transition_completed_at": DomainTime(BOUNDARY - timedelta(minutes=30))},
            "cooldown",
            "transition_cooldown_unsatisfied",
        ),
        (
            {"transitions_in_current_day": 3},
            "maximum_frequency",
            "transition_frequency_exceeded",
        ),
        (
            {"transition_requested_at": DomainTime(BOUNDARY - timedelta(minutes=11))},
            "expiry",
            "transition_expired",
        ),
    ],
)
def test_transition_records_exact_refusals_when_timing_gates_fail(
    changes: dict[str, object],
    gate_name: str,
    reason: str,
) -> None:
    evaluation = evaluate_epoch_transition(facts(**changes))

    assert evaluation.current_phase is TransitionPhase.ACTIVE
    assert evaluation.refusal_reason == reason
    assert next(gate for gate in evaluation.gates if gate.name == gate_name).reason == reason
    assert evaluation.proposed_epoch is None


@pytest.mark.parametrize(
    ("changes", "reason", "phase", "posture"),
    [
        (
            {
                "observation": replace(
                    facts().observation,
                    trend=ExactDecimal.parse("-0.0200", kind="ratio"),
                    volatility=ExactDecimal.parse("0.0100", kind="ratio"),
                    confirmations=tuple(
                        replace(
                            confirmation,
                            state=AdaptationState.TREND_DOWN,
                        )
                        for confirmation in facts().observation.confirmations
                    ),
                )
            },
            "downtrend_recovery_only",
            TransitionPhase.ACTIVE,
            "REDUCE_ONLY",
        ),
        (
            {
                "observation": replace(
                    facts().observation,
                    complete=False,
                    quality=EvidenceQuality.INCOMPLETE,
                )
            },
            "uncertain_transition_frozen",
            TransitionPhase.ACTIVE,
            "FROZEN",
        ),
    ],
)
def test_downtrend_and_uncertain_states_refuse_replacement_epochs(
    changes: dict[str, object],
    reason: str,
    phase: TransitionPhase,
    posture: str,
) -> None:
    evaluation = evaluate_epoch_transition(facts(**changes))

    assert evaluation.refusal_reason == reason
    assert evaluation.current_phase is phase
    assert evaluation.posture.value == posture
    assert evaluation.proposed_epoch is None


def test_unknown_cancel_outcomes_hold_transition_in_reconciling_fail_closed() -> None:
    evaluation = evaluate_epoch_transition(
        facts(
            old_orders=(
                OldEpochOrder(
                    order_id="sha256:" + "4" * 64,
                    epoch_id=facts().active_epoch.epoch_id,
                    side="BUY",
                    state=ManagedOrderState.UNKNOWN,
                    exposure_increasing=True,
                    inventory_reducing=False,
                    terminal_proven=False,
                    outcome_unknown=True,
                ),
            ),
            replacement_order_ids=(),
        )
    )

    assert evaluation.current_phase is TransitionPhase.RECONCILING
    assert evaluation.proposed_epoch is None
    assert evaluation.crash_safe is False
    assert evaluation.permissions.placement_allowed is False
    assert evaluation.permissions.replacement_allowed is False


def test_managed_identity_reuse_is_refused_before_replacement_activation() -> None:
    evaluation = evaluate_epoch_transition(facts(replacement_order_ids=("sha256:" + "4" * 64,)))

    assert evaluation.current_phase is TransitionPhase.ACTIVE
    assert evaluation.refusal_reason == "managed_identity_reuse_forbidden"
    assert evaluation.proposed_epoch is not None


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (
            lambda: TransitionGate("", TransitionGateOutcome.PASSED, "reason"),
            "canonical names and reasons",
        ),
        (
            lambda: TransitionProgressStep(
                TransitionPhase.ACTIVE, TransitionStepStatus.CURRENT, ""
            ),
            "require a reason",
        ),
        (
            lambda: OldEpochOrder(
                order_id="invalid",
                epoch_id="sha256:" + "1" * 64,
                side="BUY",
                state=ManagedOrderState.OPEN,
                exposure_increasing=True,
                inventory_reducing=False,
                terminal_proven=False,
                outcome_unknown=False,
            ),
            "deterministic identities",
        ),
        (
            lambda: OldEpochOrder(
                order_id="sha256:" + "1" * 64,
                epoch_id="sha256:" + "2" * 64,
                side="HOLD",
                state=ManagedOrderState.OPEN,
                exposure_increasing=True,
                inventory_reducing=False,
                terminal_proven=False,
                outcome_unknown=False,
            ),
            "must be BUY or SELL",
        ),
        (
            lambda: OldEpochOrder(
                order_id="sha256:" + "1" * 64,
                epoch_id="sha256:" + "2" * 64,
                side="BUY",
                state=ManagedOrderState.CANCELLED,
                exposure_increasing=True,
                inventory_reducing=False,
                terminal_proven=True,
                outcome_unknown=True,
            ),
            "cannot be terminal and outcome-unknown",
        ),
        (
            lambda: OldEpochOrder(
                order_id="sha256:" + "1" * 64,
                epoch_id="sha256:" + "2" * 64,
                side="BUY",
                state=ManagedOrderState.UNKNOWN,
                exposure_increasing=True,
                inventory_reducing=False,
                terminal_proven=False,
                outcome_unknown=False,
            ),
            "must remain outcome-unknown",
        ),
        (
            lambda: LateFillPosting(
                fill_id="invalid",
                order_id="sha256:" + "1" * 64,
                original_epoch_id="sha256:" + "2" * 64,
                posting_epoch_id="sha256:" + "2" * 64,
            ),
            "deterministic identities",
        ),
    ],
)
def test_transition_value_objects_reject_invalid_inputs(factory, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        factory()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": "epoch-transition-facts/v2"}, "unsupported epoch transition"),
        (
            {"active_epoch_started_at": DomainTime(BOUNDARY + timedelta(minutes=1))},
            "cannot start in the future",
        ),
        ({"transitions_in_current_day": -1}, "must be non-negative"),
        ({"derivation_causation_id": ""}, "causation identity"),
        ({"transition_requested_at": None}, "require a transition request time"),
        (
            {
                "request_submitted": False,
                "transition_requested_at": DomainTime(BOUNDARY - timedelta(minutes=5)),
            },
            "cannot advance before a request",
        ),
        (
            {
                "request_submitted": True,
                "cancellation_submitted": False,
                "reconciliation_complete": True,
            },
            "before cancellation is submitted",
        ),
        (
            {
                "old_orders": (
                    OldEpochOrder(
                        order_id="sha256:" + "1" * 64,
                        epoch_id="sha256:" + "9" * 64,
                        side="BUY",
                        state=ManagedOrderState.CANCELLED,
                        exposure_increasing=True,
                        inventory_reducing=False,
                        terminal_proven=True,
                        outcome_unknown=False,
                    ),
                )
            },
            "effective active-epoch orders",
        ),
        (
            {
                "late_fill_postings": (
                    LateFillPosting(
                        fill_id="sha256:" + "6" * 64,
                        order_id="sha256:" + "5" * 64,
                        original_epoch_id="sha256:" + "9" * 64,
                        posting_epoch_id="sha256:" + "9" * 64,
                    ),
                )
            },
            "preserve their originating epoch",
        ),
        (
            {
                "late_fill_postings": (
                    LateFillPosting(
                        fill_id="sha256:" + "6" * 64,
                        order_id="sha256:" + "5" * 64,
                        original_epoch_id=facts().active_epoch.epoch_id,
                        posting_epoch_id="sha256:" + "9" * 64,
                    ),
                )
            },
            "must post to their originating epoch",
        ),
    ],
)
def test_transition_facts_reject_invalid_sequences(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        facts(**changes)


def test_transition_evaluation_rejects_invalid_projection_shapes() -> None:
    evaluation = evaluate_epoch_transition(facts())
    with pytest.raises(ValueError, match="unsupported epoch transition evaluation schema"):
        replace(evaluation, schema_version="epoch-transition-evaluation/v2")
    with pytest.raises(ValueError, match="requires a proposed epoch"):
        replace(evaluation, proposed_epoch_id="sha256:" + "a" * 64, proposed_epoch=None)
    with pytest.raises(ValueError, match="must match the proposed epoch"):
        replace(
            evaluation,
            proposed_epoch_id="sha256:" + "b" * 64,
            proposed_epoch=evaluation.proposed_epoch,
        )


def test_operator_preemption_rebuilds_fail_closed_and_marks_crash_safe() -> None:
    evaluation = evaluate_epoch_transition(facts(operator_preempted=True))

    assert evaluation.refusal_reason == "operator_preempted"
    assert evaluation.current_phase is TransitionPhase.ACTIVE
    assert evaluation.crash_safe is True


@pytest.mark.parametrize(
    ("changes", "phase"),
    [
        (
            {
                "request_submitted": False,
                "cancellation_submitted": False,
                "reconciliation_complete": False,
                "transition_requested_at": None,
            },
            TransitionPhase.CHANGE_CONFIRMED,
        ),
        (
            {"cancellation_submitted": False, "reconciliation_complete": False},
            TransitionPhase.OLD_EXPOSURE_BLOCKED,
        ),
        (
            {
                "old_orders": (
                    OldEpochOrder(
                        order_id="sha256:" + "1" * 64,
                        epoch_id=facts().active_epoch.epoch_id,
                        side="BUY",
                        state=ManagedOrderState.OPEN,
                        exposure_increasing=True,
                        inventory_reducing=False,
                        terminal_proven=False,
                        outcome_unknown=False,
                    ),
                ),
                "reconciliation_complete": False,
            },
            TransitionPhase.CANCELLING,
        ),
    ],
)
def test_transition_reports_intermediate_guard_states(
    changes: dict[str, object],
    phase: TransitionPhase,
) -> None:
    evaluation = evaluate_epoch_transition(facts(**changes))

    assert evaluation.current_phase is phase


def test_rejected_replacement_validation_and_ready_activation_are_exposed() -> None:
    rejected = evaluate_epoch_transition(
        facts(
            admission_context=PlanAdmissionContext(
                schema_version="plan-admission-context/v1",
                still_effective_quote_commitment=exact("40"),
                still_effective_inventory_commitment=exact("0.05000000", "base_quantity"),
                still_effective_order_count=2,
            )
        )
    )
    activating = evaluate_epoch_transition(
        facts(
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=exact("0.40040040", "base_quantity"),
                evidence_id="sha256:" + "f" * 64,
            ),
            activation_committed=False,
        )
    )

    assert rejected.refusal_reason == "planned_inventory_exceeds_maximum_inventory"
    assert rejected.replacement_activation is not None
    assert rejected.replacement_activation.lifecycle.value == "REJECTED"
    assert activating.current_phase is TransitionPhase.ACTIVATING
    assert activating.proposed_epoch is not None


def test_direct_persistence_and_fake_runtime_harnesses_match(tmp_path) -> None:
    fixture = facts(
        bootstrap_evidence=BootstrapEvidence(
            schema_version="bootstrap-evidence/v1",
            complete=True,
            net_base_confirmed=exact("0.40040040", "base_quantity"),
            evidence_id="sha256:" + "9" * 64,
        ),
        activation_committed=True,
        restart_boundaries=(TransitionCrashBoundary.ACTIVATING, TransitionCrashBoundary.ACTIVE),
    )
    direct = evaluate_epoch_transition(fixture)
    runtime = FakeTransitionRuntime(fixture).evaluate()

    journal = SQLiteTransitionJournal(tmp_path / "transition.db")
    entry = journal.process(fixture)
    rebuilt = journal.rebuild_projection()

    assert runtime.to_payload() == direct.to_payload()
    assert entry.payload == direct.to_payload()
    assert rebuilt == direct.to_payload()
    assert direct.current_phase is TransitionPhase.ACTIVE
    assert direct.crash_safe is True


@pytest.mark.parametrize("boundary", list(TransitionCrashBoundary))
def test_transition_crash_injection_rebuilds_fail_closed(
    tmp_path, boundary: TransitionCrashBoundary
) -> None:
    journal = SQLiteTransitionJournal(tmp_path / "transition.db")

    with pytest.raises(RuntimeError, match=boundary.value):
        journal.process(
            facts(
                bootstrap_evidence=BootstrapEvidence(
                    schema_version="bootstrap-evidence/v1",
                    complete=True,
                    net_base_confirmed=exact("0.40040040", "base_quantity"),
                    evidence_id="sha256:" + "a" * 64,
                ),
                activation_committed=True,
                restart_boundaries=(boundary,),
            ),
            crash_boundary=boundary,
        )

    assert journal.replay() == ()
    assert journal.rebuild_projection() is None
