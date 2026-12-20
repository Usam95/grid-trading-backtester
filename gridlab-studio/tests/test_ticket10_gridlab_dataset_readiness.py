from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.studio_analysis import DatasetAnalysisService
from archive_test_support import PRODUCTION_ARCHIVE as ARCHIVE


@pytest.fixture(autouse=True)
def _bind_test_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_PRODUCTION_ARCHIVE", str(ARCHIVE))


def _client(tmp_path: Path) -> TestClient:
    return TestClient(app)


def _range_pairs(items: list[dict[str, object]]) -> list[tuple[str, str]]:
    return [(item["start"], item["end"]) for item in items]


def _iso(value: object) -> object:
    return value.isoformat() if isinstance(value, datetime) else value


def _gridlab_selection(client: TestClient, symbol: str, start: str, end: str, **extra: object) -> dict[str, object]:
    payload = {
        "symbol": symbol,
        "start": _iso(start),
        "end": _iso(end),
        **extra,
    }
    response = client.post("/api/studio/gridlab/datasets/selection", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_gridlab_selection_matches_experiments_dataset_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    expected = DatasetAnalysisService(ARCHIVE).datasets()
    btceur = next(item for item in expected["datasets"] if item["symbol"] == "BTCEUR")
    first_range = btceur["verified_ranges"][0]

    with TestClient(app) as client:
        experiments = client.get("/api/studio/datasets")
        assert experiments.status_code == 200, experiments.text
        gridlab = _gridlab_selection(
            client,
            "BTCEUR",
            first_range["start"],
            first_range["end"],
        )

    experiments_browser = experiments.json()
    gridlab_browser = gridlab["browser"]

    assert [item["symbol"] for item in experiments_browser["datasets"]] == [
        item["symbol"] for item in gridlab_browser["datasets"]
    ]
    assert _range_pairs(
        experiments_browser["datasets"][0]["verified_ranges"]
    ) == _range_pairs(gridlab_browser["datasets"][0]["verified_ranges"])
    assert {
        item["symbol"]: _range_pairs(item["verified_ranges"])
        for item in experiments_browser["datasets"]
    } == {
        item["symbol"]: _range_pairs(item["verified_ranges"])
        for item in gridlab_browser["datasets"]
    }


def test_gridlab_selection_returns_backend_owned_deterministic_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    verified = dataset["verified_ranges"][0]

    with TestClient(app) as client:
        first = _gridlab_selection(
            client,
            "BTCEUR",
            verified["start"],
            verified["end"],
        )
        second = _gridlab_selection(
            client,
            "BTCEUR",
            verified["start"],
            verified["end"],
            dataset_identity=first["dataset_identity"],
        )

    assert first["dataset_identity"] == second["dataset_identity"]
    assert len(first["dataset_identity"]) == 64


def test_gridlab_selection_rejects_stale_dataset_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    verified = dataset["verified_ranges"][0]

    with TestClient(app) as client:
        selected = _gridlab_selection(
            client,
            "BTCEUR",
            verified["start"],
            verified["end"],
        )

        original = DatasetAnalysisService.datasets

        def tampered(self: DatasetAnalysisService) -> dict[str, object]:
            payload = copy.deepcopy(original(self))
            first_dataset = next(
                item for item in payload["datasets"] if item["symbol"] == "BTCEUR"
            )
            first_dataset["stored_bytes"] = int(first_dataset["stored_bytes"]) + 1
            return payload

        monkeypatch.setattr(DatasetAnalysisService, "datasets", tampered)
        response = client.post(
            "/api/studio/gridlab/datasets/selection",
            json={
                "symbol": "BTCEUR",
                "start": _iso(verified["start"]),
                "end": _iso(verified["end"]),
                "dataset_identity": selected["dataset_identity"],
            },
        )

    assert response.status_code == 400
    assert "dataset identity mismatch" in response.json()["detail"]


def test_gridlab_selection_rejects_strict_replay_for_pending_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    pending_range = dataset["analysis_ranges"][0]

    with TestClient(app) as client:
        response = client.post(
            "/api/studio/gridlab/datasets/selection",
            json={
                "symbol": "BTCEUR",
                "start": _iso(pending_range["start"]),
                "end": _iso(pending_range["end"]),
                "strict_replay": True,
            },
        )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "strict replay requires a verified range" in detail
    assert "/api/studio/archives/binance/eur/synchronize/jobs?symbol=BTCEUR" in detail


def test_gridlab_selection_points_to_existing_archive_sync_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "BTCEUR")
    pending_range = dataset["analysis_ranges"][0]

    with TestClient(app) as client:
        response = _gridlab_selection(
            client,
            "BTCEUR",
            pending_range["start"],
            pending_range["end"],
        )

    assert response["readiness"] == "pending"
    assert response["archive_sync"]["list_jobs_path"] == "/api/studio/archives/binance/eur/synchronize/jobs"
    assert response["archive_sync"]["create_job_path"] == "/api/studio/archives/binance/eur/synchronize/jobs"
    assert response["archive_sync"]["create_symbol_job_path"] == "/api/studio/archives/binance/eur/synchronize/jobs?symbol=BTCEUR"


def test_gridlab_selection_reports_ready_blocked_and_unavailable_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    ready_dataset = next(item for item in browser["datasets"] if item["symbol"] == "SOLEUR")
    ready_range = ready_dataset["verified_ranges"][0]

    with TestClient(app) as client:
        ready = _gridlab_selection(
            client,
            "SOLEUR",
            ready_range["start"],
            ready_range["end"],
        )

        original = DatasetAnalysisService.datasets

        def blocked(self: DatasetAnalysisService) -> dict[str, object]:
            payload = copy.deepcopy(original(self))
            dataset = next(item for item in payload["datasets"] if item["symbol"] == "SOLEUR")
            dataset["validation"]["status"] = "blocked"
            dataset["blocking_reasons"] = ["fixture blocked range"]
            return payload

        monkeypatch.setattr(DatasetAnalysisService, "datasets", blocked)
        blocked = client.post(
            "/api/studio/gridlab/datasets/selection",
            json={
                "symbol": "SOLEUR",
                "start": _iso(ready_range["start"]),
                "end": _iso(ready_range["end"]),
            },
        )

        def unavailable(self: DatasetAnalysisService) -> dict[str, object]:
            payload = copy.deepcopy(original(self))
            payload["datasets"] = [
                item for item in payload["datasets"] if item["symbol"] != "SOLEUR"
            ]
            payload["symbols"] = [item for item in payload["symbols"] if item != "SOLEUR"]
            return payload

        monkeypatch.setattr(DatasetAnalysisService, "datasets", unavailable)
        unavailable = client.post(
            "/api/studio/gridlab/datasets/selection",
            json={
                "symbol": "SOLEUR",
                "start": _iso(ready_range["start"]),
                "end": _iso(ready_range["end"]),
            },
        )

    assert ready["readiness"] == "ready"
    assert blocked.status_code == 200, blocked.text
    assert blocked.json()["readiness"] == "blocked"
    assert unavailable.status_code == 200, unavailable.text
    assert unavailable.json()["readiness"] == "unavailable"
