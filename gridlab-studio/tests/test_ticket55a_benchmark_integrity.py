from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend import app
from backend import benchmark_registry
from backend.benchmark_registry import (
    benchmark_identity,
    compare_artifacts,
    completed_artifact,
    normalize_parameters,
    run_benchmark,
)
from backend.schemas import (
    ResearchBenchmarkBindRequest,
    ResearchBenchmarkChoice,
    ResearchBenchmarkJob,
    ResearchBenchmarkSelection,
    ResearchProject,
    ResearchProjectReferences,
)
from backend.studio_runs import SqliteStudioRunStore


def _project(project_id: str = "project-a", *, references=None) -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id=project_id,
        name="Benchmark project",
        revision=1,
        lifecycle_state="draft",
        resume_step="research",
        created_at=now,
        updated_at=now,
        references=references or ResearchProjectReferences(),
    )


def _request(**overrides):
    payload = {
        "kind": "buy_and_hold",
        "data_selection_id": "selection-a",
        "dataset_identity": "dataset-a",
        "range_identity": "range-a",
        "configuration_identity": "config-a",
        "allocation": {"quote": 250, "quote_asset": "USDT"},
        "starting_holdings": {"base": 0, "quote": 250},
        "costs": {"maker": 0.0002, "taker": 0.001},
        "execution": {
            "fill": {"mode": "conservative"},
            "slippage": {"spread_frac": 0.0, "impact_frac": 0.0005},
        },
        "venue": {"enabled": False},
        "engine_identity": "engine-v1",
        "build_identity": "build-a",
        "schema_identity": "schema-a",
        "project_id": "project-a",
    }
    payload.update(overrides)
    from backend.schemas import ResearchBenchmarkRequest

    return ResearchBenchmarkRequest.model_validate(payload)


def test_active_catalogue_does_not_inject_global_historical_artifact(tmp_path):
    project = _project()
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(project)
        catalogue = app.get_research_benchmark_catalogue(project.id, store)

    assert catalogue.artifacts == []
    assert catalogue.historical_artifacts == []


def test_benchmark_binding_rejects_foreign_data_and_configuration(tmp_path, monkeypatch):
    project = _project(
        references=ResearchProjectReferences(data="data-a", configuration="config-a")
    )
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(project)
        monkeypatch.setattr(
            store,
            "get_data_selection",
            lambda _id: SimpleNamespace(
                selection_id="selection-a",
                project_id="other-project",
                dataset_identity="dataset-a",
                range_identity="range-a",
                quote_asset="USDT",
            ),
        )
        monkeypatch.setattr(
            store,
            "get_configuration",
            lambda _id: SimpleNamespace(
                configuration_id="config-a",
                project_id="other-project",
                effective={"initial_cash": 250, "fees": {}},
            ),
        )

        with pytest.raises(Exception, match="does not belong to this project"):
            app.bind_research_benchmarks(
                project.id,
                ResearchBenchmarkBindRequest(
                    expected_revision=1,
                    benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
                ),
                store,
            )


def test_benchmark_request_seals_bootstrap_policy_in_starting_holdings(tmp_path, monkeypatch):
    project = _project(
        references=ResearchProjectReferences(data="data-a", configuration="config-a")
    )
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(project)
        monkeypatch.setattr(
            store,
            "get_data_selection",
            lambda _id: SimpleNamespace(
                selection_id="selection-a",
                project_id=project.id,
                dataset_identity="dataset-a",
                range_identity="range-a",
                quote_asset="USDT",
            ),
        )
        monkeypatch.setattr(
            store,
            "get_configuration",
            lambda _id: SimpleNamespace(
                configuration_id="config-a",
                project_id=project.id,
                effective={
                    "initial_cash": 250,
                    "fees": {"maker": 0.0002, "taker": 0.001},
                    "bootstrap": {"base_fraction": 0.5, "side": "LONG"},
                },
            ),
        )
        monkeypatch.setattr(app, "_execute_benchmark_job", lambda *_: None)
        response = app.bind_research_benchmarks(
            project.id,
            ResearchBenchmarkBindRequest(
                expected_revision=1,
                benchmarks=[ResearchBenchmarkChoice(kind="buy_and_hold")],
            ),
            store,
        )

    assert response.jobs[0].request.starting_holdings["bootstrap"] == {
        "base_fraction": 0.5,
        "side": "LONG",
    }


def test_buy_and_hold_applies_declared_taker_fee_and_acquisition_slippage():
    records = [
        {
            "timestamp": datetime(2024, 1, 1, minute=index, tzinfo=timezone.utc).isoformat(),
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1,
        }
        for index, close in enumerate((90.0, 95.0, 100.0, 110.0))
    ]
    request = _request(
        parameters=normalize_parameters("buy_and_hold", {"calibration_bars": 2}),
        allocation={"quote": 1_000, "quote_asset": "USDT"},
        starting_holdings={"base": 0, "quote": 1_000},
        costs={"maker": 0.0002, "taker": 0.01},
        execution={
            "fill": {"mode": "conservative"},
            "slippage": {"spread_frac": 0.01, "impact_frac": 0.02},
        },
    )

    result = run_benchmark(request, records=records, base_spec={"initial_cash": 1_000})

    expected_quantity = (
        Decimal("1000") * (Decimal("1") - Decimal("0.01"))
        / (Decimal("100") * (Decimal("1") + Decimal("0.03")))
    )
    assert result["acquisition_price"] == Decimal("103.00")
    expected_terminal_price = Decimal("110") * (Decimal("1") - Decimal("0.03"))
    expected_gross_proceeds = expected_quantity * expected_terminal_price
    expected_terminal_fee = expected_gross_proceeds * Decimal("0.01")
    assert result["terminal_disposal_price"] == expected_terminal_price
    assert result["terminal_disposal_fee_quote"] == expected_terminal_fee
    assert result["final_equity"] == expected_gross_proceeds - expected_terminal_fee
    assert result["fees_paid"] == Decimal("10") + expected_terminal_fee


def test_legacy_benchmark_passes_past_only_calibration_to_indicator_warmup(monkeypatch):
    captured = []

    def capture(spec, *, include_trades):
        captured.append(spec)
        return {
            "metrics": {"total_return": 0.0, "max_drawdown": 0.0},
            "final_equity": 250.0,
            "fees_paid": 0.0,
            "equity_curve": [],
            "trades": [],
        }

    monkeypatch.setattr(benchmark_registry, "run_backtest", capture)
    records = [
        {
            "timestamp": datetime(2024, 1, 1, minute=index, tzinfo=timezone.utc).isoformat(),
            "open": 100 + index,
            "high": 101 + index,
            "low": 99 + index,
            "close": 100 + index,
            "volume": 1,
        }
        for index in range(5)
    ]
    request = _request(
        kind="legacy_price_drift",
        parameters=normalize_parameters(
            "legacy_price_drift", {"calibration_bars": 3, "lookback": 3}
        ),
    )

    run_benchmark(
        request,
        records=records,
        base_spec={
            "symbol": "BTCUSDT",
            "initial_cash": 250,
            "grid": {"levels": 5, "spacing": "arithmetic"},
        },
    )

    assert len(captured) == 1
    assert len(captured[0]["data"]["calibration_records"]) == 3
    assert len(captured[0]["data"]["records"]) == 2


def test_comparison_is_not_comparable_when_selected_artifact_is_pending(tmp_path):
    project = _project(
        references=ResearchProjectReferences(benchmark="selection-a")
    )
    completed = completed_artifact(_request(), {"total_return": 0.1})
    pending_request = _request(kind="fixed_grid", parameters=normalize_parameters("fixed_grid", {}))
    pending = ResearchBenchmarkJob(
        id="job-pending",
        status="QUEUED",
        created_at=project.created_at,
        updated_at=project.updated_at,
        progress=0,
        phase="QUEUED",
        request=pending_request,
        identity=benchmark_identity(pending_request),
    )
    selection = ResearchBenchmarkSelection(
        selection_id="selection-a",
        project_id=project.id,
        project_revision=1,
        artifact_ids=[completed.artifact_id, pending.identity.cache_key],
        created_at=project.created_at,
    )
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(project)
        store.save_benchmark_selection(selection)
        store.save_benchmark_artifact(completed)
        store.save_benchmark_job(pending)
        comparison = app.compare_research_benchmarks(project.id, store)

    assert comparison["comparable"] is False
    assert "availability" in comparison["mismatches"]
    assert "lifecycle" in comparison["mismatches"]
    empty_comparison = compare_artifacts(
        [], required_artifact_ids=[pending.identity.cache_key], jobs=[pending]
    )
    assert empty_comparison["comparable"] is False
    assert "no_artifacts" in empty_comparison["mismatches"]["availability"]
    assert "lifecycle" in empty_comparison["mismatches"]


def test_benchmark_job_routes_enforce_project_scope(tmp_path):
    project_a = _project("project-a")
    project_b = _project("project-b")
    request = _request(project_id=project_a.id)
    job = ResearchBenchmarkJob(
        id="job-a",
        status="QUEUED",
        created_at=project_a.created_at,
        updated_at=project_a.updated_at,
        progress=0,
        phase="QUEUED",
        request=request,
        identity=benchmark_identity(request),
    )
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(project_a)
        store.save_project(project_b)
        store.save_benchmark_job(job)

        assert app.list_research_benchmark_jobs(store=store, project_id=project_b.id) == []
        with pytest.raises(Exception, match="not found"):
            app.get_research_benchmark_job(job.id, store=store, project_id=project_b.id)
        with pytest.raises(Exception, match="not found"):
            app.cancel_research_benchmark_job(job.id, store=store, project_id=project_b.id)
