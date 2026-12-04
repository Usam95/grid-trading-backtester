"""Compact, loss-aware representation of repeated regime transition posture.

The strategy still records every decision internally so execution and replay
semantics remain unchanged.  This module is the read-model seam used when a
completed run is serialized: repeated exposure blocks become bounded
intervals, while every material reason change and every real transition event
remains inspectable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from gridlab.canonical._identity import content_identity


COMPACTION_SCHEMA_VERSION = "gridlab-transition-posture-evidence/v1"


def _material_signature(record: Mapping[str, Any]) -> tuple[Any, ...]:
    gates = tuple(
        (
            gate.get("name"),
            gate.get("passed"),
            gate.get("threshold"),
            gate.get("reason"),
        )
        for gate in record.get("gates", [])
    )
    candidate_signature = record.get("candidate_signature")
    candidate_levels = None
    if isinstance(candidate_signature, (list, tuple)) and len(candidate_signature) >= 4:
        levels = candidate_signature[3]
        if isinstance(levels, (list, tuple)):
            candidate_levels = len(levels)
    geometry_gates = tuple(
        (name, passed)
        for name, passed, _threshold, _reason in gates
        if name
        in {
            "minimum_center_shift_atr",
            "minimum_range_width_change_fraction",
            "material_change",
        }
    )
    return (
        record.get("decision_outcome"),
        record.get("requested_action"),
        record.get("candidate_state", record.get("raw_state")),
        record.get("candidate_persistence_count"),
        record.get("confirmed_state"),
        record.get("previous_confirmed_state"),
        geometry_gates,
        candidate_levels,
        record.get("reason"),
        record.get("failure_reason"),
        record.get("validation_reason"),
        gates,
    )


def posture_signature(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the semantic posture fields used for equivalence checks."""

    return {
        "decision_outcome": record.get("decision_outcome"),
        "requested_action": record.get("requested_action"),
        "candidate_state": record.get("candidate_state", record.get("raw_state")),
        "candidate_persistence_count": record.get("candidate_persistence_count"),
        "confirmed_state": record.get("confirmed_state"),
        "previous_confirmed_state": record.get("previous_confirmed_state"),
        "geometry_material_signature": [
            [name, passed]
            for name, passed, _threshold, _reason in (
                (
                    gate.get("name"),
                    gate.get("passed"),
                    gate.get("threshold"),
                    gate.get("reason"),
                )
                for gate in record.get("gates", [])
            )
            if name
            in {
                "minimum_center_shift_atr",
                "minimum_range_width_change_fraction",
                "material_change",
            }
        ],
        "candidate_levels": (
            len(record["candidate_signature"][3])
            if isinstance(record.get("candidate_signature"), (list, tuple))
            and len(record["candidate_signature"]) >= 4
            and isinstance(record["candidate_signature"][3], (list, tuple))
            else None
        ),
        "reason": record.get("reason"),
        "failure_reason": record.get("failure_reason"),
        "validation_reason": record.get("validation_reason"),
        "gates": [
            {
                "name": gate.get("name"),
                "passed": gate.get("passed"),
                "threshold": gate.get("threshold"),
                "reason": gate.get("reason"),
            }
            for gate in record.get("gates", [])
        ],
    }


def _is_blocked(record: Mapping[str, Any]) -> bool:
    return record.get("status") == "blocked"


def _is_contiguous(previous: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    previous_bar = previous.get("bar_index")
    current_bar = current.get("bar_index")
    if previous_bar is None or current_bar is None:
        return True
    return current_bar == previous_bar + 1


def _exit_record(source_index: int, record: Mapping[str, Any]) -> dict[str, Any]:
    kind = "grid_plan_epoch" if record.get("grid_plan_epoch_id") else "transition_record"
    return {
        "kind": kind,
        "source_record_index": source_index,
        "bar_index": record.get("bar_index"),
        "timestamp": record.get("timestamp"),
        "status": record.get("status"),
        "reason": record.get("reason")
        or record.get("failure_reason")
        or record.get("validation_reason"),
    }


def _build_interval(
    entries: list[tuple[int, Mapping[str, Any]]],
    *,
    exit_index: int | None,
    exit_record: Mapping[str, Any] | None,
) -> dict[str, Any]:
    first_index, first = entries[0]
    last_index, last = entries[-1]
    first_bar = first.get("bar_index")
    last_bar = last.get("bar_index")
    if first_bar is None or last_bar is None:
        duration_bars = len(entries)
    else:
        duration_bars = last_bar - first_bar + 1

    material_changes: list[dict[str, Any]] = []
    previous_signature = _material_signature(first)
    for source_index, record in entries[1:]:
        signature = _material_signature(record)
        if signature == previous_signature:
            continue
        material_changes.append(
            {
                "source_record_index": source_index,
                "bar_index": record.get("bar_index"),
                "timestamp": record.get("timestamp"),
                "record": dict(record),
            }
        )
        previous_signature = signature

    if exit_record is None:
        exit = {
            "kind": "replay_end",
            "source_record_index": None,
            "bar_index": last_bar,
            "timestamp": last.get("timestamp"),
            "status": "blocked",
            "reason": "replay ended while blocked posture remained active",
        }
    else:
        exit = _exit_record(exit_index if exit_index is not None else -1, exit_record)

    effective_record = dict(first)
    if material_changes:
        effective_record = material_changes[-1]["record"]
    return {
        "posture": "BLOCK_EXPOSURE",
        "first_record_index": first_index,
        "last_record_index": last_index,
        "first_bar_index": first_bar,
        "last_bar_index": last_bar,
        "first_timestamp": first.get("timestamp"),
        "last_timestamp": last.get("timestamp"),
        "duration_bars": duration_bars,
        "occurrence_count": len(entries),
        "effective_reason": effective_record.get("reason") or "regime_transition",
        "entry_record": dict(first),
        "material_reason_changes": material_changes,
        "exit": exit,
    }


@dataclass(frozen=True, slots=True)
class CompactedTransitionPostureEvidence:
    """Stable compact evidence for one raw strategy epoch/transition stream."""

    schema_version: str
    evidence_id: str
    source_record_count: int
    compacted_record_count: int
    blocked_postures: tuple[dict[str, Any], ...]

    def _payload_without_identity(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "source_record_count": self.source_record_count,
            "compacted_record_count": self.compacted_record_count,
            "blocked_postures": list(self.blocked_postures),
        }

    def to_payload(self) -> dict[str, Any]:
        return {
            **self._payload_without_identity(),
            "evidence_id": self.evidence_id,
        }


def compact_transition_posture_evidence(
    records: Sequence[Mapping[str, Any]],
) -> CompactedTransitionPostureEvidence:
    """Compact blocked records while retaining all material posture changes."""

    normalized = [dict(record) for record in records]
    intervals: list[dict[str, Any]] = []
    current: list[tuple[int, Mapping[str, Any]]] = []

    def close(
        *, exit_index: int | None = None, exit_record: Mapping[str, Any] | None = None
    ) -> None:
        nonlocal current
        if current:
            intervals.append(
                _build_interval(
                    current,
                    exit_index=exit_index,
                    exit_record=exit_record,
                )
            )
            current = []

    for source_index, record in enumerate(normalized):
        if _is_blocked(record):
            if current and not _is_contiguous(current[-1][1], record):
                close()
            current.append((source_index, record))
        elif current:
            close(exit_index=source_index, exit_record=record)
    close()

    retained_event_count = sum(1 for record in normalized if not _is_blocked(record))
    compacted_record_count = retained_event_count + sum(
        1 + len(interval["material_reason_changes"]) for interval in intervals
    )
    payload = {
        "schema_version": COMPACTION_SCHEMA_VERSION,
        "source_record_count": len(normalized),
        "compacted_record_count": compacted_record_count,
        "blocked_postures": intervals,
    }
    return CompactedTransitionPostureEvidence(
        schema_version=COMPACTION_SCHEMA_VERSION,
        evidence_id=content_identity(COMPACTION_SCHEMA_VERSION, payload),
        source_record_count=len(normalized),
        compacted_record_count=compacted_record_count,
        blocked_postures=tuple(intervals),
    )


def _intervals(
    value: CompactedTransitionPostureEvidence | Mapping[str, Any],
) -> Sequence[Mapping[str, Any]]:
    if isinstance(value, CompactedTransitionPostureEvidence):
        return value.blocked_postures
    return value.get("blocked_postures", [])


def posture_at_bar(
    evidence: CompactedTransitionPostureEvidence | Mapping[str, Any],
    bar_index: int,
) -> dict[str, Any]:
    """Read the compacted posture effective at one replay bar."""

    for interval in _intervals(evidence):
        first_bar = interval.get("first_bar_index")
        last_bar = interval.get("last_bar_index")
        if first_bar is None or last_bar is None or not first_bar <= bar_index <= last_bar:
            continue
        record = interval["entry_record"]
        source_record_index = interval.get("first_record_index")
        for change in interval.get("material_reason_changes", []):
            change_bar = change.get("bar_index")
            if change_bar is not None and change_bar <= bar_index:
                record = change["record"]
                source_record_index = change.get("source_record_index")
            else:
                break
        return {
            "active": True,
            "posture": interval.get("posture"),
            "source_record_index": source_record_index,
            "signature": posture_signature(record),
        }
    return {"active": False, "posture": None, "source_record_index": None, "signature": None}


def reference_posture_at_bar(
    records: Sequence[Mapping[str, Any]], bar_index: int
) -> dict[str, Any]:
    """Characterize the uncompacted blocked posture at one replay bar."""

    for source_record_index, record in reversed(list(enumerate(records))):
        if _is_blocked(record) and record.get("bar_index") == bar_index:
            return {
                "active": True,
                "posture": "BLOCK_EXPOSURE",
                "source_record_index": source_record_index,
                "signature": posture_signature(record),
            }
    return {"active": False, "posture": None, "source_record_index": None, "signature": None}


__all__ = [
    "COMPACTION_SCHEMA_VERSION",
    "CompactedTransitionPostureEvidence",
    "compact_transition_posture_evidence",
    "posture_at_bar",
    "posture_signature",
    "reference_posture_at_bar",
]
