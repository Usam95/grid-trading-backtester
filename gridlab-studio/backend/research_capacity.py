"""Workstation-bound research-capacity calibration and plan projection.

The qualification runner lives in ``tools/benchmark_ticket79.py`` because it
is an operator-facing measurement, not a request-time benchmark.  This module
contains the shared versioned workload declaration and the small read-only
adapter that lets reviewed execution plans surface the latest calibration.
It never invents a successful limit: absent, stale, or incomplete reports are
returned as explicitly unqualified.
"""

from __future__ import annotations

import hashlib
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
CAPACITY_REPORT_IDENTITY_SCHEMA = "ticket-79-capacity-report/v1"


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


def dependency_identity() -> str | None:
    """Identify the lockfiles that a capacity qualification depends on."""
    root = Path(__file__).resolve().parents[2]
    lockfiles = (
        Path("uv.lock"),
        Path("gridlab-studio/frontend-typed/pnpm-lock.yaml"),
        Path("gridlab-studio/frontend-research-v2/pnpm-lock.yaml"),
    )
    entries: dict[str, str] = {}
    for relative in lockfiles:
        path = root / relative
        try:
            entries[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None
    return content_identity("research-capacity-dependencies/v1", entries)


def _capacity_report_core(payload: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "schema_version",
        "workload_version",
        "workstation_identity",
        "workloads",
        "replay",
        "trial_families",
        "staged_family",
        "controls",
        "metadata",
        "navigation",
        "scaling_guard",
        "limits",
        "warnings",
    )
    return {key: payload[key] for key in keys if key in payload}


def capacity_report_identity(payload: dict[str, Any]) -> str:
    """Return the identity over immutable measured report inputs."""
    return content_identity(
        CAPACITY_REPORT_IDENTITY_SCHEMA, _capacity_report_core(payload)
    )


def declared_capacity_limit_ids() -> tuple[str, ...]:
    """Return every measured record required by the workload declaration."""
    return (
        "linear-bar-scaling",
        "replay-93000-bars",
        "replay-525600-bars",
        "trial-1-family",
        "trial-32-family",
        "trial-512-90-day",
        "staged-10000-family",
        "staged-10000-full-canonical-replay",
        "heartbeat-latency",
        "heartbeat-scaling",
        "job-metadata",
        "result-section-navigation",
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
    """Require the exact source revision used by the current implementation."""
    current_source_revision = _current_source_revision()
    del payload
    return bool(source_revision and current_source_revision and source_revision == current_source_revision)


def _report_integrity_errors(
    payload: dict[str, Any], calibration: ResearchCapacityCalibration
) -> list[str]:
    """Validate report identity, completion, workload coverage, and measurements."""
    errors: list[str] = []
    if payload.get("schema_version") != CAPACITY_QUALIFICATION_SCHEMA_VERSION:
        errors.append("capacity report schema version is unsupported")
    if payload.get("workload_version") != CAPACITY_WORKLOAD_VERSION:
        errors.append("capacity report workload version is unsupported")
    if payload.get("workloads") != declared_capacity_workloads():
        errors.append("capacity report workload declaration does not match the current declaration")
    completion = payload.get("completion")
    if not isinstance(completion, dict) or completion.get("status") != "COMPLETED" or completion.get("exit_code") != 0:
        errors.append("capacity report completion is incomplete or unsuccessful")
    environment = payload.get("environment")
    if not isinstance(environment, dict):
        errors.append("capacity report environment identity is missing")
    else:
        if environment.get("source_revision") != calibration.source_revision:
            errors.append("capacity report environment/source revision identities disagree")
        if environment.get("identity") != calibration.workstation_identity:
            errors.append("capacity report workstation identities disagree")
        if environment.get("git_status") not in {"clean", "dirty"}:
            errors.append("capacity report source status is missing")
        elif environment.get("git_status") == "dirty":
            errors.append("capacity report was measured from a dirty source tree")
        if type(environment.get("git_dirty_at_start")) is not bool:
            errors.append("capacity report dirty-source flag is missing")
        elif environment.get("git_dirty_at_start") != (environment.get("git_status") == "dirty"):
            errors.append("capacity report source status is inconsistent")
        expected_dependency = dependency_identity()
        if not expected_dependency or environment.get("dependency_identity") != expected_dependency:
            errors.append("capacity report dependency identity is missing or stale")
    environment_source = (
        payload.get("environment", {}).get("source_revision")
        if isinstance(payload.get("environment"), dict)
        else None
    )
    if calibration.source_revision != environment_source:
        errors.append("capacity calibration/source revision identities disagree")
    if calibration.workstation_identity != payload.get("workstation_identity"):
        errors.append("capacity calibration/workstation identities disagree")
    if calibration.report_identity != capacity_report_identity(payload):
        errors.append("capacity report identity does not match measured sections")
    raw_limits = payload.get("limits")
    if not isinstance(raw_limits, list):
        errors.append("capacity report limits are missing")
        raw_limits = []
    reported_ids = [item.get("workload_id") for item in raw_limits if isinstance(item, dict)]
    required_ids = list(declared_capacity_limit_ids())
    if sorted(reported_ids) != sorted(required_ids):
        errors.append("capacity report does not contain every declared workload record exactly once")
    try:
        report_limits = [ResearchCapacityLimit.model_validate(item) for item in raw_limits]
    except (TypeError, ValueError) as exc:
        errors.append(f"capacity report contains invalid workload records: {exc}")
        report_limits = []
    if [item.model_dump(mode="json") for item in report_limits] != [
        item.model_dump(mode="json") for item in calibration.limits
    ]:
        errors.append("capacity calibration limits disagree with report limits")
    for limit in report_limits:
        if limit.status == "PROVEN" and (
            limit.observed is None or limit.samples < 1 or limit.median is None
        ):
            errors.append(f"capacity workload {limit.workload_id} has incomplete proven evidence")
        if limit.status == "MISSED" and (
            limit.observed is None or limit.samples < 1 or limit.budget is None
        ):
            errors.append(f"capacity workload {limit.workload_id} has incomplete missed evidence")
        if limit.status == "UNQUALIFIED" and (
            limit.observed is not None or limit.samples != 0
        ):
            errors.append(f"capacity workload {limit.workload_id} has inconsistent unqualified evidence")
    replay = payload.get("replay")
    if not isinstance(replay, dict) or set(replay) != {
        str(item) for item in REPRESENTATIVE_BAR_COUNTS
    }:
        errors.append("capacity report replay records do not cover every declared bar workload")
    else:
        for workload_id, record in replay.items():
            expected = declared_capacity_workloads()["bar_workloads"].get(workload_id)
            if (
                not isinstance(record, dict)
                or not isinstance(expected, dict)
                or any(
                    key not in record
                    for key in ("bars", "warm_seconds", "operation_counts", "fingerprint_stable")
                )
                or record.get("bars") != expected.get("bars")
                or not isinstance(record.get("warm_seconds"), dict)
                or not isinstance(record.get("operation_counts"), dict)
                or type(record.get("fingerprint_stable")) is not bool
            ):
                errors.append(f"capacity replay record {workload_id} is incomplete")
    trial_families = payload.get("trial_families")
    if not isinstance(trial_families, dict) or set(trial_families) != {
        str(item) for item in REPRESENTATIVE_TRIAL_COUNTS
    }:
        errors.append("capacity report trial-family records do not cover every declared family")
    else:
        for workload_id, record in trial_families.items():
            expected = declared_capacity_workloads()["trial_workloads"].get(workload_id)
            if (
                not isinstance(record, dict)
                or not isinstance(expected, dict)
                or any(
                    key not in record
                    for key in ("trials", "elapsed_seconds", "completed_trials", "samples")
                )
                or record.get("trials") != expected.get("trials")
                or record.get("bars") != expected.get("bars")
            ):
                errors.append(f"capacity trial-family record {workload_id} is incomplete")
    staged = payload.get("staged_family")
    if not isinstance(staged, dict) or any(
        key not in staged
        for key in (
            "declared_trials",
            "compact_outcomes_retained",
            "finalist_evidence_count",
            "elapsed_seconds",
            "restart_safe",
            "full_canonical_replay_capacity",
        )
    ):
        errors.append("capacity report staged workload record is incomplete")
    elif (
        staged.get("declared_trials") != STAGED_TRIAL_COUNT
        or staged.get("compact_outcomes_retained") != STAGED_TRIAL_COUNT
        or staged.get("finalist_evidence_count")
        != declared_capacity_workloads()["staged_workload"]["finalist_replays"]
        or staged.get("full_canonical_replay_capacity") != "UNQUALIFIED"
        or type(staged.get("restart_safe")) is not bool
    ):
        errors.append("capacity report staged workload values disagree with the declaration")
    for key in ("controls", "metadata", "navigation", "scaling_guard"):
        if not isinstance(payload.get(key), dict):
            errors.append(f"capacity report {key} evidence is missing")
    if calibration.status == "QUALIFIED" and any(item.status != "PROVEN" for item in report_limits):
        errors.append("capacity report claims qualified status with non-proven workloads")
    if calibration.status == "PARTIALLY_QUALIFIED" and report_limits and all(
        item.status == "PROVEN" for item in report_limits
    ):
        errors.append("capacity report claims partial status with all workloads proven")
    return errors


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
    environment = payload.get("environment", {})
    if not isinstance(environment, dict):
        environment = {}
    source_revision = calibration.source_revision or str(
        environment.get("source_revision", "")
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
    integrity_errors = _report_integrity_errors(payload, calibration)
    if integrity_errors:
        return _unqualified("; ".join(integrity_errors))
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
    if calibration.status in {"UNQUALIFIED", "ENVIRONMENT_SPECIFIC"}:
        warnings.append("ETA is withheld because capacity evidence is not qualified for planning")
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
