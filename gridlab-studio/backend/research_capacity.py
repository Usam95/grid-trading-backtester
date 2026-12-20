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
import math
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence, cast

from backend.schemas import ResearchCapacityCalibration, ResearchCapacityLimit
from gridlab.canonical._identity import content_identity
from gridlab.research.development_holdout import (
    CONTRACT_SCHEMA as DEVELOPMENT_CALENDAR_SCHEMA,
    HOLDOUT_MONTHS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    derive_window_contract,
)


CAPACITY_QUALIFICATION_SCHEMA_VERSION = "research-capacity-qualification/v1"
CAPACITY_CALIBRATION_SCHEMA_VERSION = "research-capacity-calibration/v1"
CAPACITY_WORKLOAD_VERSION = "research-capacity-workloads/v2"
CAPACITY_REPORT_RELATIVE_PATH = Path(
    "analysis-reports/research-capacity-qualification.json"
)
SELECTED_CAPACITY_RECEIPT_SCHEMA_VERSION = "selected-search-capacity-receipt/v1"
SELECTED_CAPACITY_RECEIPT_IDENTITY_SCHEMA = (
    "selected-search-capacity-receipt-identity/v1"
)
SELECTED_CAPACITY_RECEIPT_RELATIVE_PATH = Path(
    "gridlab-studio/.studio/research/selected-search-capacity-qualification.json"
)
MAX_SELECTED_CAPACITY_RECEIPT_BYTES = 256_000
TICKET118_SOURCE_START = datetime(2023, 4, 1, tzinfo=timezone.utc)
TICKET118_DEVELOPMENT_CALENDAR = derive_window_contract(
    TICKET118_SOURCE_START,
    training_months=TRAIN_MONTHS,
    rolling_folds=ROLLING_FOLDS,
    test_months=TEST_MONTHS,
    holdout_months=HOLDOUT_MONTHS,
)
TICKET118_DEVELOPMENT_START = datetime.fromisoformat(
    TICKET118_DEVELOPMENT_CALENDAR["development"]["start"]
)
TICKET118_DEVELOPMENT_END = datetime.fromisoformat(
    TICKET118_DEVELOPMENT_CALENDAR["development"]["end_exclusive"]
)
TICKET118_DEVELOPMENT_CALENDAR_IDENTITY = content_identity(
    DEVELOPMENT_CALENDAR_SCHEMA, TICKET118_DEVELOPMENT_CALENDAR
)

REPRESENTATIVE_BAR_COUNTS = (1_000, 4_000, 93_000, 525_600)
REPRESENTATIVE_TRIAL_COUNTS = (1, 32)
STAGED_TRIAL_COUNT = 10_000
HEARTBEAT_BUDGET_MILLISECONDS = 50.0
HEARTBEAT_SCALING_MAX_RATIO = 2.0
JOB_METADATA_BUDGET_BYTES = 100_000
WARM_REPLAY_BUDGET_SECONDS = {93_000: 10.0, 525_600: 30.0}
TRIAL_FAMILY_BUDGET_SECONDS = {32: 15.0 * 60.0}
STAGED_FAMILY_BUDGET_SECONDS = 60.0
CAPACITY_REPORT_IDENTITY_SCHEMA = "ticket-79-capacity-report/v1"
CAPACITY_BOUNDARY_VERSION = "research-capacity-boundaries/v1"
CAPACITY_IMPLEMENTATION_IDENTITY_SCHEMA = "research-capacity-implementation/v5"
_CAPACITY_IMPLEMENTATION_SOURCE_PATHS = (
    Path("gridlab-studio/backend/research_capacity.py"),
    Path("gridlab-studio/backend/research_search.py"),
    Path("gridlab-studio/backend/research_search_service.py"),
    Path("gridlab-studio/backend/research_search_parallel.py"),
    Path("gridlab-studio/backend/research_error_catalog.py"),
    Path("gridlab-studio/backend/research_shared_market_bars.py"),
    Path("gridlab-studio/backend/research_cache.py"),
    Path("gridlab-studio/backend/research_artifacts.py"),
    Path("gridlab-studio/backend/research_identity.py"),
    Path("gridlab-studio/backend/studio_runs.py"),
    Path("gridlab-studio/backend/schemas.py"),
    Path("gridlab-studio/backend/app.py"),
    Path("gridlab/src/gridlab/engine/compiled.py"),
    Path("gridlab/src/gridlab/canonical"),
    # This explicit local-import closure covers the authoritative Search worker,
    # package initialization, the GridLab run/evidence adapter, and the Results
    # artifact-navigation path.
    # Keep it in sync with test_search_executor_import_closure_is_capacity_scoped.
    Path("gridlab-studio/backend/__init__.py"),
    Path("gridlab-studio/backend/benchmark_registry.py"),
    Path("gridlab-studio/backend/gridlab_runs.py"),
    Path("gridlab-studio/backend/presets.py"),
    Path("gridlab-studio/backend/research_admissibility.py"),
    Path("gridlab-studio/backend/research_configurations.py"),
    Path("gridlab-studio/backend/research_results.py"),
    Path("gridlab-studio/backend/research_grid_trade_evidence.py"),
    Path("gridlab-studio/backend/research_static_feasibility.py"),
    Path("gridlab-studio/backend/research_timing.py"),
    Path("gridlab-studio/backend/service.py"),
    Path("gridlab-studio/backend/studio_analysis.py"),
    Path("gridlab-studio/backend/studio_panels.py"),
    Path("gridlab/src/gridlab/__init__.py"),
    Path("gridlab/src/gridlab/_version.py"),
    Path("gridlab/src/gridlab/accounting/__init__.py"),
    Path("gridlab/src/gridlab/accounting/allocation.py"),
    Path("gridlab/src/gridlab/accounting/ledger.py"),
    Path("gridlab/src/gridlab/api/facade.py"),
    Path("gridlab/src/gridlab/research/holdout_exposure.py"),
    Path("gridlab/src/gridlab/research/methodology.py"),
    Path("gridlab/src/gridlab/research/panel_constants.py"),
    Path("gridlab/src/gridlab/research/parameter_space.py"),
    Path("gridlab/src/gridlab/api/__init__.py"),
    Path("gridlab/src/gridlab/api/canonical_translation.py"),
    Path("gridlab/src/gridlab/config/__init__.py"),
    Path("gridlab/src/gridlab/config/config.py"),
    Path("gridlab/src/gridlab/config/models.py"),
    Path("gridlab/src/gridlab/config/regime.py"),
    Path("gridlab/src/gridlab/core/actions.py"),
    Path("gridlab/src/gridlab/core/__init__.py"),
    Path("gridlab/src/gridlab/core/enums.py"),
    Path("gridlab/src/gridlab/core/events.py"),
    Path("gridlab/src/gridlab/core/models.py"),
    Path("gridlab/src/gridlab/data/__init__.py"),
    Path("gridlab/src/gridlab/data/binance_archive.py"),
    Path("gridlab/src/gridlab/data/binance_catalog.py"),
    Path("gridlab/src/gridlab/data/binance_high_frequency.py"),
    Path("gridlab/src/gridlab/data/binance_panel.py"),
    Path("gridlab/src/gridlab/data/derived_interval.py"),
    Path("gridlab/src/gridlab/data/loaders.py"),
    Path("gridlab/src/gridlab/data/source.py"),
    Path("gridlab/src/gridlab/engine/engine.py"),
    Path("gridlab/src/gridlab/engine/__init__.py"),
    Path("gridlab/src/gridlab/engine/projection_accounting.py"),
    Path("gridlab/src/gridlab/execution/__init__.py"),
    Path("gridlab/src/gridlab/execution/constraints.py"),
    Path("gridlab/src/gridlab/execution/exchange_rules.py"),
    Path("gridlab/src/gridlab/execution/fees.py"),
    Path("gridlab/src/gridlab/execution/fills.py"),
    Path("gridlab/src/gridlab/execution/margin.py"),
    Path("gridlab/src/gridlab/execution/slippage.py"),
    Path("gridlab/src/gridlab/indicators/indicators.py"),
    Path("gridlab/src/gridlab/indicators/__init__.py"),
    Path("gridlab/src/gridlab/indicators/regime.py"),
    Path("gridlab/src/gridlab/indicators/rolling.py"),
    Path("gridlab/src/gridlab/research/regime_evidence.py"),
    Path("gridlab/src/gridlab/research/__init__.py"),
    Path("gridlab/src/gridlab/research/adverse_execution.py"),
    Path("gridlab/src/gridlab/research/candidate_selection.py"),
    Path("gridlab/src/gridlab/research/development_holdout.py"),
    Path("gridlab/src/gridlab/research/execution_identity.py"),
    Path("gridlab/src/gridlab/research/execution_policy.py"),
    Path("gridlab/src/gridlab/research/grid_search.py"),
    Path("gridlab/src/gridlab/research/holdout_package.py"),
    Path("gridlab/src/gridlab/research/monte_carlo.py"),
    Path("gridlab/src/gridlab/research/panel_robustness.py"),
    Path("gridlab/src/gridlab/research/qualification_policy.py"),
    Path("gridlab/src/gridlab/research/regime_classifiers.py"),
    Path("gridlab/src/gridlab/research/robustness.py"),
    Path("gridlab/src/gridlab/research/transition_posture.py"),
    Path("gridlab/src/gridlab/research/walk_forward.py"),
    Path("gridlab/src/gridlab/results/__init__.py"),
    Path("gridlab/src/gridlab/results/benchmarks.py"),
    Path("gridlab/src/gridlab/results/metrics.py"),
    Path("gridlab/src/gridlab/results/report.py"),
    Path("gridlab/src/gridlab/strategy/base.py"),
    Path("gridlab/src/gridlab/strategy/__init__.py"),
    Path("gridlab/src/gridlab/strategy/grid.py"),
    Path("gridlab/src/gridlab/strategy/policies/base.py"),
    Path("gridlab/src/gridlab/strategy/policies/__init__.py"),
    Path("gridlab/src/gridlab/strategy/policies/filters.py"),
    Path("gridlab/src/gridlab/strategy/policies/range.py"),
    Path("gridlab/src/gridlab/strategy/policies/recenter.py"),
    Path("gridlab/src/gridlab/strategy/policies/regime_aware.py"),
    Path("gridlab/src/gridlab/strategy/policies/sizing.py"),
    Path("gridlab/src/gridlab/strategy/policies/sltp.py"),
    Path("gridlab/src/gridlab/strategy/policies/spacing.py"),
    Path("gridlab/src/gridlab/strategy/regime_transition.py"),
)
_CAPACITY_DEPENDENCY_LOCKFILES = (Path("uv.lock"),)
_CAPACITY_DEPENDENCY_IDENTITY_SCHEMA = "research-capacity-dependencies/v2"

# These are deliberately conservative admission facts, not a second execution
# implementation.  The long replay measurements prove one selected canonical
# replay through 525,600 bars; the measured multi-trial family proves only the
# 90-day/32-trial envelope.  The staged 10,000-trial result is compact
# orchestration evidence and must not admit 10,000 canonical replays.
MAX_SUPPORTED_SELECTED_REPLAY_BARS = 525_600
MAX_SUPPORTED_SEARCH_BARS = 129_600
MAX_SUPPORTED_CANONICAL_TRIALS = 32
MAX_SUPPORTED_FINALISTS = 8
MAX_HEAVY_CONCURRENCY = 1
MAX_COMPACT_DECLARED_TRIALS = 10_000


def declared_capacity_boundaries() -> dict[str, Any]:
    """Return the explicit workload classes enforced before execution.

    A class describes an operating boundary, not a promise that every
    configuration inside it is economically useful.  ``bounded`` means the
    canonical path is admitted only inside the listed envelope and remains
    workstation-specific; ``unqualified`` is intentionally not executable.
    """

    return {
        "version": CAPACITY_BOUNDARY_VERSION,
        "resource_assumptions": {
            "heavy_job_concurrency": MAX_HEAVY_CONCURRENCY,
            "process_workers": "bounded_process_pool_max_8",
            "operator_status_payload": "compact_lifecycle_projection",
            "capacity_evidence": "single_declared_workstation_only",
            "storage_admission": "estimated_only; no disk-headroom claim",
        },
        "workload_classes": {
            "selected-canonical-replay": {
                "status": "BOUNDED",
                "range_max_bars": MAX_SUPPORTED_SELECTED_REPLAY_BARS,
                "trial_count": 1,
                "stage": "selected_configuration",
                "fidelity": "canonical_strict_replay",
                "concurrency": MAX_HEAVY_CONCURRENCY,
                "expected_artifact_size": "range_scaled_backend_estimate",
                "resource_assumption": "warm_525600_bar_replay_measurement",
            },
            "bounded-canonical-search": {
                "status": "BOUNDED",
                "range_max_bars": MAX_SUPPORTED_SEARCH_BARS,
                "canonical_replay_trial_count_max": MAX_SUPPORTED_CANONICAL_TRIALS,
                "stage": "discovery_plus_bounded_finalists",
                "fidelity": "canonical_strict_replay",
                "finalist_count_max": MAX_SUPPORTED_FINALISTS,
                "concurrency": MAX_HEAVY_CONCURRENCY,
                "expected_artifact_size": "section_first_immutable_artifact",
                "resource_assumption": "32_trial_90_day_measurement",
            },
            "compact-staged-family": {
                "status": "BOUNDED",
                "declared_trial_count_max": MAX_COMPACT_DECLARED_TRIALS,
                "canonical_replay_trial_count_max": MAX_SUPPORTED_CANONICAL_TRIALS,
                "canonical_replay_count_includes": "discovery_refinement_and_finalist_replays",
                "stage": "compact_outcomes_with_bounded_canonical_subset",
                "fidelity": "compact_outcomes_are_not_economic_replay",
                "concurrency": MAX_HEAVY_CONCURRENCY,
                "expected_artifact_size": "compact_outcomes_plus_finalist_artifacts",
                "resource_assumption": "10k_compact_probe_and_32_trial_production_path",
            },
            "full-canonical-10000-trial-replay": {
                "status": "UNQUALIFIED",
                "range_max_bars": MAX_SUPPORTED_SEARCH_BARS,
                "trial_count": MAX_COMPACT_DECLARED_TRIALS,
                "stage": "all_trials_canonical_replay",
                "fidelity": "canonical_strict_replay",
                "concurrency": MAX_HEAVY_CONCURRENCY,
                "expected_artifact_size": "not_measured",
                "resource_assumption": "no_qualification_evidence",
            },
        },
        "heartbeat_and_metadata": {
            "heartbeat_target_milliseconds": HEARTBEAT_BUDGET_MILLISECONDS,
            "heartbeat_policy": "bounded_lifecycle_status_with_slow_and_stale_states",
            "full_snapshot_target_bytes": JOB_METADATA_BUDGET_BYTES,
            "operator_projection_policy": "never_load_full_trial_ledger",
        },
    }


def _normalized_text_file_digest(path: Path) -> str:
    """Hash text inputs independently of Git checkout line-ending conversion."""
    normalized = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalized).hexdigest()


def capacity_implementation_identity(root: Path | None = None) -> str | None:
    """Identify the source scope that can change this admission decision.

    The checked-in report cannot name its eventual commit SHA because the
    report itself is part of that commit.  This content identity closes that
    bootstrap gap while still invalidating evidence when the capacity or
    canonical research implementation changes.  Unrelated dirty workspace
    files are intentionally outside this scope and are reported separately.
    """

    repository_root = root or Path(__file__).resolve().parents[2]
    entries: dict[str, str] = {}
    for relative in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS:
        path = repository_root / relative
        try:
            if path.is_dir():
                files = sorted(item for item in path.rglob("*.py") if item.is_file())
            else:
                files = [path]
            for item in files:
                entries[item.relative_to(repository_root).as_posix()] = (
                    _normalized_text_file_digest(item)
                )
        except OSError:
            return None
    return content_identity(CAPACITY_IMPLEMENTATION_IDENTITY_SCHEMA, entries)


def declared_capacity_workloads() -> dict[str, Any]:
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
            "discovery_trials": 32,
            "finalist_replays": 8,
            "finalist_bars": 1_000,
            "compact_outcome_policy": "one_immutable_outcome_per_declared_trial",
            "finalist_evidence_policy": "complete_canonical_artifact_per_finalist",
        },
        "budgets": {
            "warm_93000_bar_replay_seconds": WARM_REPLAY_BUDGET_SECONDS[93_000],
            "warm_525600_bar_replay_seconds": WARM_REPLAY_BUDGET_SECONDS[525_600],
            "32_trial_90_day_seconds": TRIAL_FAMILY_BUDGET_SECONDS[32],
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


def dependency_identity(root: Path | None = None) -> str | None:
    """Identify backend Python dependencies that can affect Search capacity."""
    repository_root = root or Path(__file__).resolve().parents[2]
    entries: dict[str, str] = {}
    for relative in _CAPACITY_DEPENDENCY_LOCKFILES:
        path = repository_root / relative
        try:
            entries[relative.as_posix()] = _normalized_text_file_digest(path)
        except OSError:
            return None
    return content_identity(_CAPACITY_DEPENDENCY_IDENTITY_SCHEMA, entries)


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
        "capacity_boundary",
        "qualification",
    )
    return {key: payload[key] for key in keys if key in payload}


def capacity_report_identity(payload: dict[str, Any]) -> str:
    """Return the identity over immutable measured report inputs."""
    return content_identity(
        CAPACITY_REPORT_IDENTITY_SCHEMA, _capacity_report_core(payload)
    )


def declared_capacity_limit_ids() -> tuple[str, ...]:
    """Return every measured record required by a capacity report."""
    return (
        "linear-bar-scaling",
        "replay-93000-bars",
        "replay-525600-bars",
        "trial-1-family",
        "trial-32-90-day",
        "staged-10000-family",
        "staged-production-bounded-family",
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
    """Require the measured source or its exact execution-scope identity.

    A checked-in report is necessarily created before the commit that carries
    it.  The scoped implementation identity lets that report remain reusable
    after the report-only commit while still invalidating it when canonical
    research or admission code changes.  A plain old report without the scope
    identity retains the stricter revision check for compatibility.
    """
    current_source_revision = _current_source_revision()
    environment = payload.get("environment")
    if isinstance(environment, dict):
        measured_scope = environment.get("capacity_implementation_identity")
        current_scope = capacity_implementation_identity()
        if measured_scope:
            return bool(current_scope and measured_scope == current_scope)
    return bool(
        source_revision
        and current_source_revision
        and source_revision == current_source_revision
    )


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
        errors.append(
            "capacity report workload declaration does not match the current declaration"
        )
    completion = payload.get("completion")
    if (
        not isinstance(completion, dict)
        or completion.get("status") != "COMPLETED"
        or completion.get("exit_code") != 0
    ):
        errors.append("capacity report completion is incomplete or unsuccessful")
    environment = payload.get("environment")
    if not isinstance(environment, dict):
        errors.append("capacity report environment identity is missing")
    else:
        if environment.get("source_revision") != calibration.source_revision:
            errors.append(
                "capacity report environment/source revision identities disagree"
            )
        if environment.get("identity") != calibration.workstation_identity:
            errors.append("capacity report workstation identities disagree")
        if environment.get("git_status") not in {"clean", "dirty"}:
            errors.append("capacity report source status is missing")
        elif environment.get("git_status") == "dirty" and environment.get(
            "capacity_scope_status"
        ) not in {"clean", "measured-working-tree"}:
            errors.append("capacity report was measured from a dirty source tree")
        if type(environment.get("git_dirty_at_start")) is not bool:
            errors.append("capacity report dirty-source flag is missing")
        elif environment.get("git_dirty_at_start") != (
            environment.get("git_status") == "dirty"
        ):
            errors.append("capacity report source status is inconsistent")
        if environment.get("capacity_scope_status") == "clean":
            expected_scope = capacity_implementation_identity()
            if environment.get("capacity_implementation_identity") != expected_scope:
                errors.append(
                    "capacity report capacity-scope identity is missing or stale"
                )
        expected_dependency = dependency_identity()
        if (
            not expected_dependency
            or environment.get("dependency_identity") != expected_dependency
        ):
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
    reported_ids = [
        item["workload_id"]
        for item in raw_limits
        if isinstance(item, dict) and isinstance(item.get("workload_id"), str)
    ]
    required_ids = list(declared_capacity_limit_ids())
    if sorted(reported_ids) != sorted(required_ids):
        errors.append(
            "capacity report does not contain every declared workload record exactly once"
        )
    try:
        report_limits = [
            ResearchCapacityLimit.model_validate(item) for item in raw_limits
        ]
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
            errors.append(
                f"capacity workload {limit.workload_id} has incomplete proven evidence"
            )
        if limit.status == "MISSED" and (
            limit.observed is None or limit.samples < 1 or limit.budget is None
        ):
            errors.append(
                f"capacity workload {limit.workload_id} has incomplete missed evidence"
            )
        if limit.status == "UNQUALIFIED" and (
            limit.observed is not None or limit.samples != 0
        ):
            errors.append(
                f"capacity workload {limit.workload_id} has inconsistent unqualified evidence"
            )
    replay = payload.get("replay")
    if not isinstance(replay, dict) or set(replay) != {
        str(item) for item in REPRESENTATIVE_BAR_COUNTS
    }:
        errors.append(
            "capacity report replay records do not cover every declared bar workload"
        )
    else:
        for workload_id, record in replay.items():
            expected = declared_capacity_workloads()["bar_workloads"].get(workload_id)
            if (
                not isinstance(record, dict)
                or not isinstance(expected, dict)
                or any(
                    key not in record
                    for key in (
                        "bars",
                        "warm_seconds",
                        "operation_counts",
                        "fingerprint_stable",
                    )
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
        errors.append(
            "capacity report trial-family records do not cover every declared family"
        )
    else:
        for workload_id, record in trial_families.items():
            expected = declared_capacity_workloads()["trial_workloads"].get(workload_id)
            if (
                not isinstance(record, dict)
                or not isinstance(expected, dict)
                or any(
                    key not in record
                    for key in (
                        "trials",
                        "elapsed_seconds",
                        "completed_trials",
                        "samples",
                    )
                )
                or record.get("trials") != expected.get("trials")
                or record.get("bars") != expected.get("bars")
            ):
                errors.append(
                    f"capacity trial-family record {workload_id} is incomplete"
                )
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
        errors.append(
            "capacity report staged workload values disagree with the declaration"
        )
    for key in ("controls", "metadata", "navigation", "scaling_guard"):
        if not isinstance(payload.get(key), dict):
            errors.append(f"capacity report {key} evidence is missing")
    if calibration.status == "QUALIFIED" and any(
        item.status != "PROVEN" for item in report_limits
    ):
        errors.append(
            "capacity report claims qualified status with non-proven workloads"
        )
    if (
        calibration.status == "PARTIALLY_QUALIFIED"
        and report_limits
        and all(item.status == "PROVEN" for item in report_limits)
    ):
        errors.append("capacity report claims partial status with all workloads proven")
    if calibration.status == "BOUNDED":
        if payload.get("capacity_boundary") != declared_capacity_boundaries():
            errors.append(
                "bounded capacity report does not match the enforced workload boundary"
            )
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
        calibration = calibration.model_copy(
            update={"source_revision": source_revision}
        )
    return calibration


def load_capacity_calibration(
    path: Path | None = None,
) -> ResearchCapacityCalibration:
    """Load the checked-in calibration, failing visibly for every bad state."""
    report_path = (
        path or Path(__file__).resolve().parents[2] / CAPACITY_REPORT_RELATIVE_PATH
    )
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


def selected_configuration_capacity_scope(
    *,
    dataset_identity: str,
    range_identity: str,
    benchmark_artifact_ids: Sequence[str],
    requested_start: datetime,
    requested_end: datetime,
    planned_engine_configuration_identity: str,
    effective_configuration_identity: str,
    execution_policy_identity: str,
    engine_identity: str,
    range_length_bars: int,
    source_revision: str | None = None,
) -> dict[str, Any]:
    """Build the exact scope a selected-only receipt is allowed to admit."""
    if requested_start.tzinfo is None or requested_end.tzinfo is None:
        raise ValueError("selected capacity range timestamps must be timezone aware")
    start = requested_start.astimezone(timezone.utc)
    end = requested_end.astimezone(timezone.utc)
    development_range = ticket118_development_range(start, end)
    if development_range is None:
        raise ValueError("selected capacity range is outside Ticket 118 development")
    current_source_revision = _current_source_revision() or ""
    measured_source_revision = source_revision or ""
    scope = {
        "execution_mode": "selected_configuration",
        "trial_count": 1,
        "strict_replay": True,
        "data_scope": "verified_development_only",
        "adaptive_execution": False,
        "diagnostic_mode": False,
        "automatic_retries": 0,
        "max_workers": 1,
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "benchmark_artifact_ids": sorted(str(item) for item in benchmark_artifact_ids),
        "requested_start": development_range["start"],
        "requested_end_exclusive": development_range["end_exclusive"],
        "development_calendar_identity": TICKET118_DEVELOPMENT_CALENDAR_IDENTITY,
        "planned_engine_configuration_identity": planned_engine_configuration_identity,
        "effective_configuration_identity": effective_configuration_identity,
        "execution_policy_identity": execution_policy_identity,
        "engine_identity": engine_identity,
        "range_length_bars": max(0, int(range_length_bars)),
        "source_revision": (
            measured_source_revision
            if measured_source_revision == current_source_revision
            else ""
        ),
        "source_implementation_identity": capacity_implementation_identity() or "",
        "dependency_identity": dependency_identity() or "",
        "workstation_identity": workstation_identity(),
    }
    scope["scope_identity"] = content_identity(
        "selected-search-capacity-scope/v1", scope
    )
    return scope


def ticket118_development_range(
    start: datetime, end_exclusive: datetime
) -> dict[str, str] | None:
    """Prove a half-open selection lies wholly inside Ticket 118 development."""
    if start.tzinfo is None or end_exclusive.tzinfo is None:
        return None
    start = start.astimezone(timezone.utc)
    end_exclusive = end_exclusive.astimezone(timezone.utc)
    if not (
        TICKET118_DEVELOPMENT_START <= start < end_exclusive
        and end_exclusive <= TICKET118_DEVELOPMENT_END
        and start.second == 0
        and start.microsecond == 0
        and end_exclusive.second == 0
        and end_exclusive.microsecond == 0
        and (end_exclusive - start).total_seconds() % 60 == 0
    ):
        return None
    return {
        "start": start.isoformat(),
        "end_exclusive": end_exclusive.isoformat(),
        "calendar_identity": TICKET118_DEVELOPMENT_CALENDAR_IDENTITY,
    }


def selected_capacity_receipt_identity(payload: dict[str, Any]) -> str:
    """Digest a selected-capacity receipt without its self-referential field."""
    core = {key: value for key, value in payload.items() if key != "receipt_identity"}
    return content_identity(SELECTED_CAPACITY_RECEIPT_IDENTITY_SCHEMA, core)


def _finite_nonnegative_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value)) and value >= 0
    except (OverflowError, ValueError):
        return False


def _aware_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def validate_selected_capacity_receipt(
    payload: object,
    expected_scope: dict[str, Any],
) -> dict[str, Any]:
    """Validate one exact selected-replay receipt without widening its scope."""
    result: dict[str, Any] = {
        "admitted": False,
        "qualification_identity": None,
        "reasons": [],
        "scope_identity": expected_scope.get("scope_identity"),
    }
    if not isinstance(payload, dict):
        result["reasons"].append("selected-configuration capacity receipt is missing")
        return result
    if payload.get("schema_version") != SELECTED_CAPACITY_RECEIPT_SCHEMA_VERSION:
        result["reasons"].append(
            "selected-configuration capacity receipt schema is unsupported"
        )
    receipt_identity = payload.get("receipt_identity")
    try:
        computed_receipt_identity = selected_capacity_receipt_identity(payload)
    except (TypeError, ValueError, OverflowError, RecursionError):
        computed_receipt_identity = None
    if (
        not isinstance(receipt_identity, str)
        or receipt_identity != computed_receipt_identity
    ):
        result["reasons"].append(
            "selected-configuration capacity receipt digest is invalid"
        )
    if payload.get("scope") != expected_scope:
        actual = payload.get("scope")
        differences = sorted(
            key
            for key, value in expected_scope.items()
            if not isinstance(actual, dict) or actual.get(key) != value
        )
        result["reasons"].append(
            "selected-configuration capacity scope does not match the reviewed plan: "
            + ", ".join(differences or ["scope"])
        )
    if not expected_scope.get("source_revision"):
        result["reasons"].append("current source revision is unavailable")
    if not expected_scope.get("source_implementation_identity"):
        result["reasons"].append(
            "current capacity implementation identity is unavailable"
        )
    if not expected_scope.get("dependency_identity"):
        result["reasons"].append("current dependency identity is unavailable")

    caps = payload.get("caps")
    observed = payload.get("observed")
    required_caps = {
        "trial_count": 1,
        "range_length_bars": expected_scope.get("range_length_bars"),
        "max_elapsed_seconds": None,
        "max_retries": None,
        "max_workers": 1,
        "max_coordinator_cpu_seconds": None,
        "max_coordinator_peak_rss_bytes": None,
        "max_worker_cpu_seconds": None,
        "max_worker_peak_rss_bytes": None,
        "max_process_tree_peak_rss_bytes": None,
        "max_staging_peak_bytes": None,
        "max_durable_write_bytes": None,
    }
    if not isinstance(caps, dict) or not isinstance(observed, dict):
        result["reasons"].append(
            "selected-configuration capacity caps or observations are missing"
        )
        caps = caps if isinstance(caps, dict) else {}
        observed = observed if isinstance(observed, dict) else {}
    else:
        for key in required_caps:
            if key not in caps:
                result["reasons"].append(
                    f"selected-configuration capacity cap {key} is missing"
                )
        for key in (
            "trial_count",
            "range_length_bars",
            "elapsed_seconds",
            "retry_count",
            "workers_used",
            "coordinator_cpu_seconds",
            "coordinator_peak_rss_bytes",
            "worker_cpu_seconds",
            "worker_peak_rss_bytes",
            "process_tree_peak_rss_bytes",
            "staging_peak_bytes",
            "durable_write_bytes",
        ):
            if key not in observed:
                result["reasons"].append(
                    f"selected-configuration observation {key} is missing"
                )
        if (
            type(caps.get("trial_count")) is not int
            or caps.get("trial_count") != 1
            or type(observed.get("trial_count")) is not int
            or observed.get("trial_count") != 1
        ):
            result["reasons"].append(
                "selected-configuration qualification must measure exactly one trial"
            )
        expected_bars = expected_scope.get("range_length_bars")
        if (
            type(expected_bars) is not int
            or type(caps.get("range_length_bars")) is not int
            or type(observed.get("range_length_bars")) is not int
            or caps.get("range_length_bars") != expected_bars
            or observed.get("range_length_bars") != expected_bars
        ):
            result["reasons"].append(
                "selected-configuration observed bars do not match the exact admitted range"
            )
        pairs = (
            ("elapsed_seconds", "max_elapsed_seconds"),
            ("retry_count", "max_retries"),
            ("workers_used", "max_workers"),
            ("coordinator_cpu_seconds", "max_coordinator_cpu_seconds"),
            ("coordinator_peak_rss_bytes", "max_coordinator_peak_rss_bytes"),
            ("worker_cpu_seconds", "max_worker_cpu_seconds"),
            ("worker_peak_rss_bytes", "max_worker_peak_rss_bytes"),
            ("process_tree_peak_rss_bytes", "max_process_tree_peak_rss_bytes"),
            ("staging_peak_bytes", "max_staging_peak_bytes"),
            ("durable_write_bytes", "max_durable_write_bytes"),
        )
        for observed_key, cap_key in pairs:
            actual_value = observed.get(observed_key)
            cap_value = caps.get(cap_key)
            if not _finite_nonnegative_number(actual_value):
                result["reasons"].append(
                    f"selected-configuration observation {observed_key} is invalid"
                )
            elif not _finite_nonnegative_number(cap_value):
                result["reasons"].append(
                    f"selected-configuration cap {cap_key} is invalid"
                )
            elif cast(float, actual_value) > cast(float, cap_value):
                result["reasons"].append(
                    f"selected-configuration observation {observed_key} exceeded its approved cap"
                )
        if type(caps.get("max_retries")) is not int or caps.get("max_retries") != 0:
            result["reasons"].append(
                "selected-configuration qualification must authorize zero retries"
            )
        if (
            type(caps.get("max_workers")) is not int
            or caps.get("max_workers") != 1
            or type(observed.get("workers_used")) is not int
            or observed.get("workers_used") != 1
        ):
            result["reasons"].append(
                "selected-configuration qualification requires one worker"
            )

    approval = payload.get("approval")
    if not isinstance(approval, dict) or approval.get("status") != "APPROVED":
        result["reasons"].append(
            "selected-configuration workload and resource caps lack explicit approval"
        )
    else:
        if approval.get("scope_identity") != expected_scope.get("scope_identity"):
            result["reasons"].append(
                "selected-configuration approval is bound to a different workload"
            )
        try:
            computed_caps_identity = content_identity(
                "selected-search-capacity-caps/v1", caps
            )
        except (TypeError, ValueError, OverflowError, RecursionError):
            computed_caps_identity = None
        if approval.get("caps_identity") != computed_caps_identity:
            result["reasons"].append(
                "selected-configuration approval does not bind the recorded caps"
            )
        approved_at = _aware_timestamp(approval.get("approved_at"))
        measured_at = _aware_timestamp(payload.get("measured_at"))
        if approved_at is None:
            result["reasons"].append(
                "selected-configuration approval timestamp is missing"
            )
        if measured_at is None:
            result["reasons"].append(
                "selected-configuration measurement timestamp is missing"
            )
        elif approved_at is not None and approved_at >= measured_at:
            result["reasons"].append(
                "selected-configuration approval must precede measurement"
            )

    if payload.get("qualification_status") != "QUALIFIED":
        result["reasons"].append(
            "selected-configuration receipt is not marked qualified"
        )

    integrity = payload.get("result_integrity")
    required_integrity = {
        "job_status": "COMPLETED",
        "trial_status": "COMPLETED",
        "run_artifact_verified": True,
        "manifest_verified": True,
        "digest_verified": True,
    }
    if (
        not isinstance(integrity, dict)
        or any(integrity.get(key) != value for key, value in required_integrity.items())
        or (
            type(integrity.get("completed_trial_count")) is not int
            or integrity.get("completed_trial_count") != 1
            or any(
                not isinstance(integrity.get(key), str) or not integrity.get(key)
                for key in (
                    "run_identity",
                    "trial_identity",
                    "artifact_id",
                    "manifest_digest",
                )
            )
        )
    ):
        result["reasons"].append(
            "selected-configuration measurement lacks one completed, digest-verified immutable trial artifact"
        )

    if not result["reasons"]:
        result["admitted"] = True
        result["qualification_identity"] = receipt_identity
        result["scope"] = expected_scope
        result["caps"] = caps
        result["observed"] = observed
    return result


def load_selected_capacity_receipt(
    expected_scope: dict[str, Any], path: Path | None = None
) -> dict[str, Any]:
    """Load and validate the optional exact selected-configuration receipt."""
    receipt_path = (
        path
        or Path(__file__).resolve().parents[2] / SELECTED_CAPACITY_RECEIPT_RELATIVE_PATH
    )
    try:
        with receipt_path.open("rb") as receipt_file:
            raw = receipt_file.read(MAX_SELECTED_CAPACITY_RECEIPT_BYTES + 1)
        if len(raw) > MAX_SELECTED_CAPACITY_RECEIPT_BYTES:
            return {
                "admitted": False,
                "qualification_identity": None,
                "scope_identity": expected_scope.get("scope_identity"),
                "reasons": [
                    "selected-configuration capacity receipt exceeds the local size limit"
                ],
            }
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, TypeError, ValueError, UnicodeDecodeError, RecursionError):
        return validate_selected_capacity_receipt(None, expected_scope)
    return validate_selected_capacity_receipt(payload, expected_scope)


def capacity_admission_for_plan(
    *,
    execution_mode: str,
    available_bars: int,
    requested_trial_count: int,
    replayable_trial_count: int,
    projected_canonical_trial_count: int,
    raw_combination_count: int,
    finalist_count: int,
    storage_estimate_bytes: int,
    calibration: ResearchCapacityCalibration,
    selected_capacity_receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the backend-owned pre-execution capacity decision.

    The decision is intentionally based on the trials that would actually
    enter the canonical executor, not on a compact planning count.  This is
    the seam that prevents a 10,000-row compact family from being presented as
    a 10,000-trial economic replay.
    """

    boundary_identity = content_identity(
        CAPACITY_BOUNDARY_VERSION, declared_capacity_boundaries()
    )
    result: dict[str, Any] = {
        "schema_version": CAPACITY_BOUNDARY_VERSION,
        "boundary_identity": boundary_identity,
        "admitted": False,
        "status": "UNQUALIFIED",
        "workload_class": "unsupported",
        "range_length_bars": max(0, int(available_bars)),
        "requested_trial_count": max(0, int(requested_trial_count)),
        "replayable_trial_count": max(0, int(replayable_trial_count)),
        "projected_canonical_trial_count": max(0, int(projected_canonical_trial_count)),
        "raw_combination_count": max(0, int(raw_combination_count)),
        "fidelity": "canonical_strict_replay",
        "stage": "unknown",
        "concurrency": MAX_HEAVY_CONCURRENCY,
        "expected_artifact_size_bytes": max(0, int(storage_estimate_bytes)),
        "resource_assumptions": declared_capacity_boundaries()["resource_assumptions"],
        "reasons": [],
        "warnings": [],
    }
    if selected_capacity_receipt is not None:
        result["selected_capacity_scope_identity"] = selected_capacity_receipt.get(
            "scope_identity"
        )
    issues: list[dict[str, Any]] = []
    result["issues"] = issues
    if (
        execution_mode == "selected_configuration"
        and replayable_trial_count == 1
        and available_bars > MAX_SUPPORTED_SELECTED_REPLAY_BARS
    ):
        issues.append(
            {
                "code": "range_too_long",
                "actual_bars": available_bars,
                "limit_bars": MAX_SUPPORTED_SELECTED_REPLAY_BARS,
            }
        )

    selected_receipt_admitted = bool(
        execution_mode == "selected_configuration"
        and selected_capacity_receipt
        and selected_capacity_receipt.get("admitted") is True
    )
    broad_calibration_available = calibration.status not in {
        "UNQUALIFIED",
        "ENVIRONMENT_SPECIFIC",
    }
    if (
        execution_mode == "selected_configuration"
        and replayable_trial_count == 1
        and not broad_calibration_available
        and selected_receipt_admitted
        and selected_capacity_receipt is not None
    ):
        result.update(
            {
                "workload_class": "selected-canonical-replay",
                "status": "BOUNDED",
                "stage": "selected_configuration",
                "qualification_identity": selected_capacity_receipt.get(
                    "qualification_identity"
                ),
                "qualification_scope": "exact_selected_configuration_only",
                "resource_observations": selected_capacity_receipt.get("observed"),
                "resource_caps": selected_capacity_receipt.get("caps"),
            }
        )
        if (
            available_bars > MAX_SUPPORTED_SELECTED_REPLAY_BARS
            or selected_capacity_receipt.get("scope_identity") is None
            or not isinstance(selected_capacity_receipt.get("scope"), dict)
            or selected_capacity_receipt["scope"].get("range_length_bars")
            != available_bars
            or selected_capacity_receipt["scope"].get("trial_count") != 1
        ):
            result["reasons"].append(
                "selected replay exceeds its exact measured workload scope"
            )
        else:
            result["admitted"] = True
    elif execution_mode == "selected_configuration" and replayable_trial_count == 1:
        result.update(
            {
                "workload_class": "selected-canonical-replay",
                "status": "BOUNDED",
                "stage": "selected_configuration",
            }
        )
        if available_bars > MAX_SUPPORTED_SELECTED_REPLAY_BARS:
            result["reasons"].append(
                f"selected canonical replay exceeds the {MAX_SUPPORTED_SELECTED_REPLAY_BARS:,}-bar bound"
            )
        else:
            result["admitted"] = True
    elif (
        projected_canonical_trial_count <= MAX_SUPPORTED_CANONICAL_TRIALS
        and available_bars <= MAX_SUPPORTED_SEARCH_BARS
        and requested_trial_count <= MAX_SUPPORTED_CANONICAL_TRIALS
    ):
        result.update(
            {
                "workload_class": "compact-staged-family"
                if raw_combination_count > requested_trial_count
                else "bounded-canonical-search",
                "status": "BOUNDED",
                "stage": "compact_outcomes_with_bounded_canonical_subset"
                if raw_combination_count > requested_trial_count
                else "discovery_plus_bounded_finalists",
            }
        )
        if finalist_count > MAX_SUPPORTED_FINALISTS:
            result["reasons"].append(
                f"finalist replay count exceeds the {MAX_SUPPORTED_FINALISTS}-artifact bound"
            )
        elif replayable_trial_count > 0:
            result["admitted"] = True
        else:
            result["reasons"].append(
                "no canonical trial remains after static admission"
            )
    else:
        if raw_combination_count > requested_trial_count:
            result.update(
                {
                    "workload_class": "compact-staged-family",
                    "status": "BOUNDED",
                    "stage": "compact_outcomes_with_bounded_canonical_subset",
                }
            )
            result["reasons"].append(
                "projected canonical stage expansion exceeds the 32-trial bound"
            )
        elif (
            requested_trial_count >= MAX_COMPACT_DECLARED_TRIALS
            or raw_combination_count >= MAX_COMPACT_DECLARED_TRIALS
        ):
            result.update(
                {
                    "workload_class": "full-canonical-10000-trial-replay",
                    "stage": "all_trials_canonical_replay",
                }
            )
            result["reasons"].append(
                "full 10,000-trial canonical replay is explicitly UNQUALIFIED; compact planning does not admit economic replay"
            )
        else:
            result["reasons"].append(
                (
                    "projected canonical stage expansion exceeds the 32-trial bound"
                    if projected_canonical_trial_count > MAX_SUPPORTED_CANONICAL_TRIALS
                    else "requested canonical replay exceeds the measured 32-trial/129,600-bar envelope"
                )
            )

    # A declared class may be BOUNDED in the report while this particular
    # plan is rejected. Expose the per-plan rejection as UNQUALIFIED so the
    # caller cannot treat a failed admission as a supported execution.
    if not result["admitted"]:
        result["status"] = "UNQUALIFIED"

    if (
        calibration.status in {"UNQUALIFIED", "ENVIRONMENT_SPECIFIC"}
        and not selected_receipt_admitted
    ):
        issues.append({"code": "capacity_unqualified"})
        result["admitted"] = False
        result["status"] = "UNQUALIFIED"
        reasons = (
            selected_capacity_receipt.get("reasons", [])
            if selected_capacity_receipt is not None
            else []
        )
        result["reasons"].extend(
            reasons
            or [
                "capacity evidence is not valid for the current workstation/source identity"
            ]
        )
    elif result["admitted"]:
        result["warnings"].extend(
            [
                "capacity is bounded to one heavy job on the declared workstation",
                "artifact/storage size is an estimate only; disk headroom was not separately qualified",
                "capacity evidence is not profitability evidence and grants no trading authority",
            ]
        )

    return result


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
        warnings.append(
            "ETA is advisory because the workstation capacity is not fully qualified"
        )
    replay_limit = _limit_for(calibration, f"replay-{available_bars}-bars")
    if replay_limit is not None and replay_limit.status == "MISSED":
        warnings.append(
            f"the selected {available_bars}-bar replay has a missed workstation budget"
        )
    trial_limit = _limit_for(calibration, "trial-32-90-day")
    missed_trial_capacity = (
        trial_count >= 32
        and available_bars >= 129_600
        and trial_limit is not None
        and trial_limit.status == "MISSED"
    )
    if missed_trial_capacity:
        warnings.append(
            "the selected 32-trial development workload exceeds a missed "
            "workstation capacity budget; ETA is withheld"
        )
        estimate = 0
    if calibration.status in {"UNQUALIFIED", "ENVIRONMENT_SPECIFIC"}:
        warnings.append(
            "ETA is withheld because capacity evidence is not qualified for planning"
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
