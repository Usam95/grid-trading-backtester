from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.studio_panels import studio_production_panel_repository


def _write_analysis_archive(root: Path) -> tuple[str, datetime, datetime]:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    open_times = pd.date_range(start, end, freq="1min", inclusive="left")
    closes = [100.0 + index * 0.1 + (index % 4) * 0.03 for index in range(len(open_times))]
    frame = pd.DataFrame(
        {
            "open_time": open_times,
            "open": closes,
            "high": [value + 0.2 for value in closes],
            "low": [value - 0.2 for value in closes],
            "close": closes,
            "volume": [1.0 + index / 100 for index in range(len(open_times))],
        }
    )
    partition_path = root / "BTCEUR" / "2025-01.parquet"
    partition_path.parent.mkdir(parents=True)
    frame.to_parquet(partition_path, index=False)

    dataset_id = "ticket61-analysis-dataset-v1"
    coverage = {"start": start.isoformat(), "end": end.isoformat()}
    partition = {
        "month": "2025-01",
        "interval": "1m",
        "partition_id": "ticket61-analysis-partition-v1",
        "path": str(partition_path.relative_to(root)),
        "coverage_start": start.isoformat(),
        "coverage_end": end.isoformat(),
        "active": True,
        "verification_status": "verified",
        "quality": {
            "rows": len(frame),
            "gaps": 0,
            "duplicates": 0,
            "out_of_order": 0,
            "invalid_records": 0,
        },
    }
    index = {
        "archive_id": "ticket61-analysis-fixture",
        "retrieved_at": end.isoformat(),
        "status": "ready",
        "sources": [],
        "preview": {"pending_partitions": 0},
        "blocking_reasons": [],
        "datasets": [
            {
                "symbol": "BTCEUR",
                "dataset_id": dataset_id,
                "quote_asset": "EUR",
                "coverage": {
                    "first_date": start.date().isoformat(),
                    "last_date": start.date().isoformat(),
                    "intervals": ["1m"],
                    "known_gap_dates": [],
                    "evidence_urls": [],
                },
                "analysis_ranges": [coverage],
                "verified_ranges": [coverage],
                "total_rows": len(frame),
                "stored_bytes": partition_path.stat().st_size,
                "estimated_download_bytes": 0,
                "estimated_additional_storage_bytes": 0,
                "partition_identities": [partition["partition_id"]],
                "pending_partition_months": [],
                "partitions": [partition],
            }
        ],
    }
    # Keep the archive fixture local and deterministic. The test substitutes
    # only the archive index reader; the actual endpoint and analysis service
    # load and process the Parquet candles above.
    (root / "index.json").write_text(
        json.dumps(index), encoding="utf-8"
    )
    return dataset_id, start, end


def test_shared_dataset_analysis_route_is_deterministic_for_parity_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    dataset_id, start, end = _write_analysis_archive(tmp_path)
    monkeypatch.setattr(
        "backend.studio_analysis.service.read_synchronized_production_archive",
        lambda _root: json.loads(
            (tmp_path / "index.json").read_text(encoding="utf-8")
        ),
    )
    monkeypatch.setitem(
        app.dependency_overrides,
        studio_production_panel_repository,
        lambda: SimpleNamespace(root=tmp_path),
    )

    # The payload is valid under the shared generated DatasetAnalysisRequest.
    # The separately focused frontend test exercises both actual request
    # adapters. This test proves the Shared Studio route produces a stable
    # identity for that generated request against real Parquet candles.
    request = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "profile": "descriptive.v1",
        "max_points": 12,
    }
    with TestClient(app) as client:
        first_response = client.post(
            f"/api/studio/datasets/{dataset_id}/analysis", json=request
        )
        second_response = client.post(
            f"/api/studio/datasets/{dataset_id}/analysis", json=request
        )

    assert first_response.status_code == 200, first_response.text
    assert second_response.status_code == 200, second_response.text
    first = first_response.json()
    second = second_response.json()

    assert first["status"] == second["status"] == "ready"
    assert first["dataset"]["dataset_id"] == second["dataset"]["dataset_id"] == dataset_id
    assert first["range"]["identity"] == second["range"]["identity"]
    assert first["artifact_id"] == second["artifact_id"]
    assert first["report_id"] == second["report_id"]
    assert first["analysis"] == second["analysis"]
    assert first["quality"] == second["quality"] == {
        "rows": 30,
        "gaps": 0,
        "duplicates": 0,
        "out_of_order": 0,
        "invalid_records": 0,
    }
