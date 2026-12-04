"""Project-bound, metadata-only promotion holdout lifecycle resolution.

This module deliberately never loads or evaluates holdout rows. A project may
be reported as unconsumed only from the durable Ticket 103 family record. The
current Ticket 16 artifact schema does not attest source-system lineage needed
to resolve historical exposure, so an unconsumed family remains UNKNOWN.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime
import sqlite3
from typing import Any, Iterator, Literal

from gridlab.research.holdout_package import SQLiteHoldoutPackageStore
from gridlab.research.holdout_exposure import assess_holdout_exposure


HoldoutLifecycleState = Literal["UNKNOWN", "EXPOSED", "CONSUMED", "UNSEEN"]


@dataclass(frozen=True, slots=True)
class ProjectHoldoutLifecycle:
    """Advisory point-in-time projection; never an authorization token."""

    state: HoldoutLifecycleState
    family_id: str | None
    candidate_id: str | None
    exposure_snapshot_id: str | None
    reasons: tuple[str, ...]
    advisory_only: bool = True
    available: bool = False
    source_system: str | None = None
    source_lineage: str | None = None
    symbol: str | None = None
    start: str | None = None
    end_exclusive: str | None = None
    available_dataset_identity: str | None = None
    available_range_identity: str | None = None


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _unknown(
    reason: str, family_id: str | None = None, candidate_id: str | None = None
) -> ProjectHoldoutLifecycle:
    return ProjectHoldoutLifecycle("UNKNOWN", family_id, candidate_id, None, (reason,))


def resolve_project_holdout_lifecycle(
    *,
    project: Any,
    decision_record: Mapping[str, Any] | None,
    holdout_store: SQLiteHoldoutPackageStore | None,
    source_system: str | None = None,
    source_lineage: str | None = None,
    symbol: str | None = None,
    start: datetime | None = None,
    end_exclusive: datetime | None = None,
    available_dataset_identity: str | None = None,
    available_range_identity: str | None = None,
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
        return _unknown(
            "Candidate decision does not match the project's Search binding.", family_id
        )
    # A missing configured store is a hard authority boundary. Do not construct
    # a new store here: opening a new path would create an empty competing ledger.
    if not isinstance(holdout_store, SQLiteHoldoutPackageStore):
        return _unknown(
            "Authoritative project holdout lifecycle store is unavailable or not configured.",
            family_id,
        )
    try:
        if holdout_store._connection.in_transaction:
            snapshot = holdout_store._active_exposure_snapshot()
            row = holdout_store._connection.execute(
                "SELECT family_id, candidate_id, status, freeze_id, holdout_start, "
                "holdout_end_exclusive, bundle_intent_id FROM holdout_consumption "
                "WHERE family_id = ?",
                (family_id,),
            ).fetchone()
            from gridlab.research.holdout_package import HoldoutConsumptionMetadata

            metadata = type(
                "LifecycleMetadata",
                (),
                {
                    "snapshot": snapshot,
                    "consumption": HoldoutConsumptionMetadata(
                        family_id=str(row["family_id"]),
                        candidate_id=str(row["candidate_id"]),
                        status=str(row["status"]),
                        freeze_id=row["freeze_id"],
                        holdout_start=row["holdout_start"],
                        holdout_end_exclusive=row["holdout_end_exclusive"],
                        bundle_intent_id=row["bundle_intent_id"],
                    )
                    if row is not None
                    else None,
                },
            )()
        else:
            metadata = holdout_store.lifecycle_metadata(family_id)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        return _unknown(
            f"Authoritative holdout lifecycle metadata is unavailable: {exc}", family_id
        )

    consumption = metadata.consumption
    if consumption is not None:
        consumed_candidate = (
            consumption["candidate_id"]
            if isinstance(consumption, Mapping)
            else consumption.candidate_id
        )
        consumed_status = (
            consumption["status"]
            if isinstance(consumption, Mapping)
            else consumption.status
        )
        return ProjectHoldoutLifecycle(
            "CONSUMED",
            family_id,
            candidate_id,
            metadata.snapshot.snapshot_id,
            (
                "Search family already has a durable holdout consumption record.",
                f"Consumed candidate: {consumed_candidate}.",
                f"Consumption state: {consumed_status}.",
            ),
        )
    if not all((source_system, source_lineage, symbol, start, end_exclusive)):
        return ProjectHoldoutLifecycle(
            "UNKNOWN",
            family_id,
            candidate_id,
            metadata.snapshot.snapshot_id,
            ("Exact locked-holdout source, symbol, or range binding is unavailable.",),
        )
    assessment = assess_holdout_exposure(
        metadata.snapshot,
        source_system=str(source_system),
        source_lineage=str(source_lineage),
        symbol=str(symbol),
        start=start,
        end_exclusive=end_exclusive,
    )
    return ProjectHoldoutLifecycle(
        assessment.outcome,
        family_id,
        candidate_id,
        metadata.snapshot.snapshot_id,
        assessment.reasons
        or (
            "The exact source interval is covered by the reviewed exposure inventory.",
        ),
        available=assessment.outcome == "UNSEEN",
        source_system=source_system,
        source_lineage=source_lineage,
        symbol=symbol,
        start=start.isoformat() if start else None,
        end_exclusive=end_exclusive.isoformat() if end_exclusive else None,
        available_dataset_identity=available_dataset_identity,
        available_range_identity=available_range_identity,
    )


@contextmanager
def locked_project_holdout_lifecycle(
    *,
    project: Any,
    decision_record: Mapping[str, Any] | None,
    holdout_store: SQLiteHoldoutPackageStore | None,
    source_system: str,
    source_lineage: str,
    symbol: str,
    start: datetime,
    end_exclusive: datetime,
    available_dataset_identity: str | None = None,
    available_range_identity: str | None = None,
) -> Iterator[ProjectHoldoutLifecycle]:
    """Hold the canonical SQLite writer lock through the caller's persistence.

    Ticket 103's store and Studio's run store are separate databases. Holding
    BEGIN IMMEDIATE prevents exposure/consumption writers from changing the
    authority snapshot between final validation and immutable Studio commit.
    """
    if holdout_store is None:
        yield resolve_project_holdout_lifecycle(
            project=project,
            decision_record=decision_record,
            holdout_store=None,
        )
        return
    connection = holdout_store._connection
    if connection.in_transaction:
        yield _unknown("Authoritative holdout store is already in a transaction.")
        return
    try:
        connection.execute("BEGIN IMMEDIATE")
        lifecycle = resolve_project_holdout_lifecycle(
            project=project,
            decision_record=decision_record,
            holdout_store=holdout_store,
            source_system=source_system,
            source_lineage=source_lineage,
            symbol=symbol,
            start=start,
            end_exclusive=end_exclusive,
            available_dataset_identity=available_dataset_identity,
            available_range_identity=available_range_identity,
        )
        yield lifecycle
        connection.rollback()  # read-only authority lock; release after caller commit
    except Exception:
        connection.rollback()
        raise
