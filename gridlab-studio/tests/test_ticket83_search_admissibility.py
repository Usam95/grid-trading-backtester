from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.research_artifacts import compact_result_summary
import backend.research_search_service as service_module
from backend.research_results import (
    _benchmark_comparison,
    _candidate_summary,
    build_results_catalogue,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket56_parameter_search import _inputs
from test_ticket57_results_workspace import _completed_trial, _project, _search_job
from test_ticket64_research_job_lifecycle import _job
from test_ticket73_trial_artifacts import _artifact_job


def test_serial_staged_identity_mismatch_seals_one_failed_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: SimpleNamespace(datasets=lambda: {}),
    )
    monkeypatch.setattr(
        service_module,
        "read_synchronized_production_archive",
        lambda _root: {"archive_id": "ticket83"},
    )
    actual_identity = "gridlab-effective/v1:sha256:serial-mismatch"
    calls = 0

    def executor(*_args):
        nonlocal calls
        calls += 1
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=actual_identity
            ),
            model_dump=lambda **_kwargs: {
                "provenance": {"computed": True},
                "executed_identity": actual_identity,
            },
        )

    service_module.execute_research_search_job(
        job.id, database, tmp_path, trial_executor=executor
    )
    service_module.execute_research_search_job(
        job.id, database, tmp_path, trial_executor=executor
    )

    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job_status(job.id)

    assert final is not None
    assert final.status == "FAILED"
    assert final.trials[0].status == "FAILED"
    assert final.trials[0].execution_state == "failed"
    assert final.trials[0].engine_configuration_identity == actual_identity
    assert final.trials[0].error == (
        "executed configuration identity mismatch: expected "
        f"{job.trials[0].planned_engine_configuration_identity}; got {actual_identity}"
    )
    assert final.attempted_trials == 1
    assert final.trials[1].status == "PENDING"
    assert calls == 1


def test_process_parallel_identity_mismatch_seals_equivalent_failed_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, job = _job(tmp_path, statuses=["PENDING", "PENDING"])
    project, selection, configuration, benchmark = _inputs()
    actual_identity = "gridlab-effective/v1:sha256:parallel-mismatch"
    snapshot = SimpleNamespace(
        configured_workers=1,
        active_workers=1,
        queued_trials=1,
        throughput_per_second=None,
        parallel_efficiency=None,
        cpu_utilization_percent=None,
        memory_high_water_bytes=0,
        process_message_bytes=0,
        completed_trials=0,
    )
    record = {
        "artifact_id": "artifact-ticket83",
        "result_id": "result-ticket83",
        "manifest_digest": "digest-ticket83",
        "summary": {
            "provenance": {"computed": True},
            "hard_gates": {"all_passed": True},
        },
        "configuration_identity": job.trials[0].configuration_identity,
        "stage": job.trials[0].stage,
        "evidence_level": job.trials[0].evidence_level,
        "evidence_stage_identity": job.trials[0].evidence_stage_identity,
        "finalist_source_ordinal": job.trials[0].finalist_source_ordinal,
    }

    class FakePool:
        def __init__(self, _workers: int) -> None:
            pass

        def run(self, tasks, *, on_result, **_kwargs):
            on_result(
                SimpleNamespace(
                    ordinal=tasks[0].ordinal,
                    status="COMPLETED",
                    artifact_reference={
                        "artifact_id": record["artifact_id"],
                        "result_id": record["result_id"],
                        "artifact_digest": record["manifest_digest"],
                    },
                    engine_configuration_identity=actual_identity,
                    cache_diagnostics={},
                ),
                snapshot,
            )

    monkeypatch.setattr(service_module, "BoundedProcessPool", FakePool)
    monkeypatch.setattr(service_module, "read_staged_artifact", lambda *_args, **_kwargs: record)
    monkeypatch.setattr(service_module, "discard_staged_artifact", lambda *_args: None)

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        assert store.claim_research_search_job(job.id, worker_id="parallel-worker")

    with pytest.raises(service_module.ResearchSearchIdentityMismatch):
        service_module.research_search_service._execute_parallel_trials(
            job_id=job.id,
            database=database,
            repository_root=tmp_path,
            owner_worker_id="parallel-worker",
            project=project,
            selection=selection,
            configuration=configuration,
            benchmark=benchmark,
            verified_trials=job.trials,
            workers=1,
            legacy_compatibility=True,
        )

    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job_status(job.id)

    assert final is not None
    failed = final.trials[0]
    assert failed.status == "FAILED"
    assert failed.execution_state == "failed"
    assert failed.engine_configuration_identity == actual_identity
    assert failed.error == (
        "executed configuration identity mismatch: expected "
        f"{job.trials[0].planned_engine_configuration_identity}; got {actual_identity}"
    )
    assert failed.result_summary == record["summary"]
    assert final.trials[1].status == "FAILED"
    assert final.trials[1].execution_state == "failed"


@pytest.mark.parametrize(
    ("updates", "artifact_reachable", "reason_fragment"),
    [
        (
            {"ranking_eligible": False},
            True,
            "ranking_eligible",
        ),
        (
            {"result_summary": {"provenance": {"computed": False}, "hard_gates": {"all_passed": True}}},
            True,
            "provenance",
        ),
        (
            {"result_summary": {"provenance": {"computed": True, "unverified_sections": ["engine"]}, "hard_gates": {"all_passed": True}}},
            True,
            "unverified",
        ),
        (
            {"result_summary": {"provenance": {"computed": True, "unverified_sections": None}, "hard_gates": {"all_passed": True}}},
            True,
            "malformed",
        ),
        (
            {"result_summary": {"provenance": {"computed": True}, "hard_gates": {"all_passed": "true"}}},
            True,
            "malformed",
        ),
        (
            {"result_summary": {"provenance": {"computed": True}, "hard_gates": {"all_passed": True}, "gates": {"all_passed": False}}},
            True,
            "contradictory",
        ),
        (
            {"execution_state": "not_attempted"},
            True,
            "not executed",
        ),
        ({}, False, "artifact"),
    ],
)
def test_contradictory_finalist_records_are_ineligible(
    updates: dict[str, object], artifact_reachable: bool, reason_fragment: str
) -> None:
    trial = _completed_trial().model_copy(
        update={
            "finalist": True,
            "ranking_eligible": True,
            "execution_state": "executed",
            "result_summary": {
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
            },
            **updates,
        }
    )
    job = _search_job("ticket83-table", job_id="ticket83-table-job", trials=[trial])

    candidate = _candidate_summary(
        job, trial, artifact_reachable=artifact_reachable
    )

    assert candidate.eligibility_state == "INELIGIBLE"
    assert reason_fragment in candidate.eligibility_reason


@pytest.mark.parametrize(
    ("interval_evidence", "reason_fragment"),
    [
        (
            {
                "required_interval": "1m",
                "dataset_identity": "derived-five-minute-dataset",
                "range_identity": "derived-five-minute-range",
                "source_dataset_identity": "source-dataset-identity",
                "source_range_identity": "source-range-identity",
                "source_interval": "1m",
                "replay_interval": "5m",
            },
            "derived 5m evidence cannot satisfy native 1m",
        ),
        (
            {
                "required_interval": "1m",
                "dataset_identity": "source-dataset-identity",
                "range_identity": "source-range-identity",
                "source_interval": "1m",
                "replay_interval": "5m",
            },
            "legacy resampled artifact retains the source identity",
        ),
    ],
)
def test_resampled_trials_are_excluded_from_finalist_and_candidate_gates(
    interval_evidence: dict[str, str], reason_fragment: str
):
    trial = _completed_trial().model_copy(
        update={
            "finalist": True,
            "ranking_eligible": True,
            "execution_state": "executed",
            "result_summary": {
                "provenance": {"computed": True, "unverified_sections": []},
                "hard_gates": {"all_passed": True},
                "interval_evidence": interval_evidence,
            },
        }
    )

    decision = _candidate_summary(
        _search_job(
            "ticket83-derived-interval",
            job_id="ticket83-derived-interval-job",
            trials=[trial],
        ),
        trial,
        artifact_reachable=True,
    )

    assert decision.eligibility_state == "INELIGIBLE"
    assert reason_fragment in decision.eligibility_reason


def test_compact_artifact_summary_preserves_interval_provenance():
    interval_evidence = {
        "required_interval": "1m",
        "dataset_identity": "derived-five-minute-dataset",
        "range_identity": "derived-five-minute-range",
        "source_dataset_identity": "source-dataset-identity",
        "source_range_identity": "source-range-identity",
        "source_interval": "1m",
        "replay_interval": "5m",
    }

    summary = compact_result_summary(
        {"dataset": {"interval_evidence": interval_evidence}}
    )

    assert summary["interval_evidence"] == interval_evidence


def test_resampled_candidate_cannot_enter_benchmark_comparison():
    job = _search_job(
        "ticket83-derived-interval",
        job_id="ticket83-derived-interval-comparison",
    )
    comparison = _benchmark_comparison(
        job,
        None,
        None,
        interval_evidence={
            "required_interval": "1m",
            "dataset_identity": "source-dataset-identity",
            "range_identity": "source-range-identity",
            "source_interval": "1m",
            "replay_interval": "5m",
        },
    )

    assert comparison.compatible is False
    assert "interval" in comparison.mismatches
    assert "exploratory" in comparison.reason or "legacy resampled" in comparison.reason


def test_complete_executed_and_verified_reused_finalists_remain_eligible() -> None:
    for execution_state in ("executed", "reused"):
        trial = _completed_trial().model_copy(
            update={
                "finalist": True,
                "ranking_eligible": True,
                "execution_state": execution_state,
                "result_summary": {
                    "provenance": {"computed": True},
                    "hard_gates": {"all_passed": True},
                },
            }
        )
        job = _search_job("ticket83-positive", job_id=f"ticket83-{execution_state}", trials=[trial])

        candidate = _candidate_summary(job, trial)

        assert candidate.eligibility_state == "ELIGIBLE"
        assert candidate.ranking_eligible is True
        assert candidate.links.result is not None


def test_stale_artifact_identity_is_unavailable_in_results_catalogue(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket83-stale-artifact")
    job = _artifact_job(project.id, "ticket83-stale-artifact-job")
    job = job.model_copy(
        update={
            "trials": [
                job.trials[0].model_copy(update={"execution_state": "executed"}),
                *job.trials[1:],
            ]
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        store._connection.execute(
            "UPDATE studio_research_trial_artifact_bindings "
            "SET configuration_identity = ? WHERE job_id = ? AND trial_ordinal = 0",
            ("stale-configuration", job.id),
        )
        store._connection.commit()
        candidate = build_results_catalogue(project.id, store).items[0].candidates[0]

    assert candidate.result_id is None
    assert candidate.lifecycle == "stale"
    assert candidate.eligibility_state == "INELIGIBLE"
    assert "artifact" in candidate.eligibility_reason.lower()


def test_results_route_projects_the_backend_refusal_reason(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket83-route")
    source_result = _completed_trial().result or {}
    result = {
        **source_result,
        "provenance": {"computed": True},
        "hard_gates": {"all_passed": True},
    }
    trial = _completed_trial().model_copy(
        update={
            "finalist": True,
            "ranking_eligible": False,
            "execution_state": "executed",
            "hard_gate_state": "PASSED",
            "result": result,
            "result_summary": compact_result_summary(result),
        }
    )
    job = _search_job(
        project.id,
        job_id="ticket83-route-job",
        trials=[trial],
        winner_eligible=False,
    ).model_copy(update={"status": "COMPLETED", "result_storage": "artifacts"})

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        result_id = build_results_catalogue(project.id, store).items[0].candidates[0].result_id

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/studio/research/projects/{project.id}/results/"
                f"search-jobs/{job.id}/trials/0",
                params={"result_id": result_id},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["eligibility_state"] == "INELIGIBLE"
    assert "ranking_eligible" in payload["eligibility_reason"]
    assert payload["ranking_eligible"] is False


def test_results_never_promotes_contradictory_finalist_to_eligible(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket83-results")
    result = _completed_trial().result or {}
    trial = _completed_trial().model_copy(
        update={
            "finalist": True,
            "hard_gate_state": "PASSED",
            "ranking_eligible": False,
            "execution_state": "executed",
            "result": {
                **result,
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
            },
            "result_summary": {
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
            },
        }
    )
    job = _search_job(
        project.id,
        job_id="ticket83-contradictory-results",
        trials=[trial],
        winner_eligible=False,
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        catalogue = build_results_catalogue(project.id, store)

    candidate = catalogue.items[0].candidates[0]
    assert candidate.eligibility_state == "INELIGIBLE"
    assert "ranking_eligible" in candidate.eligibility_reason
    assert candidate.links.result is not None


def test_corrupted_artifact_section_is_not_reachable_for_admission(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket83-corrupt-artifact")
    job = _artifact_job(project.id, "ticket83-corrupt-artifact-job")

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job_status(job.id)
        assert persisted is not None
        artifact_id = persisted.trials[0].artifact_id
        assert artifact_id is not None
        store._connection.execute(
            "UPDATE studio_research_trial_artifact_sections "
            "SET payload_blob = ? WHERE artifact_id = ? AND section_key = ?",
            (b"corrupted", artifact_id, "performance"),
        )
        store._connection.commit()

        assert 0 not in store.get_research_search_trial_artifact_reachability(
            job.id, verify_payloads=True
        )


def test_terminal_cancellation_materializes_remaining_running_trials(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project, _selection, _configuration, _benchmark = _inputs()
    _database, source = _job(tmp_path, statuses=["PENDING", "PENDING"])
    cancelling = source.model_copy(
        update={
            "status": "CANCELLED",
            "phase": "CANCELLED",
            "trials": [
                source.trials[0].model_copy(
                    update={"status": "CANCELLED", "execution_state": "cancelled"}
                ),
                source.trials[1].model_copy(
                    update={"status": "RUNNING", "execution_state": "not_attempted"}
                ),
            ],
            "winner_eligible": False,
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(cancelling)
        finalized = store.finalize_cancelling_research_search_job(cancelling.id)

    assert finalized is not None
    assert finalized.status == "CANCELLED"
    assert all(trial.status == "CANCELLED" for trial in finalized.trials)
    assert all(trial.execution_state == "cancelled" for trial in finalized.trials)
