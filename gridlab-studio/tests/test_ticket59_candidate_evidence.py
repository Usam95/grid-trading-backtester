"""Ticket 59 exact candidate binding and non-compensating evidence composition."""

from __future__ import annotations

import copy
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import app, studio_production_panel_repository
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket57_results_workspace import _completed_trial, _project, _search_job
from backend.gridlab_runs import build_gridlab_run_job_identity, build_gridlab_studio_configuration
from backend.panel_robustness_jobs import identity_for, resolve_panel_robustness_request
from backend.research_candidate_binding import (
    CandidateBindingError,
    EngineIdentityMismatchError,
    EngineParityError,
    LosslessConversionError,
    UnmappedFieldError,
    assert_engine_parity,
    bind_candidate_panel_job,
    effective_spec_to_backtest_request,
)
from backend.research_candidate_evidence import compose_candidate_evidence, evaluate_gate_matrix
from backend.research_results import build_search_trial_result
from backend.schemas import (
    BacktestRequest,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
    PanelRobustnessCandidateBinding,
    PanelRobustnessJob,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
    ResearchBuildProvenance,
    ResearchConfigurationPreviewRequest,
    ResearchDataSelection,
)
from backend.research_configurations import build_review
from gridlab.research.panel_robustness import (
    PANEL_SYMBOLS,
    REQUIRED_HARD_GATE_MANIFEST,
    REQUIRED_SECTIONS,
)

warnings.filterwarnings("ignore", message="Field name")

UTC = timezone.utc
SELECTION_START = datetime(2025, 1, 1, tzinfo=UTC)
SELECTION_END = datetime(2026, 6, 1, tzinfo=UTC)


def _effective(values: dict[str, Any] | None = None) -> dict[str, Any]:
    review = build_review(
        ResearchConfigurationPreviewRequest(values=values or {}),
        project_id="project-59",
        selection=None,
    )
    assert review.valid, review.errors
    return review.effective


def _trial_request(values: dict[str, Any] | None = None) -> GridLabRunRequest:
    return GridLabRunRequest(
        dataset_identity="d" * 64,
        range_identity="r" * 64,
        spec=GridLabRunSubmissionSpec.model_validate(_effective(values)),
    )


def _selection() -> ResearchDataSelection:
    return ResearchDataSelection(
        selection_id="selection-59",
        project_id="project-59",
        project_revision=3,
        archive_id="archive-59",
        dataset_id="dataset-btceur",
        dataset_identity="d" * 64,
        symbol="BTCEUR",
        quote_asset="EUR",
        interval="1m",
        role="strict_replay",
        requested_start=SELECTION_START,
        requested_end=SELECTION_END,
        range_identity="r" * 64,
        partition_identities=[],
        analysis_readiness="ready",
        strict_replay_readiness="ready",
        blocking_reasons=[],
        findings=[],
        created_at=SELECTION_START,
    )


def _archive(*, end: datetime = datetime(2030, 1, 1, tzinfo=UTC)) -> dict[str, Any]:
    ranges = [{"start": "2018-01-01T00:00:00+00:00", "end": end.isoformat()}]
    datasets = []
    for symbol in PANEL_SYMBOLS:
        datasets.append(
            {
                "dataset_id": f"dataset-{symbol.lower()}",
                "symbol": symbol,
                "analysis_ranges": ranges,
                "verified_ranges": ranges,
                "partitions": [],
            }
        )
    return {"datasets": datasets}


def _computed_comparison_trial(ordinal: int, net_return: float):
    trial = _completed_trial(ordinal)
    result = copy.deepcopy(trial.result)
    result["schema_version"] = "gridlab-run-evidence/v59"
    result["engine"]["metrics"]["total_return"] = net_return
    result["provenance"] = {
        "computed": True,
        "required_sections": ["engine", "paired_cycles"],
        "unverified_sections": [],
        "source_revision": "revision-59",
        "source_status": "clean",
        "source_tree_identity": "tree-59",
        "dependency_lock_identity": "lock-59",
        "evidence_schema_identity": "gridlab-run-evidence/v59",
        "execution_identity": "execution-59",
        "portable_reuse": True,
    }
    return trial.model_copy(update={"result": result})


def _bind(
    *,
    values: dict[str, Any] | None = None,
    engine_identity: str | None = None,
    selection: ResearchDataSelection | None = None,
    archive: dict[str, Any] | None = None,
    ordinal: int = 0,
):
    configuration = build_gridlab_studio_configuration()
    trial_request = _trial_request(values)
    selection = selection or _selection()
    expected_engine = build_gridlab_run_job_identity(
        trial_request, configuration, symbol=selection.symbol
    ).configuration
    return bind_candidate_panel_job(
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=ordinal,
        result_id=f"result-{ordinal}",
        trial_configuration_identity=f"candidate-{ordinal}",
        trial_engine_configuration_identity=engine_identity or expected_engine,
        trial_request=trial_request,
        configuration_defaults=configuration,
        selection=selection,
        archive=archive or _archive(),
    )


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"grid.levels": 14, "sizing.value": 35.0},
    ],
    ids=["default-regime-aware", "edited-regime-aware"],
)
def test_real_regime_aware_configuration_converts_with_engine_parity(
    values: dict[str, Any],
) -> None:
    effective = _effective(values)
    effective["symbol"] = "BTCEUR"
    request = effective_spec_to_backtest_request(effective)
    assert_engine_parity(effective, request)


def test_fixed_mode_configuration_also_converts_with_engine_parity() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["grid"] = {
        key: value for key, value in effective["grid"].items() if key != "regime"
    }
    effective["grid"]["adaptation_mode"] = "fixed"
    effective["grid"]["adaptive"] = False
    request = effective_spec_to_backtest_request(effective)
    assert_engine_parity(effective, request)


def test_unmapped_nested_field_is_rejected_rather_than_silently_ignored() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["grid"]["unmapped_knob"] = 3
    with pytest.raises(UnmappedFieldError, match="grid.unmapped_knob"):
        effective_spec_to_backtest_request(effective)


def test_unmapped_top_level_field_is_rejected() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["not_a_gridlab_block"] = {"x": 1}
    with pytest.raises(UnmappedFieldError, match="not_a_gridlab_block"):
        effective_spec_to_backtest_request(effective)


def test_value_that_would_change_on_conversion_is_rejected() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["initial_cash"] = "250"
    with pytest.raises(LosslessConversionError, match="initial_cash"):
        effective_spec_to_backtest_request(effective)


def test_engine_parity_rejects_a_materially_different_specification() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    request = effective_spec_to_backtest_request(effective)
    changed = copy.deepcopy(effective)
    changed["grid"]["levels"] = int(changed["grid"]["levels"]) + 1
    with pytest.raises(EngineParityError):
        assert_engine_parity(changed, request)


def test_binding_is_exact_and_materially_different_candidates_are_not_conflated() -> None:
    first = _bind(values={"grid.levels": 12}, ordinal=0)
    repeat = _bind(values={"grid.levels": 12}, ordinal=0)
    other = _bind(values={"grid.levels": 13}, ordinal=1)

    assert first.identity.cache_key == repeat.identity.cache_key
    assert first.binding.engine_configuration_identity != other.binding.engine_configuration_identity
    assert first.identity.cache_key != other.identity.cache_key
    assert first.identity.configuration != other.identity.configuration
    assert first.binding.dataset_identity == "d" * 64
    assert first.binding.range_identity == "r" * 64


def test_binding_changes_request_identity_only_when_present() -> None:
    bound = _bind(values={"grid.levels": 12})
    archive = _archive()
    resolved = resolve_panel_robustness_request(
        PanelRobustnessJobRequest(
            base=bound.request.base,
            dataset_id=_selection().dataset_id,
            start=SELECTION_START,
            end=SELECTION_END,
        ),
        archive,
    )
    unbound = identity_for(resolved)
    with_binding = identity_for(resolved, bound.binding)
    assert unbound.cache_key != with_binding.cache_key
    assert with_binding.cache_key == bound.identity.cache_key


def test_binding_refuses_an_engine_identity_that_does_not_match_the_trial() -> None:
    with pytest.raises(EngineIdentityMismatchError):
        _bind(values={"grid.levels": 12}, engine_identity="gridlab-effective/v1:sha256:" + "0" * 64)


def test_binding_refuses_a_trial_not_bound_to_the_current_range() -> None:
    selection = _selection().model_copy(update={"range_identity": "s" * 64})
    with pytest.raises(CandidateBindingError, match="current data selection"):
        _bind(selection=selection)


def test_binding_refuses_unverified_panel_coverage_instead_of_submitting() -> None:
    short_archive = _archive(end=datetime(2021, 9, 1, tzinfo=UTC))
    with pytest.raises(CandidateBindingError, match="lacks verified panel coverage"):
        _bind(archive=short_archive)


def test_binding_refuses_archive_symbol_that_differs_from_the_bound_selection() -> None:
    archive = _archive()
    for dataset in archive["datasets"]:
        if dataset["symbol"] == "BTCEUR":
            dataset["symbol"] = "ETHEUR"
    with pytest.raises(CandidateBindingError):
        _bind(archive=archive)


def _artifact_value(gate: dict[str, Any]) -> Any:
    check = gate["check"]
    if check == "true":
        return True
    if check == "children_passed":
        return {name: {"passed": True} for name in gate["names"]}
    if check == "named_fields":
        return [{gate["key"]: name, **gate["fields"]} for name in gate["names"]]
    if check == "named_values":
        return [{gate["key"]: name, gate["field"]: gate["expected"]} for name in gate["names"]]
    if check == "fields":
        return dict(gate["fields"])
    if check == "positive_paired_cycles":
        return {
            "value": 12.5,
            "cycles": 4,
            "cycle_provenance": {"computed": True, "matches_trade_ledger": True},
        }
    raise AssertionError(f"unexpected check {check}")


def _put(artifact: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current = artifact
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = value


def _passing_artifact() -> dict[str, Any]:
    artifact: dict[str, Any] = {
        "schema": "panel-regime-adverse-evidence/v1",
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "unverified_sections": [],
            "required_sections": list(REQUIRED_SECTIONS),
        },
        "identity": {"artifact_id": "artifact-59"},
        "regimes": {
            "cells": [
                {"cell": f"{trend}:{vol}", "trend": trend, "volatility": vol,
                 "status": "VERIFIED" if index < 6 else "INSUFFICIENT_COVERAGE",
                 "reason": None if index < 6 else "never classified",
                 "calendar_months": 2, "flow_adjusted_return": 0.01}
                for index, (trend, vol) in enumerate(
                    (t, v) for t in ("DOWNTREND", "SIDEWAYS", "UPTREND") for v in ("LOW", "NORMAL", "HIGH")
                )
            ],
        },
    }
    for gate in REQUIRED_HARD_GATE_MANIFEST:
        if gate["path"] == "provenance":
            continue
        _put(artifact, gate["path"], _artifact_value(gate))
    return artifact


def _job(artifact: dict[str, Any] | None, *, status: str = "COMPLETED") -> PanelRobustnessJob:
    now = datetime(2026, 7, 1, tzinfo=UTC)
    return PanelRobustnessJob(
        id="panel-59",
        status=status,
        created_at=now,
        updated_at=now,
        progress=100 if status == "COMPLETED" else 40,
        phase="SEALED" if status == "COMPLETED" else "RUNNING",
        request=PanelRobustnessJobRequest(
            base=BacktestRequest(),
            dataset_id="dataset-btceur",
            start=SELECTION_START,
            end=SELECTION_END,
            candidate_binding=_binding(),
        ),
        identity=PanelRobustnessJobIdentity(
            code="code", configuration="c", contract="k", request="r",
            proposed_dataset="dataset-btceur", cache_key="cache",
        ),
        result=artifact,
    )


def _binding() -> PanelRobustnessCandidateBinding:
    return _bind(values={"grid.levels": 12}).binding


def _compose(job: PanelRobustnessJob | None):
    return compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=_binding(),
        binding_error=None,
        panel_cache_key="cache",
        job=job,
    )


def test_all_canonical_gates_pass_on_a_complete_artifact() -> None:
    evidence = _compose(_job(_passing_artifact())).robustness
    assert evidence.status == "completed"
    assert evidence.computed is True
    assert evidence.gate_outcome == "PASSED"
    assert all(gate.status == "PASSED" for gate in evidence.gates)
    assert len(evidence.gates) == len(REQUIRED_HARD_GATE_MANIFEST)


def test_a_failed_gate_is_not_offset_by_passing_gates_or_superior_return() -> None:
    artifact = _passing_artifact()
    artifact["concentration"] = {"passed": False, "max_symbol_share": 0.9}
    artifact["economics"]["flow_adjusted_total_result"] = {"value": 9.9e9}
    evidence = _compose(_job(artifact)).robustness
    failed = [gate.name for gate in evidence.gates if gate.status == "FAILED"]
    assert failed == ["concentration"]
    assert evidence.gate_outcome == "FAILED"
    assert sum(gate.status == "PASSED" for gate in evidence.gates) == len(evidence.gates) - 1


def test_a_missing_gate_path_stays_visible_and_is_not_a_pass() -> None:
    artifact = _passing_artifact()
    artifact["gates"].pop("positive_regime_cells")
    gates = {gate.name: gate for gate in evaluate_gate_matrix(artifact)}
    assert gates["positive_regime_cells"].status == "MISSING"
    evidence = _compose(_job(artifact)).robustness
    assert evidence.gate_outcome == "NOT_EVALUATED"


def test_unverified_artifact_is_not_presented_as_robustness_evidence() -> None:
    artifact = _passing_artifact()
    artifact["provenance"]["computed"] = False
    artifact["provenance"]["kind"] = "INCOMPLETE"
    artifact["provenance"]["unverified_sections"] = ["stress"]
    evidence = _compose(_job(artifact)).robustness
    assert evidence.computed is False
    assert evidence.gate_outcome == "NOT_EVALUATED"
    assert evidence.unverified_sections == ["stress"]


def test_computed_but_empty_regime_cells_are_distinct_from_uncomputed_evidence() -> None:
    evidence = _compose(_job(_passing_artifact())).robustness
    assert evidence.computed is True
    assert evidence.total_cells == 9
    assert evidence.populated_cells == 6
    empty = [cell for cell in evidence.regime_cells if cell["status"] != "VERIFIED"]
    assert empty and all(cell["reason"] for cell in empty)


def test_candidate_evidence_projects_separate_walk_forward_paths_and_attribution() -> None:
    artifact = _passing_artifact()
    artifact["panel"] = {
        "proposed_symbol": "BTCEUR",
        "symbol_results": [
            {
                "symbol": "BTCEUR",
                "status": "VERIFIED",
                "calendar_months": 48,
                "required_months": 48,
                "rolling_passed": True,
                "expanding_passed": False,
                "reason": None,
                "walk_forward": {
                    "selection": {
                        "primary_path": "rolling_primary",
                        "expanding_influences_primary": False,
                    },
                    "development": {
                        "dataset_identity": "development-dataset-59",
                        "start": "2021-07-01T00:00:00+00:00",
                        "end_exclusive": "2025-07-01T00:00:00+00:00",
                    },
                    "rolling_primary": {"folds": [{"fold": 1, "path": "rolling_primary"}]},
                    "expanding_sensitivity": {
                        "folds": [{"fold": 1, "path": "expanding_sensitivity"}]
                    },
                },
            }
        ],
    }
    artifact["economics"] = {
        "buy_and_hold_base_appreciation": {
            "value": 21.5,
            "attribution": "benchmark_only",
        },
        "positive_realized_paired_cycle_evidence": {
            "value": 12.5,
            "cycles": 4,
            "cycle_provenance": {
                "computed": True,
                "matches_trade_ledger": True,
            },
        },
    }

    evidence = _compose(_job(artifact)).robustness

    assert evidence.walk_forward is not None
    assert evidence.walk_forward["selection"]["expanding_influences_primary"] is False
    assert evidence.walk_forward["development"]["dataset_identity"] == "development-dataset-59"
    assert evidence.walk_forward["rolling_primary"]["folds"][0]["path"] == "rolling_primary"
    assert evidence.walk_forward["expanding_sensitivity"]["folds"][0]["path"] == "expanding_sensitivity"
    assert evidence.walk_forward["candidate_identity"]["search_configuration"] == "candidate-0"
    assert evidence.walk_forward["candidate_identity"]["source_dataset"] == "d" * 64
    assert evidence.attribution["buy_and_hold_base_appreciation"]["attribution"] == "benchmark_only"
    assert evidence.attribution["positive_realized_paired_cycle_evidence"]["cycles"] == 4
    assert evidence.panel_symbols[0]["expanding_passed"] is False


def test_candidate_evidence_classifies_an_old_binding_as_stale() -> None:
    current_binding = _binding()
    old_binding = current_binding.model_copy(
        update={"range_identity": "old-range-identity"}
    )
    job = _job(_passing_artifact())
    job.request = job.request.model_copy(update={"candidate_binding": old_binding})
    job.identity = job.identity.model_copy(update={"cache_key": "old-cache-key"})

    evidence = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=current_binding,
        binding_error=None,
        panel_cache_key="current-cache-key",
        job=job,
    ).robustness

    assert evidence.status == "stale"
    assert evidence.freshness == "stale"
    assert evidence.gate_outcome == "NOT_EVALUATED"
    assert any("range_identity" in reason for reason in evidence.failure_reasons)


def test_store_finds_prior_robustness_evidence_by_exact_candidate_reference(
    tmp_path: Path,
) -> None:
    binding = _binding()
    old_binding = binding.model_copy(
        update={"range_identity": "old-range-identity"}
    )
    job = _job(_passing_artifact())
    job.request = job.request.model_copy(update={"candidate_binding": old_binding})
    database = tmp_path / "studio.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_panel_robustness_job(job)
        previous = store.latest_panel_robustness_job_for_candidate(
            project_id=binding.project_id,
            job_id=binding.job_id,
            candidate_ordinal=binding.candidate_ordinal,
            result_id=binding.result_id,
        )
        different_candidate = store.latest_panel_robustness_job_for_candidate(
            project_id=binding.project_id,
            job_id=binding.job_id,
            candidate_ordinal=binding.candidate_ordinal + 1,
            result_id=binding.result_id,
        )

    assert previous is not None
    assert previous.id == job.id
    assert different_candidate is None


def test_prior_evidence_is_stale_when_current_candidate_binding_is_unavailable() -> None:
    artifact = _passing_artifact()
    artifact["identity"] = {"artifact_id": "artifact-59-old"}
    evidence = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=None,
        binding_error="the current dataset no longer satisfies panel coverage",
        panel_cache_key=None,
        job=_job(artifact),
    )

    assert evidence.binding_status == "unavailable"
    assert evidence.robustness.status == "stale"
    assert evidence.robustness.freshness == "stale"
    assert evidence.robustness.gate_outcome == "NOT_EVALUATED"
    assert evidence.robustness.identities["artifact"] == "artifact-59-old"


def test_missing_job_is_not_submitted_and_unbound_candidate_is_unavailable() -> None:
    not_submitted = _compose(None).robustness
    assert not_submitted.status == "not_submitted"

    unavailable = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=None,
        binding_error="this trial has no recorded engine identity and cannot be bound",
        panel_cache_key=None,
        job=None,
    )
    assert unavailable.binding_status == "unavailable"
    assert unavailable.robustness.status == "unavailable"
    assert "no recorded engine identity" in unavailable.binding_reason


def test_http_candidate_evidence_fails_closed_for_unbindable_fixture_trial(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-http")
    search = _search_job(project.id, job_id="search-59-http", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    def override_archives():
        return _StubArchives()

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = override_archives
    try:
        client = TestClient(app)
        path = f"/api/studio/research/projects/{project.id}/results/search-jobs/{search.id}/trials/0"
        evidence = client.get(f"{path}/evidence")
        assert evidence.status_code == 200, evidence.text
        body = evidence.json()
        assert body["binding_status"] == "unavailable"
        assert body["binding"] is None
        assert body["robustness"]["status"] == "unavailable"
        assert "data selection or configuration is unavailable" in body["binding_reason"]

        submitted = client.post(f"{path}/robustness-job")
        assert submitted.status_code == 409
        assert "data selection or configuration is unavailable" in submitted.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_http_candidate_evidence_retrieves_prior_artifact_as_stale(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-stale")
    search = _search_job(
        project.id,
        job_id="search-59-stale",
        trials=[_completed_trial()],
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        selected = build_search_trial_result(
            project.id, search.id, 0, store
        )
        current_candidate_ref = PanelRobustnessCandidateBinding(
            project_id=project.id,
            job_id=search.id,
            candidate_ordinal=0,
            result_id=selected.result_id,
            candidate_configuration_identity="old-candidate-config",
            engine_configuration_identity="old-engine-config",
            panel_execution_identity="old-panel-execution",
            dataset_identity="old-dataset",
            range_identity="old-range",
            producer_identity="old-producer",
        )
        old_job = _job(_passing_artifact())
        old_job.request = old_job.request.model_copy(
            update={"candidate_binding": current_candidate_ref}
        )
        store.save_panel_robustness_job(old_job)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = lambda: _StubArchives()
    try:
        client = TestClient(app)
        path = (
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{search.id}/trials/0/evidence"
        )
        response = client.get(path, params={"result_id": selected.result_id})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["binding_status"] == "unavailable"
    assert body["robustness"]["status"] == "stale"
    assert body["robustness"]["freshness"] == "stale"
    assert body["robustness"]["gate_outcome"] == "NOT_EVALUATED"
    assert body["robustness"]["identities"]["artifact"] == "artifact-59"


def test_http_candidate_comparison_excludes_uncomputed_results_with_reasons(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-compare")
    search = _search_job(
        project.id,
        job_id="search-59-compare",
        trials=[_completed_trial(0), _completed_trial(1)],
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        candidates = [
            {
                "job_id": search.id,
                "candidate_ordinal": ordinal,
                "result_id": build_search_trial_result(
                    project.id, search.id, ordinal, store
                ).result_id,
            }
            for ordinal in (0, 1)
        ]

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["groups"] == []
    assert len(comparison["exclusions"]) == 2
    assert all(
        any("provenance" in reason for reason in item["reasons"])
        for item in comparison["exclusions"]
    )


def test_http_candidate_comparison_aligns_only_exact_identity_peers(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-compatible-compare")
    search = _search_job(
        project.id,
        job_id="search-59-compatible-compare",
        trials=[
            _computed_comparison_trial(0, 0.1),
            _computed_comparison_trial(1, 0.2),
        ],
    )
    build = ResearchBuildProvenance(
        build_identity="build-59",
        source_revision="revision-59",
        source_status="clean",
        source_tree_identity="tree-59",
        dependency_lock_identity="lock-59",
        evidence_schema_identity="gridlab-run-evidence/v59",
        execution_identity="execution-59",
        execution={"selected_path": "canonical"},
        portable_reuse=True,
    )
    search.preview = search.preview.model_copy(
        update={
            "benchmark_identity": None,
            "build_provenance": build,
            "fixed_parameters": {
                "fees.maker": 0.001,
                "fees.taker": 0.001,
                "initial_cash": 250.0,
            },
        }
    )
    search.identity = search.identity.model_copy(update={"benchmark": None})
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        candidates = [
            {
                "job_id": search.id,
                "candidate_ordinal": ordinal,
                "result_id": build_search_trial_result(
                    project.id, search.id, ordinal, store
                ).result_id,
            }
            for ordinal in (0, 1)
        ]

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["exclusions"] == []
    assert len(comparison["groups"]) == 1
    group = comparison["groups"][0]
    assert [row["identities"]["candidate"] for row in group["candidates"]] == [
        "candidate-configuration-0",
        "candidate-configuration-1",
    ]
    assert [row["net_return"] for row in group["candidates"]] == [0.1, 0.2]
    assert '"fees.maker":0.001' in group["dimensions"]["fee_identity"]


def test_http_candidate_comparison_excludes_fee_identity_mismatches(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-fee-mismatch")
    build = ResearchBuildProvenance(
        build_identity="build-59",
        source_revision="revision-59",
        source_status="clean",
        source_tree_identity="tree-59",
        dependency_lock_identity="lock-59",
        evidence_schema_identity="gridlab-run-evidence/v59",
        execution_identity="execution-59",
        execution={"selected_path": "canonical"},
        portable_reuse=True,
    )
    searches = [
        _search_job(
            project.id,
            job_id=f"search-59-fees-{index}",
            trials=[_computed_comparison_trial(0, 0.1 + index / 100)],
        )
        for index in range(2)
    ]
    for search, maker_fee in zip(searches, (0.001, 0.002), strict=True):
        search.preview = search.preview.model_copy(
            update={
                "benchmark_identity": None,
                "build_provenance": build,
                "fixed_parameters": {
                    "fees.maker": maker_fee,
                    "fees.taker": 0.001,
                    "initial_cash": 250.0,
                },
            }
        )
        search.identity = search.identity.model_copy(update={"benchmark": None})

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        candidates = []
        for search in searches:
            store.save_research_search_job(search)
            result = build_search_trial_result(project.id, search.id, 0, store)
            candidates.append({
                "job_id": search.id,
                "candidate_ordinal": 0,
                "result_id": result.result_id,
            })

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["groups"] == []
    assert len(comparison["exclusions"]) == 2
    assert len({
        item["dimensions"]["fee_identity"]
        for item in comparison["exclusions"]
    }) == 2
    assert all(
        "no compatible peer shares this candidate's fee_identity" in item["reasons"]
        for item in comparison["exclusions"]
    )


def test_generic_panel_endpoint_refuses_a_caller_supplied_candidate_binding(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    binding = _binding().model_dump(mode="json")
    body = {
        "base": BacktestRequest().model_dump(mode="json"),
        "dataset_id": "dataset-btceur",
        "start": SELECTION_START.isoformat(),
        "end": SELECTION_END.isoformat(),
        "candidate_binding": binding,
    }

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = lambda: _StubArchives()
    try:
        response = TestClient(app).post("/api/studio/panel-robustness/jobs", json=body)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 400
    assert "assigned only by the Results backend" in response.json()["detail"]


class _StubArchives:
    def get(self, *, refresh: bool = False) -> dict[str, Any]:
        del refresh
        return _archive()


def test_running_job_reports_progress_without_gates() -> None:
    evidence = _compose(_job(None, status="RUNNING")).robustness
    assert evidence.status == "running"
    assert evidence.progress == 40
    assert evidence.gates == []
    assert evidence.gate_outcome is None
