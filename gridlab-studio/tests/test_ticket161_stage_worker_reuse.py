"""Behavioral checks for the bounded Ticket 161 worker lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from backend import research_search_service
from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerTask,
    SearchWorkerCancelled,
    WorkerResult,
)
from tools.measure_ticket161_stage_worker_reuse import StageReusableProcessPool


def _task(tmp_path: Path, stage: str, ordinal: int) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id="ticket161-prototype-job",
        ordinal=ordinal,
        project_id="ticket161-project",
        family_identity="ticket161-family/v1",
        dataset_identity="ticket161-dataset/v1",
        range_identity="ticket161-range/v1",
        benchmark_identity=None,
        engine_identity="ticket161-engine/v1",
        build_identity="ticket161-build/v1",
        request={},
        trial={
            "ordinal": ordinal,
            "configuration_identity": f"configuration-{ordinal}",
            "stage": stage,
        },
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )


def _identity_worker(task, cancel_event, progress) -> WorkerResult:
    del progress
    if cancel_event.is_set():
        raise SearchWorkerCancelled("cancelled before stage task")
    normalized = {
        "dataset": task.dataset_identity,
        "range": task.range_identity,
        "configuration": task.trial["configuration_identity"],
        "stage": task.trial["stage"],
    }
    identity = hashlib.sha256(
        json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"normalized_identity": identity, "pid": os.getpid()},
    )


def _blocking_second_stage_worker(task, cancel_event, progress) -> WorkerResult:
    if task.trial["stage"] != "LOCAL_REFINEMENT":
        return _identity_worker(task, cancel_event, progress)
    while not cancel_event.is_set():
        time.sleep(0.02)
    raise SearchWorkerCancelled("bounded cancellation observed")


def _crash_once_worker(task, cancel_event, progress) -> WorkerResult:
    if cancel_event.is_set():
        raise SearchWorkerCancelled("cancelled before retry")
    marker = Path(str(task.trial["crash_marker"]))
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        pass
    else:
        os._exit(17)
    return _identity_worker(task, cancel_event, progress)


def test_stage_batches_reuse_workers_without_changing_normalized_identity(
    tmp_path: Path,
) -> None:
    tasks = [
        _task(tmp_path, "BROAD_EXPLORATION", 0),
        _task(tmp_path, "LOCAL_REFINEMENT", 1),
        _task(tmp_path, "FINALIST_REPLAY", 2),
    ]
    separate_identities = []
    for task in tasks:
        report = BoundedProcessPool(1, worker_fn=_identity_worker).run([task])
        separate_identities.append(report.results[0].result_summary["normalized_identity"])

    pool = StageReusableProcessPool(1, worker_fn=_identity_worker)
    try:
        reused_identities = []
        stage_pids = []
        for task in tasks:
            report = pool.run_stage([task])
            reused_identities.append(
                report.results[0].result_summary["normalized_identity"]
            )
            stage_pids.append(pool.worker_pids)
        assert reused_identities == separate_identities
        assert len({pids[0] for pids in stage_pids}) == 1
        assert len(pool.dispatch_seconds) == len(tasks)
    finally:
        pool.close()
    assert pool.live_worker_pids == ()


def test_cancellation_closes_a_retained_stage_pool_within_bound(
    tmp_path: Path,
) -> None:
    pool = StageReusableProcessPool(1, worker_fn=_blocking_second_stage_worker)
    first = pool.run_stage([_task(tmp_path, "BROAD_EXPLORATION", 0)])
    assert first.results[0].status == "COMPLETED"
    assert len(pool.live_worker_pids) == 1
    calls = 0

    def cancel_after_dispatch() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    started = time.perf_counter()
    report = pool.run_stage(
        [_task(tmp_path, "LOCAL_REFINEMENT", 1)],
        should_cancel=cancel_after_dispatch,
    )
    elapsed = time.perf_counter() - started

    assert report.cancelled is True
    assert elapsed < 5.0
    assert pool.live_worker_pids == ()


def test_idle_worker_death_at_stage_boundary_restarts_before_next_dispatch(
    tmp_path: Path,
) -> None:
    pool = StageReusableProcessPool(1, worker_fn=_identity_worker)
    try:
        first = pool.run_stage([_task(tmp_path, "BROAD_EXPLORATION", 0)])
        assert first.results[0].status == "COMPLETED"
        retained = pool._slots[0]
        retained.process.terminate()
        retained.process.join(timeout=1)

        second = pool.run_stage([_task(tmp_path, "LOCAL_REFINEMENT", 1)])
        assert second.results[0].status == "COMPLETED"
        assert second.results[0].result_summary["pid"] in pool.worker_pids
        assert pool.process_start_count == 2
    finally:
        pool.close()
    assert pool.live_worker_pids == ()


def test_dead_stage_worker_is_replaced_and_reuse_cleanup_is_bounded(
    tmp_path: Path,
) -> None:
    pool = StageReusableProcessPool(
        1, worker_fn=_crash_once_worker, max_retries=1
    )
    first_task = _task(tmp_path, "BROAD_EXPLORATION", 0)
    first_task.trial["crash_marker"] = str(tmp_path / "crashed-once")
    try:
        first = pool.run_stage([first_task])
        recovered_pid = first.results[0].result_summary["pid"]
        second_task = _task(tmp_path, "LOCAL_REFINEMENT", 1)
        second_task.trial["crash_marker"] = str(tmp_path / "crashed-once")
        second = pool.run_stage([second_task])
        assert first.results[0].status == "COMPLETED"
        assert second.results[0].status == "COMPLETED"
        assert pool.process_start_count == 2
        assert second.results[0].result_summary["pid"] == recovered_pid
    finally:
        started = time.perf_counter()
        pool.close()
        cleanup_seconds = time.perf_counter() - started
    assert cleanup_seconds < 5.0
    assert pool.live_worker_pids == ()


def test_staged_job_pool_is_reused_and_closed_when_coordinator_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created_pools = []

    class TrackingPool:
        def __init__(self, _workers: int, **_kwargs) -> None:
            self.reuse_workers = False
            self.closed = False
            created_pools.append(self)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(research_search_service, "BoundedProcessPool", TrackingPool)
    service = research_search_service.ResearchSearchApplicationService()

    def fail_after_pool_was_bound(**kwargs) -> None:
        assert kwargs["parallel_pool"] is created_pools[0]
        assert kwargs["parallel_pool"].reuse_workers is True
        raise RuntimeError("stop after confirming job pool binding")

    monkeypatch.setattr(
        service, "_execute_staged_with_job_pool", fail_after_pool_was_bound
    )
    with pytest.raises(RuntimeError, match="confirming job pool binding"):
        service._execute_staged(
            job_id="ticket161-test-job",
            database=tmp_path / "unused.sqlite",
            repository_root=tmp_path,
            trial_executor=None,
            workers=2,
            claimed=SimpleNamespace(preview=SimpleNamespace(validation_plan={})),
            worker_id="ticket161-test-owner",
            cache_scope=object(),
        )

    assert len(created_pools) == 1
    assert created_pools[0].closed is True
