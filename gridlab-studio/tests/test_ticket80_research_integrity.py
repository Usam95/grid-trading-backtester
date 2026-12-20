from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.research_search_service as service_module
from backend.research_artifacts import ResultArtifactIntegrityError
from backend.research_capacity import load_capacity_calibration
from backend.research_search import _hard_gate_passes, build_search_identity, build_search_plan
from backend.schemas import ResearchSearchDomain, ResearchSearchRequest, ResearchSearchTrial
from backend.studio_runs import SqliteStudioRunStore
from test_ticket56_parameter_search import (
    _inputs,
    isolate_planner_tests_from_workstation_capacity,
)
from test_ticket57_results_workspace import _project
from test_ticket64_research_job_lifecycle import _job
from test_ticket79_capacity import _report
from test_ticket73_trial_artifacts import _artifact_job


def _gated_trial(**updates: object) -> ResearchSearchTrial:
    trial = ResearchSearchTrial(
        ordinal=0,
        parameters={"grid.levels": 8},
        configuration_identity="ticket80-config",
        planned_engine_configuration_identity="ticket80-engine",
        engine_configuration_identity="ticket80-engine",
        status="COMPLETED",
        execution_state="executed",
        result_summary={
            "provenance": {"computed": True},
            "engine": {"metrics": {"total_return": "0.10", "max_drawdown": "-0.02"}},
        },
    )
    return trial.model_copy(update=updates)


@pytest.mark.parametrize(
    "summary",
    [
        {"provenance": {"computed": True}},
        {"provenance": {"computed": True}, "hard_gates": {}},
        {"provenance": {"computed": True}, "hard_gates": {"all_passed": "true"}},
    ],
)
def test_missing_or_malformed_hard_gate_is_not_ranking_eligible(
    summary: dict[str, object],
) -> None:
    assert _hard_gate_passes(_gated_trial(result_summary=summary)) is False


def test_only_explicit_hard_gate_success_is_ranking_eligible() -> None:
    assert _hard_gate_passes(
        _gated_trial(result_summary={"provenance": {"computed": True}, "hard_gates": {"all_passed": True}})
    ) is True
    assert _hard_gate_passes(
        _gated_trial(hard_gate_state="PASSED", result_summary={"provenance": {"computed": True}})
    ) is True
    assert _hard_gate_passes(
        _gated_trial(hard_gate_state="FAILED", result_summary={"provenance": {"computed": True}, "hard_gates": {"all_passed": True}})
    ) is False
    assert _hard_gate_passes(
        _gated_trial(
            hard_gate_state="PASSED",
            result_summary={
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": False},
            },
        )
    ) is False


def test_artifact_summary_mismatch_is_rejected_before_result_read(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket80-artifact-summary")
    job = _artifact_job(project.id, "ticket80-summary-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        payload = json.loads(
            store._connection.execute(
                "SELECT trial_json FROM studio_research_search_job_trials WHERE job_id = ? AND trial_ordinal = 0",
                (job.id,),
            ).fetchone()[0]
        )
        payload["result_summary"]["engine"]["symbol"] = "CORRUPTED"
        store._connection.execute(
            "UPDATE studio_research_search_job_trials SET trial_json = ? WHERE job_id = ? AND trial_ordinal = 0",
            (json.dumps(payload), job.id),
        )
        store._connection.commit()

        with pytest.raises(ResultArtifactIntegrityError, match="summary"):
            store.get_research_search_trial_artifact(project.id, job.id, 0, "overview")


def test_corruption_in_any_artifact_section_is_rejected_before_reuse(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("ticket80-artifact-sections")
    job = _artifact_job(project.id, "ticket80-sections-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        artifact_id = store.get_research_search_job(job.id).trials[0].artifact_id
        store._connection.execute(
            "UPDATE studio_research_trial_artifact_sections SET payload_blob = ? "
            "WHERE artifact_id = ? AND section_key = 'performance'",
            (b"corrupted", artifact_id),
        )
        store._connection.commit()

        with pytest.raises(ResultArtifactIntegrityError, match="section"):
            store.get_research_search_trial_artifact(project.id, job.id, 0, "overview")
        assert store.find_reusable_research_trial(
            project.id, job.trials[0].trial_cache_key or "missing"
        ) is None


def test_capacity_report_without_declared_workload_evidence_is_unqualified(
    tmp_path: Path,
) -> None:
    report = tmp_path / "capacity.json"
    report.write_text(
        json.dumps(
            {
                "calibration": {
                    "schema_version": "research-capacity-calibration/v1",
                    "workload_version": "research-capacity-workloads/v1",
                    "source_revision": "0" * 40,
                    "status": "QUALIFIED",
                }
            }
        ),
        encoding="utf-8",
    )
    calibration = load_capacity_calibration(report)
    assert calibration.status == "UNQUALIFIED"
    assert calibration.eta_confidence == "not_available"


def test_dirty_capacity_report_is_rejected(tmp_path: Path) -> None:
    report = tmp_path / "dirty-capacity.json"
    _report(report)
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["environment"]["git_status"] = "dirty"
    payload["environment"]["git_dirty_at_start"] = True
    payload["environment"].pop("capacity_scope_status", None)
    report.write_text(json.dumps(payload), encoding="utf-8")

    calibration = load_capacity_calibration(report)

    assert calibration.status == "UNQUALIFIED"
    assert any("dirty source tree" in warning for warning in calibration.warnings)


def test_staged_search_executes_distinct_finalist_replays_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    isolate_planner_tests_from_workstation_capacity: None,
) -> None:
    database, seeded = _job(tmp_path, statuses=["PENDING"] * 4)
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[
            ResearchSearchDomain(
                path="grid.levels", values=[8, 10, 12, 14, 16, 18, 20]
            )
        ],
        trial_budget=7,
        stage_budgets={"local_refinement": 2, "finalist_replay": 2},
        seed=80,
    )
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    assert preview.valid and len(trials) == 7
    job = seeded.model_copy(
        update={
            "id": "ticket80-staged-job",
            "request": request,
            "preview": preview,
            "identity": build_search_identity(preview, request),
            "trials": trials,
            "result_storage": "artifacts",
            "stage": "BROAD_EXPLORATION",
            "stage_index": 1,
            "stage_budget": len(trials),
            "stage_remaining": len(trials),
            "planned_trials": len(trials),
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)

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
    monkeypatch.setattr(service_module, "read_synchronized_production_archive", lambda _root: {})
    monkeypatch.setattr(service_module, "_benchmark_admission_errors", lambda *_args: [])
    monkeypatch.setattr(
        service_module,
        "select_distinct_neighborhoods",
        lambda *_args, **_kwargs: [
            {"entered": True, "seed_ordinal": 0, "neighborhood_id": "n0"},
            {"entered": True, "seed_ordinal": 1, "neighborhood_id": "n1"},
        ],
    )
    monkeypatch.setattr(
        service_module,
        "build_local_refinement_parameters",
        lambda center, _domains: [center.parameters],
    )
    monkeypatch.setattr(
        service_module,
        "evaluate_search_plateau",
        lambda *_args, **_kwargs: {
            "qualified": True,
            "reason": "test plateau",
            "successful_neighbors": 1,
        },
    )
    expected = {
        int(trial.parameters["grid.levels"]): trial.planned_engine_configuration_identity
        for trial in trials
    }
    calls: list[int] = []

    def executor(request, _browser, _panel, _root, _defaults):
        level = int(request.spec.grid.model_dump(exclude_none=True)["levels"])
        calls.append(level)
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(effective_identity=expected[level]),
            model_dump=lambda **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {"computed": True, "portable_reuse": True},
                "hard_gates": {"all_passed": True},
                "submitted_configuration": {
                    "effective_identity": expected[level]
                },
                "engine": {
                    "metrics": {
                        "total_return": "0.10",
                        "median_quarterly_return": "0.10",
                        "max_drawdown": "-0.01",
                        "drawdown_policy_identity": "gridlab-causal-mark-v1",
                    }
                },
            },
        )

    service_module.execute_research_search_job(
        job.id, database, tmp_path, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        completed = store.get_research_search_job_status(job.id)
    assert completed is not None and completed.status == "COMPLETED", completed
    assert completed.holdout_exposed is False
    assert len(completed.trials) == 11
    assert len(calls) == 9, (
        f"calls={calls}; trials={[(trial.ordinal, trial.stage, trial.status, trial.execution_state, trial.finalist_source_ordinal) for trial in completed.trials]}"
    )
    finalists = [trial for trial in completed.trials if trial.finalist]
    assert len(finalists) == 2
    assert all(trial.stage == "FINALIST_REPLAY" for trial in finalists)
    assert all(trial.evidence_level == "finalist" for trial in finalists)
    assert all(trial.finalist_source_ordinal is not None for trial in finalists)
    assert len({trial.evidence_stage_identity for trial in finalists}) == 2
    assert all(
        trial.result_summary["staged_search"]["evidence_stage_identity"]
        == trial.evidence_stage_identity
        for trial in finalists
    )
    assert all(
        trial.stage == "BROAD_EXPLORATION" and not trial.finalist
        for trial in completed.trials[:7]
    )
    assert all(
        trial.stage == "LOCAL_REFINEMENT" and not trial.finalist
        for trial in completed.trials[7:9]
    )
