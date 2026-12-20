from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend import app as app_module
from backend.app import app
from backend.research_artifacts import ResultArtifactIntegrityError
from backend.research_results import StaleResultError
from backend.research_search import materialize_job, materialize_public_job
from backend.research_search_service import ResearchSearchTransientServiceError
from backend.schemas import (
    ResearchProject,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
SECRET_DETAIL = "private_store_path=C:\\research\\sealed.sqlite3"


class _Store:
    def __init__(self, job: ResearchSearchJob | None = None):
        self.job = job

    def get_research_search_job_operator_status(self, job_id: str):
        return self.job if self.job is not None and self.job.id == job_id else None


def _client(monkeypatch, store: _Store | None = None) -> TestClient:
    monkeypatch.setitem(app.dependency_overrides, studio_run_store, lambda: store or _Store())
    monkeypatch.setattr(app_module, "_project_or_404", lambda _project_id, _store: None)
    monkeypatch.setattr(
        app_module, "_research_project_or_404", lambda _project_id, _store: None
    )
    return TestClient(app)


def _resumable_job() -> ResearchSearchJob:
    request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="selected_configuration",
    )
    preview = ResearchSearchPreview(
        valid=True,
        project_id="project-152",
        project_revision=1,
        execution_mode="selected_configuration",
        engine_identity="engine-152",
        build_identity="build-152",
        dataset_identity="dataset-152",
        range_identity="range-152",
        configuration_identity="configuration-152",
        raw_combination_count=1,
        evaluated_trial_budget=1,
        generated_trial_count=1,
    )
    trial = ResearchSearchTrial(
        ordinal=0,
        configuration_identity="trial-configuration-152",
        status="FAILED",
        error=f"RuntimeError: {SECRET_DETAIL}",
    )
    return ResearchSearchJob(
        id="search-152",
        status="RESUMABLE",
        created_at=NOW,
        updated_at=NOW,
        progress=20,
        phase="FAILED",
        error=f"OSError: {SECRET_DETAIL}",
        project_id="project-152",
        request=request,
        preview=preview,
        identity=ResearchSearchIdentity(
            code="search-152",
            engine_identity=preview.engine_identity,
            build_identity=preview.build_identity,
            project="project-152",
            configuration=preview.configuration_identity,
            dataset=preview.dataset_identity,
            range=preview.range_identity,
            family="family-152",
            request="request-152",
            cache_key="cache-152",
        ),
        trials=[trial],
        worker_history=[{"phase": "FAILED", "error": f"RuntimeError: {SECRET_DETAIL}"}],
        failure_kind="transient",
    )


def test_search_request_validation_returns_safe_typed_error(monkeypatch):
    client = _client(monkeypatch)

    response = client.post(
        "/api/studio/research/projects/project-152/search/jobs",
        json={
            "expected_revision": 1,
            "execution_mode": "parameter_search",
            "stage_budgets": {"private_stage_name": 1},
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_search_plan"
    assert detail["retryable"] is False
    assert "Review the Search preview" in detail["guidance"]
    assert "private_stage_name" not in response.text


def test_retryable_search_service_error_returns_safe_retry_guidance(monkeypatch):
    client = _client(monkeypatch)

    def fail_create(*_args, **_kwargs):
        raise ResearchSearchTransientServiceError(SECRET_DETAIL)

    monkeypatch.setattr(app_module.research_search_service, "create", fail_create)
    response = client.post(
        "/api/studio/research/projects/project-152/search/jobs",
        json={"expected_revision": 1, "execution_mode": "selected_configuration"},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "research_temporarily_unavailable"
    assert detail["retryable"] is True
    assert "refresh the job list" in detail["guidance"]
    assert SECRET_DETAIL not in response.text


def test_stale_result_route_returns_safe_recovery_error(monkeypatch):
    client = _client(monkeypatch)

    def stale_result(*_args, **_kwargs):
        raise StaleResultError(SECRET_DETAIL)

    monkeypatch.setattr(app_module, "build_search_trial_result", stale_result)
    response = client.get(
        "/api/studio/research/projects/project-152/results/search-jobs/search-152/trials/0"
    )

    assert response.status_code == 410
    detail = response.json()["detail"]
    assert detail["code"] == "stale_result"
    assert detail["retryable"] is False
    assert "Refresh Results" in detail["guidance"]
    assert SECRET_DETAIL not in response.text


def test_integrity_route_keeps_exception_detail_in_logs_only(monkeypatch, caplog):
    client = _client(monkeypatch)

    def corrupt_result(*_args, **_kwargs):
        raise ResultArtifactIntegrityError(SECRET_DETAIL)

    monkeypatch.setattr(app_module, "build_search_trial_result", corrupt_result)
    caplog.set_level(logging.INFO, logger="backend.app")
    response = client.get(
        "/api/studio/research/projects/project-152/results/search-jobs/search-152/trials/0"
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["code"] == "result_integrity_failure"
    assert detail["retryable"] is False
    assert "cannot be displayed safely" in detail["message"]
    assert SECRET_DETAIL not in response.text
    assert SECRET_DETAIL in caplog.text


def test_search_job_projection_hides_raw_failure_but_keeps_retry_contract(monkeypatch):
    job = _resumable_job()
    client = _client(monkeypatch, _Store(job))

    response = client.get(
        "/api/studio/research/projects/project-152/search/jobs/search-152"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["failure"]["code"] == "search_job_retryable_failure"
    assert body["failure"]["retryable"] is True
    assert "Resume this job" in body["failure"]["guidance"]
    assert "configured attempt budget" in body["error"]
    assert body["trials"][0]["failure"]["code"] == "trial_execution_failed"
    assert SECRET_DETAIL not in str(body["worker_history"])
    assert SECRET_DETAIL not in response.text
    assert SECRET_DETAIL in job.error
    assert SECRET_DETAIL in job.trials[0].error


def test_internal_search_materialization_keeps_persisted_diagnostics_raw():
    job = _resumable_job()

    internal = materialize_job(job)
    public = materialize_public_job(job)

    assert SECRET_DETAIL in internal.error
    assert SECRET_DETAIL in internal.trials[0].error
    assert public.failure is not None
    assert SECRET_DETAIL not in public.error
    assert SECRET_DETAIL not in public.trials[0].error


def test_durable_job_summary_keeps_search_failure_safe(tmp_path: Path):
    project = ResearchProject(
        id="project-152",
        name="Ticket 152",
        revision=1,
        lifecycle_state="draft",
        resume_step="data",
        created_at=NOW,
        updated_at=NOW,
    )
    job = _resumable_job()
    database = tmp_path / "studio.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        summary = store.list_project_durable_job_summaries(project.id)
        persisted = store.get_research_search_job_status(job.id)

    item = next(item for item in summary.jobs if item.family == "search")
    assert item.failure is not None
    assert item.failure.code == "search_job_retryable_failure"
    assert item.failure.retryable is True
    assert "Resume this job" in item.failure.guidance
    assert "configured attempt budget" in item.reason
    assert SECRET_DETAIL not in summary.model_dump_json()
    assert persisted is not None
    assert SECRET_DETAIL in persisted.error
