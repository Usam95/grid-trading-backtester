"""Run Ticket 163's report-only, hard-capped worker capacity probe.

The probe executes the canonical Search worker directly against a generated
synthetic archive. It never submits a Search job, creates a durable store, or
changes capacity admission or worker defaults. The fixed plan contains eight
configurations at one worker and the same eight at two workers: 16 new worker
executions. A previous 16-task run consumed the other half of the user's
32-attempt cap before failing its source-identity check, so the total across
both runs cannot exceed 32. Retries are disabled.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "gridlab" / "src", ROOT / "gridlab-studio"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend import gridlab_runs, research_search, research_search_parallel  # noqa: E402
from backend.gridlab_runs import (  # noqa: E402
    build_gridlab_studio_configuration,
    resolve_gridlab_dataset_selection,
)
from backend.research_capacity import (  # noqa: E402
    _CAPACITY_DEPENDENCY_LOCKFILES,
    _CAPACITY_IMPLEMENTATION_SOURCE_PATHS,
    capacity_implementation_identity,
    dependency_identity,
)
from backend.research_search_parallel import (  # noqa: E402
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerResult,
    current_process_peak_working_set_bytes,
    read_staged_artifact,
)
from backend.schemas import BootstrapSpec, GridLabRunRequest  # noqa: E402
from backend.schemas import GridLabRunSubmissionSpec, GridSpec  # noqa: E402
from backend.studio_analysis import DatasetAnalysisService  # noqa: E402
from gridlab.canonical._identity import content_identity  # noqa: E402
from gridlab.data.binance_panel import read_synchronized_production_archive  # noqa: E402
from tools import measure_ticket161_stage_worker_reuse as ticket161_fixture  # noqa: E402


SCHEMA = "ticket163-bounded-worker-capacity/v1"
MAX_TRIALS = 32
PRIOR_TASK_ATTEMPTS = 16
CONFIGURATION_COUNT = 8
BAR_COUNT = 1_000
WORKER_COUNTS = (2, 1)
JOB_ID = "ticket163-report-only-capacity"
PROJECT_ID = "ticket163-report-only-project"
FIXED_SNAPSHOT_TIME = datetime(2026, 12, 6, tzinfo=timezone.utc)
OUTPUT_PATH = (
    ROOT / "analysis-reports" / "ticket-163-current-capacity-qualification.json"
)


def _git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(ROOT), *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


def _source_identity() -> dict[str, Any]:
    source_paths = [
        *(path.as_posix() for path in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS),
        *(path.as_posix() for path in _CAPACITY_DEPENDENCY_LOCKFILES),
    ]
    scoped_status = _git("status", "--short", "--", *source_paths)
    full_status = _git("status", "--porcelain=v1", "--untracked-files=all")
    return {
        "revision": _git("rev-parse", "HEAD"),
        "working_tree_status": "dirty" if full_status else "clean",
        "working_tree_dirty_paths": [
            line[3:] for line in full_status.splitlines() if len(line) > 3
        ],
        "capacity_source_scope_status": "dirty" if scoped_status else "clean",
        "capacity_source_scope_paths": source_paths,
        "capacity_implementation_identity": capacity_implementation_identity(ROOT),
        "dependency_identity": dependency_identity(ROOT),
    }


def _physical_memory() -> dict[str, int | None]:
    if os.name != "nt":
        return {"total_bytes": None, "available_bytes": None}

    import ctypes
    from ctypes import wintypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return {"total_bytes": None, "available_bytes": None}
    return {
        "total_bytes": int(status.ullTotalPhys),
        "available_bytes": int(status.ullAvailPhys),
    }


def _fixed_clock_worker(
    task: SearchWorkerTask, cancel_event: Any, progress: Any
) -> WorkerResult:
    original = gridlab_runs.create_production_snapshot_manifest

    def fixed_snapshot(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["retrieved_at"] = FIXED_SNAPSHOT_TIME
        return original(*args, **kwargs)

    with patch.object(
        gridlab_runs, "create_production_snapshot_manifest", fixed_snapshot
    ):
        return research_search_parallel.run_canonical_search_trial(
            task, cancel_event, progress
        )


def _make_tasks(
    archive_root: Path, staging_root: Path
) -> tuple[list[SearchWorkerTask], dict[str, Any]]:
    archive_facts = ticket161_fixture._write_fixture_archive(
        archive_root, bars=BAR_COUNT
    )
    browser = DatasetAnalysisService(archive_root).datasets()
    panel = read_synchronized_production_archive(archive_root)
    start = ticket161_fixture.START
    end = start + ticket161_fixture.timedelta(minutes=BAR_COUNT)
    selection = resolve_gridlab_dataset_selection(
        browser,
        panel,
        ticket161_fixture.SYMBOL,
        start,
        end,
        strict_replay=True,
    )

    def specification(levels: int) -> GridLabRunSubmissionSpec:
        return GridLabRunSubmissionSpec(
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

    base_spec = specification(4)
    defaults = build_gridlab_studio_configuration()
    provenance_selection = research_search.ResearchDataSelection.model_construct(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        requested_start=start,
        requested_end=end,
        symbol=ticket161_fixture.SYMBOL,
        base_asset=ticket161_fixture.BASE_ASSET,
        quote_asset=ticket161_fixture.QUOTE_ASSET,
    )
    provenance = research_search._build_plan_provenance(
        provenance_selection,
        research_search.ResearchConfigurationRecord.model_construct(
            effective=base_spec.model_dump(mode="json")
        ),
        defaults,
    )
    levels = tuple(range(4, 4 + CONFIGURATION_COUNT))
    config_ids = {
        value: hashlib.sha256(
            specification(value).model_dump_json(exclude_none=True).encode()
        ).hexdigest()
        for value in levels
    }
    family_identity = content_identity(
        "ticket163-report-only-family/v1",
        {
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "build_identity": provenance.build_identity,
            "configuration_identities": [config_ids[value] for value in levels],
        },
    )

    tasks: list[SearchWorkerTask] = []
    for ordinal, level in enumerate(levels):
        request = GridLabRunRequest(
            dataset_identity=selection.dataset_identity,
            range_identity=selection.range_identity,
            start=start,
            end=end,
            strict_replay=True,
            spec=specification(level),
        )
        trial = {
            "ordinal": ordinal,
            "parameters": {"grid.levels": level},
            "configuration_identity": config_ids[level],
            "planned_build_identity": provenance.build_identity,
            "planned_execution_identity": provenance.execution_identity,
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "status": "PENDING",
            "stage": "BROAD_EXPLORATION",
            "evidence_stage_identity": "ticket163-report-only-worker/v1",
            "execution_state": "not_attempted",
        }
        tasks.append(
            SearchWorkerTask(
                job_id=JOB_ID,
                ordinal=ordinal,
                project_id=PROJECT_ID,
                family_identity=family_identity,
                dataset_identity=selection.dataset_identity,
                range_identity=selection.range_identity,
                benchmark_identity=None,
                engine_identity=research_search.SEARCH_ENGINE_IDENTITY,
                build_identity=research_search.SEARCH_BUILD_IDENTITY,
                build_provenance=provenance.model_dump(mode="json"),
                request=request.model_dump(mode="json"),
                trial=trial,
                repository_root=str(archive_root),
                staging_root=str(staging_root),
            )
        )
    return tasks, {
        "archive_id": ticket161_fixture.FIXTURE_ARCHIVE_ID,
        "archive_facts": archive_facts,
        "symbol": ticket161_fixture.SYMBOL,
        "interval": "1m",
        "bars_per_trial": BAR_COUNT,
        "trial_configurations": list(levels),
        "dataset_identity": selection.dataset_identity,
        "range_identity": selection.range_identity,
        "build_identity": provenance.build_identity,
        "build_provenance": provenance.model_dump(mode="json"),
        "family_identity": family_identity,
        "fixture_only": True,
    }


def _tree_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def _profile(
    worker_count: int, tasks: list[SearchWorkerTask], staging_root: Path
) -> dict[str, Any]:
    profile_tasks = [replace(task, staging_root=str(staging_root)) for task in tasks]
    started = time.perf_counter()
    coordinator_cpu_started = time.process_time()
    memory_before = _physical_memory()
    pool = BoundedProcessPool(
        worker_count, worker_fn=_fixed_clock_worker, max_retries=0
    )
    try:
        run = pool.run(profile_tasks)
    finally:
        pool.close()
    wall_seconds = time.perf_counter() - started
    coordinator_cpu_seconds = time.process_time() - coordinator_cpu_started
    memory_after = _physical_memory()

    records: list[dict[str, Any]] = []
    worker_peak_by_id: dict[str, int] = {}
    for result in run.results:
        if result.status != "COMPLETED" or result.artifact_reference is None:
            raise RuntimeError(
                f"trial {result.ordinal} did not complete: {result.status}: {result.error}"
            )
        task = next(item for item in profile_tasks if item.ordinal == result.ordinal)
        artifact = read_staged_artifact(
            result.artifact_reference,
            expected_job_id=task.job_id,
            expected_ordinal=task.ordinal,
        )
        worker_peak_by_id[result.worker_id] = max(
            worker_peak_by_id.get(result.worker_id, 0), result.peak_memory_bytes
        )
        records.append(
            {
                "ordinal": result.ordinal,
                "worker_id": result.worker_id,
                "status": result.status,
                "worker_wall_seconds": result.elapsed_seconds,
                "worker_cpu_seconds": result.cpu_seconds,
                "worker_peak_working_set_bytes": result.peak_memory_bytes,
                "engine_configuration_identity": result.engine_configuration_identity,
                "execution_identity": result.execution_identity,
                "result_id": artifact["result_id"],
                "artifact_id": artifact["artifact_id"],
                "artifact_manifest_digest": artifact["manifest_digest"],
                "cache_diagnostics": result.cache_diagnostics or {},
            }
        )
    if len(records) != len(profile_tasks):
        raise RuntimeError(
            f"pool returned {len(records)} results for {len(profile_tasks)} submitted trials"
        )
    return {
        "worker_count": worker_count,
        "submitted_trials": len(profile_tasks),
        "completed_trials": len(records),
        "wall_seconds": wall_seconds,
        "coordinator_cpu_seconds": coordinator_cpu_seconds,
        "worker_cpu_seconds": sum(item["worker_cpu_seconds"] for item in records),
        "effective_worker_cpu_cores": (
            sum(item["worker_cpu_seconds"] for item in records) / wall_seconds
            if wall_seconds > 0
            else 0.0
        ),
        "worker_peak_by_id_bytes": worker_peak_by_id,
        "worker_peak_upper_bound_bytes": sum(worker_peak_by_id.values()),
        "pool_memory_high_water_single_worker_bytes": run.snapshot.memory_high_water_bytes,
        "pool_active_workers_high_water": run.snapshot.active_workers_high_water,
        "pool_throughput_trials_per_second": run.snapshot.throughput_per_second,
        "physical_memory_before": memory_before,
        "physical_memory_after": memory_after,
        "staging_bytes": _tree_bytes(staging_root),
        "records": sorted(records, key=lambda item: item["ordinal"]),
    }


def _parity(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    by_workers = {int(item["worker_count"]): item for item in profiles}
    if set(by_workers) != {1, 2}:
        return {"comparable": False, "identical": False, "differences": []}
    left = {item["ordinal"]: item for item in by_workers[1]["records"]}
    right = {item["ordinal"]: item for item in by_workers[2]["records"]}
    fields = (
        "engine_configuration_identity",
        "execution_identity",
        "result_id",
        "artifact_id",
        "artifact_manifest_digest",
    )
    differences = []
    for ordinal in sorted(set(left) | set(right)):
        changed = {
            field: {
                "workers_1": left.get(ordinal, {}).get(field),
                "workers_2": right.get(ordinal, {}).get(field),
            }
            for field in fields
            if left.get(ordinal, {}).get(field) != right.get(ordinal, {}).get(field)
        }
        if changed:
            differences.append({"ordinal": ordinal, "fields": changed})
    return {
        "comparable": True,
        "identical": not differences,
        "compared_trials": len(set(left) & set(right)),
        "compared_fields": list(fields),
        "differences": differences,
    }


def _write_markdown(payload: dict[str, Any], path: Path) -> None:
    lines = [
        "# Ticket 163 — Capped current-source worker qualification",
        "",
        f"**Measured:** {payload['measured_at_utc']}  ",
        f"**Source revision:** `{payload['source']['revision']}`  ",
        f"**Capacity source scope:** `{payload['source']['capacity_source_scope_status']}` (`{payload['source']['capacity_implementation_identity']}`)",
        "",
        "## Scope and decision",
        "",
        "This is a report-only, workstation-specific measurement of the canonical Search worker. The current run executes the same 8 configurations once with one worker and once with two workers: 16 task attempts. A prior 16-task run consumed the other half of the authorized 32-attempt total before failing its source-identity check. Worker retries are disabled. The run does not create a durable Search job or SQLite store and does not change Search admission or worker defaults.",
        "",
        "The workload uses Ticket 161's deterministic synthetic SOLEUR archive fixture at 1,000 one-minute bars. It measures current-source worker execution and staging cost only. It is not a production Search admission qualification, does not qualify larger ranges or trial counts, and does not establish profitability or trading authority. Fresh Search remains fail-closed.",
        "",
        "## Measurements",
        "",
        "| Workers | Completed trials | Wall (s) | Worker CPU (s) | Effective worker CPU cores | Conservative worker peak working set (MiB) | Staged bytes |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for profile in payload["profiles"]:
        lines.append(
            f"| {profile['worker_count']} | {profile['completed_trials']} | {profile['wall_seconds']:.3f} | {profile['worker_cpu_seconds']:.3f} | {profile['effective_worker_cpu_cores']:.3f} | {profile['worker_peak_upper_bound_bytes'] / (1024 * 1024):.1f} | {profile['staging_bytes']} |"
        )
    lines.extend(
        [
            "",
            "The worker peak bound sums each distinct worker process's lifetime peak working set. Per-process peaks may occur at different times, so the sum is conservative; the coordinator is reported separately in JSON as an OS process high-water mark. The harness does not sample the whole process tree or background workstation activity.",
            "",
            "Identity parity across worker counts: **{}** for {} trials. These are fixture-bound diagnostic artifacts and are not admitted or reused as production research evidence.".format(
                "passed" if payload["identity_parity"]["identical"] else "failed",
                payload["identity_parity"].get("compared_trials", 0),
            ),
            "",
            "## Qualification boundary",
            "",
            "The measurement supports an observed worker-only envelope for this 16-execution fixture on the recorded workstation. It does not justify changing the worker default under the user's report-only authorization. Existing limits and the fail-closed capacity guard remain unchanged. A production Search qualification would need representative production data, durable lifecycle/storage, full process-tree headroom, and all currently declared capacity workloads.",
            "",
            "## Verification",
            "",
            "- The harness counts the prior 16 submitted tasks against the authorized 32-attempt maximum, allows at most 16 new tasks, and sets `max_retries=0`.",
            "- Each completed artifact was re-read through `read_staged_artifact`; same-configuration identities were compared between one and two workers.",
            "- No economic gate, profitability, or Paper/Testnet/live authority is inferred from this fixture.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true", help="execute the remaining 16-task plan"
    )
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args(argv)
    planned_trials = CONFIGURATION_COUNT * len(WORKER_COUNTS)
    remaining_attempts = MAX_TRIALS - PRIOR_TASK_ATTEMPTS
    if planned_trials > remaining_attempts:
        parser.error("current workload exceeds the remaining 16-attempt authorization")
    if not args.execute:
        print(
            json.dumps(
                {
                    "plan_only": True,
                    "planned_task_attempts_this_run": planned_trials,
                    "prior_task_attempts_accounted": PRIOR_TASK_ATTEMPTS,
                    "max_total_task_attempts": MAX_TRIALS,
                    "remaining_attempts_before_this_run": remaining_attempts,
                    "worker_counts": list(WORKER_COUNTS),
                    "configurations_per_worker_count": CONFIGURATION_COUNT,
                    "bars_per_trial": BAR_COUNT,
                    "retry_count": 0,
                    "production_search_job": False,
                    "admission_changes": False,
                    "worker_default_changes": False,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    source = _source_identity()
    started_at = datetime.now(timezone.utc).isoformat()
    total_started = time.perf_counter()
    profiles: list[dict[str, Any]] = []
    fixture: dict[str, Any] | None = None
    failure: str | None = None
    temp_parent = Path(tempfile.gettempdir()).resolve()
    if ROOT == temp_parent or ROOT in temp_parent.parents:
        raise RuntimeError(
            "qualification temporary directory must be outside the source tree"
        )
    with tempfile.TemporaryDirectory(
        prefix="ticket163-capacity-", dir=temp_parent
    ) as temporary:
        temp_root = Path(temporary)
        archive_root = temp_root / "archive"
        try:
            tasks, fixture = _make_tasks(archive_root, temp_root / "unused-staging")
            if len(tasks) != CONFIGURATION_COUNT:
                raise RuntimeError("qualification task count changed from 8")
            for worker_count in WORKER_COUNTS:
                profile = _profile(
                    worker_count,
                    tasks,
                    temp_root / f"staging-workers-{worker_count}",
                )
                profiles.append(profile)
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
    coordinator_peak = current_process_peak_working_set_bytes()
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "qualification_status": "COMPLETED" if failure is None else "INCOMPLETE",
        "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "started_at_utc": started_at,
        "source": source,
        "qualification_tool_sha256": hashlib.sha256(
            Path(__file__).read_bytes()
        ).hexdigest(),
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "processor": platform.processor(),
            "logical_cpu_count": os.cpu_count(),
            "physical_memory": _physical_memory(),
            "coordinator_peak_working_set_bytes": coordinator_peak,
        },
        "workload": {
            "maximum_task_attempts_total": MAX_TRIALS,
            "prior_task_attempts": {
                "counted_against_cap": PRIOR_TASK_ATTEMPTS,
                "worker_count": 2,
                "failure": "admitted source_tree_identity changed after canonical replay; no artifact was admitted",
                "evidence": "the previous INCOMPLETE report records the first failed result; the pool completed before the coordinator raised",
            },
            "planned_task_attempts_this_run": planned_trials,
            "maximum_additional_attempts_authorized": remaining_attempts,
            "total_attempts_if_current_plan_completes": PRIOR_TASK_ATTEMPTS
            + planned_trials,
            "completed_trial_executions": sum(
                profile["completed_trials"] for profile in profiles
            ),
            "previous_run_completed_artifact_trials": 0,
            "configurations_per_worker_count": CONFIGURATION_COUNT,
            "bars_per_trial": BAR_COUNT,
            "worker_counts_in_execution_order": list(WORKER_COUNTS),
            "max_worker_retries": 0,
            "admission": "direct BoundedProcessPool; no Search service, job, or capacity admission",
        },
        "fixture": fixture,
        "profiles": profiles,
        "identity_parity": _parity(profiles),
        "total_wall_seconds": time.perf_counter() - total_started,
        "failure": failure,
        "economic_or_trading_qualification": False,
        "production_search_admission_changed": False,
        "worker_default_changed": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    markdown_path = args.output.with_suffix(".md")
    _write_markdown(payload, markdown_path)
    print(
        json.dumps(
            {
                "report": str(markdown_path),
                "raw_measurements": str(args.output),
                "qualification_status": payload["qualification_status"],
                "completed_trial_executions": payload["workload"][
                    "completed_trial_executions"
                ],
                "identity_parity": payload["identity_parity"],
                "failure": failure,
            },
            indent=2,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0 if failure is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
