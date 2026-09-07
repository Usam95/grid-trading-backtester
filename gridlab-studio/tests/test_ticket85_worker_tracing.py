"""Focused process-worker tracing regressions for Ticket 85."""

from __future__ import annotations

import hashlib
import gc
import time
import tracemalloc
from pathlib import Path

import pytest

from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerCancelled,
    SearchWorkerTask,
    WorkerCrashedError,
    WorkerResult,
    _allocation_tracing,
    process_memory_diagnostics,
)
from backend.research_search import evaluate_hard_gates
from backend.studio_runs import SqliteStudioRunStore
from tools.benchmark_ticket79 import _normalise_bars, _raw_bars, _run_replay

from test_ticket64_research_job_lifecycle import _job


def _task(tmp_path: Path, ordinal: int = 0, *, bars: int = 1) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id="ticket85-worker-job",
        ordinal=ordinal,
        project_id="ticket85-project",
        family_identity="ticket85-family",
        dataset_identity="ticket85-dataset",
        range_identity=f"ticket85-range-{bars}",
        benchmark_identity=None,
        engine_identity="ticket85-engine",
        build_identity="ticket85-build",
        request={"bars": bars},
        trial={
            "ordinal": ordinal,
            "configuration_identity": "ticket85-configuration",
            "bars": bars,
        },
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )


def _tracing_state_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del progress
    if cancel_event.is_set():  # type: ignore[attr-defined]
        raise SearchWorkerCancelled("cancelled by test")
    import tracemalloc as worker_tracemalloc

    values = [
        {"bar": index, "value": index * 3}
        for index in range(task.trial["bars"])
    ]
    fingerprint = hashlib.sha256(
        repr(
            (
                task.trial["configuration_identity"],
                len(values),
                sum(item["value"] for item in values),
            )
        ).encode()
    ).hexdigest()
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={
            "fingerprint": fingerprint,
            "tracing": worker_tracemalloc.is_tracing(),
        },
        elapsed_seconds=0.001,
        cpu_seconds=0.001,
        peak_memory_bytes=123,
    )


def _cancellable_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    report = progress  # type: ignore[assignment]
    for index in range(100):
        if cancel_event.is_set():  # type: ignore[attr-defined]
            raise SearchWorkerCancelled("cancelled by test")
        if index % 10 == 0:
            report(index, 100)  # type: ignore[operator]
        time.sleep(0.005)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"fingerprint": "completed"},
        elapsed_seconds=0.5,
        cpu_seconds=0.01,
        peak_memory_bytes=1,
    )


def _failing_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del task, cancel_event, progress
    raise RuntimeError("diagnostic worker failure")


def _crashing_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del task, cancel_event, progress
    raise SystemExit(23)


def test_normal_workers_do_not_enable_allocation_tracing(tmp_path: Path) -> None:
    report = BoundedProcessPool(1, worker_fn=_tracing_state_worker).run(
        [_task(tmp_path, bars=2_000)]
    )

    assert report.results[0].result_summary["tracing"] is False
    assert report.results[0].peak_memory_bytes == 123
    assert report.results[0].allocation_trace_peak_bytes == 0
    assert report.snapshot.allocation_tracing_enabled is False
    assert report.snapshot.allocation_trace_high_water_bytes == 0


def test_explicit_diagnostic_mode_reports_tracing_without_changing_identity(
    tmp_path: Path,
) -> None:
    normal = BoundedProcessPool(1, worker_fn=_tracing_state_worker).run(
        [_task(tmp_path, bars=2_000)]
    )
    diagnostic = BoundedProcessPool(
        1, worker_fn=_tracing_state_worker, diagnostic_mode=True
    ).run([_task(tmp_path, bars=2_000)])

    assert (
        diagnostic.results[0].result_summary["fingerprint"]
        == normal.results[0].result_summary["fingerprint"]
    )
    assert diagnostic.results[0].result_summary["tracing"] is True
    assert (
        diagnostic.results[0].engine_configuration_identity
        == normal.results[0].engine_configuration_identity
    )
    assert diagnostic.results[0].allocation_trace_peak_bytes > 0
    assert diagnostic.snapshot.allocation_tracing_enabled is True
    assert (
        diagnostic.snapshot.allocation_trace_high_water_bytes
        == diagnostic.results[0].allocation_trace_peak_bytes
    )
    assert diagnostic.snapshot.memory_high_water_bytes == 123


def test_diagnostic_context_always_stops_tracing() -> None:
    if tracemalloc.is_tracing():
        tracemalloc.stop()

    with _allocation_tracing(True):
        assert tracemalloc.is_tracing()
        _ = [{"value": index} for index in range(100)]

    assert tracemalloc.is_tracing() is False


def test_operational_diagnostics_describe_profiler_limitations() -> None:
    normal = process_memory_diagnostics(allocation_tracing=False)
    diagnostic = process_memory_diagnostics(
        allocation_tracing=True, allocation_trace_peak_bytes=42
    )

    assert normal["mode"] == "normal"
    assert normal["allocation_tracing_enabled"] is False
    assert normal["process_memory_metric"] == "peak_working_set_bytes"
    assert diagnostic["mode"] == "allocation_tracing"
    assert diagnostic["allocation_tracing_enabled"] is True
    assert diagnostic["allocation_trace_peak_bytes"] == 42
    assert "diagnostic-only" in diagnostic["limitations"]


def test_diagnostics_survive_durable_operator_status_projection(tmp_path: Path) -> None:
    database, job = _job(tmp_path)
    diagnostics = process_memory_diagnostics(
        allocation_tracing=True, allocation_trace_peak_bytes=42
    )

    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="ticket85")
        heartbeat = store.heartbeat_research_search_job(
            job.id,
            worker_id="ticket85",
            work_completed=0,
            work_total=0,
            phase="EXECUTING",
            checkpoint="ticket85-diagnostic",
            diagnostics=diagnostics,
        )
        assert heartbeat is not None
        assert heartbeat.metadata["diagnostics"] == diagnostics
        status = store.get_research_search_job_operator_status(job.id)

    assert status is not None
    assert status.identity == job.identity
    assert status.diagnostics == diagnostics


def _canonical_replay_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del progress
    if cancel_event.is_set():  # type: ignore[attr-defined]
        raise SearchWorkerCancelled("canonical replay cancellation requested")
    started = time.perf_counter()
    cpu_started = time.process_time()
    data = _normalise_bars(
        _raw_bars(int(task.trial["bars"]), seed=79 + task.ordinal % 17)
    )
    result = _run_replay(data, task.ordinal)
    hard_gates = evaluate_hard_gates(
        {
            "provenance": {"computed": True, "unverified_sections": []},
            "submitted_configuration": {"effective_identity": task.engine_identity},
            "dataset": {"bars": result.bars},
            "engine": {"economic_fingerprint": result.economic_fingerprint},
        }
    )["hard_gates"]
    summary = {
        "bars": int(task.trial["bars"]),
        "economic_fingerprint": result.economic_fingerprint,
        "hard_gates": hard_gates,
        "implementation_identity": result.execution_provenance.identity,
    }
    elapsed_seconds = time.perf_counter() - started
    cpu_seconds = max(time.process_time() - cpu_started, 0.0)
    del result, data
    gc.collect()
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary=summary,
        elapsed_seconds=elapsed_seconds,
        cpu_seconds=cpu_seconds,
        peak_memory_bytes=0,
    )


def test_93000_bar_canonical_selected_configuration_is_threefold_faster_untraced(
    tmp_path: Path,
) -> None:
    task = _task(tmp_path, bars=93_000)
    normal = BoundedProcessPool(1, worker_fn=_canonical_replay_worker).run([task])
    diagnostic = BoundedProcessPool(
        1,
        worker_fn=_canonical_replay_worker,
        allocation_tracing=True,
    ).run([task])

    normal_result = normal.results[0]
    diagnostic_result = diagnostic.results[0]
    assert normal_result.status == diagnostic_result.status == "COMPLETED"
    assert normal_result.result_summary == diagnostic_result.result_summary
    assert normal_result.elapsed_seconds * 3 <= diagnostic_result.elapsed_seconds
    print(
        "Ticket 85 93,000-bar selected-configuration comparison: "
        f"normal={normal_result.elapsed_seconds:.3f}s, "
        f"traced={diagnostic_result.elapsed_seconds:.3f}s, "
        f"speedup={diagnostic_result.elapsed_seconds / normal_result.elapsed_seconds:.2f}x, "
        f"economic_fingerprint={normal_result.result_summary['economic_fingerprint']}, "
        f"hard_gates={normal_result.result_summary['hard_gates']}"
    )


@pytest.mark.parametrize("allocation_tracing", [False, True])
def test_cancellation_and_worker_failure_cleanup_in_both_modes(
    tmp_path: Path, allocation_tracing: bool
) -> None:
    started = time.monotonic()
    cancelled = BoundedProcessPool(
        1,
        worker_fn=_cancellable_worker,
        allocation_tracing=allocation_tracing,
    ).run(
        [_task(tmp_path, ordinal) for ordinal in range(3)],
        should_cancel=lambda: time.monotonic() - started >= 0.05,
    )
    assert cancelled.cancelled is True
    assert cancelled.snapshot.active_workers == 0

    failed = BoundedProcessPool(
        1,
        worker_fn=_failing_worker,
        allocation_tracing=allocation_tracing,
        max_retries=0,
    ).run([_task(tmp_path)])
    assert failed.results[0].status == "FAILED"
    assert failed.snapshot.active_workers == 0
    assert failed.snapshot.allocation_tracing_enabled is allocation_tracing


def test_crash_retry_remains_bounded_in_diagnostic_mode(tmp_path: Path) -> None:
    with pytest.raises(WorkerCrashedError):
        BoundedProcessPool(
            1,
            worker_fn=_crashing_worker,
            allocation_tracing=True,
            max_retries=1,
        ).run([_task(tmp_path)])
