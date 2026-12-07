from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from gridlab.canonical.epoch_transition import (
    PaperEpochTransitionBindingV2,
    evaluate_paper_epoch_transition,
)
from gridlab.canonical.safety import (
    EngineeringPaperLocalExecutionEvidenceV1,
    EngineeringPaperSafetyEvaluationV1,
    EvidenceCondition,
)
from test_epoch_transition import facts as transition_facts, safety as formal_safety
from test_operator_controls import facts as operator_facts


def paper_safety() -> EngineeringPaperSafetyEvaluationV1:
    formal = formal_safety()
    execution = EngineeringPaperLocalExecutionEvidenceV1(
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
        execution_evidence=execution,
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


def binding(**changes: object) -> PaperEpochTransitionBindingV2:
    facts = transition_facts()
    safety = paper_safety()
    payload = {
        "schema_version": "engineering-paper-epoch-transition-binding/v2",
        "facts": facts,
        "safety": safety,
        "paper_input_fingerprint": safety.paper_input_fingerprint,
        "active_epoch_id": facts.active_epoch.epoch_id,
        "initial_roles": ("BUY", "SELL"),
    }
    payload.update(changes)
    return PaperEpochTransitionBindingV2(**payload)


def test_paper_safety_evaluation_drives_identity_bound_transition_path() -> None:
    bound = binding()

    result = evaluate_paper_epoch_transition(bound)

    assert result.paper_input_fingerprint == bound.safety.paper_input_fingerprint
    assert result.paper_safety_fingerprint == bound.safety.fingerprint
    assert result.active_epoch_id == bound.facts.active_epoch.epoch_id
    assert result.transition.posture is bound.safety.paper_posture


def test_paper_transition_rejects_mismatched_input_epoch_and_time_identities() -> None:
    bound = binding()

    with pytest.raises(ValueError, match="input identity"):
        binding(paper_input_fingerprint="sha256:" + "a" * 64)
    with pytest.raises(ValueError, match="active epoch"):
        binding(active_epoch_id="sha256:" + "b" * 64)
    with pytest.raises(ValueError, match="decision time"):
        PaperEpochTransitionBindingV2(
            schema_version=bound.schema_version,
            facts=replace(bound.facts, decision_time=bound.facts.active_epoch_started_at),
            safety=bound.safety,
            paper_input_fingerprint=bound.paper_input_fingerprint,
            active_epoch_id=bound.active_epoch_id,
            initial_roles=bound.initial_roles,
        )


def test_paper_safety_is_not_admitted_to_formal_operator_controls() -> None:
    with pytest.raises(TypeError, match="formal SafetyEvaluation"):
        operator_facts(safety=paper_safety())
