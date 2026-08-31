from __future__ import annotations

import json
from datetime import datetime, timezone

from gridlab.research.transition_posture import (
    COMPACTION_SCHEMA_VERSION,
    compact_transition_posture_evidence,
    posture_at_bar,
    reference_posture_at_bar,
)


def _blocked(bar_index: int, *, gate_reason: str = "permission denied", action: str = "exposure_increasing_buy") -> dict:
    return {
        "epoch_index": bar_index,
        "bar_index": bar_index,
        "timestamp": datetime(2024, 1, 1, tzinfo=timezone.utc),
        "reason": "regime_transition",
        "status": "blocked",
        "decision_outcome": "BLOCK_EXPOSURE",
        "confirmed_state": "TREND_DOWN",
        "candidate_state": "TREND_DOWN",
        "candidate_persistence_count": 1,
        "previous_confirmed_state": "RANGE_NORMAL",
        "raw_state": "TREND_DOWN",
        "raw_state_streak": bar_index + 1,
        "persistence_bars_required": 3,
        "requested_action": action,
        "current_lower": 90.0,
        "current_upper": 110.0,
        "current_center": 100.0,
        "proposed_lower": 88.0,
        "proposed_upper": 112.0,
        "proposed_center": 100.0,
        "candidate_signature": ["TREND_DOWN", 88.0, 112.0, [88.0, 100.0, 112.0]],
        "gates": [
            {
                "name": "permission",
                "passed": False,
                "observed": {"bar": bar_index},
                "threshold": {"allowed": ["hold", "reduce_only_sell"]},
                "reason": gate_reason,
            }
        ],
    }


def _transition(bar_index: int, status: str = "failed") -> dict:
    return {
        "epoch_index": bar_index,
        "bar_index": bar_index,
        "timestamp": datetime(2024, 1, 1, tzinfo=timezone.utc),
        "reason": "regime_transition",
        "status": status,
        "decision_outcome": "REQUEST_TRANSITION",
        "confirmed_state": "RANGE_NORMAL",
        "candidate_state": "RANGE_NORMAL",
        "requested_action": "exposure_increasing_buy",
        "failure_reason": "candidate plan rejected",
    }


def test_unchanged_blocked_posture_is_one_bounded_interval() -> None:
    records = [_blocked(index) for index in range(4)]

    compacted = compact_transition_posture_evidence(records)

    assert compacted.schema_version == COMPACTION_SCHEMA_VERSION
    assert len(compacted.blocked_postures) == 1
    interval = compacted.blocked_postures[0]
    assert interval["first_bar_index"] == 0
    assert interval["last_bar_index"] == 3
    assert interval["duration_bars"] == 4
    assert interval["occurrence_count"] == 4
    assert interval["material_reason_changes"] == []
    assert interval["exit"]["kind"] == "replay_end"


def test_material_change_is_visible_without_splitting_the_active_posture() -> None:
    records = [_blocked(index) for index in range(5)]
    records[2] = _blocked(2, gate_reason="cooldown still active")
    records[3] = _blocked(3, gate_reason="cooldown still active")
    records[4] = _blocked(4, gate_reason="cooldown still active")
    records.append(_transition(5))

    compacted = compact_transition_posture_evidence(records)
    interval = compacted.blocked_postures[0]

    assert len(compacted.blocked_postures) == 1
    assert interval["occurrence_count"] == 5
    assert [change["bar_index"] for change in interval["material_reason_changes"]] == [2]
    assert interval["exit"]["kind"] == "transition_record"
    assert interval["exit"]["source_record_index"] == 5
    for bar_index in range(5):
        compacted_posture = posture_at_bar(compacted, bar_index)
        reference_posture = reference_posture_at_bar(records, bar_index)
        assert compacted_posture["active"] == reference_posture["active"]
        assert compacted_posture["posture"] == reference_posture["posture"]
        assert compacted_posture["signature"] == reference_posture["signature"]


def test_nested_reason_change_and_terminal_posture_preserve_full_evidence() -> None:
    records = [_blocked(10), _blocked(11, action="reduce_only_sell"), _blocked(12, action="reduce_only_sell")]

    compacted = compact_transition_posture_evidence(records)
    interval = compacted.blocked_postures[0]

    assert interval["first_bar_index"] == 10
    assert interval["last_bar_index"] == 12
    assert interval["duration_bars"] == 3
    assert interval["occurrence_count"] == 3
    assert len(interval["material_reason_changes"]) == 1
    assert interval["material_reason_changes"][0]["record"]["requested_action"] == "reduce_only_sell"
    assert interval["exit"]["kind"] == "replay_end"
    assert interval["exit"]["reason"] == "replay ended while blocked posture remained active"


def test_compaction_identity_is_stable_and_payload_is_at_least_80_percent_smaller() -> None:
    records = [
        {
            "grid_plan_epoch_id": "epoch-0",
            "epoch_index": 0,
            "bar_index": 0,
            "reason": "initial",
        },
        *[_blocked(index) for index in range(1, 45_094)],
    ]
    compacted = compact_transition_posture_evidence(records)
    repeated = compact_transition_posture_evidence(records)
    changed = compact_transition_posture_evidence(
        [*records[:100], _blocked(100, gate_reason="new reason"), *records[101:]]
    )
    raw_payload = {
        "epochs": records,
        "transition_evidence": [record for record in records if record.get("status")],
    }
    compacted_payload = {
        "epochs": [record for record in records if record.get("grid_plan_epoch_id")],
        "transition_evidence": [],
        "posture_evidence": compacted.to_payload(),
    }
    raw_bytes = len(json.dumps(raw_payload, default=str, sort_keys=True, separators=(",", ":")))
    compacted_bytes = len(json.dumps(compacted_payload, default=str, sort_keys=True, separators=(",", ":")))

    assert compacted.evidence_id == repeated.evidence_id
    assert compacted.evidence_id != changed.evidence_id
    assert compacted.source_record_count == 45_094
    assert compacted.compacted_record_count == 2
    assert compacted_bytes <= raw_bytes * 0.2
