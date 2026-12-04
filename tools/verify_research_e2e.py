"""Bounded, validation-only end-to-end checks for Research Studio."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_SCHEMA = "research-e2e-validation/v1"
PROCESS_PARALLEL_CONTROL_TIMEOUT_SECONDS = 190
STAGE_DEFINITIONS = (
    ("project", "Project creation and reopening", ()),
    ("dataset", "Dataset resolution and binding", ("project",)),
    ("separation", "Development and holdout separation", ("dataset",)),
    ("configuration", "Strategy configuration identity", ("dataset",)),
    ("benchmark", "Benchmark configuration and compatibility", ("configuration",)),
    ("planning", "Parameter-domain validation and planning", ("configuration",)),
    ("feasibility", "Static feasibility and deduplication", ("planning",)),
    (
        "durable_submission",
        "Durable submission and capacity admission",
        ("feasibility",),
    ),
    (
        "canonical_execution",
        "Canonical strategy execution",
        ("dataset", "configuration"),
    ),
    ("progress", "Progress and durable trial accounting", ("canonical_execution",)),
    ("artifacts", "Immutable artifact sealing and retrieval", ("canonical_execution",)),
    ("walk_forward", "Development walk-forward evaluation", ("artifacts",)),
    (
        "panel_robustness",
        "Panel, regime, adverse-execution robustness",
        ("walk_forward",),
    ),
    ("evidence_binding", "Candidate-specific evidence binding", ("panel_robustness",)),
    (
        "candidate_selection",
        "Hard gates, ranking, candidate selection",
        ("evidence_binding",),
    ),
    ("candidate_freeze", "Candidate freeze", ("candidate_selection",)),
    ("holdout_consumption", "Atomic test-holdout consumption", ("candidate_freeze",)),
    ("holdout_replay", "Minute and event holdout replay", ("holdout_consumption",)),
    ("package", "Candidate package preparation and admission", ("holdout_replay",)),
    ("studio_integration", "Research Studio API integration", ("project",)),
)


class StageStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass
class StageResult:
    id: str
    name: str
    status: StageStatus = StageStatus.NOT_APPLICABLE
    details: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0
    input_identities: dict[str, str] = field(default_factory=dict)
    output_identities: dict[str, str] = field(default_factory=dict)
    measurements: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


PIPELINE_STAGES = tuple(
    StageResult(stage_id, name) for stage_id, name, _ in STAGE_DEFINITIONS
)
STAGE_DEPENDENCIES = {
    stage_id: dependencies for stage_id, _, dependencies in STAGE_DEFINITIONS
}


@dataclass
class PipelineReport:
    profile: str
    validation_id: str
    source_commit: str
    source_status: str
    source_tree_identity: str
    dependency_identity: str
    started_at: str
    stage_results: list[StageResult]
    completed_at: str | None = None
    total_wall_seconds: float = 0.0
    worker_wall_seconds: float | None = None
    cold_start_seconds: float | None = None
    cold_canonical_execution_seconds: float | None = None
    warm_canonical_execution_seconds: float | None = None
    warm_execution_note: str = (
        "not measured: the validation does not submit a second same-worker replay; "
        "process-parallel contract timings are reported separately"
    )
    qualification: str = "VALIDATION_ONLY"
    real_candidate_admission_allowed: bool = False
    production_holdout_consumed: bool = False
    dataset_identity: str | None = None
    configuration_identity: str | None = None
    execution_engine_identity: str | None = None
    execution_kernel_identity: str | None = None
    trial_accounting: dict[str, Any] = field(default_factory=dict)
    resources: dict[str, Any] = field(default_factory=dict)
    controls: list[dict[str, Any]] = field(default_factory=list)
    recovery_scenarios: list[dict[str, Any]] = field(default_factory=list)
    integration_gaps: list[dict[str, Any]] = field(default_factory=list)
    environment: dict[str, Any] = field(default_factory=dict)
    failure: str | None = None

    @classmethod
    def for_profile(
        cls,
        profile: str,
        *,
        source_commit: str,
        source_status: str,
        source_tree_identity: str,
        dependency_identity: str,
        validation_id: str,
    ) -> "PipelineReport":
        return cls(
            profile=profile,
            validation_id=validation_id,
            source_commit=source_commit,
            source_status=source_status,
            source_tree_identity=source_tree_identity,
            dependency_identity=dependency_identity,
            started_at=datetime.now(timezone.utc).isoformat(),
            stage_results=[StageResult(item.id, item.name) for item in PIPELINE_STAGES],
            environment={
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "process_id": os.getpid(),
            },
        )

    @property
    def stages(self) -> list[StageResult]:
        return self.stage_results

    def stage(self, stage_id: str) -> StageResult:
        for item in self.stage_results:
            if item.id == stage_id:
                return item
        raise KeyError(f"unknown workflow stage: {stage_id}")

    def record_stage(
        self,
        stage_id: str,
        status: StageStatus,
        *,
        details: list[str] | None = None,
        duration_seconds: float = 0,
        input_identities: dict[str, str] | None = None,
        output_identities: dict[str, str] | None = None,
        measurements: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        result = self.stage(stage_id)
        failed_dependencies = [
            dep
            for dep in STAGE_DEPENDENCIES[stage_id]
            if self.stage(dep).status is not StageStatus.PASSED
        ]
        recorded_details = list(details or [])
        if status is StageStatus.PASSED and failed_dependencies:
            status = StageStatus.BLOCKED
            recorded_details.append(
                "blocked by upstream stage(s): " + ", ".join(failed_dependencies)
            )
        result.status = status
        result.details.extend(recorded_details)
        result.duration_seconds = max(0.0, float(duration_seconds))
        result.input_identities.update(input_identities or {})
        result.output_identities.update(output_identities or {})
        result.measurements.update(measurements or {})
        result.error = error

    def record_control(
        self, name: str, status: StageStatus, details: list[str]
    ) -> None:
        self.controls.append({"name": name, "status": status.value, "details": details})

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PIPELINE_SCHEMA,
            "profile": self.profile,
            "validation_id": self.validation_id,
            "source_commit": self.source_commit,
            "source_status": self.source_status,
            "source_tree_identity": self.source_tree_identity,
            "dependency_identity": self.dependency_identity,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "total_wall_seconds": round(self.total_wall_seconds, 6),
            "worker_wall_seconds": (
                round(self.worker_wall_seconds, 6)
                if self.worker_wall_seconds is not None
                else None
            ),
            "cold_start_seconds": (
                round(self.cold_start_seconds, 6)
                if self.cold_start_seconds is not None
                else None
            ),
            "cold_canonical_execution_seconds": (
                round(self.cold_canonical_execution_seconds, 6)
                if self.cold_canonical_execution_seconds is not None
                else None
            ),
            "warm_canonical_execution_seconds": (
                round(self.warm_canonical_execution_seconds, 6)
                if self.warm_canonical_execution_seconds is not None
                else None
            ),
            "warm_execution_note": self.warm_execution_note,
            "qualification": self.qualification,
            "real_candidate_admission_allowed": self.real_candidate_admission_allowed,
            "production_holdout_consumed": self.production_holdout_consumed,
            "dataset_identity": self.dataset_identity,
            "configuration_identity": self.configuration_identity,
            "execution_engine_identity": self.execution_engine_identity,
            "execution_kernel_identity": self.execution_kernel_identity,
            "trial_accounting": self.trial_accounting,
            "resources": self.resources,
            "environment": self.environment,
            "stages": [
                {**asdict(stage), "status": stage.status.value}
                for stage in self.stage_results
            ],
            "controls": self.controls,
            "recovery_scenarios": self.recovery_scenarios,
            "integration_gaps": self.integration_gaps,
            "failure": self.failure,
        }


def write_reports(report: PipelineReport, output_dir: Path) -> tuple[Path, Path]:
    if report.worker_wall_seconds is None:
        report.worker_wall_seconds = report.total_wall_seconds
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path, markdown_path = output_dir / "report.json", output_dir / "report.md"
    _atomic_write(
        json_path,
        json.dumps(report.to_dict(), indent=2, sort_keys=True, default=str) + "\n",
    )
    rows = [
        f"| {s.id} | {s.status.value} | {s.duration_seconds:.3f}s | {'; '.join(s.details)} |"
        for s in report.stage_results
    ]
    gaps = [
        f"- **{g['id']}** — {g['summary']} (impact: {g['impact']})"
        for g in report.integration_gaps
    ] or ["- None recorded."]
    controls = [
        f"- **{c['name']}**: {c['status']} — {'; '.join(c['details'])}"
        for c in report.controls
    ] or ["- None recorded."]
    trial_accounting = [
        "## Search trial accounting",
        "",
        "```json",
        json.dumps(report.trial_accounting, indent=2, sort_keys=True)
        if report.trial_accounting
        else "{}",
        "```",
        "",
    ]
    lines = [
        "# Research pipeline validation",
        "",
        f"- Profile: {report.profile}",
        f"- Validation ID: {report.validation_id}",
        f"- Qualification: **{report.qualification}**",
        f"- Source commit: {report.source_commit}",
        f"- Source worktree: {report.source_status}; identity {report.source_tree_identity}",
        f"- Dependency identity: {report.dependency_identity}",
        f"- Total wall time: {report.total_wall_seconds:.3f}s",
        (
            f"- Worker wall time after process start: {report.worker_wall_seconds:.3f}s"
            if report.worker_wall_seconds is not None
            else "- Worker wall time: not measured"
        ),
        (
            f"- Cold start (child process through Studio API ready): {report.cold_start_seconds:.3f}s"
            if report.cold_start_seconds is not None
            else "- Cold start: not measured"
        ),
        (
            f"- First canonical execution wall time: {report.cold_canonical_execution_seconds:.3f}s"
            if report.cold_canonical_execution_seconds is not None
            else "- First canonical execution wall time: not measured"
        ),
        (
            f"- Warm canonical execution wall time: {report.warm_canonical_execution_seconds:.3f}s"
            if report.warm_canonical_execution_seconds is not None
            else f"- Warm canonical execution wall time: {report.warm_execution_note}"
        ),
        f"- Production holdout consumed: {str(report.production_holdout_consumed).lower()}",
        f"- Real candidate admission allowed: {str(report.real_candidate_admission_allowed).lower()}",
        "",
        "## Workflow stages",
        "",
        "| Stage | Status | Duration | Evidence |",
        "|---|---|---:|---|",
        *rows,
        "",
        *trial_accounting,
        "## Contract and recovery controls",
        "",
        *controls,
        "",
        "## Integration gaps",
        "",
        *gaps,
        "",
        "Validation output is permanently non-qualifying and grants no Paper, Testnet, or live authority.",
        "",
    ]
    _atomic_write(markdown_path, "\n".join(lines))
    return json_path, markdown_path


def _atomic_write(path: Path, value: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(value, encoding="utf-8")
    try:
        os.replace(temp, path)
    except PermissionError:
        # Windows readers may briefly hold a previous report without delete
        # sharing. Preserve the checkpoint by updating the report in place.
        path.write_text(value, encoding="utf-8")
        temp.unlink(missing_ok=True)


def _identities() -> tuple[str, str, str, str]:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True
    )
    source_commit = result.stdout.strip() if result.returncode == 0 else "unknown"
    status_result = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    source_status = "dirty" if status_result.stdout.strip() else "clean"
    tree_hasher = hashlib.sha256()
    tree_hasher.update(source_commit.encode())
    tree_hasher.update(status_result.stdout.encode())
    diff_result = subprocess.run(
        ["git", "diff", "HEAD", "--binary"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    tree_hasher.update(diff_result.stdout)
    untracked_result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    for raw_path in untracked_result.stdout.split(b"\0"):
        if not raw_path:
            continue
        relative = Path(os.fsdecode(raw_path))
        tree_hasher.update(raw_path)
        candidate = REPO_ROOT / relative
        if candidate.is_file():
            tree_hasher.update(candidate.read_bytes())
    dependency_hasher = hashlib.sha256()
    for name in ("pyproject.toml", "uv.lock"):
        path = REPO_ROOT / name
        if path.is_file():
            dependency_hasher.update(name.encode())
            dependency_hasher.update(path.read_bytes())
    return (
        source_commit,
        source_status,
        tree_hasher.hexdigest(),
        dependency_hasher.hexdigest(),
    )


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _json_id(payload: object) -> str:
    return _sha(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    )


def _find_source_archive(explicit: Path | None) -> Path | None:
    candidates = (
        [explicit]
        if explicit
        else [
            Path(os.environ["GRIDLAB_STUDIO_SOURCE_ARCHIVE"])
            if os.environ.get("GRIDLAB_STUDIO_SOURCE_ARCHIVE")
            else None,
            REPO_ROOT / "gridlab-studio" / ".studio" / "production-archive",
            REPO_ROOT.parents[2] / "gridlab-studio" / ".studio" / "production-archive",
        ]
    )
    return next(
        (
            path
            for path in candidates
            if path is not None
            and (path / "symbols" / "SOLEUR" / "partitions").is_dir()
        ),
        None,
    )


def _prepare_validation_archive(
    root: Path, source: Path | None
) -> dict[str, str] | None:
    """Copy one verified pre-holdout official partition into this run's archive."""
    if source is None:
        return None
    from gridlab.data.binance_panel import FROZEN_EUR_BASE_ASSETS

    partition_root = source / "symbols" / "SOLEUR" / "partitions"
    months = sorted(
        path
        for path in partition_root.iterdir()
        if path.is_dir() and path.name < "2025-07"
    )
    locked_start = datetime(2025, 7, 1, tzinfo=timezone.utc)
    selected: tuple[Path, dict[str, Any]] | None = None
    for month_path in months:
        for partition_path in sorted(
            path for path in month_path.iterdir() if path.is_dir()
        ):
            manifest_path = partition_path / "manifest.json"
            data_path = partition_path / "data.parquet"
            if not manifest_path.is_file() or not data_path.is_file():
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            coverage_end = datetime.fromisoformat(manifest["coverage_end"])
            if (
                manifest.get("symbol") == "SOLEUR"
                and manifest.get("source_kind") == "monthly_archive"
                and manifest.get("verification_status") == "verified"
                and manifest.get("active") is True
                and coverage_end <= locked_start
            ):
                selected = partition_path, manifest
                break
        if selected:
            break
    if selected is None:
        return None

    source_partition, manifest = selected
    destination = root / source_partition.relative_to(source)
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_partition / "data.parquet", destination / "data.parquet")
    shutil.copy2(source_partition / "manifest.json", destination / "manifest.json")
    partition = {
        **{key: value for key, value in manifest.items() if key != "manifest_sha256"},
        "manifest_identity": manifest["manifest_sha256"],
        "byte_size": (destination / "data.parquet").stat().st_size,
    }
    start = datetime.fromisoformat(manifest["coverage_start"])
    end = datetime.fromisoformat(manifest["coverage_end"])
    index = {
        "archive_id": manifest["archive_id"],
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0, "symbols": []},
        "blocking_reasons": [],
        "datasets": [
            {
                "symbol": "SOLEUR",
                "base_asset": FROZEN_EUR_BASE_ASSETS["SOLEUR"],
                "dataset_id": manifest["dataset_id"],
                "quote_asset": manifest["quote_asset"],
                "display_order": 1,
                "coverage": {
                    "first_date": start.date().isoformat(),
                    "last_date": (end - timedelta(minutes=1)).date().isoformat(),
                    "intervals": ["1m"],
                    "known_gap_dates": [],
                    "evidence_urls": manifest["source_urls"],
                },
                "estimated_download_bytes": 0,
                "estimated_additional_storage_bytes": 0,
                "partition_identities": [manifest["partition_id"]],
                "partitions": [partition],
                "pending_partition_months": [],
            }
        ],
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.json").write_text(
        json.dumps(index, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "dataset": manifest["dataset_id"],
        "partition": manifest["partition_id"],
        "normalized_sha256": manifest["normalized_sha256"],
        "row_count": int(manifest["row_count"]),
        "archive_bytes": (destination / "data.parquet").stat().st_size,
        "month": manifest["month"],
        "source_kind": manifest["source_kind"],
        "start": manifest["coverage_start"],
        "end": manifest["coverage_end"],
    }


def _monthly_validation_rows() -> tuple[list[dict[str, Any]], datetime, datetime]:
    start = datetime(2021, 7, 1, tzinfo=timezone.utc)
    rows = []
    for offset in range(60):
        year = start.year + (start.month - 1 + offset) // 12
        month = (start.month - 1 + offset) % 12 + 1
        close = 100.0 + offset / 10
        rows.append(
            {
                "timestamp": datetime(year, month, 1, tzinfo=timezone.utc),
                "open": close,
                "high": close + 1,
                "low": close - 1,
                "close": close,
                "volume": 1.0,
            }
        )
    return rows, start, datetime(2026, 7, 1, tzinfo=timezone.utc)


def _resources(run_dir: Path | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "disk_free_bytes": shutil.disk_usage(REPO_ROOT).free,
        "process_cpu_seconds": time.process_time(),
        "storage_bytes": sum(
            path.stat().st_size for path in run_dir.rglob("*") if path.is_file()
        )
        if run_dir and run_dir.exists()
        else 0,
    }
    try:
        import psutil

        process = psutil.Process()
        data.update(
            {
                "rss_bytes": process.memory_info().rss,
                "cpu_user_seconds": process.cpu_times().user,
                "cpu_system_seconds": process.cpu_times().system,
            }
        )
    except ImportError:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class MemoryCounters(ctypes.Structure):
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

            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(MemoryCounters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                data["rss_bytes"] = int(counters.WorkingSetSize)
                data["peak_rss_bytes"] = int(counters.PeakWorkingSetSize)
            else:
                data["process_metrics_error"] = ctypes.WinError(
                    ctypes.get_last_error()
                ).strerror
        else:
            data["process_metrics"] = "psutil unavailable"
    return data


def _worker(
    profile: str,
    run_dir: Path,
    source_archive: Path | None = None,
    spawned_at: float | None = None,
) -> int:
    from time import perf_counter

    source_commit, source_status, source_tree_identity, dependency_identity = (
        _identities()
    )
    report = PipelineReport.for_profile(
        profile,
        source_commit=source_commit,
        source_status=source_status,
        source_tree_identity=source_tree_identity,
        dependency_identity=dependency_identity,
        validation_id=run_dir.name,
    )
    started = perf_counter()
    progress_path = run_dir / "progress.json"

    def checkpoint() -> None:
        report.total_wall_seconds = perf_counter() - started
        report.resources = _resources(run_dir)
        _atomic_write(
            progress_path, json.dumps(report.to_dict(), indent=2, default=str) + "\n"
        )

    active_stage: str | None = None
    stage_started: dict[str, float] = {}

    def begin_stage(stage_id: str) -> None:
        nonlocal active_stage
        active_stage = stage_id
        stage_started[stage_id] = perf_counter()

    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(REPO_ROOT / "gridlab-studio"))
        sys.path.insert(0, str(REPO_ROOT / "gridlab" / "src"))
        if profile == "recovery":
            os.environ["GRIDLAB_STUDIO_DATABASE"] = str(run_dir / "studio.sqlite3")
            return _recovery(report, run_dir, started, checkpoint)
        begin_stage("dataset")
        archive = run_dir / "archive"
        source = _find_source_archive(source_archive)
        archive_facts = _prepare_validation_archive(archive, source)
        if archive_facts is None:
            report.record_stage(
                "dataset",
                StageStatus.BLOCKED,
                details=[
                    "no local verified SOLEUR monthly archive partition entirely before 2025-07 was available; use --source-archive"
                ],
                duration_seconds=perf_counter() - stage_started["dataset"],
            )
            report.integration_gaps.append(
                {
                    "id": "pre-holdout-source-archive",
                    "summary": "A verified pre-holdout official partition is required for the strict replay smoke.",
                    "impact": "No project-bound canonical execution was attempted.",
                }
            )
            _block_downstream(report, "dataset")
            report.completed_at = datetime.now(timezone.utc).isoformat()
            report.total_wall_seconds = perf_counter() - started
            report.resources = _resources(run_dir)
            write_reports(report, run_dir)
            return 1
        report.dataset_identity = archive_facts["dataset"]
        os.environ["GRIDLAB_STUDIO_DATABASE"] = str(run_dir / "studio.sqlite3")
        os.environ["GRIDLAB_STUDIO_PRODUCTION_ARCHIVE"] = str(archive)

        print("validation: importing Studio API", flush=True)
        api_start = perf_counter()
        from fastapi.testclient import TestClient
        from backend.app import app
        from backend.schemas import GridLabRunEvidence
        from gridlab.research.development_holdout import split_records

        print("validation: starting Studio API lifespan", flush=True)

        def record(
            stage_id: str, status: StageStatus, details: list[str], **kwargs: Any
        ) -> None:
            kwargs.setdefault(
                "duration_seconds",
                max(0.0, perf_counter() - stage_started.get(stage_id, perf_counter())),
            )
            report.record_stage(stage_id, status, **kwargs, details=details)
            checkpoint()

        with TestClient(app) as client:
            report.cold_start_seconds = perf_counter() - (spawned_at or api_start)
            print("validation: Studio API ready", flush=True)
            begin_stage("project")
            stage_started["studio_integration"] = stage_started["project"]
            project_response = client.post(
                "/api/studio/research/projects",
                json={"name": f"Ticket 104 {profile} {run_dir.name}"},
            )
            print(
                f"validation: project response {project_response.status_code}",
                flush=True,
            )
            if project_response.status_code != 201:
                active_stage = "project"
                raise RuntimeError(
                    f"project create: {project_response.status_code} {project_response.text}"
                )
            project = project_response.json()
            project_id = project["id"]
            print("validation: reopening project", flush=True)
            reopened = TestClient(app).get(
                f"/api/studio/research/projects/{project_id}"
            )
            if reopened.status_code != 200:
                active_stage = "project"
                raise RuntimeError("project did not reopen through a fresh client")
            record(
                "project",
                StageStatus.PASSED,
                ["created and reopened through the durable Studio API"],
            )

            begin_stage("dataset")
            start_text, end_text = archive_facts["start"], archive_facts["end"]
            resolved = client.post(
                "/api/studio/gridlab/datasets/selection",
                json={
                    "symbol": "SOLEUR",
                    "start": start_text,
                    "end": end_text,
                    "strict_replay": True,
                },
            )
            if resolved.status_code != 200:
                raise RuntimeError(
                    f"dataset resolve: {resolved.status_code} {resolved.text}"
                )
            resolution = resolved.json()
            bound = client.post(
                f"/api/studio/research/projects/{project_id}/data-selection",
                json={
                    "expected_revision": project["revision"],
                    "symbol": "SOLEUR",
                    "start": start_text,
                    "end": end_text,
                    "role": "strict_replay",
                    "dataset_identity": resolution["dataset_identity"],
                    "range_identity": resolution["range_identity"],
                },
            )
            if bound.status_code != 201:
                raise RuntimeError(f"dataset bind: {bound.status_code} {bound.text}")
            bound_data = bound.json()
            project = bound_data["project"]
            selection = bound_data["selection"]
            report.dataset_identity = selection["dataset_identity"]
            record(
                "dataset",
                StageStatus.PASSED,
                [
                    "strict selection resolved against a checksum-verified copied archive manifest and explicitly bound",
                    f"source_kind={archive_facts['source_kind']}; source month={archive_facts['month']}",
                    "only a partition ending before 2025-07 was copied into this run-local archive",
                ],
                output_identities={
                    "dataset": selection["dataset_identity"],
                    "range": selection["range_identity"],
                    "selection": selection["selection_id"],
                    "partition": archive_facts["partition"],
                    "normalized_sha256": archive_facts["normalized_sha256"],
                },
                measurements={
                    "rows": archive_facts["row_count"],
                    "archive_bytes": archive_facts["archive_bytes"],
                },
            )

            begin_stage("separation")
            rows, source_start, source_end = _monthly_validation_rows()
            split = split_records(
                rows,
                training_months=36,
                rolling_folds=12,
                test_months=1,
                source_start=source_start,
                source_end=source_end,
                source_origin_identity="ticket-104-validation-only",
                source_dataset_identity="fixture-only",
                symbol="SOLEUR",
                interval="1mo",
            )
            if (
                not split.contract["development_only"]
                or split.contract["locked_holdout"]["values_exposed"]
            ):
                begin_stage("separation")
                raise RuntimeError(
                    "Ticket 101 development/holdout split contract failed"
                )
            record(
                "separation",
                StageStatus.PASSED,
                [
                    "Ticket 101 split_records contract passed on 60 synthetic monthly markers",
                    "locked holdout identity is isolated; its values were not stored or consumed",
                ],
                output_identities={
                    "development": split.contract["development"]["dataset_identity"],
                    "holdout": split.contract["locked_holdout"]["dataset_identity"],
                },
            )

            begin_stage("configuration")
            config_path = f"/api/studio/research/projects/{project_id}/configuration"
            preview = client.post(config_path + "/preview", json={"values": {}})
            if preview.status_code != 200 or not preview.json().get("valid"):
                raise RuntimeError(
                    f"configuration preview: {preview.status_code} {preview.text}"
                )
            saved = client.post(
                config_path,
                json={
                    "expected_revision": project["revision"],
                    "values": {},
                },
            )
            if saved.status_code != 201:
                raise RuntimeError(
                    f"configuration save: {saved.status_code} {saved.text}"
                )
            project = saved.json()["project"]
            configuration = saved.json()["configuration"]
            report.configuration_identity = configuration["configuration_id"]
            record(
                "configuration",
                StageStatus.PASSED,
                ["backend preview and immutable configuration save passed"],
                input_identities={
                    "dataset": selection["dataset_identity"],
                    "range": selection["range_identity"],
                },
                output_identities={"configuration": report.configuration_identity},
            )

            begin_stage("benchmark")
            benchmark = client.post(
                f"/api/studio/research/projects/{project_id}/benchmarks",
                json={
                    "expected_revision": project["revision"],
                    "benchmarks": [{"kind": "buy_and_hold", "parameters": {}}],
                },
            )
            if benchmark.status_code != 202:
                raise RuntimeError(
                    f"benchmark bind: {benchmark.status_code} {benchmark.text}"
                )
            benchmark_body = benchmark.json()
            project = benchmark_body["project"]
            for job in benchmark_body.get("jobs", []):
                response = _wait(
                    lambda job_id=job["id"]: client.get(
                        f"/api/studio/research/benchmarks/jobs/{job_id}",
                        params={"project_id": project_id},
                    ),
                    {"COMPLETED", "FAILED", "CANCELLED"},
                    30,
                )
                if response.json()["status"] != "COMPLETED":
                    raise RuntimeError(
                        f"benchmark ended in {response.json()['status']}: {response.text}"
                    )
            comparison = client.get(
                f"/api/studio/research/projects/{project_id}/benchmarks/compare"
            )
            if comparison.status_code != 200 or not comparison.json().get("comparable"):
                raise RuntimeError(
                    f"benchmark compatibility: {comparison.status_code} {comparison.text}"
                )
            record(
                "benchmark",
                StageStatus.PASSED,
                [
                    "durable canonical benchmark and backend compatibility check completed"
                ],
                output_identities={
                    "selection": benchmark_body["selection"]["selection_id"]
                },
            )

            begin_stage("planning")
            mode = (
                "selected_configuration" if profile == "smoke" else "parameter_search"
            )
            request: dict[str, Any] = {
                "expected_revision": project["revision"],
                "execution_mode": mode,
                "domains": []
                if mode == "selected_configuration"
                else [{"path": "grid.levels", "values": [8, 10]}],
                "trial_budget": 1 if mode == "selected_configuration" else 2,
                "seed": 4104,
            }
            plan = client.post(
                f"/api/studio/research/projects/{project_id}/search/preview",
                json=request,
            )
            plan_body = plan.json() if plan.status_code == 200 else {}
            search_admitted = plan.status_code == 200 and plan_body.get("valid") is True
            plan_errors = [str(error) for error in plan_body.get("errors", [])]
            if not search_admitted:
                capacity_block = any(
                    "capacity" in error.lower() for error in plan_errors
                )
                plan_status = (
                    StageStatus.BLOCKED if capacity_block else StageStatus.FAILED
                )
                details = plan_errors or [
                    f"search preview returned HTTP {plan.status_code}: {plan.text}"
                ]
                record("planning", plan_status, details)
                begin_stage("feasibility")
                record(
                    "feasibility",
                    StageStatus.BLOCKED,
                    ["search family was not admitted by planning"],
                )
                begin_stage("durable_submission")
                record(
                    "durable_submission",
                    StageStatus.BLOCKED,
                    [
                        "no research-search job was submitted because preview did not admit it"
                    ],
                )
                report.trial_accounting = {
                    "requested_trial_budget": request["trial_budget"],
                    "admission": plan_status.value.lower(),
                    "planned_trials": 0,
                    "executed_trials": 0,
                    "completed_trials": 0,
                    "rejected_trials": 0,
                    "failed_trials": 0,
                    "reused_trials": 0,
                }
                report.record_control(
                    "Research-search capacity admission",
                    StageStatus.BLOCKED if capacity_block else StageStatus.FAILED,
                    details,
                )
                report.integration_gaps.append(
                    {
                        "id": "stale-search-capacity-qualification",
                        "summary": "; ".join(details),
                        "impact": "Ticket 56 search submission and immutable research artifacts cannot execute until current source/workstation capacity evidence is valid.",
                    }
                )
            else:
                request["reviewed_plan_identity"] = plan_body["family_identity"]
                record(
                    "planning",
                    StageStatus.PASSED,
                    [
                        f"{plan_body['generated_trial_count']} deterministic trial(s) planned"
                    ],
                    output_identities={"family": plan_body["family_identity"]},
                )
                record(
                    "feasibility",
                    StageStatus.PASSED,
                    [
                        "backend feasibility admitted this bounded family; no economic qualification implied"
                    ],
                )
                begin_stage("durable_submission")
                submitted = client.post(
                    f"/api/studio/research/projects/{project_id}/search/jobs",
                    json=request,
                )
                if submitted.status_code != 202:
                    raise RuntimeError(
                        f"search submission: {submitted.status_code} {submitted.text}"
                    )
                job = submitted.json()
                record(
                    "durable_submission",
                    StageStatus.PASSED,
                    [
                        "project-scoped search durably admitted by the production capacity boundary"
                    ],
                    output_identities={
                        "job": job["id"],
                        "family": job["identity"]["family"],
                    },
                )
                begin_stage("canonical_execution")
                canonical_started = perf_counter()
                status = _wait(
                    lambda: client.get(
                        f"/api/studio/research/projects/{project_id}/search/jobs/{job['id']}"
                    ),
                    {"COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"},
                    40 if profile == "smoke" else 220,
                )
                terminal = status.json()
                report.cold_canonical_execution_seconds = (
                    perf_counter() - canonical_started
                )
                counters = {
                    key: terminal.get(key, 0)
                    for key in (
                        "planned_trials",
                        "executed_trials",
                        "completed_trials",
                        "rejected_trials",
                        "failed_trials",
                        "reused_trials",
                    )
                }
                report.trial_accounting = {
                    "requested_trial_budget": request["trial_budget"],
                    "admission": "admitted",
                    "terminal_status": terminal["status"],
                    **counters,
                }
                if terminal["status"] != "COMPLETED":
                    raise RuntimeError(
                        f"search ended {terminal['status']}: {terminal.get('error')}"
                    )
                if not terminal.get("completed_trials") or not terminal.get(
                    "executed_trials"
                ):
                    raise RuntimeError(f"no canonical trial completed: {counters}")
                report.execution_engine_identity = terminal["identity"].get(
                    "engine_identity"
                )
                report.execution_kernel_identity = (
                    terminal.get("diagnostics", {}).get("kernel_identity")
                    or "backend.research_search_service canonical executor"
                )
                record(
                    "canonical_execution",
                    StageStatus.PASSED,
                    [
                        "canonical engine executed through the durable research-search worker"
                    ],
                    input_identities={
                        "dataset": selection["dataset_identity"],
                        "configuration": report.configuration_identity or "",
                        "family": terminal["identity"]["family"],
                    },
                    output_identities={
                        "engine": report.execution_engine_identity or "unknown",
                        "kernel": report.execution_kernel_identity or "unknown",
                    },
                    measurements=counters,
                )
                record(
                    "progress",
                    StageStatus.PASSED,
                    [
                        f"terminal={terminal['status']}; progress={terminal.get('progress')}; "
                        f"work={terminal.get('work_completed')}/{terminal.get('work_total')}"
                    ],
                    measurements=counters,
                )
                begin_stage("artifacts")
                catalogue = client.get(
                    f"/api/studio/research/projects/{project_id}/results/catalogue"
                )
                if catalogue.status_code != 200:
                    raise RuntimeError(
                        f"results catalogue: {catalogue.status_code} {catalogue.text}"
                    )
                retrieved = _retrieve_search_result_artifacts(
                    client,
                    project_id,
                    job["id"],
                    int(report.trial_accounting["completed_trials"]),
                )
                result_body, artifact_body = retrieved[0][1:]
                record(
                    "artifacts",
                    StageStatus.PASSED,
                    [
                        "result catalogue and every completed trial's sealed artifact retrieved through Studio API",
                        *[
                            f"trial={ordinal}; artifact_id={artifact['artifact_id']}; "
                            f"artifact_digest={artifact['artifact_digest']}"
                            for ordinal, _result, artifact in retrieved
                        ],
                    ],
                    output_identities={
                        "result": result_body["result_id"],
                        "artifact": artifact_body["artifact_id"],
                        "artifact_digest": artifact_body["artifact_digest"],
                        "retrieval_ordinals": ",".join(
                            str(ordinal) for ordinal, _result, _artifact in retrieved
                        ),
                    },
                )

            if not search_admitted:
                # The search admission gate correctly refuses to use stale
                # capacity evidence. Exercise the independent canonical
                # single-run boundary to distinguish worker health from search
                # capacity, without pretending it seals a search artifact.
                begin_stage("canonical_execution")
                canonical_started = perf_counter()
                run_request = {
                    "dataset_identity": selection["dataset_identity"],
                    "range_identity": selection["range_identity"],
                    "start": start_text,
                    "end": end_text,
                    "strict_replay": True,
                    "spec": configuration["effective"],
                }
                preview_run = client.post(
                    "/api/studio/gridlab/runs/preview", json=run_request
                )
                if preview_run.status_code != 200:
                    raise RuntimeError(
                        f"canonical run preview: {preview_run.status_code} {preview_run.text}"
                    )
                submitted_run = client.post(
                    "/api/studio/gridlab/runs", json=run_request
                )
                if submitted_run.status_code != 202:
                    raise RuntimeError(
                        f"canonical run submission: {submitted_run.status_code} {submitted_run.text}"
                    )
                run_job = submitted_run.json()
                run_status = _wait(
                    lambda: client.get(f"/api/studio/gridlab/runs/{run_job['id']}"),
                    {"COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"},
                    40,
                )
                run_terminal = run_status.json()
                report.cold_canonical_execution_seconds = (
                    perf_counter() - canonical_started
                )
                if run_terminal["status"] != "COMPLETED" or not run_terminal.get(
                    "result"
                ):
                    raise RuntimeError(
                        f"canonical run ended {run_terminal['status']}: {run_terminal.get('error')}"
                    )
                run_result = run_terminal["result"]
                evidence = GridLabRunEvidence.model_validate(run_result)
                if not evidence.provenance.computed:
                    raise RuntimeError(
                        "canonical run result did not carry computed provenance"
                    )
                if (
                    evidence.engine.bars <= 0
                    or not evidence.engine.metrics
                    or evidence.turnover is None
                    or evidence.terminal_disposal is None
                ):
                    raise RuntimeError(
                        "canonical run result omitted bar, metric, turnover, or terminal-disposal evidence"
                    )
                if not math.isfinite(evidence.engine.final_equity) or not math.isfinite(
                    evidence.engine.fees_paid
                ):
                    raise RuntimeError(
                        "canonical run result contains non-finite accounting values"
                    )
                report.execution_engine_identity = run_result["provenance"].get(
                    "execution_identity"
                )
                report.execution_kernel_identity = (
                    run_result.get("engine", {})
                    .get("execution_provenance", {})
                    .get("kernel_version")
                    or "canonical GridLab engine"
                )
                stable_result_identity = _json_id(run_result)
                repeated = client.get(f"/api/studio/gridlab/runs/{run_job['id']}")
                if (
                    repeated.status_code != 200
                    or _json_id(repeated.json().get("result")) != stable_result_identity
                ):
                    raise RuntimeError(
                        "durable canonical result changed after repeated retrieval"
                    )
                report.record_control(
                    "Independent canonical GridLab single-run",
                    StageStatus.PASSED,
                    [
                        f"job={run_job['id']}",
                        f"retrieved_result_json_sha256={stable_result_identity}",
                        f"engine={report.execution_engine_identity}",
                    ],
                )
                record(
                    "canonical_execution",
                    StageStatus.PASSED,
                    [
                        "canonical engine completed through the durable GridLab run service; this does not bypass search admission"
                    ],
                    input_identities={
                        "dataset": selection["dataset_identity"],
                        "configuration": report.configuration_identity or "",
                    },
                    output_identities={
                        "execution": report.execution_engine_identity or "unknown",
                        "kernel": report.execution_kernel_identity or "unknown",
                        "retrieved_result_json_sha256": stable_result_identity,
                    },
                    measurements={
                        "completed_runs": 1,
                        "bars": evidence.engine.bars,
                        "metric_count": len(evidence.engine.metrics),
                        "trade_count": len(evidence.engine.trades),
                        "initial_quote_allocation": evidence.turnover.initial_quote_allocation,
                        "executed_quote_notional": evidence.turnover.executed_quote_notional,
                        "turnover_ratio": evidence.turnover.turnover_ratio,
                        "fees_paid": evidence.engine.fees_paid,
                        "final_equity": evidence.engine.final_equity,
                        "paired_cycles_status": (
                            evidence.paired_cycles.status
                            if evidence.paired_cycles
                            else "unavailable"
                        ),
                        "terminal_disposal_status": evidence.terminal_disposal.terminal_disposal_status,
                        "elapsed_seconds": run_terminal.get("elapsed_seconds"),
                    },
                )
                record(
                    "progress",
                    StageStatus.PASSED,
                    [
                        f"run terminal={run_terminal['status']}; progress={run_terminal.get('progress')}"
                    ],
                    measurements={
                        "completed_runs": 1,
                        "elapsed_seconds": run_terminal.get("elapsed_seconds"),
                    },
                )
                begin_stage("artifacts")
                record(
                    "artifacts",
                    StageStatus.BLOCKED,
                    [
                        "GridLabRunEvidence persisted and retrieved consistently, but the immutable research-search artifact service was not reached because search capacity admission failed."
                    ],
                    output_identities={"durable_run_result": stable_result_identity},
                )
                report.integration_gaps.append(
                    {
                        "id": "research-artifact-boundary-not-exercised",
                        "summary": "The standalone GridLab run is durable, but it does not create a Ticket 56 immutable search artifact.",
                        "impact": "Immutable search artifact sealing/retrieval remains unverified until the research-search job is admitted.",
                    }
                )

            _record_gaps(report)
            begin_stage("studio_integration")
            stage_started["studio_integration"] = stage_started["project"]
            if search_admitted:
                integration_status = StageStatus.PASSED
                integration_details = [
                    "project, dataset, configuration, benchmark, search preview/submission/status/result, and durable result routes exercised"
                ]
            else:
                integration_status = StageStatus.BLOCKED
                integration_details = [
                    "project, dataset, configuration, benchmark, blocked search preview, and independent GridLab run routes exercised",
                    "research-search submission, status, and immutable result routes were not reached",
                ]
            record("studio_integration", integration_status, integration_details)

        if profile == "smoke":
            for stage_id in (
                "walk_forward",
                "panel_robustness",
                "evidence_binding",
                "candidate_selection",
                "candidate_freeze",
                "holdout_consumption",
                "holdout_replay",
                "package",
            ):
                report.record_stage(
                    stage_id,
                    StageStatus.NOT_APPLICABLE,
                    details=[
                        "single-trial smoke does not qualify candidates or consume holdout"
                    ],
                )
        else:
            _integration_controls(report, run_dir, deadline=started + 265)
        report.completed_at = datetime.now(timezone.utc).isoformat()
        report.total_wall_seconds = perf_counter() - started
        report.resources = _resources(run_dir)
        write_reports(report, run_dir)
        return 1 if _blocking(report) else 0
    except Exception as exc:  # noqa: BLE001
        report.failure = f"{type(exc).__name__}: {exc}"
        if (
            active_stage
            and report.stage(active_stage).status is StageStatus.NOT_APPLICABLE
        ):
            report.record_stage(
                active_stage,
                StageStatus.FAILED,
                details=[report.failure],
                error=report.failure,
            )
        if active_stage:
            _block_downstream(report, active_stage)
        report.integration_gaps.append(
            {
                "id": "runner-failure",
                "summary": report.failure,
                "impact": "See report stages and preserved worker log.",
            }
        )
        report.completed_at = datetime.now(timezone.utc).isoformat()
        report.total_wall_seconds = perf_counter() - started
        report.resources = _resources(run_dir)
        write_reports(report, run_dir)
        print(traceback.format_exc(), file=sys.stderr)
        return 1


def _wait(fetch, terminal: set[str], timeout: float):
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        last = fetch()
        if last.status_code != 200:
            raise RuntimeError(f"job status {last.status_code}: {last.text}")
        if last.json().get("status") in terminal:
            return last
        time.sleep(0.1)
    raise TimeoutError(
        f"job did not terminate within {timeout}s: {last.text if last else 'not observed'}"
    )


def _retrieve_search_result_artifact(
    client: Any, project_id: str, job_id: str, ordinal: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    result_path = (
        f"/api/studio/research/projects/{project_id}/results/"
        f"search-jobs/{job_id}/trials/{ordinal}"
    )
    result = client.get(result_path)
    if result.status_code != 200:
        raise RuntimeError(f"result retrieval: {result.status_code} {result.text}")
    result_body = result.json()
    result_id = result_body.get("result_id")
    if not result_id:
        raise RuntimeError("immutable result identity was not returned")

    artifact = client.get(
        f"{result_path}/sections/overview", params={"result_id": result_id}
    )
    if artifact.status_code != 200:
        raise RuntimeError(
            f"sealed overview artifact retrieval: {artifact.status_code} {artifact.text}"
        )
    artifact_body = artifact.json()
    if (
        artifact_body.get("result_id") != result_id
        or artifact_body.get("section") != "overview"
        or not artifact_body.get("artifact_id")
        or not artifact_body.get("artifact_digest")
        or not isinstance(artifact_body.get("payload"), dict)
    ):
        raise RuntimeError(
            "sealed overview artifact identity, digest, or payload was not returned"
        )
    return result_body, artifact_body


def _retrieve_search_result_artifacts(
    client: Any, project_id: str, job_id: str, completed_trial_count: int
) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    if completed_trial_count < 1:
        raise RuntimeError("completed Search job has no trial artifacts to retrieve")
    return [
        (
            ordinal,
            *(_retrieve_search_result_artifact(client, project_id, job_id, ordinal)),
        )
        for ordinal in range(completed_trial_count)
    ]


def _record_gaps(report: PipelineReport) -> None:
    gaps = (
        (
            "walk-forward",
            "The validation archive contains one verified pre-holdout monthly partition, below production walk-forward calendar requirements.",
            "Candidate-level development gates cannot be computed.",
        ),
        (
            "panel-robustness",
            "The frozen five-symbol panel and required production calendar are absent from this one-symbol validation archive.",
            "Ticket 17 evidence remains unverified for candidate selection.",
        ),
        (
            "candidate-evidence-route",
            "The project workflow does not bind candidate-specific Ticket 16–18 evidence into a qualified handoff.",
            "Candidate selection cannot authorize a freeze or holdout evaluation.",
        ),
        (
            "holdout-api",
            "No project-scoped API connects candidate freeze to atomic Ticket 103 holdout consumption.",
            "Holdout consumption and replay remain blocked in Studio.",
        ),
        (
            "package-api",
            "No project-scoped package preparation/admission API is exposed by Research Studio.",
            "Package preparation/admission is not implemented at the Studio boundary.",
        ),
    )
    for gap_id, summary, impact in gaps:
        report.integration_gaps.append(
            {"id": gap_id, "summary": summary, "impact": impact}
        )
    report.record_stage("walk_forward", StageStatus.BLOCKED, details=[gaps[0][1]])
    report.record_stage("panel_robustness", StageStatus.BLOCKED, details=[gaps[1][1]])
    report.record_stage("evidence_binding", StageStatus.BLOCKED, details=[gaps[2][1]])
    report.record_stage(
        "candidate_selection",
        StageStatus.BLOCKED,
        details=[
            "NO_ELIGIBLE_CANDIDATE is valid; validation-only results cannot qualify."
        ],
    )
    report.record_stage(
        "candidate_freeze",
        StageStatus.BLOCKED,
        details=["No eligible candidate was frozen."],
    )
    report.record_stage(
        "holdout_consumption", StageStatus.BLOCKED, details=[gaps[3][1]]
    )
    report.record_stage(
        "holdout_replay",
        StageStatus.BLOCKED,
        details=["No candidate freeze or project-scoped holdout route exists."],
    )
    report.record_stage("package", StageStatus.NOT_IMPLEMENTED, details=[gaps[4][1]])


def _integration_controls(
    report: PipelineReport, run_dir: Path, *, deadline: float
) -> None:
    groups = (
        (
            "process-parallel-canonical-workers",
            "Process-parallel canonical worker contract",
            ["gridlab-studio/tests/test_ticket76_parallel_search.py"],
            "Ticket 76 spawn, process, artifact, retry, and duplicate-claim contracts; contract-level evidence, not an admitted project search family.",
        ),
        (
            "candidate-evidence-and-gates",
            "Candidate evidence, hard-gate, and ineligible-handoff controls",
            [
                "gridlab/tests/test_ticket101_development_holdout.py",
                "gridlab/tests/test_ticket102_execution_identity.py",
                "gridlab/tests/test_ticket18_candidate_selection.py",
                "gridlab-studio/tests/test_ticket18_candidate_selection_api.py",
            ],
            "Development-only data flow, execution-identity binding, hard-gate-before-ranking, and unverified-handoff rejection.",
        ),
        (
            "atomic-holdout-and-package-lifecycle",
            "Atomic holdout and package lifecycle controls",
            [
                "gridlab/tests/test_ticket103_atomic_holdout.py",
                "gridlab/tests/test_ticket20_holdout_package.py",
            ],
            "Synthetic contract inputs verify one-winner holdout consumption, immutable package transitions, hash checks, and no Paper authority; no production holdout is read.",
        ),
    )
    failures: list[str] = []
    for file_id, name, targets, scope in groups:
        command = [sys.executable, "-m", "pytest", *targets, "-q"]
        remaining = deadline - time.perf_counter()
        if remaining <= 1:
            code, output, duration = (
                124,
                "integration profile budget exhausted before this control\n",
                0.0,
            )
        else:
            code, output, duration = _run_bounded(
                command,
                timeout=min(PROCESS_PARALLEL_CONTROL_TIMEOUT_SECONDS, remaining - 1),
            )
        log_path = run_dir / f"{file_id}.log"
        log_path.write_text(output, encoding="utf-8")
        status = StageStatus.PASSED if code == 0 else StageStatus.FAILED
        report.record_control(
            name,
            status,
            [
                scope,
                " ".join(command),
                f"exit={code}",
                f"wall_seconds={duration:.3f}",
                str(log_path),
            ],
        )
        if code:
            failures.append(name)
    if failures:
        report.failure = "Integration contract controls failed: " + ", ".join(failures)
    sys.path.insert(0, str(REPO_ROOT / "gridlab-studio"))
    from backend.app import app
    from fastapi.routing import APIRoute

    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}
    expected = {
        "/api/studio/research/projects/{project_id}/holdout/evaluate",
        "/api/studio/research/projects/{project_id}/packages",
    }
    missing = sorted(expected - paths)
    report.record_control(
        "Studio holdout and package route inventory",
        StageStatus.BLOCKED if missing else StageStatus.PASSED,
        ["missing routes: " + ", ".join(missing)]
        if missing
        else ["both routes are present"],
    )


def _recovery(report: PipelineReport, run_dir: Path, started: float, checkpoint) -> int:
    for stage in report.stage_results:
        report.record_stage(
            stage.id,
            StageStatus.NOT_APPLICABLE,
            details=[
                f"recovery profile runs dedicated recovery controls instead of this workflow stage: {stage.name}"
            ],
        )
    suites = {
        "worker_failure_and_recovery": [
            "gridlab-studio/tests/test_ticket98_dead_worker_recovery.py",
            "gridlab-studio/tests/test_ticket76_parallel_search.py",
        ],
        "cancellation_and_terminal_consistency": [
            "gridlab-studio/tests/test_ticket97_terminal_cancellation_consistency.py"
        ],
        "backend_restart_and_reattachment": [
            "gridlab-studio/tests/test_ticket64_research_job_lifecycle.py",
            "gridlab-studio/tests/test_ticket91_durable_job_visibility.py",
        ],
        "artifact_and_holdout_integrity": [
            "gridlab-studio/tests/test_ticket88_research_artifacts.py",
            "gridlab/tests/test_ticket103_atomic_holdout.py",
            "gridlab/tests/test_ticket20_holdout_package.py",
        ],
        "duplicate_or_lost_trial_prevention": [
            "gridlab-studio/tests/test_ticket98_dead_worker_recovery.py",
            "gridlab-studio/tests/test_ticket99_search_diagnostics.py",
        ],
    }
    for name, paths in suites.items():
        command = [sys.executable, "-m", "pytest", *paths, "-q"]
        code, output, duration = _run_bounded(command, timeout=300)
        log = run_dir / f"{name}.log"
        log.write_text(output, encoding="utf-8")
        status = "PASSED" if code == 0 else "FAILED"
        report.recovery_scenarios.append(
            {
                "name": name,
                "status": status,
                "command": command,
                "log": str(log),
                "exit_code": code,
                "wall_seconds": round(duration, 6),
            }
        )
        report.record_control(
            name,
            StageStatus.PASSED if code == 0 else StageStatus.FAILED,
            [str(log), f"exit={code}", f"wall_seconds={duration:.3f}"],
        )
        checkpoint()
    report.completed_at = datetime.now(timezone.utc).isoformat()
    report.total_wall_seconds = time.perf_counter() - started
    report.resources = _resources(run_dir)
    write_reports(report, run_dir)
    return (
        1
        if any(item["status"] != "PASSED" for item in report.recovery_scenarios)
        else 0
    )


def _run_bounded(command: list[str], *, timeout: float) -> tuple[int, str, float]:
    started = time.perf_counter()
    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        output, _ = process.communicate()
        return (
            124,
            (output or "") + f"\nscenario timeout after {timeout:.0f}s",
            time.perf_counter() - started,
        )
    return process.returncode, output or "", time.perf_counter() - started


def _block_downstream(report: PipelineReport, failed_stage: str) -> None:
    blocked, changed = {failed_stage}, True
    while changed:
        changed = False
        for stage_id, _, dependencies in STAGE_DEFINITIONS:
            if stage_id not in blocked and any(dep in blocked for dep in dependencies):
                if report.stage(stage_id).status is StageStatus.NOT_APPLICABLE:
                    report.record_stage(
                        stage_id,
                        StageStatus.BLOCKED,
                        details=[f"blocked by upstream stage {failed_stage}"],
                    )
                blocked.add(stage_id)
                changed = True


def _blocking(report: PipelineReport) -> bool:
    bad = {StageStatus.FAILED, StageStatus.BLOCKED, StageStatus.NOT_IMPLEMENTED}
    if report.profile == "smoke":
        return any(stage.status in bad for stage in report.stage_results[:11])
    if report.profile == "integration":
        return any(stage.status in bad for stage in report.stage_results) or bool(
            report.failure
        )
    return any(s.get("status") != "PASSED" for s in report.recovery_scenarios)


def _kill_tree(process: subprocess.Popen[str]) -> None:
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            parent = psutil.Process(process.pid)
            for child in parent.children(recursive=True):
                child.kill()
            parent.kill()
        except (psutil.Error, OSError):
            # A partially exited tree is handled by the bounded OS-level fallback below.
            pass
        try:
            process.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            pass
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        process.kill()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"worker process tree {process.pid} did not terminate after the bounded kill fallback"
        ) from exc


def _load_partial(
    output_dir: Path,
    profile: str,
    source: str,
    source_status: str,
    source_tree_identity: str,
    dependency: str,
) -> PipelineReport:
    path = output_dir / "progress.json"
    if not path.exists():
        return PipelineReport.for_profile(
            profile,
            source_commit=source,
            source_status=source_status,
            source_tree_identity=source_tree_identity,
            dependency_identity=dependency,
            validation_id=output_dir.name,
        )
    body = json.loads(path.read_text(encoding="utf-8"))
    report = PipelineReport.for_profile(
        profile,
        source_commit=body.get("source_commit", source),
        source_status=body.get("source_status", source_status),
        source_tree_identity=body.get("source_tree_identity", source_tree_identity),
        dependency_identity=body.get("dependency_identity", dependency),
        validation_id=body.get("validation_id", output_dir.name),
    )
    for saved in body.get("stages", []):
        stage = report.stage(saved["id"])
        stage.status = StageStatus(saved["status"])
        stage.details = saved.get("details", [])
        stage.duration_seconds = saved.get("duration_seconds", 0)
        stage.error = saved.get("error")
    report.dataset_identity = body.get("dataset_identity")
    report.configuration_identity = body.get("configuration_identity")
    report.trial_accounting = body.get("trial_accounting", {})
    report.total_wall_seconds = body.get("total_wall_seconds", 0.0)
    report.worker_wall_seconds = body.get("worker_wall_seconds")
    report.cold_start_seconds = body.get("cold_start_seconds")
    report.cold_canonical_execution_seconds = body.get(
        "cold_canonical_execution_seconds"
    )
    report.warm_canonical_execution_seconds = body.get(
        "warm_canonical_execution_seconds"
    )
    report.warm_execution_note = body.get(
        "warm_execution_note", report.warm_execution_note
    )
    report.controls = body.get("controls", [])
    report.recovery_scenarios = body.get("recovery_scenarios", [])
    report.integration_gaps = body.get("integration_gaps", [])
    report.resources = body.get("resources", {})
    report.environment.update(body.get("environment", {}))
    report.execution_engine_identity = body.get("execution_engine_identity")
    report.execution_kernel_identity = body.get("execution_kernel_identity")
    report.failure = body.get("failure")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", choices=("smoke", "integration", "recovery"), required=True
    )
    parser.add_argument("--report-dir", type=Path)
    parser.add_argument(
        "--source-archive",
        type=Path,
        help="read-only local archive root; only a verified SOLEUR partition ending before 2025-07 is copied",
    )
    parser.add_argument("--timeout-seconds", type=int)
    parser.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--_run-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--_source-archive", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--_spawned-at", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    run_id = uuid.uuid4().hex[:12]
    output_dir = (
        args.report_dir
        or (REPO_ROOT / ".artifacts" / "research-e2e" / f"{args.profile}-{run_id}")
    ).resolve()
    if (
        not args._worker
        and args.report_dir
        and output_dir.exists()
        and any(output_dir.iterdir())
    ):
        parser.error(
            "report directory is not empty; choose a new path to preserve prior "
            f"evidence: {output_dir}"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    if args._worker:
        return _worker(
            args.profile,
            args._run_dir or output_dir,
            args._source_archive,
            args._spawned_at,
        )
    timeout = (
        args.timeout_seconds
        or {"smoke": 55, "integration": 285, "recovery": 1200}[args.profile]
    )
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--profile",
        args.profile,
        "--_worker",
        "--_run-dir",
        str(output_dir),
    ]
    if args.source_archive:
        command.extend(["--_source-archive", str(args.source_archive.resolve())])
    started = time.perf_counter()
    command.extend(["--_spawned-at", str(started)])
    with (output_dir / "worker.log").open("w", encoding="utf-8") as log:
        child = subprocess.Popen(
            command, cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT, text=True
        )
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                _kill_tree(child)
                cleanup = "worker process tree terminated"
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                cleanup = f"worker process tree termination was not confirmed: {exc}"
            source, status, tree_identity, dependency = _identities()
            report = _load_partial(
                output_dir, args.profile, source, status, tree_identity, dependency
            )
            current = next(
                (
                    s.id
                    for s in report.stage_results
                    if s.status is StageStatus.NOT_APPLICABLE
                ),
                None,
            )
            if current:
                report.record_stage(
                    current,
                    StageStatus.FAILED,
                    details=[f"profile exceeded {timeout}s; {cleanup}"],
                    error="timeout",
                )
                _block_downstream(report, current)
            report.failure = f"profile timeout after {timeout}s; {cleanup}"
            report.completed_at = datetime.now(timezone.utc).isoformat()
            report.worker_wall_seconds = report.total_wall_seconds
            report.total_wall_seconds = time.perf_counter() - started
            report.integration_gaps.append(
                {
                    "id": "validation-timeout",
                    "summary": report.failure,
                    "impact": "Review the partial report and preserved worker log.",
                }
            )
            write_reports(report, output_dir)
            print(f"Timeout report: {output_dir / 'report.md'}")
            return 1
    if not (output_dir / "report.json").exists():
        source, status, tree_identity, dependency = _identities()
        report = _load_partial(
            output_dir, args.profile, source, status, tree_identity, dependency
        )
        report.failure = f"worker exited {code} without final report"
        report.completed_at = datetime.now(timezone.utc).isoformat()
        report.total_wall_seconds = time.perf_counter() - started
        write_reports(report, output_dir)
        return 1
    _finalize_cli_timing(output_dir, time.perf_counter() - started)
    print(f"Report: {output_dir / 'report.md'}")
    print(f"Machine report: {output_dir / 'report.json'}")
    print(f"Worker log: {output_dir / 'worker.log'}")
    return code


def _finalize_cli_timing(output_dir: Path, total_wall_seconds: float) -> None:
    json_path, markdown_path = output_dir / "report.json", output_dir / "report.md"
    body = json.loads(json_path.read_text(encoding="utf-8"))
    worker_wall_seconds = body.get("worker_wall_seconds")
    if worker_wall_seconds is None:
        worker_wall_seconds = body.get("total_wall_seconds", 0.0)
    body["worker_wall_seconds"] = round(float(worker_wall_seconds), 6)
    body["total_wall_seconds"] = round(total_wall_seconds, 6)
    _atomic_write(
        json_path, json.dumps(body, indent=2, sort_keys=True, default=str) + "\n"
    )
    markdown = markdown_path.read_text(encoding="utf-8")
    old_total = next(
        (
            line
            for line in markdown.splitlines()
            if line.startswith("- Total wall time:")
        ),
        "- Total wall time: not measured",
    )
    markdown = markdown.replace(
        old_total, f"- Total wall time: {total_wall_seconds:.3f}s", 1
    )
    worker_line = (
        f"- Worker wall time after process start: {float(worker_wall_seconds):.3f}s"
    )
    if "- Worker wall time after process start:" not in markdown:
        markdown = markdown.replace(
            "- Total wall time:", worker_line + "\n- Total wall time:", 1
        )
    _atomic_write(markdown_path, markdown)


if __name__ == "__main__":
    raise SystemExit(main())
