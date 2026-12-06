from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from backend.studio_analysis import DatasetAnalysisService
from backend.schemas import DatasetQuality


def _service_with_two_partitions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    missing_quality: bool = False,
) -> tuple[DatasetAnalysisService, datetime, datetime]:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    middle = start + timedelta(minutes=2)
    end = middle + timedelta(minutes=2)
    partition_frames: dict[str, pd.DataFrame] = {}
    partitions: list[dict[str, Any]] = []

    for number, (partition_start, partition_end) in enumerate(
        ((start, middle), (middle, end))
    ):
        path = tmp_path / f"partition-{number}.parquet"
        path.touch()
        times = pd.date_range(
            partition_start, partition_end, freq="1min", inclusive="left"
        )
        partition_frames[str(path)] = pd.DataFrame(
            {
                "open_time": times,
                "open": [100.0 + i for i in range(len(times))],
                "high": [101.0 + i for i in range(len(times))],
                "low": [99.0 + i for i in range(len(times))],
                "close": [100.5 + i for i in range(len(times))],
                "volume": [10.0 + i for i in range(len(times))],
            }
        )
        partition: dict[str, Any] = {
            "active": True,
            "verification_status": "verified",
            "coverage_start": partition_start.isoformat(),
            "coverage_end": partition_end.isoformat(),
            "path": path.name,
            "interval": "1m",
            "partition_id": f"partition-{number}",
            "normalized_sha256": f"sha256-{number}",
            "month": f"2025-01-{number}",
            "invalid_open_times": [],
        }
        if not (missing_quality and number == 1):
            partition["quality"] = {
                "rows": 2,
                "gaps": 0,
                "duplicates": 0,
                "out_of_order": 1,
                "invalid_records": 0,
            }
        partitions.append(partition)

    analysis_range = {"start": start.isoformat(), "end": end.isoformat()}
    dataset = {
        "dataset_id": "dataset-1",
        "symbol": "BTCEUR",
        "quote_asset": "EUR",
        "base_asset": "BTC",
        "partitions": partitions,
        "coverage": {
            "first_date": start.date().isoformat(),
            "last_date": end.date().isoformat(),
            "intervals": ["1m"],
            "known_gap_dates": [],
            "evidence_urls": [],
        },
        "analysis_ranges": [analysis_range],
        "verified_ranges": [analysis_range],
        "pending_partition_months": [],
        "total_rows": 4,
        "stored_bytes": 0,
        "partition_count": 2,
    }
    index = {
        "datasets": [dataset],
        "archive_id": "archive-1",
        "retrieved_at": end.isoformat(),
        "status": "ready",
        "blocking_reasons": [],
        "preview": {"symbols": []},
    }
    service = DatasetAnalysisService(tmp_path)
    monkeypatch.setattr(service, "index", lambda: index)
    monkeypatch.setattr(
        "backend.studio_analysis.pd.read_parquet",
        lambda path: partition_frames[str(path)],
    )
    return service, start, end


def test_source_order_quality_aggregates_when_partition_scopes_cover_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, start, end = _service_with_two_partitions(tmp_path, monkeypatch)

    result = service.analyze("dataset-1", start, end)

    assert result["status"] == "ready"
    assert result["quality"]["out_of_order"] == 2
    assert DatasetQuality.model_validate(result["quality"]).out_of_order == 2


def test_source_order_quality_is_unmeasured_for_partial_partition_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, start, end = _service_with_two_partitions(tmp_path, monkeypatch)

    partial = service.analyze("dataset-1", start + timedelta(minutes=1), end)

    assert partial["status"] == "ready"
    assert partial["quality"]["out_of_order"] is None
    quality = DatasetQuality.model_validate(partial["quality"])
    assert quality.out_of_order is None


def test_source_order_quality_is_unmeasured_when_provenance_count_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, start, end = _service_with_two_partitions(
        tmp_path, monkeypatch, missing_quality=True
    )

    result = service.analyze("dataset-1", start, end)

    assert result["status"] == "ready"
    assert result["quality"]["out_of_order"] is None
