from dataclasses import FrozenInstanceError

import pytest

from backend.research_performance_exposure import (
    PerformanceExposureLedger,
    PerformanceInspection,
    build_performance_exposure_ledger,
    resolve_project_search_performance_exposure,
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


class _SearchHistoryStore:
    def __init__(self, histories: dict[str, list[dict]]) -> None:
        self.histories = histories
        self.requested_projects: list[str] = []

    def list_research_search_job_summaries(self, project_id: str) -> list[dict]:
        self.requested_projects.append(project_id)
        return self.histories.get(project_id, [])


def _job(job_id: str, *, status: str = "COMPLETED", trials: list[dict] | None = None) -> dict:
    return {
        "id": job_id,
        "status": status,
        "identity": {"dataset": "dataset-a", "range": "range-a"},
        "trials": trials if trials is not None else [
            {
                "ordinal": 0,
                "status": "COMPLETED",
                "execution_state": "executed",
                "configuration_identity": "cfg-a",
                "result_id": f"result-{job_id}",
                "execution_identity": "execution-a",
                "artifact_digest": "digest-a",
            }
        ],
    }


def test_project_resolver_counts_deduplicated_inspections_and_stays_incomplete() -> None:
    store = _SearchHistoryStore({
        "project-a": [_job("job-a"), _job("job-b")],
        "project-b": [_job("other-project-job")],
    })

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert store.requested_projects == ["project-a"]
    assert len(ledger.records) == 2
    assert ledger.inspected_configuration_count == 1
    assert ledger.complete is False
    assert not ledger.is_usable_for_complete_dsr
    assert any("non-Search and legacy" in reason for reason in ledger.unknown_reasons)


def test_project_resolver_preserves_missing_lineage_as_unknown() -> None:
    job = _job("job-a")
    job["identity"] = {}
    job["trials"][0].pop("execution_identity")
    job["trials"][0].pop("artifact_digest")
    store = _SearchHistoryStore({"project-a": [job]})

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert ledger.records[0].state == "inspected"
    assert ledger.records[0].lineage_state == "unknown"
    assert ledger.inspected_configuration_count == 0
    assert any("unknown source lineage" in reason for reason in ledger.unknown_reasons)


@pytest.mark.parametrize("missing", ["dataset", "range", "provenance"])
def test_project_resolver_requires_dataset_range_and_provenance(missing: str) -> None:
    job = _job("job-a")
    if missing in {"dataset", "range"}:
        job["identity"].pop(missing)
    else:
        job["trials"][0].pop("execution_identity")
        job["trials"][0].pop("artifact_digest")
    store = _SearchHistoryStore({"project-a": [job]})

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert ledger.records[0].state == "inspected"
    assert ledger.records[0].lineage_state == "unknown"
    assert ledger.inspected_configuration_count == 0


def test_project_resolver_marks_nonterminal_search_history_unknown() -> None:
    store = _SearchHistoryStore({"project-a": [_job("job-a", status="RUNNING")]})

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert ledger.records[0].state == "unknown"
    assert ledger.inspected_configuration_count == 0
    assert any("not terminal-complete" in reason for reason in ledger.unknown_reasons)


def test_project_resolver_marks_inspection_without_configuration_identity_unknown() -> None:
    job = _job("job-a")
    job["trials"][0]["configuration_identity"] = ""
    store = _SearchHistoryStore({"project-a": [job]})

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert ledger.records[0].state == "unknown"
    assert ledger.records[0].configuration_identity is None
    assert ledger.inspected_configuration_count == 0
    assert any("no configuration identity" in reason for reason in ledger.unknown_reasons)


def test_project_resolver_handles_duplicate_job_and_trial_identities() -> None:
    duplicate_trial_job = _job("job-a")
    duplicate_trial_job["trials"].append(dict(duplicate_trial_job["trials"][0]))
    store = _SearchHistoryStore({
        "project-a": [
            duplicate_trial_job,
            _job("job-a", trials=[]),
        ],
    })

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert len(ledger.records) == 0
    assert ledger.inspected_configuration_count == 0
    assert any("duplicate trial ordinals" in reason for reason in ledger.unknown_reasons)
    assert any("duplicate job identity" in reason for reason in ledger.unknown_reasons)


def test_project_resolver_isolates_project_scope() -> None:
    store = _SearchHistoryStore({
        "project-a": [_job("job-a")],
        "project-b": [_job("job-b", trials=[{
            "ordinal": 0,
            "status": "COMPLETED",
            "execution_state": "executed",
            "configuration_identity": "cfg-b",
            "result_id": "result-b",
            "execution_identity": "execution-b",
            "artifact_digest": "digest-b",
        }])],
    })

    ledger_a = resolve_project_search_performance_exposure(store, "project-a")
    ledger_b = resolve_project_search_performance_exposure(store, "project-b")

    assert {row.research_job_id for row in ledger_a.records} == {"job-a"}
    assert {row.research_job_id for row in ledger_b.records} == {"job-b"}
    assert ledger_a.scope_identity != ledger_b.scope_identity
