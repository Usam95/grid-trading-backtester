"""Ticket 99 regression tests for bounded search diagnostics."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.research_search_parallel import process_memory_diagnostics
from backend.research_search import rank_search_trials
from backend.research_search_service import _accumulate_staged_phase_diagnostics
from backend.research_timing import (
    ResearchTimingRecorder,
    WALL_INTERVALS_ENVIRONMENT_VARIABLE,
    partition_wall_window,
)
from backend.studio_runs import SqliteStudioRunStore
from test_ticket64_research_job_lifecycle import _inputs, _job
from test_ticket56_parameter_search import (
    isolate_planner_tests_from_workstation_capacity as isolate_planner_tests_from_workstation_capacity,
)
from backend.research_search_parallel import (
    ParallelRunReport,
    PoolSnapshot,
    WorkerResult,
)
import backend.research_search_service as service_module


def _batch(
    *,
    message_bytes: int,
    memory_bytes: int,
    workers: int,
    active_workers: int,
    trial_timings: dict[str, dict[str, int]],
) -> dict[str, object]:
    return {
        "configured_workers": workers,
        "active_workers": 0,
        "active_workers_high_water": active_workers,
        "memory_high_water_bytes": memory_bytes,
        "process_message_bytes": message_bytes,
        "diagnostics": {
            "mode": "normal",
            "identity_bearing": False,
            "trial_timings": trial_timings,
        },
    }


def test_wall_partition_marks_coordinator_priority_as_attribution_only() -> None:
    partition = partition_wall_window(
        0.0,
        10.0,
        [
            ("canonical_replay", 0.0, 10.0),
            ("coordinator_control", 2.0, 6.0),
        ],
    )

    assert sum(partition["categories"].values()) == pytest.approx(10.0)
    assert partition["categories"]["coordinator_control"] == pytest.approx(4.0)
    assert partition["attribution_only"] is True
    assert partition["causal_or_removable_cost"] is False


def test_staged_diagnostics_use_sum_and_max_rules_without_trial_copying() -> None:
    aggregate: dict[str, object] = {}
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "BROAD_EXPLORATION",
        _batch(
            message_bytes=100,
            memory_bytes=100,
            workers=8,
            active_workers=6,
            trial_timings={"0": {"elapsed": 1}},
        ),
        parallel_batch_wall_seconds=1.0,
    )
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "BROAD_EXPLORATION",
        _batch(
            message_bytes=200,
            memory_bytes=120,
            workers=6,
            active_workers=8,
            trial_timings={"0": {"elapsed": 1}, "1": {"elapsed": 2}},
        ),
        parallel_batch_wall_seconds=2.0,
    )
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "FINALIST_REPLAY",
        _batch(
            message_bytes=50,
            memory_bytes=80,
            workers=2,
            active_workers=2,
            trial_timings={
                "0": {"elapsed": 1},
                "1": {"elapsed": 2},
                "2": {"elapsed": 3},
            },
        ),
        parallel_batch_wall_seconds=3.0,
    )

    phases = aggregate["staged_phase_diagnostics"]
    broad = phases["BROAD_EXPLORATION"]
    assert broad["pool"]["process_message_bytes"] == 300
    assert broad["pool"]["memory_high_water_bytes"] == 120
    assert broad["pool"]["configured_workers"] == 8
    assert broad["pool"]["active_workers_high_water"] == 8
    assert broad["parallel_batch_wall_seconds"] == 3.0
    assert broad["process_diagnostics"]["identity_bearing"] is False
    assert "trial_timings" not in broad["process_diagnostics"]

    process = aggregate["process_summary"]
    assert process["identity_bearing"] is False
    assert process["process_message_bytes"] == 350
    assert process["memory"]["per_process_lifetime_peak_working_set_bytes"] == 120
    assert process["memory"]["process_tree_aggregate_peak_working_set_bytes"] is None
    assert process["memory"]["per_trial_peak_working_set_bytes"] is None
    assert process["configured_workers_high_water"] == 8
    assert process["active_workers_high_water"] == 8
    assert process["timing"]["parallel_batch_wall_seconds"] == 6.0
    assert (
        "queue, dispatch, pipe waits" in process["timing"]["parallel_batch_wall_scope"]
    )
    assert process["elapsed_scope_definitions"][
        "process_worker_plus_post_receipt_coordinator/v1"
    ]["excludes"] == [
        "queue wait",
        "dispatch",
        "pipe wait",
        "result receipt latency",
        "final diagnostic write",
    ]
    assert "trial_timings" not in process


def test_staged_execution_persists_job_and_stage_process_summaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
    preview = job.preview.model_copy(
        update={
            "valid": True,
            "errors": [],
            "deterministic_policy": "deterministic_staged_search/v1",
        }
    )
    job = job.model_copy(
        update={
            "preview": preview,
            "stage": "BROAD_EXPLORATION",
            "stage_index": 1,
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        claimed = store.claim_research_search_job(
            job.id, worker_id="ticket99-staged-owner"
        )
    assert claimed is not None
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(
        service_module,
        "_benchmark_admission_errors",
        lambda *_args: [],
    )
    monkeypatch.setattr(
        service_module,
        "build_search_plan",
        lambda *_args: (claimed.preview, claimed.trials),
    )
    monkeypatch.setattr(
        service_module.ResearchSearchApplicationService,
        "_advance_staged_search",
        lambda *_args, **_kwargs: False,
    )

    class FailedPool:
        def __init__(self, _workers: int, **_kwargs: object) -> None:
            pass

        def run(self, tasks, *, should_cancel, on_progress, on_result):
            del should_cancel, on_progress
            snapshot = PoolSnapshot(
                configured_workers=2,
                active_workers=0,
                queued_trials=0,
                completed_trials=len(tasks),
                throughput_per_second=0.0,
                parallel_efficiency=None,
                cpu_utilization_percent=0.0,
                memory_high_water_bytes=4096,
                process_message_bytes=777,
                active_workers_high_water=2,
            )
            results = []
            for task in tasks:
                result = WorkerResult(
                    job_id=job.id,
                    ordinal=task.ordinal,
                    worker_id="ticket99-staged-worker",
                    status="FAILED",
                    error="reduced staged diagnostic fixture",
                )
                results.append(result)
                on_result(result, snapshot)
            return ParallelRunReport(results=tuple(results), snapshot=snapshot)

    monkeypatch.setattr(service_module, "BoundedProcessPool", FailedPool)
    service_module.ResearchSearchApplicationService()._execute_staged(
        job_id=job.id,
        database=database,
        repository_root=tmp_path,
        trial_executor=None,
        workers=2,
        claimed=claimed,
        worker_id="ticket99-staged-owner",
        cache_scope=service_module.RESEARCH_CACHE.begin_scope(),
    )

    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job_status(job.id)
    assert final is not None
    process = final.diagnostics["process"]
    broad = final.diagnostics["staged_phases"]["BROAD_EXPLORATION"]
    assert process["identity_bearing"] is False
    assert process["process_message_bytes"] == 777
    assert process["memory"]["per_process_lifetime_peak_working_set_bytes"] == 4096
    assert process["configured_workers_high_water"] == 2
    assert process["active_workers_high_water"] == 2
    assert broad["pool"]["process_message_bytes"] == 777
    assert broad["pool"]["memory_high_water_bytes"] == 4096
    assert broad["process_diagnostics"]["identity_bearing"] is False
    assert "trial_timings" not in broad["process_diagnostics"]


def test_memory_diagnostics_label_process_lifetime_and_unmeasured_scopes() -> None:
    diagnostics = process_memory_diagnostics(
        allocation_tracing=False,
        process_lifetime_peak_working_set_bytes=4096,
    )

    memory = diagnostics["memory_measurements"]
    assert memory["units"] == "bytes"
    assert memory["process_tree_aggregate_peak_working_set_bytes"] is None
    assert memory["process_tree_measurement_status"] == "NOT_MEASURED_BY_SEARCH_POOL"
    assert memory["per_process_lifetime_peak_working_set_bytes"] == 4096
    assert memory["per_trial_peak_working_set_bytes"] is None
    assert memory["per_trial_measurement_status"] == "NOT_MEASURED"


def test_trial_elapsed_diagnostics_declare_pool_interval_scope() -> None:
    recorder = ResearchTimingRecorder(
        elapsed_scope_id="process_worker_plus_post_receipt_coordinator/v1"
    )
    diagnostics = recorder.finalize(status="FAILED")

    assert diagnostics["identity_bearing"] is False
    assert diagnostics["elapsed_scope_id"] == (
        "process_worker_plus_post_receipt_coordinator/v1"
    )
    assert diagnostics["peak_working_set_scope"] == "process_lifetime"
    assert diagnostics["per_trial_peak_working_set_bytes"] is None


def test_reduced_staged_payload_and_durable_write_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
    preview = job.preview.model_copy(
        update={
            "valid": True,
            "errors": [],
            "deterministic_policy": "deterministic_staged_search/v1",
        }
    )
    broad_trials = [
        trial.model_copy(update={"stage": "BROAD_EXPLORATION"}) for trial in job.trials
    ]
    job = job.model_copy(
        update={
            "preview": preview,
            "trials": broad_trials,
            "stage": "BROAD_EXPLORATION",
            "stage_index": 1,
            "stage_budget": len(broad_trials),
            "stage_remaining": len(broad_trials),
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        claimed = store.claim_research_search_job(
            job.id, worker_id="ticket99-measurement-owner"
        )
    assert claimed is not None
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(
        service_module,
        "_benchmark_admission_errors",
        lambda *_args: [],
    )
    monkeypatch.setattr(
        service_module,
        "build_search_plan",
        lambda *_args: (claimed.preview, claimed.trials),
    )

    active_stage = {"value": "BROAD_EXPLORATION"}
    sql_statements_by_stage: dict[str, list[str]] = {}

    def trace_sql(statement: str) -> None:
        sql_statements_by_stage.setdefault(active_stage["value"], []).append(statement)

    original_store_init = SqliteStudioRunStore.__init__

    def init_with_trace(
        store: SqliteStudioRunStore, store_database: Path, **kwargs: Any
    ) -> None:
        original_store_init(store, store_database, **kwargs)
        if Path(store_database).resolve() == database.resolve():
            store._connection.set_trace_callback(trace_sql)

    monkeypatch.setattr(SqliteStudioRunStore, "__init__", init_with_trace)

    def advance_once(
        _self: Any, *, current: Any, database: Path, **_kwargs: Any
    ) -> bool:
        if current.stage != "BROAD_EXPLORATION":
            return False
        with SqliteStudioRunStore(database) as store:
            latest = store.get_research_search_job_status(job.id)
            assert latest is not None
            refinement_trials = [
                trial.model_copy(update={"stage": "LOCAL_REFINEMENT"})
                if trial.status == "PENDING"
                else trial
                for trial in latest.trials
            ]
            store.save_research_search_job(
                latest.model_copy(
                    update={
                        "stage": "LOCAL_REFINEMENT",
                        "stage_index": 3,
                        "stage_budget": 1,
                        "stage_consumed": 0,
                        "stage_remaining": 1,
                        "stage_progress": 0,
                        "planned_trials": len(refinement_trials) + 1,
                        "remaining_budget": 1,
                        "trials": [
                            *refinement_trials,
                            latest.trials[0].model_copy(
                                update={
                                    "ordinal": len(refinement_trials),
                                    "status": "PENDING",
                                    "execution_state": "not_attempted",
                                    "error": None,
                                    "result": None,
                                    "result_summary": {},
                                    "diagnostics": {},
                                    "stage": "LOCAL_REFINEMENT",
                                    "evidence_level": "refinement",
                                    "evidence_stage_identity": "ticket99-reduced-stage/v1",
                                    "finalist_source_ordinal": 0,
                                    "trial_cache_key": None,
                                }
                            ),
                        ],
                    }
                )
            )
        active_stage["value"] = "LOCAL_REFINEMENT"
        return True

    monkeypatch.setattr(
        service_module.ResearchSearchApplicationService,
        "_advance_staged_search",
        advance_once,
    )

    batches: list[tuple[str, int, int]] = []
    measurements: list[tuple[str, int]] = []
    last_measured_batch: dict[str, int] = {}
    original_save = SqliteStudioRunStore.save_research_search_job

    def save_with_measurement(
        store: SqliteStudioRunStore, saved_job: Any, **kwargs: Any
    ) -> Any:
        phase = saved_job.diagnostics.get("staged_phases", {}).get(saved_job.stage)
        batch_count = int(phase.get("batch_count", 0)) if phase else 0
        should_measure = bool(
            saved_job.diagnostics.get("process")
        ) and batch_count > last_measured_batch.get(saved_job.stage, 0)
        result = original_save(store, saved_job, **kwargs)
        if should_measure:
            payload_bytes = len(
                json.dumps(
                    saved_job.diagnostics,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            measurements.append((saved_job.stage, payload_bytes))
            last_measured_batch[saved_job.stage] = batch_count
        return result

    monkeypatch.setattr(
        SqliteStudioRunStore, "save_research_search_job", save_with_measurement
    )

    class PartiallyFailingPool:
        def __init__(self, _workers: int, **_kwargs: Any) -> None:
            pass

        def run(self, tasks, *, should_cancel, on_progress, on_result):
            del should_cancel, on_progress
            task_list = list(tasks)
            batch_index = len(batches)
            selected = task_list
            stage = "BROAD_EXPLORATION" if batch_index == 0 else "LOCAL_REFINEMENT"
            active_stage["value"] = stage
            message_bytes = 100 if batch_index == 0 else 120
            memory_bytes = 1024 if batch_index == 0 else 1536
            snapshot = PoolSnapshot(
                configured_workers=2,
                active_workers=0,
                queued_trials=0,
                completed_trials=len(selected),
                throughput_per_second=0.0,
                parallel_efficiency=None,
                cpu_utilization_percent=0.0,
                memory_high_water_bytes=memory_bytes,
                process_message_bytes=message_bytes,
                active_workers_high_water=2,
            )
            results = []
            for task in selected:
                result = WorkerResult(
                    job_id=job.id,
                    ordinal=task.ordinal,
                    worker_id=f"ticket99-{stage.lower()}-worker",
                    status="FAILED",
                    error="reduced staged measurement failure",
                )
                results.append(result)
                on_result(result, snapshot)
            batches.append((stage, message_bytes, memory_bytes))
            return ParallelRunReport(results=tuple(results), snapshot=snapshot)

    monkeypatch.setattr(service_module, "BoundedProcessPool", PartiallyFailingPool)
    service_module.ResearchSearchApplicationService()._execute_staged(
        job_id=job.id,
        database=database,
        repository_root=tmp_path,
        trial_executor=None,
        workers=2,
        claimed=claimed,
        worker_id="ticket99-measurement-owner",
        cache_scope=service_module.RESEARCH_CACHE.begin_scope(),
    )

    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job_status(job.id)
    assert final is not None
    assert len(batches) == 2
    assert final.diagnostics["process"]["process_message_bytes"] == 220
    assert (
        final.diagnostics["process"]["memory"][
            "per_process_lifetime_peak_working_set_bytes"
        ]
        == 1536
    )
    phases = final.diagnostics["staged_phases"]
    assert set(phases) == {"BROAD_EXPLORATION", "LOCAL_REFINEMENT"}
    assert phases["BROAD_EXPLORATION"]["pool"]["process_message_bytes"] == 100
    assert phases["LOCAL_REFINEMENT"]["pool"]["process_message_bytes"] == 120
    assert len(final.trials) == 3
    assert all(
        trial.diagnostics.get("identity_bearing") is False for trial in final.trials
    )
    assert all(
        "trial_timings" not in phase["process_diagnostics"] for phase in phases.values()
    )
    assert [stage for stage, _ in measurements] == [
        "BROAD_EXPLORATION",
        "LOCAL_REFINEMENT",
    ]
    durable_writes = {
        stage: sum(
            statement.lstrip()
            .upper()
            .startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
            for statement in sql_statements_by_stage.get(stage, [])
        )
        for stage, _ in measurements
    }
    for stage, payload_bytes in measurements:
        writes = durable_writes[stage]
        print(
            "Ticket 99 reduced staged diagnostics "
            f"stage={stage} payload_bytes={payload_bytes} durable_sql_writes={writes}"
        )
        assert payload_bytes < 20_000
        assert writes > 0


def test_diagnostic_write_is_rejected_without_sql_update_after_lease_loss(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING"])
    statements: list[str] = []
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="current-owner")
        claimed = store.claim_research_search_trial(
            job.id, 0, worker_id="current-owner"
        )
        assert claimed is not None
        store._connection.set_trace_callback(statements.append)
        updated = store.record_research_search_trial_diagnostics(
            job.id,
            0,
            {"identity_bearing": False, "status": "FAILED"},
            worker_id="stale-owner",
        )
        store._connection.set_trace_callback(None)

    assert updated is None
    assert not any(
        statement.lstrip().upper().startswith("UPDATE") for statement in statements
    )


def test_diagnostic_write_is_rejected_after_cancellation_request(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING"])
    owner = "ticket99-cancel-race-owner"
    statements: list[str] = []
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id=owner) is not None
        claimed = store.claim_research_search_trial(job.id, 0, worker_id=owner)
        assert claimed is not None
        failed_trial = claimed.trials[0].model_copy(
            update={
                "status": "FAILED",
                "execution_state": "failed",
                "error": "sealed before cancellation arrived",
                "result": None,
            }
        )
        sealed = store.seal_research_search_trial(
            job.id, 0, failed_trial, worker_id=owner
        )
        assert sealed is not None and sealed.status == "RUNNING"
        cancellation = store.cancel_research_search_job(job.id, include_details=False)
        assert cancellation is not None and cancellation.status == "CANCELLING"

        store._connection.set_trace_callback(statements.append)
        updated = store.record_research_search_trial_diagnostics(
            job.id,
            0,
            {"identity_bearing": False, "status": "FAILED"},
            worker_id=owner,
        )
        store._connection.set_trace_callback(None)

    assert updated is None
    assert not any(
        statement.lstrip().upper().startswith("UPDATE") for statement in statements
    )


def test_process_failed_trial_records_only_final_diagnostics_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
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
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(
        service_module,
        "build_search_plan",
        lambda *_args: (job.preview, job.trials),
    )
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: type("DatasetStub", (), {"datasets": lambda _self: {}})(),
    )

    class FakeRepository:
        root = tmp_path

        @staticmethod
        def get() -> dict[str, object]:
            return {}

    monkeypatch.setattr(
        service_module,
        "studio_production_panel_repository",
        lambda: FakeRepository(),
    )
    record_attempts: list[tuple[int, dict[str, object]]] = []
    original_record = SqliteStudioRunStore.record_research_search_trial_diagnostics

    def record_spy(
        store: SqliteStudioRunStore,
        job_id: str,
        ordinal: int,
        diagnostics: dict[str, object],
        **kwargs: object,
    ):
        del job_id
        record_attempts.append((ordinal, dict(diagnostics)))
        return original_record(store, job.id, ordinal, diagnostics, **kwargs)

    monkeypatch.setattr(
        SqliteStudioRunStore,
        "record_research_search_trial_diagnostics",
        record_spy,
    )

    class FailedPool:
        def __init__(self, _workers: int, **_kwargs: object) -> None:
            pass

        def run(self, tasks, *, should_cancel, on_progress, on_result):
            del should_cancel, on_progress
            results = []
            snapshot = PoolSnapshot(
                configured_workers=2,
                active_workers=0,
                queued_trials=0,
                completed_trials=0,
                throughput_per_second=0.0,
                parallel_efficiency=None,
                cpu_utilization_percent=0.0,
                memory_high_water_bytes=0,
                process_message_bytes=0,
            )
            for task in tasks:
                result = WorkerResult(
                    job_id=job.id,
                    ordinal=task.ordinal,
                    worker_id="ticket99-failed-worker",
                    status="FAILED",
                    error="injected reduced-workload failure",
                )
                results.append(result)
                on_result(result, snapshot)
            return ParallelRunReport(results=tuple(results), snapshot=snapshot)

    monkeypatch.setattr(service_module, "BoundedProcessPool", FailedPool)
    service_module.execute_research_search_job(job.id, database, workers=2)

    assert len(record_attempts) == len(job.trials)
    assert all(
        payload.get("identity_bearing") is False for _, payload in record_attempts
    )


def test_capture_mode_changes_diagnostics_without_changing_search_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs: list[dict[str, object]] = []
    captured_wall_intervals: list[list[list[object]]] = []
    project, selection, configuration, benchmark = _inputs()

    for mode in (False, True):
        run_dir = tmp_path / ("capture-on" if mode else "capture-off")
        run_dir.mkdir()
        database, job = _job(run_dir, statuses=["PENDING", "PENDING"])
        planned_trials = tuple(job.trials)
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

        def execute_trial(request, *_args):
            planned = next(
                trial
                for trial in planned_trials
                if trial.parameters["grid.levels"] == request.spec.grid.levels
            )
            total_return = 0.12 if planned.ordinal == 0 else 0.04
            result = {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {
                    "computed": True,
                    "unverified_sections": [],
                    "portable_reuse": True,
                    "build_identity": planned.planned_build_identity,
                    "execution_identity": planned.planned_execution_identity,
                },
                "submitted_configuration": {
                    "effective_identity": planned.planned_engine_configuration_identity,
                },
                "dataset": {
                    "dataset_identity": selection.dataset_identity,
                    "range_identity": selection.range_identity,
                },
                "interval_evidence": {
                    "required_interval": selection.interval,
                    "source_interval": selection.interval,
                    "replay_interval": selection.interval,
                    "source_dataset_identity": selection.dataset_identity,
                    "source_range_identity": selection.range_identity,
                    "dataset_identity": selection.dataset_identity,
                    "range_identity": selection.range_identity,
                },
                "engine": {
                    "symbol": selection.symbol,
                    "metrics": {
                        "total_return": total_return,
                        "median_quarterly_return": total_return,
                        "max_drawdown": -0.1,
                        "drawdown_policy_identity": "gridlab-causal-mark-v1",
                    },
                },
                "epochs": [],
            }
            return SimpleNamespace(
                model_dump=lambda mode, payload=result: copy.deepcopy(payload),
                submitted_configuration=SimpleNamespace(
                    effective_identity=planned.planned_engine_configuration_identity
                ),
            )
        monkeypatch.setattr(
            service_module,
            "_dependencies",
            lambda _project_id, _store: (
                project,
                selection,
                configuration,
                benchmark,
            ),
        )
        monkeypatch.setattr(
            service_module,
            "_benchmark_admission_errors",
            lambda *_args: [],
        )
        monkeypatch.setattr(
            service_module,
            "build_search_plan",
            lambda *_args: (job.preview, job.trials),
        )
        monkeypatch.setattr(
            service_module,
            "read_synchronized_production_archive",
            lambda _root: {},
        )
        monkeypatch.setattr(
            service_module,
            "DatasetAnalysisService",
            lambda _root: SimpleNamespace(datasets=lambda: {}),
        )
        if mode:
            monkeypatch.setenv(WALL_INTERVALS_ENVIRONMENT_VARIABLE, "1")
        else:
            monkeypatch.delenv(WALL_INTERVALS_ENVIRONMENT_VARIABLE, raising=False)
        service_module.execute_research_search_job(
            job.id,
            database,
            repository_root=run_dir,
            trial_executor=execute_trial,
        )

        with SqliteStudioRunStore(database) as store:
            final = store.get_research_search_job_status(job.id)
            assert final is not None
        assert final.status == "COMPLETED"
        assert len(final.trials) == 2
        assert all(trial.status == "COMPLETED" for trial in final.trials)
        assert all(trial.diagnostics["identity_bearing"] is False for trial in final.trials)
        captured_wall_intervals.append(
            [trial.diagnostics["wall_intervals"] for trial in final.trials]
        )
        outputs.append(
            {
                "job_identity": final.identity.model_dump(mode="json"),
                "trials": [
                    {
                        "configuration_identity": trial.configuration_identity,
                        "execution_identity": trial.execution_identity,
                        "artifact_id": trial.artifact_id,
                        "artifact_digest": trial.artifact_digest,
                        "normalized_result": trial.result_summary,
                    }
                    for trial in final.trials
                ],
                "ranking": [
                    trial.configuration_identity
                    for trial in rank_search_trials(final.trials)
                ],
                "terminal": {
                    "status": final.status,
                    "attempted_trials": final.attempted_trials,
                    "completed_trials": final.completed_trials,
                    "failed_trials": final.failed_trials,
                    "winner_eligible": final.winner_eligible,
                },
            }
        )

    assert captured_wall_intervals[0] == [[], []]
    assert all(captured_wall_intervals[1])
    assert outputs[0] == outputs[1]
    assert len(outputs[0]["ranking"]) == 2
    assert outputs[0]["ranking"][0] != outputs[0]["ranking"][1]
