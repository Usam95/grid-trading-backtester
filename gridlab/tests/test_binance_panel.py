from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import pyarrow as pa
import pyarrow.parquet as pq

from gridlab.data.binance_catalog import ArchiveCoverage
from gridlab.data.binance_panel import (
    FROZEN_EUR_BASE_ASSETS,
    FROZEN_EUR_SYMBOLS,
    ProductionArchiveError,
    _SourcePlan,
    _read_source_records,
    _source_plans,
    _iter_analysis_snapshot_rows,
    create_production_analysis_snapshot_manifest,
    create_production_snapshot_manifest,
    create_production_snapshot_with_candles,
    iter_production_analysis_snapshot_candles,
    load_production_activation_observation,
    load_production_analysis_snapshot_candles,
    load_production_snapshot_candles,
    _sequence_identity,
    preview_synchronized_production_archive,
    read_synchronized_production_archive,
    synchronize_synchronized_production_archive,
)

NOW = datetime(2025, 2, 4, tzinfo=timezone.utc)


def test_official_source_ingress_excludes_an_incomplete_minute():
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    opened = int(start.timestamp() * 1000)
    name = "BTCEUR-1m-2024-01-01"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            name + ".csv",
            f"{opened},100,100,100,100,1,{opened + 59_999},100,1,1,100,0\n"
            f"{opened + 60_000},100,100,100,100,1,{opened + 70_000},100,1,1,100,0\n",
        )
    payload = buffer.getvalue()
    url = f"https://data.binance.vision/data/spot/daily/klines/BTCEUR/1m/{name}.zip"
    plan = _SourcePlan(
        "daily_archive", "2024-01-01", url, url + ".CHECKSUM",
        hashlib.sha256(payload).hexdigest(), len(payload), start,
        start + timedelta(minutes=2),
    )
    records, _, source_rows, invalid, invalid_times = _read_source_records(plan, payload)
    assert source_rows == 2
    assert [row["open_time"] for row in records] == [start]
    assert invalid == 1
    assert invalid_times == [start + timedelta(minutes=1)]


def test_streaming_sequence_identity_matches_legacy_json_list_encoding() -> None:
    records = [
        {
            "open_time": datetime(2025, 1, 1, tzinfo=timezone.utc),
            "open": Decimal("1.25"),
            "high": Decimal("2.5"),
            "low": Decimal("1.0"),
            "close": Decimal("2.0"),
            "volume": Decimal("3.75"),
        },
        {
            "open_time": datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc),
            "open": Decimal("2.0"),
            "high": Decimal("2.25"),
            "low": Decimal("1.75"),
            "close": Decimal("2.125"),
            "volume": Decimal("0.5"),
        },
    ]
    legacy_identity = [
        [
            record["open_time"].isoformat(),
            format(record["open"], ".18f"),
            format(record["high"], ".18f"),
            format(record["low"], ".18f"),
            format(record["close"], ".18f"),
            format(record["volume"], ".18f"),
        ]
        for record in records
    ]
    expected = hashlib.sha256(
        json.dumps(legacy_identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    assert _sequence_identity(iter(records)) == expected


def test_analysis_snapshot_stream_merges_overlapping_partitions_in_legacy_order(
    tmp_path: Path,
) -> None:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    partitions = []
    for name, minute_offsets, source_sha in (
        ("first", (0, 2, 4), "a"),
        ("second", (1, 3, 5), "b"),
    ):
        path = tmp_path / f"{name}.parquet"
        rows = [
            {
                "open_time": start + timedelta(minutes=offset),
                "open": 1,
                "high": 2,
                "low": 0,
                "close": 1,
                "volume": 1,
                "source_sha256": source_sha,
                "source_row": offset,
            }
            for offset in minute_offsets
        ]
        pq.write_table(pa.Table.from_pylist(rows), path)
        partitions.append(
            {"path": path.name, "coverage_start": start.isoformat()}
        )

    rows = list(
        _iter_analysis_snapshot_rows(
            tmp_path,
            partitions,
            start=start,
            end=start + timedelta(minutes=6),
        )
    )

    assert [row["open_time"] for row in rows] == [
        start + timedelta(minutes=offset) for offset in range(6)
    ]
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


def test_archive_read_reuses_persisted_inventory_without_parquet_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = {
        "archive_id": "persisted",
        "retrieved_at": NOW.isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": [
            {
                "symbol": "BTCEUR",
                "dataset_id": "dataset",
                "quote_asset": "EUR",
                "partitions": [],
                "verified_ranges": [
                    {
                        "start": "2025-01-01T00:00:00+00:00",
                        "end": "2025-02-01T00:00:00+00:00",
                        "start_open_price": "100",
                        "end_close_price": "110",
                    }
                ],
                "total_rows": 44_640,
                "stored_bytes": 123_456,
            }
        ],
    }
    (tmp_path / "index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "gridlab.data.binance_panel._verified_ranges",
        lambda *_args, **_kwargs: pytest.fail("persisted inventory must not rescan Parquet"),
    )

    status = read_synchronized_production_archive(tmp_path)

    assert status["datasets"][0]["verified_ranges"] == index["datasets"][0]["verified_ranges"]
    assert status["datasets"][0]["base_asset"] == "BTC"
    assert status["datasets"][0]["total_rows"] == 44_640
    assert status["datasets"][0]["stored_bytes"] == 123_456


def test_archive_read_rejects_persisted_base_asset_that_disagrees_with_contract(
    tmp_path: Path,
) -> None:
    index = {
        "archive_id": "persisted",
        "retrieved_at": NOW.isoformat(),
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": [
            {
                "symbol": "BTCEUR",
                "base_asset": "ETH",
                "dataset_id": "dataset",
                "quote_asset": "EUR",
                "partitions": [],
                "verified_ranges": [],
                "total_rows": 0,
                "stored_bytes": 0,
            }
        ],
    }
    (tmp_path / "index.json").write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(ProductionArchiveError, match="base asset disagrees"):
        read_synchronized_production_archive(tmp_path)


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

    def __init__(
        self,
        *,
        last_date: date,
        gaps: dict[str, tuple[date, ...]] | None = None,
        server_time: datetime = NOW,
    ) -> None:
        self.last_date = last_date
        self.gaps = gaps or {}
        self.server_time = server_time

    def production_exchange_info(self) -> dict[str, object]:
        return {
            "timezone": "UTC",
            "serverTime": int(self.server_time.timestamp() * 1000),
            "symbols": [_symbol(symbol) for symbol in FROZEN_EUR_SYMBOLS],
        }

    def archive_coverage(self, symbol: str, _as_of: date) -> ArchiveCoverage:
        return ArchiveCoverage(
            first_date=FIRST_DATES[symbol],
            last_date=self.last_date,
            intervals=("1m", "5m", "1h", "1d"),
            known_gap_dates=self.gaps.get(symbol, ()),
            evidence_urls=(f"https://data.binance.vision/coverage/{symbol}",),
        )


class SelectedSymbolCatalogClient(FixtureCatalogClient):
    def __init__(self, *, selected_symbol: str, last_date: date) -> None:
        super().__init__(last_date=last_date)
        self.selected_symbol = selected_symbol
        self.coverage_calls: list[str] = []

    def archive_coverage(self, symbol: str, as_of: date) -> ArchiveCoverage:
        self.coverage_calls.append(symbol)
        if symbol != self.selected_symbol:
            raise AssertionError(f"selected-symbol sync queried unrelated {symbol}")
        return super().archive_coverage(symbol, as_of)


class WrongBaseAssetCatalogClient(FixtureCatalogClient):
    def production_exchange_info(self) -> dict[str, object]:
        payload = super().production_exchange_info()
        symbols = payload["symbols"]
        assert isinstance(symbols, list)
        symbols[0]["baseAsset"] = "ETH"
        return payload


class FixtureArchiveClient:
    def __init__(self, *, duplicate_source: tuple[str, str] | None = None) -> None:
        self.duplicate_source = duplicate_source
        self.downloaded_urls: list[str] = []

    def checksum(self, url: str) -> str:
        return hashlib.sha256(self._payload(url.removesuffix(".CHECKSUM"))).hexdigest()

    def content_length(self, url: str) -> int:
        return len(self._payload(url))

    def download(self, url: str) -> bytes:
        self.downloaded_urls.append(url)
        return self._payload(url)

    def _payload(self, url: str) -> bytes:
        name = url.rsplit("/", 1)[-1].removesuffix(".zip")
        symbol, interval, period = name.split("-", 2)
        if "/monthly/" in url:
            year, month = map(int, period.split("-"))
            return _archive(
                symbol, period, first_day=max(FIRST_DATES[symbol], date(year, month, 1))
            )
        if "/daily/" in url:
            day = date.fromisoformat(period)
            duplicate = self.duplicate_source == (symbol, day.isoformat())
            return _archive(
                symbol, day.isoformat(), first_day=day, last_day=day, duplicate=duplicate
            )
        raise AssertionError(url)


class PartialFirstDayArchiveClient(FixtureArchiveClient):
    def __init__(self, *, symbol: str, month: str, skip_minutes: int) -> None:
        super().__init__()
        self.symbol = symbol
        self.month = month
        self.skip_minutes = skip_minutes

    def _payload(self, url: str) -> bytes:
        payload = super()._payload(url)
        name = url.rsplit("/", 1)[-1].removesuffix(".zip")
        symbol, _interval, period = name.split("-", 2)
        if "/monthly/" not in url or symbol != self.symbol or period != self.month:
            return payload
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            filename = archive.namelist()[0]
            rows = list(csv.reader(io.StringIO(archive.read(filename).decode("utf-8"))))
        trimmed = rows[self.skip_minutes :]
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerows(trimmed)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            entry = zipfile.ZipInfo(filename)
            entry.date_time = (2025, 2, 4, 0, 0, 0)
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, output.getvalue())
        return buffer.getvalue()


class PartialQualityArchiveClient(FixtureArchiveClient):
    """Return one checksum-valid monthly archive with a gap and malformed candle."""

    def _payload(self, url: str) -> bytes:
        payload = super()._payload(url)
        if "/monthly/" not in url or "XRPEUR-1m-2025-01.zip" not in url:
            return payload
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            filename = archive.namelist()[0]
            rows = list(csv.reader(io.StringIO(archive.read(filename).decode("utf-8"))))
        rows.pop(60)
        rows[120][6] = str(int(rows[120][6]) - 1)
        output = io.StringIO(newline="")
        csv.writer(output, lineterminator="\n").writerows(rows)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            entry = zipfile.ZipInfo(filename)
            entry.date_time = (2025, 2, 4, 0, 0, 0)
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, output.getvalue())
        return buffer.getvalue()


def _minute_rows(symbol: str, day: date) -> list[list[object]]:
    resolution = 1_000 if day < date(2025, 1, 1) else 1_000_000
    price = Decimal(str(100 + FROZEN_EUR_SYMBOLS.index(symbol)))
    rows: list[list[object]] = []
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    for minute in range(24 * 60):
        opened = start + timedelta(minutes=minute)
        open_raw = int(opened.timestamp() * resolution)
        rows.append(
            [
                open_raw,
                f"{price:.8f}",
                f"{(price + Decimal('1')):.8f}",
                f"{(price - Decimal('1')):.8f}",
                f"{(price + Decimal('0.5')):.8f}",
                "1.00000000",
                open_raw + 60 * resolution - 1,
                f"{(price * Decimal('1.5')):.8f}",
                minute + 1,
                "0.50000000",
                f"{price:.8f}",
                0,
            ]
        )
    return rows


def _archive(
    symbol: str,
    label: str,
    *,
    first_day: date,
    last_day: date | None = None,
    duplicate: bool = False,
) -> bytes:
    if last_day is None:
        year, month = map(int, label.split("-"))
        last_day = date(year, month, monthrange(year, month)[1])
        filename = f"{symbol}-1m-{label}.csv"
    else:
        filename = f"{symbol}-1m-{label}.csv"
    rows: list[list[object]] = []
    day = max(first_day, FIRST_DATES[symbol])
    final_day = last_day
    while day <= final_day:
        rows.extend(_minute_rows(symbol, day))
        day += timedelta(days=1)
    if duplicate and rows:
        rows.insert(1, rows[0])
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerows(rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        entry = zipfile.ZipInfo(filename)
        entry.date_time = (2025, 2, 4, 0, 0, 0)
        entry.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(entry, output.getvalue())
    return buffer.getvalue()


def test_preview_reports_ten_symbol_eur_work_before_download(tmp_path: Path) -> None:
    preview = preview_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
    )

    assert preview["status"] == "pending"
    assert preview["quote_asset"] == "EUR"
    assert preview["symbols"] == list(FROZEN_EUR_SYMBOLS)
    assert preview["preview"]["source_objects"] == 35
    assert preview["preview"]["pending_partitions"] == 18
    assert preview["preview"]["estimated_download_bytes"] > 0
    assert preview["preview"]["estimated_storage_bytes"] > 0
    assert preview["datasets"][0]["coverage"]["first_date"] == "2024-12-31"
    assert preview["datasets"][0]["base_asset"] == FROZEN_EUR_BASE_ASSETS["BTCEUR"]
    assert preview["preview"]["symbols"][0]["plans"][0]["month"] == "2024-12"
    assert (tmp_path / "previews").is_dir()


def test_preview_rejects_base_asset_metadata_that_disagrees_with_frozen_contract(
    tmp_path: Path,
) -> None:
    preview = preview_synchronized_production_archive(
        WrongBaseAssetCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
    )

    assert preview["status"] == "blocked"
    assert any(
        "BTCEUR metadata invalid: base_asset_mismatch" in reason
        for reason in preview["blocking_reasons"]
    )


def test_sync_publishes_monthly_partitions_and_snapshot_ranges(tmp_path: Path) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )

    assert archive["status"] == "ready"
    assert archive["preview"]["pending_partitions"] == 0
    assert archive["preview"]["verified_partitions"] == 18

    btc = archive["datasets"][0]
    assert btc["symbol"] == "BTCEUR"
    assert btc["dataset_id"]
    assert btc["verified_ranges"] == [
        {
            "start": "2024-12-31T00:00:00+00:00",
            "end": "2025-02-04T00:00:00+00:00",
            "start_open_price": "100.000000000000000000",
            "end_close_price": "100.500000000000000000",
        }
    ]
    assert len([item for item in btc["partitions"] if item["active"]]) == 3

    eth = next(item for item in archive["datasets"] if item["symbol"] == "ETHEUR")
    snapshot, in_memory = create_production_snapshot_with_candles(
        tmp_path,
        eth["dataset_id"],
        datetime(2025, 1, 2, tzinfo=timezone.utc),
        datetime(2025, 2, 4, tzinfo=timezone.utc),
        retrieved_at=NOW,
    )
    assert snapshot["candle_count"] == 33 * 1440
    assert snapshot["base_asset"] == "ETH"
    assert snapshot["partition_identities"]
    candles = load_production_snapshot_candles(Path(snapshot["manifest_path"]))
    assert in_memory == candles
    assert len(candles) == 33 * 1440
    assert candles[0].timestamp == datetime(2025, 1, 2, tzinfo=timezone.utc)
    assert candles[-1].timestamp == datetime(2025, 2, 3, 23, 59, tzinfo=timezone.utc)
    activation_timestamp, activation_price = load_production_activation_observation(
        tmp_path,
        eth["dataset_id"],
        datetime(2025, 1, 2, tzinfo=timezone.utc),
        datetime(2025, 2, 4, tzinfo=timezone.utc),
    )
    assert activation_timestamp == candles[0].timestamp
    assert Decimal(activation_price) == Decimal("101.5")


def test_sync_resumes_incrementally_without_redownloading_verified_months(tmp_path: Path) -> None:
    initial_at = NOW
    resumed_at = NOW + timedelta(days=1)
    initial_client = FixtureArchiveClient()
    synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        initial_client,
        tmp_path,
        retrieved_at=initial_at,
        max_workers=2,
    )
    resumed_client = FixtureArchiveClient()
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 4), server_time=resumed_at),
        resumed_client,
        tmp_path,
        retrieved_at=resumed_at,
        max_workers=2,
    )

    assert archive["status"] == "ready"
    assert archive["preview"]["pending_partitions"] == 0
    assert resumed_client.downloaded_urls
    assert all("/daily/" in url for url in resumed_client.downloaded_urls)
    assert len(resumed_client.downloaded_urls) == 10


def test_sync_redownloads_a_tampered_partition_instead_of_reusing_it(tmp_path: Path) -> None:
    synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )
    index = json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    eth = next(item for item in index["datasets"] if item["symbol"] == "ETHEUR")
    january = next(
        item for item in eth["partitions"] if item["month"] == "2025-01" and item["active"]
    )
    parquet_path = tmp_path / january["path"]
    parquet_path.write_bytes(parquet_path.read_bytes() + b"tamper")

    resumed_client = FixtureArchiveClient()
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        resumed_client,
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )

    assert archive["status"] == "ready"
    assert any(
        "/monthly/klines/ETHEUR/1m/ETHEUR-1m-2025-01.zip" in url
        for url in resumed_client.downloaded_urls
    )


def test_missing_monthly_checksum_falls_back_to_daily_official_parts() -> None:
    class MonthlyChecksumUnavailable:
        def checksum(self, url: str) -> str:
            if "/monthly/" in url:
                raise ValueError(
                    "missing official checksum evidence: monthly checksum not published"
                )
            return "a" * 64

        def content_length(self, _url: str) -> int:
            return 100

        def download(self, _url: str) -> bytes:
            raise AssertionError("source planning must not download archive objects")

    plans = _source_plans(
        "PEPEEUR",
        "2026-11",
        datetime(2026, 11, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        "monthly_archive",
        MonthlyChecksumUnavailable(),
        None,
    )

    assert len(plans) == 30
    assert plans[0].label == "2026-11-01"
    assert plans[-1].label == "2026-11-30"
    assert all("/daily/klines/PEPEEUR/1m/" in plan.url for plan in plans)
    assert all(plan.source_kind == "daily_archive_monthly_fallback" for plan in plans)


def test_missing_monthly_and_daily_checksums_leave_partition_pending() -> None:
    class ChecksumsUnavailable:
        def checksum(self, _url: str) -> str:
            raise ValueError("missing official checksum evidence: checksum not published")

        def content_length(self, _url: str) -> int:
            return 100

        def download(self, _url: str) -> bytes:
            raise AssertionError("source planning must not download archive objects")

    plans = _source_plans(
        "PEPEEUR",
        "2026-11",
        datetime(2026, 11, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        "monthly_archive",
        ChecksumsUnavailable(),
        None,
    )

    # The caller retains the partition as pending when there are no verified
    # source plans; missing public metadata does not abort the archive preview.
    assert plans == ()


def test_sync_does_not_schedule_partition_with_no_verified_source_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gridlab.data.binance_panel as panel

    dataset = {
        "symbol": "PEPEEUR",
        "base_asset": "PEPE",
        "dataset_id": "dataset-pepe",
        "coverage": {"first_date": "2026-11-01"},
        "partitions": [],
    }
    raw_plan = {
        "month": "2026-11",
        "source_kind": "monthly_archive",
        "reason": "pending_official_source_metadata",
        "coverage_start": "2026-11-01T00:00:00+00:00",
        "coverage_end": "2026-12-01T00:00:00+00:00",
        "expected_rows": 43_200,
        "missing_source_objects": 0,
    }
    status = {
        "status": "pending",
        "blocking_reasons": [],
        "sources": [],
        "datasets": [dataset],
        "preview": {
            "pending_partitions": 1,
            "symbols": [{"symbol": "PEPEEUR", "plans": [raw_plan]}],
        },
    }
    (tmp_path / "index.json").write_text(json.dumps({"datasets": [dataset]}), encoding="utf-8")
    monkeypatch.setattr(panel, "preview_synchronized_production_archive", lambda *_args, **_kwargs: status)
    monkeypatch.setattr(panel, "_write_index", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        panel,
        "_acquire_partition",
        lambda *_args, **_kwargs: pytest.fail("no-source partition must not be acquired"),
    )

    result = panel.synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2026, 11, 30)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=datetime(2026, 12, 3, tzinfo=timezone.utc),
        symbols=["PEPEEUR"],
    )

    assert result["status"] == "pending"
    assert result["preview"]["pending_partitions"] == 1


def test_sync_accepts_a_partial_first_listing_day_in_the_initial_month(tmp_path: Path) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        PartialFirstDayArchiveClient(symbol="ETHEUR", month="2025-01", skip_minutes=8 * 60),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )

    assert archive["status"] == "ready"
    eth = next(item for item in archive["datasets"] if item["symbol"] == "ETHEUR")
    assert eth["verified_ranges"][0]["start"] == "2025-01-01T08:00:00+00:00"


def test_sync_admits_checksum_verified_gaps_for_analysis_but_not_strict_replay(
    tmp_path: Path,
) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        PartialQualityArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
        symbols=["XRPEUR"],
    )

    xrp = next(item for item in archive["datasets"] if item["symbol"] == "XRPEUR")
    january = next(
        item for item in xrp["partitions"] if item["month"] == "2025-01" and item["active"]
    )
    assert january["verification_status"] == "verified"
    assert january["quality"]["gaps"] == 2
    assert january["quality"]["invalid_records"] == 1
    assert january["gap_findings"]
    assert january["correction_findings"]
    assert len(january["invalid_open_times"]) == 1
    assert xrp["pending_partition_months"] == []
    assert xrp["analysis_ranges"][0]["start"] == "2025-01-10T00:00:00+00:00"
    assert xrp["analysis_ranges"][0]["end"] == "2025-02-04T00:00:00+00:00"
    assert xrp["verified_ranges"][0]["start"] == "2025-02-01T00:00:00+00:00"
    with pytest.raises(ProductionArchiveError, match="not fully covered"):
        create_production_snapshot_manifest(
            tmp_path,
            xrp["dataset_id"],
            datetime(2025, 1, 10, tzinfo=timezone.utc),
            datetime(2025, 2, 1, tzinfo=timezone.utc),
            retrieved_at=NOW,
        )


def test_analysis_snapshot_admits_checksum_verified_gaps_that_strict_replay_rejects(
    tmp_path: Path,
) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        PartialQualityArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
        symbols=["XRPEUR"],
    )
    xrp = next(item for item in archive["datasets"] if item["symbol"] == "XRPEUR")
    start = datetime(2025, 1, 10, tzinfo=timezone.utc)
    end = datetime(2025, 2, 1, tzinfo=timezone.utc)

    # Strict replay refuses the sub-daily-gapped month...
    with pytest.raises(ProductionArchiveError, match="not fully covered"):
        create_production_snapshot_manifest(
            tmp_path, xrp["dataset_id"], start, end, retrieved_at=NOW
        )

    # ...but the analysis-tolerant panel snapshot admits it and reports the gaps.
    snapshot = create_production_analysis_snapshot_manifest(
        tmp_path, xrp["dataset_id"], start, end, retrieved_at=NOW
    )
    expected_minutes = int((end - start).total_seconds() // 60)
    assert snapshot["schema_version"] == "gridlab.production-archive-analysis-snapshot.v1"
    assert snapshot["admission"] == "daily-analysis-interval-coverage/v1"
    assert snapshot["coverage"]["missing_minute_count"] > 0
    assert (
        snapshot["candle_count"] == expected_minutes - snapshot["coverage"]["missing_minute_count"]
    )

    candles = load_production_analysis_snapshot_candles(Path(snapshot["manifest_path"]))
    streamed_candles = list(
        iter_production_analysis_snapshot_candles(Path(snapshot["manifest_path"]))
    )
    assert len(candles) == snapshot["candle_count"]
    assert len(candles) < expected_minutes
    assert streamed_candles == candles

    tampered_manifest_path = Path(snapshot["manifest_path"]).with_name(
        "tampered-sequence-manifest.json"
    )
    tampered_manifest = json.loads(
        Path(snapshot["manifest_path"]).read_text(encoding="utf-8")
    )
    tampered_manifest["candle_sequence_sha256"] = "0" * 64
    tampered_manifest.pop("manifest_sha256")
    tampered_manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(
            tampered_manifest, sort_keys=True, separators=(",", ":"), default=str
        ).encode()
    ).hexdigest()
    tampered_manifest_path.write_text(
        json.dumps(tampered_manifest), encoding="utf-8"
    )
    with pytest.raises(ProductionArchiveError, match="snapshot candle sequence checksum"):
        next(iter_production_analysis_snapshot_candles(tampered_manifest_path))


def test_selected_symbol_sync_does_not_replan_unrelated_symbols(tmp_path: Path) -> None:
    archive_client = FixtureArchiveClient()
    preview_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        archive_client,
        tmp_path,
        retrieved_at=NOW,
    )
    selected_catalog = SelectedSymbolCatalogClient(
        selected_symbol="XRPEUR",
        last_date=date(2025, 2, 3),
    )

    archive = synchronize_synchronized_production_archive(
        selected_catalog,
        archive_client,
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
        symbols=["XRPEUR"],
    )

    assert selected_catalog.coverage_calls == ["XRPEUR"]
    xrp = next(item for item in archive["datasets"] if item["symbol"] == "XRPEUR")
    assert not xrp["pending_partition_months"]
    assert len(archive["datasets"]) == len(FROZEN_EUR_SYMBOLS)


def test_catalog_gap_metadata_does_not_discard_valid_candles_but_duplicates_block(
    tmp_path: Path,
) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3), gaps={"ETHEUR": (date(2025, 1, 13),)}),
        FixtureArchiveClient(duplicate_source=("BTCEUR", "2025-02-03")),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )

    assert archive["status"] == "blocked"
    eth = next(item for item in archive["datasets"] if item["symbol"] == "ETHEUR")
    assert not eth["pending_partition_months"]
    assert eth["analysis_ranges"]
    assert any("BTCEUR 2025-02 blocked" in reason for reason in archive["blocking_reasons"])
    with pytest.raises(ValueError, match="not fully covered"):
        create_production_snapshot_manifest(
            tmp_path,
            archive["datasets"][0]["dataset_id"],
            datetime(2025, 2, 1, tzinfo=timezone.utc),
            datetime(2025, 2, 4, tzinfo=timezone.utc),
            retrieved_at=NOW,
        )


def test_snapshot_replay_fails_closed_when_a_partition_manifest_is_tampered(tmp_path: Path) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
    )
    eth = next(item for item in archive["datasets"] if item["symbol"] == "ETHEUR")
    snapshot = create_production_snapshot_manifest(
        tmp_path,
        eth["dataset_id"],
        datetime(2025, 1, 2, tzinfo=timezone.utc),
        datetime(2025, 1, 3, tzinfo=timezone.utc),
        retrieved_at=NOW,
    )
    manifest_path = tmp_path / snapshot["partitions"][0]["manifest_path"]
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["row_count"] = 1
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    with pytest.raises(
        ValueError,
        match="partition manifest checksum mismatch|partition row_count drifted from the index",
    ):
        load_production_snapshot_candles(Path(snapshot["manifest_path"]))


def test_sync_cancels_at_a_safe_partition_boundary_and_keeps_completed_work(tmp_path: Path) -> None:
    """A cooperative cancel stops downloading but never corrupts admitted work."""
    completed_partitions: list[int] = []

    def progress(completed: int, total: int, failed: int) -> None:
        completed_partitions.append(completed)

    # Cancel as soon as the first partition has been admitted and written.
    def should_cancel() -> bool:
        return any(count >= 1 for count in completed_partitions)

    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=2,
        progress_callback=progress,
        should_cancel=should_cancel,
    )

    assert archive["cancelled"] is True
    # At least one partition was durably admitted; the rest remain pending, so
    # the run stopped at a boundary rather than finishing everything.
    assert archive["preview"]["verified_partitions"] >= 1
    assert archive["preview"]["verified_partitions"] <= 2
    assert archive["preview"]["pending_partitions"] > 0

    # The durable index is consistent and re-readable after a cancel.
    reread = read_synchronized_production_archive(tmp_path)
    assert reread["preview"]["verified_partitions"] == archive["preview"]["verified_partitions"]
    assert "cancelled" not in reread


def test_sync_cancel_requested_before_any_download_admits_nothing(tmp_path: Path) -> None:
    archive = synchronize_synchronized_production_archive(
        FixtureCatalogClient(last_date=date(2025, 2, 3)),
        FixtureArchiveClient(),
        tmp_path,
        retrieved_at=NOW,
        max_workers=1,
        should_cancel=lambda: True,
    )
    assert archive["cancelled"] is True
    assert archive["preview"]["verified_partitions"] == 0
    assert archive["preview"]["pending_partitions"] > 0
