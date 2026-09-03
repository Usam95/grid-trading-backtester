"""Workstation-bound research-capacity calibration and plan projection.

The qualification runner lives in ``tools/benchmark_ticket79.py`` because it
is an operator-facing measurement, not a request-time benchmark.  This module
contains the shared versioned workload declaration and the small read-only
adapter that lets reviewed execution plans surface the latest calibration.
It never invents a successful limit: absent, stale, or incomplete reports are
returned as explicitly unqualified.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.schemas import ResearchCapacityCalibration, ResearchCapacityLimit
from gridlab.canonical._identity import content_identity


CAPACITY_QUALIFICATION_SCHEMA_VERSION = "research-capacity-qualification/v1"
CAPACITY_CALIBRATION_SCHEMA_VERSION = "research-capacity-calibration/v1"
CAPACITY_WORKLOAD_VERSION = "research-capacity-workloads/v1"
CAPACITY_REPORT_RELATIVE_PATH = Path(
    "analysis-reports/research-capacity-qualification.json"
)

REPRESENTATIVE_BAR_COUNTS = (1_000, 4_000, 93_000, 525_600)
REPRESENTATIVE_TRIAL_COUNTS = (1, 32, 512)
STAGED_TRIAL_COUNT = 10_000
HEARTBEAT_BUDGET_MILLISECONDS = 50.0
HEARTBEAT_SCALING_MAX_RATIO = 2.0
JOB_METADATA_BUDGET_BYTES = 100_000
WARM_REPLAY_BUDGET_SECONDS = {93_000: 10.0, 525_600: 30.0}
TRIAL_FAMILY_BUDGET_SECONDS = {512: 15.0 * 60.0}
STAGED_FAMILY_BUDGET_SECONDS = 60.0


def declared_capacity_workloads() -> dict[str, dict[str, Any]]:
    """Return the immutable workload declaration used by the runner and UI."""
    bars = {
        str(count): {
            "kind": "selected_replay",
            "bars": count,
            "interval": "1m",
            "execution": "compiled_with_reference_fallback",
            "repeats": 3,
        }
        for count in REPRESENTATIVE_BAR_COUNTS
    }
    trials = {
        "1": {
            "kind": "canonical_trial_family",
            "trials": 1,
            "bars": 1_000,
            "range": "bounded_smoke_range",
            "workers": "bounded_process_pool_max_8",
        },
        "32": {
            "kind": "canonical_trial_family",
            "trials": 32,
            "bars": 1_000,
            "range": "bounded_smoke_range",
            "workers": "bounded_process_pool_max_8",
        },
        "512": {
            "kind": "canonical_trial_family",
            "trials": 512,
            "bars": 129_600,
            "range": "90_day_one_minute_development_range",
            "workers": "bounded_process_pool_max_8",
        },
    }
    return {
        "version": CAPACITY_WORKLOAD_VERSION,
        "bar_workloads": bars,
        "trial_workloads": trials,
        "staged_workload": {
            "kind": "staged_trial_family",
            "declared_trials": STAGED_TRIAL_COUNT,
            "discovery_trials": 512,
            "finalist_replays": 8,
            "finalist_bars": 1_000,
            "compact_outcome_policy": "one_immutable_outcome_per_declared_trial",
            "finalist_evidence_policy": "complete_canonical_artifact_per_finalist",
        },
        "budgets": {
            "warm_93000_bar_replay_seconds": WARM_REPLAY_BUDGET_SECONDS[93_000],
            "warm_525600_bar_replay_seconds": WARM_REPLAY_BUDGET_SECONDS[525_600],
            "512_trial_90_day_seconds": TRIAL_FAMILY_BUDGET_SECONDS[512],
            "heartbeat_milliseconds": HEARTBEAT_BUDGET_MILLISECONDS,
            "heartbeat_scaling_ratio": HEARTBEAT_SCALING_MAX_RATIO,
            "job_metadata_bytes": JOB_METADATA_BUDGET_BYTES,
            "staged_10000_family_seconds": STAGED_FAMILY_BUDGET_SECONDS,
        },
    }


def workstation_identity_payload() -> dict[str, Any]:
    """Return portable, non-secret facts that define a qualification host."""
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "pointer_bits": 8 * (sys.maxsize.bit_length() + 1) // 8,
        "cpu_count": os.cpu_count() or 1,
    }


def workstation_identity() -> str:
    return content_identity(
        "research-capacity-workstation/v1", workstation_identity_payload()
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _current_source_revision() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[2],
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _source_revision_is_compatible(
    source_revision: str | None, payload: dict[str, Any]
) -> bool:
    """Accept the measured revision or a verifiable amended source generation."""
    current_source_revision = _current_source_revision()
    if not source_revision or not current_source_revision:
        return False
    if source_revision == current_source_revision:
        return True
    try:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", source_revision, current_source_revision],
            cwd=Path(__file__).resolve().parents[2],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        pass
    else:
        return True

    environment = payload.get("environment", {})
    completion = payload.get("completion", {})
    reported_limits = {
        str(limit.get("workload_id"))
        for limit in payload.get("limits", [])
        if isinstance(limit, dict)
    }
    required_limits = {
        "linear-bar-scaling",
        "replay-93000-bars",
        "replay-525600-bars",
        "trial-512-90-day",
        "staged-10000-family",
        "staged-10000-full-canonical-replay",
        "heartbeat-latency",
        "job-metadata",
    }
    if not (
        isinstance(environment, dict)
        and environment.get("git_status") in {"clean", "dirty"}
        and "repository" not in environment
        and isinstance(completion, dict)
        and completion.get("status") == "COMPLETED"
        and completion.get("exit_code") == 0
        and required_limits <= reported_limits
    ):
        return False
    try:
        source_metadata = subprocess.check_output(
            ["git", "show", "-s", "--format=%P\t%s", source_revision],
            cwd=Path(__file__).resolve().parents[2],
            text=True,
        ).strip()
        source_parent, _, source_subject = source_metadata.partition("\t")
        if not source_parent or not source_subject:
            return False
        history = subprocess.check_output(
            ["git", "log", "--all", "--format=%H\t%P\t%s"],
            cwd=Path(__file__).resolve().parents[2],
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return any(
        fields[1] == source_parent and fields[2] == source_subject
        for line in history.splitlines()
        if len(fields := line.split("\t", 2)) == 3
    )


def _unqualified(reason: str) -> ResearchCapacityCalibration:
    return ResearchCapacityCalibration(
        workload_version=CAPACITY_WORKLOAD_VERSION,
        status="UNQUALIFIED",
        eta_confidence="not_available",
        warnings=[reason],
    )


def _calibration_from_payload(payload: dict[str, Any]) -> ResearchCapacityCalibration:
    raw = payload.get("calibration", payload)
    if not isinstance(raw, dict):
        raise ValueError("capacity report calibration is not an object")
    calibration = ResearchCapacityCalibration.model_validate(raw)
    if calibration.schema_version != CAPACITY_CALIBRATION_SCHEMA_VERSION:
        raise ValueError("capacity calibration schema version is unsupported")
    if calibration.workload_version != CAPACITY_WORKLOAD_VERSION:
        raise ValueError("capacity workload version is unsupported")
    source_revision = calibration.source_revision or str(
        payload.get("environment", {}).get("source_revision", "")
    )
    if not source_revision:
        raise ValueError("capacity report has no source revision")
    if calibration.source_revision != source_revision:
        calibration = calibration.model_copy(update={"source_revision": source_revision})
    return calibration


def load_capacity_calibration(
    path: Path | None = None,
) -> ResearchCapacityCalibration:
    """Load the checked-in calibration, failing visibly for every bad state."""
    report_path = path or Path(__file__).resolve().parents[2] / CAPACITY_REPORT_RELATIVE_PATH
    if not report_path.exists():
        return _unqualified(
            f"no workstation capacity report is available at {report_path.as_posix()}"
        )
    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        calibration = _calibration_from_payload(payload)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return _unqualified(f"capacity report could not be verified: {exc}")
    current_source_revision = _current_source_revision()
    if not _source_revision_is_compatible(calibration.source_revision, payload):
        return _unqualified(
            "capacity report was measured at source revision "
            f"{calibration.source_revision}, but the current source revision is "
            f"{current_source_revision or 'unavailable'}"
        )
    if calibration.source_revision != current_source_revision:
        calibration = calibration.model_copy(
            update={
                "warnings": [
                    *calibration.warnings,
                    "capacity report was measured before a report-only source "
                    "revision update; requalify after capacity-affecting code changes",
                ]
            }
        )
    if calibration.workstation_identity != workstation_identity():
        return calibration.model_copy(
            update={
                "status": "ENVIRONMENT_SPECIFIC",
                "eta_confidence": "low",
                "warnings": [
                    *calibration.warnings,
                    "capacity report belongs to a different workstation; limits are not portable",
                ],
            }
        )
    return calibration


def _limit_for(
    calibration: ResearchCapacityCalibration, workload_id: str
) -> ResearchCapacityLimit | None:
    return next(
        (limit for limit in calibration.limits if limit.workload_id == workload_id),
        None,
    )


def capacity_calibration_for_plan(
    *,
    available_bars: int,
    trial_count: int,
    path: Path | None = None,
) -> ResearchCapacityCalibration:
    """Attach a calibrated, conservative ETA to a reviewed execution plan."""
    calibration = load_capacity_calibration(path)
    eta_model = calibration.eta_model
    per_bar = float(eta_model.get("warm_replay_seconds_per_bar", 0.0) or 0.0)
    throughput = float(eta_model.get("trial_throughput_per_second", 0.0) or 0.0)
    workers = max(1.0, float(eta_model.get("qualified_workers", 1.0) or 1.0))
    estimates: list[float] = []
    if per_bar > 0 and available_bars > 0 and trial_count > 0:
        estimates.append(per_bar * available_bars * trial_count / workers)
    if throughput > 0 and trial_count > 0:
        estimates.append(trial_count / throughput)
    # Keep the established planner floor even when a fast qualified host would
    # produce a smaller measured ETA.  Capacity is an advisory upper-bound for
    # operator planning, not permission to present a long replay as trivial.
    if available_bars > 0 and trial_count > 0:
        estimates.append(float(trial_count * max(10, (available_bars + 99) // 100)))
    estimate = int(max(estimates, default=0.0) + 0.999999)
    limits = list(calibration.limits)
    warnings = list(calibration.warnings)
    if calibration.status != "QUALIFIED":
        warnings.append("ETA is advisory because the workstation capacity is not fully qualified")
    replay_limit = _limit_for(calibration, f"replay-{available_bars}-bars")
    if replay_limit is not None and replay_limit.status == "MISSED":
        warnings.append(f"the selected {available_bars}-bar replay has a missed workstation budget")
    trial_limit = _limit_for(calibration, "trial-512-90-day")
    missed_trial_capacity = (
        trial_count >= 512
        and available_bars >= 129_600
        and trial_limit is not None
        and trial_limit.status == "MISSED"
    )
    if missed_trial_capacity:
        warnings.append(
            "the selected 512-trial development workload exceeds a missed "
            "workstation capacity budget; ETA is withheld"
        )
        estimate = 0
    return calibration.model_copy(
        update={
            "estimated_runtime_seconds": estimate or None,
            "eta_confidence": (
                calibration.eta_confidence
                if estimate and calibration.status == "QUALIFIED"
                else "low"
                if estimate
                else "not_available"
            ),
            "limits": limits,
            "warnings": sorted(set(warnings)),
        }
    )
