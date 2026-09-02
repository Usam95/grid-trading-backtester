"""Durable Research Studio search orchestration (Ticket 64).

HTTP handlers should only perform transport concerns.  This module owns the
bounded plan admission, one durable job/trial lease, transition policy, and
cooperative cancellation boundary used by both selected-configuration and
parameter-search execution modes.
"""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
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
    build_search_identity,
    build_search_plan,
    materialize_job,
)
from backend.research_cache import RESEARCH_CACHE, TrialOutcomeReference
from backend.schemas import (
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationRecord,
    ResearchDataSelection,
    ResearchProject,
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


class ResearchSearchServiceError(ValueError):
    """A bounded plan/admission failure suitable for an HTTP 400 response."""


class ResearchSearchIdentityMismatch(ResearchSearchServiceError):
    """The canonical engine did not execute the identity that was planned."""


class ResearchSearchProgressError(ResearchSearchServiceError):
    """The worker could not persist progress while it owned a replay."""


TrialExecutor = Callable[
    [GridLabRunRequest, Any, Any, Path, Any],
    Any,
]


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
        "planned_trials": job.preview.generated_trial_count or len(statuses),
        "attempted_trials": sum(
            status in {"RUNNING", "COMPLETED", "FAILED"} for status in statuses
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
        artifacts=store.list_benchmark_artifacts(),
        jobs=store.list_benchmark_jobs(),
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
            if (
                body.reviewed_plan_identity
                and body.reviewed_plan_identity != preview.family_identity
            ):
                raise ResearchSearchServiceError(
                    "reviewed plan identity does not match the current immutable execution plan"
                )
            identity = build_search_identity(preview, body)
            existing = store.latest_research_search_job_status_by_cache_key(
                identity.cache_key, project_id
            )
            if existing is not None and existing.status in ACTIVE_SEARCH_STATUSES:
                return materialize_job(existing)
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
                store.save_research_search_job(cached)
                return cached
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
                invalid_trials=sum(trial.status == "INVALID" for trial in trials),
                duplicate_trials=sum(trial.status == "DUPLICATE" for trial in trials),
                rejected_trials=sum(trial.status == "REJECTED" for trial in trials),
            )
            updated = project.model_copy(
                update={
                    "revision": project.revision + 1,
                    "updated_at": now,
                    "resume_step": "results",
                    "references": project.references.model_copy(
                        update={"search": identity.family}
                    ),
                }
            )
            store.bind_research_search_job_atomic(
                job, updated, expected_revision=body.expected_revision
            )
            return job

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

    def execute(
        self,
        job_id: str,
        database: Path,
        repository_root: Path | None = None,
        *,
        trial_executor: TrialExecutor | None = None,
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
                trial for trial in verified_trials if trial.status == "PENDING"
            ]
            if not replayable_trials:
                with SqliteStudioRunStore(database) as store:
                    store.finalize_research_search_job(job_id, worker_id=worker_id)
                return

            if repository_root is None:
                repository = studio_production_panel_repository()
                repository_root = getattr(repository, "root", DEFAULT_ARCHIVE)
                panel = repository.get()
            else:
                repository_root = Path(repository_root)
                panel = read_synchronized_production_archive(repository_root)
            browser = DatasetAnalysisService(repository_root).datasets()
            defaults = build_gridlab_studio_configuration()
            use_canonical_executor = trial_executor is None

            for ordinal, planned in enumerate(verified_trials):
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
                                    "result": None,
                                    "result_id": reusable["result_id"],
                                    "artifact_id": reusable["artifact_id"],
                                    "artifact_digest": reusable["artifact_digest"],
                                    "artifact_byte_length": reusable["artifact_byte_length"],
                                    "artifact_sections": list(reusable["artifact_sections"]),
                                    "result_summary": copy.deepcopy(
                                        reusable["result_summary"]
                                    ),
                                    "reused_from_job_id": reusable["job_id"],
                                    "reused_from_trial_ordinal": reusable["trial_ordinal"],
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
                            if updated is None or updated.status == "CANCELLED":
                                return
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
                    def report_progress(completed: int, total: int) -> None:
                        """Persist replay progress without changing sealed evidence."""
                        try:
                            planned_work = len(replayable_trials) * max(total, 0)
                            completed_work = min(
                                planned_work,
                                completed_before * max(total, 0)
                                + max(completed, 0),
                            )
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

                    RESEARCH_CACHE.record("engine_executions")
                    if use_canonical_executor:
                        evidence = compute_gridlab_run_evidence(
                            request,
                            browser,
                            panel,
                            repository_root,
                            defaults,
                            progress_callback=report_progress,
                        )
                    else:
                        assert trial_executor is not None
                        evidence = trial_executor(
                            request, browser, panel, repository_root, defaults
                        )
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
                            ).effective_identity
                        )
                    if actual_engine_identity != expected_engine_identity:
                        mismatch = (
                            "executed configuration identity mismatch: "
                            f"expected {expected_engine_identity}; "
                            f"got {actual_engine_identity}"
                        )
                        sealed = planned.model_copy(
                            update={
                                "status": "FAILED",
                                "engine_configuration_identity": actual_engine_identity,
                                "result": evidence.model_dump(mode="json"),
                                "error": mismatch,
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
                        if updated is None or updated.status == "CANCELLED":
                            return
                        raise ResearchSearchIdentityMismatch(mismatch)
                    sealed = planned.model_copy(
                        update={
                            "status": "COMPLETED",
                            "execution_state": "executed",
                            "engine_configuration_identity": actual_engine_identity,
                            "result": evidence.model_dump(mode="json"),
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
                with SqliteStudioRunStore(database) as store:
                    updated = store.seal_research_search_trial(
                        job_id,
                        ordinal,
                        sealed,
                        worker_id=worker_id,
                        allow_legacy_embedded=legacy_compatibility,
                    )
                if updated is None or updated.status == "CANCELLED":
                    return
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
                                result_summary=copy.deepcopy(stored_trial.result_summary),
                                byte_size=stored_trial.artifact_byte_length or 0,
                            )
                        )

            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is not None:
                    store.save_research_search_job(
                        current.model_copy(
                            update={
                                "cache_diagnostics": RESEARCH_CACHE.scope_diagnostics(
                                    cache_scope
                                ),
                                "updated_at": datetime.now(timezone.utc),
                            }
                        ),
                        allow_legacy_embedded=legacy_compatibility,
                    )
                store.finalize_research_search_job(job_id, worker_id=worker_id)
        except Exception as exc:  # noqa: BLE001
            with SqliteStudioRunStore(database) as store:
                current = store.get_research_search_job_status(job_id)
                if current is None or current.status in TERMINAL_SEARCH_STATUSES:
                    return
                if current.status == "CANCELLING":
                    store.finalize_research_search_job(
                        job_id, worker_id=worker_id, cancelled=True
                    )
                    return
                terminal_failure = any(
                    marker in str(exc).lower()
                    for marker in ("identity", "reviewed plan", "benchmark admission")
                )
                status = "FAILED" if terminal_failure else "RESUMABLE"
                try:
                    store.transition_research_search_job(
                        job_id,
                        status=status,
                        worker_id=worker_id,
                        updates={
                            "phase": "FAILED",
                            "checkpoint": "search-failure",
                            "error": f"{type(exc).__name__}: {exc}",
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
    )
