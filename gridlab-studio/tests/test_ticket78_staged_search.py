from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import backend.research_search as search_module
import backend.research_search_service as service_module
from backend.research_capacity import CAPACITY_WORKLOAD_VERSION
from test_ticket64_research_job_lifecycle import _job
from backend.studio_runs import SqliteStudioRunStore
from backend.gridlab_runs import resolve_gridlab_dataset_selection
from backend.research_data_selection import build_data_selection
from backend.studio_analysis import DatasetAnalysisService
from gridlab.data.binance_panel import read_synchronized_production_archive
from test_ticket46_panel_robustness_jobs import _write_fixture_archive

from backend.research_configurations import build_record, build_review
from backend.research_search import (
    build_search_plan,
    build_search_identity,
    build_local_refinement_parameters,
    evaluate_search_plateau,
    rank_search_trials,
    select_distinct_neighborhoods,
)
from backend.schemas import (
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchCapacityCalibration,
    ResearchDataSelection,
    ResearchProject,
    ResearchSearchDomain,
    ResearchSearchJob,
    ResearchSearchRequest,
    ResearchSearchTrial,
)


@pytest.fixture(autouse=True)
def _use_bounded_capacity_for_planner_tests(monkeypatch):
    """Keep planner semantics independent of this workstation's report.

    The real report and qualification path are covered by Ticket 79 capacity
    tests. Keep ``capacity_admission_for_plan`` live here so the declared
    workload boundary is still exercised for each generated plan.
    """
    monkeypatch.setattr(
        search_module,
        "capacity_calibration_for_plan",
        lambda **_kwargs: ResearchCapacityCalibration(
            workload_version=CAPACITY_WORKLOAD_VERSION,
            status="BOUNDED",
            eta_confidence="low",
            warnings=["test-local bounded capacity evidence"],
        ),
    )


def _inputs():
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-78", name="Ticket 78", revision=1, lifecycle_state="draft",
        resume_step="research", created_at=now, updated_at=now,
    )
    selection = ResearchDataSelection(
        selection_id="selection-78", project_id=project.id, project_revision=1,
        archive_id="archive", dataset_id="dataset", dataset_identity="d" * 64,
        symbol="SOLEUR", quote_asset="EUR", interval="1m", role="strict_replay",
        requested_start=datetime(2024, 1, 1, tzinfo=timezone.utc),
        requested_end=datetime(2024, 3, 1, tzinfo=timezone.utc),
        range_identity="r" * 64, partition_identities=[], analysis_readiness="ready",
        strict_replay_readiness="ready", blocking_reasons=[], findings=[], created_at=now,
    )
    review = build_review(
        ResearchConfigurationPreviewRequest(values={}),
        project_id=project.id,
        selection=selection,
    )
    assert review.valid
    return project, selection, build_record(project, review, now=now), ResearchBenchmarkSelection(
        selection_id="benchmark-78", project_id=project.id, project_revision=1,
        artifact_ids=["artifact-78"], created_at=now,
    )


def test_staged_family_is_seeded_space_filling_and_domain_order_invariant():
    project, selection, configuration, benchmark = _inputs()
    domains = [
        ResearchSearchDomain(path="grid.spacing", values=["geometric", "arithmetic"]),
        ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14]),
    ]
    request = ResearchSearchRequest(
        expected_revision=1, execution_mode="parameter_search", domains=domains,
        trial_budget=4, seed=7,
    )
    first, first_trials = build_search_plan(project, selection, configuration, benchmark, request)
    reversed_plan, reversed_trials = build_search_plan(
        project, selection, configuration, benchmark,
        request.model_copy(update={"domains": list(reversed(domains))}),
    )

    assert first.valid and reversed_plan.valid
    assert first.deterministic_policy == "deterministic_staged_search/v1"
    assert first.seed == 7
    assert first.family_identity == reversed_plan.family_identity
    assert [trial.configuration_identity for trial in first_trials] == [
        trial.configuration_identity for trial in reversed_trials
    ]
    assert len({trial.parameters["grid.levels"] for trial in first_trials}) >= 3
    assert len({trial.parameters["grid.spacing"] for trial in first_trials}) == 2
    cartesian_prefix = [
        {"grid.levels": level, "grid.spacing": spacing}
        for level in [8, 10, 12, 14]
        for spacing in ["arithmetic", "geometric"]
    ][:4]
    assert [trial.parameters for trial in first_trials] != cartesian_prefix


def test_family_is_stable_across_workers_and_resume_and_changes_with_inputs():
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="parameter_search",
        domains=[
            ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14]),
            ResearchSearchDomain(path="grid.spacing", values=["arithmetic", "geometric"]),
        ],
        trial_budget=4,
        seed=31,
    )
    previews = []
    families = []
    ordered_trials = []
    for workers in (1, 2, 4):
        del workers  # worker count belongs to execution, never family generation
        preview, trials = build_search_plan(
            project, selection, configuration, benchmark, request
        )
        previews.append(preview)
        families.append(preview.family_identity)
        ordered_trials.append(
            [
                (trial.ordinal, trial.parameters, trial.configuration_identity)
                for trial in trials
            ]
        )
    assert len(set(families)) == 1
    assert ordered_trials[0] == ordered_trials[1] == ordered_trials[2]

    # A restart may have sealed a prefix, but rebuilding the reviewed family
    # must reproduce the same immutable suffix and identities.
    interrupted = [
        trial.model_copy(update={"status": "COMPLETED", "execution_state": "executed"})
        if trial.ordinal < 2
        else trial
        for trial in build_search_plan(project, selection, configuration, benchmark, request)[1]
    ]
    resumed_preview, resumed_trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    assert interrupted[2:] == resumed_trials[2:]
    assert resumed_preview.family_identity == previews[0].family_identity

    assert build_search_plan(
        project, selection, configuration, benchmark,
        request.model_copy(update={"seed": 32}),
    )[0].family_identity != families[0]
    assert build_search_plan(
        project, selection, configuration, benchmark,
        request.model_copy(update={"trial_budget": 3}),
    )[0].family_identity != families[0]
    assert build_search_plan(
        project, selection.model_copy(update={"range_identity": "s" * 64}),
        configuration, benchmark, request,
    )[0].family_identity != families[0]


def test_seed_is_a_family_input_and_neighborhoods_are_distinct():
    project, selection, configuration, benchmark = _inputs()
    base = ResearchSearchRequest(
        expected_revision=1, execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14])],
        trial_budget=4, seed=7,
    )
    first, _ = build_search_plan(project, selection, configuration, benchmark, base)
    second, _ = build_search_plan(
        project, selection, configuration, benchmark, base.model_copy(update={"seed": 8})
    )
    assert first.family_identity != second.family_identity

    broad = [
        ResearchSearchTrial(
            ordinal=index,
            parameters={"grid.levels": value},
            configuration_identity=f"config-{index}",
            status="COMPLETED",
            execution_state="executed",
            result_summary={
                "metrics": {"median_quarterly_return": str(Decimal("0.10") - Decimal(index) / Decimal("1000")), "max_drawdown": "-0.05"},
                "provenance": {"computed": True},
                "hard_gates": {"all_passed": True},
            },
        )
        for index, value in enumerate([8, 10, 12, 14])
    ]
    domains = [ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14])]
    decisions = select_distinct_neighborhoods(broad, domains, max_seeds=4)
    entered = [decision for decision in decisions if decision["entered"]]
    assert entered
    assert len({decision["neighborhood_id"] for decision in entered}) == len(entered)
    neighborhood = build_local_refinement_parameters(broad[0], domains)
    assert neighborhood
    assert len({tuple(sorted(values.items())) for values in neighborhood}) == len(neighborhood)
    plateau = evaluate_search_plateau(broad[0], broad, neighborhood, domains)
    assert plateau["qualified"] is False
    assert "24" in plateau["reason"]


def test_preview_marks_selected_configuration_as_exploratory_only():
    project, selection, configuration, benchmark = _inputs()
    preview, _ = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(expected_revision=1, execution_mode="selected_configuration"),
    )

    assert preview.evidence_scope == "exploratory_only"
    assert preview.finalist_stage_reachable is False
    assert any(
        "selected-configuration" in reason.lower()
        for reason in preview.finalist_stage_reachability_reasons
    )


def test_small_parameter_search_preview_is_exploratory_without_refinement_budget():
    project, selection, configuration, benchmark = _inputs()
    preview, _ = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=1,
            execution_mode="parameter_search",
            domains=[
                ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14]),
                ResearchSearchDomain(
                    path="grid.spacing", values=["arithmetic", "geometric"]
                ),
            ],
            trial_budget=4,
        ),
    )

    assert preview.valid
    assert preview.evidence_scope == "exploratory_only"
    assert preview.finalist_stage_reachable is False
    assert any(
        "no local-refinement budget" in reason.lower()
        for reason in preview.finalist_stage_reachability_reasons
    )


def test_finalist_stage_reachability_requires_a_complete_qualifying_neighborhood():
    domains = [
        ResearchSearchDomain(path=f"p{index}", values=[80, 90, 100, 110, 120])
        for index in range(5)
    ]
    center = ResearchSearchTrial(
        ordinal=0,
        parameters={domain.path: 100 for domain in domains},
        configuration_identity="reachability-center",
        status="PENDING",
    )
    budgets = {
        "neighborhood_selection": 1,
        "local_refinement": 50,
        "finalist_replay": 1,
    }

    reachable, reasons = search_module.assess_finalist_stage_reachability(
        "parameter_search", [center], domains, budgets
    )
    assert reachable is True
    assert reasons == []

    incomplete, incomplete_reasons = search_module.assess_finalist_stage_reachability(
        "parameter_search",
        [center],
        domains,
        {**budgets, "local_refinement": 49},
    )
    assert incomplete is False
    assert any("complete qualifying neighborhood" in reason for reason in incomplete_reasons)

    narrow, narrow_reasons = search_module.assess_finalist_stage_reachability(
        "parameter_search",
        [center],
        domains[:3],
        budgets,
    )
    assert narrow is False
    assert any("24 distinct neighbors" in reason for reason in narrow_reasons)


def test_parameter_search_preview_reports_a_structurally_reachable_finalist_stage(monkeypatch):
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        search_module,
        "capacity_admission_for_plan",
        lambda **_kwargs: {"admitted": True, "reasons": [], "warnings": []},
    )
    domains = [
        ResearchSearchDomain(path=path, values=values)
        for path, values in (
            ("grid.levels", [4, 5, 6, 7, 8]),
            ("sizing.value", [10, 20, 30, 40, 50]),
            ("grid.regime.indicators.rsi_period", [2, 3, 4, 5, 6]),
            ("grid.regime.indicators.atr_period", [2, 3, 4, 5, 6]),
            ("grid.regime.indicators.volatility_window", [2, 3, 4, 5, 6]),
        )
    ]
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=1,
            execution_mode="parameter_search",
            domains=domains,
            trial_budget=256,
        ),
    )

    assert preview.valid
    assert len(trials) == 256
    assert preview.finalist_stage_reachable is True
    assert preview.evidence_scope == "finalist_stage_reachable"
    assert preview.finalist_stage_reachability_reasons == []


def test_holdout_metrics_cannot_change_development_ranking():
    def outcome(ordinal: int, development_return: str, holdout_return: str):
        return ResearchSearchTrial(
            ordinal=ordinal,
            parameters={"grid.levels": 8 + ordinal},
            configuration_identity=f"rank-{ordinal}",
            status="COMPLETED",
            execution_state="executed",
            hard_gate_state="PASSED",
            result_summary={
                "engine": {
                    "metrics": {
                        "median_quarterly_return": development_return,
                        "max_drawdown": "-0.02",
                    }
                },
                "holdout": {"median_quarterly_return": holdout_return},
                "provenance": {"computed": True},
            },
        )

    ranked = rank_search_trials([
        outcome(0, "0.10", "999.0"),
        outcome(1, "0.20", "-999.0"),
    ])
    assert [trial.configuration_identity for trial in ranked] == ["rank-1", "rank-0"]


def test_search_ranking_uses_only_declared_median_metric_and_excludes_missing_values():
    def outcome(ordinal: int, median_return: str | None, total_return: str):
        metrics = {"total_return": total_return, "max_drawdown": "-0.02"}
        if median_return is not None:
            metrics["median_quarterly_return"] = median_return
        return ResearchSearchTrial(
            ordinal=ordinal,
            parameters={"grid.levels": 8 + ordinal},
            configuration_identity=f"rank-metric-{ordinal}",
            status="COMPLETED",
            execution_state="executed",
            hard_gate_state="PASSED",
            result_summary={
                "engine": {"metrics": metrics},
                "provenance": {"computed": True},
            },
        )

    ranked = rank_search_trials(
        [
            outcome(0, "0.10", "0.95"),
            outcome(1, "0.20", "-0.95"),
            outcome(2, None, "0.50"),
        ]
    )

    assert [trial.configuration_identity for trial in ranked] == [
        "rank-metric-1",
        "rank-metric-0",
    ]


def test_plateau_does_not_fall_back_to_total_return_when_median_is_missing():
    domains = [
        ResearchSearchDomain(path=f"p{index}", values=[80, 90, 100, 110, 120])
        for index in range(5)
    ]
    center_parameters = {domain.path: 100 for domain in domains}

    def trial(
        ordinal: int,
        parameters: dict[str, int],
        median_return: str | None,
        total_return: str,
    ) -> ResearchSearchTrial:
        metrics = {"total_return": total_return, "max_drawdown": "-0.02"}
        if median_return is not None:
            metrics["median_quarterly_return"] = median_return
        return ResearchSearchTrial(
            ordinal=ordinal,
            parameters=parameters,
            configuration_identity=f"missing-metric-{ordinal}",
            status="COMPLETED",
            execution_state="executed",
            hard_gate_state="PASSED",
            result_summary={
                "metrics": metrics,
                "provenance": {"computed": True},
            },
        )

    center = trial(0, center_parameters, "0.10", "0.10")
    neighborhood = build_local_refinement_parameters(center, domains)
    neighbors = [
        trial(index + 1, parameters, None, "0.10")
        for index, parameters in enumerate(neighborhood)
    ]

    plateau = evaluate_search_plateau(
        center, [center, *neighbors], neighborhood, domains
    )

    assert plateau["qualified"] is False
    assert plateau["successful_neighbors"] == 0

    missing_metric_center = trial(0, center_parameters, None, "0.10")
    center_without_metric = evaluate_search_plateau(
        missing_metric_center,
        [missing_metric_center, *neighbors],
        neighborhood,
        domains,
    )

    assert center_without_metric["qualified"] is False
    assert center_without_metric["successful_neighbors"] == 0
    assert (
        "seed is missing the required selection metric"
        in center_without_metric["reason"]
    )


def test_search_policy_records_the_versioned_selection_metric_identity():
    project, selection, configuration, benchmark = _inputs()
    preview, _ = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=1,
            execution_mode="parameter_search",
            domains=[
                ResearchSearchDomain(path="grid.levels", values=[8, 10, 12, 14]),
                ResearchSearchDomain(path="grid.spacing", values=["arithmetic", "geometric"]),
            ],
            trial_budget=4,
        ),
    )

    assert preview.stage_policy["selection_metric"] == "median_quarterly_return"
    assert (
        preview.stage_policy["selection_metric_identity"]
        == "median_quarterly_return/v1"
    )
    assert "median_quarterly_return" in preview.stage_policy["ranking_inputs"]


def test_plateau_requires_and_retains_a_broad_successful_neighborhood():
    domains = [
        ResearchSearchDomain(path=f"p{index}", values=[80, 90, 100, 110, 120])
        for index in range(5)
    ]
    center_parameters = {domain.path: 100 for domain in domains}

    def trial(ordinal: int, parameters: dict[str, int]) -> ResearchSearchTrial:
        return ResearchSearchTrial(
            ordinal=ordinal,
            parameters=parameters,
            configuration_identity=f"plateau-{ordinal}",
            status="COMPLETED",
            execution_state="executed",
            hard_gate_state="PASSED",
            result_summary={
                "metrics": {"median_quarterly_return": "0.10", "max_drawdown": "-0.02"},
                "provenance": {"computed": True},
            },
        )

    center = trial(0, center_parameters)
    neighborhood = build_local_refinement_parameters(center, domains)
    neighbors = [trial(index + 1, parameters) for index, parameters in enumerate(neighborhood)]
    plateau = evaluate_search_plateau(center, [center, *neighbors], neighborhood, domains)
    assert len(neighborhood) == 50
    assert plateau["qualified"] is True
    assert plateau["successful_neighbors"] == 50
    assert all(plateau["dimension_support"][domain.path] > 0 for domain in domains)
    failed_neighbors = [
        neighbors[0].model_copy(
            update={"status": "FAILED", "execution_state": "failed"}
        ),
        *neighbors[1:],
    ]
    failed_plateau = evaluate_search_plateau(
        center, [center, *failed_neighbors], neighborhood, domains
    )
    assert failed_plateau["qualified"] is False
    assert failed_plateau["disqualified_neighbors"] == 1


def test_staged_job_appends_refinement_outcomes_without_opening_holdout(
    tmp_path: Path, monkeypatch
):
    database, seeded = _job(tmp_path, statuses=["PENDING"] * 4)
    project, selection, configuration, benchmark = _inputs()
    request = seeded.request.model_copy(
        update={"stage_budgets": {"local_refinement": 3, "finalist_replay": 2}}
    )
    preview, trials = build_search_plan(project, selection, configuration, benchmark, request)
    job = seeded.model_copy(
        update={
            "id": "ticket78-staged-job",
            "request": request,
            "preview": preview,
            "identity": build_search_identity(preview, request),
            "trials": trials,
            "result_storage": "embedded",
            "stage": "BROAD_EXPLORATION",
            "stage_index": 1,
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
    expected = {
        int(trial.parameters["grid.levels"]): trial for trial in trials
    }

    def executor(request, _browser, _panel, _root, _defaults):
        levels = int(request.spec.grid.model_dump(exclude_none=True)["levels"])
        planned = expected[levels]
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=planned.planned_engine_configuration_identity
            ),
            model_dump=lambda planned=planned, levels=levels, **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {
                    "computed": True,
                    "unverified_sections": [],
                    "build_identity": planned.planned_build_identity,
                    "execution_identity": planned.planned_execution_identity,
                    "portable_reuse": True,
                },
                "hard_gates": {"all_passed": True},
                "submitted_configuration": {
                    "effective_identity": planned.planned_engine_configuration_identity
                },
                "dataset": {},
                "engine": {"metrics": {
                    "median_quarterly_return": str(levels / 1000),
                    "max_drawdown": "-0.01",
                    "drawdown_policy_identity": "gridlab-causal-mark-v1",
                }},
            },
        )

    service_module.execute_research_search_job(
        job.id, database, tmp_path, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        completed = store.get_research_search_job_status(job.id)
    assert completed is not None
    assert completed.status == "COMPLETED", completed.error
    assert completed.holdout_exposed is False
    assert completed.stage == "FINALIST_REPLAY"
    assert len(completed.trials) > len(trials)
    assert all(trial.compact_outcome for trial in completed.trials)


def test_staged_job_resumes_after_an_interrupted_durable_prefix(
    tmp_path: Path, monkeypatch
):
    database, seeded = _job(tmp_path, statuses=["PENDING"] * 4)
    project, selection, configuration, benchmark = _inputs()
    request = seeded.request.model_copy(
        update={"stage_budgets": {"local_refinement": 3, "finalist_replay": 2}}
    )
    preview, trials = build_search_plan(project, selection, configuration, benchmark, request)
    job = seeded.model_copy(
        update={
            "id": "ticket78-resumable-job",
            "request": request,
            "preview": preview,
            "identity": build_search_identity(preview, request),
            "trials": trials,
            "result_storage": "embedded",
            "stage": "BROAD_EXPLORATION",
            "stage_index": 1,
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
    expected = {int(trial.parameters["grid.levels"]): trial for trial in trials}
    calls = 0

    class Interrupted(BaseException):
        pass

    def interrupting_executor(request, _browser, _panel, _root, _defaults):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Interrupted()
        level = int(request.spec.grid.model_dump(exclude_none=True)["levels"])
        planned = expected[level]
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=planned.planned_engine_configuration_identity
            ),
                model_dump=lambda planned=planned, levels=level, **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {
                    "computed": True,
                    "unverified_sections": [],
                    "build_identity": planned.planned_build_identity,
                    "execution_identity": planned.planned_execution_identity,
                    "portable_reuse": True,
                },
                "hard_gates": {"all_passed": True},
                    "submitted_configuration": {
                        "effective_identity": planned.planned_engine_configuration_identity
                    },
                "dataset": {},
                "engine": {"metrics": {"total_return": "0.1", "max_drawdown": "-0.01"}},
            },
        )

    with pytest.raises(Interrupted):
        service_module.execute_research_search_job(
            job.id, database, tmp_path, trial_executor=interrupting_executor
        )
    with SqliteStudioRunStore(database) as store:
        interrupted = store.get_research_search_job_status(job.id)
        assert interrupted is not None
        assert interrupted.trials[0].status == "COMPLETED"
        store.save_research_search_job(
            interrupted.model_copy(
                update={"status": "RESUMABLE", "phase": "INTERRUPTED", "worker_id": None, "claimed_at": None}
            )
        )

    service_module.execute_research_search_job(
        job.id, database, tmp_path, trial_executor=interrupting_executor
    )
    with SqliteStudioRunStore(database) as store:
        resumed = store.get_research_search_job_status(job.id)
    assert resumed is not None and resumed.status == "COMPLETED"
    assert resumed.identity.family == job.identity.family
    assert all(trial.compact_outcome for trial in resumed.trials)


def test_dataset_selection_uses_admitted_base_metadata_or_preserves_absence(
    tmp_path: Path,
):
    archive = tmp_path / "production-archive"
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)
    _write_fixture_archive(archive, symbols=("SOLEUR",), start=start, end=end)
    index_path = archive / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    manifest_path = archive / "symbols" / "SOLEUR" / "full.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_kind"] = "monthly_archive"
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            {key: value for key, value in manifest.items() if key != "manifest_sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for partition in index["datasets"][0]["partitions"]:
        partition.update(manifest)
        partition["interval"] = "1m"
        partition["verification_status"] = "verified"
        partition["quality"]["rows"] = partition["row_count"]
        partition["source_kind"] = "monthly_archive"
        partition["manifest_identity"] = manifest["manifest_sha256"]
    index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    browser = DatasetAnalysisService(archive).datasets()
    panel = read_synchronized_production_archive(archive)

    resolved = resolve_gridlab_dataset_selection(browser, panel, "SOLEUR", start, end)
    assert resolved.dataset is not None
    assert resolved.dataset.base_asset == "SOL"
    assert next(item for item in resolved.browser.datasets if item.symbol == "SOLEUR").base_asset == "SOL"

    browser_without_base = {
        **browser,
        "datasets": [
            {key: value for key, value in item.items() if key != "base_asset"}
            for item in browser["datasets"]
        ],
    }
    panel_without_base = {
        **panel,
        "datasets": [
            {key: value for key, value in item.items() if key != "base_asset"}
            for item in panel["datasets"]
        ],
    }
    unresolved = resolve_gridlab_dataset_selection(
        browser_without_base, panel_without_base, "SOLEUR", start, end
    )
    assert unresolved.dataset is not None
    assert unresolved.dataset.base_asset is None

    mismatched_panel = {
        **panel,
        "datasets": [
            {**item, "base_asset": "WRONG"} if item["symbol"] == "SOLEUR" else item
            for item in panel["datasets"]
        ],
    }
    with pytest.raises(HTTPException, match="authoritative base-asset metadata disagrees"):
        resolve_gridlab_dataset_selection(browser, mismatched_panel, "SOLEUR", start, end)


def test_bounded_real_engine_staged_family_reports_evidence_and_reuse(
    tmp_path: Path, monkeypatch
):
    """Exercise the actual canonical worker on a small production-like archive."""
    archive = tmp_path / "production-archive"
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)
    _write_fixture_archive(archive, symbols=("SOLEUR",), start=start, end=end)
    index_path = archive / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    manifest_path = archive / "symbols" / "SOLEUR" / "full.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["source_kind"] = "monthly_archive"
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            {key: value for key, value in manifest.items() if key != "manifest_sha256"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for partition in index["datasets"][0]["partitions"]:
        partition.update(manifest)
        partition["interval"] = "1m"
        partition["verification_status"] = "verified"
        partition["quality"]["rows"] = partition["row_count"]
        partition["source_kind"] = "monthly_archive"
        partition["manifest_identity"] = manifest["manifest_sha256"]
    index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")

    browser = DatasetAnalysisService(archive).datasets()
    panel = read_synchronized_production_archive(archive)
    resolved = resolve_gridlab_dataset_selection(
        browser, panel, "SOLEUR", start, end, strict_replay=True
    )
    project, _, _, benchmark = _inputs()
    selection = build_data_selection(
        project,
        resolved,
        next(
            item for item in resolved.browser.datasets if item.symbol == "SOLEUR"
        ),
        role="strict_replay",
        project_revision=project.revision,
        now=project.created_at,
    )
    # The synchronized archive admits base metadata from the canonical symbol
    # catalog. Selection carries that fact through without parsing SOLEUR.
    assert selection.base_asset == "SOL"
    assert selection.base_asset == next(
        item for item in resolved.browser.datasets if item.symbol == "SOLEUR"
    ).base_asset
    review = build_review(
        ResearchConfigurationPreviewRequest(values={}),
        project_id=project.id,
        selection=selection,
    )
    assert review.valid
    configuration = build_record(project, review, now=project.created_at)
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[
            ResearchSearchDomain(
                path="grid.levels", values=[8, 12, 16, 20, 24, 28]
            )
        ],
        trial_budget=4,
        stage_budgets={"local_refinement": 3, "finalist_replay": 2},
        seed=78,
    )
    benchmark = benchmark.model_copy(
        update={"project_id": project.id, "project_revision": project.revision}
    )
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    assert preview.valid
    now = datetime.now(timezone.utc)
    database = tmp_path / "real-staged.sqlite3"

    def make_job(job_id: str) -> ResearchSearchJob:
        return ResearchSearchJob(
            id=job_id,
            status="QUEUED",
            created_at=now,
            updated_at=now,
            progress=0,
            phase="QUEUED",
            project_id=project.id,
            request=request,
            preview=preview,
            identity=build_search_identity(preview, request),
            trials=trials,
            result_storage="artifacts",
            planned_trials=len(trials),
            stage="BROAD_EXPLORATION",
            stage_index=1,
            stage_budget=preview.stage_budgets["broad_exploration"],
            stage_remaining=len(trials),
            remaining_budget=len(trials),
            holdout_exposed=False,
        )

    first = make_job("ticket78-real-first")
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(first)
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(service_module, "_benchmark_admission_errors", lambda *_args: [])
    service_module.execute_research_search_job(first.id, database, archive, workers=2)

    second = make_job("ticket78-real-second")
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(second)
    service_module.execute_research_search_job(second.id, database, archive, workers=2)

    with SqliteStudioRunStore(database) as store:
        first_done = store.get_research_search_job_status(first.id)
        second_done = store.get_research_search_job_status(second.id)
    assert first_done is not None and first_done.status == "COMPLETED", (
        first_done.error if first_done is not None else first_done
    )
    assert second_done is not None and second_done.status == "COMPLETED", second_done
    assert first_done.holdout_exposed is False
    assert second_done.holdout_exposed is False
    assert first_done.executed_trials > 0
    assert second_done.reused_trials > 0
    assert all(trial.compact_outcome for trial in first_done.trials)
    assert all(trial.compact_outcome for trial in second_done.trials)
    print(
        "Ticket 78 real staged family: "
        f"first_trials={len(first_done.trials)}, executed={first_done.executed_trials}, "
        f"reused_second={second_done.reused_trials}, "
        f"stages={first_done.stage}, finalists={first_done.finalist_identities}, "
        f"evidence_levels={sorted({trial.evidence_level for trial in first_done.trials})}"
    )
