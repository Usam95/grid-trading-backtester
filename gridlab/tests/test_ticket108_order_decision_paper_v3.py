from dataclasses import replace
from datetime import timedelta

import pytest

from gridlab.canonical.order_decisions import OrderDecisionInput, decide_initial_orders
from gridlab.canonical.safety import (
    EngineeringPaperLocalExecutionEvidenceV1,
    EngineeringPaperSafetyEvaluationV1,
    EvidenceCondition,
)
from test_ticket117_order_decisions import (
    DecisionKind,
    cause,
    epoch,
    normal_safety_evaluation,
)
from gridlab.accounting.allocation import Account, AccountBalance, AllocationProjection
from gridlab.canonical.order_decisions import OrderDecision
from gridlab.evidence_authority import is_non_qualifying_evidence


def _paper_safety():
    formal = normal_safety_evaluation()
    evidence = EngineeringPaperLocalExecutionEvidenceV1(
        schema_version="engineering-paper-local-execution-evidence/v1",
        run_context_fingerprint="sha256:" + "1" * 64,
        profile_fingerprint="sha256:" + "2" * 64,
        policy_fingerprint="sha256:" + "3" * 64,
        allocation_fingerprint="sha256:" + "4" * 64,
        allocation_processing_position=1,
        runtime_journal_position=1,
        paper_snapshot_fingerprint="sha256:" + "5" * 64,
        accepted_order_ids=(),
        outcome_unknown_ids=(),
        market_policy_fingerprint="sha256:" + "6" * 64,
        market_generation="sha256:" + "7" * 64,
        observed_at=formal.decision_time,
        committed_at=formal.decision_time,
        max_age=timedelta(seconds=30),
        freshness=EvidenceCondition.HEALTHY,
    )
    return EngineeringPaperSafetyEvaluationV1(
        schema_version="engineering-paper-safety-evaluation/v1",
        environment="ENGINEERING_PAPER",
        authority="NON_QUALIFYING",
        execution_evidence=evidence,
        paper_decision_time=formal.decision_time,
        paper_input_fingerprint=formal.input_fingerprint,
        paper_posture=formal.posture,
        paper_hazards=formal.hazards,
        paper_reason_codes=formal.reason_codes,
        paper_loss_warning=formal.loss_warning,
        paper_daily_loss_latched=formal.daily_loss_latched,
        paper_run_drawdown_latched=formal.run_drawdown_latched,
        paper_global_stop_latched=formal.global_stop_latched,
        paper_allowed_command_classes=formal.allowed_command_classes,
        paper_placement_allowed=formal.placement_allowed,
        paper_replacement_allowed=formal.replacement_allowed,
        paper_downward_bound_shift_allowed=formal.downward_bound_shift_allowed,
        paper_fixed_quote_sizing_increase_allowed=formal.fixed_quote_sizing_increase_allowed,
        paper_permitted_recovery_obligation_ids=formal.permitted_recovery_obligation_ids,
        paper_clock_offset=formal.clock_offset,
        paper_scheduling_delay=formal.scheduling_delay,
        paper_round_trip_latency=formal.round_trip_latency,
        paper_lifecycle=formal.lifecycle,
        paper_freshness=formal.freshness,
        paper_venue_evidence_id=formal.venue_evidence_id,
        paper_wind_down_deadline=formal.wind_down_deadline,
    )


def _request(safety):
    allocation = AllocationProjection.initial("run-1", "allocation-1")
    allocation = replace(
        allocation,
        balances=(AccountBalance("USDT", Account.AVAILABLE, 500),),
    )
    if safety.execution_evidence.allocation_fingerprint == "sha256:" + "4" * 64:
        safety = replace(
            safety,
            execution_evidence=replace(
                safety.execution_evidence,
                allocation_fingerprint=allocation.fingerprint,
                allocation_processing_position=allocation.processing_position,
            ),
        )
    return OrderDecisionInput(
        schema_version="order-decision-input/v3",
        run_id="run-1",
        allocation_id="allocation-1",
        epoch=epoch(),
        allocation=allocation,
        cause=cause(DecisionKind.INITIAL, "paper-initial"),
        fee_policy_id="fee-policy/v1",
        initial_roles=("BUY",),
        safety_evaluation=safety,
    )


def test_v3_uses_non_qualifying_paper_safety_through_canonical_initial_decision():
    safety = _paper_safety()
    request = _request(safety)

    decision = decide_initial_orders(request)

    assert decision.refusal_reason is None
    assert decision.schema_version == "order-decision/v2"
    assert decision.evidence_authority == "NON_QUALIFYING"
    assert decision.profile_kind == "ENGINEERING_PAPER"
    assert decision.input_schema_version == "order-decision-input/v3"
    assert len(decision.intents) == 1
    assert decision.intents[0].role == "initial_buy"
    assert request.fingerprint.startswith("sha256:")
    payload = decision.to_payload()
    assert is_non_qualifying_evidence(payload)
    assert OrderDecision.from_payload(payload) == decision


def test_v3_rejects_stale_paper_execution_and_formal_paths_reject_paper_type():
    safety = _paper_safety()
    stale_evidence = replace(
        safety.execution_evidence,
        observed_at=type(safety.paper_decision_time)(
            safety.paper_decision_time.value - timedelta(seconds=31)
        ),
    )
    stale = replace(safety, execution_evidence=stale_evidence)
    assert (
        decide_initial_orders(_request(stale)).refusal_reason
        == "paper_execution_evidence_not_current"
    )

    allocation_mismatch = replace(
        safety,
        execution_evidence=replace(
            safety.execution_evidence,
            allocation_fingerprint="sha256:" + "8" * 64,
        ),
    )
    assert decide_initial_orders(_request(allocation_mismatch)).refusal_reason == (
        "paper_execution_evidence_allocation_mismatch"
    )

    with pytest.raises(TypeError, match="formal SafetyEvaluation"):
        OrderDecisionInput(
            schema_version="order-decision-input/v2",
            run_id="run-1",
            allocation_id="allocation-1",
            epoch=epoch(),
            allocation=AllocationProjection.initial("run-1", "allocation-1"),
            cause=cause(DecisionKind.INITIAL, "formal-initial"),
            fee_policy_id="fee-policy/v1",
            initial_roles=("BUY",),
            safety_evaluation=safety,
        )


def test_historical_strategy_rejects_v3_before_calling_exact_producer(monkeypatch):
    from test_ticket117_historical_adapter import (
        _context as historical_context,
        _request as historical_request,
        _strategy as historical_strategy,
    )
    import gridlab.strategy.grid as grid_module

    formal_request = historical_request()
    paper_safety = _paper_safety()
    paper_safety = replace(
        paper_safety,
        execution_evidence=replace(
            paper_safety.execution_evidence,
            allocation_fingerprint=formal_request.allocation.fingerprint,
            allocation_processing_position=formal_request.allocation.processing_position,
        ),
    )
    request = replace(
        formal_request,
        schema_version="order-decision-input/v3",
        safety_evaluation=paper_safety,
    )
    producer_calls = []

    def forbidden_producer(_request):
        producer_calls.append(_request)
        raise AssertionError("historical strategy must reject Paper input before decision")

    monkeypatch.setattr(grid_module, "decide_initial_orders", forbidden_producer)
    strategy = historical_strategy()

    assert strategy.on_start(historical_context((request,))) == []
    assert strategy.exact_decision_refusals == ["historical_non_qualifying_decision_input_rejected"]
    assert strategy.exact_order_decision_trace == []
    assert producer_calls == []
