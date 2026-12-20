"""Paper evidence cannot carry forged provenance or formal execution authority."""

from dataclasses import replace
from datetime import timedelta

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceCondition, SafetyPosture

from test_safety_posture import NOW, evaluate_paper_safety, paper_execution_evidence


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"schema_version": "execution-evidence/v1"},
            "unsupported Paper local execution evidence schema",
        ),
        (
            {"market_policy_fingerprint": "market-policy-unbound"},
            "Paper local execution evidence identities are required",
        ),
        (
            {"market_generation": "unbound-market-generation"},
            "Paper local execution evidence identities are required",
        ),
        (
            {"allocation_processing_position": -1},
            "Paper evidence positions and generation must be non-negative",
        ),
        (
            {"runtime_journal_position": -1},
            "Paper evidence positions and generation must be non-negative",
        ),
        (
            {"accepted_order_ids": ("venue-order-88",)},
            "Paper order identities must be content identities",
        ),
        (
            {"outcome_unknown_ids": ("unbound-order",)},
            "Paper order identities must be content identities",
        ),
    ],
)
def test_paper_execution_rejects_unbound_provenance(changes, message):
    evidence = paper_execution_evidence()
    assert evaluate_paper_safety(execution_evidence=evidence).paper_posture is (
        SafetyPosture.NORMAL
    )

    with pytest.raises(ValueError, match=message):
        replace(evidence, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"schema_version": "safety-evaluation/v1"},
            "unsupported Paper safety evaluation schema",
        ),
        (
            {"environment": "TESTNET"},
            "Paper safety authority is fixed and non-qualifying",
        ),
        (
            {"authority": "QUALIFYING"},
            "Paper safety authority is fixed and non-qualifying",
        ),
        (
            {"paper_input_fingerprint": "unbound-input"},
            "Paper safety input fingerprint is required",
        ),
    ],
)
def test_paper_evaluation_rejects_forged_authority_or_input(changes, message):
    evaluation = evaluate_paper_safety()
    assert evaluation.paper_posture is SafetyPosture.NORMAL
    assert evaluation.paper_placement_allowed
    assert evaluation.environment == "ENGINEERING_PAPER"
    assert evaluation.authority == "NON_QUALIFYING"

    with pytest.raises(ValueError, match=message):
        replace(evaluation, **changes)


def test_paper_execution_canonicalizes_order_ids_and_fails_closed_on_unknown():
    order_ids = tuple(content_identity("paper-order/v1", {"order": index}) for index in (1, 2))
    evidence = replace(paper_execution_evidence(), accepted_order_ids=order_ids)
    reordered = replace(evidence, accepted_order_ids=tuple(reversed(order_ids)))

    assert evidence.accepted_order_ids == tuple(sorted(order_ids))
    assert reordered.fingerprint == evidence.fingerprint
    deadline = NOW.value + evidence.max_age
    assert evidence.condition_at(DomainTime(deadline)) is EvidenceCondition.HEALTHY
    assert (
        evidence.condition_at(DomainTime(deadline + timedelta(microseconds=1)))
        is EvidenceCondition.STALE
    )
    assert (
        evidence.condition_at(DomainTime(NOW.value - timedelta(microseconds=1)))
        is EvidenceCondition.STALE
    )

    unknown_order_id = content_identity("paper-order/v1", {"order": 3})
    uncertain = replace(evidence, outcome_unknown_ids=(unknown_order_id,))
    blocked = evaluate_paper_safety(execution_evidence=uncertain)

    assert uncertain.fingerprint != evidence.fingerprint
    assert uncertain.condition_at(NOW) is EvidenceCondition.UNAVAILABLE
    assert blocked.paper_posture is SafetyPosture.FROZEN
    assert not blocked.paper_placement_allowed
    assert "paper_local_execution_state_unhealthy" in blocked.paper_reason_codes
