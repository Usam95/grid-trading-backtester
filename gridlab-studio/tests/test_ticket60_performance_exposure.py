from dataclasses import FrozenInstanceError

import pytest

from backend.research_performance_exposure import (
    PerformanceExposureLedger,
    PerformanceInspection,
    PerformanceInventoryCoverage,
    REQUIRED_INVENTORY_SOURCES,
    candidate_family_exposure_scope_identity,
    current_search_inventory_identity,
    build_performance_exposure_ledger,
    resolve_project_search_performance_exposure,
)
from backend.research_performance_exposure_service import (
    resolve_candidate_family_exposure,
)
from backend.research_performance_exposure_registry import PerformanceExposureRegistry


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
        result_identity=result_identity or f"result-{inspection_id}"
        if state == "inspected"
        else None,
        state=state,  # type: ignore[arg-type]
        source_identities=(f"source-{configuration_identity}",)
        if state == "inspected"
        else (),
    )


def test_exposure_count_deduplicates_same_configuration_but_counts_distinct_ones() -> (
    None
):
    ledger = build_performance_exposure_ledger(
        [
            _inspection("a", "cfg-a", result_identity="result-a"),
            _inspection("b", "cfg-a", result_identity="result-b"),
            _inspection("c", "cfg-b"),
        ]
    )

    assert ledger.inspected_configuration_count == 2
    assert ledger.complete is False
    assert ledger.is_usable_for_complete_dsr is False
    assert (
        "authoritative cross-research inventory scope is unresolved"
        in ledger.unknown_reasons
    )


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
        PerformanceExposureLedger(
            records=(), scope_identity="inventory-v1", complete=True
        )  # type: ignore[call-arg]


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
        if project_id is None:
            return [job for jobs in self.histories.values() for job in jobs]
        return self.histories.get(project_id, [])


def _job(
    job_id: str, *, status: str = "COMPLETED", trials: list[dict] | None = None
) -> dict:
    return {
        "id": job_id,
        "status": status,
        "identity": {"dataset": "dataset-a", "range": "range-a"},
        "trials": trials
        if trials is not None
        else [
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


def test_project_resolver_counts_deduplicated_inspections_and_stays_incomplete() -> (
    None
):
    store = _SearchHistoryStore(
        {
            "project-a": [_job("job-a"), _job("job-b")],
            "project-b": [_job("other-project-job")],
        }
    )

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert store.requested_projects == ["project-a"]
    assert len(ledger.records) == 2
    assert ledger.inspected_configuration_count == 1
    assert ledger.complete is False
    assert not ledger.is_usable_for_complete_dsr
    assert any("non-Search and legacy" in reason for reason in ledger.unknown_reasons)


def test_static_nonexecuted_trials_are_not_inspections_or_unknown() -> None:
    job = _job("job-static")
    job["trials"] = [
        job["trials"][0],
        {
            "ordinal": 1,
            "status": "COMPLETED",
            "execution_state": "executed",
            "configuration_identity": "cfg-b",
            "result_id": "result-b",
            "execution_identity": "execution-b",
            "artifact_digest": "digest-b",
        },
        {
            "ordinal": 2,
            "status": "REJECTED",
            "execution_state": "not_executed",
            "configuration_identity": "cfg-rejected",
        },
        {
            "ordinal": 3,
            "status": "INVALID",
            "execution_state": "not_executed",
            "configuration_identity": "cfg-invalid",
        },
        {
            "ordinal": 4,
            "status": "DUPLICATE",
            "execution_state": "not_executed",
            "configuration_identity": "cfg-duplicate",
        },
    ]
    ledger = resolve_project_search_performance_exposure(
        _SearchHistoryStore({"project-a": [job]}), "project-a"
    )
    by_ordinal = {row.inspection_id.rsplit(":", 1)[1]: row for row in ledger.records}
    assert ledger.inspected_configuration_count == 2
    assert [by_ordinal[str(index)].state for index in range(2, 5)] == [
        "not_inspected",
        "not_inspected",
        "not_inspected",
    ]
    assert all(by_ordinal[str(index)].lineage_state == "known" for index in range(2, 5))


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


def test_project_resolver_marks_inspection_without_configuration_identity_unknown() -> (
    None
):
    job = _job("job-a")
    job["trials"][0]["configuration_identity"] = ""
    store = _SearchHistoryStore({"project-a": [job]})

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert ledger.records[0].state == "unknown"
    assert ledger.records[0].configuration_identity is None
    assert ledger.inspected_configuration_count == 0
    assert any(
        "no configuration identity" in reason for reason in ledger.unknown_reasons
    )


def test_project_resolver_handles_duplicate_job_and_trial_identities() -> None:
    duplicate_trial_job = _job("job-a")
    duplicate_trial_job["trials"].append(dict(duplicate_trial_job["trials"][0]))
    store = _SearchHistoryStore(
        {
            "project-a": [
                duplicate_trial_job,
                _job("job-a", trials=[]),
            ],
        }
    )

    ledger = resolve_project_search_performance_exposure(store, "project-a")

    assert len(ledger.records) == 0
    assert ledger.inspected_configuration_count == 0
    assert any(
        "duplicate trial ordinals" in reason for reason in ledger.unknown_reasons
    )
    assert any("duplicate job identity" in reason for reason in ledger.unknown_reasons)


def test_project_resolver_isolates_project_scope() -> None:
    store = _SearchHistoryStore(
        {
            "project-a": [_job("job-a")],
            "project-b": [
                _job(
                    "job-b",
                    trials=[
                        {
                            "ordinal": 0,
                            "status": "COMPLETED",
                            "execution_state": "executed",
                            "configuration_identity": "cfg-b",
                            "result_id": "result-b",
                            "execution_identity": "execution-b",
                            "artifact_digest": "digest-b",
                        }
                    ],
                )
            ],
        }
    )

    ledger_a = resolve_project_search_performance_exposure(store, "project-a")
    ledger_b = resolve_project_search_performance_exposure(store, "project-b")

    assert {row.research_job_id for row in ledger_a.records} == {"job-a"}
    assert {row.research_job_id for row in ledger_b.records} == {"job-b"}
    assert ledger_a.scope_identity != ledger_b.scope_identity


def _coverage(
    *, legacy: int = 0, missing: str | None = None
) -> PerformanceInventoryCoverage:
    sources = tuple(
        (name, f"{name}-inventory-sha")
        for name in sorted(REQUIRED_INVENTORY_SOURCES)
        if name != missing
    )
    return PerformanceInventoryCoverage(
        "cross-research-inventory/v1", sources, legacy, 0
    )


def test_durable_registry_issues_proof_only_for_exact_verified_full_inventory() -> None:
    import sqlite3

    connection = sqlite3.connect(":memory:")
    registry = PerformanceExposureRegistry(connection)
    rows = [
        _inspection("a", "cfg-a"),
        _inspection("b", "cfg-a"),
        _inspection("c", "cfg-c"),
    ]
    first = registry.record_inventory(
        scope_identity="project-a/all-performance/v1",
        coverage=_coverage(),
        expected_inspection_ids=["a", "b", "c"],
        records=rows,
    )
    restored = registry.resolve("project-a/all-performance/v1")
    assert first.complete and first.is_usable_for_complete_dsr
    assert restored.complete
    assert restored.coverage_proof == first.coverage_proof
    assert restored.inspected_configuration_count == 2
    with pytest.raises(ValueError, match="cannot shrink"):
        registry.record_inventory(
            scope_identity="project-a/all-performance/v1",
            coverage=_coverage(),
            expected_inspection_ids=["a"],
            records=[rows[0]],
        )
    changed = _inspection("a", "different-config")
    with pytest.raises(ValueError, match="known performance inspection"):
        registry.record_inventory(
            scope_identity="project-a/all-performance/v1",
            coverage=_coverage(),
            expected_inspection_ids=["a", "b", "c"],
            records=[changed, *rows[1:]],
        )


def test_registry_appends_monotonic_snapshots_preserves_old_and_retries_idempotently() -> (
    None
):
    import sqlite3

    registry = PerformanceExposureRegistry(sqlite3.connect(":memory:"))
    scope = "project-a/all-performance/v1"
    first_record = _inspection("a", "cfg-a")
    second_record = _inspection("b", "cfg-b")
    first = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["a"],
        records=[first_record],
    )
    latest = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["a", "b"],
        records=[first_record, second_record],
    )
    assert (
        latest.complete
        and registry.resolve(scope).snapshot_identity == latest.snapshot_identity
    )
    assert latest.snapshot_identity != first.snapshot_identity
    assert registry.resolve_snapshot(first.snapshot_identity) == first
    old_retry = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["a"],
        records=[first_record],
    )
    assert old_retry == first
    assert registry.resolve(scope).snapshot_identity == latest.snapshot_identity
    retry = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["a", "b"],
        records=[first_record, second_record],
    )
    assert retry == latest
    assert registry.resolve(scope).snapshot_identity == latest.snapshot_identity


def test_registry_allows_unknown_to_reviewed_upgrade_without_overwriting_old_snapshot() -> (
    None
):
    import sqlite3

    registry = PerformanceExposureRegistry(sqlite3.connect(":memory:"))
    scope = "project-a/legacy-review/v1"
    unknown = PerformanceInspection(
        inspection_id="legacy:one",
        configuration_identity=None,
        research_job_id="job-legacy",
        result_identity=None,
        state="unknown",
        lineage_state="unknown",
        unknown_reason="legacy source identity is unavailable",
    )
    old = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(legacy=1),
        expected_inspection_ids=["legacy:one"],
        records=[unknown],
    )
    resolved = PerformanceInspection(
        inspection_id="legacy:one",
        configuration_identity="cfg-reviewed",
        research_job_id="job-legacy",
        result_identity="result-reviewed",
        state="inspected",
        lineage_state="known",
        source_identities=("archive:review-1",),
    )
    new = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["legacy:one"],
        records=[resolved],
    )
    assert new.complete
    assert registry.resolve(scope) == new
    assert registry.resolve_snapshot(old.snapshot_identity) == old


def test_unknown_lineage_upgrade_preserves_prior_known_identities_and_sources() -> None:
    import sqlite3

    registry = PerformanceExposureRegistry(sqlite3.connect(":memory:"))
    scope = "project-a/lineage-review/v1"
    unknown = PerformanceInspection(
        inspection_id="inspection-1",
        configuration_identity="cfg-a",
        research_job_id="job-a",
        result_identity="result-a",
        state="inspected",
        lineage_state="unknown",
        source_identities=("dataset:d1",),
        unknown_reason="result source lineage is unavailable",
    )
    registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(legacy=1),
        expected_inspection_ids=["inspection-1"],
        records=[unknown],
    )
    conflicting = PerformanceInspection(
        inspection_id="inspection-1",
        configuration_identity="cfg-b",
        research_job_id="job-a",
        result_identity="result-a",
        state="inspected",
        lineage_state="known",
        source_identities=("dataset:d1", "range:r1", "external:review"),
    )
    with pytest.raises(ValueError, match="cannot replace prior configuration_identity"):
        registry.record_inventory(
            scope_identity=scope,
            coverage=_coverage(),
            expected_inspection_ids=["inspection-1"],
            records=[conflicting],
        )
    resolved = PerformanceInspection(
        inspection_id="inspection-1",
        configuration_identity="cfg-a",
        research_job_id="job-a",
        result_identity="result-a",
        state="inspected",
        lineage_state="known",
        source_identities=("dataset:d1", "range:r1", "external:review"),
    )
    latest = registry.record_inventory(
        scope_identity=scope,
        coverage=_coverage(),
        expected_inspection_ids=["inspection-1"],
        records=[resolved],
    )
    assert latest.complete
    replacement = PerformanceInspection(
        inspection_id="inspection-1",
        configuration_identity="cfg-b",
        research_job_id="job-a",
        result_identity="result-a",
        state="inspected",
        lineage_state="known",
        source_identities=("dataset:d1", "range:r1", "external:review"),
    )
    with pytest.raises(ValueError, match="known performance inspection"):
        registry.record_inventory(
            scope_identity=scope,
            coverage=_coverage(),
            expected_inspection_ids=["inspection-1"],
            records=[replacement],
        )


def test_registry_rejects_subset_stale_and_legacy_inventories() -> None:
    import sqlite3

    connection = sqlite3.connect(":memory:")
    registry = PerformanceExposureRegistry(connection)
    row = _inspection("a", "cfg-a")
    subset = registry.record_inventory(
        scope_identity="scope-subset",
        coverage=_coverage(),
        expected_inspection_ids=["a", "prior-result"],
        records=[row],
    )
    assert not subset.complete
    assert not registry.resolve("scope-subset").complete

    current_search_only = registry.record_inventory(
        scope_identity="scope-search-only",
        coverage=_coverage(missing="legacy_results"),
        expected_inspection_ids=["a"],
        records=[row],
    )
    assert not current_search_only.complete

    legacy = PerformanceInspection(
        inspection_id="legacy",
        configuration_identity=None,
        research_job_id=None,
        result_identity=None,
        state="unknown",
        lineage_state="unknown",
        unknown_reason="legacy source identity is unavailable",
    )
    legacy_snapshot = registry.record_inventory(
        scope_identity="scope-legacy",
        coverage=_coverage(legacy=1),
        expected_inspection_ids=["legacy"],
        records=[legacy],
    )
    assert not legacy_snapshot.complete

    complete = registry.record_inventory(
        scope_identity="scope-stale",
        coverage=_coverage(),
        expected_inspection_ids=["a"],
        records=[row],
    )
    assert complete.complete
    connection.execute(
        "UPDATE studio_performance_exposure_snapshots SET proof_identity = ? "
        "WHERE snapshot_identity = (SELECT snapshot_identity FROM studio_performance_exposure_active WHERE scope_identity = ?)",
        ("invalid-proof", "scope-stale"),
    )
    assert not registry.resolve("scope-stale").complete


def _register_family_search_snapshot(
    connection,
    project_id: str,
    family: str,
    jobs: list[dict],
    *,
    all_jobs: list[dict] | None = None,
):
    from backend.research_performance_exposure import (
        resolve_project_search_performance_exposure,
    )

    complete_search = all_jobs if all_jobs is not None else jobs
    search = resolve_project_search_performance_exposure(
        _SearchHistoryStore({project_id: complete_search}), project_id
    )
    identity = current_search_inventory_identity(complete_search, search.records)
    sources = tuple(
        (name, identity if name == "search_jobs" else f"{name}-inventory-sha")
        for name in sorted(REQUIRED_INVENTORY_SOURCES)
    )
    return PerformanceExposureRegistry(connection).record_inventory(
        scope_identity=candidate_family_exposure_scope_identity(project_id, family),
        coverage=PerformanceInventoryCoverage("cross-research-inventory/v1", sources),
        expected_inspection_ids=[row.inspection_id for row in search.records],
        records=search.records,
    )


class _ConnectedSearchHistoryStore(_SearchHistoryStore):
    def __init__(self, histories: dict[str, list[dict]], connection) -> None:
        super().__init__(histories)
        self._connection = connection


def test_family_resolver_invalidates_proof_when_a_new_search_job_appears() -> None:
    import sqlite3

    connection = sqlite3.connect(":memory:")
    original = [_job("job-a")]
    _register_family_search_snapshot(connection, "project-a", "family-a", original)
    store = _ConnectedSearchHistoryStore(
        {"project-a": [*original, _job("job-new")]}, connection
    )

    ledger = resolve_candidate_family_exposure(store, "project-a", "family-a")

    assert not ledger.complete
    assert {row.research_job_id for row in ledger.records} == {"job-a", "job-new"}
    assert any(
        "stale against current cross-project Search inventory" in value
        for value in ledger.unknown_reasons
    )


def test_family_resolver_invalidates_global_proof_when_another_project_adds_inspection() -> (
    None
):
    import sqlite3

    connection = sqlite3.connect(":memory:")
    project_jobs = [_job("job-a")]
    other_jobs = [_job("other-job-a")]
    all_jobs = [*project_jobs, *other_jobs]
    _register_family_search_snapshot(
        connection, "project-a", "family-a", project_jobs, all_jobs=all_jobs
    )
    store = _ConnectedSearchHistoryStore(
        {
            "project-a": project_jobs,
            "project-b": [*other_jobs, _job("other-job-new")],
        },
        connection,
    )

    ledger = resolve_candidate_family_exposure(store, "project-a", "family-a")

    assert not ledger.complete
    assert {row.research_job_id for row in ledger.records} == {"job-a"}
    assert any(
        "stale against current cross-project Search inventory" in value
        for value in ledger.unknown_reasons
    )


def test_family_resolver_isolates_project_and_family_and_rejects_invalid_proof() -> (
    None
):
    import sqlite3

    connection = sqlite3.connect(":memory:")
    jobs_a = [_job("project-a-job")]
    jobs_b = [_job("project-b-job")]
    all_jobs = [*jobs_a, *jobs_b]
    _register_family_search_snapshot(
        connection, "project-a", "family-a", jobs_a, all_jobs=all_jobs
    )
    _register_family_search_snapshot(
        connection, "project-b", "family-b", jobs_b, all_jobs=all_jobs
    )
    store = _ConnectedSearchHistoryStore(
        {"project-a": jobs_a, "project-b": jobs_b}, connection
    )

    other_family = resolve_candidate_family_exposure(store, "project-a", "family-b")
    other_project = resolve_candidate_family_exposure(store, "project-b", "family-a")
    assert not other_family.complete and not other_project.complete
    assert {row.research_job_id for row in other_family.records} == {"project-a-job"}
    assert {row.research_job_id for row in other_project.records} == {"project-b-job"}

    scope = candidate_family_exposure_scope_identity("project-a", "family-a")
    connection.execute(
        "UPDATE studio_performance_exposure_snapshots SET proof_identity = ? "
        "WHERE snapshot_identity = (SELECT snapshot_identity FROM studio_performance_exposure_active WHERE scope_identity = ?)",
        ("corrupt-proof", scope),
    )
    invalid = resolve_candidate_family_exposure(store, "project-a", "family-a")
    assert not invalid.complete
    assert {row.research_job_id for row in invalid.records} == {"project-a-job"}
