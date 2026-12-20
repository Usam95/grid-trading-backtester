"""Regression coverage for Ticket 64's durable search lifecycle."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from backend.research_search import build_search_identity, build_search_plan
import backend.research_search as search_module
from backend.schemas import ResearchSearchDomain, ResearchSearchJob, ResearchSearchRequest
from backend.studio_runs import SqliteStudioRunStore
import backend.research_search_service as service_module
from backend import benchmark_registry
from backend.benchmark_registry import completed_artifact
from backend.app import app
from backend.schemas import ResearchBenchmarkRequest
from test_ticket56_parameter_search import (
    _complete_buy_and_hold_metrics,
    _persisted_client,
)

from test_ticket56_parameter_search import _inputs


def _job(tmp_path: Path, *, statuses: list[str] | None = None) -> tuple[Path, ResearchSearchJob]:
    project, selection, configuration, benchmark = _inputs()
    benchmark_request = ResearchBenchmarkRequest(
        kind="buy_and_hold",
        data_selection_id=selection.selection_id,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        configuration_identity=configuration.configuration_id,
        configuration_economic_identity=benchmark_registry.economic_configuration_identity(
            configuration.effective
        ),
        allocation={
            "quote": configuration.effective["initial_cash"],
            "quote_asset": selection.quote_asset,
        },
        starting_holdings={
            "base": 0,
            "quote": configuration.effective["initial_cash"],
            "quote_asset": selection.quote_asset,
            "bootstrap": configuration.effective.get("bootstrap", {}),
        },
        costs=configuration.effective.get("fees", {}),
        execution={
            "fill": configuration.effective.get("fill", {}),
            "slippage": configuration.effective.get("slippage", {}),
        },
        venue=configuration.effective.get("exchange_rules", {}),
        engine_identity=benchmark_registry.ENGINE_IDENTITY,
        build_identity=benchmark_registry.BUILD_IDENTITY,
        schema_identity=benchmark_registry.SCHEMA_IDENTITY,
        project_id=project.id,
    )
    benchmark_artifact = completed_artifact(
        benchmark_request,
        _complete_buy_and_hold_metrics(benchmark_request),
    ).model_copy(update={"artifact_id": "artifact-56"})
    benchmark = benchmark.model_copy(update={"artifact_ids": [benchmark_artifact.artifact_id]})
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search" if statuses and len(statuses) > 1 else "selected_configuration",
        trial_budget=max(1, len(statuses or ["PENDING"])),
        domains=(
            [ResearchSearchDomain(path="grid.levels", values=[8, 12, 16, 20, 24])]
            if statuses and len(statuses) > 1
            else []
        ),
    )
    preview, trials = build_search_plan(project, selection, configuration, benchmark, request)
    if statuses is not None:
        trials = [trial.model_copy(update={"status": status}) for trial, status in zip(trials, statuses)]
    identity = build_search_identity(preview, request)
    now = datetime.now(timezone.utc)
    job = ResearchSearchJob(
        id="ticket64-job",
        status="QUEUED",
        created_at=now,
        updated_at=now,
        progress=0,
        phase="QUEUED",
        project_id=project.id,
        request=request,
        preview=preview,
        identity=identity,
        trials=trials,
    )
    database = tmp_path / "studio.sqlite3"
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        store.save_benchmark_artifact(benchmark_artifact)
    return database, job


def test_queued_cancellation_is_terminal_and_does_not_attempt_trial(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        cancelled = store.cancel_research_search_job(job.id)
        assert cancelled is not None
        assert cancelled.status == "CANCELLED"
        assert cancelled.attempted_trials == 0
        assert cancelled.completed_trials == 0
        assert cancelled.winner_eligible is False
        assert store.cancel_research_search_job(job.id) == cancelled


def test_cancellation_during_trial_seals_attempt_then_cancels_family(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    worker = "worker-a"
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id=worker) is not None
        claimed = store.claim_research_search_trial(job.id, 0, worker_id=worker)
        assert claimed is not None
        assert claimed.attempted_trials == 1
        assert claimed.progress >= 10
        assert store.cancel_research_search_job(job.id).status == "CANCELLING"
        sealed_trial = claimed.trials[0].model_copy(update={"status": "COMPLETED", "result": {"real": True}})
        cancelled = store.seal_research_search_trial(
            job.id, 0, sealed_trial, worker_id=worker
        )
        assert cancelled is not None
        assert cancelled.status == "CANCELLED"
        assert cancelled.trials[0].status == "COMPLETED"
        assert cancelled.attempted_trials == 1
        assert cancelled.completed_trials == 1
        assert cancelled.progress < 100
        assert cancelled.winner_eligible is False
        assert store.cancel_research_search_job(job.id) == cancelled


def test_cancelling_job_cannot_be_claimed_or_revived_on_restart(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        cancelling = job.model_copy(update={"status": "CANCELLING", "phase": "CANCELLING"})
        store.save_research_search_job(cancelling)
        assert store.claim_research_search_job(job.id, worker_id="startup") is None
        finalized = store.finalize_cancelling_research_search_job(job.id)
        assert finalized is not None and finalized.status == "CANCELLED"


def test_restart_claims_queued_and_resumable_work(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        queued = store.claim_research_search_job(job.id, worker_id="queued-worker")
        assert queued is not None and queued.status == "RUNNING"

    resumable = job.model_copy(update={"status": "RESUMABLE", "phase": "FAILED"})
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(resumable)
        resumed = store.claim_research_search_job(job.id, worker_id="resume-worker")
        assert resumed is not None and resumed.status == "RUNNING"


def test_transition_policy_rejects_cancelling_to_running(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job.model_copy(update={"status": "CANCELLING"}))
        try:
            store.transition_research_search_job(job.id, status="RUNNING")
        except ValueError as exc:
            assert "CANCELLING -> RUNNING" in str(exc)
        else:  # pragma: no cover - protects the one-way policy contract
            raise AssertionError("cancellation must never transition back to running")


def test_partial_family_counts_keep_pending_out_of_attempted_and_failed(tmp_path: Path) -> None:
    database, job = _job(tmp_path, statuses=["PENDING"])
    # Expand a deterministic ledger to cover every accounting category.
    trials = [
        job.trials[0].model_copy(update={"ordinal": 0, "status": "PENDING"}),
        job.trials[0].model_copy(update={"ordinal": 1, "status": "COMPLETED"}),
        job.trials[0].model_copy(update={"ordinal": 2, "status": "FAILED"}),
        job.trials[0].model_copy(update={"ordinal": 3, "status": "INVALID"}),
        job.trials[0].model_copy(update={"ordinal": 4, "status": "DUPLICATE"}),
    ]
    partial = job.model_copy(update={
        "preview": job.preview.model_copy(update={"generated_trial_count": 5}),
        "trials": trials,
    })
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(partial)
        refreshed = store.refresh_research_search_job_counts(job.id)
        assert refreshed is not None
        assert refreshed.planned_trials == 5
        assert refreshed.attempted_trials == 2
        assert refreshed.completed_trials == 1
        assert refreshed.failed_trials == 1
        assert refreshed.invalid_trials == 1
        assert refreshed.duplicate_trials == 1


def test_two_workers_claim_one_job_and_completed_checkpoint_is_not_reexecuted(tmp_path: Path, monkeypatch) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        first = store.claim_research_search_job(job.id, worker_id="first")
        second = store.claim_research_search_job(job.id, worker_id="second")
        assert first is not None
        assert second is None
        completed = first.trials[0].model_copy(
            update={"status": "COMPLETED", "execution_state": "executed"}
        )
        sealed = store.seal_research_search_trial(job.id, 0, completed, worker_id="first")
        assert sealed is not None
        finished = store.finalize_research_search_job(job.id, worker_id="first")
        assert finished is not None and finished.status == "COMPLETED"

    # A second worker sees the terminal row and cannot acquire it.
    with SqliteStudioRunStore(database) as store:
        operator_status = store.get_research_search_job_operator_status(job.id, trial_limit=0)
        assert operator_status is not None
        assert operator_status.executed_trials == 1
        assert operator_status.reused_trials == 0
        assert store.claim_research_search_job(job.id, worker_id="restart") is None


def test_stale_claim_can_resume_without_reviving_cancellation(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    stale = job.model_copy(update={
        "status": "RUNNING",
        "worker_id": "dead-worker",
        "claimed_at": datetime.now(timezone.utc) - timedelta(hours=1),
    })
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(stale)
        reclaimed = store.claim_research_search_job(job.id, worker_id="restart", lease_seconds=30)
        assert reclaimed is not None
        assert reclaimed.status == "RUNNING"
        assert reclaimed.worker_id == "restart"


def test_search_worker_uses_typed_failures_and_persisted_retry_limit(
    tmp_path: Path, monkeypatch
) -> None:
    database, job = _job(tmp_path)
    job = job.model_copy(update={"max_attempts": 2})
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)

    def transient_identity_failure(_project_id, _store):
        raise OSError("identity service temporarily unavailable")

    monkeypatch.setattr(service_module, "_dependencies", transient_identity_failure)
    for attempt in range(1, 3):
        service_module.execute_research_search_job(job.id, database)
        # A new store instance simulates the worker's next process/restart.
        with SqliteStudioRunStore(database) as store:
            recovered = store.get_research_search_job(job.id)
        assert recovered is not None
        assert recovered.attempt_count == attempt
        assert recovered.max_attempts == 2
        assert recovered.failure_kind == "transient"
        assert recovered.status == ("FAILED" if attempt == 2 else "RESUMABLE")

    # Once the persisted budget is exhausted, another restart cannot dispatch.
    service_module.execute_research_search_job(job.id, database)
    with SqliteStudioRunStore(database) as store:
        exhausted = store.get_research_search_job(job.id)
        assert store.claim_research_search_job(job.id, worker_id="late-restart") is None
    assert exhausted is not None and exhausted.attempt_count == 2
    assert exhausted.max_attempts == 2
    assert exhausted.status == "FAILED"


def test_restart_seals_stale_search_job_after_last_allowed_attempt(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path)
    stale = job.model_copy(
        update={
            "status": "RUNNING",
            "attempt_count": 3,
            "max_attempts": 3,
            "failure_kind": "transient",
            "worker_id": "last-worker",
            "claimed_at": datetime.now(timezone.utc) - timedelta(hours=1),
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(stale)

    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="restart") is None
        failed = store.get_research_search_job(job.id)

    assert failed is not None
    assert failed.status == "FAILED"
    assert failed.attempt_count == failed.max_attempts == 3
    assert failed.failure_kind == "transient"


def test_typed_permanent_search_failure_is_terminal_without_message_matching(
    tmp_path: Path, monkeypatch
) -> None:
    database, job = _job(tmp_path)

    def permanent_failure(_project_id, _store):
        raise service_module.ResearchSearchServiceError("plan is no longer valid")

    monkeypatch.setattr(service_module, "_dependencies", permanent_failure)
    service_module.execute_research_search_job(job.id, database)
    with SqliteStudioRunStore(database) as store:
        failed = store.get_research_search_job(job.id)

    assert failed is not None
    assert failed.status == "FAILED"
    assert failed.failure_kind == "permanent"
    assert failed.attempt_count == 1


def test_search_retry_contract_exposes_bounded_typed_failure_fields() -> None:
    fields = app.openapi()["components"]["schemas"]["ResearchSearchJob"][
        "properties"
    ]
    assert fields["attempt_count"]["minimum"] == 0
    assert fields["max_attempts"]["minimum"] == 1
    failure_variants = fields["failure_kind"]["anyOf"]
    assert {"enum": ["permanent", "transient"], "type": "string"} in failure_variants
    assert {"type": "null"} in failure_variants


def test_service_cancellation_during_engine_preserves_attempt_and_stops_next_trial(tmp_path: Path, monkeypatch) -> None:
    # Capacity is independently checked by the E2E profile; this test injects
    # an explicit bounded admission so it can focus on cancellation lifecycle.
    monkeypatch.setattr(
        search_module,
        "capacity_admission_for_plan",
        lambda **_kwargs: {"admitted": True, "reasons": [], "warnings": []},
    )
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
    project, selection, configuration, benchmark = _inputs()
    benchmark = benchmark.model_copy(update={"artifact_ids": ["artifact-56"]})
    monkeypatch.setattr(service_module, "_dependencies", lambda _project_id, _store: (project, selection, configuration, benchmark))

    class FakeRepository:
        root = tmp_path

        @staticmethod
        def get():
            return {}

    monkeypatch.setattr(service_module, "studio_production_panel_repository", lambda: FakeRepository())
    monkeypatch.setattr(service_module, "DatasetAnalysisService", lambda _root: SimpleNamespace(datasets=lambda: {}))
    calls: list[int] = []

    class Evidence:
        submitted_configuration = SimpleNamespace(
            effective_identity=job.trials[0].planned_engine_configuration_identity
        )

        @staticmethod
        def model_dump(**_kwargs):
            return {"real": True}

    def executor(*_args):
        calls.append(1)
        with SqliteStudioRunStore(database) as store:
            store.cancel_research_search_job(job.id)
        return Evidence()

    service_module.execute_research_search_job(
        job.id, database, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job(job.id)
    assert final is not None
    assert final.status == "CANCELLED"
    assert calls == [1]
    assert final.attempted_trials == 1
    assert final.completed_trials == 1
    assert final.trials[0].status == "COMPLETED"
    assert final.trials[1].status == "CANCELLED"
    assert final.winner_eligible is False


def test_service_resume_skips_completed_checkpoint(tmp_path: Path, monkeypatch) -> None:
    # Capacity is independently checked by the E2E profile; this test injects
    # an explicit bounded admission so it can focus on restart reattachment.
    monkeypatch.setattr(
        search_module,
        "capacity_admission_for_plan",
        lambda **_kwargs: {"admitted": True, "reasons": [], "warnings": []},
    )
    database, job = _job(tmp_path, statuses=["COMPLETED", "PENDING"])
    project, selection, configuration, benchmark = _inputs()
    benchmark = benchmark.model_copy(update={"artifact_ids": ["artifact-56"]})
    monkeypatch.setattr(service_module, "_dependencies", lambda _project_id, _store: (project, selection, configuration, benchmark))

    class FakeRepository:
        root = tmp_path

        @staticmethod
        def get():
            return {}

    monkeypatch.setattr(service_module, "studio_production_panel_repository", lambda: FakeRepository())
    monkeypatch.setattr(service_module, "DatasetAnalysisService", lambda _root: SimpleNamespace(datasets=lambda: {}))
    executed: list[str] = []

    class Evidence:
        submitted_configuration = SimpleNamespace(
            effective_identity=job.trials[1].planned_engine_configuration_identity
        )

        @staticmethod
        def model_dump(**_kwargs):
            return {"real": True}

    def executor(request, *_args):
        executed.append(request.spec.grid.levels)
        return Evidence()

    service_module.execute_research_search_job(
        job.id, database, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job(job.id)
    assert final is not None and final.status == "COMPLETED"
    assert len(executed) == 1
    assert final.attempted_trials == 2
    assert final.completed_trials == 2


def test_start_rejects_mismatched_reviewed_plan_without_creating_job(tmp_path: Path, monkeypatch) -> None:
    client, project, database = _persisted_client(tmp_path)

    class NoopThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr("backend.app.threading.Thread", NoopThread)
    request = {
        "expected_revision": project["revision"],
        "execution_mode": "selected_configuration",
        "domains": [],
        "trial_budget": 1,
        "seed": 7,
    }
    try:
        preview = client.post(
            f"/api/studio/research/projects/{project['id']}/search/preview", json=request
        )
        assert preview.status_code == 200
        bad = {**request, "reviewed_plan_identity": "f" * 64}
        started = client.post(
            f"/api/studio/research/projects/{project['id']}/search/jobs", json=bad
        )
        assert started.status_code == 400
        with SqliteStudioRunStore(database) as store:
            assert store.list_research_search_jobs(project["id"]) == []
    finally:
        app.dependency_overrides.clear()
