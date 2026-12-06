"""Conservative adapters and reviewed-import seam for full inspection inventories.

This module reads metadata only. It never loads holdout values, computes
returns, or treats a project Search ledger as the full selection history.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from backend.research_performance_exposure import (
    REQUIRED_INVENTORY_SOURCES,
    PerformanceExposureLedger,
    PerformanceInspection,
    PerformanceInventoryCoverage,
    _inspection_content_identity,
    candidate_family_exposure_scope_identity,
    current_search_inventory_identity,
    resolve_project_search_performance_exposure,
)
from backend.research_performance_exposure_registry import PerformanceExposureRegistry


REVIEW_SCHEMA = "ticket60-performance-inventory-review/v2"
SOURCE_POLICY = "ticket60-durable-performance-inventory/v2"
MAX_INVENTORY_ROWS = 100_000


@dataclass(frozen=True, slots=True)
class ExposureInventoryDraft:
    project_id: str
    family_identity: str
    scope_identity: str
    inventory_identity: str
    source_identities: tuple[tuple[str, str], ...]
    discovered_inspection_ids: tuple[str, ...]
    unresolved_inspection_ids: tuple[str, ...]
    records: tuple[PerformanceInspection, ...]
    coverage: PerformanceInventoryCoverage
    review_issues: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return (
            self.coverage.is_complete
            and bool(
                self.coverage.reviewer_identity
                and self.coverage.reviewer_identity.strip()
            )
            and bool(self.coverage.reviewed_at and self.coverage.reviewed_at.strip())
            and self.coverage.reviewed_inventory_identity == self.inventory_identity
            and not self.review_issues
        )

    def register(self, connection) -> PerformanceExposureLedger:
        if not self.complete:
            raise ValueError(
                "exposure inventory cannot be registered without complete reviewed coverage"
            )
        return PerformanceExposureRegistry(connection).record_inventory(
            scope_identity=self.scope_identity,
            coverage=self.coverage,
            expected_inspection_ids=[row.inspection_id for row in self.records],
            records=self.records,
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "schema": REVIEW_SCHEMA,
            "project_id": self.project_id,
            "family_identity": self.family_identity,
            "scope_identity": self.scope_identity,
            "inventory_identity": self.inventory_identity,
            "source_identities": dict(self.source_identities),
            "discovered_inspection_ids": list(self.discovered_inspection_ids),
            "unresolved_inspection_ids": list(self.unresolved_inspection_ids),
            "review_issues": list(self.review_issues),
            "review_manifest_template": {
                "schema": REVIEW_SCHEMA,
                "reviewer_identity": "",
                "reviewed_at": "",
                "reviewed_inventory_identity": self.inventory_identity,
                "reviewed_discovered_inspection_ids": list(
                    self.discovered_inspection_ids
                ),
                "record_mappings": [],
                "manual_inspections": [],
                "reviewed_manual_inspection_ids": [],
                "no_other_performance_sources": False,
            },
        }


class _SearchHistory:
    def __init__(self, jobs: list[Any]) -> None:
        self.jobs = jobs

    def list_research_search_job_summaries(self, project_id: str) -> list[Any]:
        return self.jobs


def enumerate_performance_exposure_inventory(
    store: Any,
    *,
    project_id: str,
    family_identity: str,
    reviewed_manifest: Mapping[str, Any] | None = None,
) -> ExposureInventoryDraft:
    """Enumerate durable performance histories and optionally apply human review.

    Without a reviewed manifest the result is always incomplete. A manifest
    must identify every discovered record, map every unresolved machine record,
    explicitly declare no other sources, and bind to the exact inventory digest.
    """
    scope = candidate_family_exposure_scope_identity(project_id, family_identity)
    budget = _preflight_inventory_budget(store)
    if budget is not None:
        token = (
            "inventory-row-budget-exceeded"
            if budget
            else "durable-source-metadata-unavailable"
        )
        source_identities = tuple(
            sorted(
                (
                    name,
                    token
                    if name != "manual_performance_selections"
                    else "review-required",
                )
                for name in REQUIRED_INVENTORY_SOURCES
            )
        )
        coverage = PerformanceInventoryCoverage(
            policy_version=SOURCE_POLICY,
            source_identities=source_identities,
            unresolved_legacy_count=1,
            unresolved_source_count=1,
        )
        return ExposureInventoryDraft(
            project_id,
            family_identity,
            scope,
            _digest({"scope": scope, "source_identities": source_identities}),
            source_identities,
            (),
            (),
            (),
            coverage,
            (
                "durable inventory exceeded its metadata preflight budget"
                if budget
                else "durable inventory metadata preflight is unavailable",
            ),
        )
    source_rows: dict[str, list[Any]] = {
        name: [] for name in REQUIRED_INVENTORY_SOURCES
    }
    source_errors: list[str] = []

    search_jobs = _search_metadata_source(store, source_errors)
    source_rows["search_jobs"] = search_jobs
    benchmark_artifacts = _list_source(
        store, "list_benchmark_artifacts", None, source_errors
    )
    benchmark_jobs = _list_source(store, "list_benchmark_jobs", None, source_errors)
    source_rows["benchmark_results"] = [*benchmark_artifacts, *benchmark_jobs]

    experiment_jobs = _list_source(
        store, "list_experiments_job_summaries", None, source_errors
    )
    gridlab_jobs = _list_source(
        store, "list_gridlab_run_job_summaries", None, source_errors
    )
    panel_jobs = _list_source(store, "list_panel_robustness_jobs", None, source_errors)
    ticket16_jobs = _list_source(
        store, "list_ticket16_candidate_evidence_jobs", None, source_errors
    )
    source_rows["experiment_results"] = [
        *experiment_jobs,
        *gridlab_jobs,
        *panel_jobs,
        *ticket16_jobs,
    ]
    source_rows.update(
        _experiments=experiment_jobs,
        _gridlab=gridlab_jobs,
        _panel=panel_jobs,
        _ticket16=ticket16_jobs,
        _benchmark_artifacts=benchmark_artifacts,
        _benchmark_jobs=benchmark_jobs,
    )

    legacy_jobs = _list_source(store, "list_jobs", None, source_errors)
    source_rows["legacy_results"] = legacy_jobs

    if getattr(store, "_connection", None) is not None:
        decisions = _candidate_metadata_source(store, source_errors)
    else:
        projects = _list_source(store, "list_projects", None, source_errors)
        decisions = []
        decision_reader = getattr(store, "list_candidate_decisions", None)
        if callable(decision_reader):
            for project in projects:
                project_key = _field(project, "id")
                if not isinstance(project_key, str) or not project_key:
                    source_errors.append(
                        "candidate selection project row has no identity"
                    )
                    continue
                try:
                    decisions.extend(decision_reader(project_key))
                except Exception:
                    source_errors.append(
                        f"candidate selection history unavailable for project {project_key}"
                    )
        else:
            source_errors.append("candidate selection history adapter is unavailable")
    source_rows["candidate_selections"] = decisions

    records = _records_from_sources(source_rows, project_id, source_errors)

    if len(records) > MAX_INVENTORY_ROWS:
        source_errors.append(
            f"durable inventory exceeded the {MAX_INVENTORY_ROWS} row inspection budget"
        )
        records = records[:MAX_INVENTORY_ROWS]
    if len({row.inspection_id for row in records}) != len(records):
        source_errors.append(
            "durable source adapters produced duplicate inspection identities"
        )
        deduped: dict[str, PerformanceInspection] = {}
        for row in records:
            deduped.setdefault(row.inspection_id, row)
        records = list(deduped.values())

    source_tokens = {
        name: (
            current_search_inventory_identity(
                search_jobs,
                tuple(
                    row for row in records if row.inspection_id.startswith("search:")
                ),
            )
            if name == "search_jobs"
            else _digest(_candidate_selection_metadata(decisions, records))
            if name == "candidate_selections"
            else _durable_source_token(store, name, source_rows[name])
        )
        for name in REQUIRED_INVENTORY_SOURCES
    }
    if any(
        value
        in {"inventory-row-budget-exceeded", "durable-source-metadata-unavailable"}
        for value in source_tokens.values()
    ):
        source_errors.append(
            "durable source metadata is incomplete or exceeded its configured row budget"
        )
    source_identities = tuple(sorted(source_tokens.items()))
    record_ids = tuple(sorted(row.inspection_id for row in records))
    machine_inventory_identity = _digest(
        {
            "policy": SOURCE_POLICY,
            "project_id": project_id,
            "family_identity": family_identity,
            "sources": source_identities,
            "records": _record_identity(tuple(records)),
        }
    )

    reviewed_records, reviewer_identity, reviewed_at, manual_identity, review_issues = (
        _apply_review(
            reviewed_manifest,
            machine_inventory_identity=machine_inventory_identity,
            discovered_ids=record_ids,
            records=tuple(records),
        )
    )
    issues = [*source_errors, *review_issues]
    unresolved_ids = tuple(
        sorted(
            row.inspection_id
            for row in reviewed_records
            if row.state == "unknown" or row.lineage_state == "unknown"
        )
    )
    unresolved_legacy = sum(
        row.inspection_id.startswith(("legacy:", "manual:"))
        for row in reviewed_records
        if row.state == "unknown" or row.lineage_state == "unknown"
    )
    source_tokens["manual_performance_selections"] = (
        manual_identity or "unreviewed-manual-history"
    )
    source_tokens = {
        name: identity
        if name == "search_jobs"
        else _source_policy_token(identity)
        for name, identity in source_tokens.items()
    }
    source_identities = tuple(sorted(source_tokens.items()))
    coverage = PerformanceInventoryCoverage(
        policy_version=SOURCE_POLICY,
        source_identities=source_identities,
        unresolved_legacy_count=max(
            1 if reviewed_manifest is None else 0, unresolved_legacy
        ),
        unresolved_source_count=len(source_errors) + (1 if review_issues else 0),
        reviewer_identity=reviewer_identity,
        reviewed_at=reviewed_at,
        reviewed_inventory_identity=machine_inventory_identity
        if reviewer_identity
        else None,
    )
    return ExposureInventoryDraft(
        project_id=project_id,
        family_identity=family_identity,
        scope_identity=scope,
        inventory_identity=machine_inventory_identity,
        source_identities=source_identities,
        discovered_inspection_ids=record_ids,
        unresolved_inspection_ids=unresolved_ids,
        records=tuple(reviewed_records),
        coverage=coverage,
        review_issues=tuple(issues),
    )


def current_durable_source_identities(
    store: Any, *, covered_records: tuple[PerformanceInspection, ...] = ()
) -> tuple[tuple[str, str], ...] | None:
    """Refresh machine-enumerable source tokens for family proof freshness checks."""
    errors: list[str] = []
    source_rows = {
        "search_jobs": _search_metadata_source(store, errors),
        "benchmark_results": [],
        "experiment_results": [],
        "legacy_results": [],
    }
    if getattr(store, "_connection", None) is None:
        source_rows["benchmark_results"] = [
            *_list_source(store, "list_benchmark_artifacts", None, errors),
            *_list_source(store, "list_benchmark_jobs", None, errors),
        ]
        source_rows["experiment_results"] = [
            *_list_source(store, "list_experiments_job_summaries", None, errors),
            *_list_source(store, "list_gridlab_run_job_summaries", None, errors),
            *_list_source(store, "list_panel_robustness_jobs", None, errors),
            *_list_source(store, "list_ticket16_candidate_evidence_jobs", None, errors),
        ]
        source_rows["legacy_results"] = _list_source(store, "list_jobs", None, errors)
    decisions: list[Any] = []
    if getattr(store, "_connection", None) is not None:
        decisions = _candidate_metadata_source(store, errors)
    else:
        projects = _list_source(store, "list_projects", None, errors)
        decision_reader = getattr(store, "list_candidate_decisions", None)
        if not callable(decision_reader):
            errors.append("candidate selection history adapter is unavailable")
        else:
            for project in projects:
                project_id = _field(project, "id")
                if not project_id:
                    errors.append("candidate selection project row has no identity")
                    continue
                try:
                    decisions.extend(decision_reader(project_id))
                except Exception:
                    errors.append(
                        f"candidate selection history unavailable for project {project_id}"
                    )
    source_rows["candidate_selections"] = decisions
    if len(source_rows["search_jobs"]) + len(decisions) > MAX_INVENTORY_ROWS:
        return None
    if errors:
        return None
    tokens = {}
    for name in REQUIRED_INVENTORY_SOURCES:
        rows = source_rows.get(name, [])
        tokens[name] = (
            current_search_inventory_identity(
                source_rows["search_jobs"], _search_records(source_rows["search_jobs"])
            )
            if name == "search_jobs"
            else _digest(_candidate_selection_metadata(decisions, covered_records))
            if name == "candidate_selections"
            else _durable_source_token(store, name, rows)
        )
    if any(
        value
        in {"inventory-row-budget-exceeded", "durable-source-metadata-unavailable"}
        for value in tokens.values()
    ):
        return None
    # Manual history is a reviewed frozen attestation and is compared by the
    # caller through its stored coverage; the machine has no external source.
    tokens["manual_performance_selections"] = "reviewed-manifest-bound"
    tokens = {
        name: identity
        if name == "search_jobs"
        else _source_policy_token(identity)
        for name, identity in tokens.items()
    }
    return tuple(sorted(tokens.items()))


def _source_policy_token(identity: str) -> str:
    return _digest({"policy": SOURCE_POLICY, "identity": identity})


_DURABLE_SOURCE_SQL = {
    "benchmark_results": (
        (
            "studio_research_benchmark_artifacts",
            ("artifact_id", "created_at", "cache_key"),
        ),
        (
            "studio_research_benchmark_jobs",
            ("job_id", "updated_at", "status", "cache_key"),
        ),
    ),
    "experiment_results": (
        (
            "studio_experiments_jobs",
            ("job_id", "updated_at", "status", "run_kind", "cache_key"),
        ),
        ("studio_gridlab_run_jobs", ("job_id", "updated_at", "status", "cache_key")),
        (
            "studio_panel_robustness_jobs",
            ("job_id", "updated_at", "status", "cache_key"),
        ),
        (
            "studio_ticket16_candidate_evidence_jobs",
            ("job_id", "updated_at", "status", "cache_key"),
        ),
    ),
    "legacy_results": (("studio_research_jobs", ("job_id", "updated_at")),),
}


def _preflight_inventory_budget(store):
    """Return False on metadata failure, True over budget, or None when in budget/unavailable."""
    connection = getattr(store, "_connection", None)
    if connection is None:
        return None
    tables = (
        "studio_research_search_jobs",
        "studio_research_benchmark_artifacts",
        "studio_research_benchmark_jobs",
        "studio_experiments_jobs",
        "studio_gridlab_run_jobs",
        "studio_panel_robustness_jobs",
        "studio_ticket16_candidate_evidence_jobs",
        "studio_research_jobs",
        "studio_research_candidate_decisions",
    )
    total = 0
    try:
        for table in tables:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                continue
            total += int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            if total > MAX_INVENTORY_ROWS:
                return True
        return None
    except Exception:
        return False


def _durable_source_token(store, source_name, fallback_rows):
    """Use bounded SQLite identity/status columns without hydrating result JSON."""
    if source_name == "candidate_selections":
        return _digest(_source_metadata(fallback_rows))
    connection = getattr(store, "_connection", None)
    table_specs = _DURABLE_SOURCE_SQL.get(source_name)
    if connection is None or not table_specs:
        return _digest(_source_metadata(fallback_rows))
    material = []
    try:
        for table, columns in table_specs:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                continue
            names = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            selected = tuple(name for name in columns if name in names)
            if not selected:
                continue
            query = f"SELECT {', '.join(selected)} FROM {table} ORDER BY {selected[0]} LIMIT ?"
            rows = connection.execute(query, (MAX_INVENTORY_ROWS + 1,)).fetchall()
            if len(rows) > MAX_INVENTORY_ROWS:
                return "inventory-row-budget-exceeded"
            material.append((table, selected, rows))
        return _digest(material)
    except Exception:
        return "durable-source-metadata-unavailable"


def _candidate_metadata_source(store, errors):
    """Project decision identities through SQLite JSON extraction, omitting rationale/economics."""
    connection = getattr(store, "_connection", None)
    if connection is None:
        projects = _list_source(store, "list_projects", None, errors)
        reader = getattr(store, "list_candidate_decisions", None)
        if not callable(reader):
            errors.append("candidate selection history adapter is unavailable")
            return []
        return [
            decision
            for project in projects
            for decision in reader(_field(project, "id"))
        ]
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_research_candidate_decisions'"
        ).fetchone()
        if not exists:
            errors.append("candidate selection history table is unavailable")
            return []
        rows = connection.execute(
            """SELECT d.project_id, d.decision_id, d.content_digest, d.created_at,
                      json_extract(c.value, '$.configuration_identity'),
                      json_extract(c.value, '$.candidate.job_id'),
                      json_extract(c.value, '$.candidate.candidate_ordinal'),
                      json_extract(c.value, '$.candidate.result_id')
               FROM studio_research_candidate_decisions AS d
               LEFT JOIN json_each(d.payload_json, '$.candidates') AS c
               ORDER BY d.project_id, d.decision_id
               LIMIT ?""",
            (MAX_INVENTORY_ROWS + 1,),
        ).fetchall()
        if len(rows) > MAX_INVENTORY_ROWS:
            errors.append(
                f"candidate selection metadata exceeded the {MAX_INVENTORY_ROWS} row inspection budget"
            )
            return []
        grouped: dict[tuple[Any, Any], dict[str, Any]] = {}
        for (
            project_id,
            decision_id,
            content_digest,
            created_at,
            config,
            job_id,
            ordinal,
            result_id,
        ) in rows:
            decision = grouped.setdefault(
                (project_id, decision_id),
                {
                    "id": decision_id,
                    "content_digest": content_digest,
                    "created_at": created_at,
                    "candidates": [],
                },
            )
            if config is not None or job_id is not None or result_id is not None:
                decision["candidates"].append(
                    {
                        "configuration_identity": config,
                        "candidate": {
                            "job_id": job_id,
                            "candidate_ordinal": ordinal,
                            "result_id": result_id,
                        },
                    }
                )
        return list(grouped.values())
    except Exception:
        errors.append(
            "candidate selection result-free metadata projection is unavailable"
        )
        return []


def _records_from_sources(source_rows, project_id, errors):
    records: list[PerformanceInspection] = []
    try:
        records.extend(_search_records(source_rows["search_jobs"], project_id))
    except Exception:
        errors.append("Search inspection record projection failed")
    records.extend(
        _benchmark_records(
            source_rows.get("_benchmark_artifacts", []),
            source_rows.get("_benchmark_jobs", []),
        )
    )
    records.extend(
        _completed_result_records("experiment", source_rows.get("_experiments", []))
    )
    records.extend(
        _completed_result_records("gridlab", source_rows.get("_gridlab", []))
    )
    records.extend(_panel_records(source_rows.get("_panel", [])))
    records.extend(_ticket16_records(source_rows.get("_ticket16", [])))
    records.extend(_legacy_records(source_rows["legacy_results"]))
    known_pairs = {
        (row.configuration_identity, row.result_identity)
        for row in records
        if row.configuration_identity and row.result_identity
    }
    records.extend(
        _candidate_decision_records(source_rows["candidate_selections"], known_pairs)
    )
    return records


def _search_records(
    search_jobs: list[Any], project_id: str | None = None
) -> tuple[PerformanceInspection, ...]:
    project_ids = {_field(job, "project_id") for job in search_jobs}
    if project_id is not None:
        project_ids = {project_id}
    output: list[PerformanceInspection] = []
    for search_project in sorted(
        value for value in project_ids if isinstance(value, str) and value
    ):
        jobs = [
            job for job in search_jobs if _field(job, "project_id") == search_project
        ]
        output.extend(
            resolve_project_search_performance_exposure(
                _SearchHistory(jobs), search_project
            ).records
        )
    return tuple(output)


def _candidate_selection_metadata(decisions, records):
    known = {
        (row.configuration_identity, row.result_identity)
        for row in records
        if not row.inspection_id.startswith("candidate-selection:")
    }
    novel = []
    for decision in decisions:
        for candidate in _field(decision, "candidates") or []:
            reference = _field(candidate, "candidate")
            pair = (
                _field(candidate, "configuration_identity"),
                _field(reference, "result_id"),
            )
            if pair not in known:
                novel.append(
                    {
                        "configuration_identity": pair[0],
                        "result_identity": pair[1],
                        "job_id": _field(reference, "job_id"),
                        "decision_id": _field(decision, "id"),
                    }
                )
    return sorted(novel, key=lambda row: json.dumps(row, sort_keys=True))


def _apply_review(manifest, *, machine_inventory_identity, discovered_ids, records):
    unresolved = tuple(
        sorted(
            row.inspection_id
            for row in records
            if row.state == "unknown" or row.lineage_state == "unknown"
        )
    )
    if not isinstance(manifest, Mapping):
        return (
            records,
            None,
            None,
            None,
            ("operator-reviewed inventory manifest is required",),
        )
    issues: list[str] = []
    if manifest.get("schema") != REVIEW_SCHEMA:
        issues.append("review manifest schema is missing or unsupported")
    reviewer = manifest.get("reviewer_identity")
    reviewed_at = manifest.get("reviewed_at")
    if not isinstance(reviewer, str) or not reviewer.strip():
        issues.append("review manifest requires reviewer_identity")
    if not isinstance(reviewed_at, str) or not reviewed_at.strip():
        issues.append("review manifest requires reviewed_at")
    else:
        try:
            parsed_reviewed_at = datetime.fromisoformat(
                reviewed_at.replace("Z", "+00:00")
            )
            if parsed_reviewed_at.tzinfo is None:
                raise ValueError("timezone is required")
            if parsed_reviewed_at.astimezone(timezone.utc) > datetime.now(timezone.utc):
                raise ValueError("review time cannot be in the future")
        except ValueError:
            issues.append(
                "reviewed_at must be a valid past timezone-aware ISO timestamp"
            )
    if manifest.get("reviewed_inventory_identity") != machine_inventory_identity:
        issues.append("review manifest does not bind to the current inventory identity")
    reviewed_ids = manifest.get("reviewed_discovered_inspection_ids")
    if (
        not isinstance(reviewed_ids, list)
        or any(not isinstance(value, str) for value in reviewed_ids)
        or len(set(reviewed_ids)) != len(reviewed_ids)
        or tuple(sorted(reviewed_ids)) != discovered_ids
    ):
        issues.append(
            "review manifest must enumerate every discovered inspection identity"
        )
    if manifest.get("no_other_performance_sources") is not True:
        issues.append(
            "review manifest must explicitly attest that no other performance sources exist"
        )
    mappings = manifest.get("record_mappings", [])
    manual = manifest.get("manual_inspections", [])
    if not isinstance(mappings, list) or not isinstance(manual, list):
        issues.append(
            "review manifest record mappings and manual inspections must be lists"
        )
        return (
            records,
            reviewer if isinstance(reviewer, str) else None,
            reviewed_at if isinstance(reviewed_at, str) else None,
            None,
            tuple(issues),
        )
    mapping_ids = [
        row.get("inspection_id") for row in mappings if isinstance(row, Mapping)
    ]
    if (
        len(mapping_ids) != len(mappings)
        or any(not isinstance(value, str) for value in mapping_ids)
        or len(set(mapping_ids)) != len(mapping_ids)
    ):
        issues.append("review mappings must use unique string inspection identities")
    mapping_by_id = {
        row.get("inspection_id"): row for row in mappings if isinstance(row, Mapping)
    }
    if set(mapping_by_id) != set(unresolved):
        issues.append(
            "review mappings must resolve every unknown discovered record and no others"
        )
    resolved = []
    for row in records:
        mapping = mapping_by_id.get(row.inspection_id)
        if mapping is None:
            resolved.append(row)
            continue
        configuration = mapping.get("configuration_identity")
        result_identity = mapping.get("result_identity")
        sources = mapping.get("source_identities")
        if (
            not isinstance(configuration, str)
            or not configuration.strip()
            or not isinstance(result_identity, str)
            or not result_identity.strip()
            or not isinstance(sources, list)
            or not sources
            or any(not isinstance(value, str) or not value.strip() for value in sources)
        ):
            issues.append(
                f"review mapping for {row.inspection_id} lacks traceable identities"
            )
            resolved.append(row)
            continue
        if row.configuration_identity and configuration != row.configuration_identity:
            issues.append(
                f"review mapping for {row.inspection_id} changes known configuration identity"
            )
            resolved.append(row)
            continue
        if row.result_identity and result_identity != row.result_identity:
            issues.append(
                f"review mapping for {row.inspection_id} changes known result identity"
            )
            resolved.append(row)
            continue
        if row.inspection_id.startswith("panel:"):
            required_panel_scope = (
                "panel_symbol:",
                "qualification_track:",
                "qualification_policy_id:",
            )
            mapped_sources = set(row.source_identities).union(sources)
            if any(
                not any(value.startswith(prefix) for value in mapped_sources)
                for prefix in required_panel_scope
            ):
                issues.append(
                    f"review mapping for {row.inspection_id} lacks symbol, qualification track, or policy scope"
                )
                resolved.append(row)
                continue
        sources = sorted(set(row.source_identities).union(sources))
        resolved.append(
            PerformanceInspection(
                inspection_id=row.inspection_id,
                configuration_identity=configuration,
                research_job_id=row.research_job_id,
                result_identity=result_identity,
                state="inspected",
                source_identities=tuple(sources),
            )
        )
    manual_rows: list[PerformanceInspection] = []
    for item in manual:
        row = _manual_record(item)
        if row is None:
            issues.append(
                "manual inspection requires explicit record, configuration, result, and source identities"
            )
        else:
            if row.inspection_id in set(discovered_ids) or any(
                x.inspection_id == row.inspection_id for x in manual_rows
            ):
                issues.append(
                    "manual inspection identities must be unique and separate from discovered records"
                )
            else:
                manual_rows.append(row)
    reviewed_manual_ids = manifest.get("reviewed_manual_inspection_ids")
    actual_manual_ids = sorted(row.inspection_id for row in manual_rows)
    if (
        not isinstance(reviewed_manual_ids, list)
        or any(not isinstance(value, str) for value in reviewed_manual_ids)
        or len(set(reviewed_manual_ids)) != len(reviewed_manual_ids)
        or sorted(reviewed_manual_ids) != actual_manual_ids
    ):
        issues.append(
            "review manifest must preserve its complete manual inspection identity list"
        )
    manual_identity = _digest(
        {
            "reviewer": reviewer,
            "reviewed_at": reviewed_at,
            "records": [_record_wire(row) for row in manual_rows],
        }
    )
    final_records = tuple(
        sorted((*resolved, *manual_rows), key=lambda row: row.inspection_id)
    )
    return (
        final_records,
        reviewer if isinstance(reviewer, str) else None,
        reviewed_at if isinstance(reviewed_at, str) else None,
        manual_identity,
        tuple(issues),
    )


def _benchmark_records(artifacts, jobs):
    records = []
    for artifact in artifacts:
        if _field(artifact, "status") not in {"COMPLETED", "HISTORICAL", "UNVERIFIED"}:
            continue
        identity = _field(artifact, "identity")
        request = _field(artifact, "request")
        records.append(
            _record_from_fields(
                "benchmark",
                _field(artifact, "artifact_id"),
                _field(identity, "configuration"),
                _field(artifact, "artifact_id"),
                {
                    "dataset": _field(identity, "dataset"),
                    "range": _field(identity, "range"),
                    "engine": _field(identity, "engine"),
                    "build": _field(identity, "build"),
                    "project": _field(request, "project_id"),
                },
            )
        )
    # Benchmark jobs without a durable artifact still appear in the source token;
    # only a terminal job with attached result evidence becomes an inspection.
    for job in jobs:
        if _field(job, "status") != "COMPLETED" or _field(job, "artifact") is not None:
            continue
        identity = _field(job, "identity")
        records.append(
            _record_from_fields(
                "benchmark-job",
                _field(job, "id"),
                _field(identity, "configuration"),
                _field(job, "id"),
                {"dataset": _field(identity, "dataset"), "job": _field(job, "id")},
            )
        )
    return records


def _completed_result_records(prefix, jobs):
    records = []
    for job in jobs:
        if _field(job, "status") != "COMPLETED":
            continue
        identity = _field(job, "identity")
        request = _field(job, "request")
        config = _first(
            _field(identity, "configuration"),
            _field(identity, "candidate_configuration_identity"),
            _field(request, "configuration_identity"),
        )
        dataset = _first(
            _field(identity, "dataset"), _field(request, "dataset_identity")
        )
        source_range = _first(
            _field(identity, "range"), _field(request, "range_identity")
        )
        result_id = _first(
            _field(job, "result_id"), _field(job, "artifact_id"), _field(job, "id")
        )
        records.append(
            _record_from_fields(
                prefix,
                _field(job, "id"),
                config,
                result_id,
                {
                    "dataset": dataset,
                    "range": source_range,
                    "job": _field(job, "id"),
                    "request": _field(identity, "request"),
                    "code": _field(identity, "code"),
                },
            )
        )
    return records


def _panel_records(jobs):
    output = []
    for index, job in enumerate(jobs):
        job_id = _field(job, "id")
        status = _field(job, "status")
        request = _field(job, "request")
        binding = _field(request, "candidate_binding")
        result = _field(job, "result")
        panel = _field(result, "panel")
        symbol_results = _field(panel, "symbol_results")
        track = _field(request, "qualification_track")
        policy_id = _field(request, "qualification_policy_id")
        candidate_configuration = _field(
            binding, "candidate_configuration_identity"
        )
        result_id = _first(
            _field(_field(result, "identity"), "artifact_id"),
            _field(job, "result_id"),
            _field(job, "artifact_id"),
        )
        common_sources = {
            "dataset": _field(binding, "dataset_identity"),
            "range": _field(binding, "range_identity"),
            "execution": _field(binding, "panel_execution_identity"),
            "job": job_id,
            "artifact": result_id,
            "qualification_track": track,
            "qualification_policy_id": policy_id,
        }
        symbols = []
        malformed = (
            status != "COMPLETED"
            or binding is None
            or not isinstance(candidate_configuration, str)
            or not candidate_configuration.strip()
            or not isinstance(result_id, str)
            or not result_id.strip()
            or not isinstance(track, str)
            or not track.strip()
            or not isinstance(policy_id, str)
            or not policy_id.strip()
            or not isinstance(symbol_results, (list, tuple))
            or not symbol_results
        )
        if isinstance(symbol_results, (list, tuple)):
            for item in symbol_results:
                symbol = _field(item, "symbol")
                if not isinstance(symbol, str) or not symbol.strip():
                    malformed = True
                    continue
                symbols.append(symbol.strip().upper())
        if len(set(symbols)) != len(symbols):
            malformed = True

        if malformed:
            # Keep even unbound, failed, or malformed panel jobs visible. A
            # reviewer may resolve their lineage, but the machine must not
            # silently treat a potentially inspected job as absent.
            output.append(
                PerformanceInspection(
                    inspection_id=f"panel:{job_id or f'row-{index}'}:unknown",
                    configuration_identity=(
                        candidate_configuration
                        if isinstance(candidate_configuration, str)
                        and candidate_configuration.strip()
                        else None
                    ),
                    research_job_id=str(job_id) if job_id else None,
                    result_identity=(
                        str(result_id)
                        if isinstance(result_id, str) and result_id.strip()
                        else None
                    ),
                    state="unknown",
                    lineage_state="unknown",
                    source_identities=tuple(
                        sorted(
                            f"{name}:{value}"
                            for name, value in common_sources.items()
                            if isinstance(value, str) and value.strip()
                        )
                    ),
                    unknown_reason=(
                        "panel job is incomplete or lacks a complete candidate, "
                        "symbol, qualification track, or policy identity"
                    ),
                )
            )
            continue

        for symbol in sorted(symbols):
            sources = {**common_sources, "panel_symbol": symbol}
            # Result identity is observation-scoped, so two symbols from the
            # same Ticket 17 artifact remain distinct in persisted snapshots.
            scoped_result_id = _digest(
                {
                    "artifact": result_id,
                    "symbol": symbol,
                    "qualification_track": track,
                    "qualification_policy_id": policy_id,
                }
            )
            output.append(
                _record_from_fields(
                    "panel",
                    f"{job_id}:{symbol}:{track}:{policy_id}",
                    candidate_configuration,
                    scoped_result_id,
                    sources,
                )
            )
    return output


def _ticket16_records(jobs):
    output = []
    for job in jobs:
        if _field(job, "status") != "COMPLETED":
            continue
        request = _field(job, "request")
        output.append(
            _record_from_fields(
                "ticket16",
                _field(job, "id"),
                _field(request, "candidate_configuration_identity"),
                _first(_field(job, "artifact_id"), _field(request, "result_id")),
                {
                    "dataset": _field(request, "source_dataset_identity"),
                    "range": _field(request, "source_range_identity"),
                    "family": _field(request, "search_family_identity"),
                    "job": _field(request, "search_job_id"),
                },
            )
        )
    return output


def _legacy_records(jobs):
    output = []
    for job in jobs:
        if _field(job, "status") != "COMPLETED" or _field(job, "result") is None:
            continue
        identity = _field(job, "identity")
        request = _field(job, "request")
        spec = _field(request, "spec")
        output.append(
            _record_from_fields(
                "legacy",
                _field(job, "id"),
                _field(identity, "configuration"),
                _first(_field(identity, "job"), _field(job, "id")),
                {
                    "dataset": _first(
                        _field(identity, "dataset"), _field(spec, "dataset_identity")
                    ),
                    "range": _field(spec, "range_identity"),
                    "engine": _field(identity, "code"),
                },
            )
        )
    return output


def _candidate_decision_records(decisions, known_pairs=()):
    output = []
    for decision in decisions:
        decision_id = _field(decision, "id")
        candidates = _field(decision, "candidates") or []
        for index, candidate in enumerate(candidates):
            config = _field(candidate, "configuration_identity")
            reference = _field(candidate, "candidate")
            result_id = _field(reference, "result_id")
            job_id = _field(reference, "job_id")
            ordinal = _field(reference, "candidate_ordinal")
            evidence = _field(candidate, "evidence_identities") or {}
            if (config, result_id) in known_pairs:
                continue
            sources = (
                {f"evidence:{key}": value for key, value in evidence.items()}
                if isinstance(evidence, Mapping)
                else {}
            )
            sources.update({"decision": decision_id, "job": job_id})
            output.append(
                _record_from_fields(
                    "candidate-selection",
                    f"{decision_id}:{job_id}:{ordinal if ordinal is not None else index}",
                    config,
                    result_id,
                    sources,
                )
            )
    return output


def _record_from_fields(prefix, record_id, configuration, result_id, sources):
    inspection_id = (
        f"{prefix}:{record_id}" if record_id else f"{prefix}:identity-unavailable"
    )
    lineage = tuple(
        sorted(
            f"{name}:{value}"
            for name, value in sources.items()
            if isinstance(value, str) and value.strip()
        )
    )
    has_source_lineage = any(
        item.startswith(("dataset:", "range:", "execution:", "evidence:"))
        for item in lineage
    )
    missing = []
    if not isinstance(configuration, str) or not configuration.strip():
        missing.append("configuration identity is unavailable")
    if not isinstance(result_id, str) or not result_id.strip():
        missing.append("result identity is unavailable")
    if not has_source_lineage:
        missing.append("source lineage identity is unavailable")
    return PerformanceInspection(
        inspection_id=inspection_id,
        configuration_identity=configuration
        if isinstance(configuration, str) and configuration.strip()
        else None,
        research_job_id=str(record_id) if record_id else None,
        result_identity=result_id
        if isinstance(result_id, str) and result_id.strip()
        else None,
        state="inspected" if not missing else "unknown",
        lineage_state="known" if has_source_lineage else "unknown",
        source_identities=lineage,
        unknown_reason="; ".join(missing) if missing else None,
    )


def _manual_record(value):
    if not isinstance(value, Mapping):
        return None
    inspection_id = value.get("inspection_id")
    configuration_identity = value.get("configuration_identity")
    result_identity = value.get("result_identity")
    source_identities = value.get("source_identities")
    if not isinstance(inspection_id, str) or not inspection_id.strip():
        return None
    if (
        not isinstance(configuration_identity, str)
        or not configuration_identity.strip()
    ):
        return None
    if not isinstance(result_identity, str) or not result_identity.strip():
        return None
    if not isinstance(source_identities, list) or not source_identities:
        return None
    if any(not isinstance(item, str) or not item.strip() for item in source_identities):
        return None
    return PerformanceInspection(
        inspection_id=inspection_id,
        configuration_identity=configuration_identity,
        research_job_id=value.get("research_job_id"),
        result_identity=result_identity,
        state="inspected",
        source_identities=tuple(source_identities),
    )


def _list_source(store, name, argument, errors):
    projected = _sqlite_inventory_source(store, name, errors)
    if projected is not None:
        return projected
    reader = getattr(store, name, None)
    if not callable(reader):
        errors.append(f"durable source adapter {name} is unavailable")
        return []
    try:
        return (
            list(reader(argument))
            if argument is not None or name == "list_research_search_job_summaries"
            else list(reader())
        )
    except TypeError:
        try:
            return list(reader())
        except Exception:
            errors.append(
                f"durable source adapter {name} could not enumerate its inventory"
            )
            return []
    except Exception:
        errors.append(
            f"durable source adapter {name} could not enumerate its inventory"
        )
        return []


_SQL_ADAPTERS = {
    "list_benchmark_artifacts": ("studio_research_benchmark_artifacts", "artifact_id"),
    "list_benchmark_jobs": ("studio_research_benchmark_jobs", "job_id"),
    "list_experiments_job_summaries": ("studio_experiments_jobs", "job_id"),
    "list_gridlab_run_job_summaries": ("studio_gridlab_run_jobs", "job_id"),
    "list_panel_robustness_jobs": ("studio_panel_robustness_jobs", "job_id"),
    "list_ticket16_candidate_evidence_jobs": (
        "studio_ticket16_candidate_evidence_jobs",
        "job_id",
    ),
    "list_jobs": ("studio_research_jobs", "job_id"),
}
_PAYLOAD_METADATA_PATHS = (
    ("identity.configuration", "$.identity.configuration"),
    ("identity.configuration_identity", "$.identity.configuration_identity"),
    ("identity.dataset", "$.identity.dataset"),
    ("identity.range", "$.identity.range"),
    ("identity.engine", "$.identity.engine"),
    ("identity.build", "$.identity.build"),
    ("identity.job", "$.identity.job"),
    ("identity.code", "$.identity.code"),
    ("request.project_id", "$.request.project_id"),
    ("request.configuration_identity", "$.request.configuration_identity"),
    (
        "request.candidate_configuration_identity",
        "$.request.candidate_configuration_identity",
    ),
    ("request.dataset_identity", "$.request.dataset_identity"),
    ("request.range_identity", "$.request.range_identity"),
    ("request.source_dataset_identity", "$.request.source_dataset_identity"),
    ("request.source_range_identity", "$.request.source_range_identity"),
    ("request.search_family_identity", "$.request.search_family_identity"),
    ("request.search_job_id", "$.request.search_job_id"),
    ("request.result_id", "$.request.result_id"),
    ("request.artifact_id", "$.request.artifact_id"),
    ("request.spec.dataset_identity", "$.request.spec.dataset_identity"),
    ("request.spec.range_identity", "$.request.spec.range_identity"),
    (
        "request.candidate_binding.candidate_configuration_identity",
        "$.request.candidate_binding.candidate_configuration_identity",
    ),
    ("request.candidate_binding.result_id", "$.request.candidate_binding.result_id"),
    (
        "request.candidate_binding.dataset_identity",
        "$.request.candidate_binding.dataset_identity",
    ),
    (
        "request.candidate_binding.range_identity",
        "$.request.candidate_binding.range_identity",
    ),
    (
        "request.candidate_binding.panel_execution_identity",
        "$.request.candidate_binding.panel_execution_identity",
    ),
    ("identity.result_id", "$.identity.result_id"),
    ("identity.artifact_id", "$.identity.artifact_id"),
)


def _sqlite_inventory_source(store, name, errors):
    connection = getattr(store, "_connection", None)
    adapter = _SQL_ADAPTERS.get(name)
    if connection is None or adapter is None:
        return None
    table, id_column = adapter
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return None
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        payload_col = "payload_json" if "payload_json" in columns else None
        select = [f"{id_column} AS row_id"]
        for field in (
            "status",
            "updated_at",
            "created_at",
            "project_id",
            "result_id",
            "artifact_id",
        ):
            if field in columns:
                select.append(f"{field} AS {field}")
            elif payload_col and field in {"status", "result_id", "artifact_id"}:
                select.append(f"json_extract({payload_col}, '$.{field}') AS {field}")
        if payload_col:
            for index, (_, path) in enumerate(_PAYLOAD_METADATA_PATHS):
                select.append(f"json_extract({payload_col}, '{path}') AS p{index}")
            if name == "list_jobs":
                select.append(f"json_type({payload_col}, '$.result') AS has_result")
        rows = connection.execute(
            f"SELECT {', '.join(select)} FROM {table} ORDER BY {id_column} LIMIT ?",
            (MAX_INVENTORY_ROWS + 1,),
        ).fetchall()
        if len(rows) > MAX_INVENTORY_ROWS:
            errors.append(
                f"{name} exceeded the {MAX_INVENTORY_ROWS} row inspection budget"
            )
            return []
        cursor = connection.execute(f"SELECT {', '.join(select)} FROM {table} LIMIT 0")
        names = [item[0] for item in cursor.description]
        output = []
        for values in rows:
            raw = dict(zip(names, values))
            record = {
                key: raw[key]
                for key in (
                    "row_id",
                    "status",
                    "updated_at",
                    "created_at",
                    "project_id",
                    "result_id",
                    "artifact_id",
                )
                if raw.get(key) is not None
            }
            record["id"] = record.pop("row_id", None)
            identity: dict[str, Any] = {}
            request: dict[str, Any] = {}
            for index, (field, _) in enumerate(_PAYLOAD_METADATA_PATHS):
                value = raw.get(f"p{index}")
                if value is None:
                    continue
                section, _, key = field.partition(".")
                target = identity if section == "identity" else request
                parts = key.split(".")
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                target[parts[-1]] = value
            if identity:
                record["identity"] = identity
            if request:
                record["request"] = request
            if name == "list_jobs":
                record["result"] = True if raw.get("has_result") == "object" else None
            output.append(record)
        return output
    except Exception:
        errors.append(f"{name} result-free metadata projection is unavailable")
        return []


def _source_metadata(rows):
    """Project stable identity/status metadata; exclude economic result payloads."""
    fields = (
        "id",
        "job_id",
        "artifact_id",
        "status",
        "updated_at",
        "created_at",
        "project_id",
        "result_id",
        "identity",
        "request",
        "candidate_binding",
        "content_digest",
        "revision",
        "configuration_identity",
        "source_identities",
        "candidates",
        "candidate",
        "evidence_identities",
        "ordinal",
        "execution_state",
        "execution_identity",
        "artifact_digest",
        "reused_from_job_id",
        "reused_from_trial_ordinal",
        "planned_trials",
    )
    projected = []
    for row in rows:
        item = {}
        for name in fields:
            value = _field(row, name)
            if value is not None:
                if name in {"identity", "request", "candidate_binding"}:
                    item[name] = _identity_metadata(value, name)
                elif name == "candidates":
                    item[name] = _candidate_metadata(value)
                elif name == "evidence_identities":
                    item[name] = _string_mapping(value)
                elif isinstance(value, (str, int, float, bool)):
                    item[name] = value
        projected.append(item)
    return projected


def _identity_metadata(value, section):
    keys = {
        "identity": (
            "configuration",
            "configuration_identity",
            "candidate_configuration_identity",
            "dataset",
            "dataset_identity",
            "range",
            "range_identity",
            "engine",
            "build",
            "code",
            "project",
            "project_id",
            "request",
            "family",
            "search_family_identity",
            "source_dataset_identity",
            "source_range_identity",
            "search_job_id",
            "job_id",
            "result_id",
            "artifact_id",
            "revision",
            "content_digest",
        ),
        "request": (
            "project_id",
            "configuration_identity",
            "candidate_configuration_identity",
            "dataset_identity",
            "range_identity",
            "source_dataset_identity",
            "source_range_identity",
            "search_family_identity",
            "search_job_id",
            "result_id",
            "artifact_id",
            "revision",
            "content_digest",
        ),
        "candidate_binding": (
            "candidate_configuration_identity",
            "result_id",
            "dataset_identity",
            "range_identity",
            "panel_execution_identity",
            "job_id",
        ),
    }[section]
    output: dict[str, Any] = {}
    for key in keys:
        child = _field(value, key)
        if isinstance(child, str) or type(child) is int:
            output[key] = child
    spec = _field(value, "spec") if section == "request" else None
    if spec is not None:
        output["spec"] = {
            key: child
            for key in (
                "dataset_identity",
                "range_identity",
                "source_dataset_identity",
                "source_range_identity",
                "configuration_identity",
            )
            if isinstance((child := _field(spec, key)), str)
        }
    return output


def _candidate_metadata(candidates):
    result: list[dict[str, Any]] = []
    if not isinstance(candidates, (list, tuple)):
        return result
    for candidate in candidates:
        reference = _field(candidate, "candidate")
        evidence = _string_mapping(_field(candidate, "evidence_identities"))
        result.append(
            {
                "configuration_identity": _field(candidate, "configuration_identity"),
                "candidate": {
                    key: _field(reference, key)
                    for key in ("result_id", "job_id", "candidate_ordinal")
                },
                "evidence_identities": evidence,
            }
        )
    return result


def _string_mapping(value):
    if not isinstance(value, Mapping):
        return {}
    allowed = (
        "search",
        "panel",
        "ticket16",
        "benchmark",
        "dataset",
        "range",
        "result",
        "artifact",
    )
    return {
        str(key): item
        for key, item in value.items()
        if str(key) in allowed and isinstance(item, str)
    }


def _search_metadata_source(
    store: Any, errors: list[str], project_id: str | None = None
) -> list[dict[str, Any]]:
    """Use result-free SQLite JSON projection when the durable connection exists."""
    connection = getattr(store, "_connection", None)
    if connection is None:
        rows = _list_source(
            store, "list_research_search_job_summaries", project_id, errors
        )
        return rows
    try:
        table_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_research_search_jobs'"
        ).fetchone()
        summary_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_research_search_job_summaries'"
        ).fetchone()
        if not table_exists or not summary_exists:
            rows = _list_source(
                store, "list_research_search_job_summaries", project_id, errors
            )
            return rows
        missing = connection.execute(
            "SELECT COUNT(*) FROM studio_research_search_jobs AS m "
            "LEFT JOIN studio_research_search_job_summaries AS s ON m.job_id=s.job_id "
            "WHERE s.job_id IS NULL"
        ).fetchone()[0]
        if missing:
            errors.append(
                "Search summary migration is pending; inventory did not read result payloads"
            )
            return []
        normalized_trials = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='studio_research_search_job_trials'"
        ).fetchone()
        lifecycle_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='studio_research_search_job_lifecycle'"
        ).fetchone()
        if normalized_trials:
            lifecycle_join = (
                "LEFT JOIN studio_research_search_job_lifecycle AS l "
                "ON l.job_id = m.job_id"
                if lifecycle_exists
                else ""
            )
            planned_count = (
                "COALESCE(l.planned_trials, "
                "json_extract(s.summary_json, '$.planned_trials'), 0)"
                if lifecycle_exists
                else "COALESCE(json_extract(s.summary_json, '$.planned_trials'), 0)"
            )
            expected_count = (
                "COALESCE(json_extract(s.summary_json, "
                "'$._normalized_trial_count'), "
                "CASE WHEN COALESCE(json_array_length(s.summary_json, '$.trials'), 0) > 0 "
                "THEN json_array_length(s.summary_json, '$.trials') "
                f"ELSE MAX({planned_count}, "
                "COALESCE(json_extract(s.summary_json, "
                "'$.preview.generated_trial_count'), 0)) END)"
            )
            incomplete = connection.execute(
                f"""SELECT m.job_id
                    FROM studio_research_search_jobs AS m
                    JOIN studio_research_search_job_summaries AS s
                      ON s.job_id = m.job_id
                    {lifecycle_join}
                    LEFT JOIN studio_research_search_job_trials AS n
                      ON n.job_id = m.job_id
                    WHERE (? IS NULL OR m.project_id = ?)
                    GROUP BY m.job_id
                    HAVING (
                        COUNT(n.trial_ordinal) > 0
                        AND (
                            COUNT(n.trial_ordinal) <> ({expected_count})
                            OR MIN(n.trial_ordinal) <> 0
                            OR MAX(n.trial_ordinal) <> ({expected_count}) - 1
                        )
                    ) OR (
                        COUNT(n.trial_ordinal) = 0
                        AND COALESCE(json_array_length(s.summary_json, '$.trials'), 0) = 0
                        AND ({expected_count}) > 0
                    )
                    LIMIT 1""",
                (project_id, project_id),
            ).fetchone()
            if incomplete is not None:
                errors.append(
                    f"Search normalized trial ledger is incomplete for job {incomplete[0]}"
                )
                return []
            status_projection = (
                "COALESCE(l.status, json_extract(s.summary_json, '$.status'))"
                if lifecycle_exists
                else "json_extract(s.summary_json, '$.status')"
            )
            planned_projection = (
                "COALESCE(l.planned_trials, "
                "json_extract(s.summary_json, '$.planned_trials'))"
                if lifecycle_exists
                else "json_extract(s.summary_json, '$.planned_trials')"
            )
            rows = connection.execute(
                f"""WITH trial_rows AS (
                       SELECT job_id, trial_json AS value
                       FROM studio_research_search_job_trials
                       UNION ALL
                       SELECT s.job_id, t.value
                       FROM studio_research_search_job_summaries AS s
                       JOIN json_each(s.summary_json, '$.trials') AS t
                       WHERE NOT EXISTS (
                           SELECT 1 FROM studio_research_search_job_trials AS n
                           WHERE n.job_id = s.job_id
                       )
                   )
                   SELECT m.job_id, m.project_id,
                          {status_projection}, {planned_projection},
                          json_extract(s.summary_json, '$.identity'),
                          json_extract(s.summary_json, '$.preview.family_identity'),
                          json_extract(t.value, '$.ordinal'),
                          json_extract(t.value, '$.status'),
                          json_extract(t.value, '$.execution_state'),
                          json_extract(t.value, '$.configuration_identity'),
                          json_extract(t.value, '$.result_id'),
                          json_extract(t.value, '$.artifact_id'),
                          json_extract(t.value, '$.execution_identity'),
                          json_extract(t.value, '$.artifact_digest'),
                          json_extract(t.value, '$.reused_from_job_id'),
                          json_extract(t.value, '$.reused_from_trial_ordinal')
                   FROM studio_research_search_jobs AS m
                   JOIN studio_research_search_job_summaries AS s
                     ON m.job_id=s.job_id
                   {lifecycle_join}
                   LEFT JOIN trial_rows AS t ON t.job_id=m.job_id
                   WHERE (? IS NULL OR m.project_id = ?)
                   ORDER BY m.job_id, json_extract(t.value, '$.ordinal')
                   LIMIT ?""",
                (project_id, project_id, MAX_INVENTORY_ROWS + 1),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT m.job_id, m.project_id,
                          json_extract(s.summary_json, '$.status'),
                          json_extract(s.summary_json, '$.planned_trials'),
                          json_extract(s.summary_json, '$.identity'),
                          json_extract(s.summary_json, '$.preview.family_identity'),
                          json_extract(t.value, '$.ordinal'),
                          json_extract(t.value, '$.status'),
                          json_extract(t.value, '$.execution_state'),
                          json_extract(t.value, '$.configuration_identity'),
                          json_extract(t.value, '$.result_id'),
                          json_extract(t.value, '$.artifact_id'),
                          json_extract(t.value, '$.execution_identity'),
                          json_extract(t.value, '$.artifact_digest'),
                          json_extract(t.value, '$.reused_from_job_id'),
                          json_extract(t.value, '$.reused_from_trial_ordinal')
                   FROM studio_research_search_jobs AS m
                   JOIN studio_research_search_job_summaries AS s ON m.job_id=s.job_id
                   LEFT JOIN json_each(s.summary_json, '$.trials') AS t
                   WHERE (? IS NULL OR m.project_id = ?)
                   ORDER BY m.job_id, json_extract(t.value, '$.ordinal')
                   LIMIT ?""",
                (project_id, project_id, MAX_INVENTORY_ROWS + 1),
            ).fetchall()
        if len(rows) > MAX_INVENTORY_ROWS:
            errors.append(
                f"Search metadata exceeded the {MAX_INVENTORY_ROWS} row inspection budget"
            )
            return []
        grouped: dict[str, dict[str, Any]] = {}
        for values in rows:
            (
                job_id,
                project_id,
                status,
                planned,
                identity_json,
                family_identity,
                ordinal,
                trial_status,
                execution_state,
                configuration_identity,
                result_id,
                artifact_id,
                execution_identity,
                artifact_digest,
                reused_from,
                reused_ordinal,
            ) = values
            if not isinstance(job_id, str) or not job_id:
                errors.append("Search metadata row has no job identity")
                continue
            job = grouped.setdefault(
                job_id,
                {
                    "id": job_id,
                    "project_id": project_id,
                    "status": status,
                    "planned_trials": planned,
                    "identity": json.loads(identity_json)
                    if isinstance(identity_json, str)
                    else identity_json,
                    "family_identity": family_identity,
                    "trials": [],
                },
            )
            if ordinal is not None:
                job["trials"].append(
                    {
                        "ordinal": ordinal,
                        "status": trial_status,
                        "execution_state": execution_state,
                        "configuration_identity": configuration_identity,
                        "result_id": result_id,
                        "artifact_id": artifact_id,
                        "execution_identity": execution_identity,
                        "artifact_digest": artifact_digest,
                        "reused_from_job_id": reused_from,
                        "reused_from_trial_ordinal": reused_ordinal,
                    }
                )
        return list(grouped.values())
    except Exception:
        errors.append("Search result-free metadata projection is unavailable")
        return []


def list_search_inspection_metadata(
    store: Any, project_id: str | None = None
) -> list[dict[str, Any]]:
    """Return bounded, result-free Search inspection rows for resolver callers."""
    errors: list[str] = []
    rows = _search_metadata_source(store, errors, project_id)
    if errors:
        raise RuntimeError("; ".join(errors))
    return rows


def validate_exposure_scope(
    store: Any, project_id: str, family_identity: str
) -> tuple[bool, str | None]:
    """Check CLI scope against an existing project and its backend Search family."""
    connection = getattr(store, "_connection", None)
    if connection is not None:
        try:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_research_projects'"
            ).fetchone()
            exists = (
                connection.execute(
                    "SELECT 1 FROM studio_research_projects WHERE project_id=? LIMIT 1",
                    (project_id,),
                ).fetchone()
                if table
                else None
            )
        except Exception:
            return False, "project metadata could not be verified"
    else:
        projects = _list_source(store, "list_projects", None, [])
        exists = any(_field(row, "id") == project_id for row in projects)
    if not exists:
        return False, "project does not exist in the Studio store"
    try:
        jobs = list_search_inspection_metadata(store, project_id)
    except Exception:
        return False, "project Search family metadata could not be verified"
    families = {
        _first(
            _field(job, "family_identity"),
            _field(_field(job, "preview"), "family_identity"),
        )
        for job in jobs
    }
    if family_identity not in families:
        return False, "family identity is not declared by this project's Search history"
    return True, None


def _field(value, name):
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _first(*values):
    return next(
        (value for value in values if isinstance(value, str) and value.strip()), None
    )


def _wire(value):
    if hasattr(value, "model_dump"):
        return _wire(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {
            str(key): _wire(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _record_wire(row):
    return {
        "inspection_id": row.inspection_id,
        "configuration_identity": row.configuration_identity,
        "research_job_id": row.research_job_id,
        "result_identity": row.result_identity,
        "state": row.state,
        "lineage_state": row.lineage_state,
        "source_identities": row.source_identities,
        "unknown_reason": row.unknown_reason,
    }


def _record_identity(records):
    return _inspection_content_identity(tuple(records))


def _digest(value):
    return hashlib.sha256(
        json.dumps(_wire(value), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
