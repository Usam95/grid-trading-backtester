"""Metadata-only historical exposure assessment for locked promotion holdouts.

No method in this module accepts candles, returns, metrics, or holdout values.
Unknown source lineage or incomplete historical inventory never means unseen.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, cast


ExposureOutcome = Literal["EXPOSED", "UNKNOWN", "UNSEEN"]


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("exposure boundaries must be timezone-aware")
    return value.astimezone(timezone.utc)


def _identity(schema: str, payload: object) -> str:
    encoded = json.dumps(
        {"schema": schema, "value": payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class ExposureRange:
    """One exact source interval, including derivation and consumer lineage."""

    source_system: str
    source_lineage: str
    source_dataset_identity: str
    derived_dataset_identity: str | None
    symbol: str
    interval: str
    derivation_policy: str
    start: datetime
    end_exclusive: datetime
    exposure_kind: str
    consumer_identity: str

    def __post_init__(self) -> None:
        if not all(
            (
                self.source_system,
                self.source_lineage,
                self.symbol,
                self.interval,
                self.derivation_policy,
                self.exposure_kind,
                self.consumer_identity,
            )
        ):
            raise ValueError("exposure lineage and consumer metadata are required")
        if not self.source_dataset_identity:
            raise ValueError("source dataset identity is required")
        start, end = _utc(self.start), _utc(self.end_exclusive)
        if end <= start:
            raise ValueError("exposure end must follow start")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end_exclusive", end)
        object.__setattr__(self, "symbol", self.symbol.upper())

    def metadata(self) -> dict[str, str | None]:
        return {
            "source_system": self.source_system,
            "source_lineage": self.source_lineage,
            "source_dataset_identity": self.source_dataset_identity,
            "derived_dataset_identity": self.derived_dataset_identity,
            "symbol": self.symbol,
            "interval": self.interval,
            "derivation_policy": self.derivation_policy,
            "start": self.start.isoformat(),
            "end_exclusive": self.end_exclusive.isoformat(),
            "exposure_kind": self.exposure_kind,
            "consumer_identity": self.consumer_identity,
        }


@dataclass(frozen=True, slots=True)
class ExposureCoverage:
    """Human-reviewed claim that one source lineage's metadata is complete."""

    source_system: str
    source_lineage: str
    symbol: str
    start: datetime
    end_exclusive: datetime
    reviewer_identity: str
    inventory_identity: str
    resolved_unknown_consumers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not all(
            (
                self.source_system,
                self.source_lineage,
                self.symbol,
                self.reviewer_identity,
                self.inventory_identity,
            )
        ):
            raise ValueError("complete inventory coverage requires reviewer and lineage")
        start, end = _utc(self.start), _utc(self.end_exclusive)
        if end <= start:
            raise ValueError("inventory coverage end must follow start")
        if any(not isinstance(item, str) or not item for item in self.resolved_unknown_consumers):
            raise ValueError("resolved unknown consumer identities must be nonempty strings")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end_exclusive", end)
        object.__setattr__(self, "symbol", self.symbol.upper())
        object.__setattr__(
            self, "resolved_unknown_consumers", tuple(sorted(set(self.resolved_unknown_consumers)))
        )

    def metadata(self) -> dict[str, object]:
        return {
            "source_system": self.source_system,
            "source_lineage": self.source_lineage,
            "symbol": self.symbol,
            "start": self.start.isoformat(),
            "end_exclusive": self.end_exclusive.isoformat(),
            "reviewer_identity": self.reviewer_identity,
            "inventory_identity": self.inventory_identity,
            "resolved_unknown_consumers": list(self.resolved_unknown_consumers),
        }


@dataclass(frozen=True, slots=True)
class ExposureUncertainty:
    """Historical consumer with incomplete range or source lineage metadata."""

    source_system: str
    symbol: str | None
    consumer_identity: str
    reason: str

    def __post_init__(self) -> None:
        if not self.source_system or not self.consumer_identity or not self.reason:
            raise ValueError("unknown exposure must identify its source and consumer")
        if self.symbol is not None:
            object.__setattr__(self, "symbol", self.symbol.upper())

    def metadata(self) -> dict[str, str | None]:
        return {
            "source_system": self.source_system,
            "symbol": self.symbol,
            "consumer_identity": self.consumer_identity,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class ExposureSnapshot:
    records: tuple[ExposureRange, ...]
    coverage: tuple[ExposureCoverage, ...]
    uncertainties: tuple[ExposureUncertainty, ...]
    snapshot_id: str

    @classmethod
    def create(
        cls,
        records: tuple[ExposureRange, ...],
        coverage: tuple[ExposureCoverage, ...],
        uncertainties: tuple[ExposureUncertainty, ...] = (),
    ) -> ExposureSnapshot:
        record_rows = sorted(
            (row.metadata() for row in records),
            key=lambda row: json.dumps(row, sort_keys=True),
        )
        coverage_rows = sorted(
            (row.metadata() for row in coverage),
            key=lambda row: json.dumps(row, sort_keys=True),
        )
        uncertainty_rows = sorted(
            (row.metadata() for row in uncertainties),
            key=lambda row: json.dumps(row, sort_keys=True),
        )
        return cls(
            records=records,
            coverage=coverage,
            uncertainties=uncertainties,
            snapshot_id=_identity(
                "historical-exposure-snapshot/v1",
                {
                    "records": record_rows,
                    "coverage": coverage_rows,
                    "uncertainties": uncertainty_rows,
                },
            ),
        )


def snapshot_payload(snapshot: ExposureSnapshot) -> dict[str, object]:
    return {
        "schema": "historical-exposure-snapshot/v1",
        "snapshot_id": snapshot.snapshot_id,
        "records": [row.metadata() for row in snapshot.records],
        "coverage": [row.metadata() for row in snapshot.coverage],
        "uncertainties": [row.metadata() for row in snapshot.uncertainties],
    }


def snapshot_from_payload(payload: dict[str, object]) -> ExposureSnapshot:
    if payload.get("schema") != "historical-exposure-snapshot/v1":
        raise ValueError("unsupported exposure snapshot schema")
    raw_records = cast(list[dict[str, object]], payload.get("records", []))
    raw_coverage = cast(list[dict[str, object]], payload.get("coverage", []))
    raw_uncertainties = cast(list[dict[str, object]], payload.get("uncertainties", []))
    records = tuple(
        ExposureRange(
            **cast(
                dict[str, Any],
                {
                    **row,
                    "start": datetime.fromisoformat(str(row["start"])),
                    "end_exclusive": datetime.fromisoformat(str(row["end_exclusive"])),
                },
            )
        )
        for row in raw_records
    )
    coverage = tuple(
        ExposureCoverage(
            **cast(
                dict[str, Any],
                {
                    **row,
                    "start": datetime.fromisoformat(str(row["start"])),
                    "end_exclusive": datetime.fromisoformat(str(row["end_exclusive"])),
                    "resolved_unknown_consumers": tuple(
                        cast(tuple[str, ...], row.get("resolved_unknown_consumers", ()))
                    ),
                },
            )
        )
        for row in raw_coverage
    )
    uncertainties = tuple(
        ExposureUncertainty(**cast(dict[str, Any], row)) for row in raw_uncertainties
    )
    result = ExposureSnapshot.create(records, coverage, uncertainties)
    if result.snapshot_id != payload.get("snapshot_id"):
        raise ValueError("exposure snapshot identity does not match its records")
    return result


def historical_baseline_snapshot() -> ExposureSnapshot:
    """Preserve Tickets 49–51's known five-symbol full-window exposure.

    Their old report does not prove a reusable raw dataset hash, so the source
    identity remains explicitly unverified. The source/system/symbol/range
    facts are sufficient to block the known overlapping promotion holdout.
    No completeness coverage is claimed for any other interval.
    """
    start = datetime(2021, 7, 1, tzinfo=timezone.utc)
    end = datetime(2026, 7, 1, tzinfo=timezone.utc)
    return ExposureSnapshot.create(
        tuple(
            ExposureRange(
                source_system="binance-spot-official",
                source_lineage=f"binance-spot-official:{symbol}",
                source_dataset_identity="legacy-source-unverified",
                derived_dataset_identity=None,
                symbol=symbol,
                interval="1m-source",
                derivation_policy="tickets-49-51-legacy-panel-unverified",
                start=start,
                end_exclusive=end,
                exposure_kind="panel_research",
                consumer_identity=f"ticket{ticket}-fullscale-panel",
            )
            for ticket in (49, 50, 51)
            for symbol in ("BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR")
        ),
        (),
        (
            ExposureUncertainty(
                source_system="binance-spot-official",
                symbol=None,
                consumer_identity="ticket112-archive-wide-evidence-and-audit",
                reason="archive-wide audit range and holdout inclusion are unverified",
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class ExposureAssessment:
    outcome: ExposureOutcome
    snapshot_id: str
    reasons: tuple[str, ...]
    overlapping_consumers: tuple[str, ...]


def assess_holdout_exposure(
    snapshot: ExposureSnapshot,
    *,
    source_system: str,
    source_lineage: str,
    symbol: str,
    start: datetime,
    end_exclusive: datetime,
) -> ExposureAssessment:
    """Assess source overlap; derived identities and resolutions cannot hide it."""
    start, end = _utc(start), _utc(end_exclusive)
    if end <= start:
        raise ValueError("holdout end must follow start")
    if not source_system or not source_lineage or not symbol:
        return ExposureAssessment(
            "UNKNOWN",
            snapshot.snapshot_id,
            ("holdout source lineage or symbol is missing",),
            (),
        )
    symbol = symbol.upper()
    conflicting = [
        row
        for row in snapshot.records
        if row.source_system == source_system
        and row.symbol == symbol
        and row.source_lineage != source_lineage
        and start < row.end_exclusive
        and row.start < end
    ]
    matching = [
        row
        for row in snapshot.records
        if row.source_system == source_system
        and row.symbol == symbol
        and row.source_lineage == source_lineage
        and start < row.end_exclusive
        and row.start < end
    ]
    if matching:
        return ExposureAssessment(
            "EXPOSED",
            snapshot.snapshot_id,
            ("historical research exposed an overlapping source interval",),
            tuple(sorted({row.consumer_identity for row in matching})),
        )
    if conflicting:
        return ExposureAssessment(
            "UNKNOWN",
            snapshot.snapshot_id,
            ("overlapping source metadata has conflicting lineage",),
            tuple(sorted({row.consumer_identity for row in conflicting})),
        )
    unresolved = [
        item
        for item in snapshot.uncertainties
        if item.source_system == source_system
        and item.symbol in (None, symbol)
        and not any(
            item.consumer_identity in coverage.resolved_unknown_consumers
            and coverage.source_system == source_system
            and coverage.source_lineage == source_lineage
            and coverage.symbol == symbol
            and coverage.start <= start
            and end <= coverage.end_exclusive
            for coverage in snapshot.coverage
        )
    ]
    if unresolved:
        return ExposureAssessment(
            "UNKNOWN",
            snapshot.snapshot_id,
            ("historical audit exposure scope remains unverified",),
            tuple(sorted({item.consumer_identity for item in unresolved})),
        )
    complete = any(
        item.source_system == source_system
        and item.source_lineage == source_lineage
        and item.symbol == symbol
        and item.start <= start
        and end <= item.end_exclusive
        for item in snapshot.coverage
    )
    if not complete:
        return ExposureAssessment(
            "UNKNOWN",
            snapshot.snapshot_id,
            ("historical exposure inventory is incomplete for this source interval",),
            (),
        )
    return ExposureAssessment("UNSEEN", snapshot.snapshot_id, (), ())
