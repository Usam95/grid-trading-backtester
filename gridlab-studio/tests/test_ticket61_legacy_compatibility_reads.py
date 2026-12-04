from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.schemas import (
    ExperimentsJob,
    ExperimentsJobIdentity,
    ExperimentsJobRequest,
    ExperimentsPerformanceBudget,
    GridLabRunJob,
    GridLabRunJobIdentity,
    GridLabRunRequest,
    GridLabEvidenceProvenance,
    GridLabRunConfigurationEvidence,
    GridLabRunDatasetEvidence,
    GridLabRunEvidence,
    GridLabRunEngineEvidence,
    DatasetBrowserResponse,
    GridLabDatasetSelectionResponse,
    GridLabArchiveSyncGuidance,
)
from backend.gridlab_runs import build_gridlab_engine_evidence
from gridlab.api.facade import result_to_dict as facade_result_to_dict
from gridlab.results.benchmarks import buy_and_hold, dca_benchmark
from gridlab.results.metrics import compute_metrics
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket48_gridlab_evidence import _accounting as _ticket48_accounting, _result as _ticket48_result


def _client(database: Path) -> TestClient:
    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_legacy_compatibility_gets_preserve_exact_persisted_identity_and_historical_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "isolated-studio.sqlite3"
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(database))
    now = datetime.now(timezone.utc)
    experiment_id = "classic-experiment-61"
    gridlab_id = "classic-gridlab-61"
    slash_experiment_id = "classic/slash-experiment"
    slash_gridlab_id = "classic/slash-gridlab"
    experiment = ExperimentsJob(
        id=experiment_id,
        status="FAILED",
        created_at=now,
        updated_at=now,
        progress=0,
        phase="FAILED",
        error="retained historical failure",
        run_kind="synthetic",
        request=ExperimentsJobRequest.model_validate({
            "run_kind": "synthetic",
            "synthetic": {"spec": {"symbol": "TESTUSDT", "market_type": "spot", "initial_cash": 100,
                "grid": {"levels": 2, "lower": 90, "upper": 110, "spacing": "geometric", "direction": "neutral"},
                "sizing": {"mode": "fixed_quote", "value": 10}, "data": {"kind": "synthetic", "n": 50, "start_price": 100, "seed": 1, "sigma": 0.01, "regime": "range"}},
                "options": {"include_trades": False, "with_report": False}},
        }),
        identity=ExperimentsJobIdentity(
            code="legacy-code", run_kind="synthetic", configuration="cfg-hash",
            options="options-hash", dataset="dataset-hash", request="request-hash", cache_key="cache-hash",
        ),
        performance_budget=ExperimentsPerformanceBudget(requested_candles=50, requested_range_days=1),
    )
    gridlab = GridLabRunJob(
        id=gridlab_id,
        status="FAILED",
        created_at=now,
        updated_at=now,
        progress=0,
        phase="FAILED",
        error="retained historical Grid Lab failure",
        request=GridLabRunRequest(dataset_identity="legacy-dataset", range_identity="legacy-range"),
        identity=GridLabRunJobIdentity(
            code="legacy-gridlab-code", configuration="legacy-config", dataset="legacy-dataset",
            request="legacy-request", cache_key="legacy-cache",
        ),
    )

    try:
        with SqliteStudioRunStore(database) as store:
            store.save_experiments_job(experiment)
            store.save_gridlab_run_job(gridlab)
            store.save_experiments_job(
                experiment.model_copy(update={"id": slash_experiment_id})
            )
            store.save_gridlab_run_job(
                gridlab.model_copy(update={"id": slash_gridlab_id})
            )

        with _client(database) as client:
            experiments_response = client.get(
                f"/api/studio/experiments/jobs/{experiment_id}"
            )
            gridlab_response = client.get(
                f"/api/studio/gridlab/runs/{gridlab_id}"
            )
            slash_experiment_response = client.get(
                "/api/studio/legacy/experiments-job",
                params={"job_id": slash_experiment_id},
            )
            slash_gridlab_response = client.get(
                "/api/studio/legacy/gridlab-run",
                params={"job_id": slash_gridlab_id},
            )
            exact_experiment_response = client.get(
                "/api/studio/legacy/experiments-job",
                params={"job_id": experiment_id},
            )
            missing_experiment_response = client.get(
                "/api/studio/legacy/experiments-job",
                params={"job_id": "missing"},
            )
            missing_gridlab_response = client.get(
                "/api/studio/legacy/gridlab-run",
                params={"job_id": "missing"},
            )

        assert experiments_response.status_code == 200
        experiments = experiments_response.json()
        assert experiments["id"] == experiment_id
        assert experiments["status"] == "FAILED"
        assert experiments["identity"]["dataset"] == "dataset-hash"
        assert experiments["result"] is None
        assert experiments["error"] == "retained historical failure"

        assert gridlab_response.status_code == 200
        run = gridlab_response.json()
        assert run["id"] == gridlab_id
        assert run["status"] == "FAILED"
        assert run["identity"]["dataset"] == "legacy-dataset"
        assert run["result"] is None
        assert run["error"] == "retained historical Grid Lab failure"

        assert slash_experiment_response.status_code == 200
        assert slash_experiment_response.json()["id"] == slash_experiment_id
        assert slash_experiment_response.json()["identity"]["dataset"] == "dataset-hash"
        assert slash_gridlab_response.status_code == 200
        assert slash_gridlab_response.json()["id"] == slash_gridlab_id
        assert slash_gridlab_response.json()["identity"]["dataset"] == "legacy-dataset"
        assert exact_experiment_response.status_code == 200
        assert exact_experiment_response.json()["id"] == experiment_id
        assert missing_experiment_response.status_code == 404
        assert missing_experiment_response.json()["detail"] == "Experiments job not found"
        assert missing_gridlab_response.status_code == 404
        assert missing_gridlab_response.json()["detail"] == "Grid Lab run job not found"
    finally:
        app.dependency_overrides.clear()


def test_synthetic_experiments_job_persists_real_completed_result_for_compatibility_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "isolated-synthetic-studio.sqlite3"
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(database))
    request = {
        "run_kind": "synthetic",
        "synthetic": {
            "spec": {
                "symbol": "TESTUSDT", "market_type": "spot", "initial_cash": 10_000,
                "grid": {"levels": 8, "lower": 90, "upper": 110, "spacing": "geometric", "direction": "neutral"},
                "sizing": {"mode": "fixed_quote", "value": 50},
                "data": {"kind": "synthetic", "n": 120, "start_price": 100, "seed": 7, "sigma": 0.01, "regime": "range"},
            },
            "options": {"include_trades": True, "with_report": False},
        },
    }

    try:
        with _client(database) as client:
            created_response = client.post("/api/studio/experiments/jobs", json=request)
            assert created_response.status_code == 202, created_response.text
            job_id = created_response.json()["id"]
            for _ in range(200):
                response = client.get(
                    "/api/studio/legacy/experiments-job", params={"job_id": job_id}
                )
                assert response.status_code == 200, response.text
                job = response.json()
                if job["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                    break
                time.sleep(0.05)

        assert job["id"] == job_id
        assert job["status"] == "COMPLETED", job.get("error")
        assert job["run_kind"] == "synthetic"
        assert job["identity"]["dataset"]
        assert job["result"]["id"]
        assert job["result"]["primary_result"]["completed_trades"] >= 0
        assert job["result"]["primary_result"]["final_equity"] > 0
        assert job["result"]["result"]["simulation"]["mode"] == "candle"
        assert job["result"]["result"]["simulation"]["venue_execution_proof"] is False
    finally:
        app.dependency_overrides.clear()


def test_synthetic_gridlab_engine_evidence_persists_as_completed_compatibility_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "isolated-synthetic-gridlab.sqlite3"
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(database))
    now = datetime.now(timezone.utc)
    source_identity = "ticket48-synthetic-engine-candles-v1"
    sync = GridLabArchiveSyncGuidance(
        list_jobs_path="/api/studio/archives/binance/eur/synchronize/jobs",
        create_job_path="/api/studio/archives/binance/eur/synchronize/jobs",
    )
    browser = DatasetBrowserResponse(
        archive_id="synthetic-test-fixture",
        status="ready",
        retrieved_at=now,
        symbols=["BTCEUR"],
        blocking_reasons=[],
        datasets=[],
    )
    selection = GridLabDatasetSelectionResponse(
        browser=browser,
        dataset_identity=source_identity,
        range_identity="ticket48-synthetic-engine-range-v1",
        readiness="unavailable",
        analysis_readiness="unavailable",
        strict_replay_readiness="unavailable",
        strict_replay=False,
        actual_admitted_bytes=0,
        estimated_pending_download_bytes=0,
        estimated_pending_storage_bytes=0,
        blocking_reasons=["Synthetic test candles are not a production archive dataset."],
        archive_sync=sync,
    )
    synthetic_result = _ticket48_result(accounting=_ticket48_accounting())
    metrics = compute_metrics(synthetic_result)
    benchmarks = {
        "buy_and_hold": buy_and_hold(synthetic_result.close, synthetic_result.initial_cash, 0.0),
        "dca": dca_benchmark(synthetic_result.close, synthetic_result.initial_cash, fee=0.0),
    }
    raw_engine_result = facade_result_to_dict(synthetic_result, metrics, benchmarks)
    ticket48_blocks = build_gridlab_engine_evidence(synthetic_result, quote_asset="EUR")
    evidence = GridLabRunEvidence(
        schema_version="gridlab-run-evidence/synthetic-ticket48-fixture-v1",
        provenance=GridLabEvidenceProvenance(
            computed=False,
            required_sections=["production_dataset_identity", "full_gridlab_run_provenance"],
            unverified_sections=["production_dataset_identity", "full_gridlab_run_provenance"],
            source_status="unavailable",
        ),
        submitted_configuration=GridLabRunConfigurationEvidence(
            submitted={"symbol": "BTCEUR", "levels": 3, "base_quantity": 1.0},
            effective={"symbol": "BTCEUR", "levels": 3, "base_quantity": 1.0},
            submitted_identity="ticket48-engine-fixture-submitted",
            effective_identity="ticket48-engine-fixture-effective",
            active_fields=["symbol", "levels", "base_quantity"],
        ),
        dataset=GridLabRunDatasetEvidence(
            selection=selection,
            snapshot={"source": "Ticket 48 deterministic synthetic candles", "dataset_identity": source_identity},
        ),
        engine=GridLabRunEngineEvidence(
            symbol=raw_engine_result["symbol"],
            bars=raw_engine_result["bars"],
            start=raw_engine_result.get("start"),
            end=raw_engine_result.get("end"),
            initial_cash=synthetic_result.initial_cash,
            final_equity=synthetic_result.final_equity,
            fees_paid=synthetic_result.fees_paid,
            metrics=raw_engine_result["metrics"],
            benchmarks=raw_engine_result["benchmarks"],
            equity_curve=raw_engine_result["equity_curve"],
            price_curve=raw_engine_result["price_curve"],
            rejections=raw_engine_result["rejections"],
            trades=raw_engine_result["trades"],
            liquidated=raw_engine_result["liquidated"],
        ),
        epochs=[],
        turnover=ticket48_blocks.turnover,
        paired_cycles=ticket48_blocks.paired_cycles,
        terminal_disposal=ticket48_blocks.terminal_disposal,
        warnings=["Synthetic engine evidence only; not production archive evidence."],
    )
    job = GridLabRunJob(
        id="ticket48-synthetic-gridlab-job",
        status="COMPLETED",
        created_at=now,
        updated_at=now,
        completed_at=now,
        progress=100,
        phase="COMPLETED",
        request=GridLabRunRequest(
            dataset_identity=source_identity,
            range_identity="ticket48-synthetic-engine-range-v1",
            strict_replay=False,
        ),
        identity=GridLabRunJobIdentity(
            code="ticket48-synthetic-engine",
            configuration="ticket48-synthetic-config",
            dataset=source_identity,
            request="ticket48-synthetic-request",
            cache_key="ticket48-synthetic-cache",
        ),
        result=evidence,
    )

    try:
        with SqliteStudioRunStore(database) as store:
            store.save_gridlab_run_job(job)
        with _client(database) as client:
            response = client.get(
                "/api/studio/legacy/gridlab-run", params={"job_id": job.id}
            )
        assert response.status_code == 200, response.text
        record = response.json()
        assert record["id"] == job.id
        assert record["status"] == "COMPLETED"
        assert record["identity"]["dataset"] == source_identity
        assert record["result"]["schema_version"] == "gridlab-run-evidence/synthetic-ticket48-fixture-v1"
        assert record["result"]["provenance"]["computed"] is False
        assert record["result"]["engine"]["bars"] == 4
        assert record["result"]["engine"]["final_equity"] == synthetic_result.final_equity
        assert record["result"]["epochs"] == []
        assert record["result"]["warnings"] == [
            "Synthetic engine evidence only; not production archive evidence."
        ]
    finally:
        app.dependency_overrides.clear()
