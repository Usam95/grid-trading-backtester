from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import pytest
from fastapi import HTTPException
from backend.app import get_production_archive_inventory
from backend.archive_inventory import (
    ArchiveInventoryError,
    build_archive_inventory,
    production_archive_inventory,
    read_archive_metadata,
)
from backend.schemas import (
    ProductionArchiveInventoryDataset,
    ProductionArchiveRepairPlanItem,
)


def _index(*, stored_bytes: int = 100, pending_bytes: int = 40) -> dict[str, Any]:
    return {
        "archive_id": "gridlab.production-eur.v1",
        "retrieved_at": "2026-12-01T00:00:00+00:00",
        "interval": "1m",
        "sources": [{"kind": "production_exchange_info", "identity": "source-a"}],
        "preview": {
            "preview_id": "preview-a",
            "symbols": [
                {
                    "symbol": "BTCEUR",
                    "estimated_download_bytes": pending_bytes,
                    "estimated_storage_bytes": pending_bytes * 2,
                    "plans": [
                        {
                            "month": "2025-02",
                            "source_kind": "monthly_archive",
                            "reason": "missing",
                            "coverage_start": "2025-02-01T00:00:00+00:00",
                            "coverage_end": "2025-03-01T00:00:00+00:00",
                            "expected_rows": 40_320,
                            "estimated_download_bytes": pending_bytes,
                            "estimated_storage_bytes": pending_bytes * 2,
                            "source_labels": ["2025-02"],
                        }
                    ],
                }
            ],
        },
        "datasets": [
            {
                "symbol": "BTCEUR",
                "dataset_id": "dataset-a",
                "quote_asset": "EUR",
                "coverage": {
                    "first_date": "2025-01-01",
                    "last_date": "2025-02-28",
                    "known_gap_dates": [],
                    "evidence_urls": ["https://example.invalid/BTCEUR"],
                },
                "analysis_ranges": [
                    {
                        "start": "2025-01-01T00:00:00+00:00",
                        "end": "2025-02-01T00:00:00+00:00",
                    }
                ],
                "verified_ranges": [
                    {
                        "start": "2025-01-01T00:00:00+00:00",
                        "end": "2025-02-01T00:00:00+00:00",
                    }
                ],
                "total_rows": 44_640,
                "stored_bytes": stored_bytes,
                "estimated_download_bytes": pending_bytes,
                "estimated_additional_storage_bytes": pending_bytes * 2,
                "partition_identities": ["partition-a"],
                "pending_partition_months": ["2025-02"],
                "partitions": [
                    {
                        "partition_id": "partition-a",
                        "dataset_id": "dataset-a",
                        "manifest_identity": "manifest-a",
                        "normalized_sha256": "sha-a",
                        "month": "2025-01",
                        "active": True,
                        "verification_status": "verified",
                        "quality": {"rows": 44_640, "gaps": 0},
                    }
                ],
            }
        ],
    }


def test_scoped_integrity_reads_only_requested_symbol_and_month(monkeypatch, tmp_path):
    import copy
    index = _index()
    dataset = index["datasets"][0]
    original = {**dataset["partitions"][0], "path": "partition.parquet", "manifest_path": "manifest.json"}
    dataset["partitions"] = [
        {**original, "active": True, "month": "2025-01"},
        {**original, "active": True, "month": "2025-02"},
    ]
    other = copy.deepcopy(dataset)
    other["symbol"] = "ETHEUR"
    index["datasets"].append(other)
    observed = []
    monkeypatch.setattr("backend.archive_inventory.read_archive_metadata", lambda _: index)
    monkeypatch.setattr("backend.archive_inventory._read_verified_partition_manifest",
                        lambda root, partition, **kwargs: observed.append((kwargs["expected_symbol"], partition["month"])))
    scoped = production_archive_inventory(
        tmp_path, symbol="BTCEUR", start=datetime(2025, 2, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2025, 3, 1, tzinfo=timezone.utc),
    )
    assert observed == [("BTCEUR", "2025-02")]
    assert [row["symbol"] for row in scoped["datasets"]] == ["BTCEUR"]
    assert scoped["integrity_scope"]["start"] == "2025-02-01T00:00:00+00:00"


def test_metadata_changes_change_inventory_and_repair_plan() -> None:
    first = build_archive_inventory(_index())
    changed_index = _index(stored_bytes=250, pending_bytes=900)
    changed_index["datasets"][0]["coverage"]["known_gap_dates"] = ["2025-01-12"]
    changed_index["datasets"][0]["partitions"][0]["quality"]["gaps"] = 1
    changed_index["sources"][0]["identity"] = "source-b"
    second = build_archive_inventory(changed_index)

    first_row = first["datasets"][0]
    second_row = second["datasets"][0]
    assert first["inventory_identity"] != second["inventory_identity"]
    assert first_row["actual_admitted_bytes"] == 100
    assert second_row["actual_admitted_bytes"] == 250
    assert first_row["estimated_pending_download_bytes"] == 40
    assert second_row["estimated_pending_download_bytes"] == 900
    assert first_row["strict_replay_readiness"] == "partial"
    assert second_row["strict_replay_readiness"] == "blocked"
    assert second_row["analysis_readiness"] == "ready"
    assert second_row["quality_findings"] == [
        "2025-01: 1 gaps",
        "source coverage: known gap 2025-01-12",
    ]
    assert first_row["repair_plan"][0]["operation"] == "acquire_official_partition"
    assert second_row["repair_plan"][0]["reason"] == "known_source_quality_gap"
    assert (
        second_row["repair_plan"][0]["operation"]
        == "review_known_source_quality_gap"
    )
    assert second_row["repair_plan"][0]["estimated_download_bytes"] == 0
    assert any(
        plan["reason"] == "source_known_gap:2025-01-12"
        for plan in second_row["repair_plan"]
    )
    assert first_row["source_identities"] == ["source-a"]
    assert second_row["source_identities"] == ["source-b"]


def test_archive_inventory_reads_index_without_market_value_loaders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "index.json").write_text(json.dumps(_index()), encoding="utf-8")

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("metadata inventory must not open market-value data")

    monkeypatch.setattr(pd, "read_parquet", forbidden)
    monkeypatch.setattr(pq, "read_table", forbidden)
    monkeypatch.setattr(
        "gridlab.data.binance_panel.read_synchronized_production_archive", forbidden
    )
    monkeypatch.setattr(
        "gridlab.data.binance_panel.load_production_snapshot_candles", forbidden
    )

    result = production_archive_inventory(tmp_path)

    assert result["datasets"][0]["symbol"] == "BTCEUR"
    assert result["datasets"][0]["analysis_readiness"] == "ready"
    assert result["datasets"][0]["strict_replay_readiness"] == "blocked"


def test_disk_manifest_mismatch_blocks_readiness_and_plans_safe_reverification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _index()
    index["datasets"][0]["partitions"][0].update(
        {
            "path": "BTCEUR/2025-01/data.parquet",
            "manifest_path": "BTCEUR/2025-01/manifest.json",
        }
    )
    partition_root = tmp_path / "BTCEUR" / "2025-01"
    partition_root.mkdir(parents=True)
    (partition_root / "data.parquet").write_bytes(b"fixture payload")
    (partition_root / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "index.json").write_text(json.dumps(index), encoding="utf-8")

    def reject_manifest(*_args: object, **_kwargs: object) -> None:
        raise ValueError("partition manifest checksum mismatch")

    monkeypatch.setattr(
        "backend.archive_inventory._read_verified_partition_manifest", reject_manifest
    )
    result = production_archive_inventory(tmp_path)
    row = result["datasets"][0]

    assert row["strict_replay_readiness"] == "blocked"
    assert any(
        value.startswith(
            "2025-01: on-disk verification failed: partition manifest checksum mismatch"
        )
        for value in row["quality_findings"]
    )
    repair = next(item for item in row["repair_plan"] if item["month"] == "2025-01")
    assert repair["operation"] == "reverify_existing_partition"
    assert repair["reason"] == "disk_verification_failed"
    assert repair["estimated_download_bytes"] == 0
    assert repair["preserves_admitted_partition"] is True


def test_repair_action_rejects_stale_identity_and_dispatches_selected_symbol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app import execute_production_archive_repair
    from backend.schemas import ProductionArchiveRepairRequest

    class Repository:
        root = tmp_path
        calls: list[str] = []

    repository = Repository()
    (tmp_path / "index.json").write_text(json.dumps(_index()), encoding="utf-8")
    current = production_archive_inventory(tmp_path)

    with pytest.raises(HTTPException, match="repair plan is stale"):
        execute_production_archive_repair(
            ProductionArchiveRepairRequest(
                inventory_identity="0" * 64, symbol="BTCEUR"
            ),
            repository,
            object(),
        )
    assert repository.calls == []

    from backend import app as app_module

    monkeypatch.setattr(
        app_module,
        "create_archive_sync_job",
        lambda *, symbol, repository, store: (
            repository.calls.append(symbol) or {"symbol": symbol}
        ),
    )
    execute_production_archive_repair(
        ProductionArchiveRepairRequest(
            inventory_identity=current["inventory_identity"], symbol="BTCEUR"
        ),
        repository,
        object(),
    )
    assert repository.calls == ["BTCEUR"]


def test_repair_action_does_not_dispatch_review_only_quality_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app import execute_production_archive_repair
    from backend.schemas import ProductionArchiveRepairRequest

    index = _index()
    index["datasets"][0]["pending_partition_months"] = []
    index["datasets"][0]["coverage"]["known_gap_dates"] = []
    index["datasets"][0]["partitions"][0]["quality"]["gaps"] = 2
    current = build_archive_inventory(index)
    monkeypatch.setattr(
        "backend.app.production_archive_inventory", lambda _root: current
    )

    class Repository:
        root = tmp_path

    with pytest.raises(HTTPException, match="no executable repair"):
        execute_production_archive_repair(
            ProductionArchiveRepairRequest(
                inventory_identity=current["inventory_identity"], symbol="BTCEUR"
            ),
            Repository(),
            object(),
        )


def test_archive_index_metadata_size_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "index.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("backend.archive_inventory.MAX_INDEX_BYTES", 1)

    with pytest.raises(ArchiveInventoryError, match="metadata size limit"):
        read_archive_metadata(tmp_path)


def test_disjoint_verified_segments_are_reported_as_partial() -> None:
    index = _index()
    index["datasets"][0]["verified_ranges"].append(
        {
            "start": "2025-02-05T00:00:00+00:00",
            "end": "2025-02-10T00:00:00+00:00",
        }
    )

    result = build_archive_inventory(
        index, observed_at=datetime(2026, 12, 3, tzinfo=timezone.utc)
    )
    dataset = result["datasets"][0]

    assert dataset["strict_replay_readiness"] == "partial"
    assert (
        "verified coverage is partial or split into disjoint ranges"
        in dataset["strict_replay_blockers"]
    )
    assert dataset["verified_duration_seconds"] == 31 * 86_400 + 5 * 86_400


def test_intraday_first_observation_matches_date_only_source_coverage() -> None:
    index = _index()
    dataset = index["datasets"][0]
    dataset["coverage"].update(
        {"first_date": "2025-01-01", "last_date": "2025-01-31"}
    )
    dataset["verified_ranges"] = [
        {
            "start": "2025-01-01T08:00:00+00:00",
            "end": "2025-02-01T00:00:00+00:00",
        }
    ]

    result = build_archive_inventory(
        index, observed_at=datetime(2026, 12, 3, tzinfo=timezone.utc)
    )

    row = result["datasets"][0]
    assert row["strict_replay_readiness"] == "ready"
    assert "verified coverage is partial or split into disjoint ranges" not in row[
        "strict_replay_blockers"
    ]


def test_stale_and_conflicting_metadata_fail_closed() -> None:
    old_index = _index()
    stale = build_archive_inventory(
        old_index, observed_at=datetime(2027, 2, 1, tzinfo=timezone.utc)
    )
    assert stale["metadata_state"] == "stale"
    assert stale["datasets"][0]["strict_replay_readiness"] == "blocked"

    conflicting_index = _index()
    conflicting_index["sources"].append(
        {"kind": "production_exchange_info", "identity": "source-a", "url": "different"}
    )
    conflicting = build_archive_inventory(
        conflicting_index, observed_at=datetime(2026, 12, 3, tzinfo=timezone.utc)
    )
    assert conflicting["metadata_state"] == "conflicting"
    assert conflicting["datasets"][0]["strict_replay_readiness"] == "blocked"


def test_inventory_route_returns_typed_metadata_only_contract(tmp_path: Path) -> None:
    (tmp_path / "index.json").write_text(json.dumps(_index()), encoding="utf-8")

    class Repository:
        root = tmp_path

    response = get_production_archive_inventory(Repository())
    body = response.model_dump(mode="json")

    assert isinstance(response.datasets[0], ProductionArchiveInventoryDataset)
    assert isinstance(
        response.datasets[0].repair_plan[0], ProductionArchiveRepairPlanItem
    )
    assert body["archive_id"] == "gridlab.production-eur.v1"
    assert len(body["inventory_identity"]) == 64
    assert body["datasets"][0]["actual_admitted_bytes"] == 100
    assert body["datasets"][0]["strict_replay_readiness"] == "blocked"
    assert body["datasets"][0]["verified_ranges"][0]["identity"]
