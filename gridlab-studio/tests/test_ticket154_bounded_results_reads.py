from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from backend.schemas import (
    ResearchBenchmarkArtifact,
    ResearchBenchmarkIdentity,
    ResearchBenchmarkJob,
    ResearchBenchmarkRequest,
    ResearchProject,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
)
from backend.research_results import build_results_catalogue
from backend.studio_runs import SqliteStudioRunStore


NOW = datetime(2026, 8, 30, 8, 0, tzinfo=timezone.utc)


def _benchmark_job(project_id: str, *, job_id: str) -> ResearchBenchmarkJob:
    identity = ResearchBenchmarkIdentity(
        kind="buy_and_hold",
        dataset="dataset-154",
        range="range-154",
        evaluation="evaluation-154",
        configuration="configuration-154",
        allocation="allocation-154",
        starting_holdings="holdings-154",
        costs="costs-154",
        execution="execution-154",
        venue="venue-154",
        engine="gridlab-engine/154",
        build="gridlab-studio-backend/154",
        schema_identity="benchmark-schema-154",
        cache_key="benchmark-cache-154",
    )
    request = ResearchBenchmarkRequest(
        kind="buy_and_hold",
        data_selection_id="selection-154",
        dataset_identity=identity.dataset,
        range_identity=identity.range,
        configuration_identity=identity.configuration,
        allocation={"quote": Decimal("250"), "quote_asset": "EUR"},
        engine_identity=identity.engine,
        build_identity=identity.build,
        schema_identity=identity.schema_identity,
        project_id=project_id,
    )
    artifact = ResearchBenchmarkArtifact(
        artifact_id="artifact-154",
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
        provenance={"computed": False, "source": "ticket154-test-fixture"},
        request=request,
        created_at=NOW - timedelta(minutes=5),
    )
    return ResearchBenchmarkJob(
        id=job_id,
        status="COMPLETED",
        created_at=NOW - timedelta(minutes=6),
        updated_at=NOW,
        started_at=NOW - timedelta(minutes=5),
        completed_at=NOW,
        progress=100,
        phase="COMPLETED",
        request=request,
        identity=identity,
        artifact=artifact,
    )


def _search_job(
    project_id: str,
    *,
    job_id: str,
    status: str,
    updated_at: datetime,
) -> ResearchSearchJob:
    preview = ResearchSearchPreview(
        valid=True,
        project_id=project_id,
        project_revision=1,
        execution_mode="parameter_search",
        engine_identity="gridlab-engine/154",
        build_identity="gridlab-studio-backend/154",
        dataset_identity="dataset-154",
        range_identity="range-154",
        configuration_identity="configuration-154",
        benchmark_identity="benchmark-selection-154",
        family_identity=f"family-{job_id}",
        raw_combination_count=1,
        evaluated_trial_budget=1,
        generated_trial_count=1,
    )
    return ResearchSearchJob(
        id=job_id,
        status=status,
        created_at=NOW - timedelta(days=1),
        updated_at=updated_at,
        started_at=NOW - timedelta(hours=1),
        completed_at=updated_at if status == "COMPLETED" else None,
        progress=100 if status == "COMPLETED" else 25,
        phase=status,
        project_id=project_id,
        request=ResearchSearchRequest(
            expected_revision=1,
            execution_mode="parameter_search",
            domains=[],
            trial_budget=1,
        ),
        preview=preview,
        identity=ResearchSearchIdentity(
            code="code-154",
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
        trials=[],
        planned_trials=1,
        attempted_trials=0,
        completed_trials=0,
        failed_trials=0,
        winner_eligible=False,
    )


def test_benchmark_registry_reads_filter_project_in_sql(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project_id = "project-154"
    local_job = _benchmark_job(project_id, job_id="benchmark-local")
    foreign_job = _benchmark_job("other-project", job_id="benchmark-foreign")
    foreign_artifact = foreign_job.artifact.model_copy(
        update={"artifact_id": "artifact-foreign"}
    )
    statements: list[str] = []

    with SqliteStudioRunStore(database) as store:
        store.save_benchmark_job(local_job)
        store.save_benchmark_job(foreign_job)
        store.save_benchmark_artifact(local_job.artifact)
        store.save_benchmark_artifact(foreign_artifact)
        store._connection.set_trace_callback(statements.append)

        jobs = store.list_benchmark_jobs(project_id)
        artifacts = store.list_benchmark_artifacts(project_id)
        latest = store.latest_benchmark_artifact_by_cache_key(
            local_job.identity.cache_key, project_id=project_id
        )

    assert [job.id for job in jobs] == [local_job.id]
    assert [artifact.artifact_id for artifact in artifacts] == [
        local_job.artifact.artifact_id
    ]
    assert latest is not None
    assert latest.artifact_id == local_job.artifact.artifact_id
    assert sum(
        "json_extract(payload_json, '$.request.project_id') = 'project-154'"
        in statement
        for statement in statements
    ) == 3


def test_results_catalogue_loads_only_benchmark_jobs_from_project(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = ResearchProject(
        id="project-154-catalogue",
        name="Ticket 154 results",
        revision=1,
        lifecycle_state="completed",
        resume_step="results",
        created_at=NOW - timedelta(days=1),
        updated_at=NOW,
    )
    local_job = _benchmark_job(project.id, job_id="benchmark-local")
    foreign_job = _benchmark_job("other-project", job_id="benchmark-foreign")

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_benchmark_job(local_job)
        store.save_benchmark_job(foreign_job)
        catalogue = build_results_catalogue(project.id, store)

    assert [item.job_id for item in catalogue.items] == [local_job.id]
    assert catalogue.items[0].job_type == "benchmark"


def test_search_status_pages_show_active_jobs_before_recent_history(
    tmp_path: Path,
):
    database = tmp_path / "studio.sqlite3"
    project_id = "project-154-status"
    jobs = (
        _search_job(
            project_id,
            job_id="search-active",
            status="RUNNING",
            updated_at=NOW - timedelta(minutes=10),
        ),
        _search_job(
            project_id,
            job_id="search-recent",
            status="COMPLETED",
            updated_at=NOW - timedelta(minutes=1),
        ),
        _search_job(
            project_id,
            job_id="search-older",
            status="COMPLETED",
            updated_at=NOW - timedelta(days=1),
        ),
        _search_job(
            "other-project",
            job_id="search-foreign",
            status="RUNNING",
            updated_at=NOW,
        ),
    )

    with SqliteStudioRunStore(database) as store:
        for job in jobs:
            store.save_research_search_job(job)
        first_page = store.list_research_search_job_operator_statuses(
            project_id, limit=1, offset=0
        )
        second_page = store.list_research_search_job_operator_statuses(
            project_id, limit=1, offset=1
        )
        third_page = store.list_research_search_job_operator_statuses(
            project_id, limit=1, offset=2
        )

    assert [job.id for job in first_page] == ["search-active"]
    assert [job.id for job in second_page] == ["search-recent"]
    assert [job.id for job in third_page] == ["search-older"]
