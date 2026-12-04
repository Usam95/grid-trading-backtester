from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.research_candidate_handoff import (
    assess_candidate_handoff,
    manifest_payload,
)


def _inputs():
    identities = {
        "search_family": "family-a",
        "candidate_result": "result-a",
        "candidate_configuration": "config-a",
        "benchmark": "benchmark-a",
        "walk_forward": "walk-forward-a",
        "panel_regime": "panel-a",
        "adverse_execution": "adverse-a",
        "invariants": "invariants-a",
        "gates": "gates-a",
        "multiple_testing": "multiple-testing-a",
    }
    selection = {
        "id": "selection-a",
        "search_family_identity": "family-a",
        "candidate": {"job_id": "job-a", "candidate_ordinal": 0, "result_id": "result-a"},
        "rationale": "Stable development evidence.",
        "evidence_identities": dict(identities),
        "alternatives": [{"candidate": {"candidate_ordinal": 1}, "eligibility": "rejected"}],
    }
    candidate = {
        "job_id": "job-a",
        "candidate_ordinal": 0,
        "result_id": "result-a",
        "configuration_identity": "config-a",
        "eligibility": "eligible",
    }
    arguments = {
        "selection": selection,
        "selected_candidate": candidate,
        "evidence_identities": identities,
        "resolved_evidence_identities": dict(identities),
        "panel_coverage": {"complete": True},
        "invariant_gates": {"accounting": True, "reconciliation": True},
        "hard_gates": {"ticket16": True, "ticket17": True},
        "holdout_state": _available_holdout(),
        "prepared_at": datetime(2026, 12, 3, tzinfo=timezone.utc),
    }
    return arguments


def _available_holdout():
    return {
        "authoritative": True,
        "source_metadata_verified": True,
        "available": True,
        "consumed": False,
        "exposure_outcome": "UNSEEN",
        "family_identity": "family-a",
        "candidate_identity": "config-a",
        # This payload must never be inspected by the eligibility policy.
        "values": object(),
    }


def test_prepares_immutable_development_handoff_without_qualification_authority():
    result = assess_candidate_handoff(**_inputs())

    assert result.preparation_eligible is True
    assert result.qualification_eligible is False
    assert any("separate workflow" in reason for reason in result.qualification_blockers)
    assert result.manifest is not None
    assert result.manifest.schema == "research-candidate-handoff-manifest/v2"
    assert result.manifest.preparation_only is True
    assert result.manifest.runtime_authority is False
    payload = manifest_payload(result.manifest)
    assert payload["authority"]["status"] == "DEVELOPMENT_ONLY"
    assert payload["schema"] == "research-candidate-handoff-payload/v2"
    assert "evaluation_bundle_sealed" not in payload["holdout_metadata"]
    assert payload["selection"]["alternatives"] == _inputs()["selection"]["alternatives"]
    with pytest.raises(TypeError):
        result.manifest.payload["authority"]["status"] = "QUALIFIED"


def test_authoritative_verified_source_available_unconsumed_projection_is_metadata_only():
    result = assess_candidate_handoff(**_inputs())

    assert result.preparation_eligible is True
    assert result.qualification_eligible is False
    payload = manifest_payload(result.manifest)
    assert "values" not in payload["holdout_metadata"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda args: args["resolved_evidence_identities"].update(panel_regime="stale"), "stale"),
        (lambda args: args.update(panel_coverage={"complete": False}), "panel coverage"),
        (lambda args: args.update(invariant_gates={"accounting": False}), "invariant gates"),
        (lambda args: args["selection"]["candidate"].update(result_id="other"), "selection identity"),
        (lambda args: args["selected_candidate"].update(result_id="other"), "result identity"),
        (lambda args: args["selected_candidate"].update(configuration_identity="other"), "configuration identity"),
    ],
)
def test_identity_panel_or_invariant_failures_prevent_manifest(change, expected):
    arguments = _inputs()
    change(arguments)

    result = assess_candidate_handoff(**arguments)

    assert result.preparation_eligible is False
    assert result.manifest is None
    assert any(expected in reason for reason in result.preparation_blockers)


def test_absent_holdout_state_fails_closed_before_preparing_handoff():
    arguments = _inputs()
    arguments["holdout_state"] = None

    result = assess_candidate_handoff(**arguments)

    assert result.preparation_eligible is False
    assert result.manifest is None
    assert "authoritative locked-holdout lifecycle state is unavailable" in result.preparation_blockers


def test_consumed_or_unverified_holdout_source_blocks_handoff_preparation():
    state = _available_holdout()
    state["consumed"] = True
    state["source_metadata_verified"] = False

    arguments = _inputs()
    arguments["holdout_state"] = state
    result = assess_candidate_handoff(**arguments)

    assert result.preparation_eligible is False
    assert result.manifest is None
    assert result.qualification_eligible is False
    assert any("source metadata" in reason for reason in result.preparation_blockers)
    assert any("consumed" in reason for reason in result.preparation_blockers)


def test_holdout_identity_must_match_family_and_candidate_without_reading_values():
    arguments = _inputs()
    arguments["holdout_state"]["candidate_identity"] = "runner-up-config"

    result = assess_candidate_handoff(**arguments)

    assert result.preparation_eligible is False
    assert result.manifest is None
    assert any("holdout identity" in reason for reason in result.preparation_blockers)


def test_manifest_content_identity_is_stable_for_identical_inputs_and_time():
    first = assess_candidate_handoff(**_inputs()).manifest
    second = assess_candidate_handoff(**_inputs()).manifest

    assert first is not None and second is not None
    assert first.content_identity == second.content_identity
    assert first.manifest_id == second.manifest_id
