from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any

from fastapi.testclient import TestClient

import backend.app as app_module
from backend.app import app, resume_local_research_jobs
from backend.experiments_jobs import ResolvedExperimentsExecution, performance_budget
from backend.schemas import StudioBacktestRun, StudioPrimaryResult
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from backend import service


SPEC = {
    "symbol": "TESTUSDT",
    "market_type": "spot",
    "initial_cash": 10_000,
    "grid": {
        "levels": 8,
        "lower": 90,
        "upper": 110,
        "spacing": "geometric",
        "direction": "neutral",
    },
    "sizing": {"mode": "fixed_quote", "value": 50},
    "data": {
        "kind": "synthetic",
        "n": 120,
        "start_price": 100,
        "seed": 7,
        "sigma": 0.01,
        "regime": "range",
    },
}


def _request() -> dict[str, Any]:
    return {
        "run_kind": "synthetic",
        "synthetic": {
            "spec": SPEC,
            "options": {"include_trades": True, "with_report": False},
        },
    }


def _adaptive_production_request() -> dict[str, Any]:
    return {
        "run_kind": "production_archive",
        "production_archive": {
            "dataset_id": "a" * 64,
            "start": "2020-01-03T08:00:00Z",
            "end": "2020-02-01T00:00:00Z",
            "spec": {
                "symbol": "BTCEUR",
                "market_type": "spot",
                "initial_cash": 10_000,
                "bootstrap": {"base_fraction": 0.5, "side": "LONG"},
                "grid": {
                    "levels": 12,
                    "spacing": "geometric",
                    "direction": "neutral",
                    "adaptive": True,
                    "range_policy": "rolling",
                    "lookback": 1_440,
                    "atr_period": 14,
                    "atr_mult": 2.0,
                    "recenter_drift_frac": 0.25,
                    "stop_loss_frac": 0.12,
                },
                "sizing": {"mode": "fixed_quote", "value": 80},
                "fees": {"maker": 0.001, "taker": 0.001},
                "data": {"kind": "manifested_parquet", "dataset_id": "a" * 64},
                "n_trials": 1,
            },
            "options": {"include_trades": True, "with_report": False},
        },
    }


def _run(run_id: str) -> StudioBacktestRun:
    now = datetime.now(timezone.utc)
    return StudioBacktestRun(
        id=run_id,
        status="completed",
        created_at=now,
        specification={**SPEC, "n_trials": 1},
        primary_result=StudioPrimaryResult(
            net_return=0.02,
            final_equity=10_200,
            max_drawdown=-0.01,
            completed_trades=4,
            fees_paid=2.5,
            verdict="Promising",
        ),
        result={
            "symbol": "TESTUSDT",
            "bars": 120,
            "initial_cash": 10_000,
            "final_equity": 10_200,
            "fees_paid": 2.5,
            "metrics": {
                "total_return": 0.02,
                "max_drawdown": -0.01,
                "n_trades": 4,
                "win_rate": 0.5,
            },
            "verdict": {
                "label": "Promising",
                "tone": "good",
                "score": 5,
                "max_score": 7,
            },
            "trades": [],
            "simulation": {
                "mode": "candle",
                "canonical_core": False,
                "venue_execution_proof": False,
                "limitations": ["fixture"],
            },
        },
    )


def _resolved(
    dataset_identity: str = "dataset:fixture-v1", candles: int = 120
) -> ResolvedExperimentsExecution:
    return ResolvedExperimentsExecution(
        run_kind="synthetic",
        specification={**SPEC, "n_trials": 1},
        options={"include_trades": True, "with_report": False},
        dataset_identity=dataset_identity,
        expected_candles=candles,
        requested_range_days=candles / 1440,
    )


def _client(database: Path) -> TestClient:
    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_manifested_fingerprint_uses_passed_result_without_replaying(
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "dataset_id": "a" * 64,
                "manifest_sha256": "b" * 64,
                "symbol": "TESTUSDT",
                "normalization": {"candle_sequence_sha256": "c" * 64},
            }
        ),
        encoding="utf-8",
    )

    fingerprint = service.fingerprint_manifested_backtest(
        {"symbol": "TESTUSDT"}, manifest_path, {"final_equity": 101}
    )

    assert fingerprint["dataset_id"] == "a" * 64
    assert fingerprint["candle_sequence_sha256"] == "c" * 64
    assert len(fingerprint["backtest_fingerprint"]) == 64


def test_experiments_job_deduplicates_active_work_caches_results_and_invalidates_on_dataset_change(
    tmp_path: Path, monkeypatch
) -> None:
    database = tmp_path / "studio.sqlite3"
    release = Event()
    call_count = 0
    current_dataset = {"value": "dataset:fixture-v1"}

    def fake_resolve(*_args, **_kwargs):
        return _resolved(current_dataset["value"])

    def fake_make_run(*_args, **_kwargs):
        nonlocal call_count
        call_count += 1
        release.wait(2)
        return _run(f"run-{call_count}")

    monkeypatch.setattr(app_module, "_resolve_experiments_request", fake_resolve)
    monkeypatch.setattr(app_module, "_make_studio_backtest_run", fake_make_run)

    try:
        with _client(database) as client:
            created = client.post("/api/studio/experiments/jobs", json=_request())
            assert created.status_code == 202, created.text
            first = created.json()

            duplicate = client.post(
                "/api/studio/experiments/jobs", json=_request()
            ).json()
            assert duplicate["id"] == first["id"]

            release.set()
            for _ in range(100):
                first = client.get(f"/api/studio/experiments/jobs/{first['id']}").json()
                if first["status"] == "COMPLETED":
                    break
                time.sleep(0.02)
            assert first["status"] == "COMPLETED"
            assert first["phase"] == "SEALED"
            assert first["result"]["id"] == "run-1"
            assert first["elapsed_seconds"] >= 0

            cached = client.post("/api/studio/experiments/jobs", json=_request()).json()
            assert cached["status"] == "COMPLETED"
            assert cached["phase"] == "CACHED"
            assert cached["cache_hit"] is True
            assert cached["cached_from_job_id"] == first["id"]
            assert cached["result"]["id"] == "run-1"
            assert call_count == 1

            release.clear()
            current_dataset["value"] = "dataset:fixture-v2"
            invalidated = client.post(
                "/api/studio/experiments/jobs", json=_request()
            ).json()
            assert invalidated["id"] != first["id"]
            assert invalidated["cache_hit"] is False
            release.set()
            for _ in range(100):
                invalidated = client.get(
                    f"/api/studio/experiments/jobs/{invalidated['id']}"
                ).json()
                if invalidated["status"] == "COMPLETED":
                    break
                time.sleep(0.02)
            assert invalidated["result"]["id"] == "run-2"
            assert call_count == 2
    finally:
        app.dependency_overrides.clear()


def test_experiments_job_accepts_adaptive_production_archive_request(
    tmp_path: Path, monkeypatch
) -> None:
    database = tmp_path / "studio.sqlite3"
    monkeypatch.setattr(
        app_module,
        "_resolve_experiments_request",
        lambda *_args, **_kwargs: _resolved(),
    )
    monkeypatch.setattr(
        app_module,
        "_make_studio_backtest_run",
        lambda *_args, **_kwargs: _run("adaptive-production-run"),
    )

    try:
        with _client(database) as client:
            response = client.post(
                "/api/studio/experiments/jobs",
                json=_adaptive_production_request(),
            )

            assert response.status_code == 202, response.text
            assert response.json()["request"]["production_archive"]["spec"]["grid"][
                "adaptive"
            ] is True
    finally:
        app.dependency_overrides.clear()


def test_experiments_job_cancellation_and_resume_are_durable(
    tmp_path: Path, monkeypatch
) -> None:
    database = tmp_path / "studio.sqlite3"
    release = Event()
    run_ids: list[str] = []

    monkeypatch.setattr(
        app_module,
        "_resolve_experiments_request",
        lambda *_args, **_kwargs: _resolved(),
    )

    def fake_make_run(*_args, **_kwargs):
        release.wait(2)
        run_id = f"run-{len(run_ids) + 1}"
        run_ids.append(run_id)
        return _run(run_id)

    monkeypatch.setattr(app_module, "_make_studio_backtest_run", fake_make_run)

    try:
        with _client(database) as client:
            created = client.post(
                "/api/studio/experiments/jobs", json=_request()
            ).json()
            for _ in range(100):
                running = client.get(
                    f"/api/studio/experiments/jobs/{created['id']}"
                ).json()
                if running["phase"] == "REPLAYING":
                    break
                time.sleep(0.02)
            cancelled = client.post(
                f"/api/studio/experiments/jobs/{created['id']}/cancel"
            ).json()
            assert cancelled["status"] == "CANCELLED"
            release.set()
            time.sleep(0.05)
            cancelled = client.get(
                f"/api/studio/experiments/jobs/{created['id']}"
            ).json()
            assert cancelled["status"] == "CANCELLED"
            assert cancelled["result"] is None

        release.clear()
        with SqliteStudioRunStore(database) as store:
            resumable = store.get_experiments_job(created["id"])
            assert resumable is not None
            store.save_experiments_job(
                resumable.model_copy(
                    update={
                        "status": "RESUMABLE",
                        "phase": "FAILED",
                        "checkpoint": "failure",
                    }
                )
            )
        monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(database))
        release.set()
        resume_local_research_jobs()
        for _ in range(100):
            with SqliteStudioRunStore(database) as store:
                resumed = store.get_experiments_job(created["id"])
            if resumed and resumed.status == "COMPLETED":
                break
            time.sleep(0.02)
        assert resumed is not None
        assert resumed.status == "COMPLETED"
        assert resumed.result is not None
    finally:
        app.dependency_overrides.clear()


def test_experiments_job_list_returns_lightweight_summaries(
    tmp_path: Path, monkeypatch
) -> None:
    """The job-list endpoint must not embed heavy per-job ``result`` payloads.

    A completed experiment's ``result`` can be hundreds of megabytes (unbounded
    per-bar adaptive evidence). Boot-time list requests previously embedded that
    result for every job, producing 100+ MB responses that froze the browser.
    The list must return the job metadata with ``result`` stripped, while the
    per-job detail endpoint still returns the full result on demand.
    """
    database = tmp_path / "studio.sqlite3"
    release = Event()

    monkeypatch.setattr(
        app_module,
        "_resolve_experiments_request",
        lambda *_args, **_kwargs: _resolved(),
    )
    monkeypatch.setattr(
        app_module, "_make_studio_backtest_run", lambda *_a, **_k: _run("run-1")
    )
    release.set()

    try:
        with _client(database) as client:
            created = client.post(
                "/api/studio/experiments/jobs", json=_request()
            ).json()
            for _ in range(100):
                detail = client.get(
                    f"/api/studio/experiments/jobs/{created['id']}"
                ).json()
                if detail["status"] == "COMPLETED":
                    break
                time.sleep(0.02)
            assert detail["status"] == "COMPLETED"
            assert detail["result"] is not None

            listing = client.get("/api/studio/experiments/jobs").json()
            assert len(listing) == 1
            summary = listing[0]
            assert summary["id"] == created["id"]
            assert summary["status"] == "COMPLETED"
            assert summary["result"] is None
    finally:
        app.dependency_overrides.clear()


def test_experiments_job_admits_large_replays(
    tmp_path: Path, monkeypatch
) -> None:
    """A replay far larger than the old 45-day / 50,000-candle cap now runs.

    The Experiments performance budget no longer rejects oversized replays; it
    only reports the requested size as provenance. A request whose resolved
    execution declares 60,001 candles (previously failed closed) must reach
    COMPLETED, and the reported budget must carry no upper-limit fields.
    """
    database = tmp_path / "studio.sqlite3"
    monkeypatch.setattr(
        app_module,
        "_resolve_experiments_request",
        lambda *_args, **_kwargs: _resolved(candles=60_001),
    )

    try:
        with _client(database) as client:
            created = client.post(
                "/api/studio/experiments/jobs", json=_request()
            ).json()
            for _ in range(200):
                job = client.get(f"/api/studio/experiments/jobs/{created['id']}").json()
                if job["status"] in {"FAILED", "COMPLETED"}:
                    break
                time.sleep(0.02)
            assert job["status"] == "COMPLETED", job.get("error")
            assert job["performance_budget"] == performance_budget(
                _resolved(candles=60_001)
            ).model_dump(mode="json")
            assert job["performance_budget"]["requested_candles"] == 60_001
            assert "max_candles" not in job["performance_budget"]
            assert "max_range_days" not in job["performance_budget"]
    finally:
        app.dependency_overrides.clear()


def test_experiments_job_contract_is_explicit_in_openapi() -> None:
    schema = app.openapi()
    create = schema["paths"]["/api/studio/experiments/jobs"]["post"]
    read = schema["paths"]["/api/studio/experiments/jobs/{job_id}"]["get"]
    cancel = schema["paths"]["/api/studio/experiments/jobs/{job_id}/cancel"]["post"]

    assert create["responses"]["202"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ExperimentsJob"
    }
    assert read["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ExperimentsJob"
    }
    assert cancel["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ExperimentsJob"
    }
