"""Focused operational-readiness regressions for Ticket 81."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import multiprocessing as mp
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import backend.research_search_parallel as parallel_module
import backend.research_search_service as service_module
from backend.research_cache import RESEARCH_CACHE, trial_cache_identity
from backend.research_search import build_search_identity, build_search_plan
from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerCrashedError,
    WorkerResult,
    _worker_loop,
)
from backend.schemas import ResearchSearchDomain, ResearchSearchJob, ResearchSearchRequest
from backend.studio_runs import SqliteStudioRunStore

from test_ticket56_parameter_search import _inputs
from test_ticket64_research_job_lifecycle import _job
from test_ticket76_parallel_search import _task


def _out_of_order_worker(
    task: SearchWorkerTask, cancel_signal: object, progress: object
) -> WorkerResult:
    del cancel_signal, progress
    time.sleep(0.2 if task.ordinal % 2 == 0 else 0.001)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"ordinal": task.ordinal},
        elapsed_seconds=0.001,
        cpu_seconds=0.001,
        peak_memory_bytes=1,
    )


def _uncooperative_worker(
    task: SearchWorkerTask, cancel_signal: object, progress: object
) -> WorkerResult:
    del cancel_signal, progress
    time.sleep(30)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"ordinal": task.ordinal},
        elapsed_seconds=30.0,
        cpu_seconds=0.001,
        peak_memory_bytes=1,
    )


def _exit_before_ready() -> None:
    os._exit(23)


def _coordinator_loss_worker(
    task: SearchWorkerTask, cancel_signal: object, progress: object
) -> WorkerResult:
    del task, cancel_signal, progress
    raise AssertionError("coordinator-loss worker must not receive a task")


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
    from multiprocessing import Pipe

    pool = BoundedProcessPool(1)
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
    coordinator_end, child_end = Pipe(duplex=True)
    child_end.send(
        {
            "kind": "result",
            "worker_id": result.worker_id,
            "payload": result,
        }
    )
    child_end.close()
    dead_process = SimpleNamespace(is_alive=lambda: False, exitcode=0, sentinel=None)
    slot = SimpleNamespace(
        index=0,
        worker_id=result.worker_id,
        connection=coordinator_end,
        process=dead_process,
        task=task,
        attempt=0,
        ready=True,
    )
    pool._slots = [slot]
    pool._replace_dead_slot = lambda *_args: (_ for _ in ()).throw(
        AssertionError("queued result was replaced as a worker crash")
    )

    item = pool._next_message(deque())

    assert item is not None
    assert item[1]["kind"] == "result"
    coordinator_end.close()


def test_sentinel_race_drains_result_before_declaring_worker_dead(
    tmp_path: Path, monkeypatch
) -> None:
    class DelayedPipe:
        def __init__(self, connection) -> None:
            self.connection = connection
            self.poll_count = 0

        def poll(self, timeout: float = 0.0) -> bool:
            self.poll_count += 1
            return self.poll_count > 1 and self.connection.poll(timeout)

        def recv(self):
            return self.connection.recv()

        def close(self) -> None:
            self.connection.close()

    pool = BoundedProcessPool(1)
    pool._started_at = 1.0
    task = _task(tmp_path, 0)
    result = WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="research-process-1-attempt-1",
        status="COMPLETED",
        engine_configuration_identity="engine/v1",
        result_summary={"race": "sentinel-before-pipe"},
        elapsed_seconds=0.01,
        cpu_seconds=0.01,
        peak_memory_bytes=1,
    )
    coordinator_end, child_end = mp.get_context("spawn").Pipe(duplex=True)
    child_end.send(
        {
            "kind": "result",
            "worker_id": result.worker_id,
            "payload": result,
        }
    )
    child_end.close()
    connection = DelayedPipe(coordinator_end)
    alive_checks = 0

    def is_alive() -> bool:
        nonlocal alive_checks
        alive_checks += 1
        return alive_checks == 1

    dead_process = SimpleNamespace(
        is_alive=is_alive, exitcode=0, sentinel=object()
    )
    slot = SimpleNamespace(
        index=0,
        worker_id=result.worker_id,
        connection=connection,
        process=dead_process,
        task=task,
        attempt=0,
        ready=True,
    )
    pool._slots = [slot]
    pool._replace_dead_slot = lambda *_args: (_ for _ in ()).throw(
        AssertionError("sentinel readiness discarded a queued result")
    )
    monkeypatch.setattr(
        parallel_module,
        "wait",
        lambda _handles, timeout: [dead_process.sentinel],
    )

    item = pool._next_message(deque())

    assert item is not None
    assert item[1]["kind"] == "result"
    connection.close()


def test_cancelled_results_are_returned_in_ordinal_order(tmp_path: Path) -> None:
    tasks = [_task(tmp_path, ordinal) for ordinal in range(6)]
    observed: list[int] = []
    pool = BoundedProcessPool(2, worker_fn=_out_of_order_worker)
    report = pool.run(
        tasks,
        should_cancel=lambda: len(observed) >= 2,
        on_result=lambda result, _snapshot: observed.append(result.ordinal),
    )

    assert report.cancelled is True
    assert observed[:2] == [1, 0]
    assert [result.ordinal for result in report.results] == sorted(observed)


def test_partial_pool_start_failure_cleans_started_children(
    tmp_path: Path, monkeypatch
) -> None:
    pool = BoundedProcessPool(2)
    started_slots = []
    original_start_slot = pool._start_slot

    def start_slot(index: int, attempt: int):
        if started_slots:
            raise RuntimeError("simulated second worker startup failure")
        slot = original_start_slot(index, attempt)
        started_slots.append(slot)
        return slot

    monkeypatch.setattr(pool, "_start_slot", start_slot)
    try:
        with pytest.raises(RuntimeError, match="second worker startup"):
            pool.run([_task(tmp_path, 0)])
        assert started_slots
        assert all(not slot.process.is_alive() for slot in started_slots)
        assert all(slot.connection is None for slot in started_slots)
    finally:
        for slot in started_slots:
            if slot.process.is_alive():
                slot.process.terminate()
                slot.process.join(timeout=2)
            if slot.connection is not None:
                slot.connection.close()


def test_child_startup_failure_is_retried_and_fails_boundedly(
    tmp_path: Path, monkeypatch
) -> None:
    pool = BoundedProcessPool(1, max_retries=1)
    started_slots = []

    def start_slot(index: int, attempt: int):
        coordinator_end, child_end = pool._context.Pipe(duplex=True)
        process = pool._context.Process(target=_exit_before_ready, daemon=True)
        process.start()
        child_end.close()
        slot = parallel_module._WorkerSlot(
            index=index,
            worker_id=f"ticket81-startup-{attempt}",
            connection=coordinator_end,
            process=process,
            attempt=attempt,
            started_at=time.perf_counter(),
        )
        started_slots.append(slot)
        return slot

    monkeypatch.setattr(pool, "_start_slot", start_slot)
    started = time.perf_counter()
    try:
        with pytest.raises(WorkerCrashedError):
            pool.run([_task(tmp_path, 0)])
        assert time.perf_counter() - started < 5
        assert all(not slot.process.is_alive() for slot in started_slots)
    finally:
        for slot in started_slots:
            if slot.process.is_alive():
                slot.process.terminate()
                slot.process.join(timeout=2)
            if slot.connection is not None:
                slot.connection.close()


def test_child_exits_when_coordinator_pipe_is_closed() -> None:
    context = mp.get_context("spawn")
    coordinator_end, child_end = context.Pipe(duplex=True)
    process = context.Process(
        target=_worker_loop,
        args=(
            child_end,
            "ticket81-coordinator-loss",
            _coordinator_loss_worker,
            False,
        ),
        daemon=True,
    )
    process.start()
    child_end.close()
    try:
        assert coordinator_end.poll(parallel_module.WORKER_STARTUP_TIMEOUT_SECONDS)
        assert coordinator_end.recv()["kind"] == "ready"
        coordinator_end.close()
        process.join(timeout=5)
        assert not process.is_alive()
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
        try:
            coordinator_end.close()
        except OSError:
            pass


def test_uncooperative_worker_shutdown_is_bounded(tmp_path: Path) -> None:
    checks = 0

    def should_cancel() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 3

    pool = BoundedProcessPool(1, worker_fn=_uncooperative_worker)
    started = time.perf_counter()
    report = pool.run([_task(tmp_path, 0)], should_cancel=should_cancel)

    assert report.cancelled is True
    assert time.perf_counter() - started < 5
    assert all(not slot.process.is_alive() for slot in pool._slots)
    assert all(slot.connection is None for slot in pool._slots)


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
