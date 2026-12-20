from __future__ import annotations

import hashlib
import importlib
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Lock
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

import backend.app as app_module
from backend import service
from backend.app import app, resume_local_research_jobs
from backend.panel_robustness_jobs import (
    ResolvedPanelRobustnessExecution,
    ResolvedPanelSymbol,
    build_panel_robustness_base,
    identity_for,
    resample_panel_minutes,
    resolve_panel_robustness_request,
)
from backend.studio_panels import studio_production_panel_repository
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from gridlab.core.models import Candle
from gridlab.research.panel_robustness import (
    PANEL_SYMBOLS,
    REQUIRED_MONTHS,
    panel_regime_adverse_evidence,
)


START = datetime(2020, 1, 1, tzinfo=timezone.utc)
END = datetime(2025, 1, 1, tzinfo=timezone.utc)
FIXTURE_BASE_ASSETS = {
    "BTCEUR": "BTC",
    "ETHEUR": "ETH",
    "SOLEUR": "SOL",
    "XRPEUR": "XRP",
    "ADAEUR": "ADA",
}
pytestmark = pytest.mark.research_integrity


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_json(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    ).hexdigest()


def _dataset_id(symbol: str) -> str:
    return _sha256_json({"symbol": symbol, "interval": "1m", "history": "production"})


def _minute_table(
    symbol: str, seed: int, *, start: datetime = START, end: datetime = END
) -> pa.Table:
    timestamps = np.arange(
        np.datetime64(start.isoformat()),
        np.datetime64(end.isoformat()),
        np.timedelta64(1, "m"),
    )
    days = int((end - start).total_seconds() // 86400)
    day_index = np.arange(days)
    previous_close = 100.0 + seed * 4.0
    opens = np.empty(days, dtype=np.float64)
    highs = np.empty(days, dtype=np.float64)
    lows = np.empty(days, dtype=np.float64)
    closes = np.empty(days, dtype=np.float64)
    mids = np.empty(days, dtype=np.float64)
    for index in day_index:
        amplitude = 0.010 + 0.006 * np.sin((index + seed * 11) / 29.0)
        wave = np.sin((index + seed * 5) / 7.0) + 0.45 * np.cos((index + seed) / 31.0)
        close = max(
            previous_close * (1.0 + amplitude * wave + 0.0002 * np.cos(index / 91.0)),
            1.0,
        )
        open_price = previous_close * (1.0 + 0.002 * np.sin((index + seed) / 9.0))
        high = max(open_price, close) * (1.0 + 0.004 + amplitude / 2.0)
        low = min(open_price, close) * (1.0 - 0.004 - amplitude / 2.0)
        opens[index] = open_price
        highs[index] = high
        lows[index] = low
        closes[index] = close
        mids[index] = (open_price + close) / 2.0
        previous_close = close
    prices = np.repeat(mids, 1440)
    prices[0::1440] = opens
    prices[1::1440] = highs
    prices[2::1440] = lows
    prices[1439::1440] = closes
    rows = len(prices)
    return pa.Table.from_pydict(
        {
            "open_time": pa.array(
                timestamps.astype("datetime64[us]"), type=pa.timestamp("us", tz="UTC")
            ),
            "open": prices,
            "high": prices,
            "low": prices,
            "close": prices,
            "volume": np.full(rows, 1.0 + seed / 10.0, dtype=np.float64),
            "close_time": pa.array(
                (
                    timestamps.astype("datetime64[us]")
                    + np.timedelta64(59_000_000, "us")
                ),
                type=pa.timestamp("us", tz="UTC"),
            ),
            "quote_volume": np.full(rows, 2.0 + seed / 10.0, dtype=np.float64),
            "trade_count": np.full(rows, 1, dtype=np.int64),
            "taker_buy_base_volume": np.full(rows, 0.5, dtype=np.float64),
            "taker_buy_quote_volume": np.full(rows, 1.0, dtype=np.float64),
            "source_sha256": np.full(rows, f"{symbol.lower()}-{seed}", dtype=object),
            "source_row": np.arange(rows, dtype=np.int32),
        }
    )


def _panel_fixture_base() -> dict[str, Any]:
    bars = int((REQUIRED_MONTHS + 2) * 31 / 7)

    def records(seed: int) -> list[dict[str, Any]]:
        price = 100.0
        rows: list[dict[str, Any]] = []
        for index in range(bars):
            previous = price
            amplitude = 0.020 + 0.014 * np.sin((index + seed * 7) / 31.0)
            wave = np.sin((index + seed * 3) / 4.3) + 0.6 * np.cos(
                (index + seed) / 14.0
            )
            price = max(price * (1.0 + amplitude * wave), 1.0)
            open_price = previous * (1.0 + 0.006 * np.sin(index * 1.7 + seed))
            rows.append(
                {
                    "timestamp": (START + timedelta(days=index * 7)).isoformat(),
                    "open": open_price,
                    "high": max(open_price, price) * (1.0 + amplitude),
                    "low": min(open_price, price) * (1.0 - amplitude),
                    "close": price,
                    "volume": 40.0 + 10.0 * np.sin(index / 5.0),
                }
            )
        return rows

    panel_data = {
        symbol: {"kind": "dataframe", "records": records(index + 1)}
        for index, symbol in enumerate(PANEL_SYMBOLS)
    }
    return {
        "symbol": "BTCEUR",
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "initial_cash": 250.0,
        "grid": {"levels": 10, "lower": 70.0, "upper": 150.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "fees": {"maker": 0.0002, "taker": 0.0005},
        "data": panel_data["BTCEUR"],
        "panel_data": panel_data,
        "panel_contract": {
            "asset_metadata": {
                symbol: {
                    "base_asset": FIXTURE_BASE_ASSETS[symbol],
                    "quote_asset": "EUR",
                }
                for symbol in PANEL_SYMBOLS
            }
        },
        "panel_space": {"grid.levels": [10]},
    }


def _write_fixture_archive(
    root: Path,
    *,
    symbols: tuple[str, ...] = PANEL_SYMBOLS,
    start: datetime = START,
    end: datetime = END,
) -> dict[str, Any]:
    datasets: list[dict[str, Any]] = []
    for order, symbol in enumerate(symbols, start=1):
        dataset_id = _dataset_id(symbol)
        table = _minute_table(symbol, order, start=start, end=end)
        directory = root / "symbols" / symbol
        directory.mkdir(parents=True, exist_ok=True)
        parquet_path = directory / "full.parquet"
        pq.write_table(table, parquet_path, compression="zstd", use_dictionary=False)
        normalized_sha256 = _sha256_bytes(parquet_path.read_bytes())
        partition_id = _sha256_json(
            {
                "dataset_id": dataset_id,
                "symbol": symbol,
                "coverage_start": start.isoformat(),
                "coverage_end": end.isoformat(),
                "normalized_sha256": normalized_sha256,
            }
        )
        manifest = {
            "schema_version": "gridlab.production-archive-partition.v1",
            "archive_id": "fixture-production-archive",
            "dataset_id": dataset_id,
            "symbol": symbol,
            "quote_asset": "EUR",
            "base_asset": FIXTURE_BASE_ASSETS.get(symbol),
            "interval": "1m",
            "month": start.strftime("%Y-%m"),
            "coverage_start": start.isoformat(),
            "coverage_end": end.isoformat(),
            "source_kind": "fixture",
            "row_count": table.num_rows,
            "ordering": ["open_time", "source_sha256", "source_row"],
            "normalization_identity": "fixture",
            "normalized_sha256": normalized_sha256,
            "source_urls": [f"https://fixture.invalid/{symbol}.parquet"],
            "source_checksums": [f"{symbol.lower()}-checksum"],
            "timestamp_units": ["microseconds"],
            "source_evidence": [],
            "quality": {
                "duplicates": 0,
                "out_of_order": 0,
                "gaps": 0,
                "invalid_records": 0,
            },
            "schema": [],
            "verification_status": "verified",
            "active": True,
            "correction_findings": [],
            "gap_findings": [],
            "invalid_open_times": [],
            "sequence_sha256": f"{symbol.lower()}-sequence",
            "partition_id": partition_id,
            "path": str(parquet_path.relative_to(root)),
        }
        manifest_path = directory / "full.manifest.json"
        manifest["manifest_path"] = str(manifest_path.relative_to(root))
        manifest["manifest_sha256"] = _sha256_json(
            {key: value for key, value in manifest.items() if key != "manifest_sha256"}
        )
        manifest_path.write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        datasets.append(
            {
                "symbol": symbol,
                "dataset_id": dataset_id,
                "quote_asset": "EUR",
                "base_asset": FIXTURE_BASE_ASSETS.get(symbol),
                "display_order": order,
                "coverage": {
                    "first_date": START.date().isoformat(),
                    "last_date": (end - timedelta(days=1)).date().isoformat(),
                    "intervals": ["1m"],
                    "known_gap_dates": [],
                    "evidence_urls": [f"https://fixture.invalid/{symbol}"],
                },
                "verified_ranges": [
                    {
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "start_open_price": "100.000000000000000000",
                        "end_close_price": "120.000000000000000000",
                    }
                ],
                "analysis_ranges": [
                    {
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "start_open_price": "100.000000000000000000",
                        "end_close_price": "120.000000000000000000",
                    }
                ],
                "total_rows": table.num_rows,
                "stored_bytes": parquet_path.stat().st_size,
                "estimated_download_bytes": 0,
                "estimated_additional_storage_bytes": 0,
                "partition_identities": [partition_id],
                "partitions": [
                    {
                        "month": start.strftime("%Y-%m"),
                        "partition_id": partition_id,
                        "manifest_identity": manifest["manifest_sha256"],
                        "path": str(parquet_path.relative_to(root)),
                        "manifest_path": str(manifest_path.relative_to(root)),
                        "normalized_sha256": normalized_sha256,
                        "row_count": table.num_rows,
                        "coverage_start": start.isoformat(),
                        "coverage_end": end.isoformat(),
                        "source_kind": "fixture",
                        "source_urls": [f"https://fixture.invalid/{symbol}.parquet"],
                        "active": True,
                        "byte_size": parquet_path.stat().st_size,
                    }
                ],
                "pending_partition_months": [],
            }
        )
    archive = {
        "archive_id": "fixture-production-archive",
        "retrieved_at": END.isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": datasets,
    }
    (root / "index.json").write_text(
        json.dumps(archive, indent=2) + "\n", encoding="utf-8"
    )
    return archive


def _write_fixture_archive_index_only(
    root: Path,
    *,
    symbols: tuple[str, ...] = PANEL_SYMBOLS,
    start: datetime = START,
    end: datetime = END,
) -> dict[str, Any]:
    datasets: list[dict[str, Any]] = []
    for order, symbol in enumerate(symbols, start=1):
        datasets.append(
            {
                "symbol": symbol,
                "dataset_id": _dataset_id(symbol),
                "quote_asset": "EUR",
                "base_asset": FIXTURE_BASE_ASSETS.get(symbol),
                "display_order": order,
                "coverage": {
                    "first_date": start.date().isoformat(),
                    "last_date": (end - timedelta(days=1)).date().isoformat(),
                    "intervals": ["1m"],
                    "known_gap_dates": [],
                    "evidence_urls": [f"https://fixture.invalid/{symbol}"],
                },
                "verified_ranges": [
                    {
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "start_open_price": "100.000000000000000000",
                        "end_close_price": "120.000000000000000000",
                    }
                ],
                "analysis_ranges": [
                    {
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "start_open_price": "100.000000000000000000",
                        "end_close_price": "120.000000000000000000",
                    }
                ],
                "total_rows": 0,
                "stored_bytes": 0,
                "estimated_download_bytes": 0,
                "estimated_additional_storage_bytes": 0,
                "partition_identities": [f"{symbol}-partition"],
                "partitions": [
                    {
                        "month": start.strftime("%Y-%m"),
                        "partition_id": f"{symbol}-partition",
                        "coverage_start": start.isoformat(),
                        "coverage_end": end.isoformat(),
                        "source_kind": "fixture",
                        "active": True,
                    }
                ],
                "pending_partition_months": [],
            }
        )
    archive = {
        "archive_id": "fixture-production-archive",
        "retrieved_at": END.isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": datasets,
    }
    (root / "index.json").write_text(
        json.dumps(archive, indent=2) + "\n", encoding="utf-8"
    )
    return archive


class FixedRepository:
    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self, *, refresh: bool = False) -> dict[str, object]:
        del refresh
        return service.read_synchronized_production_archive(self.root)

    def create_snapshot(
        self, dataset_id: str, start: datetime, end: datetime
    ) -> dict[str, object]:
        return service.create_production_snapshot_manifest(
            self.root, dataset_id, start, end, retrieved_at=END
        )

    def create_analysis_snapshot(
        self, dataset_id: str, start: datetime, end: datetime
    ) -> dict[str, object]:
        return service.create_production_analysis_snapshot_manifest(
            self.root, dataset_id, start, end, retrieved_at=END
        )


@contextmanager
def _client(root: Path) -> Iterator[TestClient]:
    repository = FixedRepository(root)

    def override_store() -> Iterator[SqliteStudioRunStore]:
        with SqliteStudioRunStore(root / "studio.sqlite3") as store:
            yield store

    app.dependency_overrides[studio_production_panel_repository] = lambda: repository
    app.dependency_overrides[studio_run_store] = override_store
    previous = app_module.studio_production_panel_repository
    app_module.studio_production_panel_repository = lambda: repository
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app_module.studio_production_panel_repository = previous
        app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def production_archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("ticket46-production-archive")
    _write_fixture_archive_index_only(root)
    return root


def _job_request(
    root: Path, *, symbol: str = "BTCEUR", levels: int = 10, quote_size: float = 20.0
) -> dict[str, Any]:
    archive = service.read_synchronized_production_archive(root)
    dataset = next(item for item in archive["datasets"] if item["symbol"] == symbol)
    verified = dataset["verified_ranges"][0]
    return {
        "base": {
            "symbol": symbol,
            "market_type": "spot",
            "initial_cash": 250.0,
            "grid": {"levels": levels, "lower": 70.0, "upper": 150.0},
            "sizing": {"mode": "fixed_quote", "value": quote_size},
            "fees": {"maker": 0.0002, "taker": 0.0005},
            "data": {
                "kind": "synthetic",
                "n": 100,
                "start_price": 100,
                "seed": 7,
                "regime": "range",
            },
        },
        "dataset_id": dataset["dataset_id"],
        "start": verified["start"],
        "end": verified["end"],
        "analysis_interval": "1d",
    }


def _wait_for_job(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(1200):
        job = client.get(f"/api/studio/panel-robustness/jobs/{job_id}").json()
        if job["status"] in {"COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"}:
            return job
        time.sleep(0.1)
    raise AssertionError(f"panel job {job_id} did not finish")


def _wait_for_panel_job_state(
    client: TestClient,
    job_id: str,
    *,
    status: str,
    attempt_count: int,
) -> dict[str, Any]:
    for _ in range(500):
        job = client.get(f"/api/studio/panel-robustness/jobs/{job_id}").json()
        if job.get("status") == status and job.get("attempt_count", 0) >= attempt_count:
            return job
        time.sleep(0.02)
    raise AssertionError(
        f"panel job {job_id} did not reach {status} on attempt {attempt_count}"
    )


def _install_fake_panel_job_execution(monkeypatch, run) -> None:
    monkeypatch.setattr(
        app_module,
        "build_panel_robustness_base",
        lambda *_args, **_kwargs: {
            "symbol": "BTCEUR",
            "data": {"kind": "dataframe", "records": []},
            "panel_data": {},
        },
    )
    monkeypatch.setattr(service, "run_panel_robustness_evidence", run)


def test_ticket130_deterministic_failure_is_terminal_and_restart_does_not_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_fixture_archive_index_only(tmp_path)
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    calls = 0

    def fail_deterministically(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise ValueError("candidate panel identity is inconsistent")

    _install_fake_panel_job_execution(monkeypatch, fail_deterministically)
    with _client(tmp_path) as client:
        first = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        ).json()
        failed = _wait_for_panel_job_state(
            client, first["id"], status="FAILED", attempt_count=1
        )

        assert failed["phase"] == "FAILED"
        assert failed["completed_at"] is not None
        assert failed["error"] == (
            "ValueError: candidate panel identity is inconsistent"
        )
        assert failed["max_attempts"] == 3
        assert any(
            item.get("attempt") == 1 and item.get("error") == failed["error"]
            for item in failed["worker_history"]
        )

        resume_local_research_jobs()
        assert calls == 1

        second = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        ).json()
        assert second["id"] != first["id"]
        second_failed = _wait_for_panel_job_state(
            client, second["id"], status="FAILED", attempt_count=1
        )
        assert second_failed["id"] == second["id"]
        assert calls == 2


def test_ticket130_transient_failure_resubmission_reuses_and_dispatches_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_fixture_archive_index_only(tmp_path)
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    calls = 0

    def fail_once(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("temporary archive read failure")
        return {
            "schema": "panel-regime-adverse-evidence/v1",
            "provenance": {"computed": True, "unverified_sections": []},
        }

    _install_fake_panel_job_execution(monkeypatch, fail_once)
    original_dispatch = app_module._dispatch_heavy_job
    dispatch_count = 0

    def defer_retry_dispatch(family: str, job_id: str, database: Path) -> None:
        nonlocal dispatch_count
        dispatch_count += 1
        if dispatch_count == 1:
            original_dispatch(family, job_id, database)

    monkeypatch.setattr(app_module, "_dispatch_heavy_job", defer_retry_dispatch)
    with _client(tmp_path) as client:
        first = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        ).json()
        resumable = _wait_for_panel_job_state(
            client, first["id"], status="RESUMABLE", attempt_count=1
        )
        assert resumable["completed_at"] is None
        assert resumable["error"] == "OSError: temporary archive read failure"

        retried = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        ).json()
        assert retried["id"] == first["id"]
        assert retried["status"] == "QUEUED"
        assert retried["phase"] == "QUEUED"
        assert retried["error"] is None
        assert any(
            item.get("attempt") == 1
            and item.get("error") == "OSError: temporary archive read failure"
            for item in retried["worker_history"]
        )

        monkeypatch.setattr(app_module, "_dispatch_heavy_job", original_dispatch)
        original_dispatch(
            "panel_robustness", first["id"], tmp_path / "studio.sqlite3"
        )
        completed = _wait_for_panel_job_state(
            client, first["id"], status="COMPLETED", attempt_count=2
        )

    assert calls == 2
    assert completed["completed_at"] is not None
    assert completed["phase"] == "SEALED"
    assert completed["error"] is None
    assert [
        item.get("attempt")
        for item in completed["worker_history"]
        if item.get("checkpoint") == "validated-request"
    ] == [1, 2]
    assert any(
        item.get("attempt") == 1
        and item.get("error") == "OSError: temporary archive read failure"
        for item in completed["worker_history"]
    )


def test_ticket130_concurrent_resubmissions_use_one_active_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_fixture_archive_index_only(tmp_path)
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    calls: list[int] = []
    calls_lock = Lock()
    retry_started = Event()
    release_retry = Event()

    def fail_once_then_wait(*_args, **_kwargs):
        with calls_lock:
            calls.append(len(calls) + 1)
            call_number = len(calls)
        if call_number == 1:
            raise OSError("temporary archive read failure")
        retry_started.set()
        release_retry.wait(5)
        return {
            "schema": "panel-regime-adverse-evidence/v1",
            "provenance": {"computed": True, "unverified_sections": []},
        }

    _install_fake_panel_job_execution(monkeypatch, fail_once_then_wait)
    with _client(tmp_path) as client:
        request = _job_request(tmp_path)
        created = client.post(
            "/api/studio/panel-robustness/jobs", json=request
        ).json()
        _wait_for_panel_job_state(
            client, created["id"], status="RESUMABLE", attempt_count=1
        )

        def resubmit() -> dict[str, Any]:
            return client.post(
                "/api/studio/panel-robustness/jobs", json=request
            ).json()

        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(resubmit)
                second = executor.submit(resubmit)
                assert retry_started.wait(3)
                first_result = first.result(timeout=3)
                second_result = second.result(timeout=3)
        finally:
            release_retry.set()

        assert first_result["id"] == created["id"]
        assert second_result["id"] == created["id"]
        completed = _wait_for_panel_job_state(
            client, created["id"], status="COMPLETED", attempt_count=2
        )

    assert len(calls) == 2
    assert completed["attempt_count"] == 2


def test_ticket130_stale_lease_cannot_publish_after_recovery_claim(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    job_id = "ticket130-stale-worker"
    request = app_module.PanelRobustnessJobRequest.model_validate(
        {
            "base": {"symbol": "BTCEUR"},
            "dataset_id": "ticket130-dataset",
            "start": START,
            "end": END,
            "analysis_interval": "1d",
        }
    )
    identity = app_module.PanelRobustnessJobIdentity(
        request="ticket130-request",
        proposed_dataset="ticket130-dataset",
        code="ticket130-code",
        configuration="ticket130-configuration",
        contract="ticket130-contract",
        cache_key="ticket130-cache",
    )
    job = app_module.PanelRobustnessJob(
        id=job_id,
        status="QUEUED",
        created_at=now,
        updated_at=now,
        progress=0,
        phase="QUEUED",
        request=request,
        identity=identity,
    )

    with SqliteStudioRunStore(database) as store:
        store.save_panel_robustness_job(job)
        store.register_heavy_job("panel_robustness", job_id, created_at=now)
        first_lease = store.claim_heavy_job(
            "panel_robustness",
            job_id,
            lease_token="ticket130-first-lease",
            now=now,
            lease_seconds=1,
        )
        assert first_lease is not None and first_lease.acquired
        first_attempt = store.begin_panel_robustness_attempt(
            job_id, lease_token="ticket130-first-lease", now=now
        )
        assert first_attempt is not None
        assert first_attempt.attempt_count == 1

        recovered_lease = store.claim_heavy_job(
            "panel_robustness",
            job_id,
            lease_token="ticket130-recovery-lease",
            now=now + timedelta(seconds=2),
        )
        assert recovered_lease is not None and recovered_lease.acquired
        second_attempt = store.begin_panel_robustness_attempt(
            job_id,
            lease_token="ticket130-recovery-lease",
            now=now + timedelta(seconds=2),
        )
        assert second_attempt is not None
        assert second_attempt.attempt_count == 2

        stale_completion = first_attempt.model_copy(
            update={
                "status": "COMPLETED",
                "updated_at": now + timedelta(seconds=3),
                "completed_at": now + timedelta(seconds=3),
                "phase": "SEALED",
                "progress": 100,
                "result": {"schema": "stale-result"},
            }
        )
        assert not store.save_panel_robustness_job_if_owned(
            stale_completion, lease_token="ticket130-first-lease"
        )
        expired_completion = second_attempt.model_copy(
            update={
                "status": "COMPLETED",
                "updated_at": now + timedelta(seconds=70),
                "completed_at": now + timedelta(seconds=70),
                "phase": "SEALED",
                "progress": 100,
                "result": {"schema": "expired-lease-result"},
            }
        )
        assert not store.save_panel_robustness_job_if_owned(
            expired_completion, lease_token="ticket130-recovery-lease"
        )
        current = store.get_panel_robustness_job(job_id)

    assert current is not None
    assert current.status == "RUNNING"
    assert current.attempt_count == 2
    assert current.result is None


def test_ticket130_startup_recovery_keeps_retry_budget_across_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_fixture_archive_index_only(tmp_path)
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    calls = 0

    def always_transient(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise OSError(f"temporary archive read failure {calls}")

    _install_fake_panel_job_execution(monkeypatch, always_transient)
    with _client(tmp_path) as client:
        created = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        ).json()
        first = _wait_for_panel_job_state(
            client, created["id"], status="RESUMABLE", attempt_count=1
        )
        assert first["max_attempts"] == 3

        resume_local_research_jobs()
        second = _wait_for_panel_job_state(
            client, created["id"], status="RESUMABLE", attempt_count=2
        )
        assert second["max_attempts"] == 3

        resume_local_research_jobs()
        exhausted = _wait_for_panel_job_state(
            client, created["id"], status="FAILED", attempt_count=3
        )
        assert exhausted["completed_at"] is not None
        assert "retry budget exhausted" in exhausted["error"].lower()

        resume_local_research_jobs()
        assert calls == 3
        assert exhausted["attempt_count"] == 3


def test_ticket130_legacy_resumable_job_gets_bounded_attempt_defaults() -> None:
    payload = {
        "id": "legacy-panel-job",
        "status": "RESUMABLE",
        "created_at": START,
        "updated_at": START,
        "started_at": START,
        "progress": 30,
        "phase": "FAILED",
        "worker_history": [{"phase": "FAILED", "checkpoint": "failure"}],
        "error": "OSError: legacy interrupted read",
        "request": {
            "base": {"symbol": "BTCEUR"},
            "dataset_id": "legacy-dataset",
            "start": START,
            "end": END,
            "analysis_interval": "1d",
        },
        "identity": {
            "request": "legacy-request",
            "proposed_dataset": "legacy-dataset",
            "code": "legacy-code",
            "configuration": "legacy-configuration",
            "contract": "legacy-contract",
            "cache_key": "legacy-cache",
        },
    }

    legacy = app_module.PanelRobustnessJob.model_validate(payload)

    assert legacy.attempt_count == 1
    assert legacy.max_attempts == 3


def _strip_identities(artifact: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(json.dumps(artifact))
    payload.pop("identity", None)
    payload.get("provenance", {}).pop("dataset_identities", None)
    payload.get("provenance", {}).pop("execution_budget", None)
    return payload


def test_ticket46_resampling_is_deterministic_and_has_its_own_identity() -> None:
    minutes = [
        Candle(
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=index),
            open=100.0 + index,
            high=100.0 + index,
            low=100.0 + index,
            close=100.0 + index,
            volume=1.0,
            index=index,
        )
        for index in range(1440 + 720)
    ]
    first = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="source-dataset",
        source_manifest_identity="source-manifest",
        partition_identities=["partition-a"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 2, 12, tzinfo=timezone.utc),
        candles=minutes,
        contract={
            "kind": "production-panel-resampling/v3",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm_version": "v2",
            "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )
    second = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="source-dataset",
        source_manifest_identity="source-manifest",
        partition_identities=["partition-a"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 2, 12, tzinfo=timezone.utc),
        candles=minutes,
        contract={
            "kind": "production-panel-resampling/v3",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm_version": "v2",
            "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert first["dataset_identity"] == second["dataset_identity"]
    assert first["dataset_identity"] != "source-manifest"
    assert first["range_identity"] == second["range_identity"]
    assert first["range_identity"] != "source-range"
    assert first["resampling"]["algorithm_version"] == "v2"
    assert first["resampling"]["source_range_identity"]
    assert len(first["records"]) == 1
    assert first["calendar"]["expected_bucket_count"] == 2
    assert first["calendar"]["observed_bucket_count"] == 1
    assert first["calendar"]["missing_bucket_starts"] == []
    assert (
        first["calendar"]["dropped_partial_bucket_start"] == "2025-01-02T00:00:00+00:00"
    )


@pytest.mark.parametrize(
    ("final_minutes", "expected_missing_minutes"),
    [(1439, 1), (1, 1439)],
)
def test_ticket131_aligned_final_day_with_minutes_is_emitted_and_gap_counted(
    final_minutes: int, expected_missing_minutes: int
) -> None:
    candles = [
        Candle(
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=minute),
            open=100.0 + minute,
            high=101.0 + minute,
            low=99.0 + minute,
            close=100.5 + minute,
            volume=1.0,
            index=minute,
        )
        for minute in range(1440)
    ]
    candles.extend(
        Candle(
            timestamp=datetime(2025, 1, 2, tzinfo=timezone.utc)
            + timedelta(minutes=minute),
            open=200.0 + minute,
            high=201.0 + minute,
            low=199.0 + minute,
            close=200.5 + minute,
            volume=1.0,
            index=1440 + minute,
        )
        for minute in range(final_minutes)
    )

    result = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="ticket131-source",
        source_manifest_identity="ticket131-manifest",
        partition_identities=["ticket131-partition"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 3, tzinfo=timezone.utc),
        candles=candles,
        contract={
            "kind": "production-panel-resampling/v3",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm_version": "v2",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert [row["timestamp"] for row in result["records"]] == [
        "2025-01-01T00:00:00+00:00",
        "2025-01-02T00:00:00+00:00",
    ]
    assert result["calendar"]["expected_bucket_count"] == 2
    assert result["calendar"]["observed_bucket_count"] == 2
    assert result["calendar"]["window_start"] == "2025-01-01T00:00:00+00:00"
    assert result["calendar"]["window_end_exclusive"] == "2025-01-03T00:00:00+00:00"
    assert result["calendar"]["missing_bucket_starts"] == []
    assert result["calendar"]["dropped_partial_bucket_start"] is None
    assert result["calendar"]["coverage_complete"] is True
    assert result["calendar"]["sub_daily_gap_days"] == 1
    assert result["calendar"]["sub_daily_gap_minutes"] == expected_missing_minutes


def test_ticket131_aligned_zero_minute_final_day_remains_a_daily_gap() -> None:
    candles = [
        Candle(
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=minute),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=1.0,
            index=minute,
        )
        for minute in range(1440)
    ]

    result = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="ticket131-source",
        source_manifest_identity="ticket131-manifest",
        partition_identities=["ticket131-partition"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 3, tzinfo=timezone.utc),
        candles=candles,
        contract={
            "kind": "production-panel-resampling/v3",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm_version": "v2",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert result["calendar"]["expected_bucket_count"] == 2
    assert result["calendar"]["observed_bucket_count"] == 1
    assert result["calendar"]["missing_bucket_starts"] == [
        "2025-01-02T00:00:00+00:00"
    ]
    assert result["calendar"]["dropped_partial_bucket_start"] is None
    assert result["calendar"]["coverage_complete"] is False
    assert result["calendar"]["sub_daily_gap_days"] == 0
    assert result["calendar"]["sub_daily_gap_minutes"] == 0


def test_ticket131_unaligned_empty_final_bucket_is_disclosed_as_dropped() -> None:
    candles = [
        Candle(
            timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=minute),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=1.0,
            index=minute,
        )
        for minute in range(1440)
    ]

    result = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="ticket131-source",
        source_manifest_identity="ticket131-manifest",
        partition_identities=["ticket131-partition"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 2, 12, tzinfo=timezone.utc),
        candles=candles,
        contract={
            "kind": "production-panel-resampling/v3",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm_version": "v2",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert result["calendar"]["expected_bucket_count"] == 2
    assert result["calendar"]["observed_bucket_count"] == 1
    assert result["calendar"]["missing_bucket_starts"] == []
    assert result["calendar"]["dropped_partial_bucket_start"] == (
        "2025-01-02T00:00:00+00:00"
    )
    assert result["calendar"]["coverage_complete"] is True
    assert result["calendar"]["sub_daily_gap_days"] == 0
    assert result["calendar"]["sub_daily_gap_minutes"] == 0


def test_ticket46_gap_metadata_propagates_into_ticket17_regime_coverage() -> None:
    base = _panel_fixture_base()
    proposed = str(base["symbol"])
    base["panel_data"][proposed]["calendar"] = {
        "coverage_complete": False,
        "coverage_note": "resampled 1d calendar contains missing bucket(s): 2020-01-15T00:00:00+00:00",
        "window_start": "2020-01-01T00:00:00+00:00",
        "window_end_exclusive": "2022-11-01T00:00:00+00:00",
        "expected_bucket_count": 60,
        "observed_bucket_count": 59,
        "missing_bucket_starts": ["2020-01-15T00:00:00+00:00"],
        "dropped_partial_bucket_start": None,
        "sub_daily_gap_days": 1,
        "sub_daily_gap_minutes": 1,
        "window_admission": "analysis-interval-coverage/v1",
    }
    base["data"]["calendar"] = dict(base["panel_data"][proposed]["calendar"])

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["provenance"]["computed"] is True, artifact["panel"][
        "symbol_results"
    ]
    assert artifact["regimes"]["coverage_complete"] is False
    assert artifact["regimes"]["calendar_gap_facts"] == {
        "window_start": "2020-01-01T00:00:00+00:00",
        "window_end_exclusive": "2022-11-01T00:00:00+00:00",
        "calendar_scope_verified": True,
        "expected_bucket_count": 60,
        "observed_bucket_count": 59,
        "missing_bucket_starts": ["2020-01-15T00:00:00+00:00"],
        "dropped_partial_bucket_start": None,
        "coverage_complete": False,
        "sub_daily_gap_days": 1,
        "sub_daily_gap_minutes": 1,
        "window_admission": "analysis-interval-coverage/v1",
    }
    assert artifact["data_window_contracts"][proposed]["development"][
        "calendar_facts"
    ]["sub_daily_gap_minutes"] == 1
    assert "missing bucket" in artifact["regimes"]["coverage_note"]
    assert artifact["gates"]["regime_coverage_complete"]["passed"] is False


def test_ticket46_resolution_includes_a_distinct_proposed_symbol() -> None:
    archive = {
        "datasets": [
            {
                "symbol": symbol,
                "dataset_id": _dataset_id(symbol),
                "verified_ranges": [
                    {"start": START.isoformat(), "end": END.isoformat()}
                ],
                "partitions": [
                    {
                        "active": True,
                        "coverage_start": START.isoformat(),
                        "coverage_end": END.isoformat(),
                        "partition_id": f"{symbol}-partition",
                    }
                ],
            }
            for symbol in (*PANEL_SYMBOLS, "DOGEEUR")
        ]
    }
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest(
            base={"symbol": "DOGEEUR"},
            dataset_id=_dataset_id("DOGEEUR"),
            start=START,
            end=END,
            analysis_interval="1d",
        ),
        archive,
    )

    assert resolved.proposed_symbol == "DOGEEUR"
    assert tuple(PANEL_SYMBOLS) == resolved.canonical_panel_symbols
    assert "DOGEEUR" in resolved.evaluation_symbols
    assert len(resolved.evaluation_symbols) == len(PANEL_SYMBOLS) + 1


def test_ticket46_resolution_binds_archive_assets_and_rejects_explicit_conflicts(
    tmp_path: Path,
) -> None:
    import backend.panel_robustness_jobs as panel_jobs

    archive = _write_fixture_archive_index_only(tmp_path)
    dataset_id = _dataset_id("BTCEUR")
    base_request = {
        "dataset_id": dataset_id,
        "start": START,
        "end": END,
        "analysis_interval": "1d",
    }

    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest(
            **base_request,
            base={"symbol": "BTCEUR"},
        ),
        archive,
    )
    assert resolved.specification["base_asset"] == "BTC"
    assert resolved.specification["quote_asset"] == "EUR"
    normalized = panel_jobs.request_with_admitted_assets(
        app_module.PanelRobustnessJobRequest(
            **base_request,
            base={"symbol": "BTCEUR"},
        ),
        resolved,
    )
    reloaded = app_module.PanelRobustnessJobRequest.model_validate_json(
        normalized.model_dump_json()
    )
    assert reloaded.base.quote_asset == "EUR"
    assert reloaded.base.base_asset == "BTC"
    revalidated = resolve_panel_robustness_request(reloaded, archive)
    assert revalidated.specification["base_asset"] == "BTC"
    assert revalidated.specification["quote_asset"] == "EUR"

    with pytest.raises(
        ValueError, match="conflicts with production dataset quote asset EUR"
    ):
        resolve_panel_robustness_request(
            app_module.PanelRobustnessJobRequest(
                **base_request,
                base={"symbol": "BTCEUR", "quote_asset": "USDT"},
            ),
            archive,
        )

    inconsistent_archive = json.loads(json.dumps(archive))
    btc = next(
        item for item in inconsistent_archive["datasets"] if item["symbol"] == "BTCEUR"
    )
    btc["base_asset"] = "ETH"
    with pytest.raises(ValueError, match="symbol conflicts with its base/quote"):
        resolve_panel_robustness_request(
            app_module.PanelRobustnessJobRequest(
                **base_request,
                base={"symbol": "BTCEUR"},
            ),
            inconsistent_archive,
        )


def test_ticket46_panel_specs_keep_each_admitted_base_asset_in_cycle_provenance() -> (
    None
):
    from gridlab.api.facade import run_backtest
    from gridlab.research.panel_robustness import _spec_for

    base = _panel_fixture_base()
    records = [
        {
            "timestamp": (START + timedelta(days=index)).isoformat(),
            "open": opening,
            "high": high,
            "low": low,
            "close": close,
            "volume": 10.0,
        }
        for index, (opening, high, low, close) in enumerate(
            [
                (100.0, 101.0, 99.0, 100.0),
                (100.0, 101.0, 59.0, 60.0),
                (60.0, 101.0, 59.0, 100.0),
                (100.0, 101.0, 59.0, 60.0),
                (60.0, 101.0, 59.0, 100.0),
            ]
        )
    ]
    btc_spec = _spec_for(base, "BTCEUR", records)
    eth_spec = _spec_for(base, "ETHEUR", records)
    assert (btc_spec["base_asset"], btc_spec["quote_asset"]) == ("BTC", "EUR")
    assert (eth_spec["base_asset"], eth_spec["quote_asset"]) == ("ETH", "EUR")

    btc_result = run_backtest(btc_spec, include_paired_cycle_evidence=True)
    eth_result = run_backtest(eth_spec, include_paired_cycle_evidence=True)
    btc_cycles = btc_result["paired_cycle_provenance"]
    eth_cycles = eth_result["paired_cycle_provenance"]
    assert btc_cycles["available"] is True
    assert eth_cycles["available"] is True
    assert btc_cycles["run_id"] != eth_cycles["run_id"]


def test_ticket46_panel_missing_asset_identity_cannot_fall_back_to_symbol_suffix() -> (
    None
):
    from gridlab.api.facade import run_backtest
    from gridlab.research.panel_robustness import _spec_for

    base = _panel_fixture_base()
    base["panel_contract"]["asset_metadata"].pop("ETHUSDT", None)
    records = [
        {
            "timestamp": (START + timedelta(days=index)).isoformat(),
            "open": 100.0,
            "high": 110.0,
            "low": 90.0,
            "close": 100.0,
            "volume": 10.0,
        }
        for index in range(3)
    ]
    spec = _spec_for(base, "ETHUSDT", records)
    assert spec["data"]["symbol_metadata"]["asset_identity_status"] == "unavailable"
    result = run_backtest(spec, include_paired_cycle_evidence=True)
    assert result["paired_cycle_provenance"]["available"] is False

    from gridlab.research.panel_robustness import panel_regime_adverse_evidence

    panel_base = _panel_fixture_base()
    panel_base["panel_contract"]["asset_metadata"].pop("ETHEUR")
    artifact = panel_regime_adverse_evidence(panel_base)
    assert artifact["provenance"]["computed"] is False
    assert "panel.symbol_results" in artifact["provenance"]["unverified_sections"]
    eth = next(
        item
        for item in artifact["panel"]["symbol_results"]
        if item["symbol"] == "ETHEUR"
    )
    assert eth["status"] == "UNVERIFIED_ASSET_IDENTITY"

    inconsistent = _panel_fixture_base()
    inconsistent["panel_contract"]["asset_metadata"]["ETHEUR"]["base_asset"] = "BTC"
    inconsistent_artifact = panel_regime_adverse_evidence(inconsistent)
    assert inconsistent_artifact["provenance"]["computed"] is False
    assert (
        "panel.symbol_results"
        in inconsistent_artifact["provenance"]["unverified_sections"]
    )
    inconsistent_eth = next(
        item
        for item in inconsistent_artifact["panel"]["symbol_results"]
        if item["symbol"] == "ETHEUR"
    )
    assert inconsistent_eth["status"] == "UNVERIFIED_ASSET_IDENTITY"


def test_ticket101_partial_holdout_coverage_keeps_development_admitted() -> None:
    short_end = datetime(2024, 6, 1, tzinfo=timezone.utc)
    archive = {
        "datasets": [
            {
                "symbol": symbol,
                "dataset_id": _dataset_id(symbol),
                "verified_ranges": [
                    {
                        "start": START.isoformat(),
                        "end": (short_end if symbol == "ADAEUR" else END).isoformat(),
                    }
                ],
                "partitions": [
                    {
                        "active": True,
                        "coverage_start": START.isoformat(),
                        "coverage_end": (
                            short_end if symbol == "ADAEUR" else END
                        ).isoformat(),
                        "partition_id": f"{symbol}-partition",
                    }
                ],
            }
            for symbol in PANEL_SYMBOLS
        ]
    }
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest(
            base={"symbol": "BTCEUR"},
            dataset_id=_dataset_id("BTCEUR"),
            start=START,
            end=END,
            analysis_interval="1d",
        ),
        archive,
    )

    missing = next(item for item in resolved.symbols if item.symbol == "ADAEUR")
    assert missing.status == "VERIFIED"
    assert missing.holdout_status == "NOT_READY"
    assert missing.reason is None


def test_ticket46_production_job_with_insufficient_coverage_completes_incomplete(
    tmp_path: Path,
) -> None:
    short_end = datetime(2022, 1, 1, tzinfo=timezone.utc)
    _write_fixture_archive_index_only(tmp_path, end=short_end)

    with _client(tmp_path) as client:
        created = client.post(
            "/api/studio/panel-robustness/jobs", json=_job_request(tmp_path)
        )
        assert created.status_code == 202, created.text
        job = _wait_for_job(client, created.json()["id"])

    assert job["status"] == "COMPLETED"
    assert job["result"]["provenance"]["computed"] is False
    assert "panel.symbol_results" in job["result"]["provenance"]["unverified_sections"]
    assert "regimes.cells" in job["result"]["provenance"]["unverified_sections"]
    assert job["result"]["panel"]["breadth_rule"]["passed"] is False
    assert job["result"]["studio_seam"]["failure_reasons"]


def test_ticket46_panel_job_cancellation_and_resume_are_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "studio.sqlite3"
    # Startup recovery must inspect only this test's isolated store. Reusing the
    # developer's default Studio database can resume unrelated real archive jobs.
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(database))
    release = Event()
    worker_returned = Event()
    producer_calls = 0

    monkeypatch.setattr(
        app_module,
        "resolve_panel_robustness_request",
        lambda *_args, **_kwargs: type(
            "Resolved",
            (),
            {
                "specification": {"symbol": "BTCEUR"},
                "proposed_symbol": "BTCEUR",
                "canonical_panel_symbols": tuple(PANEL_SYMBOLS),
                "evaluation_symbols": tuple(PANEL_SYMBOLS),
                "window_start": START,
                "window_end": END,
                "development_end": END,
                "qualification_track": "symbol_specific",
                "qualification_policy_id": "candidate-qualification-policy/v1",
                "resampling_contract": {},
                "symbols": (),
            },
        )(),
    )
    monkeypatch.setattr(
        app_module,
        "build_panel_robustness_base",
        lambda *_args, **_kwargs: {
            "symbol": "BTCEUR",
            "data": {"kind": "dataframe", "records": []},
            "panel_data": {},
        },
    )

    def fake_run(*_args, **_kwargs):
        nonlocal producer_calls
        producer_calls += 1
        try:
            release.wait(2)
            return {
                "schema": "panel-regime-adverse-evidence/v1",
                "provenance": {"computed": True, "unverified_sections": []},
            }
        finally:
            worker_returned.set()

    monkeypatch.setattr(service, "run_panel_robustness_evidence", fake_run)

    class FakeRepository:
        def get(self, **_kwargs: object) -> dict[str, object]:
            return {"datasets": []}

    def fake_repository() -> FakeRepository:
        return FakeRepository()

    app.dependency_overrides[studio_production_panel_repository] = fake_repository
    # The route uses the FastAPI dependency override; the detached worker calls
    # the module factory directly, so both seams must receive the same fake.
    monkeypatch.setattr(
        app_module, "studio_production_panel_repository", fake_repository
    )

    def override_store() -> Iterator[SqliteStudioRunStore]:
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/studio/panel-robustness/jobs",
                json={
                    "base": {"symbol": "BTCEUR"},
                    "dataset_id": "dataset",
                    "start": START.isoformat(),
                    "end": END.isoformat(),
                    "analysis_interval": "1d",
                },
            ).json()
            for _ in range(100):
                running = client.get(
                    f"/api/studio/panel-robustness/jobs/{created['id']}"
                ).json()
                if running["phase"] in {"REPLAYING", "RESOLVING_PANEL"}:
                    break
                time.sleep(0.02)
            cancelled = client.post(
                f"/api/studio/panel-robustness/jobs/{created['id']}/cancel"
            ).json()
            assert cancelled["status"] == "CANCELLED"
            release.set()
        assert worker_returned.wait(2)

        for _ in range(100):
            with SqliteStudioRunStore(database) as store:
                finished = store.get_panel_robustness_job(created["id"])
            if finished and finished.capacity and finished.capacity.state == "RELEASED":
                break
            time.sleep(0.02)
        assert finished is not None
        assert finished.status == "CANCELLED"

        resume_local_research_jobs()
        with SqliteStudioRunStore(database) as store:
            recovered = store.get_panel_robustness_job(created["id"])
        assert recovered is not None
        assert recovered.status == "CANCELLED"
        assert recovered.result is None
        assert producer_calls == 1
    finally:
        app.dependency_overrides.clear()


def test_ticket46_production_job_completes_with_computed_true(
    production_archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fast_base(resolved, _repository, **_kwargs):
        base = _panel_fixture_base()
        shift = resolved.window_start - START
        for payload in base["panel_data"].values():
            for record in payload["records"]:
                record["timestamp"] = (
                    datetime.fromisoformat(record["timestamp"]) + shift
                ).isoformat()
        contract = {
            **resolved.resampling_contract,
            "canonical_panel_symbols": list(resolved.canonical_panel_symbols),
            "evaluation_symbols": list(resolved.evaluation_symbols),
            "asset_metadata": {
                item.symbol: {
                    "base_asset": item.base_asset,
                    "quote_asset": item.quote_asset,
                }
                for item in resolved.symbols
            },
            "coverage_window": {
                "start": resolved.window_start.isoformat(),
                "end": resolved.window_end.isoformat(),
            },
        }
        for symbol, payload in base["panel_data"].items():
            payload["dataset_identity"] = f"resampled:{symbol}"
            payload["calendar"] = {
                "coverage_complete": True,
                "coverage_note": "resampled 1d calendar is complete",
            }
            payload["resampling"] = contract
        base["data"] = base["panel_data"][resolved.proposed_symbol]
        base["panel_contract"] = contract
        return base

    monkeypatch.setattr(app_module, "build_panel_robustness_base", fast_base)
    with _client(production_archive) as client:
        created = client.post(
            "/api/studio/panel-robustness/jobs",
            json=_job_request(production_archive),
        )
        assert created.status_code == 202, created.text
        job = _wait_for_job(client, created.json()["id"])

    assert job["status"] == "COMPLETED"
    assert job["result"]["provenance"]["computed"] is True, json.dumps(
        job["result"]["economics"], sort_keys=True
    )
    assert job["result"]["provenance"]["unverified_sections"] == []


def test_ticket46_production_path_distinguishes_materially_different_configs(
    production_archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fast_base(resolved, _repository, **_kwargs):
        base = _panel_fixture_base()
        shift = resolved.window_start - START
        for payload in base["panel_data"].values():
            for record in payload["records"]:
                record["timestamp"] = (
                    datetime.fromisoformat(record["timestamp"]) + shift
                ).isoformat()
        contract = {
            **resolved.resampling_contract,
            "canonical_panel_symbols": list(resolved.canonical_panel_symbols),
            "evaluation_symbols": list(resolved.evaluation_symbols),
            "asset_metadata": {
                item.symbol: {
                    "base_asset": item.base_asset,
                    "quote_asset": item.quote_asset,
                }
                for item in resolved.symbols
            },
            "coverage_window": {
                "start": resolved.window_start.isoformat(),
                "end": resolved.window_end.isoformat(),
            },
        }
        requested = resolved.specification
        base["grid"] = dict(requested.get("grid") or base["grid"])
        base["sizing"] = dict(requested.get("sizing") or base["sizing"])
        for symbol, payload in base["panel_data"].items():
            payload["dataset_identity"] = f"resampled:{symbol}"
            payload["calendar"] = {
                "coverage_complete": True,
                "coverage_note": "resampled 1d calendar is complete",
            }
            payload["resampling"] = contract
        base["data"] = base["panel_data"][resolved.proposed_symbol]
        base["panel_contract"] = contract
        return base

    monkeypatch.setattr(app_module, "build_panel_robustness_base", fast_base)
    with _client(production_archive) as client:
        first = _wait_for_job(
            client,
            client.post(
                "/api/studio/panel-robustness/jobs",
                json=_job_request(production_archive, levels=10, quote_size=20.0),
            ).json()["id"],
        )
        second = _wait_for_job(
            client,
            client.post(
                "/api/studio/panel-robustness/jobs",
                json=_job_request(production_archive, levels=16, quote_size=35.0),
            ).json()["id"],
        )

    assert first["result"]["provenance"]["computed"] is True
    assert second["result"]["provenance"]["computed"] is True
    assert _strip_identities(first["result"]) != _strip_identities(second["result"])
    left = first["result"]["economics"]
    right = second["result"]["economics"]
    # These folds change returns without closing a positive paired cycle.
    for metric in ("flow_adjusted_total_result", "proposed_symbol_rolling_result"):
        assert left[metric]["value"] != pytest.approx(right[metric]["value"])
    benchmark = "buy_and_hold_base_appreciation"
    assert left[benchmark]["value"] == right[benchmark]["value"]
    for economics in (left, right):
        paired = economics["positive_realized_paired_cycle_evidence"]
        assert paired["cycle_provenance"]["computed"] is True
        assert paired["cycles"] == paired["value"] == 0


def test_ticket46_real_production_loader_path_yields_computed_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    short_end = datetime(2025, 3, 1, tzinfo=timezone.utc)
    _write_fixture_archive(tmp_path, start=short_start, end=short_end)

    import backend.panel_robustness_jobs as pr_jobs

    panel_module = importlib.import_module("gridlab.research.panel_robustness")
    wf_module = importlib.import_module("gridlab.research.walk_forward")

    for module in (wf_module, panel_module, pr_jobs):
        monkeypatch.setattr(module, "TRAIN_MONTHS", 2)
        monkeypatch.setattr(module, "TEST_MONTHS", 3)
        monkeypatch.setattr(module, "ROLLING_FOLDS", 4)
    monkeypatch.setattr(panel_module, "REQUIRED_MONTHS", 24)
    monkeypatch.setattr(pr_jobs, "REQUIRED_MONTHS", 24)

    request = _job_request(tmp_path)
    request["base"]["grid"].update(lower=98.0, upper=102.0)
    request["end"] = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    with _client(tmp_path) as client:
        created = client.post("/api/studio/panel-robustness/jobs", json=request)
        assert created.status_code == 202, created.text
        job = _wait_for_job(client, created.json()["id"])

    assert job["status"] == "COMPLETED", job.get("error")
    assert job["request"]["base"]["base_asset"] == "BTC"
    assert job["request"]["base"]["quote_asset"] == "EUR"
    assert job["result"]["provenance"]["computed"] is True, json.dumps(
        job["result"]["economics"], sort_keys=True
    )
    assert job["result"]["provenance"]["unverified_sections"] == []


def test_ticket101_panel_route_runs_development_when_holdout_is_not_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_start = datetime(2023, 11, 1, tzinfo=timezone.utc)
    development_end = datetime(2024, 1, 1, tzinfo=timezone.utc)
    source_end = datetime(2024, 11, 1, tzinfo=timezone.utc)
    _write_fixture_archive(tmp_path, start=source_start, end=development_end)

    import backend.panel_robustness_jobs as pr_jobs

    panel_module = importlib.import_module("gridlab.research.panel_robustness")
    wf_module = importlib.import_module("gridlab.research.walk_forward")
    for module in (wf_module, panel_module, pr_jobs):
        monkeypatch.setattr(module, "TRAIN_MONTHS", 1)
        monkeypatch.setattr(module, "TEST_MONTHS", 1)
        monkeypatch.setattr(module, "ROLLING_FOLDS", 1)
    monkeypatch.setattr(panel_module, "REQUIRED_MONTHS", 12)
    monkeypatch.setattr(pr_jobs, "REQUIRED_MONTHS", 12)

    request = _job_request(tmp_path)
    request["start"] = source_start.isoformat()
    request["end"] = source_end.isoformat()
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest.model_validate(request),
        service.read_synchronized_production_archive(tmp_path),
    )
    assert [
        (item.symbol, item.status, item.holdout_status) for item in resolved.symbols
    ] == [(symbol, "VERIFIED", "NOT_READY") for symbol in PANEL_SYMBOLS], [
        (item.symbol, item.status, item.reason) for item in resolved.symbols
    ]
    with _client(tmp_path) as client:
        created = client.post("/api/studio/panel-robustness/jobs", json=request)
        assert created.status_code == 202, created.text
        job = _wait_for_job(client, created.json()["id"])

    assert job["status"] == "COMPLETED", job.get("error")
    artifact = job["result"]
    contract = artifact["data_window_contracts"]["BTCEUR"]
    assert artifact["provenance"]["computed"] is True
    assert contract["development"]["status"] == "READY"
    assert contract["development"]["end_exclusive"] == development_end.isoformat()
    assert contract["locked_holdout"]["start"] == development_end.isoformat()
    assert contract["locked_holdout"]["end_exclusive"] == source_end.isoformat()
    assert contract["locked_holdout"]["status"] == "NOT_EVALUATED"
    assert contract["locked_holdout"]["archive_status"] == "NOT_READY"
    assert (
        contract["development"]["engine_input_max_timestamp"]
        < development_end.isoformat()
    )


def test_ticket59_panel_input_never_snapshots_ready_locked_holdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.panel_robustness_jobs as pr_jobs

    source_start = datetime(2021, 7, 1, tzinfo=timezone.utc)
    development_end = datetime(2024, 5, 1, tzinfo=timezone.utc)
    source_end = datetime(2025, 3, 1, tzinfo=timezone.utc)
    development_candles = [
        Candle(
            timestamp=datetime(year, month, 1, tzinfo=timezone.utc),
            open=100.0 + index,
            high=102.0 + index,
            low=99.0 + index,
            close=101.0 + index,
            volume=10.0,
            index=index,
        )
        for index, (year, month) in enumerate(
            (2021 + (6 + offset) // 12, (6 + offset) % 12 + 1) for offset in range(34)
        )
    ]
    snapshots: list[tuple[str, datetime, datetime]] = []

    class DevelopmentOnlyRepository:
        def create_analysis_snapshot(
            self, dataset_id: str, start: datetime, end: datetime
        ) -> dict[str, Any]:
            snapshots.append((dataset_id, start, end))
            return {
                "manifest_path": "development-only.manifest.json",
                "manifest_sha256": "development-manifest-identity",
                "partition_identities": ["development-partition"],
            }

    monkeypatch.setattr(
        pr_jobs,
        "iter_production_analysis_snapshot_candles",
        lambda _path: iter(development_candles),
    )
    resolved = ResolvedPanelRobustnessExecution(
        specification={"symbol": "BTCEUR", "initial_cash": 250.0},
        proposed_symbol="BTCEUR",
        canonical_panel_symbols=("BTCEUR",),
        evaluation_symbols=("BTCEUR",),
        window_start=source_start,
        window_end=source_end,
        resampling_contract={
            "kind": "production-panel-resampling/v1",
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm": "ohlcv_utc_bucket_aggregation",
            "algorithm_version": "v1",
            "aggregation_boundary": "utc_day_start",
            "aggregation_timezone": "UTC",
            "window_start": source_start.isoformat(),
            "window_end": development_end.isoformat(),
        },
        symbols=(
            ResolvedPanelSymbol(
                symbol="BTCEUR",
                dataset_id="source-dataset-59",
                partition_identities=("development-partition",),
                status="VERIFIED",
                holdout_status="READY",
            ),
        ),
    )

    base = build_panel_robustness_base(resolved, DevelopmentOnlyRepository())
    series = base["panel_data"]["BTCEUR"]

    assert snapshots == [("source-dataset-59", source_start, development_end)]
    assert series["holdout_archive_status"] == "READY"
    assert series["records"]
    assert all(
        datetime.fromisoformat(record["timestamp"]) < development_end
        for record in series["records"]
    )
    locked_holdout = series["development_holdout_contract"]["locked_holdout"]
    contract = series["development_holdout_contract"]
    assert contract["source"]["records_scope"] == "development_only"
    assert "dataset_identity" not in contract["source"]
    assert contract["source_dataset_identity"] == series["dataset_identity"]
    assert contract["source_range_identity"] == series["range_identity"]
    assert (
        contract["source_sequence_identity"]
        == series["resampling"]["sequence_identity"]
    )
    assert contract["development_snapshot"] == {
        "start": source_start.isoformat(),
        "end_exclusive": development_end.isoformat(),
        "dataset_identity": series["dataset_identity"],
        "range_identity": series["range_identity"],
        "sequence_identity": series["resampling"]["sequence_identity"],
    }
    assert locked_holdout["status"] == "NOT_EVALUATED"
    assert locked_holdout["values_read"] is False
    assert locked_holdout["values_exposed"] is False
    assert "dataset_identity" not in locked_holdout

    from gridlab.research.panel_robustness import _development_panel_data

    _, accepted_contracts = _development_panel_data(base, ("BTCEUR",))
    assert accepted_contracts["BTCEUR"]["development"]["status"] == "READY"


def test_ticket59_panel_identity_cannot_reuse_ticket46_full_window_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backend.panel_robustness_jobs as pr_jobs

    archive = _write_fixture_archive_index_only(tmp_path)
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest.model_validate(_job_request(tmp_path)),
        archive,
    )
    development_only_identity = identity_for(resolved)
    monkeypatch.setattr(
        pr_jobs,
        "PANEL_ROBUSTNESS_JOB_CODE_IDENTITY",
        "gridlab/ticket-46/panel-robustness-job/v1",
    )
    ticket46_identity = identity_for(resolved)

    assert development_only_identity.code == (
        "gridlab/ticket-59/development-only-panel-robustness-job/v12"
    )
    assert development_only_identity.cache_key != ticket46_identity.cache_key


def test_ticket131_resampling_identity_invalidates_legacy_panel_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backend.panel_robustness_jobs as pr_jobs

    archive = _write_fixture_archive_index_only(tmp_path)
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest.model_validate(_job_request(tmp_path)),
        archive,
    )

    current_identity = identity_for(resolved)
    legacy_resolved = replace(
        resolved,
        resampling_contract={
            **resolved.resampling_contract,
            "kind": "production-panel-resampling/v2",
            "algorithm_version": "v1",
        },
    )
    monkeypatch.setattr(
        pr_jobs,
        "PANEL_ROBUSTNESS_JOB_CODE_IDENTITY",
        "gridlab/ticket-59/development-only-panel-robustness-job/v9",
    )
    legacy_identity = identity_for(legacy_resolved)

    assert resolved.resampling_contract["kind"] == "production-panel-resampling/v3"
    assert resolved.resampling_contract["algorithm_version"] == "v2"
    assert current_identity.code == (
        "gridlab/ticket-59/development-only-panel-robustness-job/v12"
    )
    assert current_identity.cache_key != legacy_identity.cache_key


def test_ticket134_concentration_policy_identity_invalidates_panel_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backend.panel_robustness_jobs as pr_jobs

    archive = _write_fixture_archive_index_only(tmp_path)
    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest.model_validate(_job_request(tmp_path)),
        archive,
    )

    current_identity = identity_for(resolved)
    monkeypatch.setattr(
        pr_jobs,
        "TICKET17_CONCENTRATION_GATE_ID",
        "ticket17-symbol-month-share-35/v1",
    )
    superseded_policy_identity = identity_for(resolved)

    assert current_identity.code == (
        "gridlab/ticket-59/development-only-panel-robustness-job/v12"
    )
    assert current_identity.cache_key != superseded_policy_identity.cache_key


def test_ticket135_qualification_track_and_policy_are_durable_cache_identity(
    tmp_path: Path,
) -> None:
    archive = _write_fixture_archive_index_only(tmp_path)
    default_request = app_module.PanelRobustnessJobRequest.model_validate(
        _job_request(tmp_path)
    )
    assert default_request.qualification_track == "symbol_specific"
    assert default_request.qualification_policy_id == "candidate-qualification-policy/v1"

    default_resolved = resolve_panel_robustness_request(default_request, archive)
    generalization_request = default_request.model_copy(
        update={"qualification_track": "cross_symbol_generalization"}
    )
    generalization_resolved = resolve_panel_robustness_request(
        generalization_request, archive
    )

    default_identity = identity_for(default_resolved)
    generalization_identity = identity_for(generalization_resolved)
    next_policy_identity = identity_for(
        replace(default_resolved, qualification_policy_id="candidate-qualification-policy/v2")
    )

    assert default_identity.request != generalization_identity.request
    assert default_identity.cache_key != generalization_identity.cache_key
    assert default_identity.request != next_policy_identity.request
    assert default_identity.cache_key != next_policy_identity.cache_key
    with pytest.raises(ValueError):
        app_module.PanelRobustnessJobRequest.model_validate(
            {
                **_job_request(tmp_path),
                "qualification_policy_id": "candidate-qualification-policy/v2",
            }
        )


def test_ticket102_reduced_scale_panel_route_binds_different_real_configurations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fixture archive + two-month development / one-fold route; not full-scale evidence."""
    source_start = datetime(2023, 11, 1, tzinfo=timezone.utc)
    development_end = datetime(2025, 1, 1, tzinfo=timezone.utc)
    source_end = datetime(2025, 11, 1, tzinfo=timezone.utc)
    _write_fixture_archive(tmp_path, start=source_start, end=development_end)

    import backend.panel_robustness_jobs as pr_jobs

    panel_module = importlib.import_module("gridlab.research.panel_robustness")
    wf_module = importlib.import_module("gridlab.research.walk_forward")
    for module in (wf_module, panel_module, pr_jobs):
        monkeypatch.setattr(module, "TRAIN_MONTHS", 2)
        monkeypatch.setattr(module, "TEST_MONTHS", 3)
        monkeypatch.setattr(module, "ROLLING_FOLDS", 4)
    monkeypatch.setattr(panel_module, "REQUIRED_MONTHS", 24)
    monkeypatch.setattr(pr_jobs, "REQUIRED_MONTHS", 24)

    first_request = _job_request(tmp_path, levels=10, quote_size=20.0)
    first_request["base"]["grid"].update(lower=98.0, upper=102.0)
    first_request["start"] = source_start.isoformat()
    first_request["end"] = source_end.isoformat()
    second_request = _job_request(tmp_path, levels=16, quote_size=35.0)
    second_request["base"]["grid"].update(lower=98.0, upper=102.0)
    second_request["start"] = source_start.isoformat()
    second_request["end"] = source_end.isoformat()

    with _client(tmp_path) as client:
        first_response = client.post(
            "/api/studio/panel-robustness/jobs", json=first_request
        )
        second_response = client.post(
            "/api/studio/panel-robustness/jobs", json=second_request
        )
        assert first_response.status_code == 202, first_response.text
        assert second_response.status_code == 202, second_response.text
        first = _wait_for_job(client, first_response.json()["id"])
        second = _wait_for_job(client, second_response.json()["id"])

    assert first["status"] == second["status"] == "COMPLETED"
    first_artifact = first["result"]
    second_artifact = second["result"]
    assert first_artifact["provenance"]["computed"] is True, first_artifact[
        "provenance"
    ]["unverified_sections"]
    assert second_artifact["provenance"]["computed"] is True
    proposed_contract = first_artifact["data_window_contracts"]["BTCEUR"]
    analysis_contract = proposed_contract["analysis_input_contract"]
    assert analysis_contract["schema"] == "ticket17-analysis-input/v1"
    assert analysis_contract["symbol"] == "BTCEUR"
    assert analysis_contract["source_dataset_id"] == _dataset_id("BTCEUR")
    assert analysis_contract["source_manifest_identity"]
    assert analysis_contract["source_partition_identities"]
    assert proposed_contract["derivation_policy"] == (
        "ticket17-production-analysis-calendar-slice/v2"
    )
    assert analysis_contract["resampled_series_dataset_identity"] == (
        proposed_contract["development_snapshot"]["dataset_identity"]
    )
    assert analysis_contract["resampled_series_range_identity"] == (
        proposed_contract["development_snapshot"]["range_identity"]
    )
    assert analysis_contract["resampling_contract_identity"]
    assert (
        first_artifact["identity"]["execution_configuration_identity"]
        != (second_artifact["identity"]["execution_configuration_identity"])
    )
    assert _strip_identities(first_artifact) != _strip_identities(second_artifact)
    first_panel_returns = {
        item["symbol"]: item.get("flow_adjusted_return")
        for item in first_artifact["panel"]["symbol_results"]
    }
    second_panel_returns = {
        item["symbol"]: item.get("flow_adjusted_return")
        for item in second_artifact["panel"]["symbol_results"]
    }
    assert first_panel_returns != second_panel_returns, (
        first_panel_returns,
        second_panel_returns,
    )


def test_ticket129_real_ticket16_and_ticket17_reach_candidate_decision_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use actual reduced-scale producers, binding, route adapter, and decision policy."""
    import copy

    import backend.app as candidate_app
    import backend.research_candidate_decision as candidate_policy
    import backend.research_ticket16_producer as ticket16_producer
    from backend.gridlab_runs import (
        build_gridlab_run_configuration_preview,
        build_gridlab_studio_configuration,
        resolve_gridlab_dataset_selection,
    )
    from backend.research_configurations import build_record, build_review
    from backend.research_data_selection import bind_data_selection, build_data_selection
    from backend.schemas import (
        GridLabRunRequest,
        GridLabRunSubmissionSpec,
        PanelRobustnessJob,
        ResearchConfigurationPreviewRequest,
        ResearchProject,
        ResearchProjectReferences,
        ResearchSearchDomain,
        ResearchSearchRequest,
        ResearchSearchTrial,
        StudioDatasetBrowserEntry,
    )
    from backend.studio_analysis import DatasetAnalysisService
    from backend.research_ticket16_producer import (
        Ticket16CandidateIdentity,
        build_ticket16_candidate_artifact,
    )
    from backend.studio_runs import SqliteStudioRunStore
    from gridlab.data.binance_panel import load_production_snapshot_candles
    from test_ticket57_results_workspace import _completed_trial, _search_job

    source_start = datetime(2023, 4, 1, tzinfo=timezone.utc)
    development_end = datetime(2023, 6, 1, tzinfo=timezone.utc)
    source_end = datetime(2024, 4, 1, tzinfo=timezone.utc)
    archive_root = tmp_path / "ticket129-archive"
    _write_fixture_archive(archive_root, start=source_start, end=source_end)
    archive_index_path = archive_root / "index.json"
    archive_index = json.loads(archive_index_path.read_text(encoding="utf-8"))
    for dataset in archive_index["datasets"]:
        for partition in dataset["partitions"]:
            manifest_path = archive_root / partition["manifest_path"]
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["source_kind"] = "monthly_archive"
            manifest["manifest_sha256"] = _sha256_json(
                {
                    key: value
                    for key, value in manifest.items()
                    if key != "manifest_sha256"
                }
            )
            manifest_path.write_text(
                json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
            )
            partition.update(manifest)
            partition.update(
                interval="1m",
                source_kind="monthly_archive",
                verification_status="verified",
                manifest_identity=manifest["manifest_sha256"],
            )
            partition["quality"]["rows"] = partition["row_count"]
    archive_index_path.write_text(
        json.dumps(archive_index, indent=2) + "\n", encoding="utf-8"
    )
    repository = FixedRepository(archive_root)

    # Keep the canonical panel and all gates. Only shrink the fold calendar for
    # this integration fixture; production Ticket 118 dates are unchanged.
    development_calendar = importlib.import_module(
        "gridlab.research.development_holdout"
    )
    walk_forward = importlib.import_module("gridlab.research.walk_forward")
    panel_module = importlib.import_module("gridlab.research.panel_robustness")
    panel_jobs = importlib.import_module("backend.panel_robustness_jobs")
    monkeypatch.setattr(ticket16_producer, "TRAIN_MONTHS", 1)
    monkeypatch.setattr(ticket16_producer, "ROLLING_FOLDS", 1)
    monkeypatch.setattr(ticket16_producer, "TEST_MONTHS", 1)
    monkeypatch.setattr(development_calendar, "TRAIN_MONTHS", 1)
    monkeypatch.setattr(development_calendar, "ROLLING_FOLDS", 1)
    monkeypatch.setattr(development_calendar, "TEST_MONTHS", 1)
    for module in (walk_forward, panel_module, panel_jobs):
        monkeypatch.setattr(module, "TRAIN_MONTHS", 1)
        monkeypatch.setattr(module, "ROLLING_FOLDS", 1)
        monkeypatch.setattr(module, "TEST_MONTHS", 1)
    monkeypatch.setattr(panel_module, "REQUIRED_MONTHS", 24)
    monkeypatch.setattr(panel_jobs, "REQUIRED_MONTHS", 24)
    monkeypatch.setattr(candidate_policy, "ROLLING_FOLDS", 1)
    monkeypatch.setattr(candidate_policy, "TICKET118_SOURCE_START", source_start)
    monkeypatch.setattr(candidate_policy, "TICKET118_DEVELOPMENT_END", development_end)
    monkeypatch.setattr(candidate_policy, "TICKET118_SOURCE_END", source_end)
    monkeypatch.setattr(
        candidate_app, "studio_production_panel_repository", lambda: repository
    )

    project_id = "ticket129-project"
    project_now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    project = ResearchProject(
        id=project_id,
        name="Ticket 129 real evidence binding",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=project_now,
        updated_at=project_now,
    )
    browser = DatasetAnalysisService(archive_root).datasets()
    archive = repository.get()
    browser_entry = next(
        row for row in browser["datasets"] if row["symbol"] == "BTCEUR"
    )
    resolved_selection = resolve_gridlab_dataset_selection(
        browser,
        archive,
        "BTCEUR",
        source_start,
        development_end,
        strict_replay=True,
    )
    selection = build_data_selection(
        project,
        resolved_selection,
        StudioDatasetBrowserEntry.model_validate(browser_entry),
        role="strict_replay",
        project_revision=2,
        now=project_now,
    )
    project_with_data, stale = bind_data_selection(project, selection, now=project_now)
    selection = selection.model_copy(update={"staled_dependencies": stale})

    database = tmp_path / "ticket129-studio.sqlite3"
    store = SqliteStudioRunStore(database)
    try:
        store.save_project(project)
        store.bind_data_selection_atomic(
            selection, project_with_data, expected_revision=project.revision
        )

        defaults = build_gridlab_studio_configuration()
        base_review = build_review(
            ResearchConfigurationPreviewRequest(values={}),
            project_id=project_id,
            selection=selection,
        )
        configuration = build_record(
            project_with_data, base_review, now=project_now
        )
        configuration_project, _ = candidate_app.bind_configuration(
            project_with_data, configuration, now=project_now
        )
        trial_values = dict(configuration.requested)
        trial_values["grid.levels"] = 12
        candidate_review = build_review(
            ResearchConfigurationPreviewRequest(values=trial_values),
            project_id=project_id,
            selection=selection,
        )
        domain = ResearchSearchDomain(path="grid.levels", values=[12, 13])
        run_request = GridLabRunRequest(
            dataset_identity=selection.dataset_identity,
            range_identity=selection.range_identity,
            start=selection.requested_start,
            end=selection.requested_end,
            strict_replay=True,
            spec=GridLabRunSubmissionSpec.model_validate(candidate_review.effective),
        )
        engine_identity = build_gridlab_run_configuration_preview(
            run_request,
            defaults,
            symbol=selection.symbol,
            base_asset=selection.base_asset,
            quote_asset=selection.quote_asset,
        ).effective_identity

        trial_result = copy.deepcopy(_completed_trial(0).result)
        trial_result["dataset"]["selection"]["dataset"].update(
            symbol=selection.symbol,
            dataset_id=selection.dataset_id,
            quote_asset=selection.quote_asset,
        )
        trial_result["dataset"]["snapshot"].update(
            symbol=selection.symbol,
            dataset_id=selection.dataset_id,
            dataset_identity=selection.dataset_identity,
            base_asset=selection.base_asset,
            quote_asset=selection.quote_asset,
        )
        trial_result["submitted_configuration"]["effective_identity"] = (
            engine_identity
        )
        trial = ResearchSearchTrial(
            ordinal=0,
            parameters={"grid.levels": 12},
            configuration_identity=str(candidate_review.configuration_identity),
            planned_engine_configuration_identity=engine_identity,
            engine_configuration_identity=engine_identity,
            status="COMPLETED",
            execution_state="executed",
            hard_gate_state="PASSED",
            ranking_eligible=True,
            result=trial_result,
        )
        job = _search_job(
            project_id,
            job_id="ticket129-search",
            trials=[trial],
        )
        family_identity = "ticket129-search-family"
        preview = job.preview.model_copy(
            update={
                "project_revision": configuration_project.revision,
                "configuration_identity": configuration.configuration_id,
                "dataset_identity": selection.dataset_identity,
                "range_identity": selection.range_identity,
                "family_identity": family_identity,
                "effective": base_review.effective,
                "normalized_domains": [domain],
                "search_parameters": {"grid.levels": [12, 13]},
                "raw_combination_count": 2,
                "evaluated_trial_budget": 1,
                "generated_trial_count": 1,
            }
        )
        identity = job.identity.model_copy(
            update={
                "configuration": configuration.configuration_id,
                "dataset": selection.dataset_identity,
                "range": selection.range_identity,
                "family": family_identity,
                "request": "ticket129-search-request",
                "cache_key": "ticket129-search-cache",
            }
        )
        search_request = ResearchSearchRequest(
            expected_revision=configuration_project.revision,
            execution_mode="parameter_search",
            domains=[domain],
            trial_budget=1,
        )
        job = job.model_copy(
            update={
                "project_id": project_id,
                "status": "COMPLETED",
                "request": search_request,
                "preview": preview,
                "identity": identity,
                "trials": [trial],
                "planned_trials": 1,
                "attempted_trials": 1,
                "completed_trials": 1,
                "failed_trials": 0,
                "winner_eligible": True,
                "result_storage": "embedded",
            }
        )
        from backend.research_artifacts import trial_result_id

        trial = trial.model_copy(
            update={"result_id": trial_result_id(job, trial, trial.result)}
        )
        job = job.model_copy(update={"trials": [trial]})
        project_with_search = configuration_project.model_copy(
            update={
                "references": ResearchProjectReferences(
                    data=selection.selection_id,
                    configuration=configuration.configuration_id,
                    search=job.id,
                )
            }
        )
        store.save_project(project_with_search)
        store.save_configuration(configuration)
        store.save_research_search_job(job)

        snapshot = repository.create_snapshot(
            selection.dataset_id, source_start, development_end
        )
        ticket16 = build_ticket16_candidate_artifact(
            identity=Ticket16CandidateIdentity(
                project_id=project_id,
                selection_id=selection.selection_id,
                search_job_id=job.id,
                trial_ordinal=trial.ordinal,
                search_family_identity=family_identity,
                candidate_configuration_identity=trial.configuration_identity,
                engine_configuration_identity=engine_identity,
                source_dataset_identity=selection.dataset_identity,
                source_range_identity=selection.range_identity,
            ),
            base_configuration=candidate_review.effective,
            search_space={"grid.levels": [12, 13]},
            candidate_configurations=[
                {"grid.levels": 12},
                {"grid.levels": 13},
            ],
            development_records=load_production_snapshot_candles(
                Path(snapshot["manifest_path"])
            ),
            source_start=source_start,
            source_end_exclusive=source_end,
            source_dataset_identity=selection.dataset_identity,
            source_range_identity=selection.range_identity,
            symbol=selection.symbol,
            interval=selection.interval,
            calendar={"coverage_complete": True, "missing_bucket_starts": []},
        )
        store.save_ticket16_development_artifact(ticket16)

        selected, bound, bind_error = candidate_app._resolve_candidate_panel_binding(
            project_id,
            job.id,
            trial.ordinal,
            trial.result_id,
            store,
            repository,
        )
        assert bind_error is None, bind_error
        assert bound is not None
        resolved_panel = resolve_panel_robustness_request(
            bound.request,
            archive,
            candidate_calendar=True,
        )
        assert (
            resolved_panel.resampling_contract["calendar_readiness"]["status"]
            == "ready"
        )
        panel_base = build_panel_robustness_base(resolved_panel, repository)
        fold_selection = bound.binding.fold_selection
        assert fold_selection is not None
        panel_base["panel_space"] = fold_selection.parameter_space
        panel_base["panel_candidate_configurations"] = (
            fold_selection.candidate_configurations
        )
        panel_base["panel_fold_selection_contract"] = fold_selection.model_dump(
            mode="json"
        )
        panel_artifact = service.run_panel_robustness_evidence(panel_base)
        panel_job = PanelRobustnessJob(
            id="ticket129-panel-job",
            status="COMPLETED",
            created_at=project_now,
            updated_at=project_now,
            started_at=project_now,
            completed_at=project_now,
            progress=100,
            phase="SEALED",
            request=bound.request,
            identity=bound.identity,
            result=panel_artifact,
        )
        store.save_panel_robustness_job(panel_job)

        decision = candidate_app.get_research_candidate_decision_view(
            project_id,
            store=store,
            archives=repository,
            holdout_store=None,
        )
    finally:
        store.close()

    assert ticket16["evidence"]["provenance"]["computed"] is True
    assert panel_artifact["provenance"]["computed"] is True
    proposed_contract = panel_artifact["data_window_contracts"]["BTCEUR"]
    assert proposed_contract["analysis_input_contract"]["symbol"] == "BTCEUR"
    assert (
        ticket16["execution_configuration_identity"]
        != panel_artifact["identity"]["execution_configuration_identity"]
    )
    candidate = next(row for row in decision.candidates if row.candidate.candidate_ordinal == 0)
    binding_rejections = [
        reason
        for reason in candidate.reasons
        if (reason.startswith("Ticket 16 ") and not reason.startswith("Ticket 16 gate "))
        or (reason.startswith("Ticket 17 ") and not reason.startswith("Ticket 17 gate "))
    ]
    assert binding_rejections == []


def test_ticket49_partial_day_emits_daily_bar_with_gap_tracking() -> None:
    """Test A: a middle day missing some minutes still emits a daily bar and is counted as a
    tolerated sub-daily gap, not a missing bucket."""
    # Build 3 full-ish days over start=2025-01-01, end=2025-01-04 (UTC),
    # but for the MIDDLE day (2025-01-02) include only 1400 of the 1440 minutes (drop the last 40).
    # Day 1 and day 3 have all 1440 minutes.
    candles = []

    # Day 1: 2025-01-01, 1440 minutes
    for minute in range(1440):
        candles.append(
            Candle(
                timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
                + timedelta(minutes=minute),
                open=100.0 + minute,
                high=100.0 + minute,
                low=100.0 + minute,
                close=100.0 + minute,
                volume=1.0,
                index=minute,
            )
        )

    # Day 2: 2025-01-02, only 1400 of 1440 minutes (missing last 40)
    for minute in range(1400):
        candles.append(
            Candle(
                timestamp=datetime(2025, 1, 2, tzinfo=timezone.utc)
                + timedelta(minutes=minute),
                open=100.0 + minute,
                high=100.0 + minute,
                low=100.0 + minute,
                close=100.0 + minute,
                volume=1.0,
                index=1440 + minute,
            )
        )

    # Day 3: 2025-01-03, 1440 minutes
    for minute in range(1440):
        candles.append(
            Candle(
                timestamp=datetime(2025, 1, 3, tzinfo=timezone.utc)
                + timedelta(minutes=minute),
                open=100.0 + minute,
                high=100.0 + minute,
                low=100.0 + minute,
                close=100.0 + minute,
                volume=1.0,
                index=2840 + minute,
            )
        )

    result = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="source-dataset",
        source_manifest_identity="source-manifest",
        partition_identities=["partition-a"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 4, tzinfo=timezone.utc),
        candles=iter(candles),
        contract={
            "kind": "production-panel-resampling/v1",
            "source_interval": "1m",
            "target_interval": "1d",
            "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert len(result["records"]) == 3, (
        f"Expected 3 daily bars, got {len(result['records'])}"
    )
    assert result["calendar"]["missing_bucket_starts"] == []
    assert result["calendar"]["coverage_complete"] is True
    assert result["calendar"]["sub_daily_gap_days"] == 1
    assert result["calendar"]["sub_daily_gap_minutes"] == 40
    assert result["records"] == [
        {
            "timestamp": "2025-01-01T00:00:00+00:00",
            "open": 100.0,
            "high": 1539.0,
            "low": 100.0,
            "close": 1539.0,
            "volume": 1440.0,
        },
        {
            "timestamp": "2025-01-02T00:00:00+00:00",
            "open": 100.0,
            "high": 1499.0,
            "low": 100.0,
            "close": 1499.0,
            "volume": 1400.0,
        },
        {
            "timestamp": "2025-01-03T00:00:00+00:00",
            "open": 100.0,
            "high": 1539.0,
            "low": 100.0,
            "close": 1539.0,
            "volume": 1440.0,
        },
    ]


def test_ticket49_zero_minute_day_fails_closed() -> None:
    """Test B: a fully-missing (zero-minute) middle day is a genuine daily gap: fails closed."""
    # Same as A but include ZERO minutes for the middle day (2025-01-02):
    # only days 1 and 3 have candles.
    candles = []

    # Day 1: 2025-01-01, 1440 minutes
    for minute in range(1440):
        candles.append(
            Candle(
                timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc)
                + timedelta(minutes=minute),
                open=100.0 + minute,
                high=100.0 + minute,
                low=100.0 + minute,
                close=100.0 + minute,
                volume=1.0,
                index=minute,
            )
        )

    # Day 2: 2025-01-02, ZERO minutes (missing entirely)

    # Day 3: 2025-01-03, 1440 minutes
    for minute in range(1440):
        candles.append(
            Candle(
                timestamp=datetime(2025, 1, 3, tzinfo=timezone.utc)
                + timedelta(minutes=minute),
                open=100.0 + minute,
                high=100.0 + minute,
                low=100.0 + minute,
                close=100.0 + minute,
                volume=1.0,
                index=1440 + minute,
            )
        )

    result = resample_panel_minutes(
        symbol="BTCEUR",
        source_dataset_id="source-dataset",
        source_manifest_identity="source-manifest",
        partition_identities=["partition-a"],
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 4, tzinfo=timezone.utc),
        candles=candles,
        contract={
            "kind": "production-panel-resampling/v1",
            "source_interval": "1m",
            "target_interval": "1d",
            "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
            "calendar_gap_policy": "preserve_missing_buckets",
            "final_partial_bucket_policy": "drop",
        },
    )

    assert "2025-01-02T00:00:00+00:00" in result["calendar"]["missing_bucket_starts"]
    assert result["calendar"]["coverage_complete"] is False
    assert len(result["records"]) == 2, (
        f"Expected 2 daily bars (missing day not emitted), got {len(result['records'])}"
    )


def test_ticket49_duplicate_minute_fails_closed_before_gap_accounting() -> None:
    candle = Candle(
        timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=1.0,
        index=0,
    )

    with pytest.raises(ValueError, match="strictly increasing, unique minute timestamps"):
        resample_panel_minutes(
            symbol="BTCEUR",
            source_dataset_id="source-dataset",
            source_manifest_identity="source-manifest",
            partition_identities=["partition-a"],
            start=datetime(2025, 1, 1, tzinfo=timezone.utc),
            end=datetime(2025, 1, 2, tzinfo=timezone.utc),
            candles=iter((candle, candle)),
            contract={
                "source_interval": "1m",
                "target_interval": "1d",
                "calendar_gap_policy": "preserve_missing_buckets",
                "final_partial_bucket_policy": "drop",
            },
        )


def test_ticket49_preflight_admission_uses_analysis_ranges() -> None:
    """Test C: pre-flight admission uses analysis_ranges: a symbol whose verified_ranges are
    FRAGMENTED but whose analysis_ranges span the window is admitted VERIFIED."""
    archive = {
        "datasets": [
            {
                "symbol": symbol,
                "dataset_id": _dataset_id(symbol),
                "verified_ranges": [
                    {
                        "start": START.isoformat(),
                        "end": (START + timedelta(days=30)).isoformat(),
                    },
                    {
                        "start": (START + timedelta(days=60)).isoformat(),
                        "end": (START + timedelta(days=90)).isoformat(),
                    },
                ],
                "analysis_ranges": [
                    {
                        "start": START.isoformat(),
                        "end": END.isoformat(),
                    }
                ],
                "partitions": [
                    {
                        "active": True,
                        "coverage_start": START.isoformat(),
                        "coverage_end": END.isoformat(),
                        "partition_id": f"{symbol}-partition",
                    }
                ],
            }
            for symbol in PANEL_SYMBOLS
        ]
    }

    resolved = resolve_panel_robustness_request(
        app_module.PanelRobustnessJobRequest(
            base={"symbol": "BTCEUR"},
            dataset_id=_dataset_id("BTCEUR"),
            start=START,
            end=END,
            analysis_interval="1d",
        ),
        archive,
    )

    for item in resolved.symbols:
        if item.symbol in PANEL_SYMBOLS:
            assert item.status == "VERIFIED", (
                f"Expected {item.symbol} to be VERIFIED, got {item.status}: {item.reason}"
            )
