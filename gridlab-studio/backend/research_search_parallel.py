"""Bounded, spawn-safe process execution for research-search trials.

The coordinator remains the only owner of durable search state.  Processes
receive an immutable request/trial descriptor and write a sealed artifact to a
private staging directory.  Only that small reference and compact outcome are
sent back through the process queue; the evidence body never crosses the
process boundary.
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import pickle
import shutil
import sys
import tempfile
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from multiprocessing.connection import Connection, PipeConnection, wait
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator

from backend.gridlab_runs import (
    build_gridlab_studio_configuration,
    compute_gridlab_run_evidence,
)
from backend.research_artifacts import (
    ARTIFACT_IDENTITY_SECTIONS,
    ARTIFACT_SECTIONS,
    artifact_identity,
    build_artifact_record,
    canonical_json,
    verify_artifact_record,
)
from backend.research_search import decorate_staged_evidence, evaluate_hard_gates
from backend.research_cache import RESEARCH_CACHE
from backend.research_timing import (
    ELAPSED_SCOPE_DEFINITIONS,
    ResearchTimingRecorder,
    wall_interval_recording_enabled,
)
from backend.schemas import GridLabRunRequest, ResearchSearchTrial
from backend.studio_analysis import DatasetAnalysisService
from gridlab.data.binance_panel import read_synchronized_production_archive


MAX_WORKERS = 8
DEFAULT_WORKERS = 2
_CANONICAL_CONTEXT: tuple[str, dict[str, Any], dict[str, Any]] | None = None


def conservative_worker_count(
    configured: int | None = None, *, cpu_count: int | None = None
) -> int:
    """Return a bounded process count that is conservative on a laptop."""
    available = max(1, int(cpu_count or (os.cpu_count() or 1)))
    default = min(DEFAULT_WORKERS, available)
    if configured is None:
        return default
    value = int(configured)
    if value < 1 or value > MAX_WORKERS:
        raise ValueError(f"research worker count must be between 1 and {MAX_WORKERS}")
    return value


@dataclass(frozen=True)
class SearchWorkerTask:
    """Compact immutable input descriptor sent to one process."""

    job_id: str
    ordinal: int
    project_id: str
    family_identity: str
    dataset_identity: str
    range_identity: str
    benchmark_identity: str | None
    engine_identity: str
    build_identity: str
    request: dict[str, Any]
    trial: dict[str, Any]
    repository_root: str
    staging_root: str
    build_provenance: dict[str, Any] | None = None


@dataclass(frozen=True)
class WorkerResult:
    """Compact process outcome; immutable evidence is referenced by path."""

    job_id: str
    ordinal: int
    worker_id: str
    status: str
    engine_configuration_identity: str | None = None
    execution_identity: str | None = None
    artifact_reference: dict[str, Any] | None = None
    result_summary: dict[str, Any] | None = None
    error: str | None = None
    elapsed_seconds: float = 0.0
    cpu_seconds: float = 0.0
    peak_memory_bytes: int = 0
    cache_diagnostics: dict[str, int] | None = None
    allocation_trace_peak_bytes: int = 0
    diagnostics: dict[str, Any] | None = None


@dataclass(frozen=True)
class PoolSnapshot:
    configured_workers: int
    active_workers: int
    queued_trials: int
    completed_trials: int
    throughput_per_second: float
    parallel_efficiency: float | None
    cpu_utilization_percent: float
    memory_high_water_bytes: int
    process_message_bytes: int
    allocation_tracing_enabled: bool = False
    allocation_trace_high_water_bytes: int = 0
    active_workers_high_water: int = 0


@dataclass(frozen=True)
class ParallelRunReport:
    results: tuple[WorkerResult, ...]
    snapshot: PoolSnapshot
    cancelled: bool = False


class SearchWorkerCancelled(RuntimeError):
    """The coordinator requested cooperative cancellation in a worker."""


class WorkerCrashedError(RuntimeError):
    """A worker exited before producing an outcome for its assigned trial."""

    def __init__(
        self,
        worker_id: str,
        ordinal: int | None,
        exitcode: int | None,
        *,
        configuration_identity: str | None = None,
    ) -> None:
        self.worker_id = worker_id
        self.ordinal = ordinal
        self.exitcode = exitcode
        self.configuration_identity = configuration_identity
        if ordinal is None:
            message = f"research worker {worker_id} exited without an assigned trial"
        else:
            message = (
                f"research worker {worker_id} exited before sealing trial {ordinal}"
            )
        super().__init__(f"{message} (exitcode={exitcode})")


@contextmanager
def _allocation_tracing(enabled: bool) -> Iterator[None]:
    """Enable allocation tracing only for an explicitly diagnostic scope."""
    if not enabled:
        yield
        return
    import tracemalloc

    tracemalloc.start()
    try:
        yield
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()


def _traced_memory_peak_bytes() -> int:
    """Return the current diagnostic peak without affecting normal workers."""
    import tracemalloc

    if not tracemalloc.is_tracing():
        return 0
    return int(tracemalloc.get_traced_memory()[1])


def _reset_traced_memory_peak() -> None:
    import tracemalloc

    if tracemalloc.is_tracing():
        tracemalloc.reset_peak()


def process_memory_diagnostics(
    *,
    allocation_tracing: bool,
    allocation_trace_peak_bytes: int = 0,
    process_lifetime_peak_working_set_bytes: int | None = None,
) -> dict[str, Any]:
    """Describe operational memory measurements without entering evidence identity."""
    lifetime_peak = (
        None
        if process_lifetime_peak_working_set_bytes is None
        else max(int(process_lifetime_peak_working_set_bytes), 0)
    )
    return {
        "identity_bearing": False,
        "mode": "allocation_tracing" if allocation_tracing else "normal",
        "allocation_tracing_enabled": bool(allocation_tracing),
        "process_memory_metric": "peak_working_set_bytes",
        "allocation_trace_peak_bytes": max(int(allocation_trace_peak_bytes), 0),
        "memory_measurements": {
            "units": "bytes",
            "process_tree_aggregate_peak_working_set_bytes": None,
            "process_tree_measurement_status": "NOT_MEASURED_BY_SEARCH_POOL",
            "per_process_lifetime_peak_working_set_bytes": lifetime_peak,
            "per_trial_peak_working_set_bytes": None,
            "per_trial_measurement_status": "NOT_MEASURED",
        },
        "elapsed_scope_definitions": ELAPSED_SCOPE_DEFINITIONS,
        "limitations": (
            "tracemalloc adds Python allocation-tracing overhead and is diagnostic-only; "
            "the reported working-set peak is a per-process lifetime high-water mark, "
            "not a process-tree aggregate or a per-trial peak; neither measurement "
            "changes configuration, evidence, or reuse identity."
        ),
    }


def _process_memory_bytes() -> int:
    """Read RSS without adding a runtime dependency on Windows or Linux."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            get_current_process = ctypes.windll.kernel32.GetCurrentProcess
            get_current_process.restype = wintypes.HANDLE
            process = get_current_process()
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
            get_info.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            )
            get_info.restype = wintypes.BOOL
            get_info(process, ctypes.byref(counters), counters.cb)
            return int(counters.PeakWorkingSetSize)
        except (AttributeError, OSError, TypeError):
            return 0

    try:
        import resource

        getrusage = getattr(resource, "getrusage", None)
        usage_kind = getattr(resource, "RUSAGE_SELF", None)
        if getrusage is None or usage_kind is None:
            return 0
        value = int(getrusage(usage_kind).ru_maxrss)
        return value * (1024 if sys.platform == "linux" else 1)
    except (ImportError, AttributeError, OSError):
        return 0


def current_process_peak_working_set_bytes() -> int:
    """Expose the existing low-cost process metric to serial orchestration."""
    return _process_memory_bytes()


def _artifact_job_descriptor(task: SearchWorkerTask) -> Any:
    return SimpleNamespace(
        id=task.job_id,
        project_id=task.project_id,
        identity=SimpleNamespace(
            family=task.family_identity,
            dataset=task.dataset_identity,
            range=task.range_identity,
            benchmark=task.benchmark_identity,
            engine_identity=task.engine_identity,
            build_identity=task.build_identity,
            build_provenance=task.build_provenance,
        ),
    )


def _stage_worker_artifact(
    task: SearchWorkerTask, record: dict[str, Any]
) -> dict[str, Any]:
    """Atomically publish one process-local staging directory."""
    staging_root = Path(task.staging_root)
    staging_root.mkdir(parents=True, exist_ok=True)
    parent = staging_root / task.job_id / str(task.ordinal)
    parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="partial-", dir=parent))
    try:
        sections = record["sections"]
        exact_bar_chunks = record.get("exact_bar_chunks", [])
        if not isinstance(exact_bar_chunks, list):
            raise ValueError("exact-bar chunks must be a list before staging")
        exact_bar_descriptors = []
        for index, chunk in enumerate(exact_bar_chunks):
            if not isinstance(chunk, dict):
                raise ValueError("exact-bar chunk descriptor is invalid")
            payload = chunk.get("payload_blob")
            if not isinstance(payload, bytes):
                raise ValueError("exact-bar chunk payload is missing before staging")
            descriptor = {
                key: value for key, value in chunk.items() if key != "payload_blob"
            }
            exact_bar_descriptors.append(descriptor)
            exact_dir = temporary / "exact-bars"
            exact_dir.mkdir(exist_ok=True)
            (exact_dir / f"{index:08d}.bin").write_bytes(payload)
        manifest = {
            "schema": "research-search-staged-artifact/v1",
            "job_id": task.job_id,
            "ordinal": task.ordinal,
            "project_id": task.project_id,
            "configuration_identity": task.trial["configuration_identity"],
            "dataset_identity": task.dataset_identity,
            "range_identity": task.range_identity,
            "benchmark_identity": task.benchmark_identity,
            "engine_identity": task.engine_identity,
            "build_identity": task.build_identity,
            "build_provenance": task.build_provenance,
            "execution_identity": record.get("execution_identity"),
            "engine_configuration_identity": record.get(
                "engine_configuration_identity"
            ),
            "stage": record.get("stage"),
            "evidence_level": record.get("evidence_level"),
            "evidence_stage_identity": record.get("evidence_stage_identity"),
            "finalist_source_ordinal": record.get("finalist_source_ordinal"),
            "artifact_id": record["artifact_id"],
            "result_id": record["result_id"],
            "schema_version": record["schema_version"],
            "result_schema_identity": record["result_schema_identity"],
            "result_digest": record["result_digest"],
            "result_byte_length": record["result_byte_length"],
            "artifact_byte_length": record["artifact_byte_length"],
            "manifest_digest": record["manifest_digest"],
            "manifest_byte_length": record["manifest_byte_length"],
            "manifest_identity_digest": record.get("manifest_identity_digest"),
            "manifest_identity_byte_length": record.get(
                "manifest_identity_byte_length"
            ),
            "sections": sections,
            "exact_bar_chunks": exact_bar_descriptors,
            "exact_bar_chunk_byte_length": int(
                record.get("exact_bar_chunk_byte_length", 0)
            ),
            "summary": record["summary"],
        }
        for section, payload in record["section_bytes"].items():
            (temporary / f"{section}.bin").write_bytes(payload)
        manifest_path = temporary / "manifest.json"
        manifest_path.write_bytes(canonical_json(manifest))
        final = parent / temporary.name.removeprefix("partial-")
        os.replace(temporary, final)
        return {
            "manifest_path": str(final / "manifest.json"),
            "artifact_id": record["artifact_id"],
            "result_id": record["result_id"],
            "artifact_digest": record["manifest_digest"],
            "artifact_byte_length": record["artifact_byte_length"],
            "artifact_sections": list(sections),
        }
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def _canonical_context(repository_root: str) -> tuple[dict[str, Any], dict[str, Any]]:
    global _CANONICAL_CONTEXT
    context = _CANONICAL_CONTEXT
    if context is None or context[0] != repository_root:
        root = Path(repository_root)
        context = (
            repository_root,
            DatasetAnalysisService(root).datasets(),
            read_synchronized_production_archive(root),
        )
        _CANONICAL_CONTEXT = context
    return context[1], context[2]


def discard_staged_trial_staging(
    staging_root: str | Path, *, job_id: str, ordinal: int
) -> None:
    """Remove one private trial staging directory before a retry or resume."""
    if ordinal < 0:
        raise ValueError("trial ordinal must not be negative")
    path = Path(staging_root) / job_id / str(ordinal)
    shutil.rmtree(path, ignore_errors=True)


def discard_staged_job_staging(staging_root: str | Path, *, job_id: str) -> None:
    """Remove only the private staging directory owned by one search job."""
    shutil.rmtree(Path(staging_root) / job_id, ignore_errors=True)


def run_canonical_search_trial(
    task: SearchWorkerTask,
    cancel_event: Any,
    progress: Callable[[int, int], None],
) -> WorkerResult:
    """Execute one canonical trial and stage only its immutable artifact."""
    started = time.perf_counter()
    cpu_started = time.process_time()
    timing = ResearchTimingRecorder(
        record_wall_intervals=wall_interval_recording_enabled(),
        elapsed_scope_id="process_worker_function_through_staging/v1",
    )
    try:
        if cancel_event.is_set():
            raise SearchWorkerCancelled("search cancellation requested")
        discard_staged_trial_staging(
            task.staging_root, job_id=task.job_id, ordinal=task.ordinal
        )
        scope = RESEARCH_CACHE.begin_scope()
        browser, panel = _canonical_context(task.repository_root)
        request = GridLabRunRequest.model_validate(task.request)
        trial = ResearchSearchTrial.model_validate(task.trial)

        def report(completed: int, total: int) -> None:
            if cancel_event.is_set():
                raise SearchWorkerCancelled("search cancellation requested")
            progress(completed, total)

        evidence = compute_gridlab_run_evidence(
            request,
            browser,
            panel,
            Path(task.repository_root),
            build_gridlab_studio_configuration(),
            progress_callback=report,
            build_provenance=task.build_provenance,
            timing=timing,
        )
        with timing.phase("model_projection"):
            evidence_payload = evidence.model_dump(mode="json")
        with timing.phase("hard_gate_evaluation"):
            result = decorate_staged_evidence(
                trial, evaluate_hard_gates(evidence_payload)
            )
        trial = trial.model_copy(
            update={
                "engine_configuration_identity": evidence.submitted_configuration.effective_identity,
                "execution_identity": evidence.provenance.execution_identity,
            }
        )
        with timing.phase("artifact_encoding_compression"):
            artifact_record = build_artifact_record(
                _artifact_job_descriptor(task), trial, result, verify=False
            )
        with timing.phase("verification"):
            # The builder has already computed the result digest and identity
            # from this immutable result.  The second boundary verifies the
            # sealed sections and manifest without re-encoding the result.
            verify_artifact_record(
                artifact_record, sections_to_verify=ARTIFACT_IDENTITY_SECTIONS
            )
        timing.update_counts(
            bars=int(result.get("engine", {}).get("bars", 0)),
            fills=len(result.get("engine", {}).get("trades", [])),
            artifact_sections=len(artifact_record["sections"]),
        )
        timing.update_raw_bytes(result=artifact_record["result_byte_length"])
        timing.update_compressed_bytes(
            artifact=sum(
                descriptor["byte_length"]
                for descriptor in artifact_record["sections"].values()
            ),
            manifest=artifact_record["manifest_byte_length"],
        )
        with timing.phase("staging"):
            artifact_reference = _stage_worker_artifact(task, artifact_record)
        elapsed = time.perf_counter() - started
        diagnostics = timing.finalize(
            status="COMPLETED",
            worker_elapsed_seconds=elapsed,
            process_elapsed_seconds=elapsed,
            peak_working_set_bytes=_process_memory_bytes(),
        )
        return WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id="",
            status="COMPLETED",
            engine_configuration_identity=(
                evidence.submitted_configuration.effective_identity
            ),
            execution_identity=evidence.provenance.execution_identity,
            artifact_reference=artifact_reference,
            result_summary=artifact_record["summary"],
            elapsed_seconds=elapsed,
            cpu_seconds=time.process_time() - cpu_started,
            peak_memory_bytes=_process_memory_bytes(),
            cache_diagnostics=RESEARCH_CACHE.scope_diagnostics(scope),
            diagnostics=diagnostics,
        )
    except SearchWorkerCancelled as exc:
        setattr(
            exc,
            "research_timing_diagnostics",
            timing.finalize(
                status="CANCELLED",
                worker_elapsed_seconds=time.perf_counter() - started,
                process_elapsed_seconds=time.perf_counter() - started,
                peak_working_set_bytes=_process_memory_bytes(),
            ),
        )
        raise
    except Exception as exc:
        setattr(
            exc,
            "research_timing_diagnostics",
            timing.finalize(
                status="FAILED",
                worker_elapsed_seconds=time.perf_counter() - started,
                process_elapsed_seconds=time.perf_counter() - started,
                peak_working_set_bytes=_process_memory_bytes(),
            ),
        )
        raise


class _ChildCancelSignal:
    """Cooperative cancel flag fed by coordinator messages on the task pipe.

    The coordinator only sends tasks to idle children, so any message seen while
    a trial is running is a control message.
    """

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self._cancelled = False

    def note(self, kind: str) -> None:
        if kind in {"cancel", "stop"}:
            self._cancelled = True

    def is_set(self) -> bool:
        try:
            while not self._cancelled and self._connection.poll(0):
                self.note(self._connection.recv()[0])
        except (EOFError, OSError):
            self._cancelled = True
        return self._cancelled


def _worker_loop(
    connection: Any,
    worker_id: str,
    worker_fn: Callable[[Any, Any, Callable[[int, int], None]], WorkerResult],
    allocation_tracing: bool = False,
) -> None:
    cancel_signal = _ChildCancelSignal(connection)
    try:
        with _allocation_tracing(allocation_tracing):
            connection.send({"kind": "ready", "worker_id": worker_id})
            while True:
                kind, payload = connection.recv()
                if kind in {"stop", "cancel"}:
                    cancel_signal.note(kind)
                    if kind == "stop":
                        return
                    continue
                task = payload
                connection.send(
                    {
                        "kind": "started",
                        "worker_id": worker_id,
                        "job_id": task.job_id,
                        "ordinal": task.ordinal,
                    }
                )
                _run_one_task(
                    connection,
                    worker_id,
                    worker_fn,
                    cancel_signal,
                    task,
                    allocation_tracing,
                )
    except (EOFError, OSError):
        # The coordinator closed its end; there is no one left to report to.
        return


def _run_one_task(
    connection: Any,
    worker_id: str,
    worker_fn: Callable[[Any, Any, Callable[[int, int], None]], WorkerResult],
    cancel_signal: _ChildCancelSignal,
    task: Any,
    allocation_tracing: bool,
) -> None:
    def progress(completed: int, total: int) -> None:
        connection.send(
            {
                "kind": "progress",
                "worker_id": worker_id,
                "job_id": task.job_id,
                "ordinal": task.ordinal,
                "completed": int(completed),
                "total": int(total),
            }
        )

    started = time.perf_counter()
    cpu_started = time.process_time()
    if allocation_tracing:
        _reset_traced_memory_peak()
    try:
        result = worker_fn(task, cancel_signal, progress)
    except SearchWorkerCancelled as exc:
        discard_staged_trial_staging(
            task.staging_root, job_id=task.job_id, ordinal=task.ordinal
        )
        result = WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id=worker_id,
            status="CANCELLED",
            error=str(exc),
            elapsed_seconds=time.perf_counter() - started,
            cpu_seconds=0.0,
            peak_memory_bytes=_process_memory_bytes(),
            diagnostics=getattr(exc, "research_timing_diagnostics", None),
        )
    except Exception as exc:  # preserve a trial-local failure
        discard_staged_trial_staging(
            task.staging_root, job_id=task.job_id, ordinal=task.ordinal
        )
        result = WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id=worker_id,
            status="FAILED",
            error=f"{type(exc).__name__}: {exc}",
            elapsed_seconds=time.perf_counter() - started,
            cpu_seconds=max(time.process_time() - cpu_started, 0.0),
            peak_memory_bytes=_process_memory_bytes(),
            diagnostics=getattr(exc, "research_timing_diagnostics", None),
        )
    if result.diagnostics is None:
        fallback_timing = ResearchTimingRecorder(
            elapsed_scope_id="process_worker_function_through_staging/v1"
        )
        fallback_timing.add_duration("canonical_replay", result.elapsed_seconds)
        result = replace(
            result,
            diagnostics=fallback_timing.finalize(
                status=result.status,
                worker_elapsed_seconds=result.elapsed_seconds,
                process_elapsed_seconds=result.elapsed_seconds,
                end_to_end_elapsed_seconds=result.elapsed_seconds,
                peak_working_set_bytes=result.peak_memory_bytes,
            ),
        )
    if allocation_tracing:
        result = replace(
            result,
            allocation_trace_peak_bytes=max(
                result.allocation_trace_peak_bytes,
                _traced_memory_peak_bytes(),
            ),
        )
    if result.worker_id != worker_id:
        result = replace(result, worker_id=worker_id)
    connection.send({"kind": "result", "worker_id": worker_id, "payload": result})


@dataclass
class _WorkerSlot:
    index: int
    worker_id: str
    connection: Connection | PipeConnection | None
    process: Any
    task: SearchWorkerTask | None = None
    attempt: int = 0
    ready: bool = False
    started_at: float = 0.0


WORKER_STARTUP_TIMEOUT_SECONDS = 300.0


class BoundedProcessPool:
    """A small coordinator-owned pool with explicit crash and cancel policy."""

    def __init__(
        self,
        workers: int | None = None,
        *,
        worker_fn: Callable[
            [Any, Any, Callable[[int, int], None]], WorkerResult
        ] = run_canonical_search_trial,
        max_retries: int = 1,
        allocation_tracing: bool = False,
        diagnostic_mode: bool | None = None,
        reuse_workers: bool = False,
    ) -> None:
        self.worker_count = conservative_worker_count(workers)
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        self.worker_fn = worker_fn
        self.max_retries = max_retries
        self.reuse_workers = bool(reuse_workers)
        self._closed = False
        if diagnostic_mode is not None:
            if allocation_tracing and not diagnostic_mode:
                raise ValueError("diagnostic_mode conflicts with allocation_tracing")
            allocation_tracing = diagnostic_mode
        self.allocation_tracing = bool(allocation_tracing)
        self._context = mp.get_context("spawn")
        self._cancel_requested = False
        self._slots: list[_WorkerSlot] = []
        self._message_bytes = 0
        self._results: list[WorkerResult] = []
        self._task_wall_seconds = 0.0
        self._cpu_seconds = 0.0
        self._memory_high_water = 0
        self._active_workers_high_water = 0
        self._allocation_trace_high_water = 0
        self._completed = 0
        self._started_at = 0.0

    def _start_slot(self, index: int, attempt: int) -> _WorkerSlot:
        worker_id = f"research-process-{index + 1}-attempt-{attempt + 1}"
        coordinator_end, child_end = self._context.Pipe(duplex=True)
        process = self._context.Process(
            target=_worker_loop,
            args=(child_end, worker_id, self.worker_fn, self.allocation_tracing),
            daemon=True,
        )
        try:
            process.start()
        except BaseException:
            try:
                child_end.close()
            except OSError:
                pass
            try:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=1)
            except (AssertionError, OSError):
                pass
            try:
                coordinator_end.close()
            except OSError:
                pass
            raise
        child_end.close()
        return _WorkerSlot(
            index,
            worker_id,
            coordinator_end,
            process,
            attempt=attempt,
            started_at=time.perf_counter(),
        )

    @staticmethod
    def _serialised_size(value: Any) -> int:
        try:
            return len(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL))
        except (pickle.PicklingError, TypeError):
            return 0

    def _snapshot(self, pending: int) -> PoolSnapshot:
        elapsed = max(time.perf_counter() - self._started_at, 0.000001)
        throughput = self._completed / elapsed
        efficiency = (
            self._task_wall_seconds / elapsed / self.worker_count
            if self._task_wall_seconds > 0
            else None
        )
        return PoolSnapshot(
            configured_workers=self.worker_count,
            active_workers=sum(slot.task is not None for slot in self._slots),
            queued_trials=pending,
            completed_trials=self._completed,
            throughput_per_second=throughput,
            parallel_efficiency=efficiency,
            cpu_utilization_percent=(self._cpu_seconds / elapsed) * 100,
            memory_high_water_bytes=self._memory_high_water,
            process_message_bytes=self._message_bytes,
            allocation_tracing_enabled=self.allocation_tracing,
            allocation_trace_high_water_bytes=self._allocation_trace_high_water,
            active_workers_high_water=self._active_workers_high_water,
        )

    def _consume_message(self, message: dict[str, Any]) -> None:
        self._message_bytes += self._serialised_size(message)

    def _replace_dead_slot(
        self, slot: _WorkerSlot, pending: deque[SearchWorkerTask]
    ) -> None:
        task = slot.task
        if task is None and not pending:
            return
        if slot.attempt < self.max_retries:
            slot.process.join(timeout=0.1)
            if slot.process.is_alive():
                slot.process.terminate()
                slot.process.join(timeout=1)
            replacement = self._start_slot(slot.index, slot.attempt + 1)
            replacement.task = None
            self._close_connection(slot)
            self._slots[slot.index] = replacement
            if task is not None:
                discard_staged_trial_staging(
                    task.staging_root, job_id=task.job_id, ordinal=task.ordinal
                )
                pending.appendleft(task)
            return
        if task is not None:
            discard_staged_trial_staging(
                task.staging_root, job_id=task.job_id, ordinal=task.ordinal
            )
        raise WorkerCrashedError(
            slot.worker_id,
            task.ordinal if task is not None else None,
            slot.process.exitcode,
            configuration_identity=(
                str(task.trial["configuration_identity"])
                if task is not None
                and task.trial.get("configuration_identity") is not None
                else None
            ),
        )

    @staticmethod
    def _close_connection(slot: _WorkerSlot) -> None:
        if slot.connection is None:
            return
        try:
            slot.connection.close()
        except OSError:
            pass
        slot.connection = None

    def _handle_dead(self, slot: _WorkerSlot, pending: deque[SearchWorkerTask]) -> None:
        slot.ready = False
        slot.process.join(timeout=0.5)
        if slot.process.is_alive():
            slot.process.terminate()
            slot.process.join(timeout=1)
        self._replace_dead_slot(slot, pending)
        if self._slots[slot.index] is slot:
            self._close_connection(slot)

    def _next_message(
        self, pending: deque[SearchWorkerTask]
    ) -> tuple[_WorkerSlot, dict[str, Any]] | None:
        """Return one worker message, or None after a bounded wait.

        Messages a child already sent are read before liveness is judged, so a
        result written just before the child exits is never retried as a crash.
        A dead child is detected through its process sentinel, so the coordinator
        cannot block on a pipe that no one will read.
        """
        for slot in self._slots:
            if slot.connection is None:
                continue
            try:
                connection_ready = slot.connection.poll(0)
            except (EOFError, OSError):
                self._handle_dead(slot, pending)
                return None
            if connection_ready:
                try:
                    return slot, slot.connection.recv()
                except (EOFError, OSError):
                    self._handle_dead(slot, pending)
                    return None
        waitables: dict[Any, _WorkerSlot] = {}
        for slot in self._slots:
            if slot.connection is None:
                continue
            waitables[slot.connection] = slot
            if slot.process.is_alive():
                waitables[slot.process.sentinel] = slot
        if not waitables:
            return None
        for handle in wait(list(waitables), timeout=0.05):
            slot = waitables[handle]
            if handle is slot.connection:
                try:
                    return slot, slot.connection.recv()
                except (EOFError, OSError):
                    pass
            if slot.connection is not None:
                try:
                    if slot.connection.poll(0):
                        return slot, slot.connection.recv()
                except (EOFError, OSError):
                    pass
            self._handle_dead(slot, pending)
            return None
        return None

    def run(
        self,
        tasks: list[SearchWorkerTask],
        *,
        should_cancel: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int, int, PoolSnapshot], None] | None = None,
        on_result: Callable[[WorkerResult, PoolSnapshot], None] | None = None,
    ) -> ParallelRunReport:
        if self._closed:
            raise RuntimeError("research process pool is closed")
        if not tasks:
            return ParallelRunReport((), self._snapshot(0))
        self._results = []
        self._message_bytes = 0
        self._task_wall_seconds = 0.0
        self._cpu_seconds = 0.0
        self._memory_high_water = 0
        self._active_workers_high_water = 0
        self._allocation_trace_high_water = 0
        self._completed = 0
        self._cancel_requested = False
        self._started_at = time.perf_counter()
        previous_slots = self._slots if self.reuse_workers else []
        self._slots = []
        try:
            for index in range(self.worker_count):
                retained = (
                    previous_slots[index]
                    if index < len(previous_slots)
                    else None
                )
                if (
                    retained is not None
                    and retained.process.is_alive()
                    and retained.connection is not None
                ):
                    retained.task = None
                    retained.ready = True
                    self._slots.append(retained)
                    continue
                if retained is not None:
                    retained.process.join(timeout=0)
                    self._close_connection(retained)
                self._slots.append(self._start_slot(index, 0))
        except BaseException:
            self.shutdown(cancel=True)
            raise
        pending: deque[SearchWorkerTask] = deque(tasks)
        cancelled = False
        aborted = False
        try:
            while pending or any(slot.task is not None for slot in self._slots):
                if should_cancel is not None and should_cancel():
                    cancelled = True
                    self._signal_cancel()
                    break
                for slot_index in range(len(self._slots)):
                    slot = self._slots[slot_index]
                    if slot.task is None and not slot.process.is_alive():
                        self._replace_dead_slot(slot, pending)
                        continue
                    if (
                        not slot.ready
                        and slot.process.is_alive()
                        and time.perf_counter() - slot.started_at
                        > WORKER_STARTUP_TIMEOUT_SECONDS
                    ):
                        self._handle_dead(slot, pending)
                        continue
                    if slot.task is None and pending and slot.ready:
                        task = pending[0]
                        slot.task = task
                        try:
                            if slot.connection is None:
                                raise OSError(
                                    "research worker connection is unavailable"
                                )
                            slot.connection.send(("task", task))
                        except (EOFError, OSError):
                            slot.task = None
                            self._handle_dead(slot, pending)
                            continue
                        pending.popleft()
                        self._message_bytes += self._serialised_size(("task", task))
                        self._active_workers_high_water = max(
                            self._active_workers_high_water,
                            sum(
                                candidate.task is not None for candidate in self._slots
                            ),
                        )
                item = self._next_message(pending)
                if item is None:
                    continue
                message_slot, message = item
                self._consume_message(message)
                kind = message.get("kind")
                if kind == "progress":
                    if on_progress is not None:
                        on_progress(
                            int(message["ordinal"]),
                            int(message["completed"]),
                            int(message["total"]),
                            self._snapshot(len(pending)),
                        )
                elif kind == "result":
                    result = message["payload"]
                    if not isinstance(result, WorkerResult):
                        raise TypeError("research process returned an invalid outcome")
                    result_slot = next(
                        (
                            candidate
                            for candidate in self._slots
                            if candidate.worker_id == message.get("worker_id")
                        ),
                        None,
                    )
                    if result_slot is None or result_slot.task is None:
                        raise WorkerCrashedError(
                            str(message.get("worker_id")),
                            result.ordinal,
                            None,
                            configuration_identity=result.engine_configuration_identity,
                        )
                    result_slot.task = None
                    self._results.append(result)
                    self._completed += 1
                    self._task_wall_seconds += max(result.elapsed_seconds, 0.0)
                    self._cpu_seconds += max(result.cpu_seconds, 0.0)
                    self._memory_high_water = max(
                        self._memory_high_water, result.peak_memory_bytes
                    )
                    self._allocation_trace_high_water = max(
                        self._allocation_trace_high_water,
                        result.allocation_trace_peak_bytes,
                    )
                    if on_result is not None:
                        on_result(result, self._snapshot(len(pending)))
                elif kind == "ready":
                    message_slot.ready = True
                elif kind != "started":
                    raise ValueError(f"unknown research process message: {kind!r}")
            if cancelled:
                for slot in self._slots:
                    slot.task = None
                return ParallelRunReport(
                    tuple(sorted(self._results, key=lambda item: item.ordinal)),
                    self._snapshot(len(pending)),
                    cancelled=True,
                )
            return ParallelRunReport(
                tuple(sorted(self._results, key=lambda item: item.ordinal)),
                self._snapshot(len(pending)),
            )
        except BaseException:
            aborted = True
            self._signal_cancel()
            raise
        finally:
            if not self.reuse_workers or cancelled or aborted:
                self.shutdown(cancel=cancelled or aborted)

    def _signal_cancel(self) -> None:
        self._cancel_requested = True
        for slot in self._slots:
            if slot.connection is None or not slot.process.is_alive():
                continue
            try:
                slot.connection.send(("cancel", None))
            except OSError:
                pass

    def shutdown(self, *, cancel: bool = False) -> None:
        for slot in self._slots:
            if cancel or slot.connection is None or not slot.process.is_alive():
                continue
            try:
                slot.connection.send(("stop", None))
            except OSError:
                pass
        for slot in self._slots:
            if cancel and slot.process.is_alive():
                slot.process.terminate()
            slot.process.join(timeout=2)
            if slot.process.is_alive():
                slot.process.terminate()
                slot.process.join(timeout=1)
            self._close_connection(slot)
        self._slots = []

    def close(self, *, cancel: bool = False) -> None:
        """Stop retained workers and make this pool unusable."""
        if self._closed:
            return
        self.reuse_workers = False
        try:
            self.shutdown(cancel=cancel)
        finally:
            self._closed = True


def read_staged_artifact(
    reference: dict[str, Any], *, expected_job_id: str, expected_ordinal: int
) -> dict[str, Any]:
    """Verify a complete staged artifact before the coordinator publishes it."""
    manifest_path = Path(str(reference["manifest_path"]))
    manifest = json.loads(manifest_path.read_bytes().decode("utf-8"))
    if (
        manifest.get("schema") != "research-search-staged-artifact/v1"
        or manifest.get("job_id") != expected_job_id
        or int(manifest.get("ordinal", -1)) != expected_ordinal
        or manifest.get("artifact_id") != reference.get("artifact_id")
    ):
        raise ValueError("staged research artifact identity mismatch")
    sections = manifest.get("sections")
    if not isinstance(sections, dict) or set(sections) != set(ARTIFACT_SECTIONS):
        raise ValueError("staged research artifact manifest has no sections")
    section_bytes: dict[str, bytes] = {}
    for section, descriptor in sections.items():
        payload_path = manifest_path.parent / f"{section}.bin"
        payload = payload_path.read_bytes()
        if (
            len(payload) != int(descriptor["byte_length"])
            or hashlib.sha256(payload).hexdigest() != descriptor["digest"]
        ):
            raise ValueError(f"staged research artifact section is corrupt: {section}")
        section_bytes[section] = payload
    exact_bar_descriptors = manifest.get("exact_bar_chunks", [])
    if not isinstance(exact_bar_descriptors, list):
        raise ValueError("staged exact-bar manifest is invalid")
    exact_bar_chunks: list[dict[str, Any]] = []
    exact_bar_chunk_byte_length = 0
    exact_dir = manifest_path.parent / "exact-bars"
    for index, descriptor in enumerate(exact_bar_descriptors):
        if not isinstance(descriptor, dict):
            raise ValueError("staged exact-bar descriptor is invalid")
        payload = (exact_dir / f"{index:08d}.bin").read_bytes()
        expected_length = descriptor.get("payload_byte_length")
        expected_digest = descriptor.get("payload_digest")
        if (
            type(expected_length) is not int
            or expected_length < 0
            or len(payload) != expected_length
            or not isinstance(expected_digest, str)
            or hashlib.sha256(payload).hexdigest() != expected_digest
        ):
            raise ValueError(f"staged exact-bar chunk is corrupt: {index}")
        exact_bar_chunk_byte_length += len(payload)
        exact_bar_chunks.append({**descriptor, "payload_blob": payload})
    declared_exact_bar_bytes = manifest.get("exact_bar_chunk_byte_length", 0)
    if (
        type(declared_exact_bar_bytes) is not int
        or declared_exact_bar_bytes != exact_bar_chunk_byte_length
    ):
        raise ValueError("staged exact-bar byte length is inconsistent")
    manifest_bytes = canonical_json(sections)
    if (
        len(manifest_bytes) != int(manifest["manifest_byte_length"])
        or hashlib.sha256(manifest_bytes).hexdigest() != manifest["manifest_digest"]
        or artifact_identity(
            str(manifest["result_id"]),
            str(manifest["result_digest"]),
            int(manifest["result_byte_length"]),
        )
        != manifest["artifact_id"]
        or sum(len(payload) for payload in section_bytes.values())
        + exact_bar_chunk_byte_length
        != int(manifest["artifact_byte_length"])
    ):
        raise ValueError("staged research artifact manifest is corrupt")
    record = {
        "artifact_id": manifest["artifact_id"],
        "result_id": manifest["result_id"],
        "schema_version": manifest["schema_version"],
        "result_schema_identity": manifest["result_schema_identity"],
        "result_digest": manifest["result_digest"],
        "result_byte_length": int(manifest["result_byte_length"]),
        "artifact_byte_length": int(manifest["artifact_byte_length"]),
        "manifest_digest": manifest["manifest_digest"],
        "manifest_byte_length": int(manifest["manifest_byte_length"]),
        "manifest_identity_digest": manifest.get("manifest_identity_digest"),
        "manifest_identity_byte_length": (
            None
            if manifest.get("manifest_identity_byte_length") is None
            else int(manifest["manifest_identity_byte_length"])
        ),
        "sections": sections,
        "section_bytes": section_bytes,
        "exact_bar_chunks": exact_bar_chunks,
        "exact_bar_chunk_byte_length": exact_bar_chunk_byte_length,
        "summary": manifest["summary"],
        "project_id": manifest.get("project_id"),
        "source_job_id": manifest.get("job_id"),
        "source_trial_ordinal": int(manifest.get("ordinal", -1)),
        "configuration_identity": manifest.get("configuration_identity"),
        "dataset_identity": manifest.get("dataset_identity"),
        "range_identity": manifest.get("range_identity"),
        "benchmark_identity": manifest.get("benchmark_identity"),
        "engine_identity": manifest.get("engine_identity"),
        "build_identity": manifest.get("build_identity"),
        "build_provenance": manifest.get("build_provenance"),
        "execution_identity": manifest.get("execution_identity"),
        "engine_configuration_identity": manifest.get("engine_configuration_identity"),
        "stage": manifest.get("stage"),
        "evidence_level": manifest.get("evidence_level"),
        "evidence_stage_identity": manifest.get("evidence_stage_identity"),
        "finalist_source_ordinal": manifest.get("finalist_source_ordinal"),
    }
    try:
        verify_artifact_record(record)
    except Exception as exc:
        raise ValueError(
            f"staged research artifact envelope is inconsistent: {exc}"
        ) from exc
    return record


def discard_staged_artifact(reference: dict[str, Any]) -> None:
    """Remove a successfully published private staging directory."""
    manifest_path = Path(str(reference.get("manifest_path", "")))
    if manifest_path.name == "manifest.json":
        shutil.rmtree(manifest_path.parent, ignore_errors=True)
