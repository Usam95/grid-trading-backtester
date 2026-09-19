"""Focused Ticket 91 coverage for the persistent V2 durable-job summary."""

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend import benchmark_registry
from backend.app import app
from backend.benchmark_registry import completed_artifact
from backend.schemas import ResearchBenchmarkJob
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket55_benchmark_registry import request as benchmark_request
from test_ticket56_parameter_search import _inputs
from test_ticket64_research_job_lifecycle import _job


def test_summary_reuses_store_lifecycle_and_excludes_heavy_bodies(tmp_path: Path) -> None:
    database, search_job = _job(tmp_path)
    project, _selection, _configuration, _benchmark = _inputs()
    now = datetime.now(timezone.utc)
    search_job = search_job.model_copy(
        update={
            "status": "RESUMABLE",
            "phase": "INTERRUPTED",
            "checkpoint": "trial-0-sealed",
            "updated_at": now,
            "trials": [
                search_job.trials[0].model_copy(update={"result": {"huge": "artifact-body"}})
            ],
        }
    )
    request = benchmark_request(project_id=project.id)
    artifact = completed_artifact(request, {"total_return": 0.1}).model_copy(
        update={"artifact_id": "artifact-ticket91"}
    )
    benchmark_job = ResearchBenchmarkJob(
        id="shared-job-id",
        status="COMPLETED",
        created_at=now,
        updated_at=now,
        completed_at=now,
        progress=100,
        phase="SEALED",
        checkpoint="benchmark-artifact-sealed",
        request=request,
        identity=benchmark_registry.benchmark_identity(request),
        artifact=artifact,
    )
    other_project = project.model_copy(update={"id": "project-other"})
    other_request = benchmark_request(project_id=other_project.id)
    other_job = benchmark_job.model_copy(
        update={
            "request": other_request,
            "identity": benchmark_registry.benchmark_identity(other_request),
            # Deliberately overlap the search identifier across job families.
            # The store keeps each family in its own authoritative table, so
            # this proves project/family scoping without replacing the first
            # benchmark row.
            "id": search_job.id,
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_project(other_project)
        running = store.claim_research_search_job(search_job.id, worker_id="ticket91-worker")
        assert running is not None
        store.save_research_search_job(
            search_job.model_copy(update={"worker_id": running.worker_id})
        )
        store.save_benchmark_job(benchmark_job)
        store.save_benchmark_job(other_job)
        summary = store.list_project_durable_job_summaries(project.id)

    assert summary.project_id == project.id
    assert {job.family for job in summary.jobs} == {"search", "benchmark"}
    by_family = {job.family: job for job in summary.jobs}
    assert by_family["search"].id == search_job.id
    assert by_family["search"].state == "INTERRUPTED"
    assert "resume" in by_family["search"].reason.lower()
    assert by_family["benchmark"].id == "shared-job-id"
    assert by_family["benchmark"].artifact_id == "artifact-ticket91"
    assert all(job.project_id == project.id for job in summary.jobs)
    serialized = summary.model_dump(mode="json")
    assert "artifact" not in serialized
    assert "trials" not in serialized

    with SqliteStudioRunStore(database) as store:
        other_summary = store.list_project_durable_job_summaries(other_project.id)
    assert [(job.family, job.id) for job in other_summary.jobs] == [
        ("benchmark", search_job.id)
    ]


def test_summary_route_is_project_scoped_and_backend_owned(tmp_path: Path) -> None:
    database, search_job = _job(tmp_path)
    project, _selection, _configuration, _benchmark = _inputs()
    now = datetime.now(timezone.utc)
    request = benchmark_request(project_id=project.id)
    artifact = completed_artifact(request, {"total_return": 0.1}).model_copy(
        update={"artifact_id": "artifact-ticket91-route"}
    )
    benchmark_job = ResearchBenchmarkJob(
        id="benchmark-ticket91-route",
        status="FAILED",
        created_at=now,
        updated_at=now,
        progress=42,
        phase="REPLAYING",
        checkpoint="benchmark-inputs-bound",
        error="Backend rejected the declared range.",
        request=request,
        identity=benchmark_registry.benchmark_identity(request),
        artifact=artifact,
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_benchmark_job(benchmark_job)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).get(
            f"/api/studio/research/projects/{project.id}/durable-jobs/summary"
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["project_id"] == project.id
    assert any(job["id"] == search_job.id for job in body["jobs"])
    assert any(job["id"] == benchmark_job.id and job["state"] == "FAILED" for job in body["jobs"])
    assert all(job["project_id"] == project.id for job in body["jobs"])
    assert all("trials" not in job and "result" not in job for job in body["jobs"])
