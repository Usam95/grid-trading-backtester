"""Immutable metadata model for cross-research performance inspection exposure.

This module deliberately does not resolve or declare the historical inventory.
Its snapshots are incomplete unless a future trusted backend resolver has
established the full scope. A Search job's local trial list is not that proof.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Literal, Protocol


InspectionState = Literal["inspected", "not_inspected", "unknown"]
LineageState = Literal["known", "unknown"]


@dataclass(frozen=True, slots=True)
class PerformanceInspection:
    """One metadata-only record about a configuration's performance exposure."""

    inspection_id: str
    configuration_identity: str | None
    research_job_id: str | None
    result_identity: str | None
    state: InspectionState
    lineage_state: LineageState = "known"
    source_identities: tuple[str, ...] = ()
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        # Normalize mutable inputs before freezing so callers cannot mutate a
        # record indirectly by retaining a list passed as source_identities.
        object.__setattr__(self, "source_identities", tuple(self.source_identities))
        if not self.inspection_id.strip():
            raise ValueError("performance inspection requires an identity")
        if self.state not in {"inspected", "not_inspected", "unknown"}:
            raise ValueError("performance inspection state is invalid")
        if self.lineage_state not in {"known", "unknown"}:
            raise ValueError("performance inspection lineage state is invalid")
        if self.state == "inspected" and not self.result_identity:
            raise ValueError("inspected performance record requires a result identity")
        if self.state == "inspected" and not self.configuration_identity:
            raise ValueError("inspected performance record requires a configuration identity")
        if self.state == "inspected" and self.lineage_state == "known" and not self.source_identities:
            raise ValueError("inspected performance record requires source lineage identities")
        if self.lineage_state == "unknown" and not self.unknown_reason:
            raise ValueError("unknown performance lineage requires a reason")


@dataclass(frozen=True, slots=True)
class PerformanceExposureLedger:
    """Deterministic immutable snapshot of known and unknown inspection records.

    ``complete`` intentionally defaults to false. Setting it true is reserved
    for a backend resolver that has proven the inventory scope; this value
    object itself does not confer that authority.
    """

    records: tuple[PerformanceInspection, ...]
    scope_identity: str | None = None
    # Completeness is not caller supplied in this value object. A future
    # backend resolver must attach its own authority proof before DSR can use
    # a snapshot as a complete family count.
    complete: bool = field(default=False, init=False)
    unknown_reasons: tuple[str, ...] = ()
    snapshot_identity: str = ""

    def __post_init__(self) -> None:
        records = tuple(sorted(tuple(self.records), key=lambda row: row.inspection_id))
        reasons = tuple(sorted(set(self.unknown_reasons)))
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "unknown_reasons", reasons)
        digest_payload = {
            "scope_identity": self.scope_identity,
            "complete": self.complete,
            "unknown_reasons": reasons,
            "records": [
                {
                    "inspection_id": row.inspection_id,
                    "configuration_identity": row.configuration_identity,
                    "research_job_id": row.research_job_id,
                    "result_identity": row.result_identity,
                    "state": row.state,
                    "lineage_state": row.lineage_state,
                    "source_identities": row.source_identities,
                    "unknown_reason": row.unknown_reason,
                }
                for row in records
            ],
        }
        digest = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if self.snapshot_identity and self.snapshot_identity != digest:
            raise ValueError("exposure snapshot identity does not match its contents")
        object.__setattr__(self, "snapshot_identity", digest)

    @property
    def inspected_configuration_count(self) -> int:
        """Known unique configurations with a recorded inspected result.

        This count is descriptive even for an incomplete ledger and must not be
        used as a complete-family DSR trial count unless ``complete`` is true.
        """
        return len({
            row.configuration_identity
            for row in self.records
            if row.state == "inspected"
            and row.lineage_state == "known"
            and row.configuration_identity
        })

    @property
    def is_usable_for_complete_dsr(self) -> bool:
        return self.complete and not self.unknown_reasons


def build_performance_exposure_ledger(
    records: tuple[PerformanceInspection, ...] | list[PerformanceInspection],
    *,
    scope_identity: str | None = None,
    unknown_reasons: tuple[str, ...] | list[str] = (),
) -> PerformanceExposureLedger:
    """Build a canonical immutable snapshot; default scope is always incomplete."""
    materialized = tuple(records)
    if len({record.inspection_id for record in materialized}) != len(materialized):
        raise ValueError("performance exposure ledger contains duplicate inspection identities")
    derived_reasons = list(unknown_reasons)
    if scope_identity is None:
        derived_reasons.append("authoritative cross-research inventory scope is unresolved")
    if any(record.state == "unknown" for record in materialized):
        derived_reasons.append("legacy or unresolved performance inspection history exists")
    if any(record.lineage_state == "unknown" for record in materialized):
        derived_reasons.append("one or more performance records have unknown source lineage")
    return PerformanceExposureLedger(
        records=materialized,
        scope_identity=scope_identity,
        unknown_reasons=tuple(derived_reasons),
    )


class _ProjectSearchHistory(Protocol):
    def list_research_search_job_summaries(self, project_id: str) -> list[Any]: ...


def resolve_project_search_performance_exposure(
    store: _ProjectSearchHistory,
    project_id: str,
) -> PerformanceExposureLedger:
    """Resolve metadata for known Search inspections in one durable project.

    This is deliberately not a complete cross-research resolver: the current
    durable store does not enumerate every historical research surface or
    legacy selection source. The result therefore always remains incomplete,
    even when every Search row is readable.
    """
    if not isinstance(project_id, str) or not project_id.strip():
        return build_performance_exposure_ledger(
            (), unknown_reasons=("project identity is unavailable",)
        )

    scope = f"project-search-history/v1:{project_id}"
    try:
        jobs = store.list_research_search_job_summaries(project_id)
    except Exception:
        return build_performance_exposure_ledger(
            (),
            scope_identity=scope,
            unknown_reasons=("durable project Search history could not be enumerated",),
        )

    records: list[PerformanceInspection] = []
    unknown_reasons = [
        "non-Search and legacy performance-selection history is not enumerated"
    ]
    seen_job_ids: set[str] = set()
    for job in jobs:
        job_id = _history_value(job, "id")
        if not isinstance(job_id, str) or not job_id:
            unknown_reasons.append("project Search history contains a job without identity")
            continue
        if job_id in seen_job_ids:
            unknown_reasons.append(f"project Search history contains duplicate job identity {job_id}")
            continue
        seen_job_ids.add(job_id)
        status = _history_value(job, "status")
        if status != "COMPLETED":
            unknown_reasons.append(f"Search job {job_id} is not terminal-complete")

        trials = _history_value(job, "trials")
        if not isinstance(trials, (list, tuple)):
            unknown_reasons.append(f"Search job {job_id} has no readable trial ledger")
            continue

        ordinal_counts: dict[int, int] = {}
        for trial in trials:
            ordinal = _history_value(trial, "ordinal")
            if type(ordinal) is not int:
                unknown_reasons.append(f"Search job {job_id} has a trial without ordinal identity")
                continue
            ordinal_counts[ordinal] = ordinal_counts.get(ordinal, 0) + 1
        duplicate_ordinals = {
            ordinal for ordinal, count in ordinal_counts.items() if count > 1
        }
        if duplicate_ordinals:
            unknown_reasons.append(f"Search job {job_id} contains duplicate trial ordinals")

        for trial in trials:
            ordinal = _history_value(trial, "ordinal")
            if type(ordinal) is not int or ordinal in duplicate_ordinals:
                continue
            execution_state = _history_value(trial, "execution_state")
            result_identity = (
                _history_value(trial, "result_id")
                or _history_value(trial, "artifact_id")
            )
            inspected = (
                status == "COMPLETED"
                and _history_value(trial, "status") == "COMPLETED"
                and execution_state in {"executed", "reused"}
                and isinstance(result_identity, str)
                and bool(result_identity)
            )
            configuration_identity = _history_value(trial, "configuration_identity")
            valid_configuration = (
                isinstance(configuration_identity, str)
                and bool(configuration_identity.strip())
            )
            if not valid_configuration:
                unknown_reasons.append(
                    f"Search job {job_id} trial {ordinal} has no configuration identity"
                )
                inspected = False
            lineage = _search_trial_lineage(job, trial)
            lineage_state: LineageState = "known" if lineage else "unknown"
            reason = None if lineage else "Search result source lineage is incomplete"
            state: InspectionState = "inspected" if inspected else "unknown"
            if state == "unknown":
                reason = reason or "Search trial inspection state cannot be established"
            records.append(
                PerformanceInspection(
                    inspection_id=f"search:{job_id}:{ordinal}",
                    configuration_identity=(
                        configuration_identity
                        if valid_configuration
                        else None
                    ),
                    research_job_id=job_id,
                    result_identity=result_identity if inspected else None,
                    state=state,
                    lineage_state=lineage_state,
                    source_identities=lineage,
                    unknown_reason=reason,
                )
            )

    return build_performance_exposure_ledger(
        records,
        scope_identity=scope,
        unknown_reasons=unknown_reasons,
    )


def _search_trial_lineage(job: Any, trial: Any) -> tuple[str, ...]:
    """Return complete persisted source lineage; never infer from parameters."""
    job_identity = _history_value(job, "identity")
    dataset = _history_value(job_identity, "dataset")
    source_range = _history_value(job_identity, "range")
    provenance = {
        name: _history_value(trial, name)
        for name in ("execution_identity", "artifact_digest", "artifact_id")
    }
    if not all(isinstance(value, str) and value for value in (dataset, source_range)):
        return ()
    if not any(isinstance(value, str) and value for value in provenance.values()):
        return ()

    identities = {
        f"dataset:{dataset}",
        f"range:{source_range}",
    }
    for name in ("engine_identity", "build_identity"):
        value = _history_value(job_identity, name)
        if isinstance(value, str) and value:
            identities.add(f"{name}:{value}")
    for name, value in provenance.items():
        if isinstance(value, str) and value:
            identities.add(f"{name}:{value}")
    reused_from = _history_value(trial, "reused_from_job_id")
    reused_ordinal = _history_value(trial, "reused_from_trial_ordinal")
    if isinstance(reused_from, str) and type(reused_ordinal) is int:
        identities.add(f"reused-from:{reused_from}:{reused_ordinal}")
    return tuple(sorted(identities))


def _history_value(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)
