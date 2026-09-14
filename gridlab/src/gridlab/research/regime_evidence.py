"""Bounded domain representation of regime-aware replay evidence.

The strategy keeps its complete in-memory decision trace because that trace is
the execution authority.  This module is the evidence-construction seam: it
turns that trace into ordered plan/transition events, blocked-posture
intervals, and chunked indicator columns before a backend presentation model
is expanded.  No calendar duration or replay-size special case is involved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from gridlab.canonical._identity import content_identity
from gridlab.research.transition_posture import compact_transition_posture_evidence


REGIME_EVIDENCE_SCHEMA_VERSION = "gridlab-regime-evidence/v1"
INDICATOR_SERIES_SCHEMA_VERSION = "gridlab-indicator-snapshot-chunks/v1"
DEFAULT_INDICATOR_CHUNK_SIZE = 512
INDICATOR_SNAPSHOT_FIELDS = (
    "schema_version",
    "classifier_version",
    "bar_index",
    "timestamp",
    "close",
    "fast_ema",
    "slow_ema",
    "ema_relationship",
    "ema_slope",
    "rsi",
    "adx",
    "atr",
    "atr_pct",
    "volatility_percentile",
    "warmup",
    "missing_values",
    "state",
    "reason",
)
_MISSING = object()


def _value(source: Any, field: str) -> Any:
    if isinstance(source, Mapping):
        return source[field] if field in source else _MISSING
    return getattr(source, field, _MISSING)


def _context_value(source: Any, field: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(field)
    return getattr(source, field, None)


def _snapshot_value(
    snapshot: Any, field: str, context: Sequence[Any] | None, position: int
) -> Any:
    value = _value(snapshot, field)
    if value is not _MISSING:
        return value
    return _context_value(context[position], field) if context is not None else None


def build_indicator_series_payload(
    snapshots: Sequence[Any],
    *,
    context: Sequence[Any] | None = None,
    chunk_size: int = DEFAULT_INDICATOR_CHUNK_SIZE,
) -> dict[str, Any]:
    """Encode snapshots as fixed-size column chunks without row objects.

    All source fields are retained exactly.  A reader can reconstruct one
    ``GridLabIndicatorSnapshotEvidence`` at a time, so a chart or an audit
    query does not require expansion of the complete replay first.
    """

    if chunk_size < 1:
        raise ValueError("indicator chunk size must be positive")
    if context is not None and len(context) != len(snapshots):
        raise ValueError("indicator context must cover every indicator snapshot")

    chunks: list[dict[str, Any]] = []
    for start in range(0, len(snapshots), chunk_size):
        group = snapshots[start : start + chunk_size]
        columns = {
            field: [
                _snapshot_value(snapshot, field, context, start + offset)
                for offset, snapshot in enumerate(group)
            ]
            for field in INDICATOR_SNAPSHOT_FIELDS
        }
        constant_columns = {
            field: values[0]
            for field, values in columns.items()
            if all(value == values[0] for value in values[1:])
        }
        variable_columns = {
            field: values
            for field, values in columns.items()
            if field not in constant_columns
        }
        chunks.append(
            {
                "first_bar_index": int(columns["bar_index"][0]),
                "last_bar_index": int(columns["bar_index"][-1]),
                "columns": variable_columns,
                "constant_columns": constant_columns,
            }
        )

    without_identity = {
        "schema_version": INDICATOR_SERIES_SCHEMA_VERSION,
        "source_count": len(snapshots),
        "chunk_size": chunk_size,
        "chunks": chunks,
    }
    return {
        **without_identity,
        "evidence_id": content_identity(
            INDICATOR_SERIES_SCHEMA_VERSION, without_identity
        ),
    }


def _event(
    *,
    kind: str,
    source_index: int,
    reference_index: int,
    record: Mapping[str, Any],
    last_source_index: int | None = None,
    last_bar_index: int | None = None,
    last_timestamp: Any = None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "source_record_index": source_index,
        "last_source_record_index": last_source_index,
        "first_bar_index": record.get("bar_index"),
        "last_bar_index": (
            last_bar_index
            if last_bar_index is not None
            else record.get("bar_index")
        ),
        "timestamp": record.get("timestamp"),
        "last_timestamp": (
            last_timestamp if last_timestamp is not None else record.get("timestamp")
        ),
        "reference_index": reference_index,
        "status": record.get("status"),
        "reason": reason
        or record.get("reason")
        or record.get("failure_reason")
        or record.get("validation_reason"),
    }


@dataclass(frozen=True, slots=True)
class RegimeEvidenceContract:
    """The bounded, identity-bearing evidence read model for one replay."""

    schema_version: str
    evidence_id: str
    detail_evidence_id: str
    source_bar_count: int
    source_indicator_count: int
    source_record_count: int
    retained_event_count: int
    indicator_series: dict[str, Any]
    epoch_records: tuple[dict[str, Any], ...]
    transition_records: tuple[dict[str, Any], ...]
    posture_evidence: dict[str, Any] | None
    ordered_events: tuple[dict[str, Any], ...]

    def to_payload(self) -> dict[str, Any]:
        """Return the backend-facing compact contract without duplicate data."""

        return {
            "schema_version": self.schema_version,
            "evidence_id": self.evidence_id,
            "source_bar_count": self.source_bar_count,
            "source_indicator_count": self.source_indicator_count,
            "source_record_count": self.source_record_count,
            "retained_event_count": self.retained_event_count,
            "indicator_evidence_id": self.indicator_series["evidence_id"],
            "detail_evidence_id": self.detail_evidence_id,
            "ordered_events": list(self.ordered_events),
        }


def contract_regime_evidence(
    snapshots: Sequence[Any],
    records: Sequence[Mapping[str, Any]],
    *,
    source_bar_count: int | None = None,
    complete: bool = True,
    indicator_context: Sequence[Any] | None = None,
    indicator_chunk_size: int = DEFAULT_INDICATOR_CHUNK_SIZE,
) -> RegimeEvidenceContract:
    """Build exact event/interval evidence before Pydantic expansion.

    ``records`` is the strategy's ordered domain trace.  Actual grid-plan
    epochs and non-blocked transition outcomes remain full records.  Repeated
    ``BLOCK_EXPOSURE`` records are represented by Ticket 70's exact intervals
    and material changes, with source indexes retained for attribution.
    """

    indicator_series = build_indicator_series_payload(
        snapshots, context=indicator_context, chunk_size=indicator_chunk_size
    )
    bars = len(snapshots) if source_bar_count is None else source_bar_count

    epoch_records: tuple[dict[str, Any], ...]
    transition_records: tuple[dict[str, Any], ...]
    posture_payload: dict[str, Any] | None
    if complete:
        epoch_records = tuple(
            dict(record)
            for record in records
            if record.get("grid_plan_epoch_id") is not None
        )
        transition_records = tuple(
            dict(record)
            for record in records
            if record.get("status") is not None
            and record.get("status") != "blocked"
            and record.get("grid_plan_epoch_id") is None
        )
        posture_payload = compact_transition_posture_evidence(records).to_payload()
    else:
        # A cancelled or otherwise incomplete replay must not present a
        # partial transition stream as authoritative evidence.  The indicator
        # source remains available as diagnostic evidence with computed=false.
        epoch_records = ()
        transition_records = ()
        posture_payload = None

    # Resolve indexes by source occurrence to keep duplicate-looking events
    # attributable and deterministic.
    epoch_source_indexes: dict[int, int] = {}
    transition_source_indexes: dict[int, int] = {}
    next_epoch = 0
    next_transition = 0
    for source_index, record in enumerate(records):
        if record.get("grid_plan_epoch_id") is not None:
            epoch_source_indexes[source_index] = next_epoch
            next_epoch += 1
        elif (
            record.get("status") is not None and record.get("status") != "blocked"
        ):
            transition_source_indexes[source_index] = next_transition
            next_transition += 1

    events: list[dict[str, Any]] = []
    if complete:
        posture_intervals = (posture_payload or {}).get("blocked_postures", [])
        interval_by_source = {
            interval.get("first_record_index"): (index, interval)
            for index, interval in enumerate(posture_intervals)
        }
        for source_index, record in enumerate(records):
            if source_index in epoch_source_indexes:
                events.append(
                    _event(
                        kind="grid_plan_epoch",
                        source_index=source_index,
                        reference_index=epoch_source_indexes[source_index],
                        record=record,
                    )
                )
            elif source_index in transition_source_indexes:
                events.append(
                    _event(
                        kind="transition",
                        source_index=source_index,
                        reference_index=transition_source_indexes[source_index],
                        record=record,
                    )
                )
            elif record.get("status") == "blocked":
                interval_entry = interval_by_source.get(source_index)
                if interval_entry is None:
                    continue
                interval_index, interval = interval_entry
                events.append(
                    _event(
                        kind="blocked_posture",
                        source_index=source_index,
                        last_source_index=interval.get("last_record_index"),
                        reference_index=interval_index,
                        record=record,
                        last_bar_index=interval.get("last_bar_index"),
                        last_timestamp=interval.get("last_timestamp"),
                        reason=interval.get("effective_reason"),
                    )
                )

    ordered_events = tuple(events)
    retained_event_count = len(epoch_records) + len(transition_records) + len(
        (posture_payload or {}).get("blocked_postures", [])
    )
    identity_payload = {
        "schema_version": REGIME_EVIDENCE_SCHEMA_VERSION,
        "source_bar_count": bars,
        "source_indicator_count": len(snapshots),
        "source_record_count": len(records),
        "retained_event_count": retained_event_count,
        "indicator_evidence_id": indicator_series["evidence_id"],
        "detail_evidence_id": content_identity(
            "gridlab-regime-detail/v1",
            {
                "epoch_records": list(epoch_records),
                "transition_records": list(transition_records),
                "posture_evidence": posture_payload,
            },
        ),
        "ordered_events": list(ordered_events),
    }
    detail_evidence_id = identity_payload["detail_evidence_id"]
    return RegimeEvidenceContract(
        schema_version=REGIME_EVIDENCE_SCHEMA_VERSION,
        evidence_id=content_identity(REGIME_EVIDENCE_SCHEMA_VERSION, identity_payload),
        detail_evidence_id=detail_evidence_id,
        source_bar_count=bars,
        source_indicator_count=len(snapshots),
        source_record_count=len(records),
        retained_event_count=retained_event_count,
        indicator_series=indicator_series,
        epoch_records=epoch_records,
        transition_records=transition_records,
        posture_evidence=posture_payload,
        ordered_events=ordered_events,
    )


__all__ = [
    "DEFAULT_INDICATOR_CHUNK_SIZE",
    "INDICATOR_SERIES_SCHEMA_VERSION",
    "INDICATOR_SNAPSHOT_FIELDS",
    "REGIME_EVIDENCE_SCHEMA_VERSION",
    "RegimeEvidenceContract",
    "build_indicator_series_payload",
    "contract_regime_evidence",
]
