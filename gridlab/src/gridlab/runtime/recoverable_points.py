"""Ticket 30 recoverable-points seam.

Protect the complete online durable state with transactionally consistent,
content-verified off-node recoverable points and a deterministic restore path
that selects a compatible point, replays the journal tail, verifies invariants,
reconciles external facts, and finishes operator-accessible and frozen.

This is a distinct boundary from `SqliteStudioRunStore` and from the Ticket 29
evidence archive: it protects and restores the *authoritative online runtime
store* (`SQLiteModeIsolatedRuntime`) rather than research jobs or compacted
evidence bundles. It reuses the accepted application recovery protocol from the
event-journal/online-runtime specifications and the Azure minimal-deployment
spec (Decision 7): complete transactionally consistent SQLite online backups at
a nominal ten-minute cadence when protected state advances; verification and
publication within the 15-minute protected-position RPO; daily/change/reference
retention with preservation holds; weekly isolated restore and monthly
fresh-node disaster drills; and a full restore/replay/reconcile that finishes
`FROZEN_READY` within the 60-minute RTO without granting or rolling back any
venue authority.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Sequence

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.evidence_archive import EvidenceHold
from gridlab.runtime.isolated import (
    IngressCapacityPolicy,
    RuntimeIngressItem,
    RuntimePhase,
    RuntimeProjection,
    RuntimeSeed,
    SQLiteModeIsolatedRuntime,
)


UTC = timezone.utc

# Accepted normative objectives (comprehensive spec §8, Azure minimal-deployment
# spec Decision 7, docs/current-normative-values.md).
NOMINAL_BACKUP_CADENCE = timedelta(minutes=10)
PROTECTED_POSITION_RPO = timedelta(minutes=15)
FROZEN_RTO = timedelta(minutes=60)
DAILY_RETENTION = timedelta(days=30)
ROUTINE_RETENTION = timedelta(hours=24)
# The bounded backup/offload path streams page-by-page rather than loading the
# whole database into memory; each copy step touches this many SQLite pages.
BACKUP_STREAM_PAGES = 64


def _require_utc(value: datetime, label: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be timezone-aware UTC")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_domain_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


class RecoverablePointKind(str, Enum):
    ROUTINE = "routine"
    DAILY = "daily"
    PRE_CHANGE = "pre-change"
    POST_CHANGE = "post-change"
    FALLBACK = "fallback"
    REFERENCE = "reference"


class RecoverablePointStatus(str, Enum):
    # Local, verified backup object that has not yet completed off-node upload.
    CAPTURED = "captured"
    # Completely uploaded, checksum/reader-verified, catalogued object: the only
    # status that counts as a recoverable point and starts the application RPO.
    PUBLISHED = "published"


@dataclass(frozen=True, slots=True)
class ProtectedPosition:
    """Marker of committed application history the backup must protect."""

    processing_sequence: int
    committed_at: datetime
    projection_fingerprint: str
    journal_fingerprint: str | None

    def __post_init__(self) -> None:
        _require_utc(self.committed_at, "protected position committed time")
        if self.processing_sequence < 0:
            raise ValueError("protected processing sequence must be non-negative")
        if not self.projection_fingerprint.startswith("sha256:"):
            raise ValueError("protected position requires a deterministic projection fingerprint")

    def identity_payload(self) -> dict[str, object]:
        return {
            "processing_sequence": self.processing_sequence,
            "committed_at": self.committed_at,
            "projection_fingerprint": self.projection_fingerprint,
            "journal_fingerprint": self.journal_fingerprint,
        }


@dataclass(frozen=True, slots=True)
class RecoverablePoint:
    schema_version: str
    point_id: str
    kind: RecoverablePointKind
    status: RecoverablePointStatus
    run_id: str
    seed_id: str
    environment: str
    schema_identity: str
    release_identity: str
    dependency_identities: tuple[str, ...]
    object_path: Path
    byte_length: int
    checksum_sha256: str
    integrity_verified: bool
    reader_verified: bool
    protected_position: ProtectedPosition
    captured_at: datetime
    published_at: datetime | None
    retention_deadline: datetime | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "dependency_identities", tuple(self.dependency_identities))
        if self.schema_version != "recoverable-point/v1":
            raise ValueError("unsupported recoverable point schema")
        if not self.point_id.startswith("sha256:"):
            raise ValueError("recoverable point requires a deterministic identity")
        if not self.run_id.startswith("sha256:") or not self.seed_id.startswith("sha256:"):
            raise ValueError("recoverable point requires deterministic runtime identities")
        if not self.environment or not self.schema_identity or not self.release_identity:
            raise ValueError(
                "recoverable point requires schema, release, and environment identities"
            )
        if self.byte_length <= 0:
            raise ValueError("recoverable point requires a positive byte length")
        if not self.checksum_sha256:
            raise ValueError("recoverable point requires a checksum")
        _require_utc(self.captured_at, "recoverable point capture time")
        if self.published_at is not None:
            _require_utc(self.published_at, "recoverable point publication time")
        if self.retention_deadline is not None:
            _require_utc(self.retention_deadline, "recoverable point retention deadline")
        if self.status is RecoverablePointStatus.PUBLISHED and self.published_at is None:
            raise ValueError("published recoverable points require a publication time")
        if len(set(self.dependency_identities)) != len(self.dependency_identities):
            raise ValueError("recoverable point dependency identities must be unique")

    @property
    def is_recoverable_point(self) -> bool:
        """Only a complete, verified, catalogued, published object qualifies."""

        return (
            self.status is RecoverablePointStatus.PUBLISHED
            and self.integrity_verified
            and self.reader_verified
            and bool(self.checksum_sha256)
            and bool(self.schema_identity)
            and bool(self.release_identity)
            and bool(self.dependency_identities is not None)
        )


@dataclass(frozen=True, slots=True)
class _ReaderVerification:
    integrity_ok: bool
    seed_id: str | None
    run_id: str | None
    environment: str | None
    schema_identity: str
    protected_position: ProtectedPosition
    projection: RuntimeProjection | None


def _read_protected_position(
    connection: sqlite3.Connection, *, fallback_committed_at: datetime
) -> tuple[ProtectedPosition, RuntimeProjection | None]:
    projection_row = connection.execute(
        "SELECT projection_json, projection_fingerprint FROM runtime_projection WHERE singleton = 1"
    ).fetchone()
    projection: RuntimeProjection | None = None
    projection_fingerprint = ""
    if projection_row is not None:
        projection_fingerprint = str(projection_row[1])
        try:
            from gridlab.runtime.isolated import _decode_projection

            projection = _decode_projection(json.loads(projection_row[0]))
        except Exception:  # pragma: no cover - defensive reader verification
            projection = None
    journal_row = connection.execute(
        """
        SELECT processing_sequence, committed_at, journal_fingerprint, projection_fingerprint
        FROM runtime_journal
        ORDER BY processing_sequence DESC
        LIMIT 1
        """
    ).fetchone()
    if journal_row is not None:
        position = ProtectedPosition(
            processing_sequence=int(journal_row[0]),
            committed_at=_parse_domain_time(str(journal_row[1])),
            projection_fingerprint=str(journal_row[3]),
            journal_fingerprint=str(journal_row[2]),
        )
    else:
        position = ProtectedPosition(
            processing_sequence=0,
            committed_at=fallback_committed_at,
            projection_fingerprint=projection_fingerprint
            or content_identity("recoverable-point-empty-projection/v1", {"seed": None}),
            journal_fingerprint=None,
        )
    return position, projection


def _reader_verify(object_path: Path, *, fallback_committed_at: datetime) -> _ReaderVerification:
    connection = sqlite3.connect(object_path)
    try:
        integrity_row = connection.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(integrity_row) and str(integrity_row[0]) == "ok"
        metadata = connection.execute(
            "SELECT seed_id, run_id, environment FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()
        schema_rows = connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        ).fetchall()
        schema_identity = (
            "sha256:"
            + hashlib.sha256(
                json.dumps(
                    [[str(name), str(sql)] for name, sql in schema_rows],
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
        )
        position, projection = _read_protected_position(
            connection, fallback_committed_at=fallback_committed_at
        )
    finally:
        connection.close()
    seed_id = str(metadata[0]) if metadata is not None else None
    run_id = str(metadata[1]) if metadata is not None else None
    environment = str(metadata[2]) if metadata is not None else None
    reader_ok = integrity_ok and metadata is not None and projection is not None
    return _ReaderVerification(
        integrity_ok=reader_ok,
        seed_id=seed_id,
        run_id=run_id,
        environment=environment,
        schema_identity=schema_identity,
        protected_position=position,
        projection=projection,
    )


def _online_backup(source_path: Path, object_path: Path) -> None:
    """Stream a transactionally consistent copy via the SQLite backup API.

    Copying ``BACKUP_STREAM_PAGES`` pages per step bounds working memory and
    lets the live runtime keep committing between steps, so a routine backup
    does not block safety-critical processing.
    """

    object_path.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(source_path)
    try:
        destination = sqlite3.connect(object_path)
        try:
            source.backup(destination, pages=BACKUP_STREAM_PAGES)
        finally:
            destination.close()
    finally:
        source.close()


def _retention_deadline(kind: RecoverablePointKind, published_at: datetime) -> datetime | None:
    if kind is RecoverablePointKind.ROUTINE:
        return published_at + ROUTINE_RETENTION
    if kind is RecoverablePointKind.DAILY:
        return published_at + DAILY_RETENTION
    # Pre/post-change, fallback, and reference points are retained as long as
    # required; explicit supersession or preservation-hold policy governs them.
    return None


class RecoverablePointCaptureError(ValueError):
    """Raised when the source store cannot yield a verified backup object."""


def capture_recoverable_point(
    source_db_path: str | Path,
    object_path: str | Path,
    *,
    kind: RecoverablePointKind,
    captured_at: datetime,
    release_identity: str,
    dependency_identities: Sequence[str] = (),
) -> RecoverablePoint:
    """Take a verified local backup object of the online runtime store.

    The returned point has ``CAPTURED`` status: it is a verified local object
    but not yet a recoverable point. Call :func:`publish_recoverable_point`
    once the off-node upload completes to catalogue it and start the RPO.
    """

    _require_utc(captured_at, "recoverable point capture time")
    source_db_path = Path(source_db_path)
    object_path = Path(object_path)
    if not source_db_path.exists():
        raise RecoverablePointCaptureError("source runtime store does not exist")

    _online_backup(source_db_path, object_path)
    verification = _reader_verify(object_path, fallback_committed_at=captured_at)
    if not verification.integrity_ok:
        raise RecoverablePointCaptureError("captured backup object failed reader verification")
    if (
        verification.seed_id is None
        or verification.run_id is None
        or verification.environment is None
    ):
        raise RecoverablePointCaptureError(
            "captured backup object is missing runtime identity metadata"
        )

    checksum = _sha256_file(object_path)
    byte_length = object_path.stat().st_size
    deps = tuple(dict.fromkeys(dependency_identities))
    point_id = content_identity(
        "recoverable-point/v1",
        {
            "kind": kind.value,
            "checksum_sha256": checksum,
            "schema_identity": verification.schema_identity,
            "release_identity": release_identity,
            "seed_id": verification.seed_id,
            "run_id": verification.run_id,
            "environment": verification.environment,
            "protected_position": verification.protected_position.identity_payload(),
            "dependency_identities": list(deps),
        },
    )
    return RecoverablePoint(
        schema_version="recoverable-point/v1",
        point_id=point_id,
        kind=kind,
        status=RecoverablePointStatus.CAPTURED,
        run_id=verification.run_id,
        seed_id=verification.seed_id,
        environment=verification.environment,
        schema_identity=verification.schema_identity,
        release_identity=release_identity,
        dependency_identities=deps,
        object_path=object_path,
        byte_length=byte_length,
        checksum_sha256=checksum,
        integrity_verified=verification.integrity_ok,
        reader_verified=verification.integrity_ok,
        protected_position=verification.protected_position,
        captured_at=captured_at,
        published_at=None,
        retention_deadline=None,
    )


def publish_recoverable_point(
    point: RecoverablePoint, *, published_at: datetime
) -> RecoverablePoint:
    """Catalogue a completed off-node upload as an actual recoverable point."""

    _require_utc(published_at, "recoverable point publication time")
    if point.status is not RecoverablePointStatus.CAPTURED:
        raise ValueError("only captured points can be published")
    if not (point.integrity_verified and point.reader_verified):
        raise ValueError("unverified points cannot be published")
    if not point.object_path.exists():
        raise ValueError("cannot publish a point whose object is missing")
    if _sha256_file(point.object_path) != point.checksum_sha256:
        raise ValueError("cannot publish a point whose object checksum changed")
    return RecoverablePoint(
        schema_version=point.schema_version,
        point_id=point.point_id,
        kind=point.kind,
        status=RecoverablePointStatus.PUBLISHED,
        run_id=point.run_id,
        seed_id=point.seed_id,
        environment=point.environment,
        schema_identity=point.schema_identity,
        release_identity=point.release_identity,
        dependency_identities=point.dependency_identities,
        object_path=point.object_path,
        byte_length=point.byte_length,
        checksum_sha256=point.checksum_sha256,
        integrity_verified=point.integrity_verified,
        reader_verified=point.reader_verified,
        protected_position=point.protected_position,
        captured_at=point.captured_at,
        published_at=published_at,
        retention_deadline=_retention_deadline(point.kind, published_at),
    )


@dataclass(frozen=True, slots=True)
class BackupTrigger:
    schema_version: str
    due: bool
    protected_state_advanced: bool
    cadence_elapsed: bool
    reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "recoverable-point-backup-trigger/v1":
            raise ValueError("unsupported backup trigger schema")


def recoverable_point_due(
    *,
    current_position: ProtectedPosition,
    last_point: RecoverablePoint | None,
    last_backup_at: datetime | None,
    now: datetime,
    cadence: timedelta = NOMINAL_BACKUP_CADENCE,
) -> BackupTrigger:
    """Decide whether a changed authoritative state warrants a new backup."""

    _require_utc(now, "backup decision time")
    if last_point is None or last_backup_at is None:
        return BackupTrigger(
            schema_version="recoverable-point-backup-trigger/v1",
            due=True,
            protected_state_advanced=current_position.processing_sequence > 0,
            cadence_elapsed=True,
            reason="no prior recoverable point",
        )
    _require_utc(last_backup_at, "last backup time")
    advanced = (
        current_position.processing_sequence > last_point.protected_position.processing_sequence
        or current_position.projection_fingerprint
        != last_point.protected_position.projection_fingerprint
    )
    cadence_elapsed = now - last_backup_at >= cadence
    due = advanced and cadence_elapsed
    if not advanced:
        reason = "authoritative state unchanged since last recoverable point"
    elif not cadence_elapsed:
        reason = "nominal cadence has not elapsed"
    else:
        reason = "authoritative state advanced and cadence elapsed"
    return BackupTrigger(
        schema_version="recoverable-point-backup-trigger/v1",
        due=due,
        protected_state_advanced=advanced,
        cadence_elapsed=cadence_elapsed,
        reason=reason,
    )


@dataclass(frozen=True, slots=True)
class ProtectionStatus:
    schema_version: str
    measured_at: datetime
    current_position: ProtectedPosition
    protecting_point_id: str | None
    protected_position: ProtectedPosition | None
    lag: timedelta
    rpo: timedelta
    within_rpo: bool
    protection_failure: bool
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if self.schema_version != "recoverable-point-protection-status/v1":
            raise ValueError("unsupported protection status schema")
        _require_utc(self.measured_at, "protection measurement time")


def measure_protection(
    points: Sequence[RecoverablePoint],
    current_position: ProtectedPosition,
    *,
    measured_at: datetime,
    rpo: timedelta = PROTECTED_POSITION_RPO,
    alert_headroom: timedelta = timedelta(0),
) -> ProtectionStatus:
    """Measure protected-position lag against committed application history.

    The failure is raised *before* the lag exceeds the RPO: ``protection_failure``
    trips once the lag reaches ``rpo - alert_headroom``.
    """

    _require_utc(measured_at, "protection measurement time")
    if alert_headroom < timedelta(0) or alert_headroom >= rpo:
        raise ValueError("alert headroom must be within [0, rpo)")
    published = [
        point
        for point in points
        if point.is_recoverable_point
        and point.protected_position.processing_sequence <= current_position.processing_sequence
    ]
    reasons: list[str] = []
    if not published:
        lag = measured_at - current_position.committed_at
        if lag < timedelta(0):
            lag = timedelta(0)
        reasons.append("no published recoverable point protects the current state")
        return ProtectionStatus(
            schema_version="recoverable-point-protection-status/v1",
            measured_at=measured_at,
            current_position=current_position,
            protecting_point_id=None,
            protected_position=None,
            lag=max(lag, rpo),
            rpo=rpo,
            within_rpo=False,
            protection_failure=True,
            reasons=tuple(reasons),
        )
    newest = max(published, key=lambda point: point.protected_position.processing_sequence)
    lag = current_position.committed_at - newest.protected_position.committed_at
    if lag < timedelta(0):
        lag = timedelta(0)
    within_rpo = lag < rpo
    protection_failure = lag >= (rpo - alert_headroom)
    if protection_failure:
        reasons.append(
            "protected-position lag has reached the RPO alert boundary"
            if within_rpo
            else "protected-position lag has breached the RPO"
        )
    return ProtectionStatus(
        schema_version="recoverable-point-protection-status/v1",
        measured_at=measured_at,
        current_position=current_position,
        protecting_point_id=newest.point_id,
        protected_position=newest.protected_position,
        lag=lag,
        rpo=rpo,
        within_rpo=within_rpo,
        protection_failure=protection_failure,
        reasons=tuple(reasons),
    )


@dataclass(frozen=True, slots=True)
class RetentionDecision:
    schema_version: str
    evaluated_at: datetime
    retained_point_ids: tuple[str, ...]
    expired_point_ids: tuple[str, ...]
    held_point_ids: tuple[str, ...]
    reasons: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "retained_point_ids", tuple(self.retained_point_ids))
        object.__setattr__(self, "expired_point_ids", tuple(self.expired_point_ids))
        object.__setattr__(self, "held_point_ids", tuple(self.held_point_ids))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if self.schema_version != "recoverable-point-retention-decision/v1":
            raise ValueError("unsupported retention decision schema")


def evaluate_retention(
    points: Sequence[RecoverablePoint],
    *,
    now: datetime,
    holds: Sequence[EvidenceHold] = (),
) -> RetentionDecision:
    """Apply daily/change/reference retention with preservation holds.

    Preservation holds extend retention but never shorten it, so a held point is
    always retained even past its nominal deadline.
    """

    _require_utc(now, "retention evaluation time")
    active_holds = [hold for hold in holds if hold.is_active(at=now)]

    def is_held(point: RecoverablePoint) -> bool:
        return any(hold.protects(point.point_id) for hold in active_holds)

    published = [point for point in points if point.status is RecoverablePointStatus.PUBLISHED]
    # Keep only the newest daily point per UTC calendar day.
    newest_daily_by_day: dict[str, RecoverablePoint] = {}
    for point in published:
        if point.kind is not RecoverablePointKind.DAILY or point.published_at is None:
            continue
        published_at = point.published_at
        day = published_at.date().isoformat()
        current = newest_daily_by_day.get(day)
        if current is None or current.published_at is None or published_at > current.published_at:
            newest_daily_by_day[day] = point
    superseded_daily_ids = {
        point.point_id
        for point in published
        if point.kind is RecoverablePointKind.DAILY
        and point.published_at is not None
        and newest_daily_by_day.get(point.published_at.date().isoformat()) is not point
    }

    retained: list[str] = []
    expired: list[str] = []
    held: list[str] = []
    reasons: list[tuple[str, str]] = []
    for point in published:
        if is_held(point):
            retained.append(point.point_id)
            held.append(point.point_id)
            reasons.append((point.point_id, "active preservation hold"))
            continue
        if point.point_id in superseded_daily_ids:
            expired.append(point.point_id)
            reasons.append((point.point_id, "superseded by a newer point for the same UTC day"))
            continue
        deadline = point.retention_deadline
        if deadline is not None and now >= deadline:
            expired.append(point.point_id)
            reasons.append((point.point_id, "retention deadline elapsed"))
            continue
        retained.append(point.point_id)
        reasons.append((point.point_id, "within retention window"))
    return RetentionDecision(
        schema_version="recoverable-point-retention-decision/v1",
        evaluated_at=now,
        retained_point_ids=tuple(retained),
        expired_point_ids=tuple(expired),
        held_point_ids=tuple(held),
        reasons=tuple(reasons),
    )


def _verify_for_restore(
    point: RecoverablePoint,
    *,
    seed: RuntimeSeed,
    expected_schema_identity: str,
    expected_release_identity: str,
    required_dependency_identities: Sequence[str],
) -> tuple[bool, tuple[str, ...]]:
    reasons: list[str] = []
    if point.status is not RecoverablePointStatus.PUBLISHED:
        reasons.append("point-not-published")
    if not point.is_recoverable_point:
        reasons.append("point-unverified")
    if not point.object_path.exists():
        reasons.append("point-object-missing")
        return False, tuple(reasons)
    if _sha256_file(point.object_path) != point.checksum_sha256:
        reasons.append("checksum-mismatch")
    if point.release_identity != expected_release_identity:
        reasons.append("incompatible-release")
    missing = [
        dep for dep in required_dependency_identities if dep not in point.dependency_identities
    ]
    for dep in missing:
        reasons.append(f"missing-dependency:{dep}")
    verification = _reader_verify(point.object_path, fallback_committed_at=point.captured_at)
    if not verification.integrity_ok:
        reasons.append("integrity-check-failed")
    if verification.schema_identity != expected_schema_identity:
        reasons.append("incompatible-schema")
    if (
        verification.seed_id != seed.seed_id
        or verification.run_id != seed.run_id
        or verification.environment != seed.environment
    ):
        reasons.append("incompatible-seed")
    return (not reasons), tuple(reasons)


@dataclass(frozen=True, slots=True)
class RestoreOutcome:
    schema_version: str
    report_id: str
    accepted: bool
    selected_point_id: str | None
    used_fallback: bool
    rejected_point_ids: tuple[str, ...]
    rejection_reasons: tuple[tuple[str, str], ...]
    final_runtime_phase: str | None
    dispatch_interlock_active: bool
    reconciliation_state: str
    venue_evidence_available: bool
    late_evidence_admitted: tuple[str, ...]
    replayed_tail_length: int
    invariants_ok: bool
    credential_isolation_verified: bool
    started_at: datetime
    finished_at: datetime
    rto: timedelta
    within_rto: bool
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "rejected_point_ids", tuple(self.rejected_point_ids))
        object.__setattr__(self, "rejection_reasons", tuple(self.rejection_reasons))
        object.__setattr__(self, "late_evidence_admitted", tuple(self.late_evidence_admitted))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if self.schema_version != "recoverable-point-restore-outcome/v1":
            raise ValueError("unsupported restore outcome schema")
        _require_utc(self.started_at, "restore start time")
        _require_utc(self.finished_at, "restore finish time")


def restore_recoverable_point(
    candidate_points: Sequence[RecoverablePoint],
    *,
    target_path: str | Path,
    seed: RuntimeSeed,
    ingress_policy: IngressCapacityPolicy,
    expected_schema_identity: str,
    expected_release_identity: str,
    started_at: datetime,
    finished_at: datetime,
    late_evidence: Sequence[tuple[RuntimeIngressItem, DomainTime]] = (),
    required_dependency_identities: Sequence[str] = (),
    venue_evidence_available: bool = True,
    reconcile: Callable[[SQLiteModeIsolatedRuntime], str] | None = None,
    trading_credentials_present: bool = False,
    rto: timedelta = FROZEN_RTO,
) -> RestoreOutcome:
    """Select a verified compatible point and finish restored, replayed, frozen.

    Candidate points are tried newest-first. A partial, corrupt, incompatible, or
    unverified point is rejected without touching ``target_path`` so the caller
    can fall back to an older compatible point. Restore never issues or rolls
    back venue orders: the runtime finishes ``FROZEN_READY`` with the dispatch
    interlock engaged.
    """

    _require_utc(started_at, "restore start time")
    _require_utc(finished_at, "restore finish time")
    target_path = Path(target_path)

    rejected_ids: list[str] = []
    rejection_reasons: list[tuple[str, str]] = []
    selected: RecoverablePoint | None = None
    for point in candidate_points:
        ok, reasons = _verify_for_restore(
            point,
            seed=seed,
            expected_schema_identity=expected_schema_identity,
            expected_release_identity=expected_release_identity,
            required_dependency_identities=required_dependency_identities,
        )
        if ok:
            selected = point
            break
        rejected_ids.append(point.point_id)
        rejection_reasons.append((point.point_id, ",".join(reasons)))

    used_fallback = selected is not None and bool(rejected_ids)
    rto_value = finished_at - started_at
    within_rto = rto_value <= rto
    credential_isolation_verified = not trading_credentials_present

    if selected is None:
        outcome_reasons = ("no verified compatible recoverable point was available",)
        report_id = content_identity(
            "recoverable-point-restore-outcome/v1",
            {
                "accepted": False,
                "rejected": rejected_ids,
                "started_at": started_at,
                "finished_at": finished_at,
            },
        )
        return RestoreOutcome(
            schema_version="recoverable-point-restore-outcome/v1",
            report_id=report_id,
            accepted=False,
            selected_point_id=None,
            used_fallback=False,
            rejected_point_ids=tuple(rejected_ids),
            rejection_reasons=tuple(rejection_reasons),
            final_runtime_phase=None,
            dispatch_interlock_active=True,
            reconciliation_state="NOT_ATTEMPTED",
            venue_evidence_available=venue_evidence_available,
            late_evidence_admitted=(),
            replayed_tail_length=0,
            invariants_ok=False,
            credential_isolation_verified=credential_isolation_verified,
            started_at=started_at,
            finished_at=finished_at,
            rto=rto_value,
            within_rto=within_rto,
            reasons=outcome_reasons,
        )

    # Materialize the selected point into a fresh target and rebuild the runtime.
    target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(selected.object_path, target_path)
    runtime = SQLiteModeIsolatedRuntime(target_path, seed=seed, ingress_policy=ingress_policy)

    admitted: list[str] = []
    for item, committed_at in late_evidence:
        receipt = runtime.admit_transport_observation(item, committed_at=committed_at)
        if receipt.admitted:
            admitted.append(item.item_id)

    before = runtime.projection()
    pending_tail = len(runtime.pending_ingress())
    recovered = runtime.recover(recovered_at=DomainTime(finished_at))
    rebuilt = runtime.rebuild_projection()

    invariants_ok = (
        recovered.runtime_phase is RuntimePhase.FROZEN_READY
        and recovered.dispatch_interlock_active
        and recovered == rebuilt
        and recovered.processing_sequence >= before.processing_sequence
    )

    if not venue_evidence_available:
        reconciliation_state = "PENDING_EVIDENCE"
    elif reconcile is not None:
        reconciliation_state = reconcile(runtime)
    else:
        case = runtime.reconciliation_case(
            evaluated_at=DomainTime(finished_at),
            runtime_phase=RuntimePhase.FROZEN_READY,
            dispatch_interlock_active=True,
        )
        reconciliation_state = (
            "RECONCILED"
            if case.unresolved_item_count == 0 and not case.requires_operator_choice
            else "PENDING_EVIDENCE"
        )

    accepted_outcome_reasons: list[str] = []
    if not invariants_ok:
        accepted_outcome_reasons.append("restored runtime failed the frozen invariant checks")
    if not within_rto:
        accepted_outcome_reasons.append("restore exceeded the frozen RTO boundary")
    if not credential_isolation_verified:
        accepted_outcome_reasons.append("restore target unexpectedly held trading credentials")

    accepted = (
        invariants_ok
        and within_rto
        and credential_isolation_verified
        and recovered.runtime_phase is RuntimePhase.FROZEN_READY
    )
    if accepted and not accepted_outcome_reasons:
        accepted_outcome_reasons.append("restored, replayed, reconciled, and frozen-ready")

    report_id = content_identity(
        "recoverable-point-restore-outcome/v1",
        {
            "accepted": accepted,
            "selected_point_id": selected.point_id,
            "used_fallback": used_fallback,
            "final_runtime_phase": recovered.runtime_phase.value,
            "reconciliation_state": reconciliation_state,
            "venue_evidence_available": venue_evidence_available,
            "late_evidence_admitted": admitted,
            "replayed_tail_length": pending_tail,
            "started_at": started_at,
            "finished_at": finished_at,
        },
    )
    return RestoreOutcome(
        schema_version="recoverable-point-restore-outcome/v1",
        report_id=report_id,
        accepted=accepted,
        selected_point_id=selected.point_id,
        used_fallback=used_fallback,
        rejected_point_ids=tuple(rejected_ids),
        rejection_reasons=tuple(rejection_reasons),
        final_runtime_phase=recovered.runtime_phase.value,
        dispatch_interlock_active=recovered.dispatch_interlock_active,
        reconciliation_state=reconciliation_state,
        venue_evidence_available=venue_evidence_available,
        late_evidence_admitted=tuple(admitted),
        replayed_tail_length=pending_tail,
        invariants_ok=invariants_ok,
        credential_isolation_verified=credential_isolation_verified,
        started_at=started_at,
        finished_at=finished_at,
        rto=rto_value,
        within_rto=within_rto,
        reasons=tuple(accepted_outcome_reasons),
    )


class DrillKind(str, Enum):
    WEEKLY_ISOLATED = "weekly-isolated-restore"
    MONTHLY_DISASTER = "full-disaster"


@dataclass(frozen=True, slots=True)
class DrillReport:
    schema_version: str
    report_id: str
    kind: DrillKind
    passed: bool
    restore_outcomes: tuple[RestoreOutcome, ...]
    fallback_proven: bool
    rto_within_boundary: bool
    credential_isolation_verified: bool
    started_at: datetime
    finished_at: datetime
    rto: timedelta
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "restore_outcomes", tuple(self.restore_outcomes))
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if self.schema_version != "recoverable-point-drill-report/v1":
            raise ValueError("unsupported drill report schema")
        _require_utc(self.started_at, "drill start time")
        _require_utc(self.finished_at, "drill finish time")


def _drill_report(
    kind: DrillKind,
    outcomes: Sequence[RestoreOutcome],
    *,
    fallback_proven: bool,
    started_at: datetime,
    finished_at: datetime,
    rto: timedelta,
) -> DrillReport:
    rto_value = finished_at - started_at
    rto_within_boundary = all(outcome.within_rto for outcome in outcomes) and rto_value <= rto
    credential_isolation_verified = all(
        outcome.credential_isolation_verified for outcome in outcomes
    )
    reasons: list[str] = []
    if not all(outcome.accepted for outcome in outcomes):
        reasons.append("one or more restores did not finish frozen-ready")
    if not rto_within_boundary:
        reasons.append("a restore exceeded the frozen RTO boundary")
    if not credential_isolation_verified:
        reasons.append("a drill target held trading credentials")
    if kind is DrillKind.MONTHLY_DISASTER and not fallback_proven:
        reasons.append("disaster drill did not prove fallback from an older compatible point")
    passed = (
        bool(outcomes)
        and all(outcome.accepted for outcome in outcomes)
        and rto_within_boundary
        and credential_isolation_verified
        and (kind is not DrillKind.MONTHLY_DISASTER or fallback_proven)
    )
    if passed and not reasons:
        reasons.append("drill restored, replayed, reconciled, and finished frozen within RTO")
    report_id = content_identity(
        "recoverable-point-drill-report/v1",
        {
            "kind": kind.value,
            "passed": passed,
            "outcomes": [outcome.report_id for outcome in outcomes],
            "fallback_proven": fallback_proven,
            "started_at": started_at,
            "finished_at": finished_at,
        },
    )
    return DrillReport(
        schema_version="recoverable-point-drill-report/v1",
        report_id=report_id,
        kind=kind,
        passed=passed,
        restore_outcomes=tuple(outcomes),
        fallback_proven=fallback_proven,
        rto_within_boundary=rto_within_boundary,
        credential_isolation_verified=credential_isolation_verified,
        started_at=started_at,
        finished_at=finished_at,
        rto=rto_value,
        reasons=tuple(reasons),
    )


def run_isolated_restore_drill(
    point: RecoverablePoint,
    *,
    target_path: str | Path,
    seed: RuntimeSeed,
    ingress_policy: IngressCapacityPolicy,
    expected_schema_identity: str,
    expected_release_identity: str,
    started_at: datetime,
    finished_at: datetime,
    late_evidence: Sequence[tuple[RuntimeIngressItem, DomainTime]] = (),
    required_dependency_identities: Sequence[str] = (),
    venue_evidence_available: bool = True,
    reconcile: Callable[[SQLiteModeIsolatedRuntime], str] | None = None,
    rto: timedelta = FROZEN_RTO,
) -> DrillReport:
    """Weekly isolated restore drill on a credential-free target."""

    outcome = restore_recoverable_point(
        [point],
        target_path=target_path,
        seed=seed,
        ingress_policy=ingress_policy,
        expected_schema_identity=expected_schema_identity,
        expected_release_identity=expected_release_identity,
        started_at=started_at,
        finished_at=finished_at,
        late_evidence=late_evidence,
        required_dependency_identities=required_dependency_identities,
        venue_evidence_available=venue_evidence_available,
        reconcile=reconcile,
        trading_credentials_present=False,
        rto=rto,
    )
    return _drill_report(
        DrillKind.WEEKLY_ISOLATED,
        [outcome],
        fallback_proven=False,
        started_at=started_at,
        finished_at=finished_at,
        rto=rto,
    )


def run_disaster_recovery_drill(
    newest_point: RecoverablePoint,
    older_point: RecoverablePoint,
    *,
    newest_target_path: str | Path,
    fallback_target_path: str | Path,
    seed: RuntimeSeed,
    ingress_policy: IngressCapacityPolicy,
    expected_schema_identity: str,
    expected_release_identity: str,
    started_at: datetime,
    newest_finished_at: datetime,
    fallback_finished_at: datetime,
    late_evidence: Sequence[tuple[RuntimeIngressItem, DomainTime]] = (),
    required_dependency_identities: Sequence[str] = (),
    venue_evidence_available: bool = True,
    reconcile: Callable[[SQLiteModeIsolatedRuntime], str] | None = None,
    rto: timedelta = FROZEN_RTO,
) -> DrillReport:
    """Monthly fresh-node disaster drill: newest point plus older-point fallback."""

    newest_outcome = restore_recoverable_point(
        [newest_point],
        target_path=newest_target_path,
        seed=seed,
        ingress_policy=ingress_policy,
        expected_schema_identity=expected_schema_identity,
        expected_release_identity=expected_release_identity,
        started_at=started_at,
        finished_at=newest_finished_at,
        late_evidence=late_evidence,
        required_dependency_identities=required_dependency_identities,
        venue_evidence_available=venue_evidence_available,
        reconcile=reconcile,
        trading_credentials_present=False,
        rto=rto,
    )
    fallback_outcome = restore_recoverable_point(
        [older_point],
        target_path=fallback_target_path,
        seed=seed,
        ingress_policy=ingress_policy,
        expected_schema_identity=expected_schema_identity,
        expected_release_identity=expected_release_identity,
        started_at=started_at,
        finished_at=fallback_finished_at,
        late_evidence=late_evidence,
        required_dependency_identities=required_dependency_identities,
        venue_evidence_available=venue_evidence_available,
        reconcile=reconcile,
        trading_credentials_present=False,
        rto=rto,
    )
    fallback_proven = fallback_outcome.accepted
    return _drill_report(
        DrillKind.MONTHLY_DISASTER,
        [newest_outcome, fallback_outcome],
        fallback_proven=fallback_proven,
        started_at=started_at,
        finished_at=max(newest_finished_at, fallback_finished_at),
        rto=rto,
    )
