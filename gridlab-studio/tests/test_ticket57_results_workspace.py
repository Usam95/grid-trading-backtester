from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.research_artifacts import trial_result_id
from backend.research_results import (
    ResultIdentityMismatchError,
    build_benchmark_result,
    build_results_catalogue,
    build_search_trial_result,
)
from backend.schemas import (
    ResearchBenchmarkArtifact,
    ResearchBenchmarkIdentity,
    ResearchBenchmarkJob,
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchProject,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


NOW = datetime(2026, 8, 30, 8, 0, tzinfo=timezone.utc)


def _project(project_id: str = "project-57") -> ResearchProject:
    return ResearchProject(
        id=project_id,
        name="Ticket 57 results",
        revision=7,
        lifecycle_state="completed",
        resume_step="results",
        created_at=NOW - timedelta(days=1),
        updated_at=NOW,
    )


def _search_job(
    project_id: str,
    *,
    job_id: str,
    mode: str = "parameter_search",
    status: str = "COMPLETED",
    trials: list[ResearchSearchTrial] | None = None,
    winner_eligible: bool = True,
) -> ResearchSearchJob:
    preview = ResearchSearchPreview(
        valid=True,
        project_id=project_id,
        project_revision=7,
        execution_mode=mode,
        engine_identity="gridlab-engine/57",
        build_identity="gridlab-studio-backend/57",
        dataset_identity="dataset-57",
        range_identity="range-57",
        configuration_identity="configuration-57",
        benchmark_identity="benchmark-selection-57",
        family_identity=f"family-{job_id}",
        raw_combination_count=2,
        evaluated_trial_budget=2,
        generated_trial_count=2,
    )
    trial_values = trials if trials is not None else []
    return ResearchSearchJob(
        id=job_id,
        status=status,
        created_at=NOW - timedelta(minutes=10),
        updated_at=NOW,
        started_at=NOW - timedelta(minutes=9),
        completed_at=NOW if status in {"COMPLETED", "FAILED", "CANCELLED"} else None,
        progress=100 if status == "COMPLETED" else 50,
        phase=status,
        error="worker stopped" if status == "FAILED" else None,
        project_id=project_id,
        request=ResearchSearchRequest(
            expected_revision=7,
            execution_mode=mode,
            domains=[],
            trial_budget=2,
        ),
        preview=preview,
        identity=ResearchSearchIdentity(
            code="code-57",
            engine_identity=preview.engine_identity,
            build_identity=preview.build_identity,
            project=project_id,
            configuration=preview.configuration_identity,
            dataset=preview.dataset_identity,
            range=preview.range_identity,
            benchmark=preview.benchmark_identity,
            family=preview.family_identity or "",
            request=f"request-{job_id}",
            cache_key=f"cache-{job_id}",
        ),
        trials=trial_values,
        planned_trials=2,
        attempted_trials=sum(trial.status in {"RUNNING", "COMPLETED", "FAILED"} for trial in trial_values),
        completed_trials=sum(trial.status == "COMPLETED" for trial in trial_values),
        failed_trials=sum(trial.status == "FAILED" for trial in trial_values),
        winner_eligible=winner_eligible,
    )


def _completed_trial(ordinal: int = 0) -> ResearchSearchTrial:
    return ResearchSearchTrial(
        ordinal=ordinal,
        parameters={"grid.levels": 12 + ordinal},
        configuration_identity=f"candidate-configuration-{ordinal}",
        planned_engine_configuration_identity=f"engine-configuration-{ordinal}",
        engine_configuration_identity=f"engine-configuration-{ordinal}",
        status="COMPLETED",
        result={
            "schema_version": "gridlab-run-evidence/v57",
            "provenance": {
                "computed": False,
                "required_sections": [],
                "unverified_sections": ["engine", "paired_cycles", "terminal_disposal"],
            },
            "submitted_configuration": {
                "submitted_identity": f"submitted-{ordinal}",
                "effective_identity": f"engine-configuration-{ordinal}",
                "summary": {"Grid levels": str(12 + ordinal)},
            },
            "dataset": {
                "selection": {
                    "dataset": {
                        "symbol": "SOLEUR",
                        "dataset_id": "dataset-57",
                        "quote_asset": "EUR",
                    },
                },
                "snapshot": {
                    "dataset_identity": "dataset-57",
                    "symbol": "SOLEUR",
                    "base_asset": "SOL",
                    "quote_asset": "EUR",
                },
            },
            "engine": {
                "symbol": "SOLEUR",
                "initial_cash": 250.0,
                "final_equity": 275.0,
                "fees_paid": 2.5,
                "metrics": {"total_return": 0.1, "max_drawdown": -0.04},
            },
            "paired_cycles": {
                "status": "computed",
                "available": True,
                "completed_cycle_count": 3,
            },
            "terminal_disposal": {
                "terminal_disposal_status": "not_triggered",
                "final_base_holdings": "1.25",
                "final_base_holdings_status": "retained_base_holdings",
            },
            "warnings": ["Test-only hand-authored values; not production evidence."],
        },
    )


def _benchmark_job(project_id: str, *, job_id: str, status: str = "COMPLETED") -> ResearchBenchmarkJob:
    identity = ResearchBenchmarkIdentity(
        kind="buy_and_hold",
        dataset="dataset-57",
        range="range-57",
        evaluation="evaluation-57",
        configuration="benchmark-configuration-57",
        allocation="allocation-57",
        starting_holdings="holdings-57",
        costs="costs-57",
        execution="execution-57",
        venue="venue-57",
        engine="gridlab-engine/57",
        build="gridlab-studio-backend/57",
        schema_identity="benchmark-schema-57",
        cache_key="benchmark-cache-57",
    )
    request = ResearchBenchmarkRequest(
        kind="buy_and_hold",
        data_selection_id="selection-57",
        dataset_identity="dataset-57",
        range_identity="range-57",
        configuration_identity="configuration-57",
        allocation={"quote": Decimal("250"), "quote_asset": "EUR"},
        engine_identity=identity.engine,
        build_identity=identity.build,
        schema_identity=identity.schema_identity,
        project_id=project_id,
    )
    artifact = ResearchBenchmarkArtifact(
        artifact_id="artifact-57",
        benchmark_kind="buy_and_hold",
        identity=identity,
        status="COMPLETED",
        metrics={
            "total_return": Decimal("0.08"),
            "final_equity": Decimal("270"),
            "max_drawdown": Decimal("-0.03"),
            "fees_paid": Decimal("0.50"),
            "final_base_holdings": Decimal("0"),
            "final_quote_holdings": Decimal("270"),
        },
        provenance={"computed": False, "source": "ticket57-test-fixture"},
        request=request,
        created_at=NOW - timedelta(minutes=5),
    )
    return ResearchBenchmarkJob(
        id=job_id,
        status=status,
        created_at=NOW - timedelta(minutes=6),
        updated_at=NOW,
        started_at=NOW - timedelta(minutes=5),
        completed_at=NOW if status == "COMPLETED" else None,
        progress=100 if status == "COMPLETED" else 10,
        phase=status,
        request=request,
        identity=identity,
        artifact=artifact if status == "COMPLETED" else None,
    )


def test_catalogue_preserves_job_families_terminal_states_and_project_scope(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    completed = _search_job(
        project.id,
        job_id="search-completed",
        trials=[_completed_trial(0), _completed_trial(1)],
    )
    partial = _search_job(
        project.id,
        job_id="search-partial",
        status="FAILED",
        trials=[_completed_trial(0), ResearchSearchTrial(
            ordinal=1,
            parameters={"grid.levels": 13},
            configuration_identity="candidate-configuration-1",
            status="FAILED",
            error="engine identity mismatch",
        )],
        winner_eligible=False,
    )
    interrupted = _search_job(
        project.id,
        job_id="search-interrupted",
        status="RESUMABLE",
        winner_eligible=False,
    )
    cancelled = _search_job(
        project.id, job_id="search-cancelled", status="CANCELLED", winner_eligible=False
    )
    failed = _search_job(
        project.id, job_id="search-failed", status="FAILED", winner_eligible=False
    )
    running = _search_job(
        project.id, job_id="search-running", status="RUNNING", winner_eligible=False
    )
    benchmark = _benchmark_job(project.id, job_id="benchmark-completed")
    foreign = _search_job("other-project", job_id="foreign-running", status="RUNNING")

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        for job in (completed, partial, interrupted, cancelled, failed, running, foreign):
            store.save_research_search_job(job)
        store.save_benchmark_job(benchmark)

        catalogue = build_results_catalogue(project.id, store)

    assert {item.job_type for item in catalogue.items} == {
        "benchmark",
        "parameter_search_family",
    }
    by_id = {item.job_id: item for item in catalogue.items}
    assert by_id["search-completed"].lifecycle == "completed"
    assert by_id["search-completed"].links.result is None
    assert by_id["search-completed"].candidates[0].links.result is not None
    assert by_id["search-completed"].search_summary.candidate_ordering == "trial_ordinal_no_ranking"
    assert by_id["search-completed"].search_summary.evaluated_trials == 2
    assert by_id["search-completed"].search_summary.failed_trials == 0
    assert by_id["search-completed"].search_summary.benchmark_identity == "benchmark-selection-57"
    assert by_id["search-partial"].lifecycle == "partial"
    assert by_id["search-partial"].source_status == "FAILED"
    assert by_id["search-interrupted"].lifecycle == "interrupted"
    assert by_id["search-cancelled"].lifecycle == "cancelled"
    assert by_id["search-failed"].lifecycle == "failed"
    assert by_id["search-running"].lifecycle == "running"
    assert by_id["benchmark-completed"].result_type == "benchmark_artifact"
    assert "foreign-running" not in by_id
    assert catalogue.supported_job_families == [
        "selected_configuration_run",
        "parameter_search_family",
        "benchmark",
    ]
    assert "legacy_adaptive_research_job" in catalogue.unsupported_job_families


def test_search_results_summary_records_selection_metric_identity(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _search_job(project.id, job_id="search-metric-evidence")
    preview = job.preview.model_copy(
        update={
            "stage_policy": {
                "version": "deterministic-staged-search/v2",
                "selection_metric": "median_quarterly_return",
                "selection_metric_identity": "median_quarterly_return/v1",
            }
        }
    )
    job = job.model_copy(update={"preview": preview})
    legacy_job = _search_job(project.id, job_id="search-legacy-metric-evidence")
    legacy_preview = legacy_job.preview.model_copy(
        update={"stage_policy": {"version": "deterministic-staged-search/v1"}}
    )
    legacy_job = legacy_job.model_copy(update={"preview": legacy_preview})

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        store.save_research_search_job(legacy_job)
        catalogue = build_results_catalogue(project.id, store)

    summary = next(item for item in catalogue.items if item.job_id == job.id).search_summary
    assert summary is not None
    assert summary.selection_metric_identity == "median_quarterly_return/v1"
    assert summary.candidate_ordering == "staged_hard_gated_ranking/v2"
    legacy_summary = next(
        item for item in catalogue.items if item.job_id == legacy_job.id
    ).search_summary
    assert legacy_summary is not None
    assert legacy_summary.selection_metric_identity is None
    assert legacy_summary.candidate_ordering == "staged_hard_gated_ranking/v1"


def test_results_catalogue_token_tracks_material_project_changes_only(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    other_project = _project("other-project")
    pending = _completed_trial().model_copy(
        update={"status": "PENDING", "result": None}
    )
    search = _search_job(
        project.id,
        job_id="search-token",
        status="QUEUED",
        trials=[pending],
        winner_eligible=False,
    )
    resumable = _search_job(
        project.id, job_id="search-resumable-token", status="RUNNING"
    )
    cancellation = _search_job(
        project.id, job_id="search-cancel-token", status="QUEUED"
    )
    foreign_search = _search_job(
        other_project.id, job_id="foreign-search-token", status="RUNNING"
    )
    worker_id = "ticket-139-worker"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_project(other_project)
        for job in (search, resumable, cancellation, foreign_search):
            store.save_research_search_job(job)

        claimed = store.claim_research_search_job(
            search.id, worker_id=worker_id, now=NOW
        )
        assert claimed is not None
        claimed = store.claim_research_search_trial(
            search.id, 0, worker_id=worker_id, now=NOW + timedelta(seconds=1)
        )
        assert claimed is not None
        token = store.research_results_catalogue_token(project.id)
        store.save_research_results_catalogue_cache(project.id, token, '{"items":[]}')

        other_token = store.research_results_catalogue_token(other_project.id)
        foreign_resumable = store.transition_research_search_job(
            foreign_search.id,
            status="RESUMABLE",
            updates={"phase": "INTERRUPTED"},
        )
        assert foreign_resumable is not None
        assert store.research_results_catalogue_token(project.id) == token

        current = store.get_research_search_job_status(search.id)
        assert current is not None
        heartbeat = store.heartbeat_research_search_job(
            search.id,
            worker_id=worker_id,
            work_completed=10,
            work_total=100,
            phase=current.phase,
            checkpoint="heartbeat-only-progress",
            now=NOW + timedelta(seconds=20),
        )
        assert heartbeat is not None
        assert store.research_results_catalogue_token(project.id) == token
        assert (
            store.get_research_results_catalogue_cache(project.id, token)
            == '{"items":[]}'
        )

        store.save_benchmark_job(
            _benchmark_job("other-project", job_id="foreign-benchmark-token")
        )
        assert store.research_results_catalogue_token(project.id) == token
        other_token = store.research_results_catalogue_token(other_project.id)

        store.save_benchmark_job(
            _benchmark_job(
                project.id, job_id="project-benchmark-token", status="RUNNING"
            )
        )
        benchmark_token = store.research_results_catalogue_token(project.id)
        assert benchmark_token != token
        running_benchmark = store.get_benchmark_job("project-benchmark-token")
        assert running_benchmark is not None
        store.save_benchmark_job(
            running_benchmark.model_copy(
                update={
                    "updated_at": NOW + timedelta(seconds=10),
                    "progress": 50,
                }
            )
        )
        assert store.research_results_catalogue_token(project.id) == benchmark_token
        assert store.research_results_catalogue_token(other_project.id) == other_token

        store.save_benchmark_job(
            _benchmark_job(project.id, job_id="project-benchmark-token")
        )
        completed_benchmark_token = store.research_results_catalogue_token(project.id)
        assert completed_benchmark_token != benchmark_token
        assert store.research_results_catalogue_token(other_project.id) == other_token

        before_resumable = completed_benchmark_token
        changed = store.transition_research_search_job(
            resumable.id,
            status="RESUMABLE",
            updates={"phase": "INTERRUPTED"},
        )
        assert changed is not None
        resumable_token = store.research_results_catalogue_token(project.id)
        assert resumable_token != before_resumable
        assert store.research_results_catalogue_token(other_project.id) == other_token

        before_cancel = resumable_token
        cancelled = store.cancel_research_search_job(
            cancellation.id, now=NOW + timedelta(seconds=30)
        )
        assert cancelled is not None
        cancel_token = store.research_results_catalogue_token(project.id)
        assert cancel_token != before_cancel
        assert store.research_results_catalogue_token(other_project.id) == other_token

        before_trial = cancel_token
        completed_trial = pending.model_copy(update={"status": "COMPLETED"})
        sealed = store.seal_research_search_trial(
            search.id,
            0,
            completed_trial,
            worker_id=worker_id,
            now=NOW + timedelta(seconds=40),
        )
        assert sealed is not None
        trial_token = store.research_results_catalogue_token(project.id)
        assert trial_token != before_trial
        assert store.research_results_catalogue_token(other_project.id) == other_token

        finalized = store.finalize_research_search_job(
            search.id, worker_id=worker_id, now=NOW + timedelta(seconds=50)
        )
        assert finalized is not None
        assert store.research_results_catalogue_token(project.id) != trial_token
        assert store.research_results_catalogue_token(other_project.id) == other_token


def test_results_catalogue_http_refreshes_after_search_lifecycle_transition(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "startup.sqlite3"))
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(
        project.id,
        job_id="search-http-resumable",
        status="RESUMABLE",
        winner_eligible=False,
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            first = client.get(
                f"/api/studio/research/projects/{project.id}/results/catalogue"
            )
            assert first.status_code == 200, first.text
            assert first.json()["items"][0]["lifecycle"] == "interrupted"

            with SqliteStudioRunStore(database) as store:
                resumed = store.transition_research_search_job(
                    search.id,
                    status="RUNNING",
                    updates={"phase": "EXECUTING"},
                    now=NOW + timedelta(seconds=1),
                )
                assert resumed is not None

            second = client.get(
                f"/api/studio/research/projects/{project.id}/results/catalogue"
            )
            assert second.status_code == 200, second.text
            assert second.json()["items"][0]["lifecycle"] == "running"
    finally:
        app.dependency_overrides.clear()


def test_completed_job_without_immutable_result_is_stale(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    stale = _search_job(
        project.id,
        job_id="search-stale",
        trials=[_completed_trial(0).model_copy(update={"result": None})],
        winner_eligible=True,
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(stale)
        item = build_results_catalogue(project.id, store).items[0]

    assert item.lifecycle == "stale"
    assert item.failure_reason == "Completed search evidence is missing from its immutable trial record."
    assert item.links.result is None


def test_selected_candidate_overview_preserves_fixture_metrics_and_gate_state(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-completed", trials=[_completed_trial()])
    benchmark = _benchmark_job(project.id, job_id="benchmark-completed")
    selection = ResearchBenchmarkSelection(
        selection_id="benchmark-selection-57",
        project_id=project.id,
        project_revision=7,
        artifact_ids=[benchmark.artifact.artifact_id],
        created_at=NOW,
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        store.save_benchmark_job(benchmark)
        store.save_benchmark_artifact(benchmark.artifact)
        store.save_benchmark_selection(selection)

        detail = build_search_trial_result(project.id, search.id, 0, store)

    assert detail.result_id.startswith("research-result:")
    assert detail.overview.net_return == Decimal("0.1")
    assert detail.overview.max_drawdown == Decimal("-0.04")
    assert any("no recorded causal marking policy" in item for item in detail.overview.limitations)
    assert detail.overview.fees_paid == Decimal("2.5")
    assert detail.overview.completed_paired_cycles == 3
    assert detail.overview.terminal_result.status == "not_triggered"
    assert detail.overview.inventory.final_base_holdings == Decimal("1.25")
    assert detail.overview.inventory.base_asset == "SOL"
    assert detail.overview.inventory.quote_asset == "EUR"
    assert detail.overview.hard_gate_state.outcome == "NOT_EVALUATED"
    assert detail.benchmark_comparison.compatible is False
    assert detail.benchmark_comparison.differences == []
    assert detail.benchmark_comparison.mismatches["provenance"] == ["artifact-57"]
    assert detail.provenance.computed is False
    assert detail.sections == [
        "overview",
        "grid_and_trades",
        "performance",
        "regimes_and_adaptation",
        "robustness",
        "evidence_and_audit",
        "compare",
    ]

    robustness_state = next(
        state for state in detail.section_states if state.key == "robustness"
    )
    assert robustness_state.reason == (
        "Review this candidate's robustness evidence in the candidate evidence panel."
    )
    assert all("later ticket" not in item.lower() for item in detail.limitations)
    assert all("Ticket 59" not in item for item in detail.limitations)


def test_selected_result_projection_is_reused_without_reloading_heavy_job(
    tmp_path: Path, monkeypatch
):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-cached", trials=[_completed_trial()])

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        first = build_search_trial_result(project.id, search.id, 0, store)

        def fail_if_reloaded(*_args, **_kwargs):
            raise AssertionError("the heavy search job should not be reloaded on a cache hit")

        monkeypatch.setattr(store, "get_research_search_job", fail_if_reloaded)
        second = build_search_trial_result(
            project.id,
            search.id,
            0,
            store,
            expected_result_id=first.result_id,
        )

    assert second == first


def test_result_identity_binds_the_persisted_evidence_payload(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    original = _completed_trial()
    changed_result = dict(original.result)
    changed_result["engine"] = {
        **changed_result["engine"],
        "final_equity": 999.0,
    }
    changed = original.model_copy(update={"result": changed_result})
    original_job = _search_job(
        project.id, job_id="search-identity", trials=[original]
    )

    original_result_id = trial_result_id(original_job, original, original.result)
    changed_result_id = trial_result_id(original_job, original, changed.result)
    assert original_result_id != changed_result_id

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(original_job)
        first_id = build_results_catalogue(project.id, store).items[0].candidates[0].result_id
        store.save_research_search_job(
            _search_job(project.id, job_id="search-identity", trials=[changed])
        )
        second_id = build_results_catalogue(project.id, store).items[0].candidates[0].result_id

    assert first_id == original_result_id
    assert second_id == first_id


def test_incompatible_benchmark_evidence_is_not_compared(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-completed", trials=[_completed_trial()])
    benchmark = _benchmark_job(project.id, job_id="benchmark-completed")
    incompatible_artifact = benchmark.artifact.model_copy(
        update={"eligible_for_comparison": False}
    )
    selection = ResearchBenchmarkSelection(
        selection_id="benchmark-selection-57",
        project_id=project.id,
        project_revision=7,
        artifact_ids=[incompatible_artifact.artifact_id],
        created_at=NOW,
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        store.save_benchmark_job(benchmark.model_copy(update={"artifact": incompatible_artifact}))
        store.save_benchmark_artifact(incompatible_artifact)
        store.save_benchmark_selection(selection)
        detail = build_search_trial_result(project.id, search.id, 0, store)

    assert detail.benchmark_comparison.compatible is False
    assert detail.benchmark_comparison.differences == []
    assert detail.benchmark_comparison.mismatches["eligibility"] == ["artifact-57"]


def test_exact_result_identity_mismatch_fails_instead_of_falling_back(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-completed", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        with pytest.raises(ResultIdentityMismatchError, match="does not match"):
            build_search_trial_result(
                project.id,
                search.id,
                0,
                store,
                expected_result_id="research-result:stale-browser-memory",
            )


def test_benchmark_artifact_opens_as_its_own_result_family(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    benchmark = _benchmark_job(project.id, job_id="benchmark-detail")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_benchmark_job(benchmark)
        store.save_benchmark_artifact(benchmark.artifact)
        detail = build_benchmark_result(project.id, benchmark.id, store)

    assert detail.job_type == "benchmark"
    assert detail.result_id == "artifact-57"
    assert detail.candidate_ordinal is None
    assert detail.overview.net_return == Decimal("0.08")
    assert detail.overview.final_equity == Decimal("270")
    assert detail.overview.fees_paid == Decimal("0.50")
    assert detail.provenance.source == "ticket57-test-fixture"
    assert detail.identities.schema_identity == "benchmark-schema-57"


def test_benchmark_artifact_deep_link_refuses_wrong_identity(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    benchmark = _benchmark_job(project.id, job_id="benchmark-detail")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_benchmark_job(benchmark)
        with pytest.raises(ResultIdentityMismatchError, match="does not match"):
            build_benchmark_result(
                project.id,
                benchmark.id,
                store,
                expected_artifact_id="artifact-other",
            )


def test_results_catalogue_and_exact_candidate_are_available_through_http(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-http", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    client = TestClient(app)
    try:
        catalogue = client.get(
            f"/api/studio/research/projects/{project.id}/results/catalogue"
        )
        assert catalogue.status_code == 200, catalogue.text
        item = catalogue.json()["items"][0]
        result_id = item["candidates"][0]["result_id"]
        detail = client.get(
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{search.id}/trials/0",
            params={"result_id": result_id},
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["result_id"] == result_id
        assert detail.json()["identities"]["family"] == search.identity.family
        assert detail.json()["overview"]["display"]["net_return"] == "10.00%"
    finally:
        app.dependency_overrides.clear()


def test_http_deep_link_refuses_wrong_result_identity(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    search = _search_job(project.id, job_id="search-http", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    client = TestClient(app)
    try:
        response = client.get(
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{search.id}/trials/0",
            params={"result_id": "research-result:wrong"},
        )
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["code"] == "result_identity_mismatch"
        assert detail["retryable"] is False
    finally:
        app.dependency_overrides.clear()
