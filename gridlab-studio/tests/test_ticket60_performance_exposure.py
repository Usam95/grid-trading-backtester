from dataclasses import FrozenInstanceError

import pytest

from backend.research_performance_exposure import (
    PerformanceExposureLedger,
    PerformanceInspection,
    build_performance_exposure_ledger,
)


def _inspection(
    inspection_id: str,
    configuration_identity: str,
    *,
    result_identity: str | None = None,
    state: str = "inspected",
) -> PerformanceInspection:
    return PerformanceInspection(
        inspection_id=inspection_id,
        configuration_identity=configuration_identity,
        research_job_id=f"job-{inspection_id}",
        result_identity=result_identity or f"result-{inspection_id}" if state == "inspected" else None,
        state=state,  # type: ignore[arg-type]
        source_identities=(f"source-{configuration_identity}",) if state == "inspected" else (),
    )


def test_exposure_count_deduplicates_same_configuration_but_counts_distinct_ones() -> None:
    ledger = build_performance_exposure_ledger([
        _inspection("a", "cfg-a", result_identity="result-a"),
        _inspection("b", "cfg-a", result_identity="result-b"),
        _inspection("c", "cfg-b"),
    ])

    assert ledger.inspected_configuration_count == 2
    assert ledger.complete is False
    assert ledger.is_usable_for_complete_dsr is False
    assert "authoritative cross-research inventory scope is unresolved" in ledger.unknown_reasons


def test_legacy_unknown_lineage_prevents_complete_snapshot() -> None:
    legacy = PerformanceInspection(
        inspection_id="legacy-a",
        configuration_identity=None,
        research_job_id=None,
        result_identity=None,
        state="unknown",
        lineage_state="unknown",
        unknown_reason="legacy result lacks source lineage",
    )

    ledger = build_performance_exposure_ledger([legacy], scope_identity="inventory-v1")
    assert ledger.inspected_configuration_count == 0
    assert ledger.complete is False
    assert ledger.is_usable_for_complete_dsr is False
    assert any("legacy or unresolved" in reason for reason in ledger.unknown_reasons)
    assert any("unknown source lineage" in reason for reason in ledger.unknown_reasons)
    # This snapshot type does not accept a caller assertion of completeness.
    with pytest.raises(TypeError):
        PerformanceExposureLedger(records=(), scope_identity="inventory-v1", complete=True)  # type: ignore[call-arg]


def test_snapshot_is_immutable_and_canonicalizes_mutable_input() -> None:
    sources = ["dataset-source-a"]
    record = PerformanceInspection(
        inspection_id="a",
        configuration_identity="cfg-a",
        research_job_id="job-a",
        result_identity="result-a",
        state="inspected",
        source_identities=sources,  # type: ignore[arg-type]
    )
    sources.append("mutated-after-record-creation")
    records = [record]
    first = build_performance_exposure_ledger(records, scope_identity="scope-a")
    second = build_performance_exposure_ledger([record], scope_identity="scope-a")

    assert record.source_identities == ("dataset-source-a",)
    assert first.records == (record,)
    assert first.snapshot_identity == second.snapshot_identity
    with pytest.raises(FrozenInstanceError):
        first.complete = True  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        record.configuration_identity = "cfg-b"  # type: ignore[misc]


def test_duplicate_inspection_identity_is_rejected() -> None:
    row = _inspection("same", "cfg-a")
    with pytest.raises(ValueError, match="duplicate inspection identities"):
        build_performance_exposure_ledger([row, row])


def test_inspected_record_without_source_lineage_is_rejected() -> None:
    with pytest.raises(ValueError, match="source lineage identities"):
        PerformanceInspection(
            inspection_id="a",
            configuration_identity="cfg-a",
            research_job_id="job-a",
            result_identity="result-a",
            state="inspected",
        )
