from datetime import datetime, timezone
from pathlib import Path

import backend.app as app_module
import pytest
from fastapi.testclient import TestClient

from backend import benchmark_registry
from backend.benchmark_registry import completed_artifact, run_benchmark
from backend.research_configurations import build_record, build_review
import backend.research_search as search_module
from backend.research_search import build_search_plan, normalize_domain
from backend.schemas import (
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchConfigurationField,
    ResearchConfigurationPreviewRequest,
    ResearchDataSelection,
    ResearchProject,
    ResearchSearchDomain,
    ResearchSearchRequest,
)
from backend.app import app
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


@pytest.fixture(autouse=True)
def isolate_planner_tests_from_workstation_capacity(monkeypatch):
    """Keep planner semantics independent of this checkout's capacity report.

    Real workstation/source admission is covered by the dedicated capacity
    qualification tests. These Ticket 56 tests exercise domain normalization,
    deterministic planning, and durable route behavior, so provide only the
    admission result needed to reach those seams.
    """
    monkeypatch.setattr(
        search_module,
        "capacity_admission_for_plan",
        lambda **_kwargs: {
            "admitted": True,
            "status": "QUALIFIED",
            "warnings": [],
            "reasons": [],
        },
    )


def _inputs():
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-56", name="Ticket 56", revision=1, lifecycle_state="draft",
        resume_step="research", created_at=now, updated_at=now,
    )
    selection = ResearchDataSelection(
        selection_id="selection-56", project_id=project.id, project_revision=1,
        archive_id="archive", dataset_id="dataset", dataset_identity="d" * 64,
        symbol="SOLEUR", quote_asset="EUR", interval="1m", role="strict_replay",
        requested_start=datetime(2024, 1, 1, tzinfo=timezone.utc),
        requested_end=datetime(2024, 2, 1, tzinfo=timezone.utc),
        range_identity="r" * 64, partition_identities=[], analysis_readiness="ready",
        strict_replay_readiness="ready", blocking_reasons=[], findings=[], created_at=now,
    )
    review = build_review(ResearchConfigurationPreviewRequest(values={}), project_id=project.id, selection=selection)
    assert review.valid
    configuration = build_record(project, review, now=now)
    benchmark = ResearchBenchmarkSelection(
        selection_id="benchmark-56", project_id=project.id, project_revision=1,
        artifact_ids=["artifact-56"], created_at=now,
    )
    return project, selection, configuration, benchmark


def _complete_buy_and_hold_metrics(
    request: ResearchBenchmarkRequest,
) -> dict[str, object]:
    calibration_bars = int(
        benchmark_registry.normalize_parameters(
            request.kind, request.parameters
        )["calibration_bars"]
    )
    records = [
        {"close": 1, "open": 1, "high": 1, "low": 1, "volume": 1}
        for _ in range(calibration_bars + 2)
    ]
    return run_benchmark(
        request,
        records=records,
        base_spec={"initial_cash": float(request.allocation.quote)},
    )


def _persisted_client(tmp_path: Path) -> tuple[TestClient, dict[str, object], Path]:
    """Persist a complete ready project, then exercise it through HTTP."""
    project, selection, configuration, benchmark = _inputs()
    benchmark_request = ResearchBenchmarkRequest(
        kind="buy_and_hold",
        data_selection_id=selection.selection_id,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        configuration_identity=configuration.configuration_id,
        configuration_economic_identity=benchmark_registry.economic_configuration_identity(
            configuration.effective
        ),
        allocation={
            "quote": configuration.effective["initial_cash"],
            "quote_asset": selection.quote_asset,
        },
        starting_holdings={
            "base": 0,
            "quote": configuration.effective["initial_cash"],
            "quote_asset": selection.quote_asset,
            "bootstrap": configuration.effective.get("bootstrap", {}),
        },
        costs=configuration.effective.get("fees", {}),
        execution={
            "fill": configuration.effective.get("fill", {}),
            "slippage": configuration.effective.get("slippage", {}),
        },
        venue=configuration.effective.get("exchange_rules", {}),
        engine_identity=benchmark_registry.ENGINE_IDENTITY,
        build_identity=benchmark_registry.BUILD_IDENTITY,
        schema_identity=benchmark_registry.SCHEMA_IDENTITY,
        project_id=project.id,
    )
    benchmark_artifact = completed_artifact(
        benchmark_request,
        _complete_buy_and_hold_metrics(benchmark_request),
    )
    benchmark = benchmark.model_copy(
        update={"artifact_ids": [benchmark_artifact.artifact_id]}
    )
    project = project.model_copy(update={
        "references": project.references.model_copy(update={
            "data": selection.selection_id,
            "configuration": configuration.configuration_id,
            "benchmark": benchmark.selection_id,
        }),
        "revision": 4,
    })
    database = tmp_path / "studio.sqlite3"
    with SqliteStudioRunStore(database) as store:
        # Use the same atomic binding seam as the HTTP data workflow, then
        # persist the immutable configuration/benchmark records and final
        # project references for the search routes.
        initial = project.model_copy(update={
            "revision": 1,
            "references": project.references.model_copy(update={
                "data": None, "configuration": None, "benchmark": None
            }),
        })
        store.save_project(initial)
        data_bound = initial.model_copy(update={
            "revision": 2,
            "references": initial.references.model_copy(update={"data": selection.selection_id}),
        })
        store.bind_data_selection_atomic(selection, data_bound, expected_revision=1)
        store.save_configuration(configuration)
        store.save_benchmark_artifact(benchmark_artifact)
        store.save_benchmark_selection(benchmark)
        store.save_project(project)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app), project.model_dump(mode="json"), database


def test_selected_mode_is_one_identity_matching_trial():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark,
        ResearchSearchRequest(expected_revision=1, execution_mode="selected_configuration"),
    )
    assert preview.valid
    assert preview.generated_trial_count == 1
    assert trials[0].configuration_identity == configuration.configuration_id
    assert trials[0].status == "PENDING"


def test_parameter_search_is_deterministic_and_bounded():
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[16, 8, 12])],
        trial_budget=2,
        seed=7,
    )
    first, first_trials = build_search_plan(project, selection, configuration, benchmark, request)
    second, second_trials = build_search_plan(project, selection, configuration, benchmark, request)
    assert first.valid and second.valid
    assert first.family_identity == second.family_identity
    assert [trial.parameters for trial in first_trials] == [trial.parameters for trial in second_trials]
    assert first.raw_combination_count == 3
    assert first.generated_trial_count == 2
    assert first.engine_identity == search_module.SEARCH_ENGINE_IDENTITY
    assert first.build_identity == search_module.SEARCH_BUILD_IDENTITY


def test_engine_identity_changes_search_family_identity(monkeypatch):
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[8, 12])],
        trial_budget=2,
        seed=7,
    )
    first, _ = build_search_plan(project, selection, configuration, benchmark, request)
    monkeypatch.setattr(search_module, "SEARCH_ENGINE_IDENTITY", "gridlab-engine/1.0.1")
    second, _ = build_search_plan(project, selection, configuration, benchmark, request)
    assert first.family_identity != second.family_identity
    assert second.engine_identity == "gridlab-engine/1.0.1"


def test_fixed_and_invalid_domains_fail_before_execution():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark,
        ResearchSearchRequest(
            expected_revision=1, execution_mode="parameter_search",
            domains=[ResearchSearchDomain(path="grid.adaptation_mode", values=["fixed"])],
        ),
    )
    assert not preview.valid
    assert any("fixed" in error or "unsupported" in error for error in preview.errors)
    assert trials == [] or all(trial.status != "COMPLETED" for trial in trials)


def test_numeric_range_domain_is_normalized():
    field = ResearchConfigurationField(
        path="grid.levels", canonical_path="grid.levels", name="levels",
        canonical_name="grid.levels", group="Core grid", purpose="levels",
        unit="levels", legal_range="2–500", default_source="test",
        default_version="test", search_eligible=True,
    )
    normalized = normalize_domain(
        ResearchSearchDomain(path="grid.levels", start=8, stop=16, step=4), field=field
    )
    assert normalized.values == [8, 12, 16]


def test_mixed_discrete_and_numeric_domain_definitions_fail():
    field = ResearchConfigurationField(
        path="grid.levels", canonical_path="grid.levels", name="levels",
        canonical_name="grid.levels", group="Core grid", purpose="levels",
        unit="levels", legal_range="2–500", default_source="test",
        default_version="test", search_eligible=True,
    )
    with pytest.raises(ValueError, match="cannot combine discrete values"):
        normalize_domain(
            ResearchSearchDomain(path="grid.levels", values=[8, 12], start=8, stop=16),
            field=field,
        )


def test_duplicate_configuration_identities_are_reported_before_execution():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark,
        ResearchSearchRequest(
            expected_revision=1,
            execution_mode="parameter_search",
            domains=[ResearchSearchDomain(path="grid.levels", values=[8, 8.0])],
        ),
    )
    assert not preview.valid
    assert any("duplicate values" in error for error in preview.errors)
    assert [trial.status for trial in trials] == ["PENDING"]


def test_store_is_not_needed_for_plan_errors():
    project, selection, configuration, benchmark = _inputs()
    preview, _ = build_search_plan(
        project, selection, configuration, benchmark,
        ResearchSearchRequest(expected_revision=1, execution_mode="parameter_search", domains=[]),
    )
    assert not preview.valid
    assert "requires at least one" in " ".join(preview.errors)


def test_search_preview_start_get_cancel_and_reattach_are_project_scoped(
    tmp_path: Path, monkeypatch
):
    client, project, database = _persisted_client(tmp_path)

    class NoopThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(app_module.threading, "Thread", NoopThread)
    request = {
        "expected_revision": project["revision"],
        "execution_mode": "selected_configuration",
        "domains": [],
        "trial_budget": 1,
        "seed": 7,
    }
    try:
        preview = client.post(
            f"/api/studio/research/projects/{project['id']}/search/preview",
            json=request,
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["valid"] is True

        started = client.post(
            f"/api/studio/research/projects/{project['id']}/search/jobs",
            json=request,
        )
        assert started.status_code == 202, started.text
        job = started.json()
        assert job["status"] == "QUEUED"
        assert job["project_id"] == project["id"]
        assert job["identity"]["family"] != job["id"]
        with SqliteStudioRunStore(database) as store:
            bound_project = store.get_project(project["id"])
            assert bound_project is not None
            assert bound_project.references.search == job["id"]
            referenced_job = store.get_research_search_job(
                bound_project.references.search
            )
            assert referenced_job is not None
            assert referenced_job.id == job["id"]
            assert referenced_job.identity.family == job["identity"]["family"]

        candidates = client.get(
            f"/api/studio/research/projects/{project['id']}/candidates"
        )
        assert candidates.status_code == 200, candidates.text
        assert candidates.json()["search_family_identity"] == job["identity"]["family"]

        ticket16 = client.post(
            f"/api/studio/research/projects/{project['id']}/search/jobs/"
            f"{job['id']}/trials/0/ticket16-job"
        )
        assert ticket16.status_code == 409
        assert ticket16.json()["detail"] == (
            "A completed Search job and strict development selection are required."
        )

        listed = client.get(
            f"/api/studio/research/projects/{project['id']}/search/jobs"
        )
        assert listed.status_code == 200
        assert listed.json()[0]["id"] == job["id"]

        # A new client/store can reattach to the durable job after a refresh.
        app.dependency_overrides.clear()
        def override_store():
            with SqliteStudioRunStore(database) as store:
                yield store

        app.dependency_overrides[studio_run_store] = override_store
        reattached = TestClient(app)
        try:
            fetched = reattached.get(
                f"/api/studio/research/projects/{project['id']}/search/jobs/{job['id']}"
            )
            assert fetched.status_code == 200
            assert fetched.json()["checkpoint"] is None
            cancelled = reattached.post(
                f"/api/studio/research/projects/{project['id']}/search/jobs/{job['id']}/cancel"
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "CANCELLED"
        finally:
            app.dependency_overrides.clear()
    finally:
        app.dependency_overrides.clear()
