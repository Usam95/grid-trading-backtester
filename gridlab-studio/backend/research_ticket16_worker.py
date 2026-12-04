"""Durable worker for one exact Ticket 16 Search-candidate evidence job.

The worker owns no caller-supplied evidence. It reopens the project's current
Search job, data selection, configuration, selected trial result, and fold
selection contract before asking the Ticket 16 producer to snapshot and run.
"""

from __future__ import annotations

import time
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from backend.gridlab_runs import (
    build_gridlab_run_configuration_preview,
    build_gridlab_studio_configuration,
)
from backend.research_candidate_binding import (
    _fold_selection_contract,
    assert_engine_parity,
    effective_spec_to_backtest_request,
)
from backend.research_results import build_search_trial_result, _trial_result_id
from backend.research_search_service import _trial_request
from backend.research_ticket16_binding import resolve_ticket16_artifact
from backend.research_ticket16_producer import (
    Ticket16CandidateIdentity,
    produce_ticket16_candidate_artifact,
)
from backend.schemas import Ticket16CandidateEvidenceJob
from backend.studio_runs import SqliteStudioRunStore


TICKET16_CANDIDATE_FAMILY = "ticket16_candidate"
LEASE_SECONDS = 60
JOB_LEASE_HEARTBEAT_SECONDS = 15


class Ticket16CandidateWorkerError(RuntimeError):
    """The job could not be safely resolved or persisted."""


class _Ticket16Cancelled(Exception):
    """Internal signal used to stop producer progress on durable cancellation."""


@dataclass(frozen=True)
class _ResolvedInputs:
    identity: Ticket16CandidateIdentity
    selection: Any
    base_configuration: dict[str, Any]
    search_space: dict[str, list[Any]]
    candidate_configurations: list[dict[str, Any]]
    reusable_artifact: dict[str, Any] | None = None


def _resolve_inputs(
    job: Ticket16CandidateEvidenceJob,
    store: SqliteStudioRunStore,
) -> _ResolvedInputs:
    """Rebuild all candidate inputs from current backend-owned records."""
    request = job.request
    project = store.get_project(request.project_id)
    if project is None:
        raise Ticket16CandidateWorkerError("research project is unavailable")
    if project.id != request.project_id:
        raise Ticket16CandidateWorkerError("project identity does not match the job")
    if project.references.search != request.search_job_id:
        raise Ticket16CandidateWorkerError(
            "project no longer references this Search job"
        )
    if project.references.data != request.selection_id:
        raise Ticket16CandidateWorkerError(
            "project no longer references this data selection"
        )

    selection = store.get_data_selection(request.selection_id)
    if selection is None or selection.project_id != project.id:
        raise Ticket16CandidateWorkerError("project data selection is unavailable")
    if (
        selection.role != "strict_replay"
        or selection.strict_replay_readiness != "ready"
    ):
        raise Ticket16CandidateWorkerError(
            "project data selection is not strict-replay ready"
        )

    search_job = store.get_research_search_job(request.search_job_id)
    if search_job is None or search_job.project_id != project.id:
        raise Ticket16CandidateWorkerError("exact project Search job is unavailable")
    if search_job.status != "COMPLETED":
        raise Ticket16CandidateWorkerError("Search job is not complete")
    trial = store.get_research_search_trial(
        request.search_job_id, request.candidate_ordinal
    )
    if trial is None or trial.status != "COMPLETED":
        raise Ticket16CandidateWorkerError(
            "exact completed Search trial is unavailable"
        )
    if trial.ordinal != request.candidate_ordinal:
        raise Ticket16CandidateWorkerError(
            "Search trial ordinal does not match the job"
        )
    result_id = trial.result_id or _trial_result_id(search_job, trial)
    if result_id != request.result_id:
        raise Ticket16CandidateWorkerError(
            "Search result identity does not match the job"
        )

    configuration_id = project.references.configuration
    if not configuration_id:
        raise Ticket16CandidateWorkerError("project configuration is unavailable")
    configuration = store.get_configuration(configuration_id)
    if configuration is None or configuration.project_id != project.id:
        raise Ticket16CandidateWorkerError("project configuration is unavailable")
    trial_request = _trial_request(project, selection, configuration, trial)
    preview = build_gridlab_run_configuration_preview(
        trial_request,
        build_gridlab_studio_configuration(),
        symbol=selection.symbol,
        base_asset=getattr(selection, "base_asset", None),
        quote_asset=selection.quote_asset,
    )
    if preview.effective_identity != request.engine_configuration_identity:
        raise Ticket16CandidateWorkerError(
            "rebuilt effective engine configuration does not match the Search trial"
        )
    effective = preview.effective
    base = effective_spec_to_backtest_request(effective)
    assert_engine_parity(effective, base)

    # Open and verify the exact immutable Search result before computing any
    # derived evidence. This rejects missing or stale result artifacts.
    build_search_trial_result(
        project.id,
        search_job.id,
        trial.ordinal,
        store,
        expected_result_id=request.result_id,
    )

    # The same frozen, result-independent candidate pool contract used by
    # candidate-bound Ticket 17 is the only permitted fold selector input.
    fold_selection = _fold_selection_contract(
        search_job=search_job.model_copy(update={"trials": [trial]}),
        project_id=project.id,
        candidate_ordinal=trial.ordinal,
        candidate_configuration_identity=trial.configuration_identity,
        selection=selection,
        selected_trial=trial,
    )
    if (
        fold_selection.get("schema") != "ticket113-fold-selection-contract/v1"
        or fold_selection.get("search_family_identity")
        != request.search_family_identity
        or fold_selection.get("candidate_configuration_identity")
        != request.candidate_configuration_identity
    ):
        raise Ticket16CandidateWorkerError(
            "immutable fold-selection inputs do not match the requested Search candidate"
        )

    identity = Ticket16CandidateIdentity(
        project_id=project.id,
        selection_id=selection.selection_id,
        search_job_id=search_job.id,
        trial_ordinal=trial.ordinal,
        search_family_identity=fold_selection["search_family_identity"],
        candidate_configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity or "",
        source_dataset_identity=selection.dataset_identity,
        source_range_identity=selection.range_identity,
    )
    for key in (
        "project_id",
        "search_job_id",
        "candidate_ordinal",
        "result_id",
        "selection_id",
        "search_family_identity",
        "candidate_configuration_identity",
        "engine_configuration_identity",
        "source_dataset_identity",
        "source_range_identity",
    ):
        if getattr(job.identity, key) != getattr(request, key):
            raise Ticket16CandidateWorkerError(
                f"durable job identity does not match its request: {key}"
            )
    if (
        identity.search_family_identity != request.search_family_identity
        or identity.candidate_configuration_identity
        != request.candidate_configuration_identity
        or identity.engine_configuration_identity
        != request.engine_configuration_identity
        or identity.source_dataset_identity != request.source_dataset_identity
        or identity.source_range_identity != request.source_range_identity
    ):
        raise Ticket16CandidateWorkerError("backend candidate binding changed")

    resolution = resolve_ticket16_artifact(
        project=project,
        search_job=search_job,
        trial_ordinal=trial.ordinal,
        development_selection=selection,
        effective_configuration=effective,
        candidate_configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity or "",
        artifact_lookup=store.get_ticket16_development_artifact,
    )
    if resolution.retrieved:
        existing = dict(resolution.artifact or {})
        return _ResolvedInputs(
            identity,
            selection,
            base.model_dump(exclude_none=True),
            fold_selection["parameter_space"],
            fold_selection["candidate_configurations"],
            existing,
        )
    if resolution.blocker != "standalone Ticket 16 development artifact is unavailable":
        raise Ticket16CandidateWorkerError(
            resolution.blocker or "Ticket 16 binding failed"
        )
    return _ResolvedInputs(
        identity=identity,
        selection=selection,
        base_configuration=base.model_dump(exclude_none=True),
        search_space=fold_selection["parameter_space"],
        candidate_configurations=fold_selection["candidate_configurations"],
    )


def _job_update(
    store: SqliteStudioRunStore,
    job_id: str,
    lease_token: str,
    *,
    phase: str,
    progress: int,
    checkpoint: str,
    started: float,
    error: str | None = None,
    status: str = "RUNNING",
    artifact_id: str | None = None,
    update_lock: threading.RLock | None = None,
) -> Ticket16CandidateEvidenceJob:
    lock = update_lock or threading.RLock()
    with lock:
        current = store.get_ticket16_candidate_evidence_job(job_id)
        if current is None:
            raise Ticket16CandidateWorkerError("durable Ticket 16 job disappeared")
        if current.cancellation_requested and status != "CANCELLED":
            raise _Ticket16Cancelled
        now = datetime.now(timezone.utc)
        terminal = status in {"COMPLETED", "FAILED", "CANCELLED"}
        updated = current.model_copy(
            update={
                "status": status,
                "updated_at": now,
                "completed_at": now if terminal else current.completed_at,
                "elapsed_seconds": max(
                    current.elapsed_seconds, int(time.monotonic() - started)
                ),
                "progress": progress,
                "phase": phase,
                "checkpoint": checkpoint,
                "error": error,
                "artifact_id": artifact_id,
            }
        )
        if not store.save_ticket16_candidate_evidence_job(
            updated, lease_token=lease_token, lease_seconds=LEASE_SECONDS
        ):
            raise Ticket16CandidateWorkerError("Ticket 16 worker lease was lost")
        return updated


def _lease_heartbeat(
    database: Path,
    job_id: str,
    lease_token: str,
    started: float,
    update_lock: threading.RLock,
    stop: threading.Event,
    cancelled: threading.Event,
    lease_lost: threading.Event,
) -> None:
    """Renew the durable job lease even when a producer stage is quiet."""
    while not stop.wait(JOB_LEASE_HEARTBEAT_SECONDS):
        with update_lock, SqliteStudioRunStore(database) as store:
            current = store.get_ticket16_candidate_evidence_job(job_id)
            if current is None:
                lease_lost.set()
                return
            if current.cancellation_requested:
                cancelled.set()
                return
            heartbeat = current.model_copy(
                update={
                    "updated_at": datetime.now(timezone.utc),
                    "elapsed_seconds": max(
                        current.elapsed_seconds, int(time.monotonic() - started)
                    ),
                }
            )
            if not store.save_ticket16_candidate_evidence_job(
                heartbeat,
                lease_token=lease_token,
                lease_seconds=LEASE_SECONDS,
            ):
                lease_lost.set()
                return


def execute_ticket16_candidate_evidence_job(
    job_id: str,
    database: Path,
    archive_repository: Any,
    *,
    evidence_runner: Callable[..., dict[str, Any]] | None = None,
    worker_id: str | None = None,
) -> None:
    """Claim and execute one durable Ticket 16 candidate job.

    The application must dispatch this through the shared ``ticket16_candidate``
    heavy-capacity family. The capacity admission is checked here as a second
    guard; this function does not create an alternate job queue.
    """
    lease_token = worker_id or str(uuid4())
    started = time.monotonic()
    with SqliteStudioRunStore(database) as store:
        queued = store.get_ticket16_candidate_evidence_job(job_id)
        if queued is None:
            return
        capacity = store.get_heavy_job_capacity(job_id)
        if capacity is None or capacity.family != TICKET16_CANDIDATE_FAMILY:
            raise Ticket16CandidateWorkerError(
                "Ticket 16 heavy-capacity admission is missing"
            )
        if capacity.state != "RUNNING":
            return
        claimed = store.claim_ticket16_candidate_evidence_job(
            job_id, lease_token=lease_token, lease_seconds=LEASE_SECONDS
        )
        if claimed is None:
            return
        update_lock = threading.RLock()
        stop_heartbeat = threading.Event()
        cancelled_signal = threading.Event()
        lease_lost = threading.Event()
        heartbeat = threading.Thread(
            target=_lease_heartbeat,
            args=(
                Path(database),
                job_id,
                lease_token,
                started,
                update_lock,
                stop_heartbeat,
                cancelled_signal,
                lease_lost,
            ),
            daemon=True,
        )
        heartbeat.start()
        try:
            _job_update(
                store,
                job_id,
                lease_token,
                phase="resolving-inputs",
                progress=1,
                checkpoint=claimed.checkpoint or "worker-claimed",
                started=started,
                update_lock=update_lock,
            )
            resolved = _resolve_inputs(claimed, store)
            if resolved.reusable_artifact is not None:
                saved = resolved.reusable_artifact
            else:
                _job_update(
                    store,
                    job_id,
                    lease_token,
                    phase="development-snapshot",
                    progress=3,
                    checkpoint="exact-inputs-resolved",
                    started=started,
                    update_lock=update_lock,
                )

                def progress(phase: Any, amount: Any) -> None:
                    current = store.get_ticket16_candidate_evidence_job(job_id)
                    if (
                        current is None
                        or current.cancellation_requested
                        or cancelled_signal.is_set()
                    ):
                        raise _Ticket16Cancelled
                    if lease_lost.is_set():
                        raise Ticket16CandidateWorkerError(
                            "Ticket 16 worker lease heartbeat failed"
                        )
                    if isinstance(phase, str):
                        phase_name = phase
                        fraction = float(amount)
                    elif isinstance(phase, (int, float)) and isinstance(
                        amount, (int, float)
                    ):
                        phase_name = "fold-local-selection"
                        fraction = float(phase) / max(float(amount), 1.0)
                    else:
                        phase_name = "walk-forward"
                        fraction = 0.0
                    bounded = max(
                        current.progress,
                        3 + round(max(0.0, min(1.0, fraction)) * 94),
                    )
                    bounded = max(3, min(98, bounded))
                    _job_update(
                        store,
                        job_id,
                        lease_token,
                        phase=phase_name,
                        progress=bounded,
                        checkpoint=f"{phase_name}:{bounded}",
                        started=started,
                        update_lock=update_lock,
                    )

                producer_kwargs: dict[str, Any] = {
                    "identity": resolved.identity,
                    "base_configuration": resolved.base_configuration,
                    "search_space": resolved.search_space,
                    "candidate_configurations": resolved.candidate_configurations,
                    "selection": resolved.selection,
                    "archive_repository": archive_repository,
                    "progress": progress,
                }
                if evidence_runner is not None:
                    producer_kwargs["evidence_runner"] = evidence_runner
                artifact = produce_ticket16_candidate_artifact(**producer_kwargs)
                current = store.get_ticket16_candidate_evidence_job(job_id)
                if (
                    current is None
                    or current.cancellation_requested
                    or cancelled_signal.is_set()
                ):
                    raise _Ticket16Cancelled
                if lease_lost.is_set():
                    raise Ticket16CandidateWorkerError(
                        "Ticket 16 worker lease heartbeat failed"
                    )
                saved = store.save_ticket16_development_artifact(artifact)

            artifact_id = saved.get("content_digest")
            if not isinstance(artifact_id, str) or not artifact_id:
                raise Ticket16CandidateWorkerError(
                    "Ticket 16 artifact store did not return an immutable artifact identifier"
                )
            _job_update(
                store,
                job_id,
                lease_token,
                phase="completed",
                progress=100,
                checkpoint="artifact-published",
                started=started,
                status="COMPLETED",
                artifact_id=artifact_id,
                update_lock=update_lock,
            )
        except _Ticket16Cancelled:
            current = store.get_ticket16_candidate_evidence_job(job_id)
            if current is not None:
                cancelled = current.model_copy(update={"cancellation_requested": True})
                store.save_ticket16_candidate_evidence_job(
                    cancelled.model_copy(
                        update={
                            "status": "CANCELLED",
                            "updated_at": datetime.now(timezone.utc),
                            "completed_at": datetime.now(timezone.utc),
                            "phase": "cancelled",
                            "checkpoint": "cancelled-by-operator",
                            "error": None,
                            "artifact_id": None,
                            "elapsed_seconds": max(
                                current.elapsed_seconds,
                                int(time.monotonic() - started),
                            ),
                        }
                    ),
                    lease_token=lease_token,
                    lease_seconds=LEASE_SECONDS,
                )
        except Exception as exc:
            current = store.get_ticket16_candidate_evidence_job(job_id)
            if current is None:
                return
            if current.cancellation_requested:
                cancelled = current.model_copy(
                    update={
                        "status": "CANCELLED",
                        "updated_at": datetime.now(timezone.utc),
                        "completed_at": datetime.now(timezone.utc),
                        "phase": "cancelled",
                        "checkpoint": "cancelled-during-worker-error",
                        "error": None,
                        "artifact_id": None,
                    }
                )
                store.save_ticket16_candidate_evidence_job(
                    cancelled, lease_token=lease_token, lease_seconds=LEASE_SECONDS
                )
                return
            try:
                _job_update(
                    store,
                    job_id,
                    lease_token,
                    phase="failed",
                    progress=current.progress,
                    checkpoint="worker-failure",
                    started=started,
                    status="FAILED",
                    error=f"{type(exc).__name__}: {exc}",
                    artifact_id=None,
                    update_lock=update_lock,
                )
            except Ticket16CandidateWorkerError:
                # Another owner or a terminal transition won; preserve it.
                return
        finally:
            stop_heartbeat.set()
            heartbeat.join(timeout=1.0)
