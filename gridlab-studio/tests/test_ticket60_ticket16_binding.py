from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.research_ticket16_binding import (
    TICKET16_ARTIFACT_KIND,
    Ticket16ArtifactBindingError,
    Ticket16ArtifactLookup,
    resolve_ticket16_artifact,
)


def _records():
    project = SimpleNamespace(id="project-a")
    project.references = SimpleNamespace(search="search-job-a", data="selection-a")
    selection = SimpleNamespace(
        selection_id="selection-a",
        project_id="project-a",
        role="strict_replay",
        dataset_identity="dataset-source-a",
        range_identity="range-source-a",
        symbol="BTCUSDT",
    )
    trial = SimpleNamespace(
        ordinal=3,
        status="COMPLETED",
        configuration_identity="candidate-config-a",
        engine_configuration_identity="engine-config-a",
    )
    job = SimpleNamespace(
        id="search-job-a",
        project_id="project-a",
        status="COMPLETED",
        preview=SimpleNamespace(
            project_id="project-a",
            family_identity="family-a",
            dataset_identity="dataset-source-a",
            range_identity="range-source-a",
        ),
        identity=SimpleNamespace(
            project="project-a",
            family="family-a",
            dataset="dataset-source-a",
            range="range-source-a",
        ),
        trials=[trial],
    )
    return project, job, selection


def _resolve(lookup, *, records=None, **overrides):
    project, job, selection = records or _records()
    kwargs = {
        "project": project,
        "search_job": job,
        "trial_ordinal": 3,
        "development_selection": selection,
        "effective_configuration": {"symbol": "BTCUSDT", "grid": {"rungs": 8}},
        "candidate_configuration_identity": "candidate-config-a",
        "engine_configuration_identity": "engine-config-a",
        "artifact_lookup": lookup,
    }
    kwargs.update(overrides)
    return resolve_ticket16_artifact(**kwargs)


def _artifact(lookup: Ticket16ArtifactLookup) -> dict:
    return {
        "artifact_kind": TICKET16_ARTIFACT_KIND,
        "project_id": lookup.project_id,
        "search_job_id": lookup.search_job_id,
        "trial_ordinal": lookup.trial_ordinal,
        "search_family_identity": lookup.search_family_identity,
        "candidate_configuration_identity": lookup.candidate_configuration_identity,
        "engine_configuration_identity": lookup.engine_configuration_identity,
        "source_dataset_identity": lookup.source_dataset_identity,
        "source_range_identity": lookup.source_range_identity,
        "development_dataset_identity": "dataset-derived-a",
        "development_range_identity": "range-derived-a",
        "data_role": "development",
        "execution_configuration_identity": "execution-derived-a",
        "evidence": {
            "schema": "walk-forward-return-activity-evidence/v1",
            "identity": {"execution_configuration_identity": "execution-derived-a"},
            "methodology": {
                "development_search": {
                    "schema": "ticket60-search-candidate-binding/v1",
                    "search_job_id": lookup.search_job_id,
                    "trial_ordinal": lookup.trial_ordinal,
                    "search_family_identity": lookup.search_family_identity,
                    "candidate_configuration_identity": lookup.candidate_configuration_identity,
                    "engine_configuration_identity": lookup.engine_configuration_identity,
                }
            },
            "data_window_contract": {
                "development": {
                    "dataset_identity": "dataset-derived-a",
                    "range_identity": "range-derived-a",
                }
            },
        },
    }


def test_missing_standalone_artifact_fails_closed_and_lookup_is_development_scoped():
    observed = []

    result = _resolve(lambda request: observed.append(request) or None)

    assert not result.retrieved
    assert result.artifact is None
    assert result.blocker == "standalone Ticket 16 development artifact is unavailable"
    assert len(observed) == 1
    request = observed[0]
    assert request.artifact_kind == TICKET16_ARTIFACT_KIND
    assert request.selection_id == "selection-a"
    assert request.source_dataset_identity == "dataset-source-a"
    assert request.source_range_identity == "range-source-a"
    assert not hasattr(request, "holdout")


def test_exact_standalone_artifact_resolves_for_backend_bound_trial():
    result = _resolve(_artifact)

    assert result.retrieved
    assert result.blocker is None
    assert result.artifact["development_dataset_identity"] == "dataset-derived-a"
    assert result.artifact["source_dataset_identity"] != result.artifact["development_dataset_identity"]


def test_nested_ticket17_walk_forward_projection_is_not_standalone_ticket16():
    result = _resolve(
        lambda request: {
            "artifact_kind": "ticket17-panel-robustness/v1",
            "project_id": request.project_id,
            "search_job_id": request.search_job_id,
            "trial_ordinal": request.trial_ordinal,
            "panel": {
                "symbol_results": {
                    "BTCUSDT": {"walk_forward": {"identity": "nested-ticket16-ref"}}
                }
            },
        }
    )

    assert not result.retrieved
    assert result.artifact is None
    assert result.blocker == "artifact is not a standalone Ticket 16 development artifact"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("project", "Search job is not bound to the exact project"),
        ("development_selection", "development selection belongs to another project"),
        ("candidate_configuration_identity", "candidate configuration identity does not match Search trial"),
        ("engine_configuration_identity", "engine configuration identity does not match Search trial"),
    ],
)
def test_mismatched_backend_binding_is_rejected_before_artifact_lookup(override, message):
    calls = []
    value = {
        "project": SimpleNamespace(id="project-other"),
        "development_selection": SimpleNamespace(
            selection_id="selection-other",
            project_id="project-other",
            role="strict_replay",
            dataset_identity="dataset-source-a",
            range_identity="range-source-a",
            symbol="BTCUSDT",
        ),
        "candidate_configuration_identity": "candidate-config-other",
        "engine_configuration_identity": "engine-config-other",
    }[override]

    with pytest.raises(Ticket16ArtifactBindingError, match=message):
        _resolve(lambda request: calls.append(request), **{override: value})

    assert calls == []


def test_artifact_with_mismatched_source_identity_is_rejected():
    def lookup(request):
        artifact = _artifact(request)
        artifact["source_dataset_identity"] = "dataset-other"
        return artifact

    result = _resolve(lookup)

    assert not result.retrieved
    assert result.artifact is None
    assert result.blocker == "standalone Ticket 16 artifact identity does not match Search trial"


def test_derived_development_identity_must_match_ticket16_evidence_contract():
    def lookup(request):
        artifact = _artifact(request)
        artifact["development_range_identity"] = "range-other"
        return artifact

    result = _resolve(lookup)

    assert not result.retrieved
    assert result.artifact is None
    assert result.blocker == "standalone Ticket 16 artifact has no identity-bound development evidence"


def test_ordinary_search_trial_overview_cannot_satisfy_standalone_artifact_kind():
    result = _resolve(
        lambda request: {
            "artifact_kind": "research-trial-artifact/v1",
            "project_id": request.project_id,
            "summary": {"result": {"walk_forward": {"folds": []}}},
        }
    )

    assert not result.retrieved
    assert result.artifact is None
