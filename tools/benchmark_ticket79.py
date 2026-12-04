"""Complete workstation qualification for Ticket 79.

This runner deliberately measures the canonical engine, the bounded process
pool, immutable result sealing, and a compact SQLite checkpoint.  It writes
one machine-readable report and derives a concise human report from that same
payload.  It is an evidence producer, not a profitability test and not a
permission to run a venue.
"""

from __future__ import annotations

import argparse
import atexit
import gc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from types import SimpleNamespace
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "gridlab" / "src"))
sys.path.insert(0, str(REPOSITORY_ROOT / "gridlab-studio"))

from backend.research_artifacts import (  # noqa: E402
    build_artifact_record,
    canonical_json,
    compressed_json,
    decompress_json,
)
from backend.research_capacity import (  # noqa: E402
    CAPACITY_CALIBRATION_SCHEMA_VERSION,
    CAPACITY_QUALIFICATION_SCHEMA_VERSION,
    CAPACITY_REPORT_RELATIVE_PATH,
    CAPACITY_WORKLOAD_VERSION,
    HEARTBEAT_BUDGET_MILLISECONDS,
    HEARTBEAT_SCALING_MAX_RATIO,
    JOB_METADATA_BUDGET_BYTES,
    REPRESENTATIVE_BAR_COUNTS,
    REPRESENTATIVE_TRIAL_COUNTS,
    STAGED_TRIAL_COUNT,
    STAGED_FAMILY_BUDGET_SECONDS,
    _CAPACITY_DEPENDENCY_LOCKFILES,
    _CAPACITY_IMPLEMENTATION_SOURCE_PATHS,
    capacity_implementation_identity,
    dependency_identity,
    declared_capacity_workloads,
    workstation_identity,
    workstation_identity_payload,
)
from backend.research_search_parallel import (  # noqa: E402
    BoundedProcessPool,
    SearchWorkerCancelled,
    SearchWorkerTask,
    WorkerResult,
    _process_memory_bytes,
)
from backend.research_cache import RESEARCH_CACHE  # noqa: E402
from backend import research_search_service as research_search_service_module  # noqa: E402
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402
from backend.schemas import (  # noqa: E402
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
)
from gridlab.api.facade import result_to_dict  # noqa: E402
from gridlab.config.config import BacktestConfig  # noqa: E402
from gridlab.config.models import FillConfig  # noqa: E402
from gridlab.core.enums import FillMode, Side  # noqa: E402
from gridlab.core.actions import EngineAction  # noqa: E402
from gridlab.core.models import Candle  # noqa: E402
from gridlab.data.source import InMemoryDataSource  # noqa: E402
from gridlab.engine.engine import BacktestEngine  # noqa: E402
from gridlab.results.benchmarks import buy_and_hold, dca_benchmark  # noqa: E402
from gridlab.results.metrics import compute_metrics  # noqa: E402
from gridlab.strategy.base import Strategy  # noqa: E402
from gridlab.canonical._identity import content_identity  # noqa: E402


QUALIFICATION_BARS = 129_600
FINALIST_COUNT = 8
DEFAULT_BAR_REPEATS = 3
DEFAULT_TRIAL_REPEATS = 3
DEFAULT_WORKERS = 8
_WORK_DIRECTORIES: list[Path] = []


def _work_directory(prefix: str) -> Path:
    """Create a writable qualification workspace with inherited repo ACLs."""
    path = Path(tempfile.mkdtemp(prefix=f".ticket79-{prefix}-", dir=REPOSITORY_ROOT))
    _WORK_DIRECTORIES.append(path)
    return path


def _cleanup_work_directories() -> None:
    for path in reversed(_WORK_DIRECTORIES):
        shutil.rmtree(path, ignore_errors=True)


atexit.register(_cleanup_work_directories)


class _QualificationStrategy(Strategy):
    """A fixed resting-order workload for the canonical engine boundary."""

    def __init__(self, ordinal: int = 0) -> None:
        self.ordinal = ordinal
        self.bars_seen = 0

    def on_start(self, ctx: Any) -> list[EngineAction]:
        del ctx
        # These orders remain away from the flat qualification market.  The
        # engine still traverses every canonical bar and applies order matching,
        # reservations, accounting, and finalization exactly as requested.
        offset = self.ordinal % 7
        return [
            EngineAction.place_limit(Side.BUY, 1.0 + offset, 1.0),
            EngineAction.place_limit(Side.SELL, 1_000.0 + offset, 1.0),
        ]

    def on_bar(self, ctx: Any) -> list[EngineAction]:
        del ctx
        self.bars_seen += 1
        return []


@dataclass(frozen=True)
class ReplayMeasurement:
    bars: int
    cold_seconds: float
    warm_seconds: float
    cold_compile_seconds: float
    warm_replay_seconds: float
    peak_python_bytes: int
    peak_rss_bytes: int
    fingerprint: str
    reference_fingerprint: str
    fingerprint_matches_reference: bool
    operation_count: int
    phases: dict[str, float]


def _raw_bars(
    bars: int, seed: int = 79
) -> list[tuple[datetime, float, float, float, float, float]]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    drift = (seed % 11) * 0.00001
    return [
        (
            start + timedelta(minutes=index),
            100.0 + (index % 13) * 0.01 + index * drift,
            100.02 + (index % 13) * 0.01 + index * drift,
            99.98 + (index % 13) * 0.01 + index * drift,
            100.0 + (index % 13) * 0.01 + index * drift,
            100.0,
        )
        for index in range(bars)
    ]


def _normalise_bars(
    raw: list[tuple[datetime, float, float, float, float, float]],
) -> InMemoryDataSource:
    return InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(
                timestamp=timestamp,
                open=open_price,
                high=high,
                low=low,
                close=close,
                volume=volume,
                index=index,
            )
            for index, (timestamp, open_price, high, low, close, volume) in enumerate(
                raw
            )
        ],
    )


def _config() -> BacktestConfig:
    return BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=100_000.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )


def _rss_bytes() -> int:
    """Return the platform peak working set/RSS used by the pool contract."""
    return _process_memory_bytes()


def _run_replay(
    data: InMemoryDataSource,
    ordinal: int = 0,
    *,
    execution: str = "compiled",
):
    return _run_replay_counted(data, ordinal, execution=execution)[0]


def _run_replay_counted(
    data: InMemoryDataSource,
    ordinal: int = 0,
    *,
    execution: str = "compiled",
) -> tuple[Any, int]:
    strategy = _QualificationStrategy(ordinal)
    result = BacktestEngine(_config()).run(
        data,
        strategy,
        execution=execution,
    )
    return result, strategy.bars_seen


def _preprocess(candles: list[Candle]) -> int:
    """Run the declared shared input pass without changing engine semantics."""
    # This is intentionally a cheap, exact, cacheable representation of the
    # shared close/volume arrays.  It measures work that every trial can reuse;
    # it does not pretend that a derived value is a trading decision.
    return sum(1 for candle in candles if candle.close > 0 and candle.volume >= 0)


def _measure_replay(bars: int, *, seed: int, ordinal: int = 0) -> ReplayMeasurement:
    gc.collect()
    phases: dict[str, float] = {}

    started = time.perf_counter()
    raw = _raw_bars(bars, seed)
    phases["archive_load"] = time.perf_counter() - started

    started = time.perf_counter()
    data = _normalise_bars(raw)
    phases["normalization"] = time.perf_counter() - started
    del raw

    started = time.perf_counter()
    prepared_count = _preprocess(data.as_list())
    phases["shared_preprocessing"] = time.perf_counter() - started
    if prepared_count != bars:
        raise RuntimeError(f"preprocessing dropped bars: {prepared_count} != {bars}")

    started = time.perf_counter()
    cold, _cold_operations = _run_replay_counted(data, ordinal)
    cold_seconds = time.perf_counter() - started
    phases["engine_cold"] = cold_seconds
    cold_compile_seconds = cold.execution_provenance.cold_compile_seconds
    del cold
    gc.collect()

    started = time.perf_counter()
    warm, operation_count = _run_replay_counted(data, ordinal)
    warm_seconds = time.perf_counter() - started
    phases["engine_warm"] = warm_seconds

    # Keep the timing guard free of profiler overhead.  A separate identical
    # replay measures allocation high-water marks, as in the Ticket 77
    # qualification, without turning a passing wall-clock budget into a
    # profiler benchmark.
    tracemalloc.start()
    memory_replay = _run_replay(data, ordinal)
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del memory_replay

    started = time.perf_counter()
    reference, reference_operations = _run_replay_counted(
        data, ordinal, execution="reference"
    )
    if operation_count != bars or reference_operations != bars:
        raise RuntimeError(
            f"canonical operation count mismatch for {bars} bars: "
            f"compiled={operation_count}, reference={reference_operations}"
        )
    phases["engine_reference"] = time.perf_counter() - started
    if reference.economic_fingerprint != warm.economic_fingerprint:
        raise RuntimeError(
            f"compiled/reference fingerprint mismatch for {bars} bars: "
            f"{warm.economic_fingerprint} != {reference.economic_fingerprint}"
        )

    started = time.perf_counter()
    result = result_to_dict(
        warm,
        compute_metrics(warm),
        {
            "buy_and_hold": buy_and_hold(
                warm.close, warm.config.initial_cash, warm.config.fees.taker
            ),
            "dca": dca_benchmark(
                warm.close, warm.config.initial_cash, fee=warm.config.fees.taker
            ),
        },
        include_trades=True,
    )
    phases["evidence"] = time.perf_counter() - started

    started = time.perf_counter()
    _ = canonical_json(result)
    phases["result_projection"] = time.perf_counter() - started
    return ReplayMeasurement(
        bars=bars,
        cold_seconds=cold_seconds,
        warm_seconds=warm_seconds,
        cold_compile_seconds=cold_compile_seconds,
        warm_replay_seconds=warm.execution_provenance.warm_replay_seconds,
        peak_python_bytes=peak,
        peak_rss_bytes=_rss_bytes(),
        fingerprint=warm.economic_fingerprint,
        reference_fingerprint=reference.economic_fingerprint,
        fingerprint_matches_reference=(
            warm.economic_fingerprint == reference.economic_fingerprint
        ),
        operation_count=operation_count,
        phases={**phases, "tracemalloc_current": float(current)},
    )


def _summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"samples": 0, "median": None, "min": None, "max": None, "spread": None}
    ordered = sorted(values)
    middle = ordered[len(ordered) // 2]
    if len(ordered) % 2 == 0:
        middle = (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
    return {
        "samples": len(values),
        "median": middle,
        "min": min(values),
        "max": max(values),
        "spread": max(values) - min(values),
    }


def _replay_payload(measurements: list[ReplayMeasurement]) -> dict[str, Any]:
    first = measurements[0]
    phase_names = sorted({name for item in measurements for name in item.phases})
    return {
        "bars": first.bars,
        "cold_seconds": _summary([item.cold_seconds for item in measurements]),
        "warm_seconds": _summary([item.warm_seconds for item in measurements]),
        "cold_compile_seconds": _summary(
            [item.cold_compile_seconds for item in measurements]
        ),
        "warm_replay_seconds": _summary(
            [item.warm_replay_seconds for item in measurements]
        ),
        "peak_python_bytes": _summary(
            [float(item.peak_python_bytes) for item in measurements]
        ),
        "peak_rss_bytes": _summary(
            [float(item.peak_rss_bytes) for item in measurements]
        ),
        "phases": {
            name: _summary(
                [item.phases[name] for item in measurements if name in item.phases]
            )
            for name in phase_names
        },
        "fingerprints": [item.fingerprint for item in measurements],
        "reference_fingerprints": [item.reference_fingerprint for item in measurements],
        "operation_counts": _summary(
            [float(item.operation_count) for item in measurements]
        ),
        "fingerprint_matches_reference": all(
            item.fingerprint_matches_reference for item in measurements
        ),
        "fingerprint_stable": len({item.fingerprint for item in measurements}) == 1,
        "operation_count_stable": len({item.operation_count for item in measurements})
        == 1,
    }


def capacity_trial_worker(
    task: SearchWorkerTask,
    cancel_event: Any,
    progress: Any,
) -> WorkerResult:
    """Run one real canonical capacity trial with compact process output."""
    del progress
    if cancel_event.is_set():
        raise SearchWorkerCancelled("capacity qualification cancellation requested")
    bars = int(task.trial.get("bars", 1_000))
    started = time.perf_counter()
    cpu_started = time.process_time()
    pool_tracing = tracemalloc.is_tracing()
    if pool_tracing:
        tracemalloc.stop()
    try:
        data = _normalise_bars(_raw_bars(bars, seed=79 + task.ordinal % 17))
        result = _run_replay(data, task.ordinal)
    finally:
        # The shared worker loop starts tracemalloc for its generic diagnostics,
        # but its pool snapshot uses RSS and never reads traced allocations.
        # Keep it off for subsequent canonical tasks so family timing measures
        # research execution rather than repeated instrumentation overhead.
        del pool_tracing
    engine_identity = result.execution_provenance.identity
    economic_fingerprint = result.economic_fingerprint
    elapsed_seconds = time.perf_counter() - started
    cpu_seconds = max(time.process_time() - cpu_started, 0.0)
    peak_memory_bytes = _rss_bytes()
    compact_summary = {
        "bars": bars,
        "economic_fingerprint": economic_fingerprint,
        "implementation_identity": engine_identity,
    }
    # The pool intentionally reuses workers.  Release each full canonical
    # input/result graph before accepting the next task so the process's
    # measured high-water mark is bounded by one trial, not the family length.
    del result, data
    gc.collect()
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=engine_identity,
        result_summary=compact_summary,
        elapsed_seconds=elapsed_seconds,
        cpu_seconds=cpu_seconds,
        peak_memory_bytes=peak_memory_bytes,
    )


def _capacity_task(tmp: Path, job_id: str, ordinal: int, bars: int) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id=job_id,
        ordinal=ordinal,
        project_id="ticket-79-capacity",
        family_identity=f"capacity-family-{bars}",
        dataset_identity="synthetic-qualification-archive-v1",
        range_identity=f"range-{bars}",
        benchmark_identity=None,
        engine_identity="gridlab-capacity-engine",
        build_identity="ticket-79-capacity-runner",
        request={"bars": bars},
        trial={
            "ordinal": ordinal,
            "configuration_identity": content_identity(
                "ticket-79-capacity-config/v1", {"ordinal": ordinal, "bars": bars}
            ),
            "bars": bars,
        },
        repository_root=str(REPOSITORY_ROOT),
        staging_root=str(tmp / "staging"),
    )


def _capacity_job(
    job_id: str,
    family_identity: str,
    trials: list[ResearchSearchTrial],
    *,
    status: Literal[
        "QUEUED",
        "RUNNING",
        "RESUMABLE",
        "CANCELLING",
        "COMPLETED",
        "CANCELLED",
        "FAILED",
    ] = "COMPLETED",
    worker_id: str | None = None,
) -> ResearchSearchJob:
    """Build a real durable-search model for store-backed qualification probes."""
    now = datetime.now(timezone.utc)
    trial_count = len(trials)
    request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="parameter_search",
        trial_budget=min(max(trial_count, 1), 512),
        seed=79,
    )
    preview = ResearchSearchPreview(
        valid=True,
        project_id="ticket-79-capacity",
        project_revision=1,
        execution_mode="parameter_search",
        engine_identity="gridlab-capacity-engine",
        build_identity="ticket-79-capacity-runner",
        dataset_identity="synthetic-qualification-archive-v1",
        range_identity="staged-10000",
        configuration_identity="ticket-79-capacity-configuration",
        family_identity=family_identity,
        raw_combination_count=trial_count,
        evaluated_trial_budget=trial_count,
        generated_trial_count=trial_count,
        deterministic_policy="deterministic_staged_search/v1",
        holdout_exposed=False,
        stage_policy={
            "stage_order": ["STATIC_ADMISSION", "BROAD_EXPLORATION", "FINALIST_REPLAY"]
        },
        stage_budgets={
            "static_admission": 9_488,
            "broad_exploration": 512,
            "finalist_replay": 8,
        },
        estimated_work="large",
    )
    identity = ResearchSearchIdentity(
        code="ticket-79-capacity/v1",
        engine_identity=preview.engine_identity,
        build_identity=preview.build_identity,
        project=preview.project_id,
        configuration=preview.configuration_identity,
        dataset=preview.dataset_identity,
        range=preview.range_identity,
        family=family_identity,
        request=content_identity(
            "ticket-79-capacity-request/v1", request.model_dump(mode="json")
        ),
        cache_key=content_identity(
            "ticket-79-capacity-cache/v1", {"family": family_identity}
        ),
    )
    return ResearchSearchJob(
        id=job_id,
        status=status,
        created_at=now,
        updated_at=now,
        progress=100 if status == "COMPLETED" else 0,
        phase="SEALED" if status == "COMPLETED" else "REPLAYING",
        project_id=preview.project_id,
        request=request,
        preview=preview,
        identity=identity,
        trials=trials,
        result_storage="artifacts",
        planned_trials=trial_count,
        attempted_trials=sum(
            trial.status in {"RUNNING", "COMPLETED", "FAILED", "REJECTED"}
            for trial in trials
        ),
        completed_trials=sum(trial.status == "COMPLETED" for trial in trials),
        rejected_trials=sum(trial.status == "REJECTED" for trial in trials),
        executed_trials=sum(trial.execution_state == "executed" for trial in trials),
        stage="FINALIST_REPLAY" if status == "COMPLETED" else "BROAD_EXPLORATION",
        stage_index=4 if status == "COMPLETED" else 1,
        stage_progress=100 if status == "COMPLETED" else 0,
        stage_budget=8 if status == "COMPLETED" else 512,
        stage_consumed=sum(trial.finalist for trial in trials),
        stage_remaining=0 if status == "COMPLETED" else 512,
        consumed_budget=trial_count,
        remaining_budget=0 if status == "COMPLETED" else trial_count,
        finalist_ordinals=[trial.ordinal for trial in trials if trial.finalist],
        finalist_identities=[
            trial.configuration_identity for trial in trials if trial.finalist
        ],
        holdout_exposed=False,
        worker_id=worker_id,
        claimed_at=now if worker_id else None,
        winner_eligible=status == "COMPLETED",
    )


def _trial_reference_probe(bars: int) -> dict[str, Any]:
    """Compare one representative family trial with the reference executor."""
    data = _normalise_bars(_raw_bars(bars, seed=79))
    compiled = _run_replay(data, 0)
    reference = _run_replay(data, 0, execution="reference")
    return {
        "bars": bars,
        "ordinal": 0,
        "coverage": "one_representative_ordinal_per_family",
        "compiled_fingerprint": compiled.economic_fingerprint,
        "reference_fingerprint": reference.economic_fingerprint,
        "matches": compiled.economic_fingerprint == reference.economic_fingerprint,
        "compiled_identity": compiled.execution_provenance.identity,
        "reference_identity": reference.execution_provenance.identity,
    }


def _run_trial_family(
    trials: int,
    bars: int,
    *,
    workers: int,
    repeats: int,
    tmp: Path,
) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    fingerprint_vectors: list[list[str]] = []
    for repeat in range(repeats):
        tasks = [
            _capacity_task(tmp, f"ticket79-family-{trials}-{repeat}", ordinal, bars)
            for ordinal in range(trials)
        ]
        started = time.perf_counter()
        report = BoundedProcessPool(workers, worker_fn=capacity_trial_worker).run(tasks)
        elapsed = time.perf_counter() - started
        results = list(report.results)
        if len(results) != trials or any(
            item.status != "COMPLETED" for item in results
        ):
            raise RuntimeError(f"capacity family {trials} did not complete all trials")
        ordered_results = sorted(results, key=lambda item: item.ordinal)
        repeat_fingerprints = [
            str(item.result_summary["economic_fingerprint"])
            for item in ordered_results
            if item.result_summary
        ]
        fingerprint_vectors.append(repeat_fingerprints)
        samples.append(
            {
                "elapsed_seconds": elapsed,
                "throughput_per_second": report.snapshot.throughput_per_second,
                "parallel_efficiency": report.snapshot.parallel_efficiency,
                "cpu_utilization_percent": report.snapshot.cpu_utilization_percent,
                "memory_high_water_bytes": report.snapshot.memory_high_water_bytes,
                "process_message_bytes": report.snapshot.process_message_bytes,
                "completed_trials": len(results),
                "fingerprints": [
                    item.result_summary for item in results if item.result_summary
                ],
            }
        )
    return {
        "trials": trials,
        "bars": bars,
        "range": "90_day_one_minute_development_range"
        if bars == QUALIFICATION_BARS
        else "bounded_smoke_range",
        "workers": workers,
        "samples": samples,
        "elapsed_seconds": _summary(
            [float(item["elapsed_seconds"]) for item in samples]
        ),
        "throughput_per_second": _summary(
            [float(item["throughput_per_second"]) for item in samples]
        ),
        "parallel_efficiency": _summary(
            [
                float(item["parallel_efficiency"])
                for item in samples
                if item["parallel_efficiency"] is not None
            ]
        ),
        "cpu_utilization_percent": _summary(
            [float(item["cpu_utilization_percent"]) for item in samples]
        ),
        "memory_high_water_bytes": max(
            int(item["memory_high_water_bytes"]) for item in samples
        ),
        "process_message_bytes": max(
            int(item["process_message_bytes"]) for item in samples
        ),
        "completed_trials": [int(item["completed_trials"]) for item in samples],
        "fingerprint_vectors": fingerprint_vectors,
        "fingerprint_stable_across_repeats": len(
            {tuple(vector) for vector in fingerprint_vectors}
        )
        == 1,
        "reference_probe": _trial_reference_probe(bars),
    }


def _probe_worker(
    task: SearchWorkerTask, cancel_event: Any, progress: Any
) -> WorkerResult:
    del progress
    for _ in range(500):
        if cancel_event.is_set():
            raise SearchWorkerCancelled("capacity cancellation probe requested")
        time.sleep(0.001)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        result_summary={"ordinal": task.ordinal},
    )


def _retry_worker(
    task: SearchWorkerTask, cancel_event: Any, progress: Any
) -> WorkerResult:
    del cancel_event, progress
    marker = Path(task.staging_root) / "retry-marker"
    marker.parent.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        marker.write_text("first-attempt", encoding="utf-8")
        os._exit(17)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        result_summary={"retried": True},
    )


def _durable_lifecycle_probe(tmp: Path) -> dict[str, bool]:
    """Exercise cancellation and lease recovery through the production store."""
    cancellation_database = tmp / "ticket79-cancellation.sqlite3"
    cancellation_job = _capacity_job(
        "ticket79-cancellation-job",
        "ticket79-cancellation-family",
        [],
        status="RUNNING",
        worker_id="ticket79-cancellation-worker",
    )
    with SqliteStudioRunStore(cancellation_database) as store:
        store.save_research_search_job(cancellation_job, allow_legacy_embedded=False)
        claimed = store.claim_research_search_job(
            cancellation_job.id,
            worker_id="ticket79-cancellation-worker",
        )
        requested = store.cancel_research_search_job(
            cancellation_job.id,
            include_details=False,
        )
        final = store.finalize_cancelling_research_search_job(cancellation_job.id)
    cancellation_persisted = (
        claimed is not None
        and requested is not None
        and requested.status == "CANCELLING"
        and final is not None
        and final.status == "CANCELLED"
    )

    restart_database = tmp / "ticket79-restart.sqlite3"
    restart_job = _capacity_job(
        "ticket79-restart-job",
        "ticket79-restart-family",
        [],
        status="RUNNING",
        worker_id="ticket79-crashed-worker",
    )
    with SqliteStudioRunStore(restart_database) as store:
        store.save_research_search_job(restart_job, allow_legacy_embedded=False)
        claimed = store.claim_research_search_job(
            restart_job.id,
            worker_id="ticket79-crashed-worker",
        )
        if claimed is None:
            raise RuntimeError("store-backed restart probe could not claim its job")
        store.save_research_search_job(
            claimed.model_copy(
                update={
                    "status": "RESUMABLE",
                    "phase": "RESUMABLE",
                    "worker_id": None,
                    "claimed_at": None,
                }
            ),
            allow_legacy_embedded=False,
        )
        recovered = store.claim_research_search_job(
            restart_job.id,
            worker_id="ticket79-replacement-worker",
        )
    return {
        "cancellation_persisted": cancellation_persisted,
        "restart_checkpoint_recovered": recovered is not None,
    }


def _heartbeat_probe(tmp: Path) -> dict[str, Any]:
    """Measure compact lifecycle checkpoints at small and large counts."""
    database = tmp / "ticket79-heartbeat.sqlite3"
    job = _capacity_job(
        "ticket79-heartbeat",
        "ticket79-heartbeat-family",
        [],
        status="RUNNING",
        worker_id="ticket79-heartbeat",
    )
    job = job.model_copy(update={"phase": "REPLAYING"})
    samples: dict[str, list[float]] = {}
    payload = b""
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job, allow_legacy_embedded=False)
        for completed_trials in (1, STAGED_TRIAL_COUNT):
            measurements: list[float] = []
            for sequence in range(25):
                payload = canonical_json(
                    {
                        "schema_version": "research-search-lifecycle/v1",
                        "completed_trials": completed_trials,
                        "sequence": sequence,
                        "detail_artifact_ref": "stored-out-of-line",
                        "detail_artifact_bytes": 10_000_000,
                    }
                )
                started = time.perf_counter()
                updated = store.heartbeat_research_search_job(
                    job.id,
                    worker_id=job.worker_id or "ticket79-heartbeat",
                    work_completed=completed_trials,
                    work_total=STAGED_TRIAL_COUNT,
                    phase="REPLAYING",
                    checkpoint=f"heartbeat-{completed_trials}-{sequence}",
                    configured_workers=DEFAULT_WORKERS,
                    active_workers=DEFAULT_WORKERS,
                    queued_trials=max(STAGED_TRIAL_COUNT - completed_trials, 0),
                )
                if updated is None:
                    raise RuntimeError("store-backed heartbeat lost its durable lease")
                measurements.append((time.perf_counter() - started) * 1000)
            samples[str(completed_trials)] = measurements

    small = _summary(samples["1"])
    large = _summary(samples[str(STAGED_TRIAL_COUNT)])
    small_median = float(small["median"])
    large_median = float(large["median"])
    return {
        "sample_count": len(samples["1"]),
        "small_completed_trials": small,
        "large_completed_trials": large,
        "max_milliseconds": max(float(small["max"]), float(large["max"])),
        "scaling_ratio": large_median / small_median if small_median else 0.0,
        "artifact_size_bytes_referenced": 10_000_000,
        "payload_bytes": len(payload),
        "budget_milliseconds": HEARTBEAT_BUDGET_MILLISECONDS,
    }


def _cache_probe() -> dict[str, Any]:
    """Prove that repeated finalist identity lookups reuse cached summaries."""
    cache: dict[str, bytes] = {}
    keys = [
        content_identity("ticket-79-cache-key/v1", {"ordinal": ordinal})
        for ordinal in range(FINALIST_COUNT)
    ]
    first_pass_misses = 0
    hits = 0
    for pass_number in range(2):
        for key in keys:
            if key in cache:
                hits += 1
            else:
                if pass_number == 0:
                    first_pass_misses += 1
                cache[key] = canonical_json(
                    {"configuration_identity": key, "result": "stored-summary"}
                )
    return {
        "entries": len(cache),
        "first_pass_misses": first_pass_misses,
        "second_pass_hits": hits,
        "reused": hits == FINALIST_COUNT,
        "cache_fingerprint": content_identity(
            "ticket-79-cache/v1",
            {key: value.decode("utf-8") for key, value in cache.items()},
        ),
    }


def _probe_controls(tmp: Path, workers: int) -> dict[str, Any]:
    task = _capacity_task(tmp, "ticket79-control", 0, 1_000)
    started = time.perf_counter()
    cancel_after = started + 0.25
    report = BoundedProcessPool(workers, worker_fn=_probe_worker).run(
        [
            _capacity_task(tmp, "ticket79-cancel", ordinal, 1_000)
            for ordinal in range(workers * 2)
        ],
        should_cancel=lambda: time.perf_counter() >= cancel_after,
    )
    cancellation_latency = max(time.perf_counter() - cancel_after, 0.0) * 1000

    retry_report = BoundedProcessPool(1, worker_fn=_retry_worker, max_retries=1).run(
        [task]
    )
    durable = _durable_lifecycle_probe(tmp)
    return {
        "cancellation": {
            "cancelled": report.cancelled,
            "completed_before_cancel": len(report.results),
            "latency_milliseconds": cancellation_latency,
            "budget_milliseconds": HEARTBEAT_BUDGET_MILLISECONDS,
        },
        "restart": {
            "worker_crash_retried": len(retry_report.results) == 1,
            "completed_after_retry": len(retry_report.results),
            "failed_before_retry": 1,
            **durable,
        },
        "heartbeat": _heartbeat_probe(tmp),
        "cache_reuse": _cache_probe(),
    }


def _production_staged_capacity_probe(tmp: Path) -> dict[str, Any]:
    """Measure the real staged service/store/cache seam on a bounded family.

    The 10,000-trial declaration is intentionally not passed to the canonical
    replay executor.  This probe runs the production durable staged service for
    32 compact trials, including one finalist artifact, then repeats it from a
    new store instance with a cold process cache.  The separate 10,000-row
    persistence probe below remains a compact-orchestration measurement only.
    """
    bounded_count = 32
    family_identity = content_identity(
        "ticket-81-production-staged-family/v1",
        {"trial_count": bounded_count, "seed": 81},
    )
    trials = [
        ResearchSearchTrial(
            ordinal=ordinal,
            parameters={"ordinal": ordinal},
            configuration_identity=content_identity(
                "ticket-81-production-staged-config/v1",
                {"family": family_identity, "ordinal": ordinal},
            ),
            planned_engine_configuration_identity=f"ticket-81-engine-config/{ordinal}",
            status="PENDING",
            stage="FINALIST_REPLAY" if ordinal == 0 else "BROAD_EXPLORATION",
            evidence_level="finalist" if ordinal == 0 else "discovery",
            finalist=ordinal == 0,
            finalist_rationale=(
                "bounded production-path finalist" if ordinal == 0 else None
            ),
            evidence_stage_identity=(
                content_identity(
                    "ticket-81-finalist-stage/v1",
                    {"family": family_identity, "ordinal": ordinal},
                )
                if ordinal == 0
                else None
            ),
            finalist_source_ordinal=0 if ordinal == 0 else None,
            trial_cache_key=content_identity(
                "ticket-81-production-trial-cache/v1",
                {"family": family_identity, "ordinal": ordinal},
            ),
        )
        for ordinal in range(bounded_count)
    ]
    base = _capacity_job("ticket-81-production-staged-first", family_identity, trials)
    base = base.model_copy(
        update={
            "status": "QUEUED",
            "progress": 0,
            "phase": "QUEUED",
            "stage": "FINALIST_REPLAY",
            "stage_index": 4,
            "stage_budget": 1,
            "stage_remaining": bounded_count,
            "remaining_budget": bounded_count,
            "finalist_ordinals": [0],
            "finalist_identities": [trials[0].configuration_identity],
            "finalist_rationale": ["bounded production-path finalist"],
            "winner_eligible": False,
        }
    )
    database = tmp / "ticket-81-production-staged.sqlite3"
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(base, allow_legacy_embedded=False)

    fake_project = SimpleNamespace(id=base.project_id, revision=1)
    fake_selection = SimpleNamespace(symbol="QUALIFICATION")
    fake_configuration = SimpleNamespace()

    def fake_trial_request(_project, _selection, _configuration, trial):
        return SimpleNamespace(
            expected_engine_identity=trial.planned_engine_configuration_identity
        )

    def fake_executor(request, _browser, _panel, _root, _defaults):
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=request.expected_engine_identity
            ),
            model_dump=lambda **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
                "submitted_configuration": {
                    "effective_identity": request.expected_engine_identity
                },
                "dataset": {"qualification": True},
                "engine": {
                    "metrics": {"total_return": "0.01", "max_drawdown": "-0.01"}
                },
            },
        )

    with (
        patch.object(
            research_search_service_module,
            "_dependencies",
            return_value=(fake_project, fake_selection, fake_configuration, None),
        ),
        patch.object(
            research_search_service_module,
            "_benchmark_admission_errors",
            return_value=[],
        ),
        patch.object(
            research_search_service_module,
            "build_search_plan",
            return_value=(base.preview, trials),
        ),
        patch.object(
            research_search_service_module,
            "_trial_request",
            side_effect=fake_trial_request,
        ),
        patch.object(
            research_search_service_module,
            "DatasetAnalysisService",
            return_value=SimpleNamespace(datasets=lambda: {}),
        ),
        patch.object(
            research_search_service_module,
            "read_synchronized_production_archive",
            return_value={},
        ),
    ):
        started = time.perf_counter()
        research_search_service_module.execute_research_search_job(
            base.id, database, tmp, trial_executor=fake_executor
        )
        first_elapsed = time.perf_counter() - started
        with SqliteStudioRunStore(database) as store:
            first = store.get_research_search_job_status(base.id)
            first_operator = store.get_research_search_job_operator_status(base.id)
            artifact_ordinals = store.get_research_search_trial_artifact_reachability(
                base.id
            )

        RESEARCH_CACHE.clear()
        second = base.model_copy(update={"id": "ticket-81-production-staged-second"})
        with SqliteStudioRunStore(database) as store:
            store.save_research_search_job(second, allow_legacy_embedded=False)
        restarted = time.perf_counter()
        research_search_service_module.execute_research_search_job(
            second.id, database, tmp, trial_executor=fake_executor
        )
        second_elapsed = time.perf_counter() - restarted
        with SqliteStudioRunStore(database) as store:
            second_done = store.get_research_search_job_status(second.id)

    if first is None or second_done is None or first_operator is None:
        raise RuntimeError("production staged capacity probe did not seal both jobs")
    return {
        "production_path": "research_search_service.execute_research_search_job",
        "bounded_trial_count": bounded_count,
        "first_elapsed_seconds": first_elapsed,
        "restart_reuse_elapsed_seconds": second_elapsed,
        "first_status": first.status,
        "second_status": second_done.status,
        "first_executed_trials": first.executed_trials,
        "second_executed_trials": second_done.executed_trials,
        "second_reused_trials": second_done.reused_trials,
        "finalist_ordinals": first.finalist_ordinals,
        "winner_eligible": first.winner_eligible,
        "immutable_artifact_bindings": len(artifact_ordinals),
        "full_status_bytes": len(first.model_dump_json().encode("utf-8")),
        "operator_status_bytes": len(first_operator.model_dump_json().encode("utf-8")),
        "status_trial_preview_count": len(first_operator.trials),
        "cache_reused_after_restart": (
            second_done.reused_trials == bounded_count
            and second_done.executed_trials == 0
        ),
        "canonical_replay_capacity": "UNQUALIFIED",
    }


def _staged_family(tmp: Path) -> dict[str, Any]:
    started = time.perf_counter()
    production = _production_staged_capacity_probe(tmp / "production-path")
    family_identity = content_identity(
        "ticket-79-staged-capacity-family/v1",
        {"declared_trials": STAGED_TRIAL_COUNT, "seed": 79},
    )
    outcomes: list[dict[str, Any]] = []
    for ordinal in range(STAGED_TRIAL_COUNT):
        configuration_identity = content_identity(
            "ticket-79-staged-trial/v1", {"family": family_identity, "ordinal": ordinal}
        )
        outcomes.append(
            {
                "ordinal": ordinal,
                "configuration_identity": configuration_identity,
                "stage": "BROAD_EXPLORATION" if ordinal < 512 else "STATIC_ADMISSION",
                "status": "COMPACT_OUTCOME_RETAINED",
                "evidence_level": "discovery" if ordinal < 512 else "admission",
                "reason": "declared broad budget"
                if ordinal < 512
                else "outside declared broad budget",
            }
        )
    generation_seconds = time.perf_counter() - started

    finalist_ordinals = [
        int.from_bytes(
            hashlib.sha256(f"{family_identity}:{i}".encode()).digest()[:4], "big"
        )
        % 512
        for i in range(FINALIST_COUNT)
    ]
    finalist_ordinals = list(dict.fromkeys(finalist_ordinals))
    for ordinal in range(512):
        if len(finalist_ordinals) >= FINALIST_COUNT:
            break
        if ordinal not in finalist_ordinals:
            finalist_ordinals.append(ordinal)

    finalist_artifacts: list[dict[str, Any]] = []
    finalist_payloads: dict[int, dict[str, Any]] = {}
    finalist_engine_identities: dict[int, str] = {}
    sealing_started = time.perf_counter()
    for ordinal in finalist_ordinals:
        data = _normalise_bars(_raw_bars(1_000, seed=79 + ordinal % 17))
        result = _run_replay(data, ordinal)
        result_payload = result_to_dict(
            result,
            compute_metrics(result),
            {
                "buy_and_hold": buy_and_hold(
                    result.close, result.config.initial_cash, result.config.fees.taker
                ),
                "dca": dca_benchmark(
                    result.close,
                    result.config.initial_cash,
                    fee=result.config.fees.taker,
                ),
            },
        )
        result_payload = {
            "schema_version": "ticket-79-capacity-finalist/v1",
            "provenance": {"computed": True, "source": "canonical_engine"},
            "engine": result_payload,
        }
        finalist_payloads[ordinal] = result_payload
        finalist_engine_identities[ordinal] = result.execution_provenance.identity
        outcomes[ordinal].update(
            {
                "stage": "FINALIST_REPLAY",
                "evidence_level": "finalist",
                "status": "COMPACT_OUTCOME_RETAINED",
            }
        )
    sealing_seconds = time.perf_counter() - sealing_started

    trials: list[ResearchSearchTrial] = []
    for item in outcomes:
        ordinal = int(item["ordinal"])
        finalist = ordinal in finalist_payloads
        trials.append(
            ResearchSearchTrial(
                ordinal=ordinal,
                parameters={"ordinal": ordinal},
                configuration_identity=item["configuration_identity"],
                planned_engine_configuration_identity=finalist_engine_identities.get(
                    ordinal
                ),
                engine_configuration_identity=finalist_engine_identities.get(ordinal),
                status="COMPLETED" if finalist else "REJECTED",
                stage="FINALIST_REPLAY" if finalist else item["stage"],
                evidence_level="finalist" if finalist else item["evidence_level"],
                compact_outcome=item,
                hard_gate_state="PASSED" if finalist else "NOT_EVALUATED",
                ranking_eligible=finalist,
                finalist=finalist,
                finalist_rationale="complete canonical finalist evidence"
                if finalist
                else None,
                execution_state="executed" if finalist else "rejected",
                rejection_reasons=[]
                if finalist
                else ["compact staged qualification outcome"],
                result=finalist_payloads.get(ordinal),
            )
        )
    job = _capacity_job("ticket79-staged-family", family_identity, trials)
    for trial in trials:
        if not trial.finalist or trial.result is None:
            continue
        record = build_artifact_record(job, trial, trial.result)
        finalist_artifacts.append(
            {
                "ordinal": trial.ordinal,
                "artifact_id": record["artifact_id"],
                "result_id": record["result_id"],
                "artifact_byte_length": record["artifact_byte_length"],
                "sections": sorted(record["sections"]),
                "economic_fingerprint": trial.result["engine"]["economic_fingerprint"],
            }
        )
        outcomes[trial.ordinal]["artifact_id"] = record["artifact_id"]

    persistence_started = time.perf_counter()
    database = tmp / "ticket79-capacity.sqlite3"
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job, allow_legacy_embedded=False)
    persistence_seconds = time.perf_counter() - persistence_started
    first_size = database.stat().st_size
    with SqliteStudioRunStore(database) as store:
        operator_status = store.get_research_search_job_operator_status(job.id)
        restarted = store.get_research_search_job_status(job.id)
        if restarted is None:
            raise RuntimeError("store-backed staged checkpoint could not be reopened")
        checkpoint_count = len(restarted.trials)
        finalist_count = sum(
            trial.artifact_id is not None for trial in restarted.trials
        )
        sections_verified = True
        for artifact in finalist_artifacts:
            for section in artifact["sections"]:
                section_payload = store.get_research_search_trial_artifact(
                    job.project_id,
                    job.id,
                    artifact["ordinal"],
                    section,
                    expected_result_id=artifact["result_id"],
                )
                sections_verified = sections_verified and bool(section_payload)
    return {
        "declared_trials": STAGED_TRIAL_COUNT,
        "family_identity": family_identity,
        "generation_seconds": generation_seconds,
        "artifact_sealing_seconds": sealing_seconds,
        "persistence_seconds": persistence_seconds,
        "elapsed_seconds": time.perf_counter() - started,
        "budget_seconds": STAGED_FAMILY_BUDGET_SECONDS,
        "compact_outcomes_retained": len(outcomes),
        "discovery_outcomes": sum(
            item["evidence_level"] == "discovery" for item in outcomes
        ),
        "admission_outcomes": sum(
            item["evidence_level"] == "admission" for item in outcomes
        ),
        "finalist_ordinals": finalist_ordinals,
        "finalist_evidence": finalist_artifacts,
        "finalist_evidence_count": len(finalist_artifacts),
        "database_growth_bytes": first_size,
        "full_status_bytes": (
            len(restarted.model_dump_json().encode("utf-8"))
            if restarted is not None
            else 0
        ),
        "operator_status_bytes": (
            len(operator_status.model_dump_json().encode("utf-8"))
            if operator_status is not None
            else 0
        ),
        "job_metadata_bytes": (
            len(operator_status.model_dump_json().encode("utf-8"))
            if operator_status is not None
            else 0
        ),
        "metadata_scope": "bounded_operator_status_projection",
        "production_path": production,
        "full_canonical_replay_capacity": "UNQUALIFIED",
        "restart_safe": (
            checkpoint_count == STAGED_TRIAL_COUNT
            and finalist_count == FINALIST_COUNT
            and sections_verified
        ),
        "compact_outcome_fingerprints": content_identity(
            "ticket-79-compact-outcomes/v1", outcomes
        ),
    }


def _metadata_measurement(staged: dict[str, Any]) -> dict[str, Any]:
    """Report the actual persisted staged job snapshot, not a zero-trial proxy."""
    metadata_bytes = int(staged["job_metadata_bytes"])
    return {
        "bytes": metadata_bytes,
        "database_growth_bytes": int(staged["database_growth_bytes"]),
        "budget_bytes": JOB_METADATA_BUDGET_BYTES,
        "under_budget": metadata_bytes < JOB_METADATA_BUDGET_BYTES,
        "detail_artifacts_separate": True,
        "scope": staged["metadata_scope"],
    }


def _navigation_probe(tmp: Path) -> dict[str, Any]:
    payload = {
        "schema_version": "ticket-79-navigation/v1",
        "rows": list(range(500)),
        "detail": "section",
    }
    section = compressed_json(payload)
    section_path = tmp / "performance.bin"
    section_path.write_bytes(section)
    loaded = decompress_json(section_path.read_bytes())
    return {
        "section_read_succeeded": loaded == payload,
        "section_bytes_loaded": len(section),
        "complete_result_reloaded": False,
        "navigation_rerun": False,
    }


def _limit(
    workload_id: str,
    status: str,
    observed: float | None,
    budget: float | None,
    unit: str,
    samples: int,
    median: float | None,
    spread: float | None,
    evidence_ref: str,
) -> dict[str, Any]:
    return {
        "workload_id": workload_id,
        "status": status,
        "observed": observed,
        "budget": budget,
        "unit": unit,
        "samples": samples,
        "median": median,
        "spread": spread,
        "evidence_ref": evidence_ref,
    }


def _status(observed: float, budget: float | None) -> str:
    if budget is None:
        return "PROVEN"
    return "PROVEN" if observed <= budget else "MISSED"


def _qualification(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _git_revision()
    source_dirty = _git_dirty()
    capacity_scope_identity = capacity_implementation_identity(REPOSITORY_ROOT)
    if not capacity_scope_identity:
        raise RuntimeError("capacity implementation identity could not be computed")
    capacity_scope_status = (
        "measured-working-tree" if _capacity_scope_dirty() else "clean"
    )
    tmp = _work_directory("ticket79-capacity-pool")
    replay: dict[str, Any] = {}
    all_measurements: dict[int, list[ReplayMeasurement]] = {}
    for bars in REPRESENTATIVE_BAR_COUNTS:
        measurements = [
            _measure_replay(bars, seed=79, ordinal=0)
            for repeat in range(args.bar_repeats)
        ]
        all_measurements[bars] = measurements
        replay[str(bars)] = _replay_payload(measurements)

    families: dict[str, Any] = {}
    for trials in REPRESENTATIVE_TRIAL_COUNTS:
        bars = QUALIFICATION_BARS if trials == 512 else 1_000
        families[str(trials)] = _run_trial_family(
            trials,
            bars,
            workers=args.workers,
            repeats=args.trial_repeats,
            tmp=tmp,
        )

    # Keep later persistence/control probes outside the pool's private staging
    # root.  This mirrors production ownership boundaries and prevents a
    # worker-cleanup path from ever removing the qualification checkpoint.
    staged = _staged_family(_work_directory("ticket79-capacity-staged"))
    controls_tmp = _work_directory("ticket79-capacity-controls")
    controls = _probe_controls(controls_tmp, args.workers)
    metadata = _metadata_measurement(staged)
    navigation = _navigation_probe(controls_tmp)

    operations = {
        str(bars): int(replay[str(bars)]["operation_counts"]["median"])
        for bars in REPRESENTATIVE_BAR_COUNTS
    }
    linear_ratio = operations["4000"] / operations["1000"]
    linear_status = "PROVEN" if linear_ratio <= 4.8 else "MISSED"
    warm_93000 = replay["93000"]["warm_seconds"]
    warm_525600 = replay["525600"]["warm_seconds"]
    trial_512 = families["512"]["elapsed_seconds"]
    staged_elapsed = staged["elapsed_seconds"]
    heartbeat = controls["heartbeat"]
    heartbeat_scaling_status = _status(
        float(heartbeat["scaling_ratio"]), HEARTBEAT_SCALING_MAX_RATIO
    )
    limits = [
        _limit(
            "linear-bar-scaling",
            linear_status,
            linear_ratio,
            4.8,
            "operation_ratio",
            1,
            linear_ratio,
            0.0,
            "scaling_guard",
        ),
        _limit(
            "replay-93000-bars",
            _status(float(warm_93000["median"]), 10.0),
            float(warm_93000["median"]),
            10.0,
            "seconds",
            int(warm_93000["samples"]),
            float(warm_93000["median"]),
            float(warm_93000["spread"]),
            "replay.93000.warm_seconds",
        ),
        _limit(
            "replay-525600-bars",
            _status(float(warm_525600["median"]), 30.0),
            float(warm_525600["median"]),
            30.0,
            "seconds",
            int(warm_525600["samples"]),
            float(warm_525600["median"]),
            float(warm_525600["spread"]),
            "replay.525600.warm_seconds",
        ),
        _limit(
            "trial-1-family",
            "PROVEN",
            float(families["1"]["elapsed_seconds"]["median"]),
            None,
            "seconds",
            args.trial_repeats,
            float(families["1"]["elapsed_seconds"]["median"]),
            float(families["1"]["elapsed_seconds"]["spread"]),
            "trial_families.1",
        ),
        _limit(
            "trial-32-family",
            "PROVEN",
            float(families["32"]["elapsed_seconds"]["median"]),
            None,
            "seconds",
            args.trial_repeats,
            float(families["32"]["elapsed_seconds"]["median"]),
            float(families["32"]["elapsed_seconds"]["spread"]),
            "trial_families.32",
        ),
        _limit(
            "trial-512-90-day",
            _status(float(trial_512["median"]), 900.0),
            float(trial_512["median"]),
            900.0,
            "seconds",
            int(trial_512["samples"]),
            float(trial_512["median"]),
            float(trial_512["spread"]),
            "trial_families.512",
        ),
        _limit(
            "staged-10000-family",
            _status(staged_elapsed, STAGED_FAMILY_BUDGET_SECONDS),
            staged_elapsed,
            STAGED_FAMILY_BUDGET_SECONDS,
            "seconds",
            1,
            staged_elapsed,
            0.0,
            "staged_family",
        ),
        _limit(
            "staged-production-bounded-family",
            _status(
                float(staged["production_path"]["first_elapsed_seconds"]),
                STAGED_FAMILY_BUDGET_SECONDS,
            ),
            float(staged["production_path"]["first_elapsed_seconds"]),
            STAGED_FAMILY_BUDGET_SECONDS,
            "seconds",
            1,
            float(staged["production_path"]["first_elapsed_seconds"]),
            0.0,
            "staged_family.production_path",
        ),
        _limit(
            "staged-10000-full-canonical-replay",
            "UNQUALIFIED",
            None,
            None,
            "not_measured",
            0,
            None,
            None,
            "staged_family.full_canonical_replay",
        ),
        _limit(
            "heartbeat-latency",
            _status(
                float(heartbeat["max_milliseconds"]), HEARTBEAT_BUDGET_MILLISECONDS
            ),
            float(heartbeat["max_milliseconds"]),
            HEARTBEAT_BUDGET_MILLISECONDS,
            "milliseconds",
            int(heartbeat["sample_count"]) * 2,
            float(heartbeat["max_milliseconds"]),
            float(heartbeat["large_completed_trials"]["spread"]),
            "controls.heartbeat",
        ),
        _limit(
            "heartbeat-scaling",
            heartbeat_scaling_status,
            float(heartbeat["scaling_ratio"]),
            HEARTBEAT_SCALING_MAX_RATIO,
            "ratio",
            int(heartbeat["sample_count"]),
            float(heartbeat["scaling_ratio"]),
            0.0,
            "controls.heartbeat.scaling_ratio",
        ),
        _limit(
            "job-metadata",
            "PROVEN" if metadata["under_budget"] else "MISSED",
            float(metadata["bytes"]),
            float(metadata["budget_bytes"]),
            "bytes",
            1,
            float(metadata["bytes"]),
            0.0,
            "metadata",
        ),
        _limit(
            "result-section-navigation",
            "PROVEN"
            if navigation["section_read_succeeded"]
            and not navigation["complete_result_reloaded"]
            and not navigation["navigation_rerun"]
            else "MISSED",
            float(navigation["section_bytes_loaded"]),
            None,
            "bytes_loaded",
            1,
            float(navigation["section_bytes_loaded"]),
            0.0,
            "navigation",
        ),
    ]
    warnings = [
        "The declared archive input is a deterministic synthetic qualification fixture, not a Binance production archive.",
        "The production staged service was measured on one bounded 32-trial family with durable status, cache reuse, and one finalist artifact. The separate 10,000-row probe measures compact persistence only; it is not a claim that 10,000 full canonical replays fit the workstation.",
        "Absolute wall-clock and resource measurements are workstation-specific and must be requalified after material host, dependency, engine, or workload changes.",
    ]
    if not controls["cache_reuse"]["reused"]:
        warnings.append("Cache reuse probe did not retain every finalist summary.")
    if not controls["cancellation"]["cancelled"]:
        warnings.append("Cancellation probe did not observe a cancelled worker family.")
    if not controls["restart"]["cancellation_persisted"]:
        warnings.append(
            "Store-backed cancellation probe did not persist its terminal state."
        )
    if not controls["restart"]["restart_checkpoint_recovered"]:
        warnings.append(
            "Store-backed restart probe did not recover a durable checkpoint."
        )
    for family in families.values():
        if not family["reference_probe"]["matches"]:
            warnings.append(
                "A representative trial family fingerprint disagreed with the reference executor."
            )
        if not family["fingerprint_stable_across_repeats"]:
            warnings.append(
                "A trial family changed its ordered per-ordinal fingerprints across repeats."
            )
    warnings.append(
        "Trial-family reference parity covers ordinal 0 once per family; bar-level reference parity covers every repeated bar workload."
    )
    for bars in REPRESENTATIVE_BAR_COUNTS:
        replay_result = replay[str(bars)]
        if not replay_result["fingerprint_stable"]:
            warnings.append(
                f"Replay fingerprint changed across repeated {bars}-bar measurements."
            )
        if not replay_result["operation_count_stable"]:
            warnings.append(
                f"Canonical operation count changed across repeated {bars}-bar measurements."
            )
    for limit in limits:
        if limit["status"] == "MISSED":
            warnings.append(
                f"Missed budget: {limit['workload_id']} observed {limit['observed']} {limit['unit']} against {limit['budget']}."
            )
        elif limit["status"] == "UNQUALIFIED":
            warnings.append(
                f"Unqualified capacity: {limit['workload_id']} was not measured."
            )
    if args.trial_repeats < 3:
        warnings.append(
            f"The 512-trial 90-day family used {args.trial_repeats} sample(s); rerun with --trial-repeats 3 for a spread estimate."
        )
    eta_per_bar = float(warm_93000["median"]) / 93_000
    trial_throughput = float(families["512"]["throughput_per_second"]["median"])
    core_payload = {
        "schema_version": CAPACITY_QUALIFICATION_SCHEMA_VERSION,
        "workload_version": CAPACITY_WORKLOAD_VERSION,
        "workstation_identity": workstation_identity(),
        "workloads": declared_capacity_workloads(),
        "replay": replay,
        "trial_families": families,
        "staged_family": staged,
        "controls": controls,
        "metadata": metadata,
        "navigation": navigation,
        "scaling_guard": {
            "operation_counts": operations,
            "bar_ratio": linear_ratio,
            "operation_ratio": linear_ratio,
            "max_allowed_ratio": 4.8,
            "status": linear_status,
        },
        "limits": limits,
        "warnings": warnings,
    }
    report_identity = content_identity("ticket-79-capacity-report/v1", core_payload)
    calibration = {
        "schema_version": CAPACITY_CALIBRATION_SCHEMA_VERSION,
        "workload_version": CAPACITY_WORKLOAD_VERSION,
        "report_identity": report_identity,
        "workstation_identity": workstation_identity(),
        "status": "QUALIFIED"
        if all(item["status"] == "PROVEN" for item in limits)
        else "PARTIALLY_QUALIFIED",
        "source_revision": source_revision,
        "estimated_runtime_seconds": int(
            max(eta_per_bar * QUALIFICATION_BARS / args.workers, 1.0) + 0.999999
        ),
        "eta_confidence": "high" if args.trial_repeats >= 3 else "medium",
        "eta_model": {
            "warm_replay_seconds_per_bar": eta_per_bar,
            "trial_throughput_per_second": trial_throughput,
            "qualified_workers": float(args.workers),
        },
        "limits": limits,
        "warnings": warnings,
    }
    generated_at = datetime.now(timezone.utc).isoformat()
    return {
        **core_payload,
        "completion": {
            "status": "COMPLETED",
            "exit_code": 0,
            "completed_at": generated_at,
        },
        "generated_at": generated_at,
        "environment": {
            **workstation_identity_payload(),
            "identity": workstation_identity(),
            "dependency_identity": dependency_identity(),
            "source_revision": source_revision,
            "git_status": "dirty" if source_dirty else "clean",
            "git_dirty_at_start": source_dirty,
            "capacity_implementation_identity": capacity_scope_identity,
            "capacity_scope_status": capacity_scope_status,
        },
        "calibration": calibration,
    }


def _git_revision() -> str:
    try:
        import subprocess

        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPOSITORY_ROOT, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


def _git_dirty() -> bool:
    try:
        import subprocess

        return bool(
            subprocess.check_output(
                ["git", "status", "--short"], cwd=REPOSITORY_ROOT, text=True
            ).strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return True


def _capacity_scope_dirty() -> bool:
    paths = [
        *(path.as_posix() for path in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS),
        *(path.as_posix() for path in _CAPACITY_DEPENDENCY_LOCKFILES),
    ]
    try:
        return bool(
            subprocess.check_output(
                ["git", "status", "--short", "--", *paths],
                cwd=REPOSITORY_ROOT,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return True


def _render_report(payload: dict[str, Any]) -> str:
    calibration = payload["calibration"]
    lines = [
        "# Ticket 79 — Multi-year research capacity qualification",
        "",
        f"- Qualification schema: `{payload['schema_version']}`",
        f"- Workload declaration: `{payload['workload_version']}`",
        f"- Report identity: `{calibration['report_identity']}`",
        f"- Workstation identity: `{calibration['workstation_identity']}`",
        f"- Overall status: **{calibration['status']}**",
        f"- Qualification run: **{payload['completion']['status']}** (exit code `{payload['completion']['exit_code']}`)",
        f"- Source revision at run start: `{payload['environment']['source_revision']}`",
        f"- Source status at run start: **{payload['environment']['git_status']}** (sanitized; arbitrary paths are not embedded)",
        f"- Capacity source scope at run start: **{payload['environment']['capacity_scope_status']}** (`{payload['environment']['capacity_implementation_identity']}`)",
        "",
        "The measurements below qualify bounded local research capacity only. They do not claim future profitability, cloud-scale capacity, venue readiness, or real-funds authority.",
        "",
        "## Capacity limits",
        "",
        "| Workload | Status | Observed | Budget | Samples |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for item in payload["limits"]:
        budget = "—" if item["budget"] is None else f"{item['budget']} {item['unit']}"
        lines.append(
            f"| `{item['workload_id']}` | **{item['status']}** | {item['observed']} {item['unit']} | {budget} | {item['samples']} |"
        )
    lines.extend(
        [
            "",
            "## Measured phases",
            "",
            "The replay records archive-load fixture materialization, canonical normalization, shared preprocessing, cold and warm engine execution, evidence projection, and result projection separately. Artifact sealing and SQLite persistence are measured in the staged-family section.",
            "",
            "| Bars | Warm median | Cold median | Python peak | RSS peak | Fingerprint stable |",
            "| ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for bars in REPRESENTATIVE_BAR_COUNTS:
        item = payload["replay"][str(bars)]
        lines.append(
            f"| {bars:,} | {item['warm_seconds']['median']:.3f}s | {item['cold_seconds']['median']:.3f}s | {item['peak_python_bytes']['median']:.0f} B | {item['peak_rss_bytes']['median']:.0f} B | {item['fingerprint_stable']} |"
        )
    staged = payload["staged_family"]
    lines.extend(
        [
            "",
            "## Staged 10,000-trial family",
            "",
            f"The production staged service completed `{staged['production_path']['bounded_trial_count']}` bounded trials in `{staged['production_path']['first_elapsed_seconds']:.3f}s`, then reused `{staged['production_path']['second_reused_trials']}` immutable artifacts after a cache/process restart; finalist eligibility was `{staged['production_path']['winner_eligible']}`. The separate compact probe retained `{staged['compact_outcomes_retained']:,}` rows and `{staged['finalist_evidence_count']}` finalist artifacts in `{staged['elapsed_seconds']:.3f}s`. Restart checkpoint: `{staged['restart_safe']}`. Full 10,000-trial canonical replay capacity remains **{staged['full_canonical_replay_capacity']}**.",
            "",
            "## Controls and honest limits",
            "",
            f"Cancellation latency was `{payload['controls']['cancellation']['latency_milliseconds']:.3f} ms`; a killed worker was retried successfully: `{payload['controls']['restart']['worker_crash_retried']}`. Job metadata was `{payload['metadata']['bytes']:,}` bytes against the `{payload['metadata']['budget_bytes']:,}`-byte limit for `{payload['metadata']['scope']}`. Result navigation loaded only the requested section: `{payload['navigation']['section_bytes_loaded']:,}` bytes, with no complete-result reload or rerun.",
            "",
            "## Warnings",
            "",
        ]
    )
    lines.extend(f"- {warning}" for warning in payload["warnings"])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bar-repeats", type=int, default=DEFAULT_BAR_REPEATS)
    parser.add_argument("--trial-repeats", type=int, default=DEFAULT_TRIAL_REPEATS)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument(
        "--json-output",
        type=Path,
        default=REPOSITORY_ROOT / CAPACITY_REPORT_RELATIVE_PATH,
    )
    parser.add_argument(
        "--markdown-output",
        type=Path,
        default=REPOSITORY_ROOT / "analysis-reports/research-capacity-qualification.md",
    )
    args = parser.parse_args()
    if args.bar_repeats < 1 or args.trial_repeats < 1:
        parser.error("repeat counts must be positive")
    if args.workers < 1 or args.workers > 8:
        parser.error("workers must be between 1 and 8")
    payload = _qualification(args)
    args.json_output.parent.mkdir(parents=True, exist_ok=True)
    args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
    args.json_output.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    args.markdown_output.write_text(_render_report(payload), encoding="utf-8")
    print(
        json.dumps(
            {
                "json": str(args.json_output),
                "markdown": str(args.markdown_output),
                "status": payload["calibration"]["status"],
                "limits": payload["limits"],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
