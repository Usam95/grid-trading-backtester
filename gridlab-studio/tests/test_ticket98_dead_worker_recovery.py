"""Deterministic coordinator regressions for Ticket 98 worker recovery."""

from __future__ import annotations

from collections import deque
from pathlib import Path
import time

import pytest

from backend import research_search_parallel as parallel_module
from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerCrashedError,
    WorkerResult,
)
import backend.research_search_service as service_module
from backend.studio_runs import SqliteStudioRunStore
import test_ticket64_research_job_lifecycle as durable_search_fixtures
from test_ticket56_parameter_search import _inputs


def _task(tmp_path: Path, ordinal: int = 0) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id="ticket98-worker-job",
        ordinal=ordinal,
        project_id="ticket98-project",
        family_identity="ticket98-family",
        dataset_identity="ticket98-dataset",
        range_identity="ticket98-range",
        benchmark_identity=None,
        engine_identity="ticket98-engine",
        build_identity="ticket98-build",
        request={},
        trial={
            "ordinal": ordinal,
            "configuration_identity": f"ticket98-configuration-{ordinal}",
        },
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )


class _ControlledConnection:
    def __init__(
        self,
        *,
        fail_task_sends: int = 0,
        dispatch_error: type[Exception] = OSError,
    ) -> None:
        self.closed = False
        self.messages: list[tuple[str, object]] = []
        self.task_attempts: list[SearchWorkerTask] = []
        self.accepted_tasks: list[SearchWorkerTask] = []
        self.fail_task_sends = fail_task_sends
        self.dispatch_error = dispatch_error

    def send(self, message: tuple[str, object]) -> None:
        if self.closed:
            raise OSError("controlled connection is closed")
        self.messages.append(message)
        kind, payload = message
        if kind != "task":
            return
        assert isinstance(payload, SearchWorkerTask)
        self.task_attempts.append(payload)
        if self.fail_task_sends:
            self.fail_task_sends -= 1
            raise self.dispatch_error("controlled dispatch failure")
        self.accepted_tasks.append(payload)

    def close(self) -> None:
        self.closed = True


class _ControlledProcess:
    def __init__(self, *, alive: bool = True, exitcode: int | None = None) -> None:
        self.alive = alive
        self.exitcode = exitcode
        self.sentinel = object()
        self.join_timeouts: list[float | None] = []

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout: float | None = None) -> None:
        self.join_timeouts.append(timeout)

    def terminate(self) -> None:
        self.alive = False
        self.exitcode = -15


def _install_controlled_workers(
    monkeypatch: pytest.MonkeyPatch,
    pool: BoundedProcessPool,
    *,
    first_alive: bool = True,
    replacement_alive: bool = True,
    first_ready: bool = False,
    fail_first_dispatch: bool = False,
    dispatch_error: type[Exception] = OSError,
) -> list[parallel_module._WorkerSlot]:
    slots: list[parallel_module._WorkerSlot] = []

    def start_slot(index: int, attempt: int) -> parallel_module._WorkerSlot:
        first = attempt == 0
        connection = _ControlledConnection(
            fail_task_sends=int(first and fail_first_dispatch),
            dispatch_error=dispatch_error,
        )
        process = _ControlledProcess(
            alive=first_alive if first else replacement_alive,
            exitcode=None if (first_alive if first else replacement_alive) else 23,
        )
        slot = parallel_module._WorkerSlot(
            index=index,
            worker_id=f"controlled-worker-{index}-attempt-{attempt}",
            connection=connection,
            process=process,
            attempt=attempt,
            ready=first and first_ready,
            started_at=time.perf_counter(),
        )
        slot.test_connection = connection
        slots.append(slot)
        return slot

    monkeypatch.setattr(pool, "_start_slot", start_slot)
    return slots


def _ready_message(slot: parallel_module._WorkerSlot):
    return slot, {"kind": "ready", "worker_id": slot.worker_id}


def _result_message(slot: parallel_module._WorkerSlot):
    assert slot.task is not None
    result = WorkerResult(
        job_id=slot.task.job_id,
        ordinal=slot.task.ordinal,
        worker_id=slot.worker_id,
        status="COMPLETED",
        engine_configuration_identity=f"engine-configuration-{slot.task.ordinal}",
        result_summary={"worker_id": slot.worker_id},
    )
    return slot, {"kind": "result", "worker_id": slot.worker_id, "payload": result}


def test_ready_idle_worker_death_uses_replacement_and_dispatches_pending_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(tmp_path)
    pool = BoundedProcessPool(1, max_retries=1)
    slots = _install_controlled_workers(monkeypatch, pool)
    messages = 0

    def next_message(_pending):
        nonlocal messages
        messages += 1
        slot = pool._slots[0]
        if messages == 1:
            assert slot is slots[0]
            # The worker has announced readiness, then exits while idle.
            slot.ready = True
            slot.process.alive = False
            slot.process.exitcode = 23
            return _ready_message(slot)
        if not slot.ready:
            assert slot is slots[1]
            return _ready_message(slot)
        return _result_message(slot)

    monkeypatch.setattr(pool, "_next_message", next_message)

    report = pool.run([task])

    assert slots[0] not in pool._slots
    assert slots[0].connection is None
    assert slots[1].test_connection.accepted_tasks == [task]
    assert [result.ordinal for result in report.results] == [task.ordinal]
    assert report.snapshot.queued_trials == 0
    assert report.snapshot.completed_trials == 1


def test_failed_dispatch_keeps_pending_task_for_one_live_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(tmp_path)
    pool = BoundedProcessPool(1, max_retries=1)
    slots = _install_controlled_workers(
        monkeypatch,
        pool,
        first_ready=True,
        fail_first_dispatch=True,
        dispatch_error=EOFError,
    )

    def next_message(_pending):
        slot = pool._slots[0]
        if not slot.ready:
            return _ready_message(slot)
        return _result_message(slot)

    monkeypatch.setattr(pool, "_next_message", next_message)

    report = pool.run([task])

    assert slots[0].connection is None
    assert slots[0].test_connection is not slots[1].test_connection
    assert slots[0].test_connection.accepted_tasks == []
    assert slots[1].test_connection.accepted_tasks == [task]
    assert [result.ordinal for result in report.results] == [task.ordinal]
    assert report.snapshot.completed_trials == 1


def test_startup_retry_exhaustion_has_no_trial_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(tmp_path)
    pool = BoundedProcessPool(1, max_retries=1)
    slots = _install_controlled_workers(
        monkeypatch, pool, first_alive=False, replacement_alive=False
    )

    def next_message(pending):
        pool._handle_dead(pool._slots[0], pending)
        return None

    monkeypatch.setattr(pool, "_next_message", next_message)

    with pytest.raises(WorkerCrashedError) as raised:
        pool.run([task])

    assert len(slots) == 2
    assert raised.value.ordinal is None
    assert raised.value.configuration_identity is None
    assert "without an assigned trial" in str(raised.value)
    assert all(not slot.test_connection.accepted_tasks for slot in slots)


def test_assigned_task_crash_retries_once_and_removes_partial_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(tmp_path, ordinal=4)
    staging = Path(task.staging_root) / task.job_id / str(task.ordinal)
    staging.mkdir(parents=True)
    (staging / "partial.bin").write_bytes(b"partial")
    pool = BoundedProcessPool(1, max_retries=1)
    slots = _install_controlled_workers(monkeypatch, pool)

    def next_message(_pending):
        slot = pool._slots[0]
        if not slot.ready:
            return _ready_message(slot)
        if slot.attempt == 0:
            assert slot.task is task
            slot.process.alive = False
            slot.process.exitcode = 23
            pool._handle_dead(slot, _pending)
            return None
        return _result_message(slot)

    monkeypatch.setattr(pool, "_next_message", next_message)

    report = pool.run([task])

    assert len(slots) == 2
    assert slots[0].connection is None
    assert slots[0].test_connection.accepted_tasks == [task]
    assert slots[1].test_connection.accepted_tasks == [task]
    assert not staging.exists()
    assert [(result.ordinal, result.status) for result in report.results] == [
        (task.ordinal, "COMPLETED")
    ]


def test_cancelled_assigned_worker_death_does_not_restart_or_admit_more_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = [_task(tmp_path, ordinal) for ordinal in range(2)]
    pool = BoundedProcessPool(1, max_retries=1)
    slots = _install_controlled_workers(monkeypatch, pool, first_ready=True)
    cancellation_checks = 0

    def should_cancel() -> bool:
        nonlocal cancellation_checks
        cancellation_checks += 1
        return cancellation_checks == 2

    def next_message(_pending):
        slot = pool._slots[0]
        assert slot.task is tasks[0]
        return None

    original_signal_cancel = pool._signal_cancel

    def signal_cancel_with_worker_exit():
        slot = pool._slots[0]
        assert slot.task is tasks[0]
        original_signal_cancel()
        assert slot.test_connection.messages[-1] == ("cancel", None)
        slot.process.alive = False
        slot.process.exitcode = -15

    monkeypatch.setattr(pool, "_next_message", next_message)
    monkeypatch.setattr(pool, "_signal_cancel", signal_cancel_with_worker_exit)

    report = pool.run(tasks, should_cancel=should_cancel)

    assert report.cancelled is True
    assert report.snapshot.queued_trials == 1
    assert report.snapshot.completed_trials == 0
    assert report.snapshot.active_workers == 0
    assert len(slots) == 1
    assert slots[0].test_connection.task_attempts == [tasks[0]]
    assert slots[0].connection is None


def test_exhausted_assigned_task_failure_keeps_ordinal_and_config_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(tmp_path, ordinal=7)
    staging = Path(task.staging_root) / task.job_id / str(task.ordinal)
    staging.mkdir(parents=True)
    (staging / "partial.bin").write_bytes(b"partial")
    pool = BoundedProcessPool(1, max_retries=0)
    slots = _install_controlled_workers(monkeypatch, pool, first_alive=False)
    slot = pool._start_slot(0, 0)
    slots.append(slot)
    slot.task = task
    pool._slots = [slot]

    with pytest.raises(WorkerCrashedError) as raised:
        pool._replace_dead_slot(slot, deque())

    assert raised.value.ordinal == task.ordinal
    assert raised.value.configuration_identity == task.trial["configuration_identity"]
    assert not staging.exists()


def test_startup_failure_is_persisted_as_resumable_worker_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        durable_search_fixtures,
        "_inputs",
        lambda: (project, selection, configuration, benchmark),
    )
    database, job = durable_search_fixtures._job(tmp_path)
    assert job.preview.family_identity == job.identity.family
    admitted_preview = job.preview.model_copy(
        update={"valid": True, "rejection_reasons": []}
    )
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )

    # This test starts after immutable plan admission and isolates the durable
    # worker-failure boundary from unrelated fixture identity generation.
    def admitted_plan(*_args):
        with SqliteStudioRunStore(database) as store:
            current = store.get_research_search_job_status(job.id)
        assert current is not None
        assert current.identity.family == job.identity.family, (
            current.identity.family,
            job.identity.family,
        )
        return admitted_preview, job.trials

    monkeypatch.setattr(
        service_module,
        "build_search_plan",
        admitted_plan,
    )

    class StartupFailurePool:
        def __init__(self, _workers: int, **_kwargs) -> None:
            pass

        def run(self, tasks, **_kwargs):
            assert [task.ordinal for task in tasks] == [0]
            raise WorkerCrashedError("ticket98-startup-worker", None, 23)

    monkeypatch.setattr(service_module, "BoundedProcessPool", StartupFailurePool)

    service_module.execute_research_search_job(job.id, database, tmp_path, workers=1)

    with SqliteStudioRunStore(database) as store:
        persisted = store.get_research_search_job(job.id)

    assert persisted is not None
    assert persisted.status == "RESUMABLE", persisted.error
    assert persisted.error is not None
    assert "without an assigned trial" in persisted.error
    assert "trial 0" not in persisted.error
    assert "configuration_identity" not in persisted.error
    assert persisted.trials[0].error is None
    assert persisted.trials[0].status == "RUNNING"
