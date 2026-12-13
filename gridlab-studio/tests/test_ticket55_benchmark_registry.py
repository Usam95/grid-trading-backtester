from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
from types import SimpleNamespace

import pytest

from backend import app
from backend import benchmark_registry
from backend.benchmark_registry import (
    audited_legacy_drift_artifact,
    benchmark_identity,
    compare_artifacts,
    completed_artifact,
    historical_artifact,
    normalize_parameters,
    run_benchmark,
)
from backend.schemas import (
    ResearchBenchmarkBindRequest,
    ResearchBenchmarkChoice,
    ResearchBenchmarkJob,
    ResearchBenchmarkRequest,
    ResearchProject,
    ResearchProjectReferences,
)
from backend.studio_runs import SqliteStudioRunStore


def request(**overrides) -> ResearchBenchmarkRequest:
    payload = {
        "kind": "buy_and_hold",
        "data_selection_id": "selection-a",
        "dataset_identity": "dataset-a",
        "range_identity": "range-a",
        "configuration_identity": "config-a",
        "allocation": {"quote": 250, "base": 0, "quote_asset": "USDT"},
        "starting_holdings": {"base": 0, "quote": 250},
        "costs": {"taker": 0.001, "slippage": 0},
        "execution": {"fill": "close", "interval": "1m"},
        "venue": {"name": "binance", "rules": "venue-v1"},
        "engine_identity": "engine-v1",
        "build_identity": "build-a",
        "schema_identity": "schema-a",
        "seed": 7,
        "project_id": "project-a",
    }
    payload.update(overrides)
    return ResearchBenchmarkRequest.model_validate(payload)


def project() -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id="project-a", name="Benchmark project", revision=1,
        lifecycle_state="draft", resume_step="research",
        created_at=now, updated_at=now,
        references=ResearchProjectReferences(),
    )


def test_identity_contains_all_material_dimensions_and_invalidates_changes():
    baseline = benchmark_identity(request())
    assert baseline.dataset == "dataset-a"
    assert baseline.range == "range-a"
    assert baseline.allocation.startswith("sha256:")
    assert benchmark_identity(request(costs={"taker": 0.002})).cache_key != baseline.cache_key
    assert benchmark_identity(
        request(allocation={"quote": 251, "quote_asset": "USDT"})
    ).cache_key != baseline.cache_key
    fixed = request(kind="fixed_grid", parameters=normalize_parameters("fixed_grid", {}))
    changed = request(kind="fixed_grid", parameters=normalize_parameters("fixed_grid", {"calibration_bars": 120}))
    assert benchmark_identity(fixed).cache_key != benchmark_identity(changed).cache_key
    assert benchmark_identity(fixed).evaluation == baseline.evaluation
    assert benchmark_identity(changed).evaluation != baseline.evaluation


def test_browser_choice_cannot_supply_backend_owned_identity_or_costs():
    with pytest.raises(Exception, match="Extra inputs are not permitted"):
        ResearchBenchmarkChoice.model_validate({
            "kind": "buy_and_hold",
            "dataset_identity": "browser-invented",
            "costs": {"taker": 0},
        })


def test_artifact_cache_is_exact_and_store_is_durable(tmp_path):
    artifact = completed_artifact(request(), {"total_return": 0.1})
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_benchmark_artifact(artifact)
        assert store.latest_benchmark_artifact_by_cache_key(artifact.identity.cache_key).artifact_id == artifact.artifact_id
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        assert (
            store.get_benchmark_artifact(artifact.artifact_id).metrics["total_return"]
            == Decimal("0.1")
        )


def test_durable_worker_completes_and_reuses_artifact(tmp_path, monkeypatch):
    req = request()
    identity = benchmark_identity(req)
    now = datetime.now(timezone.utc)
    job = ResearchBenchmarkJob(
        id="job-a", status="RESUMABLE", created_at=now, updated_at=now,
        progress=10, phase="FAILED", error="previous attempt failed",
        request=req, identity=identity,
    )
    monkeypatch.setattr(app, "_resolve_benchmark_request_data", lambda *_: ([], {}))
    monkeypatch.setattr(app.benchmark_registry, "run_benchmark", lambda *_args, **_kwargs: {"total_return": 0.1})
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_benchmark_job(job)
    app._execute_benchmark_job(job.id, req, tmp_path / "studio.sqlite")
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        completed = store.get_benchmark_job(job.id)
        assert completed.status == "COMPLETED"
        assert [step["phase"] for step in completed.worker_history][-3:] == [
            "LOADING_DATA", "REPLAYING", "SEALED",
        ]
        assert completed.error is None
        assert completed.artifact is not None
        assert store.latest_benchmark_artifact_by_cache_key(identity.cache_key) is not None


def test_worker_failure_is_restart_safe_and_cancel_is_terminal(tmp_path, monkeypatch):
    req = request()
    identity = benchmark_identity(req)
    now = datetime.now(timezone.utc)
    job = ResearchBenchmarkJob(
        id="job-fail", status="QUEUED", created_at=now, updated_at=now,
        progress=0, phase="QUEUED", request=req, identity=identity,
    )
    monkeypatch.setattr(app, "_resolve_benchmark_request_data", lambda *_: ([], {}))
    monkeypatch.setattr(app.benchmark_registry, "run_benchmark", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("runner unavailable")))
    database = tmp_path / "studio.sqlite"
    with SqliteStudioRunStore(database) as store:
        store.save_benchmark_job(job)
    app._execute_benchmark_job(job.id, req, database)
    with SqliteStudioRunStore(database) as store:
        failed = store.get_benchmark_job(job.id)
        assert failed.status == "RESUMABLE"
        assert "runner unavailable" in failed.error
        cancelled = app.cancel_research_benchmark_job(job.id, store)
        assert cancelled.status == "CANCELLED"


def test_invalid_benchmark_input_fails_terminal_and_running_cancel_is_observable(
    tmp_path, monkeypatch
):
    req = request()
    identity = benchmark_identity(req)
    now = datetime.now(timezone.utc)
    invalid = ResearchBenchmarkJob(
        id="job-invalid", status="QUEUED", created_at=now, updated_at=now,
        progress=0, phase="QUEUED", request=req, identity=identity,
    )
    database = tmp_path / "studio.sqlite"
    monkeypatch.setattr(app, "_resolve_benchmark_request_data", lambda *_: ([], {}))
    monkeypatch.setattr(
        app.benchmark_registry,
        "run_benchmark",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("invalid inputs")),
    )
    with SqliteStudioRunStore(database) as store:
        store.save_benchmark_job(invalid)
    app._execute_benchmark_job(invalid.id, req, database)
    with SqliteStudioRunStore(database) as store:
        assert store.get_benchmark_job(invalid.id).status == "FAILED"
        running = invalid.model_copy(update={"id": "job-running", "status": "RUNNING"})
        store.save_benchmark_job(running)
        cancelling = app.cancel_research_benchmark_job(running.id, store)
        assert cancelling.status == "CANCELLING"
    app._execute_benchmark_job(running.id, req, database)
    with SqliteStudioRunStore(database) as store:
        assert store.get_benchmark_job(running.id).status == "CANCELLED"


def test_historical_legacy_artifact_is_unverified_and_ineligible():
    legacy = historical_artifact(request(kind="legacy_price_drift"), {"return": -0.7175})
    assert legacy.status == "UNVERIFIED"
    assert legacy.historical is True
    assert legacy.eligible_for_comparison is False
    comparison = compare_artifacts([legacy])
    assert comparison["comparable"] is False
    assert "eligibility" in comparison["mismatches"]
    audited = audited_legacy_drift_artifact()
    assert audited.artifact_id == "historical:441e95df-73c5-4280-8405-ec6a4370df13"
    assert audited.status == "UNVERIFIED"
    assert audited.metrics["transition_count"] == 2297
    assert "engine_build_identity" in audited.provenance["unverified_fields"]


def test_comparison_reports_exact_material_dimension():
    left = completed_artifact(request(), {"total_return": 0.1})
    right = completed_artifact(request(dataset_identity="dataset-b"), {"total_return": 0.2})
    result = compare_artifacts([left, right])
    assert result["comparable"] is False
    assert "dataset" in result["mismatches"]
    assert set(result["mismatches"]["dataset"]) == {"dataset-a", "dataset-b"}


def test_project_benchmark_binding_is_revision_guarded_and_catalogue_scoped(
    tmp_path, monkeypatch
):
    current = project()
    current = current.model_copy(update={
        "references": ResearchProjectReferences(data="data-a", configuration="config-a")
    })
    req = request()
    monkeypatch.setattr(app, "_execute_benchmark_job", lambda *_: None)
    with SqliteStudioRunStore(tmp_path / "studio.sqlite") as store:
        store.save_project(current)
        route_request = ResearchBenchmarkChoice(kind=req.kind)
        def data_selection(selection_id):
            owner = "project-d" if selection_id == "data-d" else current.id
            return SimpleNamespace(
                selection_id="selection-a", project_id=owner, dataset_identity="dataset-a",
                range_identity="range-a", quote_asset="USDT"
            )

        monkeypatch.setattr(store, "get_data_selection", data_selection)
        def configuration(configuration_id):
            effective = {"fees": {"taker": 0.001}}
            if configuration_id != "config-missing-allocation":
                effective["initial_cash"] = 251 if configuration_id == "config-b" else 250
            owner = {
                "config-a": current.id,
                "config-missing-allocation": "project-d",
            }.get(configuration_id, "other-project")
            return SimpleNamespace(
                configuration_id=configuration_id,
                project_id=owner,
                effective=effective,
            )

        monkeypatch.setattr(store, "get_configuration", configuration)
        response = app.bind_research_benchmarks(
            current.id,
            ResearchBenchmarkBindRequest(expected_revision=1, benchmarks=[route_request]),
            store,
        )
        assert response.project.references.benchmark == response.selection.selection_id
        assert response.project.revision == 2
        catalogue = app.get_research_benchmark_catalogue(current.id, store)
        assert [definition.kind for definition in catalogue.definitions] == [
            "buy_and_hold", "fixed_grid", "legacy_price_drift"
        ]
        assert catalogue.selection is not None
        assert catalogue.historical_artifacts == []
        assert catalogue.selection.artifact_ids == [response.jobs[0].identity.cache_key]
        sealed = completed_artifact(response.jobs[0].request, {"total_return": 0.1})
        store.save_benchmark_artifact(sealed)

        foreign_project = project().model_copy(update={
            "id": "project-b",
            "references": ResearchProjectReferences(data="data-a", configuration="config-a"),
        })
        store.save_project(foreign_project)
        with pytest.raises(Exception, match="does not belong to this project"):
            app.bind_research_benchmarks(
                foreign_project.id,
                ResearchBenchmarkBindRequest(expected_revision=1, benchmarks=[route_request]),
                store,
            )

        invalid_project = project().model_copy(update={
            "id": "project-d",
            "references": ResearchProjectReferences(
                data="data-d", configuration="config-missing-allocation"
            ),
        })
        store.save_project(invalid_project)
        with pytest.raises(Exception, match="no valid declared quote allocation"):
            app.bind_research_benchmarks(
                invalid_project.id,
                ResearchBenchmarkBindRequest(
                    expected_revision=1, benchmarks=[route_request]
                ),
                store,
            )
        with pytest.raises(Exception, match="stale project revision"):
            app.bind_research_benchmarks(
                current.id,
                ResearchBenchmarkBindRequest(expected_revision=1, benchmarks=[route_request]),
                store,
            )


def test_fixed_and_legacy_benchmarks_use_canonical_engine():
    records = []
    for index in range(180):
        close = 100 + (index % 12) * 1.5
        records.append({
            "timestamp": (datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=index)).isoformat(),
            "open": close, "high": close + 1, "low": close - 1,
            "close": close, "volume": 1,
        })
    base_spec = {
        "symbol": "BTCUSDT", "initial_cash": 250,
        "grid": {"levels": 5, "lower": 90, "upper": 120, "spacing": "arithmetic", "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50},
        "fees": {"maker": 0.001, "taker": 0.001},
        "fill": {"mode": "conservative"},
    }
    costs = {"maker": Decimal("0.001"), "taker": Decimal("0.001")}
    fixed = request(
        kind="fixed_grid",
        parameters=normalize_parameters("fixed_grid", {}),
        costs=costs,
    )
    legacy = request(
        kind="legacy_price_drift",
        parameters=normalize_parameters("legacy_price_drift", {}),
        costs=costs,
    )
    fixed_before = fixed.model_dump()
    legacy_before = legacy.model_dump()
    fixed_result = run_benchmark(fixed, records=records, base_spec=base_spec)
    legacy_result = run_benchmark(legacy, records=records, base_spec=base_spec)
    assert fixed_result["label"] == "fixed_grid"
    assert legacy_result["label"] == "legacy_price_drift"
    assert "total_return" in fixed_result and "total_return" in legacy_result
    assert fixed_result["policy"] == "static-bounds/past-only-calibration-window/v1"
    for result in (fixed_result, legacy_result):
        assert result["fees_paid"] > 0
        assert all(
            math.isfinite(float(result[key]))
            for key in ("total_return", "final_equity", "max_drawdown", "fees_paid")
        )
    assert fixed.model_dump() == fixed_before
    assert legacy.model_dump() == legacy_before

    no_cost = request(
        kind="fixed_grid",
        parameters=normalize_parameters("fixed_grid", {}),
        costs={"maker": Decimal("0"), "taker": Decimal("0")},
    )
    no_cost_result = run_benchmark(no_cost, records=records, base_spec=base_spec)
    assert fixed_result["fees_paid"] > no_cost_result["fees_paid"]
    assert fixed_result["final_equity"] != no_cost_result["final_equity"]


def test_fixed_grid_calibration_is_past_only(monkeypatch):
    captured_specs = []

    def capture(spec, *, include_trades):
        assert include_trades is True
        captured_specs.append(spec)
        return {
            "metrics": {"total_return": 0.0, "max_drawdown": 0.0},
            "final_equity": 250.0,
            "fees_paid": 0.0,
            "equity_curve": [],
            "trades": [],
        }

    monkeypatch.setattr(benchmark_registry, "run_backtest", capture)
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    prefix = [
        {
            "timestamp": (start + timedelta(minutes=index)).isoformat(),
            "open": 100 + index,
            "high": 101 + index,
            "low": 99 + index,
            "close": 100 + index,
            "volume": 1,
        }
        for index in range(3)
    ]
    replay_a = [
        {**prefix[-1], "timestamp": (start + timedelta(minutes=3)).isoformat(), "close": 103}
    ]
    replay_b = [
        {**prefix[-1], "timestamp": (start + timedelta(minutes=3)).isoformat(), "close": 10_000}
    ]
    spec = {
        "symbol": "BTCUSDT",
        "initial_cash": 250,
        "grid": {"levels": 5, "lower": 1, "upper": 2, "spacing": "arithmetic"},
    }
    fixed = request(
        kind="fixed_grid",
        parameters=normalize_parameters("fixed_grid", {"calibration_bars": 3}),
    )

    run_benchmark(fixed, records=prefix + replay_a, base_spec=spec)
    run_benchmark(fixed, records=prefix + replay_b, base_spec=spec)

    assert captured_specs[0]["grid"]["lower"] == captured_specs[1]["grid"]["lower"] == 100
    assert captured_specs[0]["grid"]["upper"] == captured_specs[1]["grid"]["upper"] == 102
    assert len(captured_specs[0]["data"]["records"]) == 1
    assert len(captured_specs[1]["data"]["records"]) == 1
