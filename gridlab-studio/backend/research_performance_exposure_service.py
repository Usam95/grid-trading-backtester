"""Resolve durable family exposure using source adapters and the SQLite registry."""

from __future__ import annotations

from typing import Any

from backend.research_performance_exposure import (
    PerformanceExposureLedger,
    _ProjectSearchHistory,
    build_performance_exposure_ledger,
    candidate_family_exposure_scope_identity,
    current_search_inventory_identity,
    resolve_project_search_performance_exposure,
)
from backend.research_performance_exposure_inventory import (
    current_durable_source_identities,
    list_search_inspection_metadata,
)
from backend.research_performance_exposure_registry import PerformanceExposureRegistry


class _SearchHistorySnapshot:
    def __init__(self, jobs: list[Any]) -> None:
        self.jobs = jobs

    def list_research_search_job_summaries(self, project_id: str) -> list[Any]:
        return self.jobs


def resolve_candidate_family_exposure(
    store: _ProjectSearchHistory,
    project_id: str,
    family_identity: str,
) -> PerformanceExposureLedger:
    """Resolve a complete family snapshot only while current source history matches it."""
    if not isinstance(project_id, str) or not project_id.strip():
        return build_performance_exposure_ledger(
            (), unknown_reasons=("project identity is unavailable",)
        )
    if not isinstance(family_identity, str) or not family_identity.strip():
        return build_performance_exposure_ledger(
            (), unknown_reasons=("Search family identity is unavailable",)
        )

    scope = candidate_family_exposure_scope_identity(project_id, family_identity)
    try:
        global_jobs = list_search_inspection_metadata(store)
        project_jobs = list_search_inspection_metadata(store, project_id)
    except Exception:
        return build_performance_exposure_ledger(
            (),
            scope_identity=scope,
            unknown_reasons=(
                "current project Search inventory could not be enumerated",
            ),
        )
    search_snapshot = resolve_project_search_performance_exposure(
        _SearchHistorySnapshot(project_jobs), project_id
    )
    global_search_snapshot = resolve_project_search_performance_exposure(
        _SearchHistorySnapshot(global_jobs), project_id
    )
    try:
        connection = getattr(store, "_connection", None)
        if connection is None:
            connection = getattr(store, "connection", None)
        if connection is None:
            raise RuntimeError("durable exposure registry connection is unavailable")
        registry = PerformanceExposureRegistry(connection)
        ledger = registry.resolve(scope)
        coverage = registry.coverage_for_scope(scope)
    except Exception:
        return build_performance_exposure_ledger(
            search_snapshot.records,
            scope_identity=scope,
            unknown_reasons=("durable family proof is unavailable",),
        )

    current_records = tuple(search_snapshot.records)
    global_records = tuple(global_search_snapshot.records)
    current_identity = current_search_inventory_identity(global_jobs, global_records)
    stored_search = tuple(
        row for row in ledger.records if row.inspection_id.startswith("search:")
    )
    current_by_id = {row.inspection_id: row for row in global_records}
    stored_by_id = {row.inspection_id: row for row in stored_search}
    search_matches = current_by_id == stored_by_id
    source_identity = None
    if coverage is not None:
        source_identity = next(
            (
                identity
                for name, identity in coverage.source_identities
                if name == "search_jobs"
            ),
            None,
        )
    try:
        current_sources = current_durable_source_identities(
            store, covered_records=ledger.records
        )
    except Exception:
        current_sources = None
    stored_sources = dict(coverage.source_identities) if coverage is not None else {}
    source_tokens_match = bool(
        current_sources is not None
        and all(
            stored_sources.get(name) == identity
            for name, identity in current_sources
            if name != "manual_performance_selections"
        )
        and coverage is not None
        and coverage.reviewer_identity
        and coverage.reviewed_at
        and coverage.reviewed_inventory_identity
    )
    if (
        ledger.is_usable_for_complete_dsr
        and search_matches
        and source_identity == current_identity
        and source_tokens_match
        and set(global_search_snapshot.unknown_reasons).issubset(
            {"non-Search and legacy performance-selection history is not enumerated"}
        )
    ):
        return ledger

    reason = (
        "durable family coverage proof is absent or invalid"
        if not ledger.is_usable_for_complete_dsr
        else "durable family proof is stale against current cross-project Search inventory"
    )
    return build_performance_exposure_ledger(
        current_records,
        scope_identity=scope,
        unknown_reasons=(reason,),
    )
