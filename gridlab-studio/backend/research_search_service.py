"""Durable Research Studio search orchestration (Ticket 64).

HTTP handlers should only perform transport concerns.  This module owns the
bounded plan admission, one durable job/trial lease, transition policy, and
cooperative cancellation boundary used by both selected-configuration and
parameter-search execution modes.
"""

from __future__ import annotations

import copy
import logging
import time
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from backend import benchmark_registry
from backend.gridlab_runs import (
    build_gridlab_run_configuration_preview,
    build_gridlab_studio_configuration,
    compute_gridlab_run_evidence,
)
from backend.research_configurations import (
    _path_set,
    build_review,
)
from backend.research_search import (
    _compact_outcome,
    _hard_gate_state,
    _hard_gate_passes,
    _trial_for_parameters,
    MAX_FINALISTS,
    MAX_PLATEAU_SEEDS,
    build_local_refinement_parameters,
    build_search_identity,
    build_search_plan,
    decorate_staged_evidence,
    evaluate_hard_gates,
    evaluate_search_plateau,
    finalist_replay_identity,
    materialize_job,
    rank_search_trials,
    select_distinct_neighborhoods,
    trial_cache_key_for,
)
from backend.research_cache import RESEARCH_CACHE, TrialOutcomeReference
from backend.research_admissibility import executed_identity_mismatch_reason
from backend.research_artifacts import (
    ARTIFACT_IDENTITY_SECTIONS,
    build_artifact_record,
    verify_artifact_record,
)
from backend.research_timing import (
    ELAPSED_SCOPE_DEFINITIONS,
    ResearchTimingRecorder,
    partition_wall_window,
    wall_interval_recording_enabled,
)
from backend import research_search_parallel
from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerResult,
    conservative_worker_count,
    current_process_peak_working_set_bytes,
    discard_staged_artifact,
    discard_staged_job_staging,
    process_memory_diagnostics,
    read_staged_artifact,
)
from backend.schemas import (
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationRecord,
    ResearchDataSelection,
    ResearchProject,
    ResearchSearchFailureKind,
    ResearchSearchJob,
    ResearchSearchRequest,
    ResearchSearchTrial,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
)
from backend.studio_analysis import DatasetAnalysisService
from backend.studio_panels import DEFAULT_ARCHIVE, studio_production_panel_repository
from backend.studio_runs import (
    ProjectRevisionConflictError,
    SqliteStudioRunStore,
)
from gridlab.data.binance_panel import read_synchronized_production_archive


ACTIVE_SEARCH_STATUSES = frozenset({"QUEUED", "RUNNING", "RESUMABLE"})
TERMINAL_SEARCH_STATUSES = frozenset({"COMPLETED", "CANCELLED", "FAILED"})
_CREATION_LOCK = threading.Lock()
CANCEL_STATUS_POLL_INTERVAL_SECONDS = 0.25
SEARCH_PROGRESS_FLUSH_INTERVAL_SECONDS = 0.5
logger = logging.getLogger(__name__)


def _selected_receipt_constrains_execution(preview: Any) -> bool:
    validation = getattr(preview, "validation_plan", None)
    boundary = (
        validation.get("capacity_boundary") if isinstance(validation, dict) else None
    )
    return bool(
        isinstance(boundary, dict)
        and boundary.get("qualification_scope")
        in {"exact_selected_configuration_only", "manual_single_backtest"}
        and boundary.get("admitted") is True
    )


def _process_pool_kwargs(
    *, selected_receipt: bool, diagnostic_mode: bool
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if diagnostic_mode:
        kwargs["diagnostic_mode"] = True
    if selected_receipt:
        # The receipt scope measures one attempt. BoundedProcessPool otherwise
        # retries a failed task once by default, outside that approved envelope.
        kwargs["max_retries"] = 0
    return kwargs


class ResearchSearchServiceError(ValueError):
    """A bounded plan/admission failure suitable for an HTTP 400 response."""

    failure_kind: ResearchSearchFailureKind = "permanent"


class ResearchSearchTransientServiceError(ResearchSearchServiceError):
    """A worker-side failure that may succeed on a bounded retry."""

    failure_kind: ResearchSearchFailureKind = "transient"


class ResearchSearchIdentityMismatch(ResearchSearchServiceError):
    """The canonical engine did not execute the identity that was planned."""


class ResearchSearchProgressError(ResearchSearchTransientServiceError):
    """The worker could not persist progress while it owned a replay."""


class _CoalescedSearchProgressWriter:
    """Persist the latest progress on a bounded cadence and at phase changes."""

    def __init__(
        self,
        persist: Callable[[str, Any], None],
        *,
        interval_seconds: float = SEARCH_PROGRESS_FLUSH_INTERVAL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("progress flush interval must be positive")
        self._persist = persist
        self._interval_seconds = interval_seconds
        self._monotonic = monotonic
        self._last_flushed_at: float | None = None
        self._last_phase: str | None = None
        self._pending: tuple[str, Any] | None = None

    def update(self, phase: str, payload: Any) -> None:
        self._pending = (phase, payload)
        now = self._monotonic()
        if (
            self._last_flushed_at is None
            or phase != self._last_phase
            or now - self._last_flushed_at >= self._interval_seconds
        ):
            self.flush()

    def flush(self) -> None:
        pending = self._pending
        if pending is None:
            return
        phase, payload = pending
        self._persist(phase, payload)
        self._last_flushed_at = self._monotonic()
        self._last_phase = phase
        self._pending = None


def _search_failure_kind(exc: Exception) -> ResearchSearchFailureKind:
    """Classify retryability from error type; unknown worker errors are transient."""
    if isinstance(exc, ResearchSearchServiceError):
        return exc.failure_kind
    return "transient"


class _CancellationStatusPoller:
    """Bound durable cancellation reads while keeping coordinator polling cheap."""

    def __init__(
        self,
        database: Path,
        job_id: str,
        *,
        interval_seconds: float = CANCEL_STATUS_POLL_INTERVAL_SECONDS,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("cancellation poll interval must be positive")
        self.database = database
        self.job_id = job_id
        self.interval_seconds = interval_seconds
        self._last_checked_at: float | None = None
        self._cancelled = False

    def is_cancelled(self) -> bool:
        now = time.monotonic()
        if (
            self._last_checked_at is not None
            and now - self._last_checked_at < self.interval_seconds
        ):
            return self._cancelled
        with SqliteStudioRunStore(self.database) as store:
            current = store.get_research_search_job_status(self.job_id)
        self._last_checked_at = time.monotonic()
        self._cancelled = current is None or current.status in {
            "CANCELLING",
            "CANCELLED",
        }
        return self._cancelled


TrialExecutor = Callable[
    [GridLabRunRequest, Any, Any, Path, Any],
    Any,
]


def _timed_trial_executor(
    timing: ResearchTimingRecorder,
    executor: TrialExecutor,
    request: GridLabRunRequest,
    browser: Any,
    panel: Any,
    repository_root: Path,
    defaults: Any,
) -> Any:
    """Time compatibility executors without changing their call contract."""
    with timing.phase("evidence_construction"):
        return executor(request, browser, panel, repository_root, defaults)


def _record_trial_diagnostics_or_raise(
    database: Path,
    job_id: str,
    ordinal: int,
    diagnostics: dict[str, Any],
    worker_id: str,
) -> ResearchSearchJob:
    """Persist diagnostics only while the coordinator still owns the lease."""
    with SqliteStudioRunStore(database) as store:
        updated = store.record_research_search_trial_diagnostics(
            job_id, ordinal, diagnostics, worker_id=worker_id
        )
    if updated is None:
        raise ResearchSearchProgressError(
            "worker lease lost while recording research timings"
        )
    return updated


def _stop_after_seal_cancellation(
    database: Path, job_id: str, updated: ResearchSearchJob | None
) -> bool:
    """Skip diagnostic writes after cancellation and finish its terminal state."""
    if updated is None:
        return True
    if updated.status == "CANCELLING":
        with SqliteStudioRunStore(database) as store:
            store.finalize_cancelling_research_search_job(job_id)
        return True
    return updated.status == "CANCELLED"


_WALL_BATCH_KEYS = ("wall_partition",)


@contextmanager
def _coordinator_leaf(
    sink: list[list[Any]], name: str, *, enabled: bool
) -> Iterator[None]:
    if not enabled:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        sink.append([name, started, time.perf_counter()])


def _accumulate_staged_phase_diagnostics(
    aggregate: dict[str, Any],
    stage: str,
    batch: dict[str, Any],
    *,
    parallel_batch_wall_seconds: float,
) -> None:
    """Aggregate bounded process facts by stage and across the whole job."""
    phases = aggregate.setdefault("staged_phase_diagnostics", {})
    phase = phases.setdefault(
        stage,
        {
            "batch_count": 0,
            "parallel_batch_wall_seconds": 0.0,
            "worker_cache_diagnostics": {},
            "pool": {},
        },
    )
    phase["batch_count"] += 1
    phase["parallel_batch_wall_seconds"] += max(float(parallel_batch_wall_seconds), 0.0)
    for key, value in (batch.get("worker_cache_diagnostics") or {}).items():
        phase["worker_cache_diagnostics"][str(key)] = phase[
            "worker_cache_diagnostics"
        ].get(str(key), 0) + int(value)
    pool = phase["pool"]
    for key, value in batch.items():
        if key in {"worker_cache_diagnostics", "diagnostics", *_WALL_BATCH_KEYS}:
            continue
        if key == "process_message_bytes":
            pool[key] = int(pool.get(key, 0)) + int(value or 0)
        elif key in {
            "memory_high_water_bytes",
            "configured_workers",
            "active_workers_high_water",
        }:
            pool[key] = max(int(pool.get(key, 0)), int(value or 0))
        else:
            pool[key] = value
    if "diagnostics" in batch:
        phase["process_diagnostics"] = _merge_process_diagnostics(
            phase.get("process_diagnostics"), batch["diagnostics"]
        )
    if "wall_partition" in batch:
        phase.setdefault("wall_partition", []).append(batch["wall_partition"])
    _accumulate_process_summary(
        aggregate.setdefault("process_summary", _empty_process_summary()),
        batch,
        parallel_batch_wall_seconds=parallel_batch_wall_seconds,
    )


def _merge_process_diagnostics(
    current: dict[str, Any] | None, incoming: dict[str, Any]
) -> dict[str, Any]:
    """Keep one stage-local process summary without nested cumulative trials."""
    result: dict[str, Any] = {
        key: incoming.get(key, (current or {}).get(key))
        for key in ("mode", "allocation_tracing_enabled", "process_memory_metric")
        if key in incoming or key in (current or {})
    }
    result["identity_bearing"] = False
    old_memory = (current or {}).get("memory_measurements", {})
    new_memory = incoming.get("memory_measurements", {})
    if isinstance(new_memory, dict):
        memory = {**old_memory, **new_memory}
        for key in (
            "per_process_lifetime_peak_working_set_bytes",
            "per_trial_peak_working_set_bytes",
        ):
            values = [
                int(value)
                for value in (old_memory.get(key), new_memory.get(key))
                if value is not None
            ]
            if values:
                memory[key] = max(values)
        result["memory_measurements"] = memory
    result["allocation_trace_peak_bytes"] = max(
        int((current or {}).get("allocation_trace_peak_bytes", 0)),
        int(incoming.get("allocation_trace_peak_bytes", 0)),
    )
    return result


def _empty_process_summary() -> dict[str, Any]:
    return {
        "schema_version": "bounded-search-process-diagnostics/v1",
        "identity_bearing": False,
        "process_message_bytes": 0,
        "process_message_measurement": {
            "units": "bytes",
            "aggregation": "sum across process-pool batches",
            "counted": [
                "serialized coordinator task messages including their task envelope",
                "serialized worker progress, lifecycle, and result messages",
            ],
            "excluded": [
                "cancel and stop control messages",
                "pipe framing and operating-system transport overhead",
            ],
        },
        "configured_workers_high_water": 0,
        "active_workers_high_water": 0,
        "memory": {
            "units": "bytes",
            "aggregation": "maximum worker process lifetime peak across batches",
            "process_tree_aggregate_peak_working_set_bytes": None,
            "process_tree_measurement_status": "NOT_MEASURED_BY_SEARCH_POOL",
            "per_process_lifetime_peak_working_set_bytes": 0,
            "per_trial_peak_working_set_bytes": None,
            "per_trial_measurement_status": "NOT_MEASURED",
        },
        "timing": {
            "parallel_batch_wall_seconds": 0.0,
            "parallel_batch_wall_scope": (
                "Coordinator call elapsed from trial admission through process-pool "
                "result collection; includes queue, dispatch, pipe waits, worker "
                "execution, result receipt, and callbacks."
            ),
            "process_pool_partition_window_seconds": 0.0,
            "process_pool_partition_categories_seconds": {},
            "process_pool_partition_measurement_status": "NOT_CAPTURED",
            "wall_partition_attribution_only": True,
            "wall_partition_causal_or_removable_cost": False,
        },
        "elapsed_scope_definitions": ELAPSED_SCOPE_DEFINITIONS,
    }


def _accumulate_process_summary(
    summary: dict[str, Any],
    batch: dict[str, Any],
    *,
    parallel_batch_wall_seconds: float,
) -> None:
    summary["identity_bearing"] = False
    summary["process_message_bytes"] += max(
        int(batch.get("process_message_bytes", 0) or 0), 0
    )
    summary["configured_workers_high_water"] = max(
        summary["configured_workers_high_water"],
        int(batch.get("configured_workers", 0) or 0),
    )
    summary["active_workers_high_water"] = max(
        summary["active_workers_high_water"],
        int(
            batch.get("active_workers_high_water", batch.get("active_workers", 0)) or 0
        ),
    )
    memory = summary["memory"]
    memory["per_process_lifetime_peak_working_set_bytes"] = max(
        int(memory["per_process_lifetime_peak_working_set_bytes"]),
        int(batch.get("memory_high_water_bytes", 0) or 0),
    )
    timing = summary["timing"]
    timing["parallel_batch_wall_seconds"] += max(
        float(parallel_batch_wall_seconds), 0.0
    )
    partition = batch.get("wall_partition")
    if not isinstance(partition, dict):
        return
    timing["process_pool_partition_measurement_status"] = "CAPTURED"
    timing["process_pool_partition_window_seconds"] += max(
        float(partition.get("window_seconds", 0.0)), 0.0
    )
    categories = timing["process_pool_partition_categories_seconds"]
    for name, seconds in partition.get("categories", {}).items():
        categories[name] = categories.get(name, 0.0) + max(float(seconds), 0.0)


def _project_or_error(project_id: str, store: SqliteStudioRunStore) -> ResearchProject:
    project = store.get_project(project_id)
    if project is None:
        raise KeyError(f"research project not found: {project_id}")
    return project


def _bound_selection(
    project: ResearchProject, store: SqliteStudioRunStore
) -> ResearchDataSelection | None:
    if not project.references.data:
        return None
    selection = store.get_data_selection(project.references.data)
    if selection is None or selection.project_id != project.id:
        raise ResearchSearchServiceError(
            "the project's bound data selection is unavailable; rebind a verified range"
        )
    return selection


def _benchmark_selection(
    project: ResearchProject, store: SqliteStudioRunStore
) -> ResearchBenchmarkSelection | None:
    if not project.references.benchmark:
        return None
    selection = store.get_benchmark_selection(project.references.benchmark)
    if selection is None or selection.project_id != project.id:
        raise ResearchSearchServiceError(
            "the project's benchmark selection is unavailable"
        )
    return selection


def _dependencies(
    project_id: str, store: SqliteStudioRunStore
) -> tuple[
    ResearchProject,
    ResearchDataSelection | None,
    ResearchConfigurationRecord | None,
    ResearchBenchmarkSelection | None,
]:
    project = _project_or_error(project_id, store)
    selection = _bound_selection(project, store)
    configuration = None
    if project.references.configuration:
        configuration = store.get_configuration(project.references.configuration)
        if configuration is None or configuration.project_id != project.id:
            raise ResearchSearchServiceError(
                "the project's configuration record is unavailable"
            )
    return project, selection, configuration, _benchmark_selection(project, store)


def _trial_request(
    project: ResearchProject,
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    trial: ResearchSearchTrial,
) -> GridLabRunRequest:
    # Rebuild the exact immutable effective request from the saved requested
    # values.  Dotted paths must use the canonical setter; assigning a literal
    # dotted key would silently execute the saved default instead.
    values = copy.deepcopy(configuration.requested)
    for path, value in copy.deepcopy(trial.parameters).items():
        _path_set(values, path, copy.deepcopy(value))
    review = build_review(
        ResearchConfigurationPreviewRequest(values=values),
        project_id=project.id,
        selection=selection,
    )
    if (
        not review.valid
        or review.configuration_identity != trial.configuration_identity
    ):
        raise ResearchSearchServiceError(
            "generated trial no longer matches its reviewed configuration identity"
        )
    return GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        start=selection.requested_start,
        end=selection.requested_end,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec.model_validate(review.effective),
    )


def _counts(job: ResearchSearchJob) -> dict[str, int]:
    statuses = [trial.status for trial in job.trials]
    return {
        "planned_trials": len(statuses) or job.preview.generated_trial_count,
        "attempted_trials": sum(
            status in {"RUNNING", "COMPLETED", "FAILED", "REJECTED"}
            for status in statuses
        ),
        "completed_trials": sum(status == "COMPLETED" for status in statuses),
        "failed_trials": sum(status == "FAILED" for status in statuses),
        "invalid_trials": sum(status == "INVALID" for status in statuses),
        "duplicate_trials": sum(status == "DUPLICATE" for status in statuses),
        "rejected_trials": sum(status == "REJECTED" for status in statuses),
    }


def _benchmark_admission_errors(
    project: ResearchProject,
    selection: ResearchDataSelection | None,
    configuration: ResearchConfigurationRecord | None,
    benchmark: ResearchBenchmarkSelection | None,
    store: SqliteStudioRunStore,
) -> list[str]:
    if benchmark is None:
        return ["benchmark selection is missing; bind a completed comparable artifact"]
    if selection is None or configuration is None:
        return [
            "benchmark selection cannot be compared: project data/configuration is unavailable"
        ]
    try:
        expected = benchmark_registry.project_benchmark_expectations(
            configuration.effective, selection
        )
    except ValueError as exc:
        return [f"benchmark selection cannot be compared: {exc}"]
    return benchmark_registry.benchmark_selection_admission_errors(
        benchmark,
        artifacts=store.list_benchmark_artifacts(project.id),
        jobs=store.list_benchmark_jobs(project.id),
        expected=expected,
    )


def _apply_benchmark_admission(
    preview: Any,
    *,
    errors: list[str],
):
    if not errors:
        return preview
    return preview.model_copy(
        update={
            "valid": False,
            "errors": [*preview.errors, *errors],
        }
    )


class ResearchSearchApplicationService:
    """Bounded application service shared by the four search HTTP routes."""

    creation_lock = _CREATION_LOCK

    def preview(
        self, project_id: str, body: ResearchSearchRequest, store: SqliteStudioRunStore
    ):
        project, selection, configuration, benchmark = _dependencies(project_id, store)
        if body.expected_revision != project.revision:
            raise ProjectRevisionConflictError(body.expected_revision, project.revision)
        preview = build_search_plan(project, selection, configuration, benchmark, body)[
            0
        ]
        return _apply_benchmark_admission(
            preview,
            errors=_benchmark_admission_errors(
                project, selection, configuration, benchmark, store
            ),
        )

    def create(
        self, project_id: str, body: ResearchSearchRequest, store: SqliteStudioRunStore
    ) -> ResearchSearchJob:
        with self.creation_lock:
            project, selection, configuration, benchmark = _dependencies(
                project_id, store
            )
            if body.expected_revision != project.revision:
                raise ProjectRevisionConflictError(
                    body.expected_revision, project.revision
                )
            preview, trials = build_search_plan(
                project, selection, configuration, benchmark, body
            )
            admission_errors = _benchmark_admission_errors(
                project, selection, configuration, benchmark, store
            )
            preview = _apply_benchmark_admission(preview, errors=admission_errors)
            if not preview.valid:
                raise ResearchSearchServiceError(
                    f"Invalid research execution plan: {'; '.join(preview.errors)}"
                )
            if body.allow_unqualified_backtest and not body.reviewed_plan_identity:
                raise ResearchSearchServiceError(
                    "Review the manual backtest plan before starting it."
                )
            if (
                body.reviewed_plan_identity
                and body.reviewed_plan_identity != preview.family_identity
            ):
                raise ResearchSearchServiceError(
                    "reviewed plan identity does not match the current immutable execution plan"
                )
            identity = build_search_identity(preview, body)

            def bind_job_to_project(job: ResearchSearchJob) -> ResearchSearchJob:
                now = datetime.now(timezone.utc)
                updated_project = project.model_copy(
                    update={
                        "revision": project.revision + 1,
                        "updated_at": now,
                        "resume_step": "results",
                        "references": project.references.model_copy(
                            update={"search": job.id}
                        ),
                    }
                )
                store.bind_research_search_job_atomic(
                    job, updated_project, expected_revision=body.expected_revision
                )
                return job

            existing = store.latest_research_search_job_status_by_cache_key(
                identity.cache_key, project_id
            )
            if existing is not None and existing.status in ACTIVE_SEARCH_STATUSES:
                return bind_job_to_project(materialize_job(existing))
            if (
                existing is not None
                and existing.status == "COMPLETED"
                and existing.winner_eligible
                and existing.result_storage != "artifacts"
            ):
                # A pre-Ticket-74 cache candidate is migrated through the
                # explicit expand-migrate-contract path before cache admission;
                # the status lookup itself never parses its result body.
                store.migrate_research_result_payloads(existing.id, fail_fast=True)
                existing = store.latest_research_search_job_status_by_cache_key(
                    identity.cache_key, project_id
                )
            now = datetime.now(timezone.utc)
            if (
                existing is not None
                and existing.status == "COMPLETED"
                and existing.winner_eligible
                and existing.result_storage == "artifacts"
                and all(trial.status == "COMPLETED" for trial in existing.trials)
                and all(trial.artifact_id for trial in existing.trials)
            ):
                # Cache admission copies compact trial/artifact references;
                # immutable sections remain reachable through the source job
                # artifact binding and are never loaded into lifecycle state.
                cached = existing.model_copy(
                    update={
                        "id": str(uuid4()),
                        "created_at": now,
                        "updated_at": now,
                        "started_at": now,
                        "completed_at": now,
                        "phase": "CACHED",
                        "checkpoint": "cached-result",
                        "cache_hit": True,
                        "cached_from_job_id": existing.id,
                        "result_storage": "artifacts",
                        "worker_id": None,
                        "claimed_at": None,
                        "trials": [
                            trial.model_copy(
                                update={
                                    "execution_state": "reused",
                                    "reused_from_job_id": existing.id,
                                    "reused_from_trial_ordinal": trial.ordinal,
                                }
                            )
                            for trial in existing.trials
                        ],
                        "reused_trials": sum(
                            trial.status == "COMPLETED" for trial in existing.trials
                        ),
                        "executed_trials": 0,
                        "cache_diagnostics": {
                            "whole_search_hits": 1,
                            "trial_hits": sum(
                                trial.status == "COMPLETED" for trial in existing.trials
                            ),
                            "trial_misses": 0,
                            "engine_executions": 0,
                        },
                    }
                )
                return bind_job_to_project(cached)
            job = ResearchSearchJob(
                id=str(uuid4()),
                status="QUEUED",
                created_at=now,
                updated_at=now,
                progress=0,
                phase="QUEUED",
                project_id=project.id,
                request=body,
                preview=preview,
                identity=identity,
                trials=trials,
                result_storage="artifacts",
                planned_trials=preview.generated_trial_count,
                stage="BROAD_EXPLORATION",
                stage_index=1,
                stage_progress=0,
                stage_budget=preview.stage_budgets.get(
                    "broad_exploration", preview.generated_trial_count
                ),
                stage_consumed=sum(trial.status != "PENDING" for trial in trials),
                stage_remaining=sum(trial.status == "PENDING" for trial in trials),
                consumed_budget=sum(trial.status != "PENDING" for trial in trials),
                remaining_budget=sum(trial.status == "PENDING" for trial in trials),
                max_attempts=(
                    1 if _selected_receipt_constrains_execution(preview) else 3
                ),
                eta_confidence="low",
                holdout_exposed=False,
                invalid_trials=sum(trial.status == "INVALID" for trial in trials),
                duplicate_trials=sum(trial.status == "DUPLICATE" for trial in trials),
                rejected_trials=sum(trial.status == "REJECTED" for trial in trials),
            )
            return bind_job_to_project(job)

    def cancel(
        self, project_id: str, job_id: str, store: SqliteStudioRunStore
    ) -> ResearchSearchJob:
        _project_or_error(project_id, store)
        job = store.get_research_search_job_status(job_id)
        if job is None or job.project_id != project_id:
            raise KeyError("research search job not found")
        updated = store.cancel_research_search_job(job_id, include_details=False)
        assert updated is not None
        return updated

    def _execute_parallel_trials(
        self,
        *,
        job_id: str,
        database: Path,
        repository_root: Path,
        owner_worker_id: str,
        project: ResearchProject,
        selection: ResearchDataSelection,
        configuration: ResearchConfigurationRecord,
        benchmark: ResearchBenchmarkSelection | None,
        verified_trials: list[ResearchSearchTrial],
        workers: int | None,
        legacy_compatibility: bool,
        diagnostic_mode: bool = False,
        pool: BoundedProcessPool | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """Coordinate bounded processes while retaining durable ownership here."""
        worker_count = conservative_worker_count(workers)
        tasks: list[SearchWorkerTask] = []
        planned_by_ordinal: dict[int, ResearchSearchTrial] = {}
        bound_build_provenance: dict[str, Any] | None = None
        staging_root = database.parent / ".research-search-staging"
        # A previous coordinator may have stopped after a worker committed a
        # private file but before its durable trial seal.  Completed durable
        # trials are already bound to SQLite artifacts and are not affected by
        # removing this private, job-scoped handoff area.
        discard_staged_job_staging(staging_root, job_id=job_id)

        # Admission, cache reuse, and durable trial claims remain ordered and
        # coordinator-owned.  Only actual canonical replays enter the pool.
        for planned in verified_trials:
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is None:
                    return {}
                if (
                    bound_build_provenance is None
                    and current.identity.build_provenance is not None
                ):
                    bound_build_provenance = (
                        current.identity.build_provenance.model_dump(mode="json")
                    )
                if current.status in {"CANCELLING", "CANCELLED"}:
                    store.finalize_cancelling_research_search_job(job_id)
                    return {}
                current_trial = current.trials[planned.ordinal]
                if current_trial.status in {
                    "COMPLETED",
                    "FAILED",
                    "INVALID",
                    "DUPLICATE",
                    "REJECTED",
                }:
                    continue
                claimed = store.claim_research_search_trial(
                    job_id, planned.ordinal, worker_id=owner_worker_id
                )
            if claimed is None:
                continue
            try:
                request = _trial_request(project, selection, configuration, planned)
                if planned.trial_cache_key:
                    # The process-local cache is an advisory hit counter.  The
                    # durable store remains the identity and artifact oracle.
                    RESEARCH_CACHE.get_trial(planned.trial_cache_key)
                    with SqliteStudioRunStore(database) as reuse_store:
                        reusable = reuse_store.find_reusable_research_trial(
                            claimed.project_id, planned.trial_cache_key
                        )
                    if reusable is not None:
                        reused = planned.model_copy(
                            update={
                                "status": "COMPLETED",
                                "execution_state": "reused",
                                "engine_configuration_identity": planned.planned_engine_configuration_identity,
                                "execution_identity": planned.planned_execution_identity,
                                "result": None,
                                "result_id": reusable["result_id"],
                                "artifact_id": reusable["artifact_id"],
                                "artifact_digest": reusable["artifact_digest"],
                                "artifact_byte_length": reusable[
                                    "artifact_byte_length"
                                ],
                                "artifact_sections": list(
                                    reusable["artifact_sections"]
                                ),
                                "result_summary": copy.deepcopy(
                                    reusable["result_summary"]
                                ),
                                "reused_from_job_id": reusable["job_id"],
                                "reused_from_trial_ordinal": reusable["trial_ordinal"],
                            }
                        )
                        with SqliteStudioRunStore(database) as reuse_store:
                            updated = reuse_store.seal_research_search_trial(
                                job_id,
                                planned.ordinal,
                                reused,
                                worker_id=owner_worker_id,
                                allow_legacy_embedded=legacy_compatibility,
                                reuse_source=(
                                    reusable["job_id"],
                                    reusable["trial_ordinal"],
                                ),
                            )
                        if _stop_after_seal_cancellation(database, job_id, updated):
                            return {}
                        RESEARCH_CACHE.put_trial(
                            TrialOutcomeReference(
                                cache_key=planned.trial_cache_key,
                                source_job_id=reusable["job_id"],
                                source_trial_ordinal=reusable["trial_ordinal"],
                                result_id=reusable["result_id"],
                                artifact_id=reusable["artifact_id"],
                                artifact_digest=reusable["artifact_digest"] or "",
                                artifact_byte_length=(
                                    reusable["artifact_byte_length"] or 0
                                ),
                                artifact_sections=tuple(reusable["artifact_sections"]),
                                result_summary=copy.deepcopy(
                                    reusable["result_summary"]
                                ),
                                byte_size=reusable["artifact_byte_length"] or 0,
                            )
                        )
                        continue
            except Exception as exc:
                failed = planned.model_copy(
                    update={
                        "status": "FAILED",
                        "execution_state": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                with SqliteStudioRunStore(database) as store:
                    updated = store.seal_research_search_trial(
                        job_id,
                        planned.ordinal,
                        failed,
                        worker_id=owner_worker_id,
                        allow_legacy_embedded=legacy_compatibility,
                    )
                if _stop_after_seal_cancellation(database, job_id, updated):
                    return {}
                continue
            planned_by_ordinal[planned.ordinal] = planned
            trial_descriptor = planned.model_dump(mode="json")
            # A stale compatibility row may still carry an embedded result;
            # process admission is never allowed to copy it into a queue
            # message.  Artifact handoff is the only evidence transport.
            trial_descriptor["result"] = None
            tasks.append(
                SearchWorkerTask(
                    job_id=job_id,
                    ordinal=planned.ordinal,
                    project_id=project.id,
                    family_identity=claimed.identity.family,
                    dataset_identity=claimed.identity.dataset,
                    range_identity=claimed.identity.range,
                    benchmark_identity=claimed.identity.benchmark,
                    engine_identity=claimed.identity.engine_identity,
                    build_identity=claimed.identity.build_identity,
                    build_provenance=(
                        claimed.identity.build_provenance.model_dump(mode="json")
                        if claimed.identity.build_provenance is not None
                        else None
                    ),
                    request=request.model_dump(mode="json"),
                    trial=trial_descriptor,
                    repository_root=str(repository_root.resolve()),
                    staging_root=str(staging_root.resolve()),
                )
            )

        if not tasks:
            return {
                "configured_workers": worker_count,
                "active_workers": 0,
                "queued_trials": 0,
                "completed_throughput_per_second": None,
                "parallel_efficiency": None,
                "cpu_utilization_percent": None,
                "memory_high_water_bytes": 0,
                "process_message_bytes": 0,
                "active_workers_high_water": 0,
                "worker_cache_diagnostics": {},
                "diagnostics": process_memory_diagnostics(
                    allocation_tracing=diagnostic_mode
                ),
            }

        progress_by_ordinal: dict[int, tuple[int, int]] = {}
        bar_total = 0
        completed_results = 0
        worker_cache_diagnostics: dict[str, int] = {}
        record_wall_intervals = wall_interval_recording_enabled()
        coordinator_leaves: list[list[Any]] = []
        worker_intervals: list[list[Any]] = []
        result_seconds: list[float] = []

        def heartbeat(
            snapshot: Any,
            *,
            ordinal: int | None = None,
            completed: int = 0,
            total: int = 0,
        ) -> None:
            nonlocal bar_total
            bar_total = max(bar_total, total)
            if ordinal is not None:
                progress_by_ordinal[ordinal] = (max(0, completed), max(0, total))
            total_work = bar_total * len(tasks)
            completed_work = sum(
                min(done, task_total)
                for done, task_total in progress_by_ordinal.values()
            )
            if snapshot.completed_trials > completed_results:
                completed_work = max(
                    completed_work, bar_total * snapshot.completed_trials
                )
            with SqliteStudioRunStore(database) as store:
                updated = store.heartbeat_research_search_job(
                    job_id,
                    worker_id=owner_worker_id,
                    work_completed=min(completed_work, total_work),
                    work_total=total_work,
                    phase="REPLAYING",
                    checkpoint=(
                        f"trial-{ordinal}-bar-{completed}-of-{total}"
                        if ordinal is not None
                        else "parallel-queued"
                    ),
                    configured_workers=snapshot.configured_workers,
                    active_workers=snapshot.active_workers,
                    queued_trials=snapshot.queued_trials,
                    completed_throughput_per_second=snapshot.throughput_per_second,
                    parallel_efficiency=snapshot.parallel_efficiency,
                    cpu_utilization_percent=snapshot.cpu_utilization_percent,
                    memory_high_water_bytes=snapshot.memory_high_water_bytes,
                    process_message_bytes=snapshot.process_message_bytes,
                )
                if updated is None:
                    raise ResearchSearchProgressError(
                        "worker lease lost while executing process-parallel search"
                    )

        def persist_worker_progress(_phase: str, payload: Any) -> None:
            snapshot, ordinal, completed, total = payload
            heartbeat(
                snapshot,
                ordinal=ordinal,
                completed=completed,
                total=total,
            )

        progress_writer = _CoalescedSearchProgressWriter(persist_worker_progress)

        with SqliteStudioRunStore(database) as store:
            initial = store.heartbeat_research_search_job(
                job_id,
                worker_id=owner_worker_id,
                work_completed=0,
                work_total=0,
                phase="EXECUTING",
                checkpoint="parallel-queued",
                configured_workers=worker_count,
                active_workers=0,
                queued_trials=len(tasks),
                diagnostics={
                    "process": process_memory_diagnostics(
                        allocation_tracing=diagnostic_mode
                    )
                },
            )
            if initial is None:
                raise ResearchSearchProgressError(
                    "worker lease lost before process admission"
                )

        cancellation_status = _CancellationStatusPoller(database, job_id)

        def cancelled() -> bool:
            with _coordinator_leaf(
                coordinator_leaves,
                "coordinator_control",
                enabled=record_wall_intervals,
            ):
                return cancellation_status.is_cancelled()

        # The worker callback carries the real total.  Pool snapshots are
        # intentionally operational and never participate in trial identity.
        def on_worker_progress(
            ordinal: int, completed: int, total: int, snapshot: Any
        ) -> None:
            with _coordinator_leaf(
                coordinator_leaves,
                "coordinator_heartbeat",
                enabled=record_wall_intervals,
            ):
                progress_writer.update(
                    "REPLAYING", (snapshot, ordinal, completed, total)
                )

        def on_result(result: WorkerResult, snapshot: Any) -> None:
            nonlocal completed_results
            planned = planned_by_ordinal.get(result.ordinal)
            if planned is None:
                raise ResearchSearchProgressError(
                    f"unexpected trial result ordinal {result.ordinal}"
                )
            for key, value in (result.cache_diagnostics or {}).items():
                worker_cache_diagnostics[key] = worker_cache_diagnostics.get(
                    key, 0
                ) + int(value)
            worker_elapsed = max(float(getattr(result, "elapsed_seconds", 0.0)), 0.0)
            peak_memory = max(int(getattr(result, "peak_memory_bytes", 0)), 0)
            if result.status == "COMPLETED":
                timing = ResearchTimingRecorder(
                    elapsed_scope_id=("process_worker_plus_post_receipt_coordinator/v1")
                )
                timing.merge(getattr(result, "diagnostics", None))
                parent_started = time.perf_counter()
                reference = result.artifact_reference
                if reference is None:
                    raise ResearchSearchProgressError(
                        f"worker completed trial {result.ordinal} without an artifact reference"
                    )
                with (
                    _coordinator_leaf(
                        coordinator_leaves,
                        "coordinator_artifact_verification",
                        enabled=record_wall_intervals,
                    ),
                    timing.phase("verification"),
                ):
                    record = read_staged_artifact(
                        reference,
                        expected_job_id=job_id,
                        expected_ordinal=result.ordinal,
                    )
                    timing.update_counts(
                        artifact_sections=len(record.get("sections", {}))
                    )
                    timing.update_compressed_bytes(
                        artifact=sum(
                            int(item.get("byte_length", 0))
                            for item in record.get("sections", {}).values()
                        ),
                        manifest=int(record.get("manifest_byte_length", 0)),
                    )
                if (
                    record["artifact_id"] != reference.get("artifact_id")
                    or record["result_id"] != reference.get("result_id")
                    or record["manifest_digest"] != reference.get("artifact_digest")
                ):
                    raise ResearchSearchProgressError(
                        f"worker artifact reference does not match trial {result.ordinal}"
                    )
                expected_identity = planned.planned_engine_configuration_identity
                expected_build_provenance = bound_build_provenance
                if (
                    result.engine_configuration_identity != expected_identity
                    or (
                        planned.planned_execution_identity is not None
                        and getattr(result, "execution_identity", None)
                        != planned.planned_execution_identity
                    )
                    or (
                        expected_build_provenance is not None
                        and record.get("build_provenance") != expected_build_provenance
                    )
                    or record.get("configuration_identity")
                    != planned.configuration_identity
                    or record.get("stage") != planned.stage
                    or record.get("evidence_level") != planned.evidence_level
                    or record.get("evidence_stage_identity")
                    != planned.evidence_stage_identity
                    or record.get("finalist_source_ordinal")
                    != planned.finalist_source_ordinal
                ):
                    discard_staged_artifact(reference)
                    mismatch = (
                        executed_identity_mismatch_reason(
                            expected_identity,
                            result.engine_configuration_identity,
                        )
                        if result.engine_configuration_identity != expected_identity
                        else "worker artifact identity mismatch"
                    )
                    failed = planned.model_copy(
                        update={
                            "status": "FAILED",
                            "engine_configuration_identity": result.engine_configuration_identity,
                            "execution_identity": getattr(
                                result, "execution_identity", None
                            ),
                            "execution_state": "failed",
                            "result_summary": copy.deepcopy(record["summary"]),
                            "error": mismatch,
                            "diagnostics": timing.finalize(
                                status="FAILED",
                                worker_elapsed_seconds=worker_elapsed,
                                process_elapsed_seconds=worker_elapsed,
                                end_to_end_elapsed_seconds=(
                                    worker_elapsed
                                    + (time.perf_counter() - parent_started)
                                ),
                                peak_working_set_bytes=max(
                                    peak_memory,
                                    current_process_peak_working_set_bytes(),
                                ),
                            ),
                        }
                    )
                    with SqliteStudioRunStore(database) as store:
                        updated = store.seal_research_search_trial(
                            job_id,
                            result.ordinal,
                            failed,
                            worker_id=owner_worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                        )
                    raise ResearchSearchIdentityMismatch(
                        failed.error or "identity mismatch"
                    )
                completed = planned.model_copy(
                    update={
                        "status": "COMPLETED",
                        "execution_state": "executed",
                        "engine_configuration_identity": result.engine_configuration_identity,
                        "execution_identity": getattr(
                            result, "execution_identity", None
                        ),
                        "result": None,
                        "result_summary": copy.deepcopy(record["summary"]),
                        "diagnostics": getattr(result, "diagnostics", None) or {},
                    }
                )
                with (
                    _coordinator_leaf(
                        coordinator_leaves,
                        "coordinator_durable_persistence",
                        enabled=record_wall_intervals,
                    ),
                    timing.phase("persistence"),
                ):
                    with SqliteStudioRunStore(database) as store:
                        updated = store.seal_research_search_trial(
                            job_id,
                            result.ordinal,
                            completed,
                            worker_id=owner_worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                            artifact_record=record,
                        )
                discard_staged_artifact(reference)
                if updated is None:
                    raise ResearchSearchProgressError(
                        "worker lease lost while sealing artifact"
                    )
                if _stop_after_seal_cancellation(database, job_id, updated):
                    return
                diagnostics = timing.finalize(
                    status="COMPLETED",
                    worker_elapsed_seconds=worker_elapsed,
                    process_elapsed_seconds=worker_elapsed,
                    end_to_end_elapsed_seconds=(
                        worker_elapsed + (time.perf_counter() - parent_started)
                    ),
                    peak_working_set_bytes=max(
                        peak_memory,
                        current_process_peak_working_set_bytes(),
                    ),
                )
                with (
                    _coordinator_leaf(
                        coordinator_leaves,
                        "coordinator_durable_persistence",
                        enabled=record_wall_intervals,
                    ),
                    SqliteStudioRunStore(database) as store,
                ):
                    stored = store.record_research_search_trial_diagnostics(
                        job_id,
                        result.ordinal,
                        diagnostics,
                        worker_id=owner_worker_id,
                    )
                if stored is None:
                    raise ResearchSearchProgressError(
                        "worker lease lost while recording research timings"
                    )
                if completed.trial_cache_key:
                    stored_trial = next(
                        item
                        for item in updated.trials
                        if item.ordinal == result.ordinal
                    )
                    RESEARCH_CACHE.put_trial(
                        TrialOutcomeReference(
                            cache_key=completed.trial_cache_key,
                            source_job_id=job_id,
                            source_trial_ordinal=result.ordinal,
                            result_id=stored_trial.result_id or record["result_id"],
                            artifact_id=stored_trial.artifact_id
                            or record["artifact_id"],
                            artifact_digest=stored_trial.artifact_digest
                            or record["manifest_digest"],
                            artifact_byte_length=(
                                stored_trial.artifact_byte_length
                                or record["artifact_byte_length"]
                            ),
                            artifact_sections=tuple(
                                stored_trial.artifact_sections or record["sections"]
                            ),
                            result_summary=copy.deepcopy(record["summary"]),
                            byte_size=stored_trial.artifact_byte_length
                            or record["artifact_byte_length"],
                        )
                    )
                completed_results += 1
            elif result.status == "FAILED":
                logger.error(
                    "Research Search trial failed (job=%s, ordinal=%s): %s",
                    job_id,
                    result.ordinal,
                    result.error or "process worker failed",
                )
                timing = ResearchTimingRecorder(
                    elapsed_scope_id=("process_worker_plus_post_receipt_coordinator/v1")
                )
                timing.merge(getattr(result, "diagnostics", None))
                parent_started = time.perf_counter()
                failed = planned.model_copy(
                    update={
                        "status": "FAILED",
                        "execution_state": "failed",
                        "error": result.error or "process worker failed",
                        "diagnostics": getattr(result, "diagnostics", None) or {},
                    }
                )
                with timing.phase("persistence"):
                    with SqliteStudioRunStore(database) as store:
                        updated = store.seal_research_search_trial(
                            job_id,
                            result.ordinal,
                            failed,
                            worker_id=owner_worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                        )
                if updated is None:
                    raise ResearchSearchProgressError(
                        "worker lease lost while sealing failure"
                    )
                if _stop_after_seal_cancellation(database, job_id, updated):
                    return
                diagnostics = timing.finalize(
                    status="FAILED",
                    worker_elapsed_seconds=worker_elapsed,
                    process_elapsed_seconds=worker_elapsed,
                    end_to_end_elapsed_seconds=(
                        worker_elapsed + (time.perf_counter() - parent_started)
                    ),
                    peak_working_set_bytes=max(
                        peak_memory,
                        current_process_peak_working_set_bytes(),
                    ),
                )
                _record_trial_diagnostics_or_raise(
                    database,
                    job_id,
                    result.ordinal,
                    diagnostics,
                    owner_worker_id,
                )
            # The production pool reports cancellation at the pool level and
            # terminates its workers; it does not return child CANCELLED results.
            # Keep this branch defensive for injected pool implementations.
            elif result.status == "CANCELLED":
                timing = ResearchTimingRecorder(
                    elapsed_scope_id="process_worker_function_through_staging/v1"
                )
                timing.merge(getattr(result, "diagnostics", None))
                cancelled = planned.model_copy(
                    update={
                        "status": "CANCELLED",
                        "execution_state": "cancelled",
                        "error": result.error or "process worker cancelled",
                        "diagnostics": getattr(result, "diagnostics", None)
                        or timing.finalize(
                            status="CANCELLED",
                            worker_elapsed_seconds=worker_elapsed,
                            process_elapsed_seconds=worker_elapsed,
                            end_to_end_elapsed_seconds=worker_elapsed,
                            peak_working_set_bytes=max(
                                peak_memory,
                                current_process_peak_working_set_bytes(),
                            ),
                        ),
                    }
                )
                with SqliteStudioRunStore(database) as store:
                    store.seal_research_search_trial(
                        job_id,
                        result.ordinal,
                        cancelled,
                        worker_id=owner_worker_id,
                        allow_legacy_embedded=legacy_compatibility,
                    )
            elif result.status != "CANCELLED":
                raise ResearchSearchProgressError(
                    f"worker returned unsupported status {result.status!r}"
                )
            with _coordinator_leaf(
                coordinator_leaves,
                "coordinator_heartbeat",
                enabled=record_wall_intervals,
            ):
                progress_writer.update("REPLAYING", (snapshot, None, 0, 0))
                progress_writer.flush()

        def on_result_timed(result: WorkerResult, snapshot: Any) -> None:
            if not record_wall_intervals:
                on_result(result, snapshot)
                return
            started = time.perf_counter()
            try:
                on_result(result, snapshot)
            finally:
                result_seconds.append(time.perf_counter() - started)
                worker_intervals.extend(
                    list(item)
                    for item in (getattr(result, "diagnostics", None) or {}).get(
                        "wall_intervals", []
                    )
                )

        if pool is None:
            pool_kwargs: dict[str, Any] = {}
            if diagnostic_mode:
                # Keep the default constructor call unchanged for compatibility
                # injectors; tracing is an explicit opt-in diagnostic boundary.
                pool_kwargs["diagnostic_mode"] = True
            if max_retries is not None:
                pool_kwargs["max_retries"] = max_retries
            pool = BoundedProcessPool(worker_count, **pool_kwargs)
        try:
            pool_started = time.perf_counter() if record_wall_intervals else None
            try:
                report = pool.run(
                    tasks,
                    should_cancel=cancelled,
                    on_progress=on_worker_progress,
                    on_result=(on_result_timed if record_wall_intervals else on_result),
                )
            finally:
                progress_writer.flush()
            pool_ended = time.perf_counter() if record_wall_intervals else None
        except ResearchSearchIdentityMismatch:
            # The pool admits all queued work as RUNNING before the first
            # result returns. If identity failure aborts the pool, close any
            # remaining coordinator-owned leases as failed rather than
            # leaving restart-unsafe RUNNING rows behind.
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is not None:
                    if current.status in {"CANCELLING", "CANCELLED"}:
                        store.finalize_cancelling_research_search_job(job_id)
                    for trial in current.trials:
                        if trial.status != "RUNNING":
                            continue
                        latest = store.get_research_search_job_status(job_id)
                        if latest is None:
                            break
                        if latest.status in {"CANCELLING", "CANCELLED"}:
                            store.finalize_cancelling_research_search_job(job_id)
                            break
                        if latest.worker_id != owner_worker_id:
                            break
                        aborted = trial.model_copy(
                            update={
                                "status": "FAILED",
                                "execution_state": "failed",
                                "error": (
                                    "process-parallel search aborted after an "
                                    "executed configuration identity mismatch"
                                ),
                            }
                        )
                        updated = store.seal_research_search_trial(
                            job_id,
                            trial.ordinal,
                            aborted,
                            worker_id=owner_worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                        )
                        if updated is not None and updated.status in {
                            "CANCELLING",
                            "CANCELLED",
                        }:
                            store.finalize_cancelling_research_search_job(job_id)
                            break
            raise
        if report.cancelled:
            with SqliteStudioRunStore(database) as store:
                store.finalize_cancelling_research_search_job(job_id)
            discard_staged_job_staging(staging_root, job_id=job_id)
        final = report.snapshot
        process_diagnostics = process_memory_diagnostics(
            allocation_tracing=diagnostic_mode,
            allocation_trace_peak_bytes=final.allocation_trace_high_water_bytes,
            process_lifetime_peak_working_set_bytes=final.memory_high_water_bytes,
        )
        wall_partition = None
        if pool_started is not None and pool_ended is not None:
            leaf_seconds: dict[str, float] = {}
            for name, leaf_started, leaf_ended in coordinator_leaves:
                leaf_seconds[name] = leaf_seconds.get(name, 0.0) + (
                    leaf_ended - leaf_started
                )
            wall_partition = partition_wall_window(
                pool_started,
                pool_ended,
                [
                    (str(name), float(leaf_started), float(leaf_ended))
                    for name, leaf_started, leaf_ended in [
                        *coordinator_leaves,
                        *worker_intervals,
                    ]
                ],
            )
            wall_partition.update(
                {
                    "pool_started_perf": pool_started,
                    "pool_ended_perf": pool_ended,
                    "coordinator_leaf_seconds": leaf_seconds,
                    "coordinator_result_seconds": sum(result_seconds),
                    "worker_interval_count": len(worker_intervals),
                }
            )
        result_diagnostics = {
            "configured_workers": final.configured_workers,
            "active_workers": final.active_workers,
            "queued_trials": final.queued_trials,
            "completed_throughput_per_second": final.throughput_per_second,
            "parallel_efficiency": final.parallel_efficiency,
            "cpu_utilization_percent": final.cpu_utilization_percent,
            "memory_high_water_bytes": final.memory_high_water_bytes,
            "process_message_bytes": final.process_message_bytes,
            "active_workers_high_water": final.active_workers_high_water,
            "worker_cache_diagnostics": worker_cache_diagnostics,
            "diagnostics": process_diagnostics,
        }
        if wall_partition is not None:
            result_diagnostics["wall_partition"] = wall_partition
        return result_diagnostics

    @staticmethod
    def _refresh_staged_outcomes(job: ResearchSearchJob) -> ResearchSearchJob:
        """Derive hard-gate/ranking facts from development evidence only."""
        refreshed: list[ResearchSearchTrial] = []
        for trial in job.trials:
            if trial.status == "COMPLETED":
                passed = _hard_gate_passes(trial)
                gate_state = _hard_gate_state(trial)
                if gate_state == "PASSED" and not passed:
                    gate_state = "FAILED"
                trial = trial.model_copy(
                    update={
                        "hard_gate_state": gate_state,
                        "ranking_eligible": passed,
                    }
                )
            refreshed.append(
                trial.model_copy(update={"compact_outcome": _compact_outcome(trial)})
            )
        return job.model_copy(update={"trials": refreshed})

    def _execute_staged_serial_batch(
        self,
        *,
        job_id: str,
        database: Path,
        repository_root: Path | None,
        owner_worker_id: str,
        project: ResearchProject,
        selection: ResearchDataSelection,
        configuration: ResearchConfigurationRecord,
        benchmark: ResearchBenchmarkSelection | None,
        trial_executor: TrialExecutor | None,
        legacy_compatibility: bool,
    ) -> None:
        """Execute one durable staged batch through the canonical evidence seam."""
        if repository_root is None:
            repository = studio_production_panel_repository()
            repository_root = Path(getattr(repository, "root", DEFAULT_ARCHIVE))
            panel = repository.get()
        else:
            repository_root = Path(repository_root)
            panel = read_synchronized_production_archive(repository_root)
        browser = DatasetAnalysisService(repository_root).datasets()
        defaults = build_gridlab_studio_configuration()
        with SqliteStudioRunStore(database) as store:
            current = store.get_research_search_job_status(job_id)
        if current is None:
            return
        for planned in current.trials:
            if planned.status != "PENDING":
                continue
            with SqliteStudioRunStore(database) as store:
                claimed = store.claim_research_search_trial(
                    job_id, planned.ordinal, worker_id=owner_worker_id
                )
            if claimed is None:
                continue
            timing = ResearchTimingRecorder()
            trial_started = time.perf_counter()
            try:
                request = _trial_request(project, selection, configuration, planned)
                reusable = None
                if planned.trial_cache_key:
                    RESEARCH_CACHE.get_trial(planned.trial_cache_key)
                    with SqliteStudioRunStore(database) as reuse_store:
                        reusable = reuse_store.find_reusable_research_trial(
                            claimed.project_id, planned.trial_cache_key
                        )
                if reusable is not None:
                    reused_diagnostics = timing.finalize(
                        status="REUSED",
                        worker_elapsed_seconds=time.perf_counter() - trial_started,
                        process_elapsed_seconds=time.perf_counter() - trial_started,
                        end_to_end_elapsed_seconds=time.perf_counter() - trial_started,
                        peak_working_set_bytes=current_process_peak_working_set_bytes(),
                    )
                    sealed = planned.model_copy(
                        update={
                            "status": "COMPLETED",
                            "execution_state": "reused",
                            "engine_configuration_identity": planned.planned_engine_configuration_identity,
                            "execution_identity": planned.planned_execution_identity,
                            "result": None,
                            "result_id": reusable["result_id"],
                            "artifact_id": reusable["artifact_id"],
                            "artifact_digest": reusable["artifact_digest"],
                            "artifact_byte_length": reusable["artifact_byte_length"],
                            "artifact_sections": list(reusable["artifact_sections"]),
                            "result_summary": copy.deepcopy(reusable["result_summary"]),
                            "reused_from_job_id": reusable["job_id"],
                            "reused_from_trial_ordinal": reusable["trial_ordinal"],
                            "diagnostics": reused_diagnostics,
                        }
                    )
                else:
                    RESEARCH_CACHE.record("engine_executions")
                    evidence = (
                        compute_gridlab_run_evidence(
                            request,
                            browser,
                            panel,
                            repository_root,
                            defaults,
                            build_provenance=(
                                claimed.preview.build_provenance.model_dump(mode="json")
                                if claimed.preview.build_provenance is not None
                                else None
                            ),
                            timing=timing,
                        )
                        if trial_executor is None
                        else _timed_trial_executor(
                            timing,
                            trial_executor,
                            request,
                            browser,
                            panel,
                            repository_root,
                            defaults,
                        )
                    )
                    actual_identity = (
                        evidence.submitted_configuration.effective_identity
                    )
                    expected_identity = planned.planned_engine_configuration_identity
                    if actual_identity != expected_identity:
                        mismatch = executed_identity_mismatch_reason(
                            expected_identity, actual_identity
                        )
                        failed_evidence = evidence.model_dump(mode="json")
                        sealed = planned.model_copy(
                            update={
                                "status": "FAILED",
                                "execution_state": "failed",
                                "engine_configuration_identity": actual_identity,
                                "result": failed_evidence,
                                "error": mismatch,
                                "diagnostics": timing.finalize(
                                    status="FAILED",
                                    worker_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    process_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    end_to_end_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                                ),
                            }
                        )
                        with SqliteStudioRunStore(database) as store:
                            updated = store.seal_research_search_trial(
                                job_id,
                                planned.ordinal,
                                sealed,
                                worker_id=owner_worker_id,
                                allow_legacy_embedded=legacy_compatibility,
                            )
                        if _stop_after_seal_cancellation(database, job_id, updated):
                            return
                        _record_trial_diagnostics_or_raise(
                            database,
                            job_id,
                            planned.ordinal,
                            sealed.diagnostics,
                            owner_worker_id,
                        )
                        raise ResearchSearchIdentityMismatch(mismatch)
                    with timing.phase("model_projection"):
                        evidence_payload = evidence.model_dump(mode="json")
                    evidence_provenance = evidence_payload.setdefault("provenance", {})
                    if (
                        trial_executor is None
                        and evidence_provenance.get("execution_identity")
                        != planned.planned_execution_identity
                    ):
                        mismatch = (
                            "executed implementation identity mismatch: "
                            f"expected {planned.planned_execution_identity}; got "
                            f"{evidence_provenance.get('execution_identity')}"
                        )
                        sealed = planned.model_copy(
                            update={
                                "status": "FAILED",
                                "execution_state": "failed",
                                "engine_configuration_identity": actual_identity,
                                "execution_identity": evidence_provenance.get(
                                    "execution_identity"
                                ),
                                "result": evidence_payload,
                                "error": mismatch,
                                "diagnostics": timing.finalize(
                                    status="FAILED",
                                    worker_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    process_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    end_to_end_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                                ),
                            }
                        )
                        with SqliteStudioRunStore(database) as store:
                            updated = store.seal_research_search_trial(
                                job_id,
                                planned.ordinal,
                                sealed,
                                worker_id=owner_worker_id,
                                allow_legacy_embedded=legacy_compatibility,
                            )
                        if _stop_after_seal_cancellation(database, job_id, updated):
                            return
                        _record_trial_diagnostics_or_raise(
                            database,
                            job_id,
                            planned.ordinal,
                            sealed.diagnostics,
                            owner_worker_id,
                        )
                        raise ResearchSearchIdentityMismatch(mismatch)
                    if claimed.preview.build_provenance is not None:
                        admitted = claimed.preview.build_provenance.model_dump(
                            mode="json"
                        )
                        # Compatibility executors from before Ticket 82 may not
                        # expose provenance.  Bind their result to the planned
                        # identity while explicitly keeping it non-portable.
                        for key in (
                            "build_identity",
                            "source_revision",
                            "source_status",
                            "source_tree_identity",
                            "dependency_lock_identity",
                            "evidence_schema_identity",
                        ):
                            evidence_provenance.setdefault(key, admitted.get(key))
                        evidence_provenance.setdefault(
                            "execution_identity", planned.planned_execution_identity
                        )
                    with timing.phase("hard_gate_evaluation"):
                        staged_result = decorate_staged_evidence(
                            planned,
                            evaluate_hard_gates(evidence_payload),
                        )
                    sealed = planned.model_copy(
                        update={
                            "status": "COMPLETED",
                            "execution_state": "executed",
                            "engine_configuration_identity": actual_identity,
                            "execution_identity": evidence_provenance.get(
                                "execution_identity"
                            ),
                            "result": staged_result,
                        }
                    )
                artifact_record = None
                if isinstance(sealed.result, dict):
                    engine_payload = sealed.result.get("engine", {})
                    if isinstance(engine_payload, dict):
                        timing.update_counts(
                            bars=int(engine_payload.get("bars", 0) or 0),
                            fills=len(engine_payload.get("trades", []) or []),
                        )
                if (
                    sealed.status == "COMPLETED"
                    and claimed.result_storage == "artifacts"
                    and isinstance(sealed.result, dict)
                ):
                    with timing.phase("artifact_encoding_compression"):
                        artifact_record = build_artifact_record(
                            claimed, sealed, sealed.result, verify=False
                        )
                    with timing.phase("verification"):
                        verify_artifact_record(
                            artifact_record,
                            expected_job=claimed,
                            expected_trial=sealed,
                            sections_to_verify=ARTIFACT_IDENTITY_SECTIONS,
                        )
                    timing.update_raw_bytes(
                        result=artifact_record["result_byte_length"]
                    )
                    timing.update_compressed_bytes(
                        artifact=sum(
                            item["byte_length"]
                            for item in artifact_record["sections"].values()
                        ),
                        manifest=artifact_record["manifest_byte_length"],
                    )
                    timing.update_counts(
                        artifact_sections=len(artifact_record["sections"])
                    )
                sealed = sealed.model_copy(
                    update={
                        "diagnostics": timing.finalize(
                            status=sealed.status,
                            worker_elapsed_seconds=time.perf_counter() - trial_started,
                            process_elapsed_seconds=time.perf_counter() - trial_started,
                            end_to_end_elapsed_seconds=time.perf_counter()
                            - trial_started,
                            peak_working_set_bytes=current_process_peak_working_set_bytes(),
                        )
                    }
                )
                with timing.phase("persistence"):
                    with SqliteStudioRunStore(database) as store:
                        updated = store.seal_research_search_trial(
                            job_id,
                            planned.ordinal,
                            sealed,
                            worker_id=owner_worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                            artifact_record=artifact_record,
                            reuse_source=(
                                (reusable["job_id"], reusable["trial_ordinal"])
                                if reusable is not None
                                else None
                            ),
                        )
                if updated is None:
                    return
                if _stop_after_seal_cancellation(database, job_id, updated):
                    return
                final_diagnostics = timing.finalize(
                    status=sealed.status,
                    worker_elapsed_seconds=time.perf_counter() - trial_started,
                    process_elapsed_seconds=time.perf_counter() - trial_started,
                    end_to_end_elapsed_seconds=time.perf_counter() - trial_started,
                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                )
                _record_trial_diagnostics_or_raise(
                    database,
                    job_id,
                    planned.ordinal,
                    final_diagnostics,
                    owner_worker_id,
                )
                if sealed.trial_cache_key and sealed.status == "COMPLETED":
                    stored = next(
                        item
                        for item in updated.trials
                        if item.ordinal == planned.ordinal
                    )
                    if stored.result_id and stored.artifact_id:
                        RESEARCH_CACHE.put_trial(
                            TrialOutcomeReference(
                                cache_key=sealed.trial_cache_key,
                                source_job_id=(
                                    reusable["job_id"] if reusable else job_id
                                ),
                                source_trial_ordinal=(
                                    reusable["trial_ordinal"]
                                    if reusable
                                    else planned.ordinal
                                ),
                                result_id=stored.result_id,
                                artifact_id=stored.artifact_id,
                                artifact_digest=stored.artifact_digest or "",
                                artifact_byte_length=stored.artifact_byte_length or 0,
                                artifact_sections=tuple(stored.artifact_sections),
                                result_summary=copy.deepcopy(stored.result_summary),
                                byte_size=stored.artifact_byte_length or 0,
                            )
                        )
            except ResearchSearchIdentityMismatch:
                raise
            except Exception as exc:  # preserve each failed trial outcome
                logger.exception(
                    "Research Search trial failed (job=%s, ordinal=%s)",
                    job_id,
                    planned.ordinal,
                )
                failure_diagnostics = timing.finalize(
                    status="FAILED",
                    worker_elapsed_seconds=time.perf_counter() - trial_started,
                    process_elapsed_seconds=time.perf_counter() - trial_started,
                    end_to_end_elapsed_seconds=time.perf_counter() - trial_started,
                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                )
                failed = planned.model_copy(
                    update={
                        "status": "FAILED",
                        "execution_state": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                        "diagnostics": failure_diagnostics,
                    }
                )
                with SqliteStudioRunStore(database) as store:
                    updated = store.seal_research_search_trial(
                        job_id,
                        planned.ordinal,
                        failed,
                        worker_id=owner_worker_id,
                        allow_legacy_embedded=legacy_compatibility,
                    )
                if updated is not None:
                    _record_trial_diagnostics_or_raise(
                        database,
                        job_id,
                        planned.ordinal,
                        failure_diagnostics,
                        owner_worker_id,
                    )

    def _advance_staged_search(
        self,
        *,
        current: ResearchSearchJob,
        database: Path,
        owner_worker_id: str,
        project: ResearchProject,
        selection: ResearchDataSelection,
        configuration: ResearchConfigurationRecord,
        benchmark: ResearchBenchmarkSelection | None,
        legacy_compatibility: bool,
    ) -> bool:
        """Append deterministic refinement or freeze finalists after a batch."""
        current = self._refresh_staged_outcomes(current)
        if current.stage == "BROAD_EXPLORATION":
            decisions = select_distinct_neighborhoods(
                current.trials,
                current.preview.normalized_domains,
                max_seeds=current.preview.stage_budgets.get(
                    "neighborhood_selection", MAX_PLATEAU_SEEDS
                ),
            )
            local_budget = current.preview.stage_budgets.get("local_refinement", 0)
            local_trials: list[ResearchSearchTrial] = []
            seen_identities = {trial.configuration_identity for trial in current.trials}
            defaults = build_gridlab_studio_configuration()
            for decision in decisions:
                if not decision.get("entered") or len(local_trials) >= local_budget:
                    continue
                center = next(
                    (
                        trial
                        for trial in current.trials
                        if trial.ordinal == decision.get("seed_ordinal")
                    ),
                    None,
                )
                if center is None:
                    continue
                for parameters in build_local_refinement_parameters(
                    center, current.preview.normalized_domains
                ):
                    if len(local_trials) >= local_budget:
                        break
                    build_provenance = current.preview.build_provenance
                    if build_provenance is None:
                        raise ResearchSearchServiceError(
                            "local refinement requires admitted build provenance"
                        )
                    local_trials.append(
                        _trial_for_parameters(
                            ordinal=len(current.trials) + len(local_trials),
                            parameters=parameters,
                            stage="LOCAL_REFINEMENT",
                            evidence_level="refinement",
                            project=project,
                            selection=selection,
                            configuration=configuration,
                            benchmark=benchmark,
                            execution_defaults=defaults,
                            build_provenance=build_provenance,
                            seen_identities=seen_identities,
                            neighborhood_id=decision.get("neighborhood_id"),
                            neighborhood_decision="entered from hard-gated development seed",
                        )
                    )
            if local_trials:
                updated = current.model_copy(
                    update={
                        "trials": [*current.trials, *local_trials],
                        "status": "RUNNING",
                        "phase": "LOCAL_REFINEMENT",
                        "checkpoint": "local-neighborhoods-declared",
                        "stage": "LOCAL_REFINEMENT",
                        "stage_index": 3,
                        "stage_progress": 0,
                        "stage_budget": local_budget,
                        "stage_consumed": 0,
                        "stage_remaining": len(local_trials),
                        "planned_trials": len(current.trials) + len(local_trials),
                        "neighborhood_decisions": decisions,
                        "worker_id": owner_worker_id,
                        "claimed_at": current.claimed_at,
                        "updated_at": datetime.now(timezone.utc),
                    }
                )
                with SqliteStudioRunStore(database) as store:
                    store.save_research_search_job(
                        updated, allow_legacy_embedded=legacy_compatibility
                    )
                return True
            current = current.model_copy(
                update={
                    "neighborhood_decisions": decisions,
                    "stage": "FINALIST_REPLAY",
                    "stage_index": 4,
                    "stage_progress": 100,
                    "phase": "FINALIST_REPLAY",
                    "checkpoint": "no-refinement-neighborhoods",
                }
            )
        if current.stage == "LOCAL_REFINEMENT":
            decisions = list(current.neighborhood_decisions)
            finalists: list[int] = []
            rationales: list[str] = []
            for decision in decisions:
                if not decision.get("entered"):
                    continue
                center = next(
                    (
                        trial
                        for trial in current.trials
                        if trial.ordinal == decision.get("seed_ordinal")
                    ),
                    None,
                )
                if center is None:
                    continue
                neighborhood_parameters = build_local_refinement_parameters(
                    center, current.preview.normalized_domains
                )
                plateau = evaluate_search_plateau(
                    center,
                    current.trials,
                    neighborhood_parameters,
                    current.preview.normalized_domains,
                )
                decision.update({"plateau": plateau})
                rationales.append(f"seed {center.ordinal}: {plateau['reason']}")
                if not plateau["qualified"]:
                    continue
                members = [
                    trial
                    for trial in current.trials
                    if trial.parameters in neighborhood_parameters
                    or trial.ordinal == center.ordinal
                ]
                for trial in rank_search_trials(members)[
                    : current.preview.stage_budgets.get(
                        "finalist_replay", MAX_FINALISTS
                    )
                ]:
                    if trial.ordinal not in finalists:
                        finalists.append(trial.ordinal)
            finalist_set = set(finalists[:MAX_FINALISTS])
            source_trials = [
                trial for trial in current.trials if trial.ordinal in finalist_set
            ]
            finalist_trials: list[ResearchSearchTrial] = []
            for offset, source in enumerate(source_trials):
                stage_identity = finalist_replay_identity(
                    current.identity.family, source
                )
                replay = source.model_copy(
                    update={
                        "ordinal": len(current.trials) + offset,
                        "stage": "FINALIST_REPLAY",
                        "evidence_level": "finalist",
                        "evidence_stage_identity": stage_identity,
                        "finalist_source_ordinal": source.ordinal,
                        "finalist": True,
                        "finalist_rationale": "full canonical development evidence replayed after hard-gated plateau freeze",
                        "status": "PENDING",
                        "execution_state": "not_attempted",
                        "hard_gate_state": "NOT_EVALUATED",
                        "ranking_eligible": False,
                        "engine_configuration_identity": None,
                        "trial_cache_key": None,
                        "reused_from_job_id": None,
                        "reused_from_trial_ordinal": None,
                        "result": None,
                        "result_id": None,
                        "artifact_id": None,
                        "artifact_digest": None,
                        "artifact_byte_length": None,
                        "artifact_sections": [],
                        "result_summary": {},
                        "error": None,
                    }
                )
                finalist_trials.append(
                    replay.model_copy(
                        update={
                            "trial_cache_key": trial_cache_key_for(
                                selection=selection,
                                benchmark=benchmark,
                                trial=replay,
                            )
                        }
                    )
                )
            updated_trials = [
                trial.model_copy(update={"compact_outcome": _compact_outcome(trial)})
                for trial in [*current.trials, *finalist_trials]
            ]
            finalist_ordinals = [trial.ordinal for trial in finalist_trials]
            current = current.model_copy(
                update={
                    "trials": updated_trials,
                    "neighborhood_decisions": decisions,
                    "finalist_ordinals": finalist_ordinals,
                    "finalist_identities": [
                        trial.configuration_identity for trial in finalist_trials
                    ],
                    "finalist_rationale": rationales,
                    "stage": "FINALIST_REPLAY",
                    "stage_index": 4,
                    "stage_progress": 0 if finalist_trials else 100,
                    "stage_budget": current.preview.stage_budgets.get(
                        "finalist_replay", MAX_FINALISTS
                    ),
                    "stage_consumed": 0,
                    "stage_remaining": len(finalist_trials),
                    "phase": "FINALIST_REPLAY",
                    "checkpoint": "finalists-declared"
                    if finalist_trials
                    else "no-qualified-finalists",
                    "planned_trials": len(updated_trials),
                    "consumed_budget": sum(
                        trial.status != "PENDING" for trial in updated_trials
                    ),
                    "remaining_budget": sum(
                        trial.status == "PENDING" for trial in updated_trials
                    ),
                    "winner_eligible": False,
                }
            )
        elif current.stage != "FINALIST_REPLAY":
            current = current.model_copy(
                update={
                    "finalist_ordinals": [],
                    "finalist_identities": [],
                    "finalist_rationale": current.finalist_rationale
                    or [
                        "No hard-gated development plateau qualified for finalist evidence."
                    ],
                    "winner_eligible": False,
                }
            )
        with SqliteStudioRunStore(database) as store:
            store.save_research_search_job(
                current.model_copy(update={"updated_at": datetime.now(timezone.utc)}),
                allow_legacy_embedded=legacy_compatibility,
            )
        return current.stage == "FINALIST_REPLAY" and any(
            trial.status == "PENDING" and trial.stage == "FINALIST_REPLAY"
            for trial in current.trials
        )

    def _execute_staged(
        self,
        *,
        job_id: str,
        database: Path,
        repository_root: Path | None,
        trial_executor: TrialExecutor | None,
        workers: int | None,
        claimed: ResearchSearchJob,
        worker_id: str,
        cache_scope: Any,
        diagnostic_mode: bool = False,
    ) -> None:
        """Drive one staged job and close its process pool on every exit path."""
        parallel_enabled = (
            trial_executor is None
            and compute_gridlab_run_evidence
            is research_search_parallel.compute_gridlab_run_evidence
        )
        parallel_pool: BoundedProcessPool | None = None
        if parallel_enabled:
            pool_kwargs = _process_pool_kwargs(
                selected_receipt=_selected_receipt_constrains_execution(
                    claimed.preview
                ),
                diagnostic_mode=diagnostic_mode,
            )
            parallel_pool = BoundedProcessPool(workers, **pool_kwargs)
            if hasattr(parallel_pool, "reuse_workers"):
                parallel_pool.reuse_workers = True
        try:
            self._execute_staged_with_job_pool(
                job_id=job_id,
                database=database,
                repository_root=repository_root,
                trial_executor=trial_executor,
                workers=workers,
                claimed=claimed,
                worker_id=worker_id,
                cache_scope=cache_scope,
                diagnostic_mode=diagnostic_mode,
                parallel_pool=parallel_pool,
            )
        finally:
            close_pool = getattr(parallel_pool, "close", None)
            if callable(close_pool):
                close_pool()

    def _execute_staged_with_job_pool(
        self,
        *,
        job_id: str,
        database: Path,
        repository_root: Path | None,
        trial_executor: TrialExecutor | None,
        workers: int | None,
        claimed: ResearchSearchJob,
        worker_id: str,
        cache_scope: Any,
        diagnostic_mode: bool = False,
        parallel_pool: BoundedProcessPool | None = None,
    ) -> None:
        """Drive broad, refinement, and finalist stages under one durable lease."""
        with SqliteStudioRunStore(database) as store:
            project, selection, configuration, benchmark = _dependencies(
                claimed.project_id, store
            )
            admission_errors = _benchmark_admission_errors(
                project, selection, configuration, benchmark, store
            )
        if admission_errors:
            raise ResearchSearchServiceError(
                "benchmark admission is no longer comparable: "
                + "; ".join(admission_errors)
            )
        if selection is None or configuration is None:
            raise ResearchSearchServiceError(
                "project search dependencies are unavailable"
            )
        verified_preview, broad_trials = build_search_plan(
            project, selection, configuration, benchmark, claimed.request
        )
        if (
            not verified_preview.valid
            or verified_preview.family_identity != claimed.identity.family
        ):
            raise ResearchSearchServiceError(
                "search family identity is no longer compatible with the reviewed plan"
            )
        with SqliteStudioRunStore(database) as store:
            current = store.get_research_search_job_status(job_id)
        if current is None or len(current.trials) < len(broad_trials):
            raise ResearchSearchServiceError(
                "persisted broad trial family is incomplete"
            )
        for expected, actual in zip(broad_trials, current.trials):
            if (
                expected.ordinal != actual.ordinal
                or expected.parameters != actual.parameters
                or expected.configuration_identity != actual.configuration_identity
                or expected.planned_engine_configuration_identity
                != actual.planned_engine_configuration_identity
                or expected.static_feasibility != actual.static_feasibility
            ):
                raise ResearchSearchServiceError(
                    "persisted trial checkpoints no longer match the immutable reviewed plan"
                )
        legacy_compatibility = current.result_storage != "artifacts"
        aggregate_parallel: dict[str, Any] = {}
        if current.diagnostics.get("staged_phases"):
            aggregate_parallel["staged_phase_diagnostics"] = copy.deepcopy(
                current.diagnostics["staged_phases"]
            )
        previous_process_summary = current.diagnostics.get("process")
        if (
            isinstance(previous_process_summary, dict)
            and previous_process_summary.get("schema_version")
            == "bounded-search-process-diagnostics/v1"
        ):
            aggregate_parallel["process_summary"] = copy.deepcopy(
                previous_process_summary
            )
        while True:
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
            if current is None:
                return
            if current.status in {"CANCELLING", "CANCELLED"}:
                with SqliteStudioRunStore(database) as store:
                    store.finalize_research_search_job(
                        job_id, worker_id=worker_id, cancelled=True
                    )
                return
            pending = [trial for trial in current.trials if trial.status == "PENDING"]
            if pending:
                use_parallel = parallel_pool is not None
                if use_parallel:
                    if repository_root is None:
                        repository = studio_production_panel_repository()
                        root = Path(getattr(repository, "root", DEFAULT_ARCHIVE))
                    else:
                        root = Path(repository_root)
                    phase_started = time.perf_counter()
                    diagnostics = self._execute_parallel_trials(
                        job_id=job_id,
                        database=database,
                        repository_root=root,
                        owner_worker_id=worker_id,
                        project=project,
                        selection=selection,
                        configuration=configuration,
                        benchmark=benchmark,
                        verified_trials=current.trials,
                        workers=workers,
                        legacy_compatibility=legacy_compatibility,
                        diagnostic_mode=diagnostic_mode,
                        pool=parallel_pool,
                    )
                    _accumulate_staged_phase_diagnostics(
                        aggregate_parallel,
                        current.stage,
                        diagnostics,
                        parallel_batch_wall_seconds=time.perf_counter() - phase_started,
                    )
                    aggregate_parallel.update(
                        {
                            key: value
                            for key, value in diagnostics.items()
                            if key
                            not in {
                                "worker_cache_diagnostics",
                                "diagnostics",
                                "wall_partition",
                                "process_message_bytes",
                                "memory_high_water_bytes",
                                "configured_workers",
                                "active_workers_high_water",
                            }
                        }
                    )
                    process_summary = aggregate_parallel["process_summary"]
                    aggregate_parallel.update(
                        {
                            "configured_workers": process_summary[
                                "configured_workers_high_water"
                            ],
                            "active_workers_high_water": process_summary[
                                "active_workers_high_water"
                            ],
                            "memory_high_water_bytes": process_summary["memory"][
                                "per_process_lifetime_peak_working_set_bytes"
                            ],
                            "process_message_bytes": process_summary[
                                "process_message_bytes"
                            ],
                        }
                    )
                else:
                    self._execute_staged_serial_batch(
                        job_id=job_id,
                        database=database,
                        repository_root=repository_root,
                        owner_worker_id=worker_id,
                        project=project,
                        selection=selection,
                        configuration=configuration,
                        benchmark=benchmark,
                        trial_executor=trial_executor,
                        legacy_compatibility=legacy_compatibility,
                    )
                with SqliteStudioRunStore(database) as store:
                    refreshed = store.get_research_search_job_status(job_id)
                    if refreshed is not None:
                        stage_trials = [
                            trial
                            for trial in refreshed.trials
                            if trial.stage == refreshed.stage
                            or (
                                refreshed.stage == "BROAD_EXPLORATION"
                                and trial.stage == "BROAD_EXPLORATION"
                            )
                        ]
                        terminal_stage = sum(
                            trial.status != "PENDING" for trial in stage_trials
                        )
                        stage_budget = refreshed.stage_budget or len(stage_trials)
                        updated = self._refresh_staged_outcomes(
                            refreshed.model_copy(
                                update={
                                    "stage_consumed": terminal_stage,
                                    "stage_remaining": max(
                                        stage_budget - terminal_stage, 0
                                    ),
                                    "stage_progress": min(
                                        100,
                                        int(
                                            terminal_stage
                                            * 100
                                            / max(len(stage_trials), 1)
                                        ),
                                    ),
                                    "consumed_budget": sum(
                                        trial.status
                                        in {
                                            "COMPLETED",
                                            "FAILED",
                                            "REJECTED",
                                            "INVALID",
                                            "DUPLICATE",
                                        }
                                        for trial in refreshed.trials
                                    ),
                                    "remaining_budget": sum(
                                        trial.status == "PENDING"
                                        for trial in refreshed.trials
                                    ),
                                    "eta_confidence": "medium"
                                    if refreshed.status == "RUNNING"
                                    else "low",
                                    "updated_at": datetime.now(timezone.utc),
                                }
                            )
                        )
                        if "staged_phase_diagnostics" in aggregate_parallel:
                            persisted_diagnostics = dict(updated.diagnostics)
                            persisted_diagnostics["staged_phases"] = aggregate_parallel[
                                "staged_phase_diagnostics"
                            ]
                            persisted_diagnostics["process"] = aggregate_parallel[
                                "process_summary"
                            ]
                            updated = updated.model_copy(
                                update={"diagnostics": persisted_diagnostics}
                            )
                        aggregate_fields = {
                            key: value
                            for key, value in aggregate_parallel.items()
                            if key
                            not in {
                                "staged_phase_diagnostics",
                                "process_summary",
                                "active_workers_high_water",
                            }
                        }
                        store.save_research_search_job(
                            updated.model_copy(update=aggregate_fields),
                            allow_legacy_embedded=legacy_compatibility,
                        )
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
            if current is None:
                return
            if self._advance_staged_search(
                current=current,
                database=database,
                owner_worker_id=worker_id,
                project=project,
                selection=selection,
                configuration=configuration,
                benchmark=benchmark,
                legacy_compatibility=legacy_compatibility,
            ):
                continue
            with SqliteStudioRunStore(database) as store:
                final = store.get_research_search_job_status(job_id)
                if final is not None:
                    staged_phase_diagnostics = aggregate_parallel.get(
                        "staged_phase_diagnostics", {}
                    )
                    cache_diagnostics = RESEARCH_CACHE.scope_diagnostics(cache_scope)
                    for stage, phase in staged_phase_diagnostics.items():
                        for key, value in phase.get(
                            "worker_cache_diagnostics", {}
                        ).items():
                            cache_diagnostics[f"{stage}.{key}"] = int(value)
                    aggregate_fields = {
                        key: value
                        for key, value in aggregate_parallel.items()
                        if key
                        not in {
                            "staged_phase_diagnostics",
                            "process_summary",
                            "wall_partition",
                            "active_workers_high_water",
                        }
                    }
                    diagnostics = {
                        **final.diagnostics,
                        "staged_phases": staged_phase_diagnostics,
                    }
                    if "process_summary" in aggregate_parallel:
                        diagnostics["process"] = aggregate_parallel["process_summary"]
                    store.save_research_search_job(
                        final.model_copy(
                            update={
                                "cache_diagnostics": cache_diagnostics,
                                "diagnostics": diagnostics,
                                **aggregate_fields,
                                "eta_confidence": "high"
                                if final.finalist_ordinals
                                else "medium",
                                "updated_at": datetime.now(timezone.utc),
                            }
                        ),
                        allow_legacy_embedded=legacy_compatibility,
                    )
                store.finalize_research_search_job(job_id, worker_id=worker_id)
            return

    def execute(
        self,
        job_id: str,
        database: Path,
        repository_root: Path | None = None,
        *,
        trial_executor: TrialExecutor | None = None,
        workers: int | None = None,
        diagnostic_mode: bool = False,
    ) -> None:
        worker_id = str(uuid4())
        with SqliteStudioRunStore(database) as store:
            claimed = store.claim_research_search_job(
                job_id, worker_id=worker_id, lease_seconds=300
            )
        if claimed is None:
            return
        cache_scope = RESEARCH_CACHE.begin_scope()
        legacy_compatibility = claimed.result_storage != "artifacts"
        try:
            if _selected_receipt_constrains_execution(claimed.preview):
                # The exact selected-only receipt admits one worker and zero retries.
                if diagnostic_mode:
                    raise ResearchSearchServiceError(
                        "diagnostic execution is outside the exact selected-configuration capacity receipt"
                    )
                workers = 1
            if (
                claimed.request.execution_mode == "parameter_search"
                and claimed.preview.deterministic_policy
                == "deterministic_staged_search/v1"
            ):
                self._execute_staged(
                    job_id=job_id,
                    database=database,
                    repository_root=repository_root,
                    trial_executor=trial_executor,
                    workers=workers,
                    claimed=claimed,
                    worker_id=worker_id,
                    cache_scope=cache_scope,
                    diagnostic_mode=diagnostic_mode,
                )
                return
            with SqliteStudioRunStore(database) as store:
                project, selection, configuration, benchmark = _dependencies(
                    claimed.project_id, store
                )
                current = store.get_research_search_job_status(job_id)
                if current is None or current.status == "CANCELLING":
                    store.finalize_research_search_job(
                        job_id, worker_id=worker_id, cancelled=True
                    )
                    return
                if selection is None or configuration is None:
                    raise ResearchSearchServiceError(
                        "project search dependencies are unavailable"
                    )
                admission_errors = _benchmark_admission_errors(
                    project, selection, configuration, benchmark, store
                )
            if admission_errors:
                raise ResearchSearchServiceError(
                    "benchmark admission is no longer comparable: "
                    + "; ".join(admission_errors)
                )
            verified_preview, verified_trials = build_search_plan(
                project, selection, configuration, benchmark, claimed.request
            )
            if (
                not verified_preview.valid
                or verified_preview.family_identity != claimed.identity.family
                or (
                    claimed.request.reviewed_plan_identity
                    and claimed.request.reviewed_plan_identity
                    != verified_preview.family_identity
                )
            ):
                raise ResearchSearchServiceError(
                    "search family identity is no longer compatible with the reviewed plan"
                )
            if len(verified_trials) != len(claimed.trials) or any(
                left.ordinal != right.ordinal
                or left.configuration_identity != right.configuration_identity
                or left.planned_engine_configuration_identity
                != right.planned_engine_configuration_identity
                or left.parameters != right.parameters
                or left.static_feasibility != right.static_feasibility
                or left.rejection_reasons != right.rejection_reasons
                for left, right in zip(verified_trials, claimed.trials)
            ):
                raise ResearchSearchServiceError(
                    "persisted trial checkpoints no longer match the immutable reviewed plan"
                )

            replayable_trials = [
                trial
                for trial in verified_trials
                if trial.ordinal < len(claimed.trials)
                and claimed.trials[trial.ordinal].status in {"PENDING", "RUNNING"}
            ]
            if not replayable_trials:
                with SqliteStudioRunStore(database) as store:
                    store.finalize_research_search_job(job_id, worker_id=worker_id)
                return

            use_process_parallel = (
                trial_executor is None
                and compute_gridlab_run_evidence
                is research_search_parallel.compute_gridlab_run_evidence
            )
            parallel_diagnostics: dict[str, Any] = {}
            use_canonical_executor = trial_executor is None
            if use_process_parallel:
                if repository_root is None:
                    repository = studio_production_panel_repository()
                    repository_root = getattr(repository, "root", DEFAULT_ARCHIVE)
                else:
                    repository_root = Path(repository_root)
                parallel_diagnostics = self._execute_parallel_trials(
                    job_id=job_id,
                    database=database,
                    repository_root=Path(repository_root),
                    owner_worker_id=worker_id,
                    project=project,
                    selection=selection,
                    configuration=configuration,
                    benchmark=benchmark,
                    verified_trials=verified_trials,
                    workers=workers,
                    legacy_compatibility=legacy_compatibility,
                    diagnostic_mode=diagnostic_mode,
                    max_retries=(
                        0
                        if _selected_receipt_constrains_execution(claimed.preview)
                        else None
                    ),
                )
            else:
                if repository_root is None:
                    repository = studio_production_panel_repository()
                    repository_root = getattr(repository, "root", DEFAULT_ARCHIVE)
                    panel = repository.get()
                else:
                    repository_root = Path(repository_root)
                    panel = read_synchronized_production_archive(repository_root)
                browser = DatasetAnalysisService(repository_root).datasets()
                defaults = build_gridlab_studio_configuration()

            for ordinal, planned in enumerate(
                verified_trials if not use_process_parallel else []
            ):
                with SqliteStudioRunStore(database) as store:
                    current = store.get_research_search_job_status(job_id)
                    if current is None:
                        return
                    if current.status in {"CANCELLING", "CANCELLED"}:
                        store.finalize_research_search_job(
                            job_id, worker_id=worker_id, cancelled=True
                        )
                        return
                    if ordinal >= len(current.trials):
                        raise ResearchSearchServiceError(
                            "persisted trial list is incomplete"
                        )
                    if current.trials[ordinal].status in {
                        "COMPLETED",
                        "FAILED",
                        "INVALID",
                        "DUPLICATE",
                        "REJECTED",
                    }:
                        continue
                    claimed_trial = store.claim_research_search_trial(
                        job_id, ordinal, worker_id=worker_id
                    )
                if claimed_trial is None:
                    continue
                timing = ResearchTimingRecorder(
                    record_wall_intervals=wall_interval_recording_enabled()
                )
                trial_started = time.perf_counter()
                completed_before = sum(
                    item.status == "COMPLETED"
                    for item in claimed_trial.trials
                    if item.ordinal < ordinal
                )
                try:
                    request = _trial_request(project, selection, configuration, planned)

                    if planned.trial_cache_key:
                        # The in-process reference is only a hint. The store
                        # rechecks the immutable binding and artifact digest so
                        # a stale worker/cache entry can never become evidence.
                        RESEARCH_CACHE.get_trial(planned.trial_cache_key)
                        with SqliteStudioRunStore(database) as reuse_store:
                            reusable = reuse_store.find_reusable_research_trial(
                                claimed.project_id,
                                planned.trial_cache_key,
                            )
                        if reusable is not None:
                            reused = planned.model_copy(
                                update={
                                    "status": "COMPLETED",
                                    "execution_state": "reused",
                                    "engine_configuration_identity": (
                                        planned.planned_engine_configuration_identity
                                    ),
                                    "execution_identity": planned.planned_execution_identity,
                                    "result": None,
                                    "result_id": reusable["result_id"],
                                    "artifact_id": reusable["artifact_id"],
                                    "artifact_digest": reusable["artifact_digest"],
                                    "artifact_byte_length": reusable[
                                        "artifact_byte_length"
                                    ],
                                    "artifact_sections": list(
                                        reusable["artifact_sections"]
                                    ),
                                    "result_summary": copy.deepcopy(
                                        reusable["result_summary"]
                                    ),
                                    "reused_from_job_id": reusable["job_id"],
                                    "reused_from_trial_ordinal": reusable[
                                        "trial_ordinal"
                                    ],
                                    "diagnostics": timing.finalize(
                                        status="REUSED",
                                        worker_elapsed_seconds=time.perf_counter()
                                        - trial_started,
                                        process_elapsed_seconds=time.perf_counter()
                                        - trial_started,
                                        end_to_end_elapsed_seconds=time.perf_counter()
                                        - trial_started,
                                        peak_working_set_bytes=current_process_peak_working_set_bytes(),
                                    ),
                                }
                            )
                            with SqliteStudioRunStore(database) as store:
                                updated = store.seal_research_search_trial(
                                    job_id,
                                    ordinal,
                                    reused,
                                    worker_id=worker_id,
                                    allow_legacy_embedded=legacy_compatibility,
                                    reuse_source=(
                                        reusable["job_id"],
                                        reusable["trial_ordinal"],
                                    ),
                                )
                            if _stop_after_seal_cancellation(database, job_id, updated):
                                return
                            _record_trial_diagnostics_or_raise(
                                database,
                                job_id,
                                ordinal,
                                reused.diagnostics,
                                worker_id,
                            )
                            RESEARCH_CACHE.put_trial(
                                TrialOutcomeReference(
                                    cache_key=planned.trial_cache_key,
                                    source_job_id=reusable["job_id"],
                                    source_trial_ordinal=reusable["trial_ordinal"],
                                    result_id=reusable["result_id"],
                                    artifact_id=reusable["artifact_id"],
                                    artifact_digest=reusable["artifact_digest"] or "",
                                    artifact_byte_length=(
                                        reusable["artifact_byte_length"] or 0
                                    ),
                                    artifact_sections=tuple(
                                        reusable["artifact_sections"]
                                    ),
                                    result_summary=copy.deepcopy(
                                        reusable["result_summary"]
                                    ),
                                    byte_size=reusable["artifact_byte_length"] or 0,
                                )
                            )
                            continue

                    def persist_replay_progress(_phase: str, payload: Any) -> None:
                        completed_work, planned_work, completed, total = payload
                        try:
                            with SqliteStudioRunStore(database) as progress_store:
                                updated_progress = progress_store.heartbeat_research_search_job(
                                    job_id,
                                    worker_id=worker_id,
                                    work_completed=completed_work,
                                    work_total=planned_work,
                                    phase="REPLAYING",
                                    checkpoint=(
                                        f"trial-{ordinal}-bar-{completed}-of-{total}"
                                    ),
                                )
                                if updated_progress is None:
                                    raise ResearchSearchProgressError(
                                        "worker lease lost while replaying"
                                    )
                        except ResearchSearchProgressError:
                            raise
                        except Exception as exc:  # noqa: BLE001
                            raise ResearchSearchProgressError(
                                f"progress heartbeat failed: {exc}"
                            ) from exc

                    progress_writer = _CoalescedSearchProgressWriter(
                        persist_replay_progress
                    )

                    def report_progress(completed: int, total: int) -> None:
                        """Coalesce replay progress without changing sealed evidence."""
                        planned_work = len(replayable_trials) * max(total, 0)
                        completed_work = min(
                            planned_work,
                            completed_before * max(total, 0) + max(completed, 0),
                        )
                        progress_writer.update(
                            "REPLAYING",
                            (completed_work, planned_work, completed, total),
                        )

                    RESEARCH_CACHE.record("engine_executions")
                    try:
                        if use_canonical_executor:
                            evidence = compute_gridlab_run_evidence(
                                request,
                                browser,
                                panel,
                                repository_root,
                                defaults,
                                progress_callback=report_progress,
                                build_provenance=(
                                    verified_preview.build_provenance.model_dump(
                                        mode="json"
                                    )
                                    if verified_preview.build_provenance is not None
                                    else None
                                ),
                                timing=timing,
                            )
                        else:
                            assert trial_executor is not None
                            evidence = _timed_trial_executor(
                                timing,
                                trial_executor,
                                request,
                                browser,
                                panel,
                                repository_root,
                                defaults,
                            )
                    finally:
                        progress_writer.flush()
                    with timing.phase("model_projection"):
                        evidence_payload = evidence.model_dump(mode="json")
                    evidence_provenance = evidence_payload.get("provenance")
                    if not isinstance(evidence_provenance, dict):
                        evidence_provenance = {}
                    actual_engine_identity = (
                        evidence.submitted_configuration.effective_identity
                    )
                    expected_engine_identity = (
                        planned.planned_engine_configuration_identity
                    )
                    if expected_engine_identity is None:
                        expected_engine_identity = (
                            build_gridlab_run_configuration_preview(
                                request,
                                defaults,
                                symbol=selection.symbol,
                                base_asset=selection.base_asset,
                                quote_asset=selection.quote_asset,
                            ).effective_identity
                        )
                    if actual_engine_identity != expected_engine_identity:
                        mismatch = executed_identity_mismatch_reason(
                            expected_engine_identity, actual_engine_identity
                        )
                        sealed = planned.model_copy(
                            update={
                                "status": "FAILED",
                                "execution_state": "failed",
                                "engine_configuration_identity": actual_engine_identity,
                                "execution_identity": evidence_provenance.get(
                                    "execution_identity"
                                ),
                                "result": evidence_payload,
                                "error": mismatch,
                                "diagnostics": timing.finalize(
                                    status="FAILED",
                                    worker_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    process_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    end_to_end_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                                ),
                            }
                        )
                        with SqliteStudioRunStore(database) as store:
                            updated = store.seal_research_search_trial(
                                job_id,
                                ordinal,
                                sealed,
                                worker_id=worker_id,
                                allow_legacy_embedded=legacy_compatibility,
                            )
                        if _stop_after_seal_cancellation(database, job_id, updated):
                            return
                        raise ResearchSearchIdentityMismatch(mismatch)
                    evidence_provenance = evidence_payload.setdefault("provenance", {})
                    if use_canonical_executor and (
                        planned.planned_execution_identity is not None
                        and evidence_provenance.get("execution_identity")
                        != planned.planned_execution_identity
                    ):
                        mismatch = (
                            "executed implementation identity mismatch: "
                            f"expected {planned.planned_execution_identity}; got "
                            f"{evidence_provenance.get('execution_identity')}"
                        )
                        sealed = planned.model_copy(
                            update={
                                "status": "FAILED",
                                "execution_state": "failed",
                                "engine_configuration_identity": actual_engine_identity,
                                "execution_identity": evidence_provenance.get(
                                    "execution_identity"
                                ),
                                "result": evidence_payload,
                                "error": mismatch,
                                "diagnostics": timing.finalize(
                                    status="FAILED",
                                    worker_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    process_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    end_to_end_elapsed_seconds=time.perf_counter()
                                    - trial_started,
                                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                                ),
                            }
                        )
                        with SqliteStudioRunStore(database) as store:
                            updated = store.seal_research_search_trial(
                                job_id,
                                ordinal,
                                sealed,
                                worker_id=worker_id,
                                allow_legacy_embedded=legacy_compatibility,
                            )
                        if _stop_after_seal_cancellation(database, job_id, updated):
                            return
                        raise ResearchSearchIdentityMismatch(mismatch)
                    if (
                        not use_canonical_executor
                        and verified_preview.build_provenance is not None
                    ):
                        admitted = verified_preview.build_provenance.model_dump(
                            mode="json"
                        )
                        # Explicit test/compatibility executors predate the
                        # provenance envelope.  They remain auditable but are
                        # deliberately not portable candidate evidence.
                        for key in (
                            "build_identity",
                            "source_revision",
                            "source_status",
                            "source_tree_identity",
                            "dependency_lock_identity",
                            "evidence_schema_identity",
                        ):
                            evidence_provenance.setdefault(key, admitted.get(key))
                        evidence_provenance.setdefault(
                            "execution_identity", planned.planned_execution_identity
                        )
                    with timing.phase("hard_gate_evaluation"):
                        staged_result = decorate_staged_evidence(
                            planned,
                            evaluate_hard_gates(evidence_payload),
                        )
                    sealed = planned.model_copy(
                        update={
                            "status": "COMPLETED",
                            "execution_state": "executed",
                            "engine_configuration_identity": actual_engine_identity,
                            "execution_identity": evidence_provenance.get(
                                "execution_identity"
                            ),
                            "result": staged_result,
                        }
                    )
                except ResearchSearchIdentityMismatch:
                    raise
                except ResearchSearchProgressError:
                    raise
                except Exception as exc:  # preserve failures in the family ledger
                    sealed = planned.model_copy(
                        update={
                            "status": "FAILED",
                            "execution_state": "failed",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                artifact_record = None
                if isinstance(sealed.result, dict):
                    engine_payload = sealed.result.get("engine", {})
                    if isinstance(engine_payload, dict):
                        timing.update_counts(
                            bars=int(engine_payload.get("bars", 0) or 0),
                            fills=len(engine_payload.get("trades", []) or []),
                        )
                if (
                    sealed.status == "COMPLETED"
                    and claimed.result_storage == "artifacts"
                    and isinstance(sealed.result, dict)
                ):
                    with timing.phase("artifact_encoding_compression"):
                        artifact_record = build_artifact_record(
                            claimed, sealed, sealed.result, verify=False
                        )
                    with timing.phase("verification"):
                        verify_artifact_record(
                            artifact_record,
                            expected_job=claimed,
                            expected_trial=sealed,
                            sections_to_verify=ARTIFACT_IDENTITY_SECTIONS,
                        )
                    timing.update_raw_bytes(
                        result=artifact_record["result_byte_length"]
                    )
                    timing.update_compressed_bytes(
                        artifact=sum(
                            item["byte_length"]
                            for item in artifact_record["sections"].values()
                        ),
                        manifest=artifact_record["manifest_byte_length"],
                    )
                    timing.update_counts(
                        artifact_sections=len(artifact_record["sections"])
                    )
                sealed = sealed.model_copy(
                    update={
                        "diagnostics": timing.finalize(
                            status=sealed.status,
                            worker_elapsed_seconds=time.perf_counter() - trial_started,
                            process_elapsed_seconds=time.perf_counter() - trial_started,
                            end_to_end_elapsed_seconds=time.perf_counter()
                            - trial_started,
                            peak_working_set_bytes=current_process_peak_working_set_bytes(),
                        )
                    }
                )
                with timing.phase("persistence"):
                    with SqliteStudioRunStore(database) as store:
                        updated = store.seal_research_search_trial(
                            job_id,
                            ordinal,
                            sealed,
                            worker_id=worker_id,
                            allow_legacy_embedded=legacy_compatibility,
                            artifact_record=artifact_record,
                            reuse_source=(
                                (reusable["job_id"], reusable["trial_ordinal"])
                                if reusable is not None
                                else None
                            ),
                        )
                if _stop_after_seal_cancellation(database, job_id, updated):
                    return
                final_diagnostics = timing.finalize(
                    status=sealed.status,
                    worker_elapsed_seconds=time.perf_counter() - trial_started,
                    process_elapsed_seconds=time.perf_counter() - trial_started,
                    end_to_end_elapsed_seconds=time.perf_counter() - trial_started,
                    peak_working_set_bytes=current_process_peak_working_set_bytes(),
                )
                _record_trial_diagnostics_or_raise(
                    database, job_id, ordinal, final_diagnostics, worker_id
                )
                if (
                    sealed.status == "COMPLETED"
                    and sealed.trial_cache_key
                    and updated is not None
                ):
                    stored_trial = next(
                        item for item in updated.trials if item.ordinal == ordinal
                    )
                    if stored_trial.result_id and stored_trial.artifact_id:
                        RESEARCH_CACHE.put_trial(
                            TrialOutcomeReference(
                                cache_key=sealed.trial_cache_key,
                                source_job_id=job_id,
                                source_trial_ordinal=ordinal,
                                result_id=stored_trial.result_id,
                                artifact_id=stored_trial.artifact_id,
                                artifact_digest=stored_trial.artifact_digest or "",
                                artifact_byte_length=(
                                    stored_trial.artifact_byte_length or 0
                                ),
                                artifact_sections=tuple(stored_trial.artifact_sections),
                                result_summary=copy.deepcopy(
                                    stored_trial.result_summary
                                ),
                                byte_size=stored_trial.artifact_byte_length or 0,
                            )
                        )

            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is not None:
                    parallel_diagnostics.pop("wall_partition", None)
                    active_workers_high_water = parallel_diagnostics.pop(
                        "active_workers_high_water", 0
                    )
                    cache_diagnostics = {
                        **RESEARCH_CACHE.scope_diagnostics(cache_scope),
                        **parallel_diagnostics.pop("worker_cache_diagnostics", {}),
                    }
                    process_diagnostics = parallel_diagnostics.pop("diagnostics", None)
                    updates: dict[str, Any] = {
                        "cache_diagnostics": cache_diagnostics,
                        "updated_at": datetime.now(timezone.utc),
                    }
                    if process_diagnostics is not None:
                        process_diagnostics.update(
                            {
                                "identity_bearing": False,
                                "configured_workers_high_water": parallel_diagnostics.get(
                                    "configured_workers", 0
                                ),
                                "active_workers_high_water": active_workers_high_water,
                                "process_message_bytes": parallel_diagnostics.get(
                                    "process_message_bytes", 0
                                ),
                                "process_message_measurement": _empty_process_summary()[
                                    "process_message_measurement"
                                ],
                            }
                        )
                        updates["diagnostics"] = {
                            **current.diagnostics,
                            "process": process_diagnostics,
                        }
                    updates.update(parallel_diagnostics)
                    store.save_research_search_job(
                        current.model_copy(update=updates),
                        allow_legacy_embedded=legacy_compatibility,
                    )
                store.finalize_research_search_job(job_id, worker_id=worker_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Research Search worker attempt failed (job=%s)", job_id)
            discard_staged_job_staging(
                database.parent / ".research-search-staging", job_id=job_id
            )
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is None or current.status in TERMINAL_SEARCH_STATUSES:
                    return
                if current.status == "CANCELLING":
                    store.finalize_research_search_job(
                        job_id, worker_id=worker_id, cancelled=True
                    )
                    return
                failure_kind = _search_failure_kind(exc)
                status = (
                    "FAILED"
                    if failure_kind == "permanent"
                    or current.attempt_count >= current.max_attempts
                    else "RESUMABLE"
                )
                try:
                    store.transition_research_search_job(
                        job_id,
                        status=status,
                        worker_id=worker_id,
                        updates={
                            "phase": "FAILED",
                            "checkpoint": "search-failure",
                            "error": f"{type(exc).__name__}: {exc}",
                            "failure_kind": failure_kind,
                            "winner_eligible": False,
                            "worker_id": None,
                            "claimed_at": None,
                        },
                    )
                except ValueError:
                    # A concurrent cancellation or terminal seal won the
                    # transaction; never overwrite its evidence.
                    return


research_search_service = ResearchSearchApplicationService()


def execute_research_search_job(
    job_id: str,
    database: Path | None = None,
    repository_root: Path | None = None,
    *,
    trial_executor: TrialExecutor | None = None,
    workers: int | None = None,
    diagnostic_mode: bool = False,
) -> None:
    """Compatibility entry point used by startup hooks and focused tests."""
    database = (
        database
        or Path(__file__).resolve().parent.parent / ".studio" / "studio.sqlite3"
    )
    research_search_service.execute(
        job_id,
        database,
        repository_root,
        trial_executor=trial_executor,
        workers=workers,
        diagnostic_mode=diagnostic_mode,
    )
