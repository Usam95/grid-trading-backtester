from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import numpy as np

from backend.studio_analysis import DatasetAnalysisService, _extrema_preserving_indices
from archive_test_support import PRODUCTION_ARCHIVE as ARCHIVE


def test_dataset_browser_reports_analysis_and_strict_replay_ranges() -> None:
    response = DatasetAnalysisService(ARCHIVE).datasets()
    assert response["status"] in {"ready", "pending", "blocked"}
    assert response["datasets"]
    assert any(item["analysis_ranges"] for item in response["datasets"])
    assert {item["symbol"] for item in response["datasets"]} == set(response["symbols"])
    if response["status"] == "blocked":
        assert response["blocking_reasons"]
    assert all(
        item["validation"]["status"] in {"verified", "partial"}
        for item in response["datasets"]
    )
    assert all(item["local_coverage"] for item in response["datasets"])


def test_verified_dataset_remains_analyzable_when_unrelated_archive_partitions_are_blocked() -> (
    None
):
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    verified = dataset["analysis_ranges"][0]
    start = datetime.fromisoformat(verified["start"])
    end = min(datetime.fromisoformat(verified["end"]), start + timedelta(days=1))
    result = DatasetAnalysisService(ARCHIVE).analyze(
        dataset["dataset_id"],
        start,
        end,
        max_points=100,
    )
    assert dataset["readiness"] in {"ready", "partial"}
    assert result["status"] == "ready"
    assert result["artifact_id"]
    assert result["failure_reasons"] == []


def test_ready_symbol_stays_ready_when_archive_status_is_globally_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = json.loads((ARCHIVE / "index.json").read_text(encoding="utf-8"))
    dataset = deepcopy(
        next(item for item in source["datasets"] if item["symbol"] == "BTCEUR")
    )
    source["status"] = "blocked"
    source["blocking_reasons"] = ["ETHEUR 2025-02 blocked: checksum drift"]
    dataset["pending_partition_months"] = []
    source["datasets"] = [dataset]
    monkeypatch.setattr(
        "backend.studio_analysis.service.read_synchronized_production_archive",
        lambda _root: source,
    )

    browser = DatasetAnalysisService(ARCHIVE).datasets()

    assert browser["status"] == "blocked"
    assert browser["blocking_reasons"] == ["ETHEUR 2025-02 blocked: checksum drift"]
    assert browser["datasets"][0]["symbol"] == "BTCEUR"
    assert browser["datasets"][0]["readiness"] == "ready"
    assert browser["datasets"][0]["blocking_reasons"] == []


def test_checksum_verified_partial_history_is_available_for_descriptive_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = json.loads((ARCHIVE / "index.json").read_text(encoding="utf-8"))
    dataset = deepcopy(
        next(item for item in source["datasets"] if item["symbol"] == "BTCEUR")
    )
    partition = dataset["partitions"][0]
    partition["path"] = str(ARCHIVE / partition["path"])
    partition["quality"]["gaps"] = 1
    partition["gap_findings"] = ["1 official source minute is absent"]
    dataset["partitions"] = [partition]
    dataset["pending_partition_months"] = []
    dataset["analysis_ranges"] = [dataset["verified_ranges"][0]]
    dataset["verified_ranges"] = []
    selected_range_start = datetime.fromisoformat(
        dataset["analysis_ranges"][0]["start"]
    )
    partition["invalid_open_times"] = [
        (selected_range_start + timedelta(minutes=1)).isoformat()
    ]
    source["datasets"] = [dataset]
    monkeypatch.setattr(
        "backend.studio_analysis.service.read_synchronized_production_archive",
        lambda _root: source,
    )
    service = DatasetAnalysisService(tmp_path)
    browser = service.datasets()
    selected = browser["datasets"][0]
    start = datetime.fromisoformat(selected["analysis_ranges"][0]["start"])
    end = min(
        datetime.fromisoformat(selected["analysis_ranges"][0]["end"]),
        start + timedelta(days=1),
    )

    result = service.analyze(dataset["dataset_id"], start, end, max_points=100)

    assert selected["readiness"] == "ready"
    assert selected["validation"]["status"] == "partial"
    assert result["status"] == "ready"
    assert result["source_rows"] > 0
    assert result["quality"]["gaps"] == 0
    assert result["quality"]["invalid_records"] == 1


def test_ready_fixture_analysis_is_deterministic_and_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = json.loads((ARCHIVE / "index.json").read_text(encoding="utf-8"))
    source["status"] = "ready"
    source["blocking_reasons"] = []
    dataset = next(item for item in source["datasets"] if item["symbol"] == "BTCEUR")
    partition = dataset["partitions"][0]
    partition["path"] = str(ARCHIVE / partition["path"])
    monkeypatch.setattr(
        "backend.studio_analysis.service.read_synchronized_production_archive",
        lambda _root: source,
    )
    start = datetime.fromisoformat(dataset["verified_ranges"][0]["start"])
    end = datetime.fromisoformat(dataset["verified_ranges"][0]["end"])
    service = DatasetAnalysisService(tmp_path)
    first = service.analyze(dataset["dataset_id"], start, end, max_points=3)
    second = service.analyze(
        dataset["dataset_id"],
        start,
        end,
        max_points=3,
        range_identity=first["range"]["identity"],
    )
    assert first["status"] == "ready"
    assert first["artifact_id"] == second["artifact_id"]
    assert first["report_id"] == second["report_id"]
    assert len(first["analysis"]["series"]) <= 3
    assert first["source_interval"] == "1m"
    assert first["source_rows"] == 41280
    assert first["downsampled"] is True
    assert first["downsampling_method"] == "time_extrema.v1"
    assert "normalized_performance" in first["analysis"]["series"][0]
    assert {
        "open",
        "high",
        "low",
        "close",
        "volume",
        "return",
        "drawdown",
        "rolling_volatility",
        "high_low_range",
    } <= set(first["analysis"]["series"][0])


def test_downsampling_preserves_boundaries_and_price_volume_extrema() -> None:
    high = np.asarray([2.0, 9.0, 4.0, 3.0, 5.0, 6.0])
    low = np.asarray([1.0, 2.0, -4.0, 0.0, 1.0, 2.0])
    volume = np.asarray([2.0, 3.0, 4.0, 99.0, 5.0, 6.0])
    indices = _extrema_preserving_indices(high, low, volume, 5)
    assert list(indices) == [0, 1, 2, 3, 5]
