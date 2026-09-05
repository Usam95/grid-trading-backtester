"""Focused operational-readiness regressions for Ticket 81."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import backend.research_search_service as service_module
from backend.research_cache import RESEARCH_CACHE, trial_cache_identity
from backend.research_search import build_search_identity, build_search_plan
from backend.research_search_parallel import BoundedProcessPool, WorkerResult
from backend.schemas import ResearchSearchDomain, ResearchSearchJob, ResearchSearchRequest
from backend.studio_runs import SqliteStudioRunStore

from test_ticket56_parameter_search import _inputs
from test_ticket64_research_job_lifecycle import _job
from test_ticket76_parallel_search import _task


def test_operator_status_is_bounded_and_does_not_parse_trial_summary(
    tmp_path: Path,
) -> None:
    database, seeded = _job(tmp_path)
    trial_count = 512
    trials = [
        seeded.trials[0].model_copy(
            update={
                "ordinal": ordinal,
                "configuration_identity": f"ticket81-config-{ordinal}",
                "result": {"large_evidence": "x" * 10_000},
                "status": "COMPLETED",
                "execution_state": "executed",
            }
        )
        for ordinal in range(trial_count)
    ]
    job = seeded.model_copy(
        update={
            "trials": trials,
            "planned_trials": trial_count,
            "attempted_trials": trial_count,
            "completed_trials": trial_count,
            "status": "COMPLETED",
            "phase": "SEALED",
            "progress": 100,
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        main_bytes = int(
            store._connection.execute(
                "SELECT length(payload_json) FROM studio_research_search_jobs WHERE job_id = ?",
                (job.id,),
            ).fetchone()[0]
        )

        def fail_full_summary(_job_id: str):
            raise AssertionError("operator status parsed the complete trial summary")

        store._read_search_summary_in_transaction = fail_full_summary
        status = store.get_research_search_job_operator_status(job.id)
        assert status is not None
        assert len(status.trials) <= 32
        assert status.trials[0].result is None
        assert status.completed_trials == trial_count
        assert len(status.model_dump_json()) < main_bytes / 10
        detail = store.get_research_search_trial(job.id, trial_count - 1)
        assert detail is not None
        assert detail.ordinal == trial_count - 1
        assert detail.result is None


def test_rejected_trial_counts_as_terminal_progress_and_summary(
    tmp_path: Path,
) -> None:
    database, seeded = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(seeded.id, worker_id="ticket81-worker")
        claimed = store.claim_research_search_trial(
            seeded.id, 0, worker_id="ticket81-worker"
        )
        assert claimed is not None
        rejected = claimed.trials[0].model_copy(
            update={
                "status": "REJECTED",
                "execution_state": "rejected",
                "rejection_reasons": ["insufficient_declared_principal"],
                "compact_outcome": {"status": "REJECTED"},
            }
        )
        sealed = store.seal_research_search_trial(
            seeded.id,
            0,
            rejected,
            worker_id="ticket81-worker",
        )
        assert sealed is not None
        assert sealed.rejected_trials == 1
        assert sealed.attempted_trials == 1
        assert sealed.progress >= 90
        final = store.finalize_research_search_job(
            seeded.id, worker_id="ticket81-worker"
        )
        assert final is not None
        assert final.progress == 100
        assert final.rejected_trials == 1
        assert final.attempted_trials == 1
        assert final.trials[0].status == "REJECTED"
        lifecycle = store._read_search_lifecycle_in_transaction(seeded.id)
        assert lifecycle is not None
        assert lifecycle.attempted_trials == final.attempted_trials
        assert lifecycle.rejected_trials == final.rejected_trials
        assert lifecycle.terminal_summary is not None
        assert lifecycle.terminal_summary.attempted_trials == final.attempted_trials
        assert lifecycle.terminal_summary.rejected_trials == final.rejected_trials


def test_dead_worker_result_already_queued_is_consumed_before_retry(
    tmp_path: Path,
) -> None:
    pool = BoundedProcessPool(1)
    pool._result_queue = __import__("queue").Queue()
    pool._started_at = 1.0
    task = _task(tmp_path, 0)
    result = WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="research-process-1-attempt-1",
        status="COMPLETED",
        engine_configuration_identity="engine/v1",
        result_summary={"race": "result-before-exit"},
        elapsed_seconds=0.01,
        cpu_seconds=0.01,
        peak_memory_bytes=1,
    )
    pool._result_queue.put(
        {
            "kind": "result",
            "worker_id": result.worker_id,
            "payload": result,
        }
    )
    dead_process = SimpleNamespace(is_alive=lambda: False, exitcode=0)
    slot = SimpleNamespace(
        index=0,
        worker_id=result.worker_id,
        task_queue=None,
        process=dead_process,
        task=task,
        attempt=0,
    )
    pool._slots = [slot]
    pool._replace_dead_slot = lambda *_args: (_ for _ in ()).throw(
        AssertionError("queued result was replaced as a worker crash")
    )

    message = pool._get_message_or_replace_dead(deque())

    assert message is not None
    assert message["kind"] == "result"


def test_production_cache_reuses_immutable_artifacts_after_restart_and_misses_identity(
    tmp_path: Path, monkeypatch
) -> None:
    RESEARCH_CACHE.clear()
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[
            ResearchSearchDomain(path="grid.levels", values=[8, 12, 16, 20])
        ],
        trial_budget=4,
        stage_budgets={"local_refinement": 0, "finalist_replay": 0},
        seed=81,
    )
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    now = datetime.now(timezone.utc)
    database = tmp_path / "ticket81-cache.sqlite3"

    def make_job(job_id: str, job_request: ResearchSearchRequest, job_preview, job_trials):
        return ResearchSearchJob(
            id=job_id,
            status="QUEUED",
            created_at=now,
            updated_at=now,
            progress=0,
            phase="QUEUED",
            project_id=project.id,
            request=job_request,
            preview=job_preview,
            identity=build_search_identity(job_preview, job_request),
            trials=job_trials,
            result_storage="artifacts",
            planned_trials=len(job_trials),
            stage="BROAD_EXPLORATION",
            stage_index=1,
            stage_budget=len(job_trials),
            stage_remaining=len(job_trials),
            remaining_budget=len(job_trials),
            holdout_exposed=False,
        )

    first = make_job("ticket81-cache-first", request, preview, trials)
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(first, allow_legacy_embedded=False)

    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(service_module, "_benchmark_admission_errors", lambda *_args: [])
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: SimpleNamespace(datasets=lambda: {}),
    )
    monkeypatch.setattr(service_module, "read_synchronized_production_archive", lambda _root: {})
    expected = {
        int(trial.parameters["grid.levels"]): trial.planned_engine_configuration_identity
        for trial in trials
    }
    calls: list[int] = []

    def executor(request, _browser, _panel, _root, _defaults):
        levels = int(request.spec.grid.model_dump(exclude_none=True)["levels"])
        calls.append(levels)
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(effective_identity=expected[levels]),
            model_dump=lambda **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
                "engine": {
                    "metrics": {"total_return": "0.1", "max_drawdown": "-0.01"}
                },
                "economic_marker": levels,
            },
        )

    service_module.execute_research_search_job(
        first.id, database, tmp_path, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        first_done = store.get_research_search_job_status(first.id)
    assert first_done is not None and first_done.executed_trials == 4
    assert all(trial.artifact_id for trial in first_done.trials)

    # A new store instance and a cold process cache must still reuse the
    # immutable SQLite artifact bindings.
    RESEARCH_CACHE.clear()
    second = make_job("ticket81-cache-second", request, preview, trials)
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(second, allow_legacy_embedded=False)
    service_module.execute_research_search_job(
        second.id, database, tmp_path, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        second_done = store.get_research_search_job_status(second.id)
    assert second_done is not None and second_done.reused_trials == 4
    assert second_done.executed_trials == 0
    assert [trial.artifact_id for trial in second_done.trials] == [
        trial.artifact_id for trial in first_done.trials
    ]

    changed_key = trial_cache_identity(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        benchmark_identity=benchmark.selection_id,
        configuration_identity=trials[0].configuration_identity + ":fees-2bp",
        engine_configuration_identity=trials[0].planned_engine_configuration_identity,
        engine_identity="gridlab-engine/changed-economic-input",
        build_identity="gridlab-studio-backend/changed-economic-input",
        evidence_schema_identity="gridlab-run-evidence/v3",
    )
    with SqliteStudioRunStore(database) as store:
        assert changed_key not in [trial.trial_cache_key for trial in trials]
        assert store.find_reusable_research_trial(project.id, changed_key) is None
