from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import research_search_service as service_module
from backend.research_search_parallel import (
    ParallelRunReport,
    PoolSnapshot,
    SearchWorkerTask,
    WorkerResult,
)
from backend.studio_runs import SqliteStudioRunStore
from test_ticket64_research_job_lifecycle import _inputs, _job
from test_ticket57_results_workspace import _completed_trial, _project, _search_job


def _queued_search_job(project_id: str, job_id: str):
    trials = [
        _completed_trial(ordinal).model_copy(
            update={
                "status": "PENDING",
                "result": None,
                "execution_state": "not_attempted",
            }
        )
        for ordinal in range(3)
    ]
    job = _search_job(
        project_id,
        job_id=job_id,
        status="QUEUED",
        trials=trials,
        winner_eligible=False,
    )
    return job.model_copy(
        update={
            "request": job.request.model_copy(update={"trial_budget": 3}),
            "preview": job.preview.model_copy(
                update={
                    "raw_combination_count": 3,
                    "evaluated_trial_budget": 3,
                    "generated_trial_count": 3,
                }
            ),
            "trials": trials,
            "planned_trials": 3,
            "result_storage": "artifacts",
            "progress": 0,
        }
    )


@pytest.mark.parametrize("sealed_status", ["COMPLETED", "FAILED"])
def test_sealing_inflight_trial_during_cancellation_closes_every_other_trial(
    tmp_path: Path, sealed_status: str
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project(f"ticket97-seal-{sealed_status.lower()}")
    queued = _queued_search_job(
        project.id, f"ticket97-seal-{sealed_status.lower()}"
    )
    presealed_trial = _completed_trial(1)
    job = queued.model_copy(
        update={
            "trials": [queued.trials[0], presealed_trial, queued.trials[2]],
            "attempted_trials": 1,
            "completed_trials": 1,
        }
    )
    worker_id = "ticket97-worker"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        initial = store.get_research_search_job_status(job.id)
        assert initial is not None
        presealed_artifact = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            1,
            "overview",
            expected_result_id=initial.trials[1].result_id,
        )
        assert store.claim_research_search_job(job.id, worker_id=worker_id) is not None
        assert store.claim_research_search_trial(
            job.id, 0, worker_id=worker_id
        ) is not None
        assert store.claim_research_search_trial(
            job.id, 2, worker_id=worker_id
        ) is not None
        cancelling = store.cancel_research_search_job(
            job.id, include_details=False
        )
        assert cancelling is not None and cancelling.status == "CANCELLING"
        current = store.get_research_search_job_status(job.id)
        assert current is not None
        trial = current.trials[0].model_copy(
            update={
                "status": sealed_status,
                "execution_state": "executed" if sealed_status == "COMPLETED" else "failed",
                "result": _completed_trial(0).result,
                "error": "injected trial failure" if sealed_status == "FAILED" else None,
            }
        )

        cancelled = store.seal_research_search_trial(
            job.id, 0, trial, worker_id=worker_id
        )

        assert cancelled is not None and cancelled.status == "CANCELLED"
        assert [item.status for item in cancelled.trials] == [
            sealed_status,
            "COMPLETED",
            "CANCELLED",
        ]
        assert not any(
            item.status in {"PENDING", "RUNNING"} for item in cancelled.trials
        )
        assert cancelled.trials[0].artifact_id is not None
        assert cancelled.trials[0].result_id is not None
        assert [
            (
                trial.ordinal,
                trial.configuration_identity,
                trial.planned_execution_identity,
            )
            for trial in cancelled.trials
        ] == [
            (
                trial.ordinal,
                trial.configuration_identity,
                trial.planned_execution_identity,
            )
            for trial in current.trials
        ]
        assert cancelled.trials[1].artifact_id == presealed_artifact["artifact_id"]
        assert cancelled.trials[1] == initial.trials[1]
        preserved_artifact = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            1,
            "overview",
            expected_result_id=cancelled.trials[1].result_id,
        )
        assert preserved_artifact == presealed_artifact

    with SqliteStudioRunStore(database) as restarted:
        restored = restarted.get_research_search_job_status(job.id)
        assert restored is not None and restored.status == "CANCELLED"
        assert [item.status for item in restored.trials] == [
            sealed_status,
            "COMPLETED",
            "CANCELLED",
        ]


def test_same_status_full_save_cannot_mutate_terminal_cancelled_job(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket97-terminal-save")
    job = _queued_search_job(project.id, "ticket97-terminal-save")

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        cancelled = store.cancel_research_search_job(
            job.id, include_details=False
        )
        assert cancelled is not None and cancelled.status == "CANCELLED"

        stale = job.model_copy(
            update={
                "status": "CANCELLED",
                "phase": "STALE_FINALIST_REPLAY",
                "checkpoint": "stale-stage-advance",
                "stage": "FINALIST_REPLAY",
                "stage_index": 4,
                "stage_progress": 100,
                "stage_budget": 8,
                "stage_consumed": 8,
                "stage_remaining": 0,
                "worker_id": "stale-coordinator",
                "claimed_at": cancelled.updated_at,
                "completed_trials": 1,
                "winner_eligible": True,
                "updated_at": cancelled.updated_at + timedelta(seconds=1),
            }
        )
        store.save_research_search_job(stale)
        after = store.get_research_search_job_status(job.id)

    assert after == cancelled
    assert after is not None
    assert after.phase == cancelled.phase
    assert after.checkpoint == cancelled.checkpoint
    assert after.stage == cancelled.stage
    assert after.stage_index == cancelled.stage_index
    assert after.worker_id is None
    assert all(trial.status == "CANCELLED" for trial in after.trials)


@pytest.mark.parametrize(
    ("stage", "stage_index", "next_stage", "next_stage_index", "evidence_level"),
    [
        ("BROAD_EXPLORATION", 1, "LOCAL_REFINEMENT", 3, "refinement"),
        ("LOCAL_REFINEMENT", 3, "FINALIST_REPLAY", 4, "finalist"),
        ("FINALIST_REPLAY", 4, "FINALIST_REPLAY", 4, "finalist"),
    ],
)
def test_cancelling_stage_rejects_stale_stage_trial_append(
    tmp_path: Path,
    stage: str,
    stage_index: int,
    next_stage: str,
    next_stage_index: int,
    evidence_level: str,
) -> None:
    database = tmp_path / f"{stage.lower()}.sqlite3"
    project = _project(f"ticket97-stage-{stage.lower()}")
    job = _queued_search_job(project.id, f"ticket97-stage-{stage.lower()}")
    worker_id = "ticket97-stage-worker"
    active = job.model_copy(
        update={
            "status": "RUNNING",
            "phase": stage,
            "stage": stage,
            "stage_index": stage_index,
            "stage_budget": 3,
            "stage_remaining": 3,
            "worker_id": worker_id,
            "claimed_at": job.created_at,
            "trials": [
                trial.model_copy(update={"stage": stage}) for trial in job.trials
            ],
        }
    )
    appended_trial = _completed_trial(3).model_copy(
        update={
            "status": "PENDING",
            "result": None,
            "execution_state": "not_attempted",
            "stage": next_stage,
            "evidence_level": evidence_level,
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(active)
        cancelling = store.cancel_research_search_job(
            active.id, include_details=False
        )
        assert cancelling is not None and cancelling.status == "CANCELLING"
        stale_advance = active.model_copy(
            update={
                "status": "CANCELLING",
                "phase": next_stage,
                "stage": next_stage,
                "stage_index": next_stage_index,
                "stage_remaining": 1,
                "planned_trials": 4,
                "trials": [*active.trials, appended_trial],
                "updated_at": cancelling.updated_at + timedelta(seconds=1),
            }
        )
        store.save_research_search_job(stale_advance)
        after_stale_advance = store.get_research_search_job_status(active.id)
        assert after_stale_advance is not None
        assert after_stale_advance.status == "CANCELLING"
        assert after_stale_advance.stage == stage
        assert len(after_stale_advance.trials) == 3

        cancelled = store.finalize_cancelling_research_search_job(active.id)
        assert cancelled is not None and cancelled.status == "CANCELLED"
        assert len(cancelled.trials) == 3
        assert not any(
            trial.status in {"PENDING", "RUNNING"} for trial in cancelled.trials
        )


def test_restart_finalizes_cancellation_after_coordinator_lease_loss(
    tmp_path: Path,
) -> None:
    database = tmp_path / "lease-loss.sqlite3"
    project = _project("ticket97-lease-loss")
    job = _queued_search_job(project.id, "ticket97-lease-loss")
    worker_id = "ticket97-lost-worker"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        assert store.claim_research_search_job(job.id, worker_id=worker_id) is not None
        assert store.claim_research_search_trial(
            job.id, 0, worker_id=worker_id
        ) is not None
        cancelling = store.cancel_research_search_job(
            job.id, include_details=False
        )
        assert cancelling is not None and cancelling.status == "CANCELLING"
        assert cancelling.worker_id == worker_id

    # A new store instance represents startup recovery after the coordinator
    # process disappeared while retaining its old durable lease identity.
    with SqliteStudioRunStore(database) as restarted:
        cancelled = restarted.finalize_cancelling_research_search_job(job.id)
        assert cancelled is not None and cancelled.status == "CANCELLED"
        assert cancelled.worker_id is None
        assert not any(
            trial.status in {"PENDING", "RUNNING"} for trial in cancelled.trials
        )


def test_progress_heartbeat_during_cancellation_cannot_block_finalization(
    tmp_path: Path,
) -> None:
    database = tmp_path / "heartbeat-race.sqlite3"
    project = _project("ticket97-heartbeat-race")
    job = _queued_search_job(project.id, "ticket97-heartbeat-race")
    worker_id = "ticket97-heartbeat-worker"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        assert store.claim_research_search_job(job.id, worker_id=worker_id)
        assert store.claim_research_search_trial(
            job.id, 0, worker_id=worker_id
        )
        cancelling = store.cancel_research_search_job(
            job.id, include_details=False
        )
        assert cancelling is not None and cancelling.status == "CANCELLING"

        heartbeat = store.heartbeat_research_search_job(
            job.id,
            worker_id=worker_id,
            work_completed=100,
            work_total=100,
            phase="STALE_PROGRESS",
            checkpoint="late-heartbeat",
            now=cancelling.updated_at + timedelta(seconds=1),
        )
        assert heartbeat is not None and heartbeat.status == "CANCELLING"
        after_heartbeat = store.get_research_search_job_status(job.id)
        assert after_heartbeat is not None
        assert after_heartbeat.status == "CANCELLING"
        assert after_heartbeat.phase == "STALE_PROGRESS"
        assert after_heartbeat.checkpoint == "late-heartbeat"

        cancelled = store.finalize_cancelling_research_search_job(job.id)
        assert cancelled is not None and cancelled.status == "CANCELLED"
        assert cancelled.phase == "CANCELLED"
        assert cancelled.checkpoint == "cancelled"
        assert cancelled.worker_id is None
        assert [trial.status for trial in cancelled.trials] == [
            "CANCELLED",
            "CANCELLED",
            "CANCELLED",
        ]
        assert (
            store.heartbeat_research_search_job(
                job.id,
                worker_id=worker_id,
                work_completed=100,
                work_total=100,
                phase="STALE_AFTER_TERMINAL",
                checkpoint="late-heartbeat-after-terminal",
            )
            is None
        )


def test_startup_repairs_legacy_cancelled_job_with_unfinished_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "startup-recovery.sqlite3"
    project = _project("ticket97-startup-recovery")
    job = _queued_search_job(project.id, "ticket97-startup-recovery")
    legacy_cancelled = job.model_copy(
        update={
            "status": "CANCELLED",
            "phase": "CANCELLED",
            "trials": [
                job.trials[0].model_copy(
                    update={"status": "RUNNING", "execution_state": "executed"}
                ),
                job.trials[1],
                job.trials[2],
            ],
        }
    )
    app_module = importlib.import_module("backend.app")
    monkeypatch.setattr(app_module, "_research_store_path", lambda: database)

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy_cancelled)

    app_module.resume_local_research_jobs()

    with SqliteStudioRunStore(database) as restarted:
        restored = restarted.get_research_search_job_status(job.id)
        assert restored is not None and restored.status == "CANCELLED"
        assert len(restored.trials) == 3
        assert not any(
            trial.status in {"PENDING", "RUNNING"} for trial in restored.trials
        )


def test_service_cancellation_outcome_matches_serial_and_process_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes: dict[str, tuple[object, ...]] = {}
    diagnostic_write_attempts: list[tuple[str, int]] = []
    original_record_diagnostics = (
        SqliteStudioRunStore.record_research_search_trial_diagnostics
    )

    def record_diagnostics_spy(
        store: SqliteStudioRunStore,
        job_id: str,
        ordinal: int,
        diagnostics: dict[str, object],
        **kwargs: object,
    ):
        diagnostic_write_attempts.append((job_id, ordinal))
        return original_record_diagnostics(
            store, job_id, ordinal, diagnostics, **kwargs
        )

    monkeypatch.setattr(
        SqliteStudioRunStore,
        "record_research_search_trial_diagnostics",
        record_diagnostics_spy,
    )

    for execution_mode in ("serial", "process-parallel"):
        mode_dir = tmp_path / execution_mode
        mode_dir.mkdir()
        database, job = _job(
            mode_dir, statuses=["PENDING", "PENDING"]
        )
        # This fixture targets cancellation lifecycle behavior. Give its
        # two-trial plan a valid preview so the current capacity gate does not
        # short-circuit the serial or process coordinator path under test.
        preview = job.preview.model_copy(
            update={
                "valid": True,
                "errors": [],
                "deterministic_policy": "lexicographic_bounded_enumeration/v1",
            }
        )
        job = job.model_copy(update={"preview": preview})
        with SqliteStudioRunStore(database) as store:
            store.save_research_search_job(job)
        assert job.preview.family_identity == job.identity.family
        project, selection, configuration, benchmark = _inputs()

        with monkeypatch.context() as patcher:
            patcher.setattr(
                service_module,
                "_dependencies",
                lambda _project_id, _store: (
                    project,
                    selection,
                    configuration,
                    benchmark,
                ),
            )
            # Keep this lifecycle test bound to the immutable plan persisted
            # by the fixture, independent of fresh plan reconstruction.
            patcher.setattr(
                service_module,
                "build_search_plan",
                lambda *_args: (job.preview, job.trials),
            )

            class FakeRepository:
                root = mode_dir

                @staticmethod
                def get() -> dict[str, object]:
                    return {}

            patcher.setattr(
                service_module,
                "studio_production_panel_repository",
                lambda: FakeRepository(),
            )
            patcher.setattr(
                service_module,
                "DatasetAnalysisService",
                lambda _root: SimpleNamespace(datasets=lambda: {}),
            )

            if execution_mode == "serial":
                def fail_after_cancellation(*_args: object) -> None:
                    with SqliteStudioRunStore(database) as store:
                        store.cancel_research_search_job(
                            job.id, include_details=False
                        )
                    raise RuntimeError("injected in-flight trial failure")

                service_module.execute_research_search_job(
                    job.id,
                    database,
                    trial_executor=fail_after_cancellation,
                )
            else:
                class CancellingPool:
                    def __init__(
                        self, _workers: int, **_kwargs: object
                    ) -> None:
                        pass

                    def run(
                        self,
                        tasks: Sequence[SearchWorkerTask],
                        *,
                        should_cancel: Callable[[], bool],
                        on_progress: Callable[..., None],
                        on_result: Callable[[WorkerResult, PoolSnapshot], None],
                    ) -> ParallelRunReport:
                        del should_cancel, on_progress
                        task = tasks[0]
                        with SqliteStudioRunStore(database) as store:
                            store.cancel_research_search_job(
                                job.id, include_details=False
                            )
                        snapshot = PoolSnapshot(
                            configured_workers=1,
                            active_workers=0,
                            queued_trials=len(tasks) - 1,
                            completed_trials=0,
                            throughput_per_second=0.0,
                            parallel_efficiency=None,
                            cpu_utilization_percent=0.0,
                            memory_high_water_bytes=0,
                            process_message_bytes=0,
                        )
                        on_result(
                            WorkerResult(
                                job_id=job.id,
                                ordinal=task.ordinal,
                                worker_id="ticket97-process-worker",
                                status="FAILED",
                                error="injected in-flight trial failure",
                            ),
                            snapshot,
                        )
                        return ParallelRunReport(
                            results=(), snapshot=snapshot, cancelled=True
                        )

                patcher.setattr(
                    service_module, "BoundedProcessPool", CancellingPool
                )
                service_module.execute_research_search_job(
                    job.id, database, workers=1
                )

        with SqliteStudioRunStore(database) as store:
            final = store.get_research_search_job(job.id)

        assert final is not None
        outcomes[execution_mode] = (
            final.status,
            final.identity,
            final.phase,
            final.checkpoint,
            final.worker_id,
            final.error,
            tuple(
                (trial.ordinal, trial.configuration_identity, trial.status)
                for trial in final.trials
            ),
            final.attempted_trials,
            final.completed_trials,
            final.failed_trials,
            final.winner_eligible,
        )

    assert outcomes["serial"] == outcomes["process-parallel"]
    assert outcomes["serial"][0] == "CANCELLED", outcomes
    assert outcomes["serial"][2:6] == (
        "CANCELLED",
        "trial-0-sealed",
        None,
        None,
    )
    assert outcomes["serial"][6] == (
        (0, job.trials[0].configuration_identity, "FAILED"),
        (1, job.trials[1].configuration_identity, "CANCELLED"),
    )
    assert outcomes["serial"][7:] == (1, 0, 1, False)
    assert diagnostic_write_attempts == []
