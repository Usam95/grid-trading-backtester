"""Profile Ticket 95's admitted 512-trial durable canonical search.

The harness creates the same deterministic, verified synthetic 90-day archive
for baseline and comparison runs. It exercises the real plan admission,
SQLite lifecycle, process-parallel canonical executor, evidence, artifact
sealing, and status projections. The synthetic archive is not Binance market
data or trading evidence.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from uuid import UUID
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "gridlab-studio"),
    str(ROOT / "gridlab" / "src"),
    str(ROOT / "gridlab-studio" / "tests"),
]

from backend import benchmark_registry  # noqa: E402
from backend.research_capacity import (  # noqa: E402
    CAPACITY_REPORT_RELATIVE_PATH,
    capacity_implementation_identity,
    capacity_report_identity,
    declared_capacity_boundaries,
    dependency_identity,
    load_capacity_calibration,
    TRIAL_FAMILY_BUDGET_SECONDS,
    workstation_identity,
    workstation_identity_payload,
)
from backend.research_configurations import build_record, build_review  # noqa: E402
from backend.research_data_selection import build_data_selection  # noqa: E402
from backend.research_search import rank_search_trials  # noqa: E402
from backend.research_search_service import (  # noqa: E402
    execute_research_search_job,
    research_search_service,
)
from backend.research_timing import (  # noqa: E402
    WALL_INTERVALS_ENVIRONMENT_VARIABLE,
)
from backend.schemas import (  # noqa: E402
    ResearchBenchmarkAllocation,
    ResearchBenchmarkExecution,
    ResearchBenchmarkHoldings,
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchProject,
    ResearchProjectReferences,
    ResearchSearchDomain,
    ResearchSearchJob,
    ResearchSearchRequest,
)
from backend.studio_analysis import DatasetAnalysisService  # noqa: E402
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402
from backend.gridlab_runs import resolve_gridlab_dataset_selection  # noqa: E402
from backend.research_artifacts import (  # noqa: E402
    ARTIFACT_SECTIONS,
    decompress_json,
)
from gridlab.canonical._identity import content_identity  # noqa: E402
from gridlab.data.binance_panel import read_synchronized_production_archive  # noqa: E402
from test_ticket46_panel_robustness_jobs import _write_fixture_archive  # noqa: E402


REPORT_JSON = ROOT / "analysis-reports" / "ticket-95-bounded-search-profile.json"
REPORT_MARKDOWN = ROOT / "analysis-reports" / "ticket-95-bounded-search-profile.md"
CAPACITY_JSON = ROOT / CAPACITY_REPORT_RELATIVE_PATH
CAPACITY_MARKDOWN = ROOT / "analysis-reports" / "research-capacity-qualification.md"
PROJECT_ID = "ticket95-profile-project"
JOB_ID = "00000000-0000-4000-8000-000000000095"
WORKERS = 8
BAR_COUNT = 129_600
START = datetime(2024, 1, 1, tzinfo=timezone.utc)
END = START + timedelta(minutes=BAR_COUNT)
SEED = 9501


class _ProfileRunDirectory:
    """Use an ordinary workspace directory with inherited Windows ACLs."""

    def __init__(self, mode: str) -> None:
        self.path = (
            ROOT.parent
            / "OnlineLearningSpace"
            / f".ticket95-profile-{mode}-{time.time_ns()}"
        )

    def __enter__(self) -> str:
        self.path.mkdir(parents=True, exist_ok=True)
        return str(self.path)

    def __exit__(self, *_exc: object) -> None:
        return None


def _git(*args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
    ).strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _capacity_source_refresh(state: str, *, run_record: dict[str, Any]) -> str:
    """Rebind the unchanged Ticket 92 boundary to its exact current source."""
    payload = json.loads(CAPACITY_JSON.read_text(encoding="utf-8"))
    prior_identity = str(
        payload["qualification"]
        .get("ticket95_requalification", {})
        .get("previous_report_identity", payload["calibration"]["report_identity"])
    )
    scope = capacity_implementation_identity(ROOT)
    dependencies = dependency_identity()
    if not scope or not dependencies:
        raise RuntimeError(
            "current capacity source or dependency identity is unavailable"
        )
    if payload.get("capacity_boundary") != declared_capacity_boundaries():
        raise RuntimeError("capacity boundary changed during same-boundary refresh")
    revision = _git("rev-parse", "HEAD")
    status = "dirty" if _git("status", "--short") else "clean"
    scope_state = "measured-working-tree" if status == "dirty" else "clean"
    payload["qualification"].update(
        {
            "source_revision": revision,
            "source_status": status,
            "capacity_scope_status": scope_state,
            "capacity_implementation_identity": scope,
            "dependency_identity": dependencies,
            "ticket95_requalification": {
                "state": state,
                "previous_report_identity": prior_identity,
                "boundary_identity": content_identity(
                    "ticket-95-capacity-boundary/v1", payload["capacity_boundary"]
                ),
                "run": run_record,
            },
        }
    )
    payload["environment"].update(
        {
            "source_revision": revision,
            "git_status": status,
            "git_dirty_at_start": status == "dirty",
            "capacity_scope_status": scope_state,
            "capacity_implementation_identity": scope,
            "dependency_identity": dependencies,
        }
    )
    payload["calibration"].update(
        {
            "source_revision": revision,
            "status": "BOUNDED",
            "warnings": [
                warning
                for warning in payload["calibration"].get("warnings", [])
                if "Ticket 95" not in warning
            ]
            + [
                "Ticket 95 revalidates only the existing 512-trial, 90-day bounded-canonical-search envelope."
            ],
        }
    )
    payload["calibration"]["report_identity"] = capacity_report_identity(payload)
    CAPACITY_JSON.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return prior_identity


def _mark_capacity_requalified(run_record: dict[str, Any]) -> None:
    payload = json.loads(CAPACITY_JSON.read_text(encoding="utf-8"))
    ticket95 = payload["qualification"].get("ticket95_requalification", {})
    complete = (
        run_record.get("status") == "COMPLETED"
        and run_record.get("canonical_replays") == 512
        and run_record.get("failed_trials") == 0
        and run_record.get("aggregate_memory_measurement_status") == "MEASURED"
        and run_record.get("phase_wall_attribution_status") == "MEASURED"
    )
    ticket95.update(
        {"state": "MEASURED" if complete else "MEASURED_INCOMPLETE", "run": run_record}
    )
    payload["qualification"]["ticket95_requalification"] = ticket95
    payload["qualification"]["production_path"] = run_record
    payload["staged_family"]["production_path_ticket95"] = run_record
    payload["calibration"]["warnings"] = [
        warning
        for warning in payload["calibration"].get("warnings", [])
        if "Ticket 95" not in warning
    ]
    if not complete and (
        run_record.get("status") == "COMPLETED"
        and run_record.get("canonical_replays") == 512
        and run_record.get("failed_trials") == 0
        and run_record.get("aggregate_memory_measurement_status") == "MEASURED"
        and run_record.get("phase_wall_attribution_status") != "MEASURED"
    ):
        payload["calibration"]["warnings"].append(
            "Ticket 95 recovered a completed 512-trial baseline with aggregate process-tree memory, but per-phase wall boundaries were not measured; no bottleneck decision or optimization comparison is qualified."
        )
    elif not complete:
        payload["calibration"]["warnings"].append(
            "Ticket 95's same-boundary run did not complete all 512 canonical trials with valid aggregate process-tree memory and phase wall attribution; no performance optimization was qualified."
        )
    elif run_record.get("decision") == "RESOLVED_WITHOUT_OPTIMIZATION":
        payload["calibration"]["warnings"].append(
            "Ticket 95 completed one 512-trial baseline but did not run a final comparison because no avoidable component was demonstrated to meet the 10% end-to-end threshold."
        )
    target_seconds = run_record.get("wall_time_target_seconds")
    elapsed_seconds = run_record.get("end_to_end_seconds")
    if (
        isinstance(target_seconds, (int, float))
        and isinstance(elapsed_seconds, (int, float))
        and elapsed_seconds > target_seconds
    ):
        payload["calibration"]["warnings"].append(
            f"Ticket 95's current-path 512-trial baseline took {elapsed_seconds:.6f} seconds against the declared {target_seconds:.3f}-second target; the target was missed."
        )
    payload["calibration"]["report_identity"] = capacity_report_identity(payload)
    CAPACITY_JSON.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    existing = CAPACITY_MARKDOWN.read_text(encoding="utf-8")
    section_start = existing.find("## Ticket 95 same-boundary requalification")
    if section_start >= 0:
        existing = existing[:section_start].rstrip() + "\n\n"
    CAPACITY_MARKDOWN.write_text(
        existing + _capacity_markdown(payload), encoding="utf-8"
    )


def _capacity_markdown(payload: dict[str, Any]) -> str:
    previous = payload["qualification"].get("predecessor_report_identity", "unknown")
    measured = payload["qualification"].get("ticket95_requalification", {})
    run = measured.get("run", {})
    return (
        "## Ticket 95 same-boundary requalification\n\n"
        f"- Prior Ticket 92 report identity: `{measured.get('previous_report_identity', previous)}`\n"
        f"- Requalification state: `{measured.get('state', 'not_started')}`\n"
        f"- Current source-scope identity: `{payload['qualification']['capacity_implementation_identity']}`\n"
        f"- Workload report: [Ticket 95 profile](ticket-95-bounded-search-profile.md)\n"
        f"- Workload identity: `{run.get('workload_identity', 'pending')}`\n"
        f"- Baseline end-to-end elapsed: `{run.get('end_to_end_seconds', 'pending')}` seconds\n"
        f"- Declared 512-trial wall-time target: `{run.get('wall_time_target_seconds', 'pending')}` seconds; outcome `{run.get('wall_time_target_status', 'pending')}`\n"
        f"- Optimization outcome: `{run.get('decision', 'pending')}`\n"
        f"- Final comparison: `{run.get('comparison_status', 'pending')}`\n\n"
        "The run uses deterministic verified synthetic data, not Binance market data. Historical measurements remain source-bound predecessor evidence. This requalification does not change the bounded admission envelope, and the 10,000-trial canonical class remains unqualified.\n"
    )


def _capacity_calibration_payload(job: ResearchSearchJob) -> dict[str, Any]:
    calibration = job.preview.capacity_calibration
    if calibration is None:
        raise RuntimeError("the admitted search preview has no capacity calibration")
    return calibration.model_dump(mode="json")


def _mark_archive_as_verified_monthly(root: Path) -> None:
    index_path = root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    manifest_path = root / "symbols" / "SOLEUR" / "full.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_kind"] = "monthly_archive"
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            {key: value for key, value in manifest.items() if key != "manifest_sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for dataset in index["datasets"]:
        if dataset["symbol"] != "SOLEUR":
            continue
        for partition in dataset["partitions"]:
            partition.update(manifest)
            partition["interval"] = "1m"
            partition["verification_status"] = "verified"
            partition["quality"]["rows"] = partition["row_count"]
            partition["source_kind"] = "monthly_archive"
            partition["manifest_identity"] = manifest["manifest_sha256"]
    index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")


def _make_project_and_inputs(archive: Path, database: Path):
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    project = ResearchProject(
        id=PROJECT_ID,
        name="Ticket 95 bounded-search profile",
        revision=1,
        lifecycle_state="draft",
        resume_step="research",
        created_at=now,
        updated_at=now,
    )
    browser = DatasetAnalysisService(archive).datasets()
    panel = read_synchronized_production_archive(archive)
    resolved = resolve_gridlab_dataset_selection(
        browser, panel, "SOLEUR", START, END, strict_replay=True
    )
    entry = next(item for item in resolved.browser.datasets if item.symbol == "SOLEUR")
    selection = build_data_selection(
        project,
        resolved,
        entry,
        role="strict_replay",
        project_revision=2,
        now=now,
    )
    review = build_review(
        ResearchConfigurationPreviewRequest(values={}),
        project_id=project.id,
        selection=selection,
    )
    if not review.valid:
        raise RuntimeError(f"profile configuration is invalid: {review.errors}")
    project_with_data = project.model_copy(
        update={
            "revision": 2,
            "references": ResearchProjectReferences(data=selection.selection_id),
        }
    )
    configuration = build_record(project_with_data, review, now=now)
    project_with_configuration = project_with_data.model_copy(
        update={
            "revision": 3,
            "references": project_with_data.references.model_copy(
                update={"configuration": configuration.configuration_id}
            ),
        }
    )
    benchmark_request = ResearchBenchmarkRequest(
        kind="buy_and_hold",
        parameters={"calibration_bars": 2},
        data_selection_id=selection.selection_id,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        configuration_identity=configuration.configuration_id,
        configuration_economic_identity=benchmark_registry.economic_configuration_identity(
            configuration.effective
        ),
        allocation=ResearchBenchmarkAllocation.model_validate(
            {
                "quote": configuration.effective["initial_cash"],
                "quote_asset": selection.quote_asset,
            }
        ),
        starting_holdings=ResearchBenchmarkHoldings.model_validate(
            {
                "base": 0,
                "quote": configuration.effective["initial_cash"],
                "quote_asset": selection.quote_asset,
                "bootstrap": configuration.effective.get("bootstrap", {}),
            }
        ),
        costs=configuration.effective.get("fees", {}),
        execution=ResearchBenchmarkExecution.model_validate(
            {
                "fill": configuration.effective.get("fill", {}),
                "slippage": configuration.effective.get("slippage", {}),
            }
        ),
        venue=configuration.effective.get("exchange_rules", {}),
        engine_identity=benchmark_registry.ENGINE_IDENTITY,
        build_identity=benchmark_registry.BUILD_IDENTITY,
        schema_identity=benchmark_registry.SCHEMA_IDENTITY,
        project_id=project.id,
    )
    benchmark_records = [
        {
            "timestamp": (START + timedelta(minutes=index)).isoformat(),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1.0,
        }
        for index in range(4)
    ]
    benchmark_metrics = benchmark_registry.run_benchmark(
        benchmark_request,
        records=benchmark_records,
        base_spec={"initial_cash": float(configuration.effective["initial_cash"])},
    )
    artifact = benchmark_registry.completed_artifact(
        benchmark_request, benchmark_metrics
    )
    benchmark = ResearchBenchmarkSelection(
        selection_id="ticket95-profile-benchmark-selection",
        project_id=project.id,
        project_revision=3,
        artifact_ids=[artifact.artifact_id],
        created_at=now,
    )
    final_project = project_with_configuration.model_copy(
        update={
            "revision": 4,
            "references": project_with_configuration.references.model_copy(
                update={"benchmark": benchmark.selection_id}
            ),
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.bind_data_selection_atomic(
            selection, project_with_data, expected_revision=1
        )
        store.bind_configuration_atomic(
            configuration, project_with_configuration, expected_revision=2
        )
        store.save_benchmark_artifact(artifact)
        store.save_benchmark_selection(benchmark)
        store.save_project(final_project)
    return final_project, selection, configuration, benchmark


def _search_request(project_revision: int) -> ResearchSearchRequest:
    return ResearchSearchRequest(
        expected_revision=project_revision,
        execution_mode="parameter_search",
        domains=[
            ResearchSearchDomain(
                path="grid.regime.indicators.fast_ema_period",
                values=list(range(6, 14)),
            ),
            ResearchSearchDomain(
                path="grid.regime.indicators.slow_ema_period",
                values=list(range(16, 80)),
            ),
        ],
        trial_budget=512,
        stage_budgets={
            "neighborhood_selection": 0,
            "local_refinement": 0,
            "finalist_replay": 0,
        },
        seed=SEED,
    )


def _folder_bytes(root: Path) -> int:
    return sum(item.stat().st_size for item in root.rglob("*") if item.is_file())


def _identity_safe_payload(value: Any, path: tuple[str, ...] = ()) -> Any:
    """Strip build and generated-fixture metadata while retaining evidence."""
    excluded = {
        "build_identity",
        "build_provenance",
        "source_revision",
        "source_tree_identity",
        "dependency_lock_identity",
    }
    if isinstance(value, dict):
        return {
            key: _identity_safe_payload(item, (*path, str(key)))
            for key, item in value.items()
            if key not in excluded
            and not (
                path == ("dataset", "snapshot")
                and key in {"manifest_sha256", "retrieved_at"}
            )
        }
    if isinstance(value, list):
        return [_identity_safe_payload(item, path) for item in value]
    return value


def _normalized_evidence_digest(payload: Any) -> str:
    """Fingerprint evidence without source/build or generated-fixture metadata."""
    return hashlib.sha256(
        json.dumps(
            _identity_safe_payload(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _same_normalized_artifact_evidence(
    before_trials: list[dict[str, Any]], after_trials: list[dict[str, Any]]
) -> bool:
    """Compare all sections, hashing unchanged bytes and normalizing changed sections."""
    before_by_ordinal = {item["ordinal"]: item for item in before_trials}
    after_by_ordinal = {item["ordinal"]: item for item in after_trials}
    if before_by_ordinal.keys() != after_by_ordinal.keys():
        return False
    for ordinal, before in before_by_ordinal.items():
        after = after_by_ordinal[ordinal]
        before_raw = before.get("artifact_section_digests") or {}
        after_raw = after.get("artifact_section_digests") or {}
        before_normalized = before.get("normalized_section_evidence_digests") or {}
        after_normalized = after.get("normalized_section_evidence_digests") or {}
        for section in ARTIFACT_SECTIONS:
            if before_raw.get(section) == after_raw.get(section):
                continue
            if before_normalized.get(section) is None or before_normalized.get(
                section
            ) != after_normalized.get(section):
                return False
    return True


def _changed_raw_artifact_sections(
    before_trials: list[dict[str, Any]], after_trials: list[dict[str, Any]]
) -> list[str]:
    return sorted(
        {
            section
            for before, after in zip(before_trials, after_trials)
            for section in set(before.get("artifact_section_digests") or {})
            | set(after.get("artifact_section_digests") or {})
            if (before.get("artifact_section_digests") or {}).get(section)
            != (after.get("artifact_section_digests") or {}).get(section)
        }
    )


def _build_independent_search_identity(identity: dict[str, Any]) -> dict[str, Any]:
    """Keep declared search inputs while excluding source-bound cache IDs."""
    return {
        key: _identity_safe_payload(value)
        for key, value in identity.items()
        if key not in {"cache_key", "family"}
    }


def _trial_execution_identities(trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = (
        "ordinal",
        "configuration_identity",
        "planned_engine_configuration_identity",
        "engine_configuration_identity",
        "planned_execution_identity",
        "execution_identity",
        "parameters",
    )
    return [
        {key: trial.get(key) for key in keys}
        for trial in sorted(trials, key=lambda item: item["ordinal"])
    ]


class _WindowsProcessTreeSampler:
    """Sample summed RSS and CPU for the coordinator and all descendants."""

    def __init__(
        self,
        root_pid: int,
        *,
        output_path: Path,
        interval: float = 0.5,
    ) -> None:
        self.root_pid = root_pid
        self.output_path = output_path
        self.interval = interval
        self.peak_rss_bytes = 0
        self.peak_single_process_bytes = 0
        self.cpu_seconds = 0.0
        self.sample_count = 0
        self.warning_messages: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._previous_cpu: dict[int, float] = {}
        self._warning_emitted = False

    @staticmethod
    def _processes() -> dict[int, int]:
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel32.Process32FirstW.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(PROCESSENTRY32W),
        )
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(PROCESSENTRY32W),
        )
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        invalid = ctypes.c_void_p(-1).value
        if snapshot == invalid:
            raise ctypes.WinError()
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        result: dict[int, int] = {}
        try:
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                raise ctypes.WinError()
            while True:
                result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snapshot)
        return result

    @staticmethod
    def _process_memory(pid: int) -> tuple[int, float] | None:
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

        class FILETIME(ctypes.Structure):
            _fields_ = [
                ("dwLowDateTime", wintypes.DWORD),
                ("dwHighDateTime", wintypes.DWORD),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
        )
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not handle:
            return None
        try:
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
            get_memory.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            )
            get_memory.restype = wintypes.BOOL
            if not get_memory(handle, ctypes.byref(counters), counters.cb):
                return None
            created, exited, kernel, user = (
                FILETIME(),
                FILETIME(),
                FILETIME(),
                FILETIME(),
            )
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            cpu_ticks = (
                (int(kernel.dwHighDateTime) << 32) | int(kernel.dwLowDateTime)
            ) + ((int(user.dwHighDateTime) << 32) | int(user.dwLowDateTime))
            return int(counters.WorkingSetSize), cpu_ticks / 10_000_000.0
        finally:
            kernel32.CloseHandle(handle)

    def _sample_once(self) -> None:
        parent_by_pid = self._processes()
        descendants = {self.root_pid}
        changed = True
        while changed:
            before = len(descendants)
            descendants.update(
                pid for pid, parent in parent_by_pid.items() if parent in descendants
            )
            changed = len(descendants) != before
        rss_total = 0
        single_peak = 0
        current_cpu: dict[int, float] = {}
        for pid in descendants:
            facts = self._process_memory(pid)
            if facts is None:
                continue
            rss, cpu = facts
            rss_total += rss
            single_peak = max(single_peak, rss)
            current_cpu[pid] = cpu
        self.peak_rss_bytes = max(self.peak_rss_bytes, rss_total)
        self.peak_single_process_bytes = max(
            self.peak_single_process_bytes, single_peak
        )
        self.cpu_seconds += sum(
            max(cpu - self._previous_cpu.get(pid, cpu), 0.0)
            for pid, cpu in current_cpu.items()
        )
        self._previous_cpu = current_cpu
        self.sample_count += 1
        with self.output_path.open("a", encoding="utf-8") as output:
            output.write(
                json.dumps(
                    {
                        "sample_count": self.sample_count,
                        "process_count": len(current_cpu),
                        "aggregate_working_set_bytes": rss_total,
                        "peak_aggregate_working_set_bytes": self.peak_rss_bytes,
                        "peak_single_process_working_set_bytes": self.peak_single_process_bytes,
                        "aggregate_process_cpu_seconds": self.cpu_seconds,
                    },
                    sort_keys=True,
                )
                + "\n"
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._sample_once()
            except Exception as exc:  # record no silent zero-memory claim
                warning = f"{type(exc).__name__}: {exc}"
                if warning not in self.warning_messages:
                    self.warning_messages.append(warning)
                if not self._warning_emitted:
                    print(f"ticket95_sampler_warning: {warning}", flush=True)
                    self._warning_emitted = True
            self._stop.wait(self.interval)

    def start(self) -> None:
        if os.name != "nt":
            raise RuntimeError(
                "aggregate process-tree sampler is implemented for Windows"
            )
        self._thread = threading.Thread(
            target=self._run, name="ticket95-resource-sampler", daemon=True
        )
        self._thread.start()

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        return {
            "method": "Toolhelp32Snapshot + GetProcessMemoryInfo/GetProcessTimes; coordinator and descendants",
            "sample_interval_seconds": self.interval,
            "sample_count": self.sample_count,
            "aggregate_peak_working_set_bytes": self.peak_rss_bytes,
            "peak_single_process_working_set_bytes": self.peak_single_process_bytes,
            "aggregate_process_cpu_seconds": self.cpu_seconds,
            "warning_messages": list(self.warning_messages),
            "persisted_samples_path": str(self.output_path),
        }


def _trial_evidence(
    store: SqliteStudioRunStore,
    job: Any,
    *,
    progress: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    vector: list[dict[str, Any]] = []
    phase_totals: dict[str, int] = {}
    for index, trial in enumerate(job.trials, start=1):
        record = None
        economic_digest = None
        normalized_section_evidence_digests = None
        artifact_section_digests = None
        if trial.status == "COMPLETED" and trial.artifact_id:
            record = store.get_research_search_trial_artifact(
                job.project_id,
                job.id,
                trial.ordinal,
                "overview",
                expected_result_id=trial.result_id,
                verify_all_sections=True,
            )
            # The accessor verifies every section digest. Compare raw section
            # hashes first, then decode only sections that carry source-bound
            # provenance and can differ solely for that reason.
            section_digest_rows = store._connection.execute(
                "SELECT section_key, digest "
                "FROM studio_research_trial_artifact_sections "
                "WHERE artifact_id = ?",
                (record["artifact_id"],),
            ).fetchall()
            artifact_section_digests = {
                str(section): str(digest) for section, digest in section_digest_rows
            }
            if set(artifact_section_digests) != set(ARTIFACT_SECTIONS):
                raise RuntimeError(
                    f"trial {trial.ordinal} does not have every artifact section digest"
                )
            audit_row = store._connection.execute(
                "SELECT digest, payload_blob "
                "FROM studio_research_trial_artifact_sections "
                "WHERE artifact_id = ? AND section_key = 'evidence_and_audit'",
                (record["artifact_id"],),
            ).fetchone()
            if audit_row is None or audit_row[1] is None:
                raise RuntimeError(
                    f"trial {trial.ordinal} has no evidence_and_audit payload"
                )
            audit_payload_bytes = bytes(audit_row[1])
            if hashlib.sha256(audit_payload_bytes).hexdigest() != str(audit_row[0]):
                raise RuntimeError(
                    f"trial {trial.ordinal} evidence_and_audit payload digest is invalid"
                )
            economic_digest = _normalized_evidence_digest(record["payload"])
            normalized_section_evidence_digests = {
                "overview": economic_digest,
                "evidence_and_audit": _normalized_evidence_digest(
                    decompress_json(audit_payload_bytes)
                ),
            }
        elif trial.status not in {"FAILED", "INVALID", "REJECTED", "DUPLICATE"}:
            raise RuntimeError(f"trial {trial.ordinal} is not terminal: {trial.status}")
        durations = trial.diagnostics.get("phase_durations", {})
        for phase, seconds in durations.items():
            phase_totals[phase] = phase_totals.get(phase, 0) + round(
                float(seconds) * 1_000_000
            )
        vector.append(
            {
                "ordinal": trial.ordinal,
                "configuration_identity": trial.configuration_identity,
                "planned_engine_configuration_identity": trial.planned_engine_configuration_identity,
                "engine_configuration_identity": trial.engine_configuration_identity,
                "planned_execution_identity": trial.planned_execution_identity,
                "execution_identity": trial.execution_identity,
                "trial_cache_key": trial.trial_cache_key,
                "status": trial.status,
                "execution_state": trial.execution_state,
                "stage": trial.stage,
                "hard_gate_state": trial.hard_gate_state,
                "ranking_eligible": trial.ranking_eligible,
                "finalist": trial.finalist,
                "parameters": trial.parameters,
                "compact_outcome": trial.compact_outcome,
                "result_summary": trial.result_summary,
                "error": trial.error,
                "result_id": trial.result_id,
                "result_digest": None if record is None else record["result_digest"],
                "result_byte_length": None
                if record is None
                else record["result_byte_length"],
                "artifact_id": trial.artifact_id,
                "artifact_digest": trial.artifact_digest,
                "artifact_byte_length": trial.artifact_byte_length,
                "artifact_sections": trial.artifact_sections,
                "artifact_manifest_digest": (
                    None if record is None else record["manifest_digest"]
                ),
                "economic_overview_evidence_digest_excluding_build_provenance": economic_digest,
                "normalized_section_evidence_digests": normalized_section_evidence_digests,
                "artifact_section_digests": artifact_section_digests,
                "phase_durations": durations,
                "record_counts": trial.diagnostics.get("record_counts", {}),
                "raw_byte_counts": trial.diagnostics.get("raw_byte_counts", {}),
                "compressed_byte_counts": trial.diagnostics.get(
                    "compressed_byte_counts", {}
                ),
            }
        )
        if progress is not None and (index % 32 == 0 or index == len(job.trials)):
            progress(index, len(job.trials))
    return vector, phase_totals


def _progress_report(
    database: Path, job_id: str, stop: threading.Event, started: float
) -> None:
    while not stop.wait(30):
        try:
            with SqliteStudioRunStore(database) as store:
                job = store.get_research_search_job_status(job_id)
            if job is None:
                continue
            print(
                "ticket95_progress: "
                + json.dumps(
                    {
                        "elapsed_seconds": round(time.perf_counter() - started, 1),
                        "status": job.status,
                        "stage": job.stage,
                        "attempted_trials": job.attempted_trials,
                        "completed_trials": job.completed_trials,
                        "active_workers": job.active_workers,
                        "queued_trials": job.queued_trials,
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
        except Exception as exc:
            print(f"ticket95_progress_warning: {type(exc).__name__}: {exc}", flush=True)


WALL_POOL_GROUPS = {
    "canonical_replay": ("canonical_replay",),
    "evidence_and_gates": (
        "evidence_construction",
        "hard_gate_evaluation",
        "model_projection",
    ),
    "artifact_construction": ("artifact_encoding_compression", "staging"),
    "artifact_sealing": ("verification", "coordinator_artifact_verification"),
    "cancellation_status_polling": ("coordinator_control",),
    "progress_heartbeat": ("coordinator_heartbeat",),
    "durable_result_persistence": ("coordinator_durable_persistence",),
    "worker_data_preparation": ("data_preparation",),
    "pool_startup_dispatch_idle": ("pool_startup_dispatch_idle",),
}


def _wall_decomposition(
    job: Any, started: float, execution_finished: float
) -> dict[str, Any]:
    """Partition end-to-end wall time into exclusive, non-overlapping intervals.

    The pool window is partitioned by the coordinator at pool exit (see
    partition_wall_window); preparation and post-pool time are the exact
    remainders before and after that window, so the parts sum to end-to-end time.
    """
    staged = (
        (job.diagnostics or {}).get("staged_phases", {}).get("BROAD_EXPLORATION", {})
    )
    partitions = staged.get("wall_partition") or []
    if len(partitions) != 1:
        return {
            "measurement_status": "NOT_MEASURED",
            "reason": f"expected one process-pool batch, found {len(partitions)}",
        }
    partition = partitions[0]
    pool_started = float(partition["pool_started_perf"])
    pool_ended = float(partition["pool_ended_perf"])
    categories = {name: float(value) for name, value in partition["categories"].items()}
    groups = {
        group: sum(categories.get(member, 0.0) for member in members)
        for group, members in WALL_POOL_GROUPS.items()
    }
    unassigned = sorted(
        set(categories)
        - {member for members in WALL_POOL_GROUPS.values() for member in members}
    )
    preparation = pool_started - started
    pool_seconds = pool_ended - pool_started
    post_pool = execution_finished - pool_ended
    end_to_end = execution_finished - started
    return {
        "measurement_status": "MEASURED",
        "method": (
            "perf_counter intervals recorded per trial in workers and per callback "
            "in the coordinator; each pool instant is owned by one category by priority. "
            "Categories are attribution only, not causal or independently removable cost."
        ),
        "end_to_end_seconds": end_to_end,
        "exclusive_seconds": {
            "preparation_before_pool": preparation,
            "process_pool_window": pool_seconds,
            "post_pool_finalization": post_pool,
            "sum": preparation + pool_seconds + post_pool,
        },
        "process_pool_partition_seconds": groups,
        "process_pool_partition_raw_seconds": categories,
        "process_pool_partition_sum_seconds": sum(categories.values()),
        "uncategorised_partition_categories": unassigned,
        "coordinator_leaf_seconds": partition.get("coordinator_leaf_seconds", {}),
        "coordinator_result_callback_seconds": partition.get(
            "coordinator_result_seconds"
        ),
        "worker_interval_count": partition.get("worker_interval_count"),
    }


def _recover_wall_decomposition(job: Any, end_to_end_seconds: float) -> dict[str, Any]:
    """Recover exclusive pool intervals after report extraction was interrupted.

    Coordinator perf-counter boundaries are durable in job diagnostics. The
    harness perf-counter start/finish values are not, so the time outside the
    pool is recovered from durable lifecycle timestamps and kept as one bucket.
    """
    staged = (
        (job.diagnostics or {}).get("staged_phases", {}).get("BROAD_EXPLORATION", {})
    )
    partitions = staged.get("wall_partition") or []
    if len(partitions) != 1:
        return {
            "measurement_status": "NOT_MEASURED",
            "reason": f"expected one process-pool batch, found {len(partitions)}",
        }
    partition = partitions[0]
    pool_seconds = float(partition["pool_ended_perf"]) - float(
        partition["pool_started_perf"]
    )
    categories = {name: float(value) for name, value in partition["categories"].items()}
    groups = {
        group: sum(categories.get(member, 0.0) for member in members)
        for group, members in WALL_POOL_GROUPS.items()
    }
    outside_pool = max(end_to_end_seconds - pool_seconds, 0.0)
    return {
        "measurement_status": "MEASURED_RECOVERED_LIFECYCLE",
        "method": (
            "Exclusive process-pool intervals use persisted coordinator perf-counter "
            "partitions; end-to-end duration uses durable job lifecycle timestamps. "
            "The harness start/finish values were not persisted, so preparation and "
            "post-pool finalization are reported together as outside-process-pool time."
        ),
        "end_to_end_seconds": end_to_end_seconds,
        "exclusive_seconds": {
            "outside_process_pool": outside_pool,
            "process_pool_window": pool_seconds,
            "sum": outside_pool + pool_seconds,
        },
        "process_pool_partition_seconds": groups,
        "process_pool_partition_raw_seconds": categories,
        "process_pool_partition_sum_seconds": sum(categories.values()),
        "uncategorised_partition_categories": sorted(
            set(categories)
            - {member for members in WALL_POOL_GROUPS.values() for member in members}
        ),
        "coordinator_leaf_seconds": partition.get("coordinator_leaf_seconds", {}),
        "coordinator_result_callback_seconds": partition.get(
            "coordinator_result_seconds"
        ),
        "worker_interval_count": partition.get("worker_interval_count"),
    }


def recover_existing_baseline(profile_dir: Path) -> dict[str, Any]:
    """Rebuild a report from a completed durable profile whose report step failed."""
    database = profile_dir / "runtime" / "studio.sqlite3"
    archive = profile_dir / "verified-archive"
    samples_path = profile_dir / "process-tree-samples.jsonl"
    if not database.is_file() or not archive.is_dir() or not samples_path.is_file():
        raise RuntimeError(
            f"profile directory is missing required evidence: {profile_dir}"
        )

    with SqliteStudioRunStore(database) as store:
        job = store.get_research_search_job_status(JOB_ID)
        operator = store.get_research_search_job_operator_status(JOB_ID)
        if job is None or operator is None:
            raise RuntimeError(
                "the completed profile job or operator projection is missing"
            )
        if (
            job.status != "COMPLETED"
            or job.attempted_trials != 512
            or job.completed_trials != 512
            or job.failed_trials
        ):
            raise RuntimeError(
                "recovery requires a completed 512/512 baseline with zero failures"
            )
        project = store.get_project(job.project_id)
        if project is None:
            raise RuntimeError("the profile project record is missing")
        data_selection_id = project.references.data
        configuration_id = project.references.configuration
        benchmark_id = project.references.benchmark
        if (
            data_selection_id is None
            or configuration_id is None
            or benchmark_id is None
        ):
            raise RuntimeError(
                "the profile project has incomplete immutable references"
            )
        selection = store.get_data_selection(data_selection_id)
        configuration = store.get_configuration(configuration_id)
        benchmark = store.get_benchmark_selection(benchmark_id)
        if selection is None or configuration is None or benchmark is None:
            raise RuntimeError("one or more immutable profile inputs are missing")
        request = job.request
        if project.revision < 1 or request.model_dump(mode="json") != _search_request(
            project.revision - 1
        ).model_dump(mode="json"):
            raise RuntimeError(
                "reconstructed search request does not match the durable job"
            )
        trial_vector, phase_microseconds = _trial_evidence(
            store,
            job,
            progress=lambda completed, total: print(
                f"ticket95_recovery: verified {completed}/{total} trial artifacts",
                flush=True,
            ),
        )
        reachability = store.get_research_search_trial_artifact_reachability(
            JOB_ID, verify_payloads=False
        )
        rank_order = [trial.ordinal for trial in rank_search_trials(job.trials)]
        full_status_bytes = len(job.model_dump_json().encode("utf-8"))
        operator_bytes = len(operator.model_dump_json().encode("utf-8"))

    archive_path = archive / "symbols" / "SOLEUR" / "full.parquet"
    workload = {
        "source": "deterministic synthetic verified parquet archive; not Binance market data",
        "symbol": selection.symbol,
        "interval": selection.interval,
        "bars": BAR_COUNT,
        "start": START.isoformat(),
        "end_exclusive": END.isoformat(),
        "dataset_identity": selection.dataset_identity,
        "range_identity": selection.range_identity,
        "archive_content_sha256": _sha256(archive_path),
        "project_identity": project.id,
        "configuration_identity": configuration.configuration_id,
        "benchmark_identity": benchmark.selection_id,
        "request": request.model_dump(mode="json"),
        "workers": WORKERS,
        "canonical_trial_limit": 512,
    }
    workload_identity = content_identity("ticket-95-bounded-workload/v1", workload)

    lifecycle_start = job.created_at
    lifecycle_end = job.completed_at or job.updated_at
    elapsed = max((lifecycle_end - lifecycle_start).total_seconds(), 0.0)
    wall_decomposition = _recover_wall_decomposition(job, elapsed)
    if wall_decomposition.get("measurement_status") == "NOT_MEASURED":
        raise RuntimeError(wall_decomposition["reason"])

    last_sample: dict[str, Any] | None = None
    with samples_path.open("r", encoding="utf-8") as samples:
        for line in samples:
            if line.strip():
                last_sample = json.loads(line)
    if last_sample is None:
        raise RuntimeError("process-tree sample file is empty")
    resources: dict[str, Any] = {
        "measurement_status": "MEASURED",
        "method": "Toolhelp32Snapshot + GetProcessMemoryInfo/GetProcessTimes; coordinator and descendants",
        "sample_interval_seconds": 0.25,
        "sample_count": int(last_sample.get("sample_count", 0)),
        "aggregate_peak_working_set_bytes": int(
            last_sample.get("peak_aggregate_working_set_bytes", 0)
        ),
        "peak_single_process_working_set_bytes": int(
            last_sample.get("peak_single_process_working_set_bytes", 0)
        ),
        "aggregate_process_cpu_seconds": float(
            last_sample.get("aggregate_process_cpu_seconds", 0.0)
        ),
        "warning_messages": [],
        "persisted_samples_path": str(samples_path),
    }
    if (
        not resources["sample_count"]
        or not resources["aggregate_peak_working_set_bytes"]
    ):
        resources["measurement_status"] = "MEASUREMENT_INCOMPLETE"
        raise RuntimeError("aggregate process-tree resource samples are incomplete")
    cpu_percent = resources["aggregate_process_cpu_seconds"] / max(elapsed, 1e-9) * 100

    # Recreate the deterministic pre-search database footprint so recovered
    # disk growth uses the same definition as the original harness.
    with tempfile.TemporaryDirectory(
        prefix="ticket95-recovery-seed-", dir=str(profile_dir.parent)
    ) as seed_root:
        seed_root_path = Path(seed_root)
        seed_archive = seed_root_path / "verified-archive"
        seed_runtime = seed_root_path / "runtime"
        seed_runtime.mkdir()
        _write_fixture_archive(seed_archive, symbols=("SOLEUR",), start=START, end=END)
        _mark_archive_as_verified_monthly(seed_archive)
        _make_project_and_inputs(seed_archive, seed_runtime / "studio.sqlite3")
        runtime_bytes_before = _folder_bytes(seed_runtime)
    runtime = profile_dir / "runtime"
    runtime_bytes = max(_folder_bytes(runtime) - runtime_bytes_before, 0)

    phase_seconds = {
        name: value / 1_000_000 for name, value in phase_microseconds.items()
    }
    normalized_worker_seconds = {
        name: value / WORKERS for name, value in phase_seconds.items()
    }
    normalized_shares = {
        name: value / elapsed for name, value in normalized_worker_seconds.items()
    }
    phase_buckets = {
        "preparation": phase_seconds.get("data_preparation", 0.0),
        "canonical_replay": phase_seconds.get("canonical_replay", 0.0),
        "evidence_and_gates": sum(
            phase_seconds.get(name, 0.0)
            for name in ("evidence_construction", "hard_gate_evaluation")
        ),
        "artifact_construction_sealing": sum(
            phase_seconds.get(name, 0.0)
            for name in ("artifact_encoding_compression", "verification", "staging")
        ),
        "durable_persistence": phase_seconds.get("persistence", 0.0),
    }
    identity_vectors = [
        {
            key: trial[key]
            for key in (
                "ordinal",
                "configuration_identity",
                "planned_engine_configuration_identity",
                "engine_configuration_identity",
                "planned_execution_identity",
                "execution_identity",
                "trial_cache_key",
            )
        }
        for trial in trial_vector
    ]
    outcome_vectors = [
        {
            key: trial[key]
            for key in (
                "ordinal",
                "status",
                "execution_state",
                "stage",
                "hard_gate_state",
                "ranking_eligible",
                "finalist",
                "parameters",
                "compact_outcome",
                "result_summary",
            )
        }
        for trial in trial_vector
    ]
    artifact_vectors = [
        {
            key: trial[key]
            for key in (
                "ordinal",
                "result_id",
                "result_digest",
                "artifact_id",
                "artifact_digest",
                "artifact_manifest_digest",
                "artifact_byte_length",
            )
        }
        for trial in trial_vector
    ]
    metric_vectors = [
        {
            "ordinal": trial["ordinal"],
            "metrics": (trial.get("result_summary") or {})
            .get("engine", {})
            .get("metrics"),
            "paired_cycles": (trial.get("result_summary") or {}).get("paired_cycles"),
            "terminal_disposal": (trial.get("result_summary") or {}).get(
                "terminal_disposal"
            ),
        }
        for trial in trial_vector
    ]
    staged = job.diagnostics.get("staged_phases", {}).get("BROAD_EXPLORATION", {})
    target = TRIAL_FAMILY_BUDGET_SECONDS[512]
    result = {
        "mode": "baseline",
        "measurement_recovery": {
            "method": "durable SQLite lifecycle, trial/artifact rows, coordinator wall partitions, and persisted process-tree samples",
            "harness_perf_counter_start_finish": "not_persisted; lifecycle duration is used for end-to-end elapsed",
        },
        "source_revision": _git("rev-parse", "HEAD"),
        "source_status": "dirty" if _git("status", "--short") else "clean",
        "capacity_implementation_identity": capacity_implementation_identity(ROOT),
        "dependency_identity": dependency_identity(),
        "workstation_identity": workstation_identity(),
        "workstation": workstation_identity_payload(),
        "python": sys.version,
        "workload_identity": workload_identity,
        "input": workload,
        "search_identity": job.identity.model_dump(mode="json"),
        "build_provenance": job.identity.model_dump(mode="json").get(
            "build_provenance", {}
        ),
        "family_identity": job.identity.family,
        "engine_identity": job.identity.engine_identity,
        "build_identity": job.identity.build_identity,
        "preview_capacity": _capacity_calibration_payload(job),
        "capacity_admission": job.preview.validation_plan.get("capacity_boundary", {}),
        "trial_budget": 512,
        "attempted_canonical_trials": job.attempted_trials,
        "canonical_replays": job.executed_trials,
        "configured_workers": WORKERS,
        "end_to_end_seconds": elapsed,
        "wall_time_target_seconds": target,
        "wall_time_target_status": "MET" if elapsed <= target else "MISSED",
        "wall_time_target_ratio": elapsed / target if target else None,
        "job_creation_seconds": None,
        "process_pool_wall_seconds": staged.get(
            "parallel_batch_wall_seconds", staged.get("coordinator_wall_seconds")
        ),
        "phase_worker_seconds": phase_seconds,
        "normalized_worker_phase_seconds_at_configured_worker_count": normalized_worker_seconds,
        "normalized_worker_phase_shares_of_end_to_end": normalized_shares,
        "phase_attribution": {
            "basis": "sum of per-trial worker phase durations",
            "per_phase_wall_clock": "MEASURED",
            "normalization": "worker-seconds divided by configured worker count; reference only, not phase wall time",
            "process_pool_interval": "inclusive of pool lifecycle, dispatch/wait, worker execution, and result collection",
        },
        "wall_clock_decomposition": wall_decomposition,
        "phase_buckets_worker_seconds": phase_buckets,
        "process_tree_resources": {
            **resources,
            "aggregate_cpu_utilization_percent_of_one_cpu": cpu_percent,
        },
        "pool_diagnostics_by_stage": job.diagnostics.get("staged_phases", {}),
        "cache_diagnostics_by_stage": job.cache_diagnostics,
        "oversized_entry_bypass_measurement": {
            "status": "NOT_APPLICABLE_NO_BYPASS_PATH",
            "count": None,
            "detail": "The bounded research cache has no oversized-entry bypass path or counter; entries are inserted and then subject to ordinary LRU eviction.",
        },
        "disk": {
            "runtime_store_and_artifacts_bytes": runtime_bytes,
            "artifact_payload_bytes": sum(
                int(item["artifact_byte_length"] or 0) for item in trial_vector
            ),
            "result_payload_bytes": sum(
                int(
                    (item.get("result_summary") or {}).get("result_byte_length", 0) or 0
                )
                for item in trial_vector
            ),
        },
        "status_projection": {
            "status": job.status,
            "phase": job.phase,
            "stage": job.stage,
            "winner_eligible": job.winner_eligible,
            "planned_trials": job.planned_trials,
            "attempted_trials": job.attempted_trials,
            "completed_trials": job.completed_trials,
            "rejected_trials": job.rejected_trials,
            "failed_trials": job.failed_trials,
            "invalid_trials": job.invalid_trials,
            "duplicate_trials": job.duplicate_trials,
            "executed_trials": job.executed_trials,
            "reused_trials": job.reused_trials,
            "finalist_ordinals": job.finalist_ordinals,
            "full_status_bytes": full_status_bytes,
            "operator_status_bytes": operator_bytes,
            "artifact_reachability_count": len(reachability),
        },
        "ranking_ordinals": rank_order,
        "trial_fingerprints": {
            "trial_identity_vector_sha256": _json_digest(identity_vectors),
            "trial_outcomes_vector_sha256": _json_digest(outcome_vectors),
            "artifact_manifest_vector_sha256": _json_digest(artifact_vectors),
            "economic_metric_vector_sha256": _json_digest(metric_vectors),
        },
        "trial_identities_and_results": identity_vectors,
        "trial_evidence": trial_vector,
        "phase_totals_microseconds": phase_microseconds,
    }
    source_ticket = json.loads(CAPACITY_JSON.read_text(encoding="utf-8"))
    recorded_workload = (
        source_ticket.get("qualification", {})
        .get("ticket95_requalification", {})
        .get("run", {})
        .get("workload_identity")
    )
    if recorded_workload and recorded_workload != workload_identity:
        raise RuntimeError(
            "reconstructed workload identity does not match the baseline reservation"
        )
    return result


def run_profile(mode: str) -> dict[str, Any]:
    if mode not in {"baseline", "after"}:
        raise ValueError(mode)
    with _ProfileRunDirectory(mode) as temporary:
        root = Path(temporary)
        archive = root / "verified-archive"
        runtime = root / "runtime"
        runtime.mkdir(exist_ok=True)
        database = runtime / "studio.sqlite3"
        _write_fixture_archive(archive, symbols=("SOLEUR",), start=START, end=END)
        _mark_archive_as_verified_monthly(archive)
        project, selection, configuration, benchmark = _make_project_and_inputs(
            archive, database
        )
        request = _search_request(project.revision)
        archive_path = archive / "symbols" / "SOLEUR" / "full.parquet"
        archive_digest = _sha256(archive_path)
        workload = {
            "source": "deterministic synthetic verified parquet archive; not Binance market data",
            "symbol": selection.symbol,
            "interval": selection.interval,
            "bars": BAR_COUNT,
            "start": START.isoformat(),
            "end_exclusive": END.isoformat(),
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "archive_content_sha256": archive_digest,
            "project_identity": project.id,
            "configuration_identity": configuration.configuration_id,
            "benchmark_identity": benchmark.selection_id,
            "request": request.model_dump(mode="json"),
            "workers": WORKERS,
            "canonical_trial_limit": 512,
        }
        workload_identity = content_identity("ticket-95-bounded-workload/v1", workload)
        bootstrap = {
            "workload_identity": workload_identity,
            "mode": mode,
            "boundary": "existing_ticket92_bounded_canonical_search",
        }
        prior_report_identity = _capacity_source_refresh(
            "IN_PROGRESS", run_record=bootstrap
        )
        calibration = load_capacity_calibration(CAPACITY_JSON)
        if calibration.status != "BOUNDED":
            raise RuntimeError(
                "same-boundary capacity report is not admitted after source refresh: "
                + "; ".join(calibration.warnings)
            )
        if not workload_identity:
            raise RuntimeError("workload identity is empty")
        sampler = _WindowsProcessTreeSampler(
            os.getpid(), output_path=root / "process-tree-samples.jsonl"
        )
        sampler.start()
        runtime_bytes_before = _folder_bytes(runtime)
        progress_stop = threading.Event()
        started = time.perf_counter()
        progress_thread = threading.Thread(
            target=_progress_report,
            args=(database, JOB_ID, progress_stop, started),
            name="ticket95-progress",
            daemon=True,
        )
        progress_thread.start()
        try:
            job_creation_started = time.perf_counter()
            with SqliteStudioRunStore(database) as store:
                with patch(
                    "backend.research_search_service.uuid4",
                    return_value=UUID(JOB_ID),
                ):
                    job = research_search_service.create(project.id, request, store)
            job_creation_seconds = time.perf_counter() - job_creation_started
            if job.id != JOB_ID:
                raise RuntimeError("the controlled job identity changed")
            if (
                job.preview.generated_trial_count != 512
                or job.preview.stage_budgets.get("broad_exploration") != 512
                or job.preview.stage_budgets.get("finalist_replay") != 0
                or not job.preview.validation_plan.get("capacity_boundary", {}).get(
                    "admitted", False
                )
                or job.preview.validation_plan.get("capacity_boundary", {}).get(
                    "status"
                )
                != "BOUNDED"
            ):
                raise RuntimeError(
                    "the production plan did not admit the declared exact 512/90-day envelope"
                )
            # Expose a pool startup traceback when Windows refuses process
            # creation; the durable job otherwise stores only the exception
            # class/message and can leave its preclaimed trials resumable.
            from multiprocessing.process import BaseProcess

            original_start = BaseProcess.start

            def traced_start(process: Any, *args: Any, **kwargs: Any) -> Any:
                try:
                    return original_start(process, *args, **kwargs)
                except Exception:
                    traceback.print_exc()
                    raise

            with (
                patch.object(BaseProcess, "start", traced_start),
                patch.dict(os.environ, {WALL_INTERVALS_ENVIRONMENT_VARIABLE: "1"}),
            ):
                execute_research_search_job(
                    job.id,
                    database,
                    archive,
                    workers=WORKERS,
                    diagnostic_mode=False,
                )
            with SqliteStudioRunStore(database) as store:
                final = store.get_research_search_job_status(job.id)
                operator = store.get_research_search_job_operator_status(job.id)
                if final is None or operator is None:
                    raise RuntimeError("durable job status was not persisted")
                if final.status != "COMPLETED":
                    raise RuntimeError(
                        f"production search ended {final.status}: {final.error}"
                    )
                if (
                    final.attempted_trials != 512
                    or final.completed_trials + final.failed_trials != 512
                ):
                    raise RuntimeError(
                        "the admitted run did not reach a terminal outcome for all 512 trials"
                    )
                operator_bytes = len(operator.model_dump_json().encode("utf-8"))
                full_status_bytes = len(final.model_dump_json().encode("utf-8"))
                execution_finished = time.perf_counter()
                job = final
        finally:
            progress_stop.set()
            progress_thread.join(timeout=5)
            resources = sampler.stop()
        elapsed = execution_finished - started
        wall_decomposition = _wall_decomposition(job, started, execution_finished)
        resources["measurement_status"] = (
            "MEASURED"
            if resources["sample_count"] >= 2
            and resources["aggregate_peak_working_set_bytes"] > 0
            else "UNAVAILABLE"
        )
        with SqliteStudioRunStore(database) as store:
            reachability = store.get_research_search_trial_artifact_reachability(JOB_ID)
            trial_vector, phase_worker_microseconds = _trial_evidence(store, job)
        process_cpu_percent = (
            resources["aggregate_process_cpu_seconds"] / elapsed * 100.0
            if elapsed
            else 0.0
        )
        phase_seconds = {
            name: value / 1_000_000 for name, value in phase_worker_microseconds.items()
        }
        normalized_worker_phase_seconds = {
            name: value / WORKERS for name, value in phase_seconds.items()
        }
        normalized_worker_time_shares = {
            name: (seconds / elapsed if elapsed else 0.0)
            for name, seconds in normalized_worker_phase_seconds.items()
        }
        phase_buckets = {
            "preparation": phase_seconds.get("data_preparation", 0.0),
            "canonical_replay": phase_seconds.get("canonical_replay", 0.0),
            "evidence_and_gates": sum(
                phase_seconds.get(name, 0.0)
                for name in ("evidence_construction", "hard_gate_evaluation")
            ),
            "artifact_construction_sealing": sum(
                phase_seconds.get(name, 0.0)
                for name in (
                    "artifact_encoding_compression",
                    "verification",
                    "staging",
                )
            ),
            "durable_persistence": phase_seconds.get("persistence", 0.0),
        }
        runtime_bytes = max(_folder_bytes(runtime) - runtime_bytes_before, 0)
        aggregate_artifact_bytes = sum(
            int(item["artifact_byte_length"] or 0) for item in trial_vector
        )
        aggregate_result_bytes = sum(
            int(item["result_summary"].get("result_byte_length", 0) or 0)
            for item in trial_vector
        )
        with SqliteStudioRunStore(database) as store:
            recovered_job = store.get_research_search_job_status(JOB_ID)
        assert recovered_job is not None
        rank_order = [
            trial.ordinal for trial in rank_search_trials(recovered_job.trials)
        ]
        identity_vectors = [
            {
                key: trial[key]
                for key in (
                    "ordinal",
                    "configuration_identity",
                    "planned_engine_configuration_identity",
                    "engine_configuration_identity",
                    "planned_execution_identity",
                    "execution_identity",
                    "trial_cache_key",
                )
            }
            for trial in trial_vector
        ]
        outcome_vectors = [
            {
                key: trial[key]
                for key in (
                    "ordinal",
                    "status",
                    "execution_state",
                    "stage",
                    "hard_gate_state",
                    "ranking_eligible",
                    "finalist",
                    "parameters",
                    "compact_outcome",
                    "result_summary",
                )
            }
            for trial in trial_vector
        ]
        artifact_manifest_vectors = [
            {
                key: trial[key]
                for key in (
                    "ordinal",
                    "result_id",
                    "result_digest",
                    "artifact_id",
                    "artifact_digest",
                    "artifact_manifest_digest",
                    "artifact_byte_length",
                )
            }
            for trial in trial_vector
        ]
        metric_vectors = [
            {
                "ordinal": trial["ordinal"],
                "metrics": (trial.get("result_summary") or {})
                .get("engine", {})
                .get("metrics"),
                "paired_cycles": (trial.get("result_summary") or {}).get(
                    "paired_cycles"
                ),
                "terminal_disposal": (trial.get("result_summary") or {}).get(
                    "terminal_disposal"
                ),
            }
            for trial in trial_vector
        ]
        result = {
            "mode": mode,
            "source_revision": _git("rev-parse", "HEAD"),
            "source_status": "dirty" if _git("status", "--short") else "clean",
            "capacity_implementation_identity": capacity_implementation_identity(ROOT),
            "dependency_identity": dependency_identity(),
            "workstation_identity": workstation_identity(),
            "workstation": workstation_identity_payload(),
            "python": sys.version,
            "workload_identity": workload_identity,
            "input": workload,
            "search_identity": job.identity.model_dump(mode="json"),
            "build_provenance": job.identity.model_dump(mode="json").get(
                "build_provenance", {}
            ),
            "family_identity": job.identity.family,
            "engine_identity": job.identity.engine_identity,
            "build_identity": job.identity.build_identity,
            "preview_capacity": _capacity_calibration_payload(job),
            "capacity_admission": job.preview.validation_plan.get(
                "capacity_boundary", {}
            ),
            "trial_budget": 512,
            "attempted_canonical_trials": job.attempted_trials,
            "canonical_replays": job.executed_trials,
            "configured_workers": WORKERS,
            "end_to_end_seconds": elapsed,
            "wall_time_target_seconds": TRIAL_FAMILY_BUDGET_SECONDS[512],
            "wall_time_target_status": (
                "MET" if elapsed <= TRIAL_FAMILY_BUDGET_SECONDS[512] else "MISSED"
            ),
            "wall_time_target_ratio": (
                elapsed / TRIAL_FAMILY_BUDGET_SECONDS[512]
                if TRIAL_FAMILY_BUDGET_SECONDS[512]
                else None
            ),
            "job_creation_seconds": job_creation_seconds,
            "process_pool_wall_seconds": job.diagnostics.get("staged_phases", {})
            .get("BROAD_EXPLORATION", {})
            .get(
                "parallel_batch_wall_seconds",
                job.diagnostics.get("staged_phases", {})
                .get("BROAD_EXPLORATION", {})
                .get("coordinator_wall_seconds"),
            ),
            "phase_worker_seconds": phase_seconds,
            "normalized_worker_phase_seconds_at_configured_worker_count": normalized_worker_phase_seconds,
            "normalized_worker_phase_shares_of_end_to_end": normalized_worker_time_shares,
            "phase_attribution": {
                "basis": "sum of per-trial worker phase durations",
                "per_phase_wall_clock": (
                    "MEASURED"
                    if wall_decomposition.get("measurement_status") == "MEASURED"
                    else "NOT_MEASURED"
                ),
                "normalization": "worker-seconds divided by configured worker count; reference only, not phase wall time",
                "process_pool_interval": "inclusive of pool lifecycle, dispatch/wait, worker execution, and result collection",
            },
            "wall_clock_decomposition": wall_decomposition,
            "phase_buckets_worker_seconds": phase_buckets,
            "process_tree_resources": {
                **resources,
                "aggregate_cpu_utilization_percent_of_one_cpu": process_cpu_percent,
            },
            "pool_diagnostics_by_stage": job.diagnostics.get("staged_phases", {}),
            "cache_diagnostics_by_stage": job.cache_diagnostics,
            "oversized_entry_bypass_measurement": {
                "status": "NOT_APPLICABLE_NO_BYPASS_PATH",
                "count": None,
                "detail": "The bounded research cache has no oversized-entry bypass path or counter; entries are inserted and then subject to ordinary LRU eviction.",
            },
            "disk": {
                "runtime_store_and_artifacts_bytes": runtime_bytes,
                "artifact_payload_bytes": aggregate_artifact_bytes,
                "result_payload_bytes": aggregate_result_bytes,
            },
            "status_projection": {
                "status": job.status,
                "phase": job.phase,
                "stage": job.stage,
                "winner_eligible": job.winner_eligible,
                "planned_trials": job.planned_trials,
                "attempted_trials": job.attempted_trials,
                "completed_trials": job.completed_trials,
                "rejected_trials": job.rejected_trials,
                "failed_trials": job.failed_trials,
                "invalid_trials": job.invalid_trials,
                "duplicate_trials": job.duplicate_trials,
                "executed_trials": job.executed_trials,
                "reused_trials": job.reused_trials,
                "finalist_ordinals": job.finalist_ordinals,
                "full_status_bytes": full_status_bytes,
                "operator_status_bytes": operator_bytes,
                "artifact_reachability_count": len(reachability),
            },
            "ranking_ordinals": rank_order,
            "trial_fingerprints": {
                "trial_identity_vector_sha256": _json_digest(identity_vectors),
                "trial_outcomes_vector_sha256": _json_digest(outcome_vectors),
                "artifact_manifest_vector_sha256": _json_digest(
                    artifact_manifest_vectors
                ),
                "economic_metric_vector_sha256": _json_digest(metric_vectors),
            },
            "trial_identities_and_results": identity_vectors,
            "trial_evidence": trial_vector,
            "phase_totals_microseconds": phase_worker_microseconds,
            "capacity_report_before_refresh_identity": prior_report_identity,
        }
        _capacity_record = {
            "workload_identity": workload_identity,
            "mode": mode,
            "status": job.status,
            "end_to_end_seconds": elapsed,
            "canonical_replays": job.executed_trials,
            "attempted_trials": job.attempted_trials,
            "completed_trials": job.completed_trials,
            "failed_trials": job.failed_trials,
            "aggregate_memory_measurement_status": resources["measurement_status"],
            "phase_wall_attribution_status": result["phase_attribution"][
                "per_phase_wall_clock"
            ],
            "configured_workers": WORKERS,
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "profile_report": REPORT_MARKDOWN.name,
        }
        _mark_capacity_requalified(_capacity_record)
        return result


def _render_report(payload: dict[str, Any]) -> str:
    runs = payload.get("runs", {})
    baseline = runs.get("baseline", {})
    after = runs.get("after")
    baseline_status = baseline.get("status_projection", {})
    resources = baseline.get("process_tree_resources", {})
    aggregate_rss = resources.get("aggregate_peak_working_set_bytes")
    aggregate_rss_text = (
        "unavailable"
        if not isinstance(aggregate_rss, int) or aggregate_rss <= 0
        else f"{aggregate_rss} B"
    )
    baseline_cpu = resources.get("aggregate_cpu_utilization_percent_of_one_cpu")
    baseline_cpu_text = (
        "unavailable" if baseline_cpu is None else f"{baseline_cpu:.3f}% of one CPU"
    )
    after_resources = {} if after is None else after.get("process_tree_resources", {})
    after_rss = after_resources.get("aggregate_peak_working_set_bytes")
    after_rss_text = (
        "not run"
        if after is None
        else (
            "unavailable"
            if not isinstance(after_rss, int) or after_rss <= 0
            else f"{after_rss} B"
        )
    )
    after_cpu = after_resources.get("aggregate_cpu_utilization_percent_of_one_cpu")
    after_cpu_text = (
        "not run"
        if after is None
        else ("unavailable" if after_cpu is None else f"{after_cpu:.3f}% of one CPU")
    )
    after_elapsed_text = (
        "not run"
        if after is None
        else f"{after.get('end_to_end_seconds', 'not measured')} s"
    )
    comparison = payload.get("comparison", {})
    wall_reduction = comparison.get("end_to_end_wall_reduction_fraction")
    wall_reduction_text = (
        "not compared"
        if not isinstance(wall_reduction, (int, float))
        else f"{wall_reduction * 100:.3f}% faster"
    )
    after_target_ratio = None if after is None else after.get("wall_time_target_ratio")
    after_target_ratio_text = (
        "not run"
        if after is None
        else (
            "not recorded"
            if not isinstance(after_target_ratio, (int, float))
            else f"{after_target_ratio:.3f}x"
        )
    )
    after_trial_text = (
        "not run"
        if after is None
        else (
            f"{after.get('status_projection', {}).get('completed_trials', 'not measured')} / "
            f"{after.get('status_projection', {}).get('failed_trials', 'not measured')} of "
            f"{after.get('status_projection', {}).get('planned_trials', 'not measured')}"
        )
    )
    after_disk_text = (
        "not run"
        if after is None
        else f"{after.get('disk', {}).get('runtime_store_and_artifacts_bytes', 'not measured')} B"
    )
    after_status_text = (
        "not run"
        if after is None
        else after.get("status_projection", {}).get("status", "not measured")
    )
    after_pool_text = (
        "not run"
        if after is None
        else f"{after.get('process_pool_wall_seconds', 'not measured')} s"
    )
    target_ratio = baseline.get("wall_time_target_ratio")
    target_ratio_text = (
        f"{target_ratio:.3f}x"
        if isinstance(target_ratio, (int, float))
        else "not recorded"
    )
    economic_metric_digest = baseline.get("trial_fingerprints", {}).get(
        "economic_metric_vector_sha256"
    )
    economic_metric_digest_text = (
        economic_metric_digest
        if isinstance(economic_metric_digest, str) and economic_metric_digest
        else "not recovered from the archived baseline report"
    )
    lines = [
        "# Ticket 95 — Profile and reduce bounded-search waste",
        "",
        f"- Status: **{payload.get('decision', 'MEASUREMENT_PENDING')}**",
        f"- Feature branch: `{payload.get('branch', 'codex/ticket-95-bounded-search-profile')}`",
        f"- Ticket 94 integration base: `{payload.get('integration_base', 'codex/regime-aware-research-studio-migration')}`",
        f"- Workload: `{baseline.get('workload_identity', 'pending')}`",
        "- Source data: deterministic verified synthetic SOLEUR 1-minute archive, 90 days; not Binance data.",
        "- Boundary: 512 canonical trials, 129,600 bars, eight workers, one heavy job; no refinement or finalist replays. The 10,000-trial canonical class remains **UNQUALIFIED**.",
        "",
        "Capacity evidence is not profitability evidence and does not grant Paper, Testnet, live, or real-funds authority.",
        "",
        "## Controlled measurements",
        "",
        "| Measure | Baseline | After |",
        "| --- | ---: | ---: |",
        f"| End-to-end wall time | {baseline.get('end_to_end_seconds', 'not measured')} s | {after_elapsed_text} |",
        f"| End-to-end wall-time reduction | — | {wall_reduction_text} |",
        f"| 900-second target ratio | {target_ratio_text} | {after_target_ratio_text} |",
        f"| Canonical trials completed / failed | {baseline_status.get('completed_trials', 'not measured')} / {baseline_status.get('failed_trials', 'not measured')} of {baseline_status.get('planned_trials', 'not measured')} | {after_trial_text} |",
        f"| Aggregate peak process-tree RSS | {aggregate_rss_text} | {after_rss_text} |",
        f"| Aggregate process CPU | {baseline_cpu_text} | {after_cpu_text} |",
        f"| Runtime store and artifacts | {baseline.get('disk', {}).get('runtime_store_and_artifacts_bytes', 'not measured')} B | {after_disk_text} |",
        f"| Durable terminal status | {baseline.get('status_projection', {}).get('status', 'not measured')} | {after_status_text} |",
        f"| Inclusive process-pool wall interval | {baseline.get('process_pool_wall_seconds', 'not measured')} s | {after_pool_text} |",
        "",
        "Per-trial phase durations below are accumulated worker-seconds. Dividing by the configured worker count is a normalized reference, not a phase wall measurement or a conservative bound. The total process-pool interval includes pool lifecycle, dispatch/wait, worker execution, and result collection; the separate exclusive pool categories use coordinator perf-counter intervals and do not overlap one another. When worker replay overlaps coordinator activity, category priority assigns that instant to one owner; these values are attribution only and do not identify causal or removable wall cost.",
        "",
        "## Phase attribution",
        "",
        "| Phase | Baseline worker-seconds | Worker-seconds / configured workers (reference only) | Normalized reference / end-to-end wall |",
        "| --- | ---: | ---: | ---: |",
    ]
    for phase, seconds in baseline.get("phase_buckets_worker_seconds", {}).items():
        lines.append(
            f"| {phase} | {seconds:.3f} | {baseline.get('normalized_worker_phase_seconds_at_configured_worker_count', {}).get(phase, seconds / WORKERS):.3f} s | {100 * baseline.get('normalized_worker_phase_shares_of_end_to_end', {}).get(phase, 0.0):.3f}% |"
        )
    decomposition = baseline.get("wall_clock_decomposition", {})
    if decomposition.get("measurement_status") in {
        "MEASURED",
        "MEASURED_RECOVERED_LIFECYCLE",
    }:
        end_to_end = decomposition["end_to_end_seconds"]
        lines.extend(
            [
                "",
                "## Exclusive wall-clock decomposition (coordinator perf-counter)",
                "",
                "| Part | Wall seconds | Share of end-to-end |",
                "| --- | ---: | ---: |",
            ]
        )
        exclusive = decomposition["exclusive_seconds"]
        exclusive_names = (
            ("outside_process_pool", "process_pool_window")
            if "outside_process_pool" in exclusive
            else (
                "preparation_before_pool",
                "process_pool_window",
                "post_pool_finalization",
            )
        )
        for name in exclusive_names:
            lines.append(
                f"| {name} | {exclusive[name]:.3f} | {100 * exclusive[name] / end_to_end:.3f}% |"
            )
        for name, seconds in decomposition["process_pool_partition_seconds"].items():
            lines.append(
                f"| pool: {name} | {seconds:.3f} | {100 * seconds / end_to_end:.3f}% |"
            )
        lines.append(
            f"| sum of parts | {exclusive['sum']:.3f} | {100 * exclusive['sum'] / end_to_end:.3f}% |"
        )
    else:
        lines.extend(
            [
                "",
                "## Exclusive wall-clock decomposition",
                "",
                f"- Not measured: {decomposition.get('reason', 'no decomposition recorded')}.",
            ]
        )
    lines.extend(
        [
            "",
            "## Decision",
            "",
            f"- Declared 512-trial target: {baseline.get('wall_time_target_seconds', 'not recorded')} s; result `{baseline.get('wall_time_target_status', 'not recorded')}` ({target_ratio_text}).",
            "",
            *(
                [
                    f"- Selected component: `{payload['selected_component']}`.",
                    f"- Selection evidence: `{payload.get('selection_evidence', {}).get('baseline_wall_seconds', 'not recorded')}` s of coordinator wall time (`{payload.get('selection_evidence', {}).get('baseline_end_to_end_share_percent', 'not recorded')}%` of baseline end-to-end) was attributed to `{payload.get('selection_evidence', {}).get('measured_category', 'not recorded')}`.",
                    f"- That category measured `{comparison.get('baseline_selected_component_wall_seconds', 'not recorded')}` s before and `{comparison.get('after_selected_component_wall_seconds', 'not recorded')}` s after.",
                ]
                if payload.get("selected_component")
                else []
            ),
            "",
            payload.get("decision_rationale", "Decision pending baseline profile."),
            "",
            "## Identity and evidence comparison",
            "",
            f"- Baseline source revision / tree identity: `{baseline.get('source_revision', 'pending')}` / `{baseline.get('build_provenance', {}).get('source_tree_identity', 'pending')}`",
            f"- After source revision / tree identity: `{(after or {}).get('source_revision', 'not run')}` / `{(after or {}).get('build_provenance', {}).get('source_tree_identity', 'not run')}`",
            f"- Baseline source-scope identity: `{baseline.get('capacity_implementation_identity', 'pending')}`",
            f"- Baseline dependency / build identity: `{baseline.get('dependency_identity', 'pending')}` / `{baseline.get('build_provenance', {}).get('build_identity', baseline.get('build_identity', 'pending'))}`",
            f"- Baseline workstation identity: `{baseline.get('workstation_identity', 'pending')}`",
            f"- Dataset / range identity: `{baseline.get('input', {}).get('dataset_identity', 'pending')}` / `{baseline.get('input', {}).get('range_identity', 'pending')}`",
            f"- Input workload identity: `{baseline.get('workload_identity', 'pending')}`",
            f"- Raw family identity (baseline / after): `{baseline.get('family_identity', 'pending')}` / `{(after or {}).get('family_identity', 'not run')}`",
            f"- Baseline trial identity / outcome / artifact-manifest vector digests: `{baseline.get('trial_fingerprints', {}).get('trial_identity_vector_sha256', 'pending')}` / `{baseline.get('trial_fingerprints', {}).get('trial_outcomes_vector_sha256', 'pending')}` / `{baseline.get('trial_fingerprints', {}).get('artifact_manifest_vector_sha256', 'pending')}`",
            f"- Baseline economic metric / artifact-manifest vector digests: `{economic_metric_digest_text}` / `{baseline.get('trial_fingerprints', {}).get('artifact_manifest_vector_sha256', 'pending')}`",
            f"- Before/after equivalence: `{payload.get('equivalence', 'pending')}`",
            f"- Same build-independent workload and search definition: `{comparison.get('same_build_independent_workload_and_search_definition', 'not compared')}`",
            f"- Same workstation and dependency identities: `{comparison.get('same_workstation_identity', 'not compared')}` / `{comparison.get('same_dependency_identity', 'not compared')}`",
            f"- Same per-trial input and execution identities: `{comparison.get('same_per_trial_input_and_execution_identities', 'not compared')}`",
            f"- Same normalized evidence across all seven artifact sections: `{comparison.get('same_normalized_all_section_evidence', 'not compared')}`",
            f"- Same gates, ranking, terminal state, and durable counters: `{comparison.get('same_gates_ranking_terminal_state_and_counters', 'not compared')}`",
            f"- Raw family identity equal: `{comparison.get('raw_family_identity_identical', 'not compared')}`; raw result/artifact digests equal: `{comparison.get('raw_result_and_artifact_digests_identical', 'not compared')}`.",
            f"- Sections with changed raw digests: `{', '.join(comparison.get('raw_artifact_sections_with_changed_digests', [])) or 'none'}`. Raw source/build, result, and artifact hashes remain recorded as provenance.",
            "- Normalized evidence comparison removes source/build provenance and only the generated synthetic snapshot manifest hash and retrieval timestamp. It retains dataset/content, range, configuration, execution, economic metrics, ledger evidence, gates, and ranking.",
            "- Baseline phase totals, per-stage cache/pool facts, durable counters, result/artifact fingerprints, gate state, and workload identities are recorded in the adjacent JSON report.",
            "",
            "## Warnings and limits",
            "",
            "- Both measured runs captured detailed wall intervals. In the committed implementation this capture is opt-in through `GRIDLAB_TICKET95_RECORD_WALL_INTERVALS=1`; ordinary searches default to no interval collection. The reported measurements include the same profiling overhead in both runs.",
            *[
                f"- Baseline process-tree sampler warning: {warning}"
                for warning in resources.get("warning_messages", [])
            ],
            *(
                [
                    "- Aggregate process-tree RSS was not captured; the pool-level `memory_high_water_bytes` field is a maximum single-process peak and is not an aggregate substitute."
                ]
                if resources.get("measurement_status") != "MEASURED"
                else []
            ),
            *(
                [
                    f"- Baseline terminal outcome: {baseline_status.get('completed_trials', 0)} completed and {baseline_status.get('failed_trials', 0)} failed of {baseline_status.get('planned_trials', 0)} planned. The comparison is not eligible because the baseline was incomplete."
                ]
                if baseline_status.get("failed_trials", 0) > 0
                else []
            ),
            *[f"- {warning}" for warning in payload.get("warnings", [])],
            *[f"- {warning}" for warning in baseline.get("warnings", [])],
            *(
                [
                    "- End-to-end elapsed and time outside the pool were recovered from durable job lifecycle timestamps because the harness perf-counter start and finish values were not persisted. The exclusive process-pool partition itself uses persisted coordinator perf-counter intervals."
                ]
                if baseline.get("measurement_recovery")
                else []
            ),
            "- Dataset is deterministic synthetic fixture data; no market-performance conclusion follows.",
            *(
                [
                    "- No final comparison has been run yet; component selection and the after-run are pending."
                ]
                if after is None
                else []
            ),
            "- Phase worker-time totals overlap across workers; normalized values are attribution references only and cannot be subtracted from end-to-end wall time to infer a missing component.",
            "- Full 10,000 canonical trial replay remains unqualified.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("baseline", "after", "close", "recover"))
    parser.add_argument("--decision", default="")
    parser.add_argument("--component", default="")
    parser.add_argument("--profile-dir", type=Path)
    parser.add_argument(
        "--recovered-mode", choices=("baseline", "after"), default="baseline"
    )
    args = parser.parse_args()
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    recovered_result: dict[str, Any] | None = None
    if args.mode == "recover" and args.recovered_mode == "baseline":
        if args.profile_dir is None:
            raise SystemExit("recover mode requires --profile-dir")
        result = recover_existing_baseline(args.profile_dir)
        report = {
            "schema_version": "ticket-95-bounded-search-profile/v1",
            "decision": "MEASUREMENT_COMPLETE_SELECTION_PENDING",
            "decision_rationale": (
                "The completed durable 512-trial run and its persisted coordinator "
                "wall partitions were recovered. Review the largest measured "
                "avoidable component before selecting one optimization."
            ),
            "equivalence": "not_applicable_before_comparison",
            "branch": _git("branch", "--show-current"),
            "integration_base": "codex/regime-aware-research-studio-migration",
            "runs": {"baseline": result},
        }
        run_record = {
            "workload_identity": result["workload_identity"],
            "mode": "baseline",
            "status": result["status_projection"]["status"],
            "end_to_end_seconds": result["end_to_end_seconds"],
            "canonical_replays": result["canonical_replays"],
            "attempted_trials": result["attempted_canonical_trials"],
            "completed_trials": result["status_projection"]["completed_trials"],
            "failed_trials": result["status_projection"]["failed_trials"],
            "aggregate_memory_measurement_status": result["process_tree_resources"][
                "measurement_status"
            ],
            "phase_wall_attribution_status": result["phase_attribution"][
                "per_phase_wall_clock"
            ],
            "configured_workers": result["configured_workers"],
            "wall_time_target_seconds": result["wall_time_target_seconds"],
            "wall_time_target_status": result["wall_time_target_status"],
            "wall_time_target_ratio": result["wall_time_target_ratio"],
            "dataset_identity": result["input"]["dataset_identity"],
            "range_identity": result["input"]["range_identity"],
            "source_revision": result["source_revision"],
            "capacity_implementation_identity": result[
                "capacity_implementation_identity"
            ],
            "dependency_identity": result["dependency_identity"],
            "decision": report["decision"],
            "selected_component": None,
            "comparison_status": "NOT_RUN_PENDING_COMPONENT_SELECTION",
            "profile_report": REPORT_MARKDOWN.name,
        }
        _mark_capacity_requalified(run_record)
        REPORT_JSON.write_text(
            json.dumps(report, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        REPORT_MARKDOWN.write_text(_render_report(report), encoding="utf-8")
        print(
            json.dumps(
                {
                    "mode": "recover",
                    "status": result["status_projection"]["status"],
                    "workload_identity": result["workload_identity"],
                    "end_to_end_seconds": result["end_to_end_seconds"],
                    "process_pool_wall_seconds": result["process_pool_wall_seconds"],
                    "report": str(REPORT_MARKDOWN),
                },
                indent=2,
                sort_keys=True,
            ),
            flush=True,
        )
        return
    if args.mode == "recover":
        if args.profile_dir is None:
            raise SystemExit("recover mode requires --profile-dir")
        recovered_result = recover_existing_baseline(args.profile_dir)
        recovered_result["mode"] = "after"
        args.mode = "after"
    if args.mode == "close":
        report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
        report["decision"] = "MEASUREMENT_INCOMPLETE"
        report["selected_component"] = None
        report["decision_rationale"] = args.decision or (
            "The recovered 512-trial baseline records end-to-end wall time and "
            "worker-time phase totals, but not per-phase wall boundaries. It "
            "cannot identify or rule out an avoidable component at the 10% "
            "threshold, so no optimization or final comparison is justified; "
            "Ticket 95 remains incomplete."
        )
        report["equivalence"] = "not_established_no_after_run"
        report["comparison"] = {
            "status": "NOT_RUN_INSUFFICIENT_PHASE_WALL_ATTRIBUTION",
            "reason": "Per-phase wall boundaries were not measured, so no qualifying optimization can be selected or excluded.",
        }
        baseline = report.get("runs", {}).get("baseline")
        if baseline is None:
            raise RuntimeError("cannot close Ticket 95 without a recovered baseline")
        trial_evidence = baseline.get("trial_evidence")
        fingerprints = baseline.setdefault("trial_fingerprints", {})
        if isinstance(trial_evidence, list) and trial_evidence:
            metric_vectors = [
                {
                    "ordinal": trial["ordinal"],
                    "metrics": (trial.get("result_summary") or {})
                    .get("engine", {})
                    .get("metrics"),
                    "paired_cycles": (trial.get("result_summary") or {}).get(
                        "paired_cycles"
                    ),
                    "terminal_disposal": (trial.get("result_summary") or {}).get(
                        "terminal_disposal"
                    ),
                }
                for trial in trial_evidence
            ]
            fingerprints["economic_metric_vector_sha256"] = _json_digest(metric_vectors)
            fingerprints.pop("economic_metric_vector_status", None)
        else:
            fingerprints["economic_metric_vector_sha256"] = None
            fingerprints["economic_metric_vector_status"] = "NOT_RECOVERED"
            warning = (
                "The archived baseline profile does not retain per-trial metric "
                "vectors, so a separate economic-metric digest cannot be "
                "reconstructed; only the stored outcome and artifact-manifest "
                "fingerprints are available."
            )
            report_warnings = report.setdefault("warnings", [])
            if warning not in report_warnings:
                report_warnings.append(warning)
        run_record = {
            "workload_identity": baseline.get("workload_identity"),
            "mode": baseline.get("mode", "baseline"),
            "status": baseline.get("status_projection", {}).get("status"),
            "end_to_end_seconds": baseline.get("end_to_end_seconds"),
            "canonical_replays": baseline.get("canonical_replays"),
            "attempted_trials": baseline.get("attempted_canonical_trials"),
            "completed_trials": baseline.get("status_projection", {}).get(
                "completed_trials"
            ),
            "failed_trials": baseline.get("status_projection", {}).get("failed_trials"),
            "aggregate_memory_measurement_status": baseline.get(
                "process_tree_resources", {}
            ).get("measurement_status"),
            "phase_wall_attribution_status": baseline.get("phase_attribution", {}).get(
                "per_phase_wall_clock"
            ),
            "configured_workers": baseline.get("configured_workers"),
            "wall_time_target_seconds": TRIAL_FAMILY_BUDGET_SECONDS[512],
            "wall_time_target_status": baseline.get("wall_time_target_status"),
            "wall_time_target_ratio": baseline.get("wall_time_target_ratio"),
            "dataset_identity": baseline.get("input", {}).get("dataset_identity"),
            "range_identity": baseline.get("input", {}).get("range_identity"),
            "source_revision": baseline.get("source_revision"),
            "capacity_implementation_identity": baseline.get(
                "capacity_implementation_identity"
            ),
            "dependency_identity": baseline.get("dependency_identity"),
            "decision": report["decision"],
            "selected_component": None,
            "comparison_status": "NOT_RUN_INSUFFICIENT_PHASE_WALL_ATTRIBUTION",
            "profile_report": REPORT_MARKDOWN.name,
        }
        _mark_capacity_requalified(run_record)
        REPORT_JSON.write_text(
            json.dumps(report, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        REPORT_MARKDOWN.write_text(_render_report(report), encoding="utf-8")
        print(
            json.dumps(
                {"decision": report["decision"], "report": str(REPORT_MARKDOWN)},
                indent=2,
            )
        )
        return
    result = (
        recovered_result if recovered_result is not None else run_profile(args.mode)
    )
    if args.mode == "baseline":
        report = {
            "schema_version": "ticket-95-bounded-search-profile/v1",
            "decision": "MEASUREMENT_COMPLETE_SELECTION_PENDING",
            "decision_rationale": "Baseline captured; bottleneck selection pending review of measured phase costs.",
            "equivalence": "not_applicable_before_comparison",
            "branch": _git("branch", "--show-current"),
            "integration_base": "codex/regime-aware-research-studio-migration",
            "runs": {"baseline": result},
        }
    else:
        report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
        report.setdefault("runs", {})["after"] = result
        runs = cast(dict[str, dict[str, Any]], report["runs"])
        baseline = runs["baseline"]
        before_trials = baseline["trial_evidence"]
        after_trials = result["trial_evidence"]
        same_inputs = (
            baseline["workload_identity"] == result["workload_identity"]
            and baseline["input"] == result["input"]
            and _build_independent_search_identity(baseline["search_identity"])
            == _build_independent_search_identity(result["search_identity"])
        )
        same_trial_identities = _trial_execution_identities(
            baseline["trial_evidence"]
        ) == _trial_execution_identities(result["trial_evidence"])
        same_economic_evidence = _same_normalized_artifact_evidence(
            before_trials, after_trials
        )
        same_economic_overview_evidence = [
            item["economic_overview_evidence_digest_excluding_build_provenance"]
            for item in before_trials
        ] == [
            item["economic_overview_evidence_digest_excluding_build_provenance"]
            for item in after_trials
        ]
        same_result_artifact_digests = all(
            left["result_digest"] == right["result_digest"]
            and left["artifact_digest"] == right["artifact_digest"]
            for left, right in zip(before_trials, after_trials)
        ) and len(before_trials) == len(after_trials)
        same_raw_family_identity = (
            baseline["family_identity"] == result["family_identity"]
        )
        same_workstation_identity = (
            baseline["workstation_identity"] == result["workstation_identity"]
        )
        same_dependency_identity = (
            baseline["dependency_identity"] == result["dependency_identity"]
        )
        same_durable_counters_and_terminal_state = (
            [
                (
                    item["ordinal"],
                    item["hard_gate_state"],
                    item["ranking_eligible"],
                    item["finalist"],
                    item["status"],
                )
                for item in before_trials
            ]
            == [
                (
                    item["ordinal"],
                    item["hard_gate_state"],
                    item["ranking_eligible"],
                    item["finalist"],
                    item["status"],
                )
                for item in after_trials
            ]
            and baseline["ranking_ordinals"] == result["ranking_ordinals"]
            and {
                key: value
                for key, value in baseline["status_projection"].items()
                if not key.endswith("_bytes") and key != "artifact_reachability_count"
            }
            == {
                key: value
                for key, value in result["status_projection"].items()
                if not key.endswith("_bytes") and key != "artifact_reachability_count"
            }
        )
        reduction = (
            baseline["end_to_end_seconds"] - result["end_to_end_seconds"]
        ) / baseline["end_to_end_seconds"]
        memory_ratio = result["process_tree_resources"][
            "aggregate_peak_working_set_bytes"
        ] / max(
            baseline["process_tree_resources"]["aggregate_peak_working_set_bytes"], 1
        )
        disk_ratio = result["disk"]["runtime_store_and_artifacts_bytes"] / max(
            baseline["disk"]["runtime_store_and_artifacts_bytes"], 1
        )
        selected_category = (
            "cancellation_status_polling"
            if args.component == "durable cancellation-status polling (250 ms interval)"
            else None
        )
        before_component_seconds = (
            None
            if selected_category is None
            else baseline["wall_clock_decomposition"][
                "process_pool_partition_seconds"
            ].get(selected_category)
        )
        after_component_seconds = (
            None
            if selected_category is None
            else result["wall_clock_decomposition"][
                "process_pool_partition_seconds"
            ].get(selected_category)
        )
        report["selected_component"] = args.component
        if args.component == "durable cancellation-status polling (250 ms interval)":
            measured_seconds = baseline["wall_clock_decomposition"][
                "process_pool_partition_raw_seconds"
            ]["coordinator_control"]
            report["selection_evidence"] = {
                "measured_category": "coordinator_control",
                "baseline_wall_seconds": measured_seconds,
                "baseline_end_to_end_share_percent": (
                    measured_seconds / baseline["end_to_end_seconds"] * 100
                ),
                "reason": "The durable job status read ran once per 50 ms pool loop and was the largest individually measured coordinator cost.",
            }
        report["comparison"] = {
            "same_build_independent_workload_and_search_definition": same_inputs,
            "same_workstation_identity": same_workstation_identity,
            "same_dependency_identity": same_dependency_identity,
            "same_per_trial_input_and_execution_identities": same_trial_identities,
            "same_normalized_all_section_evidence": same_economic_evidence,
            "same_economic_overview_evidence_excluding_build_provenance": same_economic_overview_evidence,
            "raw_family_identity_identical": same_raw_family_identity,
            "raw_result_and_artifact_digests_identical": same_result_artifact_digests,
            "raw_artifact_sections_with_changed_digests": _changed_raw_artifact_sections(
                before_trials, after_trials
            ),
            "same_gates_ranking_terminal_state_and_counters": same_durable_counters_and_terminal_state,
            "baseline_selected_component_wall_seconds": before_component_seconds,
            "after_selected_component_wall_seconds": after_component_seconds,
            "end_to_end_wall_reduction_fraction": reduction,
            "aggregate_peak_memory_ratio": memory_ratio,
            "durable_bytes_ratio": disk_ratio,
        }
        equivalent = all(
            (
                same_inputs,
                same_workstation_identity,
                same_dependency_identity,
                same_trial_identities,
                same_economic_evidence,
                same_durable_counters_and_terminal_state,
            )
        )
        retained = (
            equivalent
            and reduction >= 0.10
            and memory_ratio <= 1.10
            and disk_ratio <= 1.10
        )
        report["decision"] = (
            "OPTIMIZATION_RETAINED" if retained else "OPTIMIZATION_REJECTED"
        )
        report["equivalence"] = "pass" if equivalent else "fail"
        if retained:
            report["decision_rationale"] = (
                f"Single measured component `{args.component}` was retained: "
                "build-independent inputs, per-trial execution identities, all "
                "normalized artifact evidence sections, and durable outcomes "
                "match; end-to-end time improved by at least 10%; memory and "
                "durable-byte guardrails passed. Raw family, result, and artifact "
                "hashes remain recorded and differ where they bind source/build "
                "provenance or generated fixture snapshot metadata."
            )
        else:
            report["decision_rationale"] = (
                f"Single candidate `{args.component}` was not retained: "
                "build-independent inputs, normalized economic/evidence outputs, "
                "lifecycle outcomes, the 10% wall-time improvement, or the 10% "
                "resource guard did not pass."
            )
    REPORT_JSON.write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    REPORT_MARKDOWN.write_text(_render_report(report), encoding="utf-8")
    if args.mode == "after":
        runs = cast(dict[str, dict[str, Any]], report["runs"])
        baseline = runs["baseline"]
        comparison = report.get("comparison", {})
        decision = report.get("decision")
        capacity_decision = (
            "RESOLVED_WITHOUT_OPTIMIZATION"
            if decision == "OPTIMIZATION_REJECTED"
            else decision
        )
        _mark_capacity_requalified(
            {
                "workload_identity": result["workload_identity"],
                "mode": "after",
                "status": result["status_projection"]["status"],
                "end_to_end_seconds": result["end_to_end_seconds"],
                "baseline_end_to_end_seconds": baseline["end_to_end_seconds"],
                "canonical_replays": result["canonical_replays"],
                "attempted_trials": result["attempted_canonical_trials"],
                "completed_trials": result["status_projection"]["completed_trials"],
                "failed_trials": result["status_projection"]["failed_trials"],
                "aggregate_memory_measurement_status": result["process_tree_resources"][
                    "measurement_status"
                ],
                "phase_wall_attribution_status": result["phase_attribution"][
                    "per_phase_wall_clock"
                ],
                "configured_workers": result["configured_workers"],
                "wall_time_target_seconds": result["wall_time_target_seconds"],
                "wall_time_target_status": result["wall_time_target_status"],
                "wall_time_target_ratio": result["wall_time_target_ratio"],
                "dataset_identity": result["input"]["dataset_identity"],
                "range_identity": result["input"]["range_identity"],
                "source_revision": result["source_revision"],
                "capacity_implementation_identity": result[
                    "capacity_implementation_identity"
                ],
                "dependency_identity": result["dependency_identity"],
                "decision": capacity_decision,
                "selected_component": report.get("selected_component"),
                "comparison_status": decision,
                "comparison": comparison,
                "profile_report": REPORT_MARKDOWN.name,
            }
        )
    print(
        json.dumps(
            {
                "mode": args.mode,
                "status": result["status_projection"]["status"],
                "workload_identity": result["workload_identity"],
                "family_identity": result["family_identity"],
                "end_to_end_seconds": result["end_to_end_seconds"],
                "canonical_replays": result["canonical_replays"],
                "aggregate_peak_working_set_bytes": result["process_tree_resources"][
                    "aggregate_peak_working_set_bytes"
                ],
                "report": str(REPORT_MARKDOWN),
            },
            indent=2,
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
