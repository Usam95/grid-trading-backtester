"""Ticket 87 schema and identity regressions."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.research_artifacts import (
    build_artifact_record,
    compact_result_summary,
    partition_payloads,
)
from backend.schemas import (
    GridLabIndicatorSnapshotSeries,
    GridLabRegimeEvidence,
    GridLabRunEngineEvidence,
)
from gridlab.research.regime_evidence import contract_regime_evidence


def _snapshot(index: int) -> dict[str, object]:
    return {
        "schema_version": "regime-indicator-snapshot/v1",
        "classifier_version": "regime-indicator-classifier/v1",
        "bar_index": index,
        "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "close": 100.0 + index,
        "fast_ema": 100.0 + index,
        "slow_ema": 99.0 + index,
        "ema_relationship": "fast_above_slow",
        "ema_slope": 0.1,
        "rsi": 55.0,
        "adx": 20.0,
        "atr": 1.0,
        "atr_pct": 0.01,
        "volatility_percentile": 0.5,
        "warmup": False,
        "missing_values": False,
        "state": "TREND_UP",
        "reason": "trend evidence",
    }


def test_v4_series_round_trips_json_and_reconstructs_legacy_reads() -> None:
    contract = contract_regime_evidence([_snapshot(0), _snapshot(1)], [])

    series = GridLabIndicatorSnapshotSeries.model_validate(contract.indicator_series)
    restored_series = GridLabIndicatorSnapshotSeries.model_validate(
        series.model_dump(mode="json")
    )

    assert restored_series.evidence_id == series.evidence_id
    assert len(restored_series) == 2
    assert restored_series[0].close == 100.0
    assert restored_series[-1].bar_index == 1


def test_v4_regime_identity_binds_ordered_events_and_details() -> None:
    contract = contract_regime_evidence(
        [_snapshot(0), _snapshot(1)],
        [
            {
                "grid_plan_epoch_id": "epoch-0",
                "bar_index": 0,
                "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
                "status": None,
            }
        ],
    )

    evidence = GridLabRegimeEvidence.model_validate(contract.to_payload())
    payload = evidence.model_dump(mode="json")
    restored = GridLabRegimeEvidence.model_validate(payload)

    assert restored.evidence_id == evidence.evidence_id
    assert restored.ordered_events[0].kind == "grid_plan_epoch"
    assert restored.indicator_evidence_id == contract.indicator_series["evidence_id"]

    payload["ordered_events"][0]["source_record_index"] = 1
    with pytest.raises(ValidationError):
        GridLabRegimeEvidence.model_validate(payload)


def test_legacy_snapshot_lists_are_normalized_before_backend_projection() -> None:
    snapshot = _snapshot(0)
    series = GridLabIndicatorSnapshotSeries.from_legacy([snapshot])

    assert series.source_count == 1
    assert series[0].model_dump(mode="json") == snapshot | {
        "timestamp": "2026-01-01T00:00:00Z"
    }


def test_v3_engine_payload_remains_readable_with_identity_bound_v4_projection() -> None:
    snapshot = _snapshot(0)
    legacy = GridLabRunEngineEvidence.model_validate(
        {
            "symbol": "ETHEUR",
            "bars": 1,
            "start": snapshot["timestamp"],
            "end": snapshot["timestamp"],
            "initial_cash": 1000.0,
            "final_equity": 1000.0,
            "fees_paid": 0.0,
            "metrics": {},
            "benchmarks": {},
            "execution_provenance": {},
            "equity_curve": [1000.0],
            "price_curve": [100.0],
            "indicator_snapshots": [snapshot],
            "rejections": {},
            "trades": [],
            "liquidated": False,
        }
    )

    assert isinstance(legacy.indicator_snapshots, GridLabIndicatorSnapshotSeries)
    assert legacy.indicator_snapshots[0].bar_index == 0


def test_artifact_summary_and_regime_partition_bind_contract_identity() -> None:
    contract = contract_regime_evidence([_snapshot(0)], [])
    result = {
        "schema_version": "gridlab-run-evidence/v4",
        "engine": {
            "indicator_snapshots": contract.indicator_series,
        },
        "epochs": [],
        "transition_evidence": [],
        "posture_evidence": contract.posture_evidence,
        "regime_evidence": contract.to_payload(),
    }

    summary = compact_result_summary(result)
    partition = partition_payloads(result)["regimes_and_adaptation"]

    assert summary["regime_evidence"]["evidence_id"] == contract.evidence_id
    assert partition["regime_evidence"]["detail_evidence_id"] == contract.detail_evidence_id

    job = SimpleNamespace(
        project_id="project-1",
        id="job-1",
        identity=SimpleNamespace(
            family="family-1",
            dataset="dataset-1",
            range="range-1",
            benchmark="benchmark-1",
            engine_identity="engine-1",
            build_identity="build-1",
            build_provenance=None,
        ),
    )
    trial = SimpleNamespace(
        result_id=None,
        ordinal=0,
        configuration_identity="configuration-1",
        engine_configuration_identity=None,
        stage=None,
        evidence_level=None,
        evidence_stage_identity=None,
        finalist_source_ordinal=None,
    )
    record = build_artifact_record(job, trial, result)
    assert record["summary"]["regime_evidence"]["evidence_id"] == contract.evidence_id
