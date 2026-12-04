"""Project-bound, metadata-only promotion holdout lifecycle resolution.

This module deliberately never loads or evaluates holdout rows. A project may
be reported as unconsumed only from the durable Ticket 103 family record. The
current Ticket 16 artifact schema does not attest source-system lineage needed
to resolve historical exposure, so an unconsumed family remains UNKNOWN.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import sqlite3
from typing import Any, Literal

from gridlab.research.holdout_package import SQLiteHoldoutPackageStore


HoldoutLifecycleState = Literal["UNKNOWN", "CONSUMED"]


@dataclass(frozen=True, slots=True)
class ProjectHoldoutLifecycle:
    """Advisory point-in-time projection; never an authorization token."""

    state: HoldoutLifecycleState
    family_id: str | None
    candidate_id: str | None
    exposure_snapshot_id: str | None
    reasons: tuple[str, ...]
    advisory_only: bool = True


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _unknown(reason: str, family_id: str | None = None,
             candidate_id: str | None = None) -> ProjectHoldoutLifecycle:
    return ProjectHoldoutLifecycle(
        "UNKNOWN", family_id, candidate_id, None, (reason,)
    )


def resolve_project_holdout_lifecycle(
    *,
    project: Any,
    decision_record: Mapping[str, Any] | None,
    holdout_store: SQLiteHoldoutPackageStore | None,
) -> ProjectHoldoutLifecycle:
    """Resolve one project's exact candidate range using backend-owned records.

    ``project`` and ``decision_record`` must already be resolved from their
    authoritative stores by the caller. ``holdout_store`` must be the
    configured Ticket 103 store instance; ``None`` means no
    lifecycle authority is configured and cannot be upgraded by metadata flags.
    """
    project_id = _read(project, "id")
    references = _read(project, "references")
    bound_decision_id = _read(references, "candidate")
    if not project_id or not bound_decision_id:
        return _unknown("Project has no immutable candidate decision binding.")
    if not isinstance(decision_record, Mapping):
        return _unknown("The project's candidate decision record is unavailable.")
    if (
        decision_record.get("project_id") != project_id
        or decision_record.get("decision_id") != bound_decision_id
    ):
        return _unknown("Candidate decision does not match the project binding.")
    payload = decision_record.get("payload")
    if not isinstance(payload, Mapping):
        return _unknown("Candidate decision payload is unavailable.")
    candidate = payload.get("candidate")
    evidence_ids = payload.get("evidence_identities")
    if not isinstance(candidate, Mapping) or not isinstance(evidence_ids, Mapping):
        return _unknown("Candidate decision identities are incomplete.")
    family_id = evidence_ids.get("search_family")
    candidate_id = evidence_ids.get("configuration")
    if not isinstance(family_id, str) or not family_id:
        return _unknown("Search family identity is unavailable.")
    candidate_job_id = _read(candidate, "job_id")
    if _read(references, "search") != candidate_job_id:
        return _unknown("Candidate decision does not match the project's Search binding.", family_id)
    # A missing configured store is a hard authority boundary. Do not construct
    # a new store here: opening a new path would create an empty competing ledger.
    if holdout_store is None:
        return _unknown(
            "Authoritative project holdout lifecycle store is not configured.",
            family_id,
        )
    try:
        metadata = holdout_store.lifecycle_metadata(family_id)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return _unknown(f"Authoritative holdout lifecycle metadata is unavailable: {exc}", family_id)

    consumption = metadata.consumption
    if consumption is not None:
        return ProjectHoldoutLifecycle(
            "CONSUMED",
            family_id,
            candidate_id,
            metadata.snapshot.snapshot_id,
            (
                "Search family already has a durable holdout consumption record.",
                f"Consumed candidate: {consumption.candidate_id}.",
                f"Consumption state: {consumption.status}.",
            ),
        )
    return ProjectHoldoutLifecycle(
        "UNKNOWN",
        family_id,
        candidate_id,
        metadata.snapshot.snapshot_id,
        (
            "No durable holdout consumption exists for this family.",
            "Ticket 16 does not bind source-system lineage or locked-range quality to the project; unseen status is unavailable.",
        ),
    )
