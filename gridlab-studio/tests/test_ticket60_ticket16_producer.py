from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from backend import research_ticket16_producer as producer
from backend.research_ticket16_producer import (
    Ticket16CandidateIdentity,
    build_ticket16_candidate_artifact,
    produce_ticket16_candidate_artifact,
)
from gridlab.core.models import Candle
from gridlab.research.execution_identity import execution_configuration_identity


SOURCE_START = datetime(2023, 4, 1, tzinfo=timezone.utc)
DEVELOPMENT_END = datetime(2026, 2, 1, tzinfo=timezone.utc)
SOURCE_END = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _monthly_development_records() -> list[Candle]:
    records: list[Candle] = []
    year, month = SOURCE_START.year, SOURCE_START.month
    while (year, month) < (DEVELOPMENT_END.year, DEVELOPMENT_END.month):
        price = 100.0 + len(records)
        records.append(
            Candle(
                timestamp=datetime(year, month, 1, tzinfo=timezone.utc),
                open=price,
                high=price + 2,
                low=price - 2,
                close=price + 1,
                volume=1000.0,
                index=len(records),
            )
        )
        month += 1
        if month == 13:
            year += 1
            month = 1
    return records


def _identity() -> Ticket16CandidateIdentity:
    return Ticket16CandidateIdentity(
        project_id="project-exact",
        selection_id="selection-exact",
        search_job_id="search-exact",
        trial_ordinal=7,
        search_family_identity="family-identity",
        candidate_configuration_identity="search-candidate-identity",
        engine_configuration_identity="search-engine-identity",
        source_dataset_identity="selected-source-dataset-identity",
        source_range_identity="selected-source-range-identity",
    )


def _runner_capture(captured: dict[str, Any]):
    def run(base, space, **kwargs):
        captured["base"] = base
        captured["space"] = space
        captured["kwargs"] = kwargs
        contract = base["development_holdout_contract"]
        execution_identity = execution_configuration_identity(
            base,
            development_dataset_identity=contract["development"]["dataset_identity"],
            interval=contract["interval"],
        )
        contract = base["development_holdout_contract"]
        return {
            "identity": {"execution_configuration_identity": execution_identity},
            "data_window_contract": contract,
            "methodology": {
                "development_search": kwargs["methodology_context"][
                    "development_search"
                ],
                "candidate_configuration": {
                    "identity": kwargs["methodology_context"][
                        "candidate_configuration_identity"
                    ]
                },
            },
        }

    return run


def test_ticket16_candidate_producer_passes_development_only_records_and_distinct_identities():
    captured: dict[str, Any] = {}
    records = _monthly_development_records()
    artifact = build_ticket16_candidate_artifact(
        identity=_identity(),
        base_configuration={
            "symbol": "BTCEUR",
            "initial_cash": 250,
            "grid": {"initial_width": 0.1},
        },
        search_space={"grid.initial_width": [0.1, 0.2]},
        candidate_configurations=[
            {"grid.initial_width": 0.1},
            {"grid.initial_width": 0.2},
        ],
        development_records=records,
        source_start=SOURCE_START,
        source_end_exclusive=SOURCE_END,
        source_dataset_identity="selected-source-dataset-identity",
        source_range_identity="selected-source-range-identity",
        symbol="BTCEUR",
        interval="1mo",
        calendar={"coverage_complete": True, "missing_bucket_starts": []},
        progress=lambda phase, amount: captured.setdefault("progress", []).append(
            (phase, amount)
        ),
        evidence_runner=_runner_capture(captured),
    )

    contract = captured["base"]["development_holdout_contract"]
    assert artifact["artifact_kind"] == producer.TICKET16_ARTIFACT_KIND
    assert artifact["project_id"] == "project-exact"
    assert artifact["search_job_id"] == "search-exact"
    assert artifact["trial_ordinal"] == 7
    assert artifact["candidate_configuration_identity"] == "search-candidate-identity"
    assert artifact["engine_configuration_identity"] == "search-engine-identity"
    assert artifact["execution_configuration_identity"].startswith(
        "execution-configuration/v1:sha256:"
    )
    assert artifact["execution_configuration_identity"] != artifact[
        "engine_configuration_identity"
    ]
    assert artifact["development_dataset_identity"] == contract["development"][
        "dataset_identity"
    ]
    assert artifact["source_dataset_identity"] == "selected-source-dataset-identity"
    assert contract["source"]["records_scope"] == "development_only"
    assert contract["locked_holdout"]["status"] == "NOT_EVALUATED"
    assert contract["locked_holdout"]["values_read"] is False
    assert contract["locked_holdout"]["values_exposed"] is False
    assert all(
        record["timestamp"] < DEVELOPMENT_END
        for record in captured["base"]["data"]["records"]
    )
    assert captured["kwargs"]["candidate_configurations"] == [
        {"grid.initial_width": 0.1},
        {"grid.initial_width": 0.2},
    ]


def test_archive_producer_requests_only_the_development_snapshot(monkeypatch):
    requested: list[tuple[str, datetime, datetime]] = []

    class ArchiveRepository:
        def create_snapshot(self, dataset_id, start, end):
            requested.append((dataset_id, start, end))
            return {"manifest_path": "verified-development-manifest.json"}

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        producer,
        "load_production_snapshot_candles",
        lambda path: _monthly_development_records(),
    )
    selection = SimpleNamespace(
        role="strict_replay",
        project_id="project-exact",
        selection_id="selection-exact",
        dataset_id="archive-dataset",
        dataset_identity="selected-source-dataset-identity",
        range_identity="selected-source-range-identity",
        requested_start=SOURCE_START,
        requested_end=SOURCE_END,
        symbol="BTCEUR",
        interval="1mo",
    )

    artifact = produce_ticket16_candidate_artifact(
        identity=_identity(),
        base_configuration={
            "symbol": "BTCEUR",
            "initial_cash": 250,
            "grid": {"initial_width": 0.1},
        },
        search_space={"grid.initial_width": [0.1, 0.2]},
        candidate_configurations=[
            {"grid.initial_width": 0.1},
            {"grid.initial_width": 0.2},
        ],
        selection=selection,
        archive_repository=ArchiveRepository(),
        calendar={"coverage_complete": True, "missing_bucket_starts": []},
        evidence_runner=_runner_capture(captured),
    )

    assert requested == [("archive-dataset", SOURCE_START, DEVELOPMENT_END)]
    assert artifact["data_role"] == "development"
    assert captured["base"]["data"]["records"]


@pytest.mark.parametrize("role", ["descriptive", "strict_replay_pending"])
def test_archive_producer_rejects_non_strict_development_selection(role):
    selection = SimpleNamespace(
        role=role,
        project_id="project-exact",
        selection_id="selection-exact",
        dataset_id="archive-dataset",
        dataset_identity="selected-source-dataset-identity",
        range_identity="selected-source-range-identity",
        requested_start=SOURCE_START,
        requested_end=SOURCE_END,
        symbol="BTCEUR",
        interval="1mo",
    )

    with pytest.raises(ValueError, match="strict-replay"):
        produce_ticket16_candidate_artifact(
            identity=_identity(),
            base_configuration={},
            search_space={},
            candidate_configurations=[],
            selection=selection,
            archive_repository=object(),
        )


def test_archive_producer_rejects_another_project_selection_before_snapshot():
    class ArchiveRepository:
        def create_snapshot(self, *_args):
            pytest.fail("a mismatched selection must be rejected before archive access")

    selection = SimpleNamespace(
        role="strict_replay",
        project_id="project-exact",
        selection_id="selection-rebound",
        dataset_id="archive-dataset",
        dataset_identity="selected-source-dataset-identity",
        range_identity="selected-source-range-identity",
        requested_start=SOURCE_START,
        requested_end=SOURCE_END,
        symbol="BTCEUR",
        interval="1mo",
    )

    with pytest.raises(ValueError, match="exact data selection"):
        produce_ticket16_candidate_artifact(
            identity=_identity(),
            base_configuration={},
            search_space={},
            candidate_configurations=[],
            selection=selection,
            archive_repository=ArchiveRepository(),
        )
