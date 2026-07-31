from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from calendar import monthrange
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from backend import service
from backend.app import app
from backend.studio_panels import (
    StudioProductionPanelRepository,
    studio_production_panel_repository,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from gridlab.data.binance_catalog import ArchiveCoverage
from gridlab.data.binance_panel import FROZEN_EUR_SYMBOLS

NOW = datetime(2025, 2, 4, tzinfo=timezone.utc)
FIRST_DATES = {
    "BTCEUR": date(2024, 12, 31),
    "ETHEUR": date(2025, 1, 1),
    "SOLEUR": date(2025, 1, 5),
    "XRPEUR": date(2025, 1, 10),
    "ADAEUR": date(2025, 1, 15),
    "PEPEEUR": date(2025, 1, 20),
    "BNBEUR": date(2025, 1, 25),
    "DOGEEUR": date(2025, 2, 1),
    "XLMEUR": date(2025, 2, 2),
    "LTCEUR": date(2025, 2, 3),
}


def _symbol(symbol: str) -> dict[str, object]:
    return {
        "symbol": symbol,
        "status": "TRADING",
        "baseAsset": symbol.removesuffix("EUR"),
        "quoteAsset": "EUR",
        "isSpotTradingAllowed": True,
        "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
    }


class FixtureCatalogClient:
    production_url = "https://data-api.binance.vision/api/v3/exchangeInfo"

    def production_exchange_info(self) -> dict[str, object]:
        return {
            "timezone": "UTC",
            "serverTime": int(NOW.timestamp() * 1000),
            "symbols": [_symbol(symbol) for symbol in FROZEN_EUR_SYMBOLS],
        }

    def archive_coverage(self, symbol: str, _as_of: date) -> ArchiveCoverage:
        return ArchiveCoverage(
            first_date=FIRST_DATES[symbol],
            last_date=date(2025, 2, 3),
            intervals=("1m", "5m", "1h", "1d"),
            known_gap_dates=(),
            evidence_urls=(f"https://data.binance.vision/coverage/{symbol}",),
        )


class FixtureArchiveClient:
    def checksum(self, url: str) -> str:
        return hashlib.sha256(self._payload(url.removesuffix(".CHECKSUM"))).hexdigest()

    def content_length(self, url: str) -> int:
        return len(self._payload(url))

    def download(self, url: str) -> bytes:
        return self._payload(url)

    def _payload(self, url: str) -> bytes:
        name = url.rsplit("/", 1)[-1].removesuffix(".zip")
        symbol, _interval, period = name.split("-", 2)
        if "/monthly/" in url:
            year, month = map(int, period.split("-"))
            end_day = date(year, month, monthrange(year, month)[1])
            return _archive(
                symbol,
                period,
                start_day=max(FIRST_DATES[symbol], date(year, month, 1)),
                end_day=end_day,
            )
        day = date.fromisoformat(period)
        return _archive(symbol, period, start_day=day, end_day=day)


def _archive(symbol: str, label: str, *, start_day: date, end_day: date) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    day = start_day
    while day <= end_day:
        resolution = 1_000 if day < date(2025, 1, 1) else 1_000_000
        price = Decimal(str(100 + FROZEN_EUR_SYMBOLS.index(symbol)))
        start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        for minute in range(24 * 60):
            opened = start + timedelta(minutes=minute)
            open_raw = int(opened.timestamp() * resolution)
            writer.writerow(
                [
                    open_raw,
                    f"{price:.8f}",
                    f"{(price + Decimal('1')):.8f}",
                    f"{(price - Decimal('1')):.8f}",
                    f"{(price + Decimal('0.5')):.8f}",
                    "1.00000000",
                    open_raw + 60 * resolution - 1,
                    f"{(price * Decimal('1.5')):.8f}",
                    42,
                    "0.50000000",
                    f"{price:.8f}",
                    0,
                ]
            )
        day += timedelta(days=1)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        entry = zipfile.ZipInfo(f"{symbol}-1m-{label}.csv")
        entry.date_time = (2025, 2, 4, 0, 0, 0)
        entry.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(entry, output.getvalue())
    return buffer.getvalue()


@contextmanager
def _client(root: Path) -> Iterator[TestClient]:
    class FixedRepository(StudioProductionPanelRepository):
        def get(self, *, refresh: bool = False) -> dict[str, object]:
            existing = self.root / "index.json"
            if existing.is_file() and not refresh:
                return service.read_synchronized_production_archive(self.root)
            return service.preview_synchronized_production_archive(
                self.catalog_client,
                self.archive_client,
                self.root,
                retrieved_at=NOW,
            )

        def synchronize(self) -> dict[str, object]:
            return service.synchronize_synchronized_production_archive(
                self.catalog_client,
                self.archive_client,
                self.root,
                retrieved_at=NOW,
            )

        def create_snapshot(
            self, dataset_id: str, start: datetime, end: datetime
        ) -> dict[str, object]:
            return service.create_production_snapshot_manifest(
                self.root,
                dataset_id,
                start,
                end,
                retrieved_at=NOW,
            )

    from backend import service

    repository = FixedRepository(root, FixtureCatalogClient(), FixtureArchiveClient())

    def override_runs() -> Iterator[SqliteStudioRunStore]:
        with SqliteStudioRunStore(root / "studio.sqlite3") as store:
            yield store

    app.dependency_overrides[studio_production_panel_repository] = lambda: repository
    app.dependency_overrides[studio_run_store] = override_runs
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )


def _load_index(root: Path) -> dict[str, object]:
    return json.loads((root / "index.json").read_text(encoding="utf-8"))


def _write_index(root: Path, payload: dict[str, object]) -> None:
    (root / "index.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _active_partition_identities(dataset: dict[str, object]) -> list[str]:
    return [
        str(partition["partition_id"])
        for partition in dataset["partitions"]
        if partition.get("active") is True
    ]


def _refresh_dataset_summary(
    dataset: dict[str, object], *, pending_months: list[str]
) -> None:
    active_partitions = [
        partition
        for partition in dataset["partitions"]
        if partition.get("active") is True
    ]
    dataset["total_rows"] = sum(
        int(partition["row_count"]) for partition in active_partitions
    )
    dataset["stored_bytes"] = sum(
        int(partition["byte_size"]) for partition in active_partitions
    )
    dataset["partition_identities"] = _active_partition_identities(dataset)
    dataset["pending_partition_months"] = pending_months


def _rewrite_btceur_as_gap_window(root: Path) -> None:
    index = _load_index(root)
    dataset = next(item for item in index["datasets"] if item["symbol"] == "BTCEUR")
    january = next(
        partition
        for partition in dataset["partitions"]
        if partition["month"] == "2025-01" and partition.get("active") is True
    )
    parquet_path = root / Path(january["path"])
    manifest_path = root / Path(january["manifest_path"])
    table = pq.read_table(parquet_path)
    records = table.to_pylist()
    records = records[:1_440] + records[1_441:]
    pq.write_table(
        pa.Table.from_pylist(records, schema=table.schema),
        parquet_path,
        compression="zstd",
        use_dictionary=False,
        version="2.6",
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["row_count"] = len(records)
    manifest["quality"] = {
        **manifest["quality"],
        "rows": len(records),
        "gaps": 1,
    }
    manifest["gap_findings"] = [
        "1 expected 1-minute position(s) have no admitted official source candle"
    ]
    manifest["byte_size"] = parquet_path.stat().st_size
    manifest["normalized_sha256"] = hashlib.sha256(
        parquet_path.read_bytes()
    ).hexdigest()
    manifest_identity = hashlib.sha256(
        _canonical_json(
            {key: value for key, value in manifest.items() if key != "manifest_sha256"}
        )
    ).hexdigest()
    manifest["manifest_sha256"] = manifest_identity
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    january["row_count"] = len(records)
    january["quality"] = manifest["quality"]
    january["gap_findings"] = manifest["gap_findings"]
    january["byte_size"] = manifest["byte_size"]
    january["normalized_sha256"] = manifest["normalized_sha256"]
    january["manifest_identity"] = manifest_identity
    dataset["analysis_ranges"] = [
        {
            "start": "2024-12-31T00:00:00+00:00",
            "end": "2025-02-04T00:00:00+00:00",
            "start_open_price": "100.00000000",
            "end_close_price": "100.50000000",
        }
    ]
    dataset["verified_ranges"] = [
        {
            "start": "2024-12-31T00:00:00+00:00",
            "end": "2025-01-01T00:00:00+00:00",
            "start_open_price": "100.00000000",
            "end_close_price": "100.50000000",
        },
        {
            "start": "2025-02-01T00:00:00+00:00",
            "end": "2025-02-04T00:00:00+00:00",
            "start_open_price": "100.00000000",
            "end_close_price": "100.50000000",
        },
    ]
    dataset["estimated_download_bytes"] = 0
    dataset["estimated_additional_storage_bytes"] = 0
    _refresh_dataset_summary(dataset, pending_months=[])
    _write_index(root, index)


def _rewrite_btceur_as_partially_synced(root: Path) -> None:
    index = _load_index(root)
    dataset = next(item for item in index["datasets"] if item["symbol"] == "BTCEUR")
    latest = next(
        partition
        for partition in dataset["partitions"]
        if partition["month"] == "2025-02" and partition.get("active") is True
    )
    latest["active"] = False
    dataset["analysis_ranges"] = [
        {
            "start": "2024-12-31T00:00:00+00:00",
            "end": "2025-02-01T00:00:00+00:00",
            "start_open_price": "100.00000000",
            "end_close_price": "100.50000000",
        }
    ]
    dataset["verified_ranges"] = list(dataset["analysis_ranges"])
    dataset["estimated_download_bytes"] = 12_345
    dataset["estimated_additional_storage_bytes"] = 6_789
    _refresh_dataset_summary(dataset, pending_months=["2025-02"])
    preview = index["preview"]
    preview["pending_partitions"] = 1
    preview["estimated_download_bytes"] = 12_345
    preview["estimated_storage_bytes"] = 6_789
    symbol_preview = next(
        item for item in preview["symbols"] if item["symbol"] == "BTCEUR"
    )
    symbol_preview["pending_partitions"] = 1
    symbol_preview["estimated_download_bytes"] = 12_345
    symbol_preview["estimated_storage_bytes"] = 6_789
    index["status"] = "pending"
    _write_index(root, index)


def test_typed_api_exposes_the_synchronized_ten_symbol_eur_archive(
    tmp_path: Path,
) -> None:
    with _client(tmp_path / "archive") as client:
        preview_response = client.get("/api/studio/archives/binance/eur?refresh=true")
        assert preview_response.status_code == 200, preview_response.text
        preview = preview_response.json()
        assert preview["status"] == "pending"
        assert preview["quote_asset"] == "EUR"
        assert preview["symbols"] == list(FROZEN_EUR_SYMBOLS)
        assert preview["preview"]["source_objects"] == 35

        sync_response = client.post("/api/studio/archives/binance/eur/synchronize")
        assert sync_response.status_code == 200, sync_response.text
        archive = sync_response.json()
        assert archive["status"] == "ready"
        assert len(archive["datasets"]) == 10
        assert archive["preview"]["pending_partitions"] == 0
        assert archive["datasets"][0]["verified_ranges"] == [
            {
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-02-04T00:00:00Z",
                "start_open_price": "100.000000000000000000",
                "end_close_price": "100.500000000000000000",
            }
        ]


def test_typed_api_replays_local_eur_archive_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_calls = 0
    real_run = service.run_archive_snapshot_backtest

    def counted_run(*args: object, **kwargs: object) -> dict:
        nonlocal run_calls
        run_calls += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(service, "run_archive_snapshot_backtest", counted_run)
    with _client(tmp_path / "archive") as client:
        archive = client.post("/api/studio/archives/binance/eur/synchronize").json()
        dataset = next(
            item for item in archive["datasets"] if item["symbol"] == "ETHEUR"
        )

        response = client.post(
            "/api/studio/backtests/production-archive",
            json={
                "dataset_id": dataset["dataset_id"],
                "start": "2025-01-02T00:00:00Z",
                "end": "2025-01-05T00:00:00Z",
                "spec": {
                    "symbol": "ETHEUR",
                    "market_type": "spot",
                    "initial_cash": 10000,
                    "grid": {
                        "levels": 8,
                        "lower": 90,
                        "upper": 120,
                        "spacing": "geometric",
                        "direction": "neutral",
                    },
                    "sizing": {"mode": "fixed_quote", "value": 50},
                    "fees": {"maker": 0.001, "taker": 0.001},
                },
            },
        )
        assert response.status_code == 201, response.text
        run = response.json()
        assert run["result"]["bars"] == 3 * 1440
        assert run["provenance"]["dataset_id"] == dataset["dataset_id"]
        assert run["provenance"]["quote_asset"] == "EUR"
        assert run["provenance"]["candle_count"] == 3 * 1440
        assert run["provenance"]["partition_identities"]
        assert run["provenance"]["source_provider"] == "official Binance public archive"
        assert run_calls == 1


def test_dataset_browser_and_experiments_share_same_archive_dataset_and_partition_evidence(
    tmp_path: Path,
) -> None:
    with _client(tmp_path / "archive") as client:
        client.post("/api/studio/archives/binance/eur/synchronize")
        browser = client.get("/api/studio/datasets")
        archive = client.get("/api/studio/archives/binance/eur")
        assert browser.status_code == 200, browser.text
        assert archive.status_code == 200, archive.text
        browser_body = browser.json()
        archive_body = archive.json()
        browser_dataset = next(
            item for item in browser_body["datasets"] if item["symbol"] == "BTCEUR"
        )
        archive_dataset = next(
            item for item in archive_body["datasets"] if item["symbol"] == "BTCEUR"
        )

        assert browser_body["archive_id"] == archive_body["archive_id"]
        assert browser_dataset["archive_id"] == archive_body["archive_id"]
        assert browser_dataset["dataset_id"] == archive_dataset["dataset_id"]
        assert [
            {key: value for key, value in range_item.items() if key != "identity"}
            for range_item in browser_dataset["analysis_ranges"]
        ] == archive_dataset["analysis_ranges"]
        assert [
            {key: value for key, value in range_item.items() if key != "identity"}
            for range_item in browser_dataset["verified_ranges"]
        ] == archive_dataset["verified_ranges"]
        assert browser_dataset["stored_bytes"] == archive_dataset["stored_bytes"]
        assert browser_dataset["partition_count"] == len(archive_dataset["partitions"])
        assert browser_dataset["partition_identities"] == [
            partition["partition_id"]
            for partition in archive_dataset["partitions"]
            if partition["active"]
        ]
        assert browser_dataset["estimated_download_bytes"] == 0
        assert browser_dataset["estimated_additional_storage_bytes"] == 0


def test_partial_dataset_surfaces_broad_analysis_but_only_split_strict_replay_windows(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    with _client(root) as client:
        client.post("/api/studio/archives/binance/eur/synchronize")
        _rewrite_btceur_as_gap_window(root)

        browser = client.get("/api/studio/datasets")
        archive = client.get("/api/studio/archives/binance/eur")
        assert browser.status_code == 200, browser.text
        assert archive.status_code == 200, archive.text
        browser_dataset = next(
            item for item in browser.json()["datasets"] if item["symbol"] == "BTCEUR"
        )
        archive_dataset = next(
            item for item in archive.json()["datasets"] if item["symbol"] == "BTCEUR"
        )

        assert browser_dataset["validation"]["status"] == "partial"
        assert browser_dataset["validation"]["gaps"] == 1
        assert len(browser_dataset["analysis_ranges"]) == 1
        assert len(browser_dataset["verified_ranges"]) == 2
        assert browser_dataset["analysis_ranges"][0]["start"] == "2024-12-31T00:00:00Z"
        assert browser_dataset["analysis_ranges"][0]["end"] == "2025-02-04T00:00:00Z"
        assert [item["start"] for item in browser_dataset["verified_ranges"]] == [
            "2024-12-31T00:00:00Z",
            "2025-02-01T00:00:00Z",
        ]
        assert [item["end"] for item in browser_dataset["verified_ranges"]] == [
            "2025-01-01T00:00:00Z",
            "2025-02-04T00:00:00Z",
        ]
        assert [
            {key: value for key, value in range_item.items() if key != "identity"}
            for range_item in browser_dataset["analysis_ranges"]
        ] == archive_dataset["analysis_ranges"]
        assert [
            {key: value for key, value in range_item.items() if key != "identity"}
            for range_item in browser_dataset["verified_ranges"]
        ] == archive_dataset["verified_ranges"]


def test_data_analysis_admits_gappy_descriptive_ranges_but_experiments_rejects_them(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    with _client(root) as client:
        archive = client.post("/api/studio/archives/binance/eur/synchronize").json()
        _rewrite_btceur_as_gap_window(root)
        dataset = next(
            item for item in archive["datasets"] if item["symbol"] == "BTCEUR"
        )

        analysis_response = client.post(
            f"/api/studio/datasets/{dataset['dataset_id']}/analysis",
            json={
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-02-04T00:00:00Z",
                "max_points": 100,
                "profile": "descriptive.v1",
            },
        )
        assert analysis_response.status_code == 200, analysis_response.text
        analysis = analysis_response.json()
        assert analysis["status"] == "ready"
        assert analysis["dataset"]["validation"]["status"] == "partial"
        assert analysis["quality"]["gaps"] == 1
        assert (
            analysis["dataset"]["verified_ranges"]
            != analysis["dataset"]["analysis_ranges"]
        )

        replay_response = client.post(
            "/api/studio/backtests/production-archive",
            json={
                "dataset_id": dataset["dataset_id"],
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-02-04T00:00:00Z",
                "spec": {
                    "symbol": "BTCEUR",
                    "market_type": "spot",
                    "initial_cash": 10000,
                    "grid": {
                        "levels": 8,
                        "lower": 90,
                        "upper": 120,
                        "spacing": "geometric",
                        "direction": "neutral",
                    },
                    "sizing": {"mode": "fixed_quote", "value": 50},
                    "fees": {"maker": 0.001, "taker": 0.001},
                },
            },
        )
        assert replay_response.status_code == 400, replay_response.text
        assert (
            "is not fully covered by verified local partitions"
            in replay_response.json()["detail"]
        )


def test_storage_fields_distinguish_admitted_bytes_from_remaining_estimates(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    with _client(root) as client:
        client.post("/api/studio/archives/binance/eur/synchronize")
        _rewrite_btceur_as_partially_synced(root)

        browser = client.get("/api/studio/datasets")
        archive = client.get("/api/studio/archives/binance/eur")
        browser_dataset = next(
            item for item in browser.json()["datasets"] if item["symbol"] == "BTCEUR"
        )
        archive_dataset = next(
            item for item in archive.json()["datasets"] if item["symbol"] == "BTCEUR"
        )

        assert browser_dataset["stored_bytes"] > 0
        assert browser_dataset["estimated_download_bytes"] == 12_345
        assert browser_dataset["estimated_additional_storage_bytes"] == 6_789
        assert (
            browser_dataset["stored_bytes"]
            != browser_dataset["estimated_download_bytes"]
        )
        assert (
            browser_dataset["stored_bytes"]
            != browser_dataset["estimated_additional_storage_bytes"]
        )
        assert archive_dataset["stored_bytes"] == browser_dataset["stored_bytes"]
        assert (
            archive_dataset["estimated_download_bytes"]
            == browser_dataset["estimated_download_bytes"]
        )
        assert (
            archive_dataset["estimated_additional_storage_bytes"]
            == browser_dataset["estimated_additional_storage_bytes"]
        )


def test_sync_completion_refreshes_dataset_and_archive_inventory_without_restart(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    with _client(root) as client:
        preview_browser = client.get("/api/studio/datasets")
        preview_archive = client.get("/api/studio/archives/binance/eur")
        assert preview_browser.status_code == 400
        assert preview_archive.status_code == 200
        assert preview_archive.json()["status"] == "pending"
        assert "not initialized" in preview_browser.json()["detail"]

        sync_response = client.post("/api/studio/archives/binance/eur/synchronize")
        assert sync_response.status_code == 200, sync_response.text

        refreshed_browser = client.get("/api/studio/datasets")
        refreshed_archive = client.get("/api/studio/archives/binance/eur")
        assert refreshed_browser.status_code == 200, refreshed_browser.text
        assert refreshed_archive.status_code == 200, refreshed_archive.text
        assert refreshed_browser.json()["status"] == "ready"
        assert refreshed_archive.json()["status"] == "ready"
        assert refreshed_browser.json()["datasets"]
        assert refreshed_archive.json()["datasets"]


def test_production_archive_contract_is_explicit_in_openapi() -> None:
    schema = app.openapi()

    assert schema["paths"]["/api/studio/archives/binance/eur"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/FrozenProductionPanel"
    }
    assert schema["paths"]["/api/studio/archives/binance/eur/synchronize"]["post"][
        "responses"
    ]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/FrozenProductionPanel"
    }
    assert schema["paths"]["/api/studio/backtests/production-archive"]["post"][
        "responses"
    ]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/StudioBacktestRun"
    }
    provenance = schema["components"]["schemas"]["ProductionDatasetProvenance"]
    browser_entry = schema["components"]["schemas"]["StudioDatasetBrowserEntry"]
    production_dataset = schema["components"]["schemas"][
        "SynchronizedProductionDatasetEvidence"
    ]
    assert "partition_identities" in provenance["properties"]
    assert "candle_count" in provenance["properties"]
    assert "estimated_download_bytes" in browser_entry["properties"]
    assert "estimated_additional_storage_bytes" in browser_entry["properties"]
    assert "partition_identities" in browser_entry["properties"]
    assert "estimated_download_bytes" in production_dataset["properties"]
    assert "estimated_additional_storage_bytes" in production_dataset["properties"]
