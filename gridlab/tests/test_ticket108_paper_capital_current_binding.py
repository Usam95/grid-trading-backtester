from __future__ import annotations

from dataclasses import replace

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.safety import SafetyPosture
from gridlab.runtime.paper_capital import (
    build_paper_capital_commitment_facts,
    current_paper_capital_source_identity,
)
from gridlab.runtime.paper_current_safety import (
    _PaperCurrentSafetyConstruction,
    build_paper_current_safety_bundle,
)
from test_ticket108_paper_current_safety import _current_safety_inputs, _pending_buy_intent


def _with_current_commitment(inputs, amount: str):
    exact_amount = type(inputs.capital_policy.source_commitment_value).parse(
        amount, kind="quote_quantity"
    )
    source_identity = current_paper_capital_source_identity(
        initial_source_identity=inputs.capital_policy.source_commitment_identity,
        initial_source_value=inputs.capital_policy.source_commitment_value,
        allocation_fingerprint=inputs.allocation.fingerprint,
        current_quote_commitment=exact_amount,
    )
    evidence = build_paper_capital_commitment_facts(
        allocation=inputs.allocation,
        expected_run_id=inputs.run_context.run_id,
        expected_allocation_id=inputs.run_context.allocation_id,
        epoch_id=inputs.active_epoch.epoch_id,
        base_asset=inputs.run_context.base_asset,
        quote_asset=inputs.run_context.quote_asset,
        capital_envelope=inputs.capital_policy.capital_envelope,
        still_effective_quote_commitment=exact_amount,
        still_effective_quote_commitment_source_identity=source_identity,
        fee_reserve=inputs.capital_policy.fee_reserve,
        projected_obligation_fees=inputs.capital_policy.projected_obligation_fees,
        projected_terminal_fees=inputs.capital_policy.projected_terminal_fees,
        authenticated_order_limit=inputs.capital_policy.local_simulator_max_order_count,
        foreign_open_orders=0,
        transition_active=False,
        bootstrap_active=False,
        transition_bootstrap_inventory=type(exact_amount).parse("0", kind="base_quantity"),
        proposed_maximum_inventory=inputs.capital_policy.proposed_maximum_inventory,
        maximum_planned_inventory=inputs.capital_policy.maximum_planned_inventory,
        pending_buy_decisions=(),
    )
    return replace(inputs, capital_evidence=evidence)


def test_current_capital_evidence_accepts_unchanged_initial_commitment() -> None:
    inputs = _current_safety_inputs()
    bound = _with_current_commitment(inputs, "100")

    bundle = build_paper_current_safety_bundle(bound)

    assert (
        bundle.capital_evidence.source_quote_commitment
        == bound.capital_policy.source_commitment_value
    )
    assert (
        bundle.capital_evidence.source_identity != bound.capital_policy.source_commitment_identity
    )


def test_current_capital_evidence_accepts_allocation_bound_post_trade_drift() -> None:
    inputs = _current_safety_inputs()
    bound = _with_current_commitment(inputs, "125")

    bundle = build_paper_current_safety_bundle(bound)

    assert bundle.capital_evidence.source_quote_commitment.decimal == 125
    assert (
        bundle.capital_evidence.source_quote_commitment
        != bound.capital_policy.source_commitment_value
    )
    assert bundle.capital_evidence.allocation_fingerprint == bound.allocation.fingerprint
    assert bundle.capital_evidence.source_identity == current_paper_capital_source_identity(
        initial_source_identity=bound.capital_policy.source_commitment_identity,
        initial_source_value=bound.capital_policy.source_commitment_value,
        allocation_fingerprint=bound.allocation.fingerprint,
        current_quote_commitment=bundle.capital_evidence.source_quote_commitment,
    )


def test_current_capital_evidence_rejects_mismatched_allocation_binding() -> None:
    bound = _with_current_commitment(_current_safety_inputs(), "125")
    wrong_fingerprint = content_identity("different-paper-allocation/v1", "projection")
    mismatched_facts = replace(
        bound.capital_evidence.capital_facts,
        allocation_fingerprint=wrong_fingerprint,
    )
    mismatched_evidence = replace(
        bound.capital_evidence,
        allocation_fingerprint=wrong_fingerprint,
        capital_facts=mismatched_facts,
        source_identity=current_paper_capital_source_identity(
            initial_source_identity=bound.capital_policy.source_commitment_identity,
            initial_source_value=bound.capital_policy.source_commitment_value,
            allocation_fingerprint=wrong_fingerprint,
            current_quote_commitment=bound.capital_evidence.source_quote_commitment,
        ),
    )

    with pytest.raises(ValueError, match="stale for the current allocation projection"):
        build_paper_current_safety_bundle(replace(bound, capital_evidence=mismatched_evidence))


def test_current_commitment_over_envelope_fails_closed() -> None:
    bound = _with_current_commitment(_current_safety_inputs(), "260")

    bundle = build_paper_current_safety_bundle(bound)

    assert bundle.safety.paper_posture is SafetyPosture.FROZEN
    assert "worst_case_commitment_exceeds_envelope" in bundle.safety.paper_reason_codes


@pytest.mark.parametrize("amount", ["100", "125", "260"])
def test_source_construction_matches_validating_compatibility_bundle(amount: str) -> None:
    inputs = _with_current_commitment(_current_safety_inputs(), amount)
    construction = _PaperCurrentSafetyConstruction(
        allocation=inputs.allocation,
        epoch=inputs.active_epoch,
        context=inputs.run_context,
        policy=inputs.capital_policy,
        quote_commitment=inputs.capital_evidence.source_quote_commitment,
        pending_buys=inputs.pending_buy_decisions,
        execution_policy=inputs.execution_policy,
    )
    source_inputs = replace(inputs, capital_evidence=construction.capital_evidence)

    bundle, rules = construction.build_with_venue_rules(source_inputs)
    assert bundle == build_paper_current_safety_bundle(inputs)
    from gridlab.runtime.paper_clock_venue import current_venue_rule_evidence_from_exchange_info

    assert rules == current_venue_rule_evidence_from_exchange_info(
        exchange_info=inputs.exchange_info_evidence,
        policy=inputs.clock_policy,
        decision_time=inputs.decision_time,
        epoch=inputs.active_epoch,
    )


def test_source_construction_rejects_changed_pending_buys() -> None:
    inputs = _with_current_commitment(_current_safety_inputs(), "125")
    construction = _PaperCurrentSafetyConstruction(
        allocation=inputs.allocation,
        epoch=inputs.active_epoch,
        context=inputs.run_context,
        policy=inputs.capital_policy,
        quote_commitment=inputs.capital_evidence.source_quote_commitment,
        pending_buys=inputs.pending_buy_decisions,
        execution_policy=inputs.execution_policy,
    )
    changed = replace(
        inputs,
        capital_evidence=construction.capital_evidence,
        pending_buy_decisions=(_pending_buy_intent(inputs),),
    )
    with pytest.raises(ValueError, match="differ from their capital sources"):
        construction.build(changed)
