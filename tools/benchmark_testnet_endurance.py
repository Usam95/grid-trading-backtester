"""Real-elapsed offline Testnet runtime endurance and storage probe.

No venue clients are created. The fixture campaign is built with recorded
transport, then exact duplicate private executions are replayed through the
candidate's SQLite settlement path at one-second cadence. Three consecutive
five-minute stages produce a 15-minute one/two/five-grid run.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import sys
import subprocess
import threading
import time
from typing import Any, Iterable

STAGE_ROOT = Path(__file__).resolve().parents[1]
FEATURE_ROOT = Path(os.environ.get("GRIDLAB_FEATURE_ROOT", STAGE_ROOT)).resolve()
STAGE_SOURCE = Path(
    os.environ.get("GRIDLAB_STAGED_SOURCE", STAGE_ROOT / "gridlab" / "src")
).resolve()
ORIGINAL_STAGE_B = Path(
    os.environ.get(
        "GRIDLAB_ORIGINAL_STAGE_B",
        FEATURE_ROOT
        / ".studio"
        / "testnet"
        / "executable"
        / "stage-b-20261212T133637Z",
    )
).resolve()
RUNTIME_SOURCE_FILES = (
    "runtime/testnet_campaign_runner.py",
    "runtime/testnet_campaign_settlement.py",
    "runtime/testnet_campaign_ingress.py",
    "runtime/testnet_application.py",
    "runtime/testnet_active_monitor.py",
)

sys.path.insert(0, str(STAGE_SOURCE))

from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor  # noqa: E402
from gridlab.runtime.testnet_application import _PrivateTestnetFramePump  # noqa: E402
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner  # noqa: E402


def _load_scale_helper():
    tool = FEATURE_ROOT / "tools" / "benchmark_testnet_campaign_scale.py"
    if not tool.is_file():
        raise FileNotFoundError(f"candidate fixture helper missing: {tool}")
    spec = importlib.util.spec_from_file_location("endurance_scale_fixture", tool)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load the integrated campaign fixture helper")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _percentile(samples: list[float], percentile: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1)]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_source_hashes(revision: str) -> dict[str, str]:
    hashes = {}
    for relative in RUNTIME_SOURCE_FILES:
        result = subprocess.run(
            ["git", "show", f"{revision}:gridlab/src/gridlab/{relative}"],
            cwd=FEATURE_ROOT,
            capture_output=True,
            check=True,
        )
        hashes[relative] = hashlib.sha256(result.stdout).hexdigest()
    return hashes


def _tree_bytes(path: Path) -> int:
    return (
        sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
        if path.exists()
        else 0
    )


def _file_class(path: Path) -> str:
    lower = path.as_posix().lower()
    name = path.name.lower()
    if name.endswith(("-wal", "-shm")) or path.suffix.lower() in {
        ".db",
        ".sqlite",
        ".sqlite3",
    }:
        return "sqlite_database_wal"
    if (
        "backup" in lower
        or "backups/" in lower
        or path.suffix.lower() in {".gz", ".zst"}
    ):
        return "backup_archive"
    if name.endswith(".jsonl") or name.endswith(".ndjson"):
        return "append_only_event_journal"
    if "readiness" in name or ".interval-" in name or ".hour-" in name:
        return "readiness_monitor_snapshots"
    if name.startswith("financial-") or "financial-terminal" in name:
        return "financial_checkpoints"
    if "report" in lower or "spool" in lower or "manifest" in name or "payload" in name:
        return "report_spool_and_manifests"
    if name in {
        "status.json",
        "start.json",
        "opening.json",
        "preview.json",
        "authorization.json",
    }:
        return "campaign_control_snapshots"
    return "other"


def inventory_files(root: Path, *, label: str | None = None) -> dict[str, Any]:
    if not root.is_dir():
        return {
            "root": label or root.name,
            "available": False,
            "files": [],
            "classes": {},
        }
    records: list[dict[str, Any]] = []
    totals: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        size = path.stat().st_size
        category = _file_class(path.relative_to(root))
        totals[category] += size
        counts[category] += 1
        records.append(
            {
                "path": path.relative_to(root).as_posix(),
                "class": category,
                "bytes": size,
                "sha256": _digest(path),
            }
        )
    return {
        "root": label or root.name,
        "available": True,
        "total_bytes": sum(totals.values()),
        "file_count": len(records),
        "files": records,
        "classes": {
            key: {"files": counts[key], "bytes": totals[key]} for key in sorted(totals)
        },
    }


def _capture_runtime(
    helper, grid_count: int, directory: Path
) -> tuple[TestnetCampaignRunner, dict[str, Any], dict[str, Any]]:
    runners: list[TestnetCampaignRunner] = []
    frames: list[Any] = []
    original_init = TestnetCampaignRunner.__init__
    original_ingest = TestnetCampaignRunner.ingest_private_frames

    def tracked_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        runners.append(self)

    def tracked_ingest(self, frame_iterable: Iterable[Any]):
        def capture():
            for frame in frame_iterable:
                frames.append(frame)
                yield frame

        yield from original_ingest(self, capture())

    TestnetCampaignRunner.__init__ = tracked_init
    TestnetCampaignRunner.ingest_private_frames = tracked_ingest
    try:
        setup = helper.run_campaign_smoke(
            directory, grid_count=grid_count, events_per_grid=2
        )
    finally:
        TestnetCampaignRunner.__init__ = original_init
        TestnetCampaignRunner.ingest_private_frames = original_ingest
    if not runners:
        raise AssertionError("recorded campaign fixture did not create its runner")
    # The helper also opens a runner over its verified backup for a restore
    # comparison. Keep the primary live campaign database for sustained replay.
    runner = runners[0]
    by_symbol: dict[str, Any] = {}
    for frame in frames:
        by_symbol.setdefault(str(frame.event["s"]), frame)
    if len(by_symbol) != grid_count:
        raise AssertionError(
            f"expected one owned execution frame per grid, found {len(by_symbol)}"
        )
    return runner, by_symbol, setup


def _grid_fingerprints(runner: TestnetCampaignRunner) -> dict[str, str]:
    return {
        grid.grid_id: runner.admission.allocation_projection(
            runner.campaign_id,
            runner.generation_id,
            grid.grid_id,
        ).fingerprint
        for grid in runner.manifest.grids
    }


def _replay_batch(runner: TestnetCampaignRunner, frames: list[Any]) -> dict[str, int]:
    observed = applied = duplicate = rejected = 0
    for _observation, receipt in runner.ingest_private_frames(frames):
        if receipt is None:
            continue
        observed += 1
        if receipt.status == "APPLIED":
            applied += 1
        elif receipt.status == "DUPLICATE":
            duplicate += 1
        else:
            rejected += 1
    return {
        "receipts": observed,
        "applied": applied,
        "duplicates": duplicate,
        "other": rejected,
    }


def _run_stage(
    helper, root: Path, grid_count: int, duration_seconds: int
) -> dict[str, Any]:
    work = root / f"{grid_count}-grids"
    work.mkdir(parents=True, exist_ok=False)
    runner, frames_by_symbol, setup = _capture_runtime(
        helper, grid_count, work / "campaign"
    )
    # The setup campaign has closed its own keeper. Match the active campaign
    # connection lifetime while duplicate receipts are delivered.
    with closing(sqlite3.connect(runner._path)) as keeper:
        mode = keeper.execute("PRAGMA journal_mode").fetchone()[0]
        if mode != os.environ.get("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "delete"):
            raise RuntimeError("endurance journal differs from selected campaign mode")
        keeper.execute("SELECT COUNT(*) FROM sqlite_schema").fetchall()
        stage = _deliver_stage(
            root, grid_count, duration_seconds, runner, frames_by_symbol, setup
        )
        stage["storage"]["active_journal"] = mode
        stage["storage"]["sqlite_version"] = sqlite3.sqlite_version
        return stage


def _deliver_stage(root, grid_count, duration_seconds, runner, frames_by_symbol, setup):
    work = root / f"{grid_count}-grids"
    database = runner._path
    start_fingerprints = _grid_fingerprints(runner)
    monitor_path = work / "monitor.json"
    monitor = TestnetActiveRunMonitor(monitor_path, duration_seconds)
    processing_ms: list[float] = []
    projection_ms: list[float] = []
    callback_lateness_ms: list[float] = []
    tick_count = missed_ticks = applied = duplicate_count = 0
    stage_start = time.monotonic()
    deadline = stage_start + duration_seconds
    next_tick = stage_start
    tick_samples: list[dict[str, Any]] = []
    start_db = database.stat().st_size
    wal_path = Path(str(database) + "-wal")
    max_wal = wal_path.stat().st_size if wal_path.exists() else 0

    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if now < next_tick:
            time.sleep(min(0.05, next_tick - now))
            continue
        # Preserve one input batch per nominal second. A slow iteration counts
        # missed ticks rather than creating a synthetic catch-up burst.
        missed = max(0, int((now - next_tick) // 1.0))
        if missed:
            missed_ticks += missed
            next_tick += missed
        tick_start = time.perf_counter()
        lateness = max(0.0, now - next_tick) * 1000
        callback_lateness_ms.append(lateness)
        batch = [frames_by_symbol[grid.symbol] for grid in runner.manifest.grids]
        receipt_counts = _replay_batch(runner, batch)
        elapsed_ms = (time.perf_counter() - tick_start) * 1000
        processing_ms.append(elapsed_ms)
        applied += receipt_counts["applied"]
        duplicate_count += receipt_counts["duplicates"]
        tick_count += 1
        monitor.observe(
            (),
            {
                "sqlite_path": str(database),
                "runtime_processing_ms": elapsed_ms,
                "grid_count": grid_count,
                "replay_tick": tick_count,
                "decision_evidence": "synthetic_duplicate_delivery_not_decision_eligible",
            },
            unknown_reasons=("synthetic_replay_not_decision_eligible",),
            valid_for_seconds=1.25,
        )
        if tick_count % 30 == 0:
            projected = time.perf_counter()
            for grid in runner.manifest.grids:
                runner.admission.allocation_projection(
                    runner.campaign_id, runner.generation_id, grid.grid_id
                )
            projection_ms.append((time.perf_counter() - projected) * 1000)
            db_size = database.stat().st_size
            wal_size = wal_path.stat().st_size if wal_path.exists() else 0
            max_wal = max(max_wal, wal_size)
            tick_samples.append(
                {
                    "elapsed_seconds": round(time.monotonic() - stage_start, 3),
                    "database_bytes": db_size,
                    "wal_bytes": wal_size,
                }
            )
        next_tick += 1.0

    actual_duration = time.monotonic() - stage_start
    terminal_paths = monitor.observe(
        (),
        {
            "sqlite_path": str(database),
            "grid_count": grid_count,
            "replay_tick": tick_count,
        },
        final=True,
        unknown_reasons=("synthetic_replay_not_decision_eligible",),
        valid_for_seconds=0,
    )
    terminal = (
        json.loads(terminal_paths[-1].read_text(encoding="utf-8"))
        if terminal_paths
        else {}
    )
    final_fingerprints = _grid_fingerprints(runner)
    if final_fingerprints != start_fingerprints:
        raise AssertionError(
            "duplicate delivery altered a canonical allocation projection"
        )

    return {
        "grid_count": grid_count,
        "symbols": [grid.symbol for grid in runner.manifest.grids],
        "configured_duration_seconds": duration_seconds,
        "actual_duration_seconds": round(actual_duration, 3),
        "input_rate_target_per_grid_per_second": 1,
        "ticks_completed": tick_count,
        "missed_ticks": missed_ticks,
        "duplicate_frames_delivered": duplicate_count,
        "unexpected_applied_frames": applied,
        "fixture_setup_correctness": {
            key: setup["correctness"][key]
            for key in (
                "checkpoint_ready",
                "resolved_lost_ack",
                "applied_private_executions",
                "exporter_outage_preserved_last_good",
                "incremental_and_empty_import_match",
                "sqlite_backup_projections_match",
            )
        },
        "correctness": {
            "projection_fingerprints_unchanged": final_fingerprints
            == start_fingerprints,
            "monitor_samples": terminal.get("samples"),
            "monitor_unknown_seconds": terminal.get("readiness", {}).get(
                "unknown_seconds"
            ),
            "monitor_ready_percent": terminal.get("readiness", {}).get("ready_percent"),
            "monitor_write_failures": terminal.get("write_failures"),
        },
        "latency_ms": {
            "settlement_batch_p50": _percentile(processing_ms, 0.50),
            "settlement_batch_p95": _percentile(processing_ms, 0.95),
            "settlement_batch_max": max(processing_ms, default=0.0),
            "owner_callback_lateness_p95": _percentile(callback_lateness_ms, 0.95),
            "all_grid_projection_p95": _percentile(projection_ms, 0.95),
            "all_grid_projection_max": max(projection_ms, default=0.0),
        },
        "storage": {
            "database_start_bytes": start_db,
            "database_end_bytes": database.stat().st_size,
            "database_growth_bytes": database.stat().st_size - start_db,
            "database_wal_end_bytes": wal_path.stat().st_size
            if wal_path.exists()
            else 0,
            "database_wal_peak_sampled_bytes": max_wal,
            "campaign_tree_end_bytes": _tree_bytes(work / "campaign"),
            "monitor_tree_bytes": _tree_bytes(work),
            "thirty_second_size_samples": tick_samples,
        },
        "monitor_snapshot_files": [
            str(path.relative_to(root)) for path in terminal_paths
        ],
        "measurements": {
            "processing_batch_samples": len(processing_ms),
            "projection_samples": len(projection_ms),
        },
    }


def _bounded_overload_probe(
    helper, path: Path, grid_count: int = 5, frame_count: int = 1000
) -> dict[str, Any]:
    runner, by_symbol, setup = _capture_runtime(
        helper, grid_count, path / "overload-fixture"
    )
    before = _grid_fingerprints(runner)
    source_frames = [by_symbol[grid.symbol] for grid in runner.manifest.grids]
    offered = frame_count
    submit_times: list[float] = []
    producer_put_wait_ms: list[float] = []

    class Supervisor:
        def __init__(self) -> None:
            self.completed = threading.Event()

        def frames(self):
            for index in range(offered):
                submitted_at = time.perf_counter()
                submit_times.append(submitted_at)
                yield source_frames[index % len(source_frames)]
                producer_put_wait_ms.append((time.perf_counter() - submitted_at) * 1000)
            self.completed.wait()

    from types import SimpleNamespace

    supervisor = Supervisor()
    pump = _PrivateTestnetFramePump(
        SimpleNamespace(private_supervisor=supervisor, private_stream_client=None)
    )
    queue_max = 0
    stop_queue_sampler = threading.Event()
    queue_ages: list[float] = []
    consumed = 0
    applied = duplicate_count = other = 0
    burst_start = time.perf_counter()

    def sample_queue_depth() -> None:
        nonlocal queue_max
        while not stop_queue_sampler.wait(0.0005):
            queue_max = max(queue_max, pump._queue.qsize())

    queue_sampler = threading.Thread(
        target=sample_queue_depth, name="stage-b-overload-queue-sampler", daemon=True
    )
    queue_sampler.start()

    def pumped_frames():
        nonlocal queue_max, consumed
        while consumed < offered:
            item = pump.poll(timeout_seconds=5.0)
            if item is None:
                raise TimeoutError(
                    f"private pump stalled after {consumed}/{offered} frames"
                )
            if isinstance(item, BaseException):
                raise RuntimeError(
                    f"private pump failed during finite overload drain: {type(item).__name__}"
                ) from item
            queue_max = max(queue_max, pump._queue.qsize())
            index = consumed
            consumed += 1
            if index < len(submit_times):
                queue_ages.append(
                    max(0.0, time.perf_counter() - submit_times[index]) * 1000
                )
            time.sleep(0.001)
            yield item

    try:
        counts = _replay_batch(runner, pumped_frames())
        applied, duplicate_count, other = (
            counts["applied"],
            counts["duplicates"],
            counts["other"],
        )
    finally:
        stop_queue_sampler.set()
        queue_sampler.join(timeout=1)
        supervisor.completed.set()
        pump.close()
    duration = time.perf_counter() - burst_start
    after = _grid_fingerprints(runner)
    if consumed != offered or duplicate_count != offered or applied or other:
        raise AssertionError(
            f"bounded overload did not drain exactly: {consumed=} {counts=}"
        )
    if before != after:
        raise AssertionError("bounded overload changed native asset projections")
    return {
        "actual_private_pump_capacity": pump._queue.maxsize,
        "queue_boundary": "capacity-one Testnet application private pump; separate from the campaign ingress queue",
        "offered_frames": offered,
        "consumed_frames": consumed,
        "producer_queue_put_wait_ms": {
            "p50": _percentile(producer_put_wait_ms, 0.50),
            "p95": _percentile(producer_put_wait_ms, 0.95),
            "max": max(producer_put_wait_ms, default=0.0),
            "total": round(sum(producer_put_wait_ms), 3),
        },
        "burst_drain_elapsed_ms": round(duration * 1000, 3),
        "queue_depth_max": queue_max,
        "queue_age_p95_ms": _percentile(queue_ages, 0.95),
        "queue_age_max_ms": max(queue_ages, default=0.0),
        "settlement_receipts": counts,
        "projection_fingerprints_unchanged": before == after,
        "fixture_setup_passed": setup["correctness"]["checkpoint_ready"],
        "interpretation": "capacity-one application private-pump handoff recovered losslessly under a deliberately slowed owner; not the campaign queue and not a sustainable throughput ceiling",
    }


def _duration(stage: dict[str, object]) -> float:
    elapsed = stage["actual_duration_seconds"]
    if not isinstance(elapsed, (int, float)):
        raise TypeError("stage duration must be numeric")
    return elapsed


def _growth_estimates(
    original_inventory: dict[str, Any], stages: list[dict[str, Any]]
) -> dict[str, Any]:
    observed = original_inventory.get("classes", {})
    six_hour_seconds = 6 * 3600
    ninety_day_seconds = 90 * 24 * 3600
    class_rows = {}
    for category, values in observed.items():
        six_hour_bytes = values["bytes"]
        class_rows[category] = {
            "observed_stage_b_bytes": six_hour_bytes,
            "six_hour_retained_bytes": six_hour_bytes,
            "ninety_day_linear_retention_bytes": six_hour_bytes
            * (ninety_day_seconds // six_hour_seconds),
            "projection_assumption": "retains same file bytes per six-hour campaign; no rotation, compaction, or cleanup credit",
        }
    replay_rates = []
    for stage in stages:
        rate = (
            stage["duplicate_frames_delivered"] / stage["actual_duration_seconds"]
            if stage["actual_duration_seconds"]
            else 0
        )
        replay_rates.append(
            {
                "grid_count": stage["grid_count"],
                "duplicate_frames_per_second": rate,
                "measured_database_growth_bytes": stage["storage"][
                    "database_growth_bytes"
                ],
                "database_growth_bytes_per_duplicate_frame": (
                    stage["storage"]["database_growth_bytes"]
                    / stage["duplicate_frames_delivered"]
                    if stage["duplicate_frames_delivered"]
                    else None
                ),
                "six_hour_duplicate_frames_at_rate": int(rate * six_hour_seconds),
                "ninety_day_duplicate_frames_at_rate": int(rate * ninety_day_seconds),
                "interpretation": "duplicate-delivery idempotency profile only; not unique trade history growth",
            }
        )
    return {
        "source_campaign_elapsed_seconds": six_hour_seconds,
        "projection_horizons_seconds": {
            "six_hours": six_hour_seconds,
            "ninety_days": ninety_day_seconds,
        },
        "stage_b_file_class_projection": class_rows,
        "measured_candidate_duplicate_history": replay_rates,
        "database_projection_caveat": "A 15-minute duplicate replay cannot establish unique execution, candle, or event journal growth. Treat database long-horizon growth as unqualified.",
    }


def profile_archived_histories(original_root: Path, work_root: Path) -> dict[str, Any]:
    """Measure read/lock paths on verified copies of increasing real histories."""
    backups = original_root / "backups"
    manifests = []
    for path in backups.glob("*.json"):
        value = json.loads(path.read_text(encoding="utf-8"))
        archive = backups / str(value.get("artifact_name", ""))
        if archive.is_file():
            manifests.append((value, archive, path))
    manifests.sort(key=lambda item: item[0]["captured_at"])
    if len(manifests) < 3:
        raise ValueError(
            "fewer than three archived Stage B history checkpoints are available"
        )
    selected = [manifests[0], manifests[len(manifests) // 2], manifests[-1]]
    work_root.mkdir(parents=True, exist_ok=False)
    profiles = []
    for index, (manifest, archive, manifest_path) in enumerate(selected):
        raw = gzip.decompress(archive.read_bytes())
        if (
            len(raw) != manifest["raw_byte_length"]
            or hashlib.sha256(raw).hexdigest() != manifest["raw_checksum_sha256"]
        ):
            raise AssertionError(
                f"archived history checksum failed: {manifest_path.name}"
            )
        database = work_root / f"history-{index + 1}.sqlite3"
        database.write_bytes(raw)
        start = time.perf_counter()
        runner = TestnetCampaignRunner(
            database,
            campaign_id=manifest["campaign_id"],
            generation_id=manifest["generation_id"],
        )
        open_ms = (time.perf_counter() - start) * 1000
        query_ms: list[float] = []
        invariant_ok = True
        for _ in range(25):
            for grid in runner.manifest.grids:
                query_start = time.perf_counter()
                projection = runner.admission.allocation_projection(
                    runner.campaign_id,
                    runner.generation_id,
                    grid.grid_id,
                )
                query_ms.append((time.perf_counter() - query_start) * 1000)
                invariant_ok &= projection.last_invariants.passed
        reconcile_ms = []
        for _ in range(25):
            query_start = time.perf_counter()
            runner.settlement.requires_reconciliation()
            reconcile_ms.append((time.perf_counter() - query_start) * 1000)
        lock_wait_ms: list[float] = []
        no_op_commit_ms: list[float] = []
        for _ in range(10):
            waiting = threading.Event()

            def contend() -> tuple[float, float]:
                with closing(
                    sqlite3.connect(database, timeout=2, isolation_level=None)
                ) as contender:
                    start = time.perf_counter()
                    waiting.set()
                    contender.execute("BEGIN IMMEDIATE")
                    acquired_at = time.perf_counter()
                    contender.commit()
                    return (acquired_at - start) * 1000, (
                        time.perf_counter() - acquired_at
                    ) * 1000

            with (
                ThreadPoolExecutor(max_workers=1) as pool,
                closing(sqlite3.connect(database)) as holder,
            ):
                holder.execute("BEGIN IMMEDIATE")
                task = pool.submit(contend)
                try:
                    if not waiting.wait(2):
                        raise TimeoutError("writer did not start")
                    time.sleep(0.005)
                finally:
                    holder.commit()
                waited, committed = task.result(timeout=3)
                lock_wait_ms.append(waited)
                no_op_commit_ms.append(committed)
        with closing(
            sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as connection:
            row_counts = {
                table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[
                    0
                ]
                for table in (
                    "testnet_campaign_executions",
                    "testnet_admission_posting_batches",
                    "testnet_campaign_dispatch_facts",
                    "testnet_campaign_reconciliation_holds",
                )
            }
            page_count = connection.execute("PRAGMA page_count").fetchone()[0]
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        profiles.append(
            {
                "captured_at_utc": manifest["captured_at"],
                "backup_manifest": manifest_path.name,
                "raw_sha256_verified": manifest["raw_checksum_sha256"],
                "database_bytes": database.stat().st_size,
                "database_pages": page_count,
                "database_page_size_bytes": page_size,
                "journal_mode": journal_mode,
                "runner_open_ms": open_ms,
                "grid_count": len(runner.manifest.grids),
                "projection_query_ms": {
                    "samples": len(query_ms),
                    "p50": _percentile(query_ms, 0.50),
                    "p95": _percentile(query_ms, 0.95),
                    "max": max(query_ms, default=0.0),
                },
                "requires_reconciliation_query_ms": {
                    "samples": len(reconcile_ms),
                    "p50": _percentile(reconcile_ms, 0.50),
                    "p95": _percentile(reconcile_ms, 0.95),
                },
                "sqlite_lock_wait_ms_under_5ms_writer_hold": {
                    "samples": len(lock_wait_ms),
                    "p50": _percentile(lock_wait_ms, 0.50),
                    "p95": _percentile(lock_wait_ms, 0.95),
                    "max": max(lock_wait_ms, default=0.0),
                },
                "no_op_commit_ms": {
                    "samples": len(no_op_commit_ms),
                    "p50": _percentile(no_op_commit_ms, 0.50),
                    "p95": _percentile(no_op_commit_ms, 0.95),
                },
                "table_rows": row_counts,
                "projection_invariants_passed": invariant_ok,
                "profile_notes": "verified original backup bytes restored to a disposable copy; queries/writer contention run only on copy",
            }
        )
    return {
        "source_root": "original_stage_b_archive",
        "source_backup_count": len(manifests),
        "source_files_read_only": True,
        "history_checkpoints": profiles,
        "interpretation": "real persisted Stage B histories at early, midpoint and terminal backup boundaries; not synthetic row injection",
    }


def measure(
    *, stage_seconds: int, work_root: Path, original_root: Path
) -> dict[str, Any]:
    if stage_seconds < 60:
        raise ValueError("real-elapsed stage duration must be at least 60 seconds")
    if work_root.exists():
        raise FileExistsError(
            f"refusing to reuse endurance work directory: {work_root}"
        )
    work_root.mkdir(parents=True)
    starting_revision = _candidate_revision()
    initial_hashes = {
        name: _digest(STAGE_SOURCE / "gridlab" / name) for name in RUNTIME_SOURCE_FILES
    }
    helper = _load_scale_helper()
    original_before = inventory_files(original_root, label="original_stage_b_archive")
    stages: list[dict[str, object]] = []
    started_at = datetime.now(timezone.utc).isoformat()
    overall_start = time.monotonic()
    progress_path = work_root / "endurance-progress.json"

    def save_progress(state: str) -> None:
        value = {
            "schema_version": "testnet-offline-endurance-progress/v1",
            "state": state,
            "candidate_revision": starting_revision,
            "completed_stages": stages,
            "expected_grid_counts": [1, 2, 5],
            "stage_seconds_each": stage_seconds,
            "original_archive_file_count": original_before["file_count"],
            "original_archive_total_bytes": original_before["total_bytes"],
        }
        temporary = progress_path.with_name(".endurance-progress.next")
        temporary.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(progress_path)

    save_progress("running")
    for count in (1, 2, 5):
        stage = _run_stage(helper, work_root, count, stage_seconds)
        stages.append(stage)
        save_progress(f"completed_{count}_grid_stage")
    overload = _bounded_overload_probe(
        helper, work_root, grid_count=5, frame_count=1000
    )
    original_after = inventory_files(original_root, label="original_stage_b_archive")
    if original_before != original_after:
        raise AssertionError(
            "read-only Stage B archive inventory changed during the benchmark"
        )
    elapsed = time.monotonic() - overall_start
    return {
        "schema_version": "testnet-offline-endurance/v1",
        "candidate_revision": starting_revision,
        "source_sha256_at_start": initial_hashes,
        "candidate_source_sha256": {
            relative: _digest(STAGE_SOURCE / "gridlab" / relative)
            for relative in (
                "runtime/testnet_campaign_runner.py",
                "runtime/testnet_campaign_settlement.py",
                "runtime/testnet_campaign_ingress.py",
                "runtime/testnet_application.py",
                "runtime/testnet_active_monitor.py",
            )
        },
        "environment": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_processors": os.cpu_count(),
            "python": sys.version,
            "started_at_utc": started_at,
            "observed_elapsed_seconds": round(elapsed, 3),
        },
        "scope": {
            "mode": "offline recorded transport, no venue I/O, no order egress",
            "stage_seconds_each": stage_seconds,
            "real_elapsed_sustained_seconds": sum(_duration(row) for row in stages),
            "scale_sequence": [1, 2, 5],
            "delivery_shape": "one exact duplicate private execution per grid each nominal second",
            "monitor_classifications": "unknown; synthetic duplicates are not decision-ready market/account evidence",
        },
        "stages": stages,
        "overload_probe": overload,
        "original_stage_b_inventory_read_only": original_before,
        "storage_growth_estimates": _growth_estimates(original_before, stages),
        "limitations": [
            f"The one-, two- and five-grid stages ran sequentially for {stage_seconds} seconds each.",
            "The repeated private frames have one execution identity per grid; they measure duplicate/idempotency and history-query behavior, not unique-trade economic throughput.",
            "Monitoring receives an explicit unknown reason and cannot pass the unchanged 99% readiness target from synthetic inputs.",
            "The bounded private pump overload probe uses its actual capacity-one boundary with an intentionally slowed consumer; it does not locate a sustained service ceiling.",
            "Long-horizon storage projections retain observed six-hour file-class volume linearly and assume no rotation, compaction or cleanup. Database growth from duplicate receipts is not a proxy for unique activity.",
        ],
    }


def _candidate_revision() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=FEATURE_ROOT,
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-seconds", type=int, default=300)
    parser.add_argument("--work-root", type=Path, default=STAGE_ROOT / "endurance-work")
    parser.add_argument("--original-stage-b", type=Path, default=ORIGINAL_STAGE_B)
    parser.add_argument("--output", type=Path, default=STAGE_ROOT / "endurance.json")
    parser.add_argument(
        "--augment-history",
        action="store_true",
        help="add archived-history/query profiling to a completed endurance.json",
    )
    parser.add_argument(
        "--loaded-revision", help="revision pinned by the first progress record"
    )
    parser.add_argument(
        "--overload-only",
        action="store_true",
        help="run only the bounded private-pump overload probe",
    )
    parser.add_argument("--overload-frames", type=int, default=1000)
    args = parser.parse_args()
    if args.augment_history:
        if not args.output.is_file():
            raise FileNotFoundError(
                f"completed endurance report missing: {args.output}"
            )
        report = json.loads(args.output.read_text(encoding="utf-8"))
        progress = args.work_root / "endurance-progress.json"
        if not progress.is_file():
            raise FileNotFoundError("augmentation requires the measured work root")
        phases = json.loads(progress.read_text(encoding="utf-8"))["completed_stages"]
        if not phases or phases != report["stages"]:
            raise ValueError("work root does not match the measured stages")
        revision = args.loaded_revision or report["candidate_revision"]
        if len(revision) != 40 or any(
            char not in "0123456789abcdef" for char in revision
        ):
            raise ValueError("the reference commit must be a full Git SHA")
        report["reference_revision"] = revision
        report["reference_git_blob_sha256"] = _git_source_hashes(revision)
        report["source_hash_timing"] = (
            "Reference hashes identify Git blobs, not proof of imported code. "
            "candidate_source_sha256 is measured on disk at completion. "
            "source_sha256_at_start, when present, records files before the timed workload."
        )
        candidate_inventory = inventory_files(
            args.work_root,
            label="candidate_endurance_output",
        )
        inventory_before = inventory_files(
            args.original_stage_b, label="original_stage_b_archive"
        )
        report["history_profile"] = profile_archived_histories(
            args.original_stage_b,
            args.work_root / "archive-history-profile",
        )
        inventory_after = inventory_files(
            args.original_stage_b, label="original_stage_b_archive"
        )
        if inventory_before != inventory_after:
            raise AssertionError(
                "read-only Stage B archive changed during history profiling"
            )
        report["original_stage_b_inventory_read_only"] = inventory_after
        report["candidate_output_inventory"] = candidate_inventory
        report["storage_growth_estimates"]["measured_candidate_output_file_classes"] = (
            report["candidate_output_inventory"]["classes"]
        )
        temporary = args.output.with_name(f".{args.output.name}.augment.tmp")
        temporary.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(args.output)
        print(
            json.dumps(
                {
                    "history_checkpoints": len(
                        report["history_profile"]["history_checkpoints"]
                    ),
                    "candidate_output_bytes": report["candidate_output_inventory"][
                        "total_bytes"
                    ],
                    "output": str(args.output),
                },
                indent=2,
            )
        )
        return 0
    if args.overload_only:
        if args.work_root.exists():
            raise FileExistsError(
                f"refusing to reuse overload work directory: {args.work_root}"
            )
        args.work_root.mkdir(parents=True)
        overload = _bounded_overload_probe(
            _load_scale_helper(),
            args.work_root / "probe",
            frame_count=args.overload_frames,
        )
        if args.output.exists():
            raise FileExistsError(
                f"refusing to overwrite overload evidence: {args.output}"
            )
        args.output.write_text(
            json.dumps(overload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps(overload, indent=2))
        return 0
    if args.output.exists():
        raise FileExistsError(
            f"refusing to overwrite endurance evidence: {args.output}"
        )
    report = measure(
        stage_seconds=args.stage_seconds,
        work_root=args.work_root,
        original_root=args.original_stage_b,
    )
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "elapsed_seconds": report["environment"]["observed_elapsed_seconds"],
                "stages": [
                    {
                        "grids": row["grid_count"],
                        "seconds": row["actual_duration_seconds"],
                        "ticks": row["ticks_completed"],
                        "missed": row["missed_ticks"],
                    }
                    for row in report["stages"]
                ],
                "overload": report["overload_probe"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
