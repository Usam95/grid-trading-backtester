from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from backend.studio_analysis import DatasetAnalysisService


ARCHIVE = Path(__file__).resolve().parents[1] / ".studio" / "production-archive"


def test_dataset_browser_reports_backend_symbols_and_verified_ranges() -> None:
    response = DatasetAnalysisService(ARCHIVE).datasets()
    assert response["status"] == "blocked"
    assert {item["symbol"] for item in response["datasets"] if item["verified_ranges"]} == {
        "BNBEUR", "BTCEUR", "DOGEEUR", "ETHEUR", "PEPEEUR", "SOLEUR", "XRPEUR",
    }
    assert {item["symbol"] for item in response["datasets"]} == set(response["symbols"])
    assert len(response["datasets"]) == 7
    assert response["blocking_reasons"]
    assert all(item["validation"]["status"] == "verified" for item in response["datasets"])
    assert all(item["local_coverage"] for item in response["datasets"])


def test_verified_dataset_remains_analyzable_when_unrelated_archive_partitions_are_blocked() -> None:
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    verified = dataset["verified_ranges"][0]
    result = DatasetAnalysisService(ARCHIVE).analyze(
        dataset["dataset_id"],
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
    )
    assert dataset["readiness"] == "ready"
    assert result["status"] == "ready"
    assert result["artifact_id"]
    assert result["failure_reasons"] == []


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
    second = service.analyze(dataset["dataset_id"], start, end, max_points=3, range_identity=first["range"]["identity"])
    assert first["status"] == "ready"
    assert first["artifact_id"] == second["artifact_id"]
    assert first["report_id"] == second["report_id"]
    assert len(first["analysis"]["series"]) <= 3
    assert first["source_interval"] == "1m"
    assert first["source_rows"] == 41280
    assert first["downsampled"] is True
    assert "normalized_performance" in first["analysis"]["series"][0]
    assert {"open", "high", "low", "close", "volume", "return", "drawdown", "rolling_volatility", "high_low_range"} <= set(first["analysis"]["series"][0])
