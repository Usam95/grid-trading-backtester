from __future__ import annotations

import gzip
import json
import tracemalloc
from datetime import datetime, timedelta, timezone

from gridlab.research.regime_evidence import (
    INDICATOR_SNAPSHOT_FIELDS,
    REGIME_EVIDENCE_SCHEMA_VERSION,
    contract_regime_evidence,
)
from gridlab.research.transition_posture import posture_at_bar, posture_signature


UTC = timezone.utc


def _snapshot(
    bar_index: int,
    *,
    state: str = "RANGE_NORMAL",
    reason: str = "range evidence",
    warmup: bool = False,
    missing_values: bool = False,
) -> dict[str, object]:
    return {
        "schema_version": "regime-indicators/v2",
        "classifier_version": "regime-classifier/v2",
        "bar_index": bar_index,
        "timestamp": datetime(2024, 1, 1, tzinfo=UTC) + timedelta(minutes=bar_index),
        "close": 100.0 + bar_index / 10.0,
        "fast_ema": 100.0 + bar_index / 11.0 if not warmup else None,
        "slow_ema": 100.0 + bar_index / 12.0 if not warmup else None,
        "ema_relationship": "flat" if not warmup else None,
        "ema_slope": 0.01 if not warmup else None,
        "rsi": 50.0 if not warmup else None,
        "adx": 10.0 if not warmup else None,
        "atr": 1.0 if not warmup else None,
        "atr_pct": 0.01 if not warmup else None,
        "volatility_percentile": 0.5 if not warmup else None,
        "warmup": warmup,
        "missing_values": missing_values,
        "state": state,
        "reason": reason,
    }


def _epoch(bar_index: int, *, epoch_id: str | None = None, status: str | None = None) -> dict[str, object]:
    return {
        "grid_plan_epoch_id": epoch_id,
        "epoch_index": bar_index,
        "bar_index": bar_index,
        "timestamp": datetime(2024, 1, 1, tzinfo=UTC) + timedelta(minutes=bar_index),
        "reason": "initial" if epoch_id else "regime_transition",
        "status": status,
        "decision_outcome": "REQUEST_TRANSITION" if status else None,
        "confirmed_state": "RANGE_NORMAL",
        "candidate_state": "RANGE_NORMAL",
        "raw_state": "RANGE_NORMAL",
        "requested_action": "exposure_increasing_buy" if status else None,
        "gates": [],
    }


def _blocked(bar_index: int, *, action: str = "exposure_increasing_buy") -> dict[str, object]:
    record = _epoch(bar_index, status="blocked")
    record.update(
        {
            "previous_epoch_index": 0,
            "decision_outcome": "BLOCK_EXPOSURE",
            "requested_action": action,
            "reason": "regime_transition",
            "gates": [
                {
                    "name": "state_permissions",
                    "passed": False,
                    "observed": {"bar": bar_index},
                    "threshold": ["hold"],
                    "reason": "permission denied",
                }
            ],
        }
    )
    return record


def test_contract_retains_only_domain_events_and_posture_intervals() -> None:
    snapshots = [_snapshot(index) for index in range(8)]
    records = [
        _epoch(0, epoch_id="epoch-0"),
        _blocked(1),
        _blocked(2),
        _blocked(3, action="reduce_only_sell"),
        _epoch(4, status="failed"),
        _epoch(5, epoch_id="epoch-1", status="activated"),
    ]

    contract = contract_regime_evidence(snapshots, records)

    assert contract.schema_version == REGIME_EVIDENCE_SCHEMA_VERSION
    assert [record["epoch_index"] for record in contract.epoch_records] == [0, 5]
    assert [record["status"] for record in contract.transition_records] == [
        "failed"
    ]
    assert [event["kind"] for event in contract.ordered_events] == [
        "grid_plan_epoch",
        "blocked_posture",
        "transition",
        "grid_plan_epoch",
    ]
    assert [event["source_record_index"] for event in contract.ordered_events] == [
        0,
        1,
        4,
        5,
    ]
    assert contract.ordered_events[1]["last_source_record_index"] == 3
    assert contract.posture_evidence["blocked_postures"][0]["occurrence_count"] == 3
    assert [
        posture_at_bar(contract.posture_evidence, index)["signature"]
        for index in (1, 2, 3)
    ] == [
        posture_signature(records[index])
        for index in (1, 2, 3)
    ]


def test_indicator_chunks_reconstruct_warmup_missing_and_every_source_field() -> None:
    snapshots = [
        _snapshot(0, warmup=True),
        _snapshot(1, missing_values=True, state="UNCERTAIN", reason="missing values"),
        _snapshot(2, state="TREND_UP", reason="trend confirmed"),
    ]

    contract = contract_regime_evidence(snapshots, [])
    payload = contract.indicator_series

    assert payload["source_count"] == len(snapshots)
    assert len(payload["chunks"]) == 1
    columns = payload["chunks"][0]["columns"]
    constants = payload["chunks"][0]["constant_columns"]
    assert set(columns) | set(constants) == set(INDICATOR_SNAPSHOT_FIELDS)
    assert not set(columns) & set(constants)
    for index, source in enumerate(snapshots):
        reconstructed = {
            field: (
                columns[field][index]
                if field in columns
                else constants[field]
            )
            for field in INDICATOR_SNAPSHOT_FIELDS
        }
        assert reconstructed == source


def test_no_transition_and_incomplete_contracts_are_explicit() -> None:
    snapshots = [_snapshot(0, warmup=True), _snapshot(1, missing_values=True)]

    complete = contract_regime_evidence(snapshots, [])
    incomplete = contract_regime_evidence(snapshots, [_epoch(0)], complete=False)

    assert complete.ordered_events == ()
    assert complete.posture_evidence["blocked_postures"] == []
    assert incomplete.epoch_records == ()
    assert incomplete.transition_records == ()
    assert incomplete.posture_evidence is None
    assert incomplete.indicator_series["source_count"] == 2
    assert complete.evidence_id != incomplete.evidence_id


def test_contract_identity_changes_when_a_material_event_or_snapshot_changes() -> None:
    snapshots = [_snapshot(index) for index in range(4)]
    records = [_epoch(0, epoch_id="epoch-0"), _blocked(1), _blocked(2)]

    original = contract_regime_evidence(snapshots, records)
    changed_snapshot = [*snapshots]
    changed_snapshot[2] = _snapshot(2, state="TREND_DOWN", reason="downtrend")
    changed_record = [*records]
    changed_record[1] = _blocked(1, action="reduce_only_sell")

    assert original.evidence_id != contract_regime_evidence(
        changed_snapshot, records
    ).evidence_id
    assert original.evidence_id != contract_regime_evidence(
        snapshots, changed_record
    ).evidence_id


def test_oscillating_blocked_postures_retain_each_material_interval() -> None:
    snapshots = [_snapshot(index) for index in range(6)]
    records = [
        _epoch(0, epoch_id="epoch-0"),
        _blocked(1, action="exposure_increasing_buy"),
        _blocked(2, action="reduce_only_sell"),
        _blocked(3, action="exposure_increasing_buy"),
        _epoch(4, status="failed"),
    ]

    contract = contract_regime_evidence(snapshots, records)

    intervals = contract.posture_evidence["blocked_postures"]
    assert [interval["occurrence_count"] for interval in intervals] == [3]
    assert [
        change["source_record_index"]
        for change in intervals[0]["material_reason_changes"]
    ] == [2, 3]
    assert [event["kind"] for event in contract.ordered_events] == [
        "grid_plan_epoch",
        "blocked_posture",
        "transition",
    ]


def test_cancelled_contract_keeps_source_counts_without_partial_authority() -> None:
    snapshots = [_snapshot(index) for index in range(4)]
    records = [_epoch(0, epoch_id="epoch-0"), _blocked(1), _blocked(2)]

    contract = contract_regime_evidence(snapshots, records, complete=False)

    assert contract.source_indicator_count == 4
    assert contract.source_record_count == 3
    assert contract.retained_event_count == 0
    assert contract.ordered_events == ()
    assert contract.posture_evidence is None


def test_representative_93000_bar_contract_reduces_raw_regime_bytes() -> None:
    bar_count = 93_000
    snapshots = [_snapshot(index) for index in range(bar_count)]
    records = [_epoch(0, epoch_id="epoch-0")]
    records.extend(_blocked(index) for index in range(1, 45_094))

    raw_payload = {
        "indicator_snapshots": snapshots,
        "epochs": [
            record for record in records if record.get("grid_plan_epoch_id") is not None
        ],
        "transition_evidence": [
            record
            for record in records
            if record.get("status") is not None
            and record.get("grid_plan_epoch_id") is None
        ],
    }

    tracemalloc.start()
    contract = contract_regime_evidence(snapshots, records)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    compact_payload = {
        "indicator_snapshots": contract.indicator_series,
        "epochs": list(contract.epoch_records),
        "transition_evidence": list(contract.transition_records),
        "posture_evidence": contract.posture_evidence,
        "regime_evidence": {
            "schema_version": contract.schema_version,
            "evidence_id": contract.evidence_id,
            "source_record_count": contract.source_record_count,
            "ordered_events": list(contract.ordered_events),
        },
    }
    raw_bytes = len(json.dumps(raw_payload, default=str, separators=(",", ":")).encode())
    compact_bytes = len(
        json.dumps(compact_payload, default=str, separators=(",", ":")).encode()
    )
    raw_compressed = len(gzip.compress(json.dumps(raw_payload, default=str).encode()))
    compact_compressed = len(
        gzip.compress(json.dumps(compact_payload, default=str).encode())
    )

    assert compact_bytes <= raw_bytes * 0.25
    # The acceptance bound is on the raw regimes-and-adaptation payload.  The
    # compact representation also improves gzip size, but compression ratios
    # depend on the source-value distribution and are reported as evidence.
    assert compact_compressed < raw_compressed
    assert peak < 2 * 1024**3
    print(
        "Ticket 87 93,000-bar regime evidence: "
        f"raw={raw_bytes} compact={compact_bytes} "
        f"raw_gzip={raw_compressed} compact_gzip={compact_compressed} peak={peak}"
    )
