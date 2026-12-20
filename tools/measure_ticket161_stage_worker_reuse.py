"""Bounded comparison of per-stage versus job-scoped Search workers.

This is an opt-in diagnostic harness. It bypasses Search admission and uses a
deterministic synthetic archive; it never creates a durable Search job.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq


ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "gridlab" / "src", ROOT / "gridlab-studio"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend import research_search_parallel as search_parallel  # noqa: E402
from backend.gridlab_runs import resolve_gridlab_dataset_selection  # noqa: E402
from backend.research_artifacts import canonical_json  # noqa: E402
from backend.research_search_parallel import (  # noqa: E402
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerResult,
    read_staged_artifact,
)
from backend.schemas import BootstrapSpec, GridLabRunRequest  # noqa: E402
from backend.schemas import GridLabRunSubmissionSpec, GridSpec  # noqa: E402
from backend.studio_analysis import DatasetAnalysisService  # noqa: E402
from gridlab.data.binance_panel import read_synchronized_production_archive  # noqa: E402
from multiprocessing.connection import PipeConnection  # noqa: E402


SYMBOL = "SOLEUR"
BASE_ASSET = "SOL"
QUOTE_ASSET = "EUR"
START = datetime(2025, 1, 2, tzinfo=timezone.utc)
FIXTURE_ARCHIVE_ID = "ticket161-synthetic-archive/v1"
JOB_ID = "ticket161"
FIXED_SNAPSHOT_TIME = datetime(2026, 12, 6, tzinfo=timezone.utc)
STAGES = ("BROAD_EXPLORATION", "LOCAL_REFINEMENT", "FINALIST_REPLAY")
WORKERS_LIMIT = 2
TASKS_PER_STAGE = 2
REPLICATES = 2


class StageReusableProcessPool(BoundedProcessPool):
    """Instrument the production pool with bounded stage-level measurements."""

    def __init__(
        self,
        workers: int | None = None,
        *,
        reuse_workers: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(workers, reuse_workers=reuse_workers, **kwargs)
        self.process_start_count = 0
        self.process_start_seconds: list[float] = []
        self.worker_ready_seconds: list[float] = []
        self.dispatch_seconds: list[float] = []
        self.cleanup_seconds: list[float] = []
        self.stage_process_pids: list[tuple[int, ...]] = []
        self._started_worker_pids: list[int] = []

    @property
    def worker_pids(self) -> tuple[int, ...]:
        return tuple(
            int(slot.process.pid)
            for slot in self._slots
            if slot.process.pid is not None
        )

    @property
    def live_worker_pids(self) -> tuple[int, ...]:
        return tuple(
            int(slot.process.pid)
            for slot in self._slots
            if slot.process.pid is not None and slot.process.is_alive()
        )

    def _start_slot(self, index: int, attempt: int):
        started = time.perf_counter()
        slot = super()._start_slot(index, attempt)
        self.process_start_count += 1
        self.process_start_seconds.append(time.perf_counter() - started)
        if slot.process.pid is not None:
            self._started_worker_pids.append(int(slot.process.pid))
        return slot

    def _next_message(self, pending):
        message = super()._next_message(pending)
        if message is not None and message[1].get("kind") == "ready":
            self.worker_ready_seconds.append(
                max(time.perf_counter() - message[0].started_at, 0.0)
            )
        return message

    @contextmanager
    def _measure_dispatch(self) -> Iterator[None]:
        coordinator_pid = os.getpid()
        original_send = PipeConnection.send

        def timed_send(connection: Any, message: Any) -> Any:
            is_task_dispatch = (
                os.getpid() == coordinator_pid
                and isinstance(message, tuple)
                and len(message) == 2
                and message[0] == "task"
            )
            started = time.perf_counter() if is_task_dispatch else None
            try:
                return original_send(connection, message)
            finally:
                if started is not None:
                    self.dispatch_seconds.append(time.perf_counter() - started)

        with patch.object(PipeConnection, "send", timed_send):
            yield

    def run_stage(self, tasks: list[SearchWorkerTask], **kwargs: Any):
        started_before = len(self._started_worker_pids)
        with self._measure_dispatch():
            report = super().run(tasks, **kwargs)
        stage_pids = (
            self.worker_pids
            if self.reuse_workers
            else tuple(self._started_worker_pids[started_before:])
        )
        self.stage_process_pids.append(stage_pids)
        return report

    def shutdown(self, *, cancel: bool = False) -> None:
        had_workers = bool(self._slots)
        started = time.perf_counter()
        try:
            super().shutdown(cancel=cancel)
        finally:
            if had_workers:
                self.cleanup_seconds.append(time.perf_counter() - started)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256(canonical_json(value))


def _market_rows(bars: int) -> pa.Table:
    amplitude = 2.4
    timestamps = [START + timedelta(minutes=index) for index in range(bars)]
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    for index in range(bars):
        center = 100.0 + amplitude * math.sin((index + 161) * 2.0 * math.pi / 18.0)
        next_center = 100.0 + amplitude * math.sin((index + 162) * 2.0 * math.pi / 18.0)
        opens.append(center)
        closes.append(next_center)
        highs.append(max(center, next_center) + 0.04)
        lows.append(min(center, next_center) - 0.04)
    return pa.table(
        {
            "open_time": pa.array(timestamps, type=pa.timestamp("us", tz="UTC")),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": [1.0] * bars,
            "close_time": pa.array(
                [
                    stamp + timedelta(minutes=1) - timedelta(milliseconds=1)
                    for stamp in timestamps
                ],
                type=pa.timestamp("us", tz="UTC"),
            ),
            "quote_volume": closes,
            "trade_count": [1] * bars,
            "taker_buy_base_volume": [0.5] * bars,
            "taker_buy_quote_volume": [close * 0.5 for close in closes],
            "source_sha256": ["ticket161-synthetic-seed-161"] * bars,
            "source_row": list(range(bars)),
        }
    )


def _write_fixture_archive(root: Path, *, bars: int) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    end = START + timedelta(minutes=bars)
    table = _market_rows(bars)
    folder = root / "symbols" / SYMBOL
    folder.mkdir(parents=True, exist_ok=True)
    data_path = folder / "full.parquet"
    pq.write_table(table, data_path, compression="zstd", use_dictionary=False)
    data_digest = _sha256(data_path.read_bytes())
    dataset_id = _sha256_json(
        {"fixture": FIXTURE_ARCHIVE_ID, "symbol": SYMBOL, "interval": "1m"}
    )
    partition_id = _sha256_json(
        {
            "dataset_id": dataset_id,
            "symbol": SYMBOL,
            "coverage_start": START.isoformat(),
            "coverage_end": end.isoformat(),
            "normalized_sha256": data_digest,
        }
    )
    manifest: dict[str, Any] = {
        "schema_version": "gridlab.production-archive-partition.v1",
        "archive_id": FIXTURE_ARCHIVE_ID,
        "dataset_id": dataset_id,
        "symbol": SYMBOL,
        "quote_asset": QUOTE_ASSET,
        "base_asset": BASE_ASSET,
        "interval": "1m",
        "month": START.strftime("%Y-%m"),
        "coverage_start": START.isoformat(),
        "coverage_end": end.isoformat(),
        "source_kind": "monthly_archive",
        "row_count": bars,
        "ordering": ["open_time", "source_sha256", "source_row"],
        "normalization_identity": "ticket161-synthetic/v1",
        "normalized_sha256": data_digest,
        "source_urls": ["https://fixture.invalid/ticket161/synthetic.parquet"],
        "source_checksums": [data_digest],
        "timestamp_units": ["microseconds"],
        "source_evidence": [],
        "quality": {
            "rows": bars,
            "duplicates": 0,
            "out_of_order": 0,
            "gaps": 0,
            "invalid_records": 0,
        },
        "schema": [],
        "verification_status": "verified",
        "active": True,
        "correction_findings": [],
        "gap_findings": [],
        "invalid_open_times": [],
        "sequence_sha256": _sha256(canonical_json(table.to_pylist())),
        "partition_id": partition_id,
        "path": str(data_path.relative_to(root)),
    }
    manifest_path = folder / "full.manifest.json"
    manifest["manifest_path"] = str(manifest_path.relative_to(root))
    manifest["manifest_sha256"] = _sha256_json(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    range_item = {
        "start": START.isoformat(),
        "end": end.isoformat(),
        "start_open_price": str(table.column("open")[0].as_py()),
        "end_close_price": str(table.column("close")[-1].as_py()),
    }
    dataset = {
        "symbol": SYMBOL,
        "dataset_id": dataset_id,
        "quote_asset": QUOTE_ASSET,
        "base_asset": BASE_ASSET,
        "display_order": 1,
        "coverage": {
            "first_date": START.date().isoformat(),
            "last_date": (end - timedelta(minutes=1)).date().isoformat(),
            "intervals": ["1m"],
            "known_gap_dates": [],
            "evidence_urls": ["https://fixture.invalid/ticket161"],
        },
        "verified_ranges": [range_item],
        "analysis_ranges": [range_item],
        "total_rows": bars,
        "stored_bytes": data_path.stat().st_size,
        "estimated_download_bytes": 0,
        "estimated_additional_storage_bytes": 0,
        "partition_identities": [partition_id],
        "partitions": [
            {
                **manifest,
                "manifest_identity": manifest["manifest_sha256"],
                "byte_size": data_path.stat().st_size,
            }
        ],
        "pending_partition_months": [],
    }
    index = {
        "archive_id": FIXTURE_ARCHIVE_ID,
        "retrieved_at": end.isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": [dataset],
    }
    (root / "index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return {
        "dataset_id": dataset_id,
        "range_identity_inputs": {"start": START.isoformat(), "end": end.isoformat()},
        "parquet_sha256": data_digest,
        "manifest_sha256": manifest["manifest_sha256"],
        "archive_index_sha256": _sha256((root / "index.json").read_bytes()),
    }


def _build_tasks(
    archive_root: Path, *, bars: int, staging_root: Path
) -> list[SearchWorkerTask]:
    print("fixture setup: start", flush=True)
    _write_fixture_archive(archive_root, bars=bars)
    print("fixture setup: archive written", flush=True)
    browser = DatasetAnalysisService(archive_root).datasets()
    print("fixture setup: dataset listing loaded", flush=True)
    panel = read_synchronized_production_archive(archive_root)
    print("fixture setup: synchronized archive loaded", flush=True)
    end = START + timedelta(minutes=bars)
    selection = resolve_gridlab_dataset_selection(
        browser, panel, SYMBOL, START, end, strict_replay=True
    )
    print("fixture setup: strict selection resolved", flush=True)
    tasks: list[SearchWorkerTask] = []
    for ordinal in range(len(STAGES) * TASKS_PER_STAGE):
        stage = STAGES[ordinal // TASKS_PER_STAGE]
        levels = 8 + ordinal
        spec = GridLabRunSubmissionSpec(
            initial_cash=10_000.0,
            grid=GridSpec(
                levels=levels,
                lower=98.0,
                upper=102.0,
                direction="neutral",
                spacing="arithmetic",
            ),
            bootstrap=BootstrapSpec(base_fraction=0.0),
        )
        request = GridLabRunRequest(
            dataset_identity=selection.dataset_identity,
            range_identity=selection.range_identity,
            start=START,
            end=end,
            strict_replay=True,
            spec=spec,
        )
        configuration_identity = _sha256(
            spec.model_dump_json(exclude_none=True).encode()
        )
        trial = {
            "ordinal": ordinal,
            "parameters": {"grid.levels": levels},
            "configuration_identity": configuration_identity,
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "status": "PENDING",
            "stage": stage,
            "evidence_stage_identity": f"ticket161-stage/{stage}/v1",
            "execution_state": "not_attempted",
        }
        tasks.append(
            SearchWorkerTask(
                job_id=JOB_ID,
                ordinal=ordinal,
                project_id="ticket161-synthetic-project",
                family_identity="ticket161-synthetic-family/v1",
                dataset_identity=selection.dataset_identity,
                range_identity=selection.range_identity,
                benchmark_identity=None,
                engine_identity="ticket161-canonical-gridlab-engine",
                build_identity="ticket161-measurement-build/v1",
                request=request.model_dump(mode="json"),
                trial=trial,
                repository_root=str(archive_root),
                staging_root=str(staging_root),
            )
        )
    return tasks


def _ticket161_worker(
    task: SearchWorkerTask, cancel_event: Any, progress: Any
) -> WorkerResult:
    """Run the real canonical Search worker with a fixed snapshot clock."""
    from backend import gridlab_runs

    original_snapshot_builder = gridlab_runs.create_production_snapshot_manifest
    original_decorate = search_parallel.decorate_staged_evidence

    def fixed_snapshot_builder(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["retrieved_at"] = FIXED_SNAPSHOT_TIME
        return original_snapshot_builder(*args, **kwargs)

    def capture_normalized(trial: Any, gates: dict[str, Any]) -> dict[str, Any]:
        normalized = original_decorate(trial, gates)
        sidecar = (
            Path(task.staging_root)
            / "normalized-results"
            / task.job_id
            / f"{task.ordinal:04d}.json"
        )
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_bytes(canonical_json(normalized))
        return normalized

    with (
        patch.object(
            gridlab_runs,
            "create_production_snapshot_manifest",
            fixed_snapshot_builder,
        ),
        patch.object(search_parallel, "decorate_staged_evidence", capture_normalized),
    ):
        result = search_parallel.run_canonical_search_trial(
            task, cancel_event, progress
        )
    diagnostics = dict(result.diagnostics or {})
    diagnostics["ticket161"] = {
        "worker_pid": os.getpid(),
        "stage": task.trial.get("stage"),
    }
    return replace(result, diagnostics=diagnostics)


def _identity_record(result: WorkerResult, task: SearchWorkerTask) -> dict[str, Any]:
    if result.status != "COMPLETED" or result.artifact_reference is None:
        raise RuntimeError(
            f"trial {task.ordinal} did not complete: {result.status} {result.error}"
        )
    artifact = read_staged_artifact(
        result.artifact_reference,
        expected_job_id=task.job_id,
        expected_ordinal=task.ordinal,
    )
    normalized_path = (
        Path(task.staging_root)
        / "normalized-results"
        / task.job_id
        / f"{task.ordinal:04d}.json"
    )
    normalized = json.loads(normalized_path.read_text(encoding="utf-8"))
    engine = normalized.get("engine") or {}
    execution = engine.get("execution_provenance") or {}
    phases = result.diagnostics or {}
    phase_durations = phases.get("phase_durations") or {}
    return {
        "ordinal": task.ordinal,
        "stage": task.trial["stage"],
        "worker_pid": (phases.get("ticket161") or {}).get("worker_pid"),
        "dataset_identity": task.dataset_identity,
        "range_identity": task.range_identity,
        "configuration_identity": task.trial["configuration_identity"],
        "engine_configuration_identity": result.engine_configuration_identity,
        "execution_identity": result.execution_identity,
        "normalized_evidence_sha256": _sha256(canonical_json(normalized)),
        "result_id": artifact["result_id"],
        "result_digest": artifact["result_digest"],
        "artifact_id": artifact["artifact_id"],
        "artifact_digest": artifact["manifest_digest"],
        "worker_elapsed_seconds": result.elapsed_seconds,
        "worker_cpu_seconds": result.cpu_seconds,
        "cache_diagnostics": result.cache_diagnostics or {},
        "phase_durations": phase_durations,
        "engine_timings": phases.get("engine_timings") or {},
        "execution_provenance": execution,
    }


def _run_strategy(
    *,
    strategy: str,
    replicate: int,
    base_tasks: list[SearchWorkerTask],
    staging_root: Path,
    workers: int,
) -> dict[str, Any]:
    retained = strategy == "job_scoped_reuse"
    worker = None
    strategy_started = time.perf_counter()
    stage_runs: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    pools: list[StageReusableProcessPool] = []
    if retained:
        worker = StageReusableProcessPool(
            workers, worker_fn=_ticket161_worker, reuse_workers=True
        )
        pools.append(worker)
    explicit_cleanup_seconds = 0.0
    try:
        for stage_index, stage in enumerate(STAGES):
            pool = worker
            if pool is None:
                pool = StageReusableProcessPool(
                    workers, worker_fn=_ticket161_worker, reuse_workers=False
                )
                pools.append(pool)
            stage_tasks = [
                replace(
                    task,
                    staging_root=str(
                        staging_root
                        / strategy
                        / str(replicate)
                        / f"stage-{stage_index + 1}"
                    ),
                )
                for task in base_tasks
                if task.trial["stage"] == stage
            ]
            stage_started = time.perf_counter()
            print(
                f"{strategy} replicate {replicate} {stage}: start",
                flush=True,
            )
            report = pool.run_stage(stage_tasks)
            stage_wall = time.perf_counter() - stage_started
            records.extend(
                _identity_record(result, task)
                for result, task in zip(report.results, stage_tasks)
            )
            stage_runs.append(
                {
                    "stage": stage,
                    "trial_count": len(stage_tasks),
                    "pool_wall_seconds": stage_wall,
                    "worker_pids": list(pool.stage_process_pids[-1]),
                    "completed_trials": report.snapshot.completed_trials,
                    "process_message_bytes": report.snapshot.process_message_bytes,
                    "memory_high_water_bytes": report.snapshot.memory_high_water_bytes,
                }
            )
            print(
                f"{strategy} replicate {replicate} {stage}: "
                f"{report.snapshot.completed_trials}/{len(stage_tasks)} completed "
                f"in {stage_wall:.3f}s",
                flush=True,
            )
            if not retained:
                pool = None
    finally:
        if retained and worker is not None:
            cleanup_started = time.perf_counter()
            worker.close()
            explicit_cleanup_seconds = time.perf_counter() - cleanup_started
    wall_seconds = time.perf_counter() - strategy_started
    process_starts = sum(pool.process_start_count for pool in pools)
    process_start_call_seconds = sum(sum(pool.process_start_seconds) for pool in pools)
    worker_ready_seconds = [
        value for pool in pools for value in pool.worker_ready_seconds
    ]
    dispatch_seconds = [value for pool in pools for value in pool.dispatch_seconds]
    cleanup_seconds = [value for pool in pools for value in pool.cleanup_seconds]
    process_pids = sorted(
        {pid for record in records if (pid := record.get("worker_pid")) is not None}
    )
    return {
        "strategy": strategy,
        "replicate": replicate,
        "wall_seconds": wall_seconds,
        "stage_runs": stage_runs,
        "records": records,
        "process_start_count": process_starts,
        "process_pids": process_pids,
        "process_start_call_seconds": process_start_call_seconds,
        "worker_ready_seconds": worker_ready_seconds,
        "dispatch_seconds": dispatch_seconds,
        "cleanup_seconds": cleanup_seconds,
        "explicit_cleanup_seconds": explicit_cleanup_seconds,
    }


def _summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"samples": 0, "median": None, "min": None, "max": None}
    return {
        "samples": len(values),
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
    }


def _parity(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "dataset_identity",
        "range_identity",
        "configuration_identity",
        "engine_configuration_identity",
        "execution_identity",
        "normalized_evidence_sha256",
        "result_id",
        "result_digest",
        "artifact_id",
        "artifact_digest",
    )
    differences = []
    left_by_ordinal = {item["ordinal"]: item for item in left["records"]}
    right_by_ordinal = {item["ordinal"]: item for item in right["records"]}
    for ordinal in sorted(set(left_by_ordinal) | set(right_by_ordinal)):
        left_record = left_by_ordinal.get(ordinal, {})
        right_record = right_by_ordinal.get(ordinal, {})
        changed = {
            field: {
                "per_stage": left_record.get(field),
                "job_scoped_reuse": right_record.get(field),
            }
            for field in fields
            if left_record.get(field) != right_record.get(field)
        }
        if changed:
            differences.append({"ordinal": ordinal, "fields": changed})
    return {
        "identical": not differences,
        "compared_trials": len(set(left_by_ordinal) & set(right_by_ordinal)),
        "compared_fields": list(fields),
        "differences": differences,
    }


def evaluate(*, bars: int, workers: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(
        prefix="t161-", dir=ROOT / ".scratch"
    ) as temporary:
        root = Path(temporary)
        archive_root = root / "archive"
        staging_root = root / "staging"
        print("measurement: building canonical tasks", flush=True)
        base_tasks = _build_tasks(archive_root, bars=bars, staging_root=staging_root)
        print(f"measurement: built {len(base_tasks)} canonical tasks", flush=True)
        execution_order: list[tuple[str, int]] = []
        for replicate in range(1, REPLICATES + 1):
            strategies = (
                ("per_stage", "job_scoped_reuse")
                if replicate % 2 == 1
                else ("job_scoped_reuse", "per_stage")
            )
            execution_order.extend((strategy, replicate) for strategy in strategies)
        runs: list[dict[str, Any]] = []
        results_by_replicate: dict[int, dict[str, Any]] = {
            replicate: {} for replicate in range(1, REPLICATES + 1)
        }
        for strategy, replicate in execution_order:
            result = _run_strategy(
                strategy=strategy,
                replicate=replicate,
                base_tasks=base_tasks,
                staging_root=staging_root,
                workers=workers,
            )
            runs.append(result)
            results_by_replicate[replicate][strategy] = result
        parity = {
            f"replicate_{replicate}": _parity(
                strategies["per_stage"], strategies["job_scoped_reuse"]
            )
            for replicate, strategies in results_by_replicate.items()
        }
        if not all(item["identical"] for item in parity.values()):
            raise RuntimeError(
                "worker lifecycle strategies produced different identities"
            )
        counts = {
            strategy: _summary(
                [
                    float(run["process_start_count"])
                    for run in runs
                    if run["strategy"] == strategy
                ]
            )
            for strategy in ("per_stage", "job_scoped_reuse")
        }
        wall = {
            strategy: _summary(
                [
                    float(run["wall_seconds"])
                    for run in runs
                    if run["strategy"] == strategy
                ]
            )
            for strategy in ("per_stage", "job_scoped_reuse")
        }
        return {
            "schema": "ticket161-stage-worker-reuse/v1",
            "measured_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_revision": subprocess.run(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "processor": platform.processor(),
                "logical_cpu_count": os.cpu_count(),
            },
            "workload": {
                "fixture": FIXTURE_ARCHIVE_ID,
                "bars_per_trial": bars,
                "stages": list(STAGES),
                "tasks_per_stage": TASKS_PER_STAGE,
                "trials_per_replicate": len(base_tasks),
                "workers": workers,
                "replicates": REPLICATES,
                "total_replay_slots": len(base_tasks) * REPLICATES * 2,
                "admission": "direct BoundedProcessPool calls; no Search job or capacity admission",
                "fixed_snapshot_time": FIXED_SNAPSHOT_TIME.isoformat(),
            },
            "execution_order": [
                {"strategy": strategy, "replicate": replicate}
                for strategy, replicate in execution_order
            ],
            "identity_parity": parity,
            "process_start_count_by_strategy": counts,
            "total_wall_seconds_by_strategy": wall,
            "runs": runs,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", type=int, default=64)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT
        / "analysis-reports"
        / "ticket-161-stage-worker-reuse-evaluation.json",
    )
    args = parser.parse_args(argv)
    if not 64 <= args.bars <= 512:
        parser.error("--bars must be between 64 and 512")
    if not 1 <= args.workers <= WORKERS_LIMIT:
        parser.error(f"--workers must be between 1 and {WORKERS_LIMIT}")
    result = evaluate(bars=args.bars, workers=args.workers)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "report": str(args.output),
                "identity_parity": result["identity_parity"],
                "process_start_count_by_strategy": result[
                    "process_start_count_by_strategy"
                ],
                "total_wall_seconds_by_strategy": result[
                    "total_wall_seconds_by_strategy"
                ],
            },
            indent=2,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
