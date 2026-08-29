from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from backend import app
from backend import benchmark_registry
from backend.benchmark_registry import (
    benchmark_identity,
    compare_artifacts,
    completed_artifact,
    historical_artifact,
    run_benchmark,
)
from backend.research_configurations import build_record, build_review
from backend.schemas import (
    ResearchBenchmarkBindRequest,
    ResearchBenchmarkChoice,
    ResearchBenchmarkJob,
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchConfigurationPreviewRequest,
    ResearchDataSelection,
    ResearchProject,
    ResearchProjectReferences,
    ResearchSearchRequest,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


def _request(**overrides) -> ResearchBenchmarkRequest:
    payload = {
        "kind": "buy_and_hold",
        "parameters": {"calibration_bars": 2},
        "data_selection_id": "selection-a",
        "dataset_identity": "dataset-a",
        "range_identity": "range-a",
        "configuration_identity": "config-a",
        "allocation": {"quote": 1_000, "quote_asset": "USDT"},
        "starting_holdings": {"base": 0, "quote": 1_000, "quote_asset": "USDT"},
        "costs": {"maker": 0.0002, "taker": 0.01},
        "execution": {
            "fill": {"mode": "conservative"},
            "slippage": {"acquisition_frac": 0.03, "disposal_frac": 0.04},
        },
        "venue": {"name": "binance", "rules_identity": "venue-v1"},
        "engine_identity": "engine-v1",
        "build_identity": "build-a",
        "schema_identity": "schema-a",
        "project_id": "project-a",
    }
    payload.update(overrides)
    return ResearchBenchmarkRequest.model_validate(payload)


def _records(*closes: float) -> list[dict[str, object]]:
    return [
        {
            "timestamp": (
                datetime(2024, 1, 1, tzinfo=timezone.utc)
                + timedelta(minutes=index)
            ).isoformat(),
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1,
        }
        for index, close in enumerate(closes)
    ]


def _complete_buy_and_hold_metrics(
    request: ResearchBenchmarkRequest,
) -> dict[str, object]:
    calibration_bars = int(
        benchmark_registry.normalize_parameters(
            request.kind, request.parameters
        )["calibration_bars"]
    )
    return run_benchmark(
        request,
        records=_records(*([1.0] * (calibration_bars + 2))),
        base_spec={"initial_cash": float(request.allocation.quote)},
    )


def _project(project_id: str) -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id=project_id,
        name=f"Project {project_id}",
        revision=1,
        lifecycle_state="draft",
        resume_step="research",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(
            data=f"data-{project_id}", configuration=f"config-{project_id}"
        ),
    )


def test_buy_and_hold_accounts_acquisition_and_terminal_disposal_exactly():
    request = _request(
        costs={"taker": 0.01, "acquisition_fee_rate": 0.01, "disposal_fee_rate": 0.02}
    )
    result = run_benchmark(
        request,
        records=_records(50, 75, 100, 200),
        base_spec={"initial_cash": 1_000},
    )

    acquisition_price = Decimal("100") * (Decimal("1") + Decimal("0.03"))
    purchased_base = (Decimal("1000") * (Decimal("1") - Decimal("0.01"))) / acquisition_price
    terminal_price = Decimal("200") * (Decimal("1") - Decimal("0.04"))
    gross_proceeds = purchased_base * terminal_price
    terminal_fee = gross_proceeds * Decimal("0.02")
    expected_final_equity = gross_proceeds - terminal_fee

    assert result["acquisition_price"] == acquisition_price
    assert result["terminal_disposal_price"] == terminal_price
    assert result["base_holdings"] == purchased_base
    assert result["acquisition_fee_quote"] == Decimal("10")
    assert result["terminal_disposal_gross_quote_proceeds"] == gross_proceeds
    assert result["terminal_disposal_fee_quote"] == terminal_fee
    assert result["terminal_disposal_quote_proceeds"] == expected_final_equity
    assert result["final_base_holdings"] == Decimal("0")
    assert result["final_quote_holdings"] == expected_final_equity
    assert result["final_equity"] == expected_final_equity
    assert result["fees_paid"] == Decimal("10") + terminal_fee


@pytest.mark.parametrize(
    ("costs", "slippage"),
    [
        ({"taker": 0.0}, {"acquisition_frac": 0.0, "disposal_frac": 0.0}),
        ({"taker": 0.01}, {"acquisition_frac": 0.03, "disposal_frac": 0.04}),
    ],
)
def test_buy_and_hold_zero_and_nonzero_costs_change_final_equity(costs, slippage):
    request = _request(
        costs=costs,
        execution={"slippage": slippage},
    )
    result = run_benchmark(
        request,
        records=_records(50, 75, 100, 200),
        base_spec={"initial_cash": 1_000},
    )
    fee = Decimal(str(costs["taker"]))
    acquisition = Decimal("100") * (
        Decimal("1") + Decimal(str(slippage["acquisition_frac"]))
    )
    quantity = Decimal("1000") * (Decimal("1") - fee) / acquisition
    terminal = Decimal("200") * (
        Decimal("1") - Decimal(str(slippage["disposal_frac"]))
    )
    expected = quantity * terminal * (Decimal("1") - fee)
    assert result["final_equity"] == expected


def test_buy_and_hold_values_nonzero_starting_base_in_return_denominator():
    request = _request(
        allocation={
            "quote": Decimal("1000"),
            "base": Decimal("2"),
            "quote_asset": "USDT",
        },
        starting_holdings={
            "base": Decimal("2"),
            "quote": Decimal("1000"),
            "quote_asset": "USDT",
        },
        costs={"taker": Decimal("0")},
        execution={"slippage": {}},
    )
    result = run_benchmark(
        request,
        records=_records(50, 75, 100, 200),
        base_spec={"initial_cash": 1_000},
    )
    assert result["final_equity"] == Decimal("2400")
    assert result["total_return"] == Decimal("1")


@pytest.mark.parametrize(
    "change",
    [
        {"costs": {"taker": 0.002}},
        {"execution": {"fill": {"mode": "aggressive"}}},
        {"venue": {"name": "binance", "rules_identity": "venue-v2"}},
        {"dataset_identity": "dataset-b"},
        {"range_identity": "range-b"},
        {"starting_holdings": {"base": 1, "quote": 999, "quote_asset": "USDT"}},
        {"configuration_economic_identity": "different-economic-config"},
        {"engine_identity": "engine-v2"},
        {"build_identity": "build-b"},
        {"schema_identity": "schema-b"},
    ],
)
def test_each_material_benchmark_dimension_is_a_cache_miss(change):
    baseline = benchmark_identity(_request())
    changed = benchmark_identity(_request(**change))
    assert changed.cache_key != baseline.cache_key


def test_project_and_presentation_metadata_do_not_change_economic_identity():
    baseline = benchmark_identity(_request())
    same_economics = benchmark_identity(
        _request(
            project_id="project-b",
            project_revision=99,
            presentation={"card": "expanded"},
        )
    )
    assert same_economics.cache_key == baseline.cache_key


def test_active_identical_job_is_never_reused_across_projects(tmp_path, monkeypatch):
    project_a = _project("a")
    project_b = _project("b")

    def data_selection(selection_id):
        project_id = "a" if selection_id == "data-a" else "b"
        return type(
            "Selection",
            (),
            {
                "selection_id": f"selection-{project_id}",
                "project_id": project_id,
                "dataset_identity": "dataset-a",
                "range_identity": "range-a",
                "quote_asset": "USDT",
            },
        )()

    def configuration(configuration_id):
        project_id = "a" if configuration_id == "config-a" else "b"
        return type(
            "Configuration",
            (),
            {
                "configuration_id": f"config-{project_id}",
                "project_id": project_id,
                "effective": {"initial_cash": 1_000, "fees": {"taker": 0.01}},
            },
        )()

    monkeypatch.setattr(app, "_execute_benchmark_job", lambda *_: None)
    database = tmp_path / "studio.sqlite"
    with SqliteStudioRunStore(database) as store:
        store.save_project(project_a)
        store.save_project(project_b)
        monkeypatch.setattr(store, "get_data_selection", data_selection)
        monkeypatch.setattr(store, "get_configuration", configuration)

        first = app.bind_research_benchmarks(
            project_a.id,
            ResearchBenchmarkBindRequest(
                expected_revision=1,
                benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
            ),
            store,
        )
        second = app.bind_research_benchmarks(
            project_b.id,
            ResearchBenchmarkBindRequest(
                expected_revision=1,
                benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
            ),
            store,
        )

    assert first.jobs[0].status == "QUEUED"
    assert second.jobs[0].status == "QUEUED"
    assert second.jobs[0].id != first.jobs[0].id
    assert second.jobs[0].request.project_id == project_b.id


def test_completed_artifact_reuse_is_project_bound_and_job_access_is_scoped(
    tmp_path, monkeypatch
):
    project_a = _project("a")
    project_b = _project("b")
    effective = {
        "initial_cash": 1_000,
        "fees": {"taker": 0.01},
        "fill": {"mode": "conservative"},
        "slippage": {"acquisition_frac": 0.0, "disposal_frac": 0.0},
        "exchange_rules": {"rules_identity": "venue-v1"},
    }

    def data_selection(selection_id):
        project_id = "a" if selection_id == "data-a" else "b"
        return type(
            "Selection",
            (),
            {
                "selection_id": f"selection-{project_id}",
                "project_id": project_id,
                "dataset_identity": "dataset-shared",
                "range_identity": "range-shared",
                "quote_asset": "USDT",
            },
        )()

    def configuration(configuration_id):
        project_id = "a" if configuration_id == "config-a" else "b"
        return type(
            "Configuration",
            (),
            {
                "configuration_id": configuration_id,
                "project_id": project_id,
                "effective": effective,
            },
        )()

    executions = []
    monkeypatch.setattr(
        app, "_execute_benchmark_job", lambda job_id, *_: executions.append(job_id)
    )
    database = tmp_path / "completed-reuse.sqlite"
    project_a = project_a.model_copy(
        update={
            "references": ResearchProjectReferences(
                data="data-a", configuration="config-a"
            )
        }
    )
    project_b = project_b.model_copy(
        update={
            "references": ResearchProjectReferences(
                data="data-b", configuration="config-b"
            )
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project_a)
        store.save_project(project_b)
        monkeypatch.setattr(store, "get_data_selection", data_selection)
        monkeypatch.setattr(store, "get_configuration", configuration)
        first = app.bind_research_benchmarks(
            project_a.id,
            ResearchBenchmarkBindRequest(
                expected_revision=1,
                benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
            ),
            store,
        )
        completed = completed_artifact(
            first.jobs[0].request,
            _complete_buy_and_hold_metrics(first.jobs[0].request),
        )
        store.save_benchmark_artifact(completed)
        second = app.bind_research_benchmarks(
            project_b.id,
            ResearchBenchmarkBindRequest(
                expected_revision=1,
                benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
            ),
            store,
        )

        assert second.jobs[0].status == "COMPLETED"
        assert second.jobs[0].cache_hit is True
        assert second.jobs[0].request.project_id == project_b.id
        assert second.jobs[0].artifact is not None
        assert second.jobs[0].artifact.identity.cache_key == completed.identity.cache_key
        assert second.selection.project_id == project_b.id
        assert second.selection.selection_id != first.selection.selection_id
        assert executions == [first.jobs[0].id]

        jobs_a = app.list_research_benchmark_jobs(store, project_id=project_a.id)
        jobs_b = app.list_research_benchmark_jobs(store, project_id=project_b.id)
        assert [job.id for job in jobs_a] == [first.jobs[0].id]
        assert [job.id for job in jobs_b] == [second.jobs[0].id]
        with pytest.raises(Exception, match="not found"):
            app.get_research_benchmark_job(second.jobs[0].id, store, project_id=project_a.id)
        with pytest.raises(Exception, match="not found"):
            app.cancel_research_benchmark_job(second.jobs[0].id, store, project_id=project_a.id)


def _ready_search_fixture(tmp_path):
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-admission",
        name="Admission project",
        revision=1,
        lifecycle_state="draft",
        resume_step="research",
        created_at=now,
        updated_at=now,
    )
    selection = ResearchDataSelection(
        selection_id="selection-admission",
        project_id=project.id,
        project_revision=1,
        archive_id="archive",
        dataset_id="dataset",
        dataset_identity="dataset-a",
        symbol="SOLEUR",
        quote_asset="EUR",
        interval="1m",
        role="strict_replay",
        requested_start=datetime(2024, 1, 1, tzinfo=timezone.utc),
        requested_end=datetime(2024, 2, 1, tzinfo=timezone.utc),
        range_identity="range-a",
        partition_identities=[],
        analysis_readiness="ready",
        strict_replay_readiness="ready",
        blocking_reasons=[],
        findings=[],
        created_at=now,
    )
    review = build_review(
        ResearchConfigurationPreviewRequest(values={}),
        project_id=project.id,
        selection=selection,
    )
    assert review.valid
    configuration = build_record(project, review, now=now)
    request = ResearchBenchmarkRequest(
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
    artifact = completed_artifact(
        request, _complete_buy_and_hold_metrics(request)
    )
    selection_record = ResearchBenchmarkSelection(
        selection_id="benchmark-admission",
        project_id=project.id,
        project_revision=1,
        artifact_ids=[artifact.artifact_id],
        created_at=now,
    )
    project = project.model_copy(
        update={
            "references": ResearchProjectReferences(
                data=selection.selection_id,
                configuration=configuration.configuration_id,
                benchmark=selection_record.selection_id,
            )
        }
    )
    return project, selection, configuration, request, artifact, selection_record


@pytest.mark.parametrize(
    "state",
    [
        "missing",
        "pending",
        "failed",
        "cancelled",
        "ineligible",
        "incomplete",
        "unverified",
        "incompatible",
    ],
)
def test_search_preview_and_start_fail_closed_for_each_non_comparable_benchmark(
    tmp_path, monkeypatch, state
):
    project, data, configuration, request, artifact, selection = _ready_search_fixture(tmp_path)
    if state == "missing":
        selection = selection.model_copy(update={"artifact_ids": ["missing-benchmark"]})
    elif state == "ineligible":
        artifact = artifact.model_copy(update={"eligible_for_comparison": False})
    elif state == "incomplete":
        artifact = completed_artifact(request, {"total_return": 0.0, "final_equity": 250.0})
    elif state == "unverified":
        artifact = historical_artifact(request, {"total_return": 0.0})
        selection = selection.model_copy(update={"artifact_ids": [artifact.artifact_id]})
    elif state == "incompatible":
        artifact = completed_artifact(
            request.model_copy(update={"dataset_identity": "foreign-dataset"}),
            {"total_return": 0.0},
        )
        selection = selection.model_copy(update={"artifact_ids": [artifact.artifact_id]})

    job = None
    if state in {"pending", "failed", "cancelled"}:
        job = ResearchBenchmarkJob(
            id=f"job-{state}",
            status={"pending": "QUEUED", "failed": "FAILED", "cancelled": "CANCELLED"}[state],
            created_at=project.created_at,
            updated_at=project.updated_at,
            progress=0,
            phase=state.upper(),
            request=request,
            identity=benchmark_identity(request),
        )
        selection = selection.model_copy(update={"artifact_ids": [job.identity.cache_key]})

    database = tmp_path / f"{state}.sqlite"
    with SqliteStudioRunStore(database) as store:
        initial = project.model_copy(
            update={
                "revision": 1,
                "references": ResearchProjectReferences(),
            }
        )
        store.save_project(initial)
        data_bound = initial.model_copy(
            update={
                "revision": 2,
                "references": ResearchProjectReferences(data=data.selection_id),
            }
        )
        store.bind_data_selection_atomic(data, data_bound, expected_revision=1)
        store.save_configuration(configuration)
        store.save_benchmark_selection(selection)
        store.save_project(project)
        if state not in {"missing", "pending", "failed", "cancelled"}:
            store.save_benchmark_artifact(artifact)
        if job is not None:
            store.save_benchmark_job(job)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.app.dependency_overrides[studio_run_store] = override_store
    client = TestClient(app.app)
    body = {"expected_revision": 1, "execution_mode": "selected_configuration", "domains": []}
    try:
        preview = client.post(
            f"/api/studio/research/projects/{project.id}/search/preview", json=body
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["valid"] is False
        errors = " ".join(preview.json()["errors"])
        assert "benchmark" in errors
        if state == "unverified":
            assert "provenance is unverified" in errors

        monkeypatch.setattr(app, "_execute_research_search_job", lambda *_: None)
        started = client.post(
            f"/api/studio/research/projects/{project.id}/search/jobs", json=body
        )
        assert started.status_code == 400, started.text
        assert "benchmark" in started.text
    finally:
        app.app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("execution_mode", "domains", "trial_budget"),
    [
        ("selected_configuration", [], 1),
        ("parameter_search", [{"path": "grid.levels", "values": [8, 12]}], 2),
    ],
)
def test_completed_compatible_benchmark_admits_both_search_modes(
    tmp_path, monkeypatch, execution_mode, domains, trial_budget
):
    project, data, configuration, request, artifact, selection = _ready_search_fixture(tmp_path)
    database = tmp_path / "valid.sqlite"
    with SqliteStudioRunStore(database) as store:
        initial = project.model_copy(
            update={
                "revision": 1,
                "references": ResearchProjectReferences(),
            }
        )
        store.save_project(initial)
        data_bound = initial.model_copy(
            update={
                "revision": 2,
                "references": ResearchProjectReferences(data=data.selection_id),
            }
        )
        store.bind_data_selection_atomic(data, data_bound, expected_revision=1)
        store.save_configuration(configuration)
        store.save_benchmark_selection(selection)
        store.save_benchmark_artifact(artifact)
        store.save_project(project)

        from backend.research_search_service import research_search_service

        body = ResearchSearchRequest(
            expected_revision=1,
            execution_mode=execution_mode,
            domains=domains,
            trial_budget=trial_budget,
        )
        preview = research_search_service.preview(
            project.id,
            body,
            store,
        )
        assert preview.valid is True

        class NoopThread:
            def __init__(self, **_kwargs):
                pass

            def start(self):
                pass

        monkeypatch.setattr(app.threading, "Thread", NoopThread)
        started = app.create_research_search_job(project.id, body, store)

    assert started.status == "QUEUED"
    assert started.request.execution_mode == execution_mode


def test_benchmark_decimal_round_trip_preserves_source_text(tmp_path):
    request = _request(
        allocation={"quote": Decimal("0.1"), "quote_asset": "USDT"},
        starting_holdings={
            "base": Decimal("0"),
            "quote": Decimal("0.1"),
            "quote_asset": "USDT",
        },
    )
    api_json = request.model_dump_json()
    restored = ResearchBenchmarkRequest.model_validate_json(api_json)
    assert '"quote":0.1' in api_json
    assert restored.allocation.quote == Decimal("0.1")
    assert isinstance(restored.allocation.quote, Decimal)
    assert "0.10000000000000001" not in api_json

    artifact = completed_artifact(request, _complete_buy_and_hold_metrics(request))
    with SqliteStudioRunStore(tmp_path / "exact-decimal.sqlite") as store:
        store.save_benchmark_artifact(artifact)
        persisted = store._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_artifacts"
        ).fetchone()[0]
        round_tripped = store.get_benchmark_artifact(artifact.artifact_id)
    assert '"quote":"0.1"' in persisted
    assert "0.10000000000000001" not in persisted
    assert round_tripped is not None
    assert round_tripped.request is not None
    assert round_tripped.request.allocation.quote == Decimal("0.1")


def test_complete_shaped_contradictory_buy_and_hold_evidence_is_ineligible():
    request = _request()
    contradictory = completed_artifact(
        request,
        _complete_buy_and_hold_metrics(
            request.model_copy(
                update={
                    "costs": {"taker": Decimal("0.001")},
                    "execution": {"slippage": {}},
                }
            )
        ),
    )
    assert contradictory.provenance.computed is False
    assert contradictory.eligible_for_comparison is False
    assert any(
        "sealed" in reason or "contradict" in reason
        for reason in contradictory.provenance.unverified_sections
    )


def test_buy_and_hold_drawdown_must_reconcile_to_equity_curve():
    request = _request()
    metrics = _complete_buy_and_hold_metrics(request)
    metrics["equity_curve"] = [Decimal("2000"), metrics["final_equity"]]
    artifact = completed_artifact(request, metrics)
    assert artifact.provenance.computed is False
    assert any(
        "drawdown" in reason
        for reason in artifact.provenance.unverified_sections
    )


def test_buy_and_hold_and_fixed_grid_share_comparable_economic_dimensions():
    buy_request = _request(execution={"slippage": {"acquisition_frac": 0.0, "disposal_frac": 0.0}})
    grid_request = buy_request.model_copy(update={"kind": "fixed_grid", "parameters": {"calibration_bars": 2}})
    buy = completed_artifact(buy_request, _complete_buy_and_hold_metrics(buy_request))
    grid = completed_artifact(grid_request, {
        "total_return": Decimal("0"), "final_equity": Decimal("1000"),
        "max_drawdown": Decimal("0"), "fees_paid": Decimal("0"),
        "equity_curve": [Decimal("1000")],
    })
    selection = ResearchBenchmarkSelection(
        selection_id="multi-kind", project_id=buy_request.project_id,
        project_revision=1, artifact_ids=[buy.artifact_id, grid.artifact_id],
        created_at=datetime.now(timezone.utc),
    )
    assert compare_artifacts([buy, grid], required_artifact_ids=selection.artifact_ids)["comparable"]
    assert benchmark_registry.benchmark_selection_admission_errors(
        selection, artifacts=[buy, grid], jobs=[], expected={
            "dataset_identity": buy_request.dataset_identity,
            "range_identity": buy_request.range_identity,
            "configuration_economic_identity": buy_request.configuration_economic_identity,
            "allocation": buy_request.allocation,
            "starting_holdings": buy_request.starting_holdings,
            "costs": buy_request.costs,
            "execution": buy_request.execution,
            "venue": buy_request.venue,
            "engine_identity": buy_request.engine_identity,
            "build_identity": buy_request.build_identity,
            "schema_identity": buy_request.schema_identity,
        }
    ) == []
