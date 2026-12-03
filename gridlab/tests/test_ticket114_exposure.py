"""Metadata-only source lineage checks for a locked promotion holdout."""

from datetime import datetime, timezone

from gridlab.research.holdout_exposure import (
    ExposureCoverage,
    ExposureRange,
    ExposureSnapshot,
    assess_holdout_exposure,
)


def _time(day: int) -> datetime:
    return datetime(2030, 1, day, tzinfo=timezone.utc)


def _record(**changes) -> ExposureRange:
    fields = {
        "source_system": "official-spot",
        "source_lineage": "official-spot:BTCEUR",
        "source_dataset_identity": "source-1m-a",
        "derived_dataset_identity": "derived-1h-a",
        "symbol": "BTCEUR",
        "interval": "1h",
        "derivation_policy": "1m-to-1h/v1",
        "start": _time(1),
        "end_exclusive": _time(10),
        "exposure_kind": "panel_research",
        "consumer_identity": "historical-panel-a",
    }
    fields.update(changes)
    return ExposureRange(**fields)


def _coverage(**changes) -> ExposureCoverage:
    fields = {
        "source_system": "official-spot",
        "source_lineage": "official-spot:BTCEUR",
        "symbol": "BTCEUR",
        "start": _time(1),
        "end_exclusive": _time(20),
        "reviewer_identity": "reviewed-inventory-a",
        "inventory_identity": "inventory-a",
    }
    fields.update(changes)
    return ExposureCoverage(**fields)


def _assess(snapshot: ExposureSnapshot, **changes):
    fields = {
        "source_system": "official-spot",
        "source_lineage": "official-spot:BTCEUR",
        "symbol": "BTCEUR",
        "start": _time(5),
        "end_exclusive": _time(15),
    }
    fields.update(changes)
    return assess_holdout_exposure(snapshot, **fields)


def test_derived_alias_cannot_hide_overlap_with_historical_source() -> None:
    historical = _record(derived_dataset_identity="different-derived-hash")
    snapshot = ExposureSnapshot.create((historical,), (_coverage(),))
    result = _assess(snapshot)
    assert result.outcome == "EXPOSED"
    assert result.overlapping_consumers == ("historical-panel-a",)
    assert result.snapshot_id == snapshot.snapshot_id


def test_half_open_adjacency_and_other_symbol_are_distinct() -> None:
    snapshot = ExposureSnapshot.create((_record(),), (_coverage(),))
    adjacent = _assess(snapshot, start=_time(10))
    assert adjacent.outcome == "UNSEEN"
    other_symbol = ExposureSnapshot.create(
        (_record(),), (_coverage(symbol="ETHEUR", source_lineage="official-spot:ETHEUR"),)
    )
    assert _assess(
        other_symbol, symbol="ETHEUR", source_lineage="official-spot:ETHEUR"
    ).outcome == "UNSEEN"


def test_different_resolution_of_same_source_remains_exposed() -> None:
    snapshot = ExposureSnapshot.create((_record(interval="1m", derivation_policy="raw"),), ())
    assert _assess(snapshot).outcome == "EXPOSED"


def test_missing_inventory_or_conflicting_lineage_is_unknown() -> None:
    missing = ExposureSnapshot.create((), ())
    assert _assess(missing).outcome == "UNKNOWN"
    conflicting = ExposureSnapshot.create(
        (_record(source_lineage="legacy-alias"),), (_coverage(),)
    )
    assert _assess(conflicting).outcome == "UNKNOWN"
    assert _assess(missing, source_lineage="").outcome == "UNKNOWN"
