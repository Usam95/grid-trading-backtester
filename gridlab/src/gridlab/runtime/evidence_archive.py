"""Ticket 29 evidence seam.

This is a separate archive boundary from the Studio job store: the domain
docs/specced retention model require compaction, verified offload, complete
or referential bundles, and preservation holds as content-addressed evidence.
See `analysis/event-journal-observability-spec.md` ("Tiered evidence
retention", "Lossless immutable market-segment compaction", and "Complete /
Referential evidence bundle") and the infrastructure/online-runtime context
docs for the hybrid evidence-storage and verified-offload boundaries.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence, cast

if TYPE_CHECKING:
    from gridlab.runtime.evidence_offload import ReplayPublication

import pyarrow as pa
import pyarrow.parquet as pq

from gridlab.canonical._identity import content_identity, identity_payload


UTC = timezone.utc


class EvidenceRetentionClass(str, Enum):
    SYSTEM_LIFE_AUTHORITATIVE = "system-life-authoritative"
    SYSTEM_LIFE_PROMOTION = "system-life-promotion"
    ONE_YEAR_DIAGNOSTIC = "one-year-diagnostic"
    METRICS_120D = "120-day-metrics"
    COLLECTED_DIAGNOSTICS_30D = "30-day-collected-diagnostics"
    LOCAL_DIAGNOSTIC_BUFFER = "local-diagnostic-buffer"
    TEMPORARY_REBUILDABLE = "temporary-rebuildable"


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def retention_deadline(
    retention_class: EvidenceRetentionClass, starts_at: datetime
) -> datetime | None:
    if starts_at.tzinfo is None or starts_at.utcoffset() != timedelta(0):
        raise ValueError("retention clock must be timezone-aware UTC")
    if retention_class in {
        EvidenceRetentionClass.SYSTEM_LIFE_AUTHORITATIVE,
        EvidenceRetentionClass.SYSTEM_LIFE_PROMOTION,
    }:
        return None
    offsets = {
        EvidenceRetentionClass.ONE_YEAR_DIAGNOSTIC: timedelta(days=365),
        EvidenceRetentionClass.METRICS_120D: timedelta(days=120),
        EvidenceRetentionClass.COLLECTED_DIAGNOSTICS_30D: timedelta(days=30),
        EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER: timedelta(days=7),
        EvidenceRetentionClass.TEMPORARY_REBUILDABLE: timedelta(minutes=5),
    }
    return starts_at + offsets[retention_class]


@dataclass(frozen=True, slots=True)
class EvidenceHold:
    schema_version: str
    hold_id: str
    reason: str
    actor: str
    started_at: datetime
    expires_at: datetime | None
    content_identities: tuple[str, ...] = field(default_factory=tuple)
    reviewed_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-preservation-hold/v1":
            raise ValueError("unsupported evidence hold schema")
        if not self.hold_id.startswith("sha256:"):
            raise ValueError("evidence hold requires a deterministic identity")
        if not self.reason or not self.actor:
            raise ValueError("evidence hold requires a reason and actor")
        if self.started_at.tzinfo is None or self.started_at.utcoffset() != timedelta(0):
            raise ValueError("evidence hold start must be timezone-aware UTC")
        if self.expires_at is not None and (
            self.expires_at.tzinfo is None or self.expires_at.utcoffset() != timedelta(0)
        ):
            raise ValueError("evidence hold expiry must be timezone-aware UTC")
        if len(set(self.content_identities)) != len(self.content_identities):
            raise ValueError("evidence hold content identities must be unique")

    def is_active(self, *, at: datetime) -> bool:
        if at.tzinfo is None or at.utcoffset() != timedelta(0):
            raise ValueError("retention clock must be timezone-aware UTC")
        return self.started_at <= at and (self.expires_at is None or at < self.expires_at)

    def protects(self, content_identity_value: str) -> bool:
        return content_identity_value in self.content_identities


@dataclass(frozen=True, slots=True)
class EvidenceArtifact:
    schema_version: str
    artifact_id: str
    content_identity: str
    retention_class: EvidenceRetentionClass
    source_authority: str
    schema_identity: str
    byte_length: int
    checksum_sha256: str
    record_count: int
    sequence_sha256: str
    retention_started_at: datetime
    retention_deadline: datetime | None
    causal_completeness: bool
    manifest_dependency_identity: str | None = None
    raw_checksum_sha256: str | None = None
    replay_required: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-artifact/v1":
            raise ValueError("unsupported evidence artifact schema")
        if type(self.replay_required) is not bool:
            raise ValueError("explicit replay requirement expected")
        for name, value in (
            ("artifact_id", self.artifact_id),
            ("content_identity", self.content_identity),
            ("schema_identity", self.schema_identity),
            ("checksum_sha256", self.checksum_sha256),
            ("sequence_sha256", self.sequence_sha256),
        ):
            if not value:
                raise ValueError(f"evidence artifact requires {name}")
        if self.byte_length <= 0 or self.record_count <= 0:
            raise ValueError("evidence artifact requires positive byte and record counts")
        if (
            self.retention_started_at.tzinfo is None
            or self.retention_started_at.utcoffset() != timedelta(0)
        ):
            raise ValueError("retention start must be timezone-aware UTC")
        if self.retention_deadline is not None and (
            self.retention_deadline.tzinfo is None
            or self.retention_deadline.utcoffset() != timedelta(0)
        ):
            raise ValueError("retention deadline must be timezone-aware UTC")
        expected = retention_deadline(self.retention_class, self.retention_started_at)
        if self.retention_deadline != expected:
            raise ValueError("artifact deadline conflicts with retention policy")


@dataclass(frozen=True, slots=True)
class EvidenceDeletionTombstone:
    schema_version: str
    tombstone_id: str
    artifact_id: str
    retention_class: EvidenceRetentionClass
    source_authority: str
    provider_recoverable: bool
    confirmed_expired: bool
    requested_at: datetime
    requested_by: str
    outcome: str

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-deletion-tombstone/v1":
            raise ValueError("unsupported evidence tombstone schema")
        if not self.tombstone_id.startswith("sha256:"):
            raise ValueError("evidence tombstone requires a deterministic identity")
        if self.requested_at.tzinfo is None or self.requested_at.utcoffset() != timedelta(0):
            raise ValueError("deletion tombstone request time must be timezone-aware UTC")
        if not self.requested_by or not self.outcome:
            raise ValueError("evidence tombstone requires a requester and outcome")


@dataclass(frozen=True, slots=True)
class EvidenceDeletionPlan:
    schema_version: str
    artifact_id: str
    eligible: bool
    provider_recoverable: bool
    confirmed_expired: bool
    blocked_reasons: tuple[str, ...] = field(default_factory=tuple)
    tombstone: EvidenceDeletionTombstone | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-deletion-plan/v1":
            raise ValueError("unsupported evidence deletion plan schema")
        if self.eligible and self.blocked_reasons:
            raise ValueError("eligible deletion plans cannot carry blocked reasons")
        if not self.eligible and self.tombstone is None:
            raise ValueError("blocked deletion plans require a tombstone")


@dataclass(frozen=True, slots=True)
class EvidenceBundleDependency:
    schema_version: str
    content_identity: str
    schema_identity: str
    byte_length: int
    checksum_sha256: str
    source_authority: str
    retention_class: EvidenceRetentionClass
    hold_status: str
    causal_complete: bool
    materialized: bool
    reason_not_materialized: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-bundle-dependency/v1":
            raise ValueError("unsupported evidence bundle dependency schema")
        if self.byte_length <= 0:
            raise ValueError("bundle dependencies require positive byte length")
        if not self.content_identity.startswith("sha256:"):
            raise ValueError("bundle dependency requires a deterministic identity")


@dataclass(frozen=True, slots=True)
class EvidenceBundleManifest:
    schema_version: str
    bundle_id: str
    bundle_kind: str
    source_authority: str
    created_at: datetime
    byte_length: int
    checksum_sha256: str
    schema_identity: str
    completeness: str
    dependencies: tuple[EvidenceBundleDependency, ...]
    cached_from_source: str | None = None
    cached_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-bundle-manifest/v1":
            raise ValueError("unsupported evidence bundle manifest schema")
        if not self.bundle_id.startswith("sha256:"):
            raise ValueError("bundle manifest requires a deterministic identity")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() != timedelta(0):
            raise ValueError("bundle manifest time must be timezone-aware UTC")
        if self.cached_at is not None and (
            self.cached_at.tzinfo is None or self.cached_at.utcoffset() != timedelta(0)
        ):
            raise ValueError("bundle cache time must be timezone-aware UTC")


@dataclass(frozen=True, slots=True)
class EvidenceCacheEntry:
    schema_version: str
    bundle_id: str
    cached_from_source: str
    cached_at: datetime
    bundle_path: Path
    checksum_sha256: str
    byte_length: int
    stale_at_view: bool

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-cache-entry/v1":
            raise ValueError("unsupported evidence cache entry schema")
        if not self.bundle_id.startswith("sha256:"):
            raise ValueError("cache entry requires a deterministic identity")
        if self.cached_at.tzinfo is None or self.cached_at.utcoffset() != timedelta(0):
            raise ValueError("cache entry time must be timezone-aware UTC")


@dataclass(frozen=True, slots=True)
class CompactionResult:
    schema_version: str
    artifact: EvidenceArtifact
    raw_checksum_sha256: str
    raw_deleted: bool
    raw_path: Path
    parquet_path: Path
    tombstone: EvidenceDeletionTombstone | None

    def __post_init__(self) -> None:
        if self.schema_version != "evidence-compaction-result/v1":
            raise ValueError("unsupported evidence compaction result schema")


def _now(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("retention clock must be timezone-aware UTC")


def _normalize_records(
    records: Sequence[Mapping[str, Any]], schema: pa.Schema
) -> tuple[list[dict[str, Any]], str]:
    ordered = [dict(record) for record in records]
    if not ordered:
        raise ValueError("evidence compaction requires at least one record")
    row_identities = [content_identity("gridlab.evidence-row/v1", record) for record in ordered]
    sequence_sha256 = _sha256(_canonical_json(row_identities))
    return ordered, sequence_sha256


def _schema_identity(schema: pa.Schema) -> str:
    return _sha256(
        _canonical_json(
            [
                {"name": field.name, "type": str(field.type), "nullable": field.nullable}
                for field in schema
            ]
        )
    )


def _unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate fields in raw records")
    return row


def _verify_raw_rows(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("rb") as source:
        for expected in records:
            line = source.readline()
            if not line.endswith(b"\n"):
                raise ValueError("incomplete raw records")
            row = json.loads(line, object_pairs_hook=_unique_fields)
            if _canonical_json(row) != _canonical_json(expected):
                raise ValueError("raw records differ from supplied compaction rows")
        if source.read(1):
            raise ValueError("unexpected additional raw records")


def _verify_replacement(raw: Path, parquet: Path, artifact: EvidenceArtifact) -> None:
    if raw.is_symlink() or parquet.is_symlink() or not parquet.is_file():
        raise ValueError("invalid evidence replacement paths")
    if _sha256_file(raw) != artifact.raw_checksum_sha256:
        raise ValueError("raw evidence checksum mismatch")
    if _sha256_file(parquet) != artifact.checksum_sha256:
        raise ValueError("Parquet replacement checksum mismatch")


def compact_lossless_parquet(
    raw_path: Path,
    parquet_path: Path,
    *,
    records: Sequence[Mapping[str, Any]],
    schema: pa.Schema,
    source_authority: str,
    retention_class: EvidenceRetentionClass,
    started_at: datetime,
    expected_raw_checksum_sha256: str,
    requested_at: datetime | None = None,
    holds: Sequence[EvidenceHold] = (),
    open_references: Sequence[str] = (),
    manifest_dependency_identity: str | None = None,
    requested_by: str = "system",
    replay_required: bool = False,
) -> CompactionResult:
    """Convert closed raw evidence to typed Parquet only after verification."""

    _now(started_at)
    raw_checksum = _sha256_file(raw_path)
    if raw_checksum != expected_raw_checksum_sha256:
        raise ValueError("raw evidence checksum mismatch")
    ordered, sequence_sha256 = _normalize_records(records, schema)
    _verify_raw_rows(raw_path, ordered)
    if raw_path.is_symlink() or parquet_path.is_symlink() or parquet_path.exists():
        raise ValueError("evidence compaction requires a fresh replacement path")
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(ordered, schema=schema)
    with parquet_path.open("xb") as target:
        pq.write_table(table, target, compression="zstd", use_dictionary=False, version="2.6")
        target.flush()
        os.fsync(target.fileno())
    read_back = pq.read_table(parquet_path)
    if read_back.schema != schema:
        raise ValueError("evidence compaction schema mismatch")
    reconstructed = read_back.to_pylist()
    if reconstructed != ordered:
        raise ValueError("evidence compaction reader verification failed")
    parquet_checksum = _sha256_file(parquet_path)
    row_identities = [content_identity("gridlab.evidence-row/v1", record) for record in ordered]
    record_identity = content_identity(
        "gridlab.evidence-artifact/v1",
        {
            "raw_checksum_sha256": raw_checksum,
            "parquet_checksum_sha256": parquet_checksum,
            "schema_identity": _schema_identity(schema),
            "source_authority": source_authority,
            "records": row_identities,
            "manifest_dependency_identity": manifest_dependency_identity,
            "retention_class": retention_class.value,
            **({"replay_required": True} if replay_required else {}),
        },
    )
    deadline = retention_deadline(retention_class, started_at)
    artifact = EvidenceArtifact(
        schema_version="evidence-artifact/v1",
        artifact_id=record_identity,
        content_identity=record_identity,
        retention_class=retention_class,
        source_authority=source_authority,
        schema_identity=_schema_identity(schema),
        byte_length=parquet_path.stat().st_size,
        checksum_sha256=parquet_checksum,
        record_count=len(ordered),
        sequence_sha256=sequence_sha256,
        retention_started_at=started_at,
        retention_deadline=deadline,
        causal_completeness=not bool(open_references),
        manifest_dependency_identity=manifest_dependency_identity,
        raw_checksum_sha256=raw_checksum,
        replay_required=replay_required,
    )
    request_time = requested_at or started_at
    plan = plan_deletion(
        artifact,
        requested_at=request_time,
        requested_by=requested_by,
        holds=holds,
        open_references=open_references,
        provider_delete_confirmed=False,
    )
    raw_deleted = False
    if plan.eligible:
        _verify_replacement(raw_path, parquet_path, artifact)
        raw_path.unlink(missing_ok=True)
        raw_deleted = True
    return CompactionResult(
        schema_version="evidence-compaction-result/v1",
        artifact=artifact,
        raw_checksum_sha256=raw_checksum,
        raw_deleted=raw_deleted,
        raw_path=raw_path,
        parquet_path=parquet_path,
        tombstone=plan.tombstone,
    )


def delete_compacted_evidence(
    raw_path: Path,
    artifact: EvidenceArtifact,
    *,
    requested_at: datetime,
    requested_by: str,
    holds: Sequence[EvidenceHold] = (),
    open_references: Sequence[str] = (),
    active_run_identifiers: Sequence[str] = (),
    active_incident_identifiers: Sequence[str] = (),
    active_reconciliation_identifiers: Sequence[str] = (),
    active_authority_identifiers: Sequence[str] = (),
    active_migration: bool = False,
    active_restore: bool = False,
    provider_delete_confirmed: bool = False,
    replay_publication: ReplayPublication | None = None,
) -> CompactionResult:
    plan = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by=requested_by,
        holds=holds,
        open_references=open_references,
        active_run_identifiers=active_run_identifiers,
        active_incident_identifiers=active_incident_identifiers,
        active_reconciliation_identifiers=active_reconciliation_identifiers,
        active_authority_identifiers=active_authority_identifiers,
        active_migration=active_migration,
        active_restore=active_restore,
        provider_delete_confirmed=provider_delete_confirmed,
        replay_publication=replay_publication,
    )
    raw_deleted = False
    if plan.eligible and raw_path.exists():
        _verify_replacement(raw_path, raw_path.with_suffix(".parquet"), artifact)
        raw_path.unlink()
        raw_deleted = True
    return CompactionResult(
        schema_version="evidence-compaction-result/v1",
        artifact=artifact,
        raw_checksum_sha256=artifact.raw_checksum_sha256 or "",
        raw_deleted=raw_deleted,
        raw_path=raw_path,
        parquet_path=raw_path.with_suffix(".parquet"),
        tombstone=plan.tombstone,
    )


def plan_deletion(
    artifact: EvidenceArtifact,
    *,
    requested_at: datetime,
    requested_by: str,
    holds: Sequence[EvidenceHold] = (),
    open_references: Sequence[str] = (),
    active_run_identifiers: Sequence[str] = (),
    active_incident_identifiers: Sequence[str] = (),
    active_reconciliation_identifiers: Sequence[str] = (),
    active_authority_identifiers: Sequence[str] = (),
    active_migration: bool = False,
    active_restore: bool = False,
    provider_delete_confirmed: bool = False,
    replay_publication: ReplayPublication | None = None,
) -> EvidenceDeletionPlan:
    _now(requested_at)
    blocked_reasons: list[str] = []
    if artifact.replay_required:
        from gridlab.runtime.evidence_offload import ReplayPublication

        if type(replay_publication) is not ReplayPublication:
            blocked_reasons.append("verified replay publication required")
        else:
            blocked_reasons.extend(replay_publication.blockers(artifact, requested_at))
    if artifact.retention_deadline is None:
        blocked_reasons.append("system-life retention")
    elif requested_at < artifact.retention_deadline:
        blocked_reasons.append("unexpired retention clock")
    protected = [
        *active_run_identifiers,
        *active_incident_identifiers,
        *active_reconciliation_identifiers,
        *active_authority_identifiers,
    ]
    if active_migration:
        blocked_reasons.append("migration in progress")
    if active_restore:
        blocked_reasons.append("restore in progress")
    if protected:
        blocked_reasons.append("open run incident reconciliation or authority")
    held = [
        hold
        for hold in holds
        if hold.protects(artifact.content_identity) and hold.is_active(at=requested_at)
    ]
    if held:
        blocked_reasons.append("authenticated hold")
    if open_references:
        blocked_reasons.append("content-identity reference")

    eligible = not blocked_reasons
    provider_recoverable = eligible and not provider_delete_confirmed
    confirmed_expired = eligible and provider_delete_confirmed
    tombstone_payload = {
        "artifact_id": artifact.artifact_id,
        "retention_class": artifact.retention_class.value,
        "source_authority": artifact.source_authority,
        "requested_at": requested_at.isoformat(),
        "requested_by": requested_by,
        "provider_recoverable": provider_recoverable,
        "confirmed_expired": confirmed_expired,
        "outcome": "deleted"
        if confirmed_expired
        else "provider-recoverable"
        if provider_recoverable
        else "blocked",
        "blocked_reasons": blocked_reasons,
    }
    tombstone = EvidenceDeletionTombstone(
        schema_version="evidence-deletion-tombstone/v1",
        tombstone_id=content_identity("evidence-deletion-tombstone/v1", tombstone_payload),
        artifact_id=artifact.artifact_id,
        retention_class=artifact.retention_class,
        source_authority=artifact.source_authority,
        provider_recoverable=provider_recoverable,
        confirmed_expired=confirmed_expired,
        requested_at=requested_at,
        requested_by=requested_by,
        outcome=cast(str, tombstone_payload["outcome"]),
    )
    return EvidenceDeletionPlan(
        schema_version="evidence-deletion-plan/v1",
        artifact_id=artifact.artifact_id,
        eligible=eligible,
        provider_recoverable=provider_recoverable,
        confirmed_expired=confirmed_expired,
        blocked_reasons=tuple(blocked_reasons),
        tombstone=tombstone,
    )


def _bundle_manifest_payload(
    *,
    bundle_kind: str,
    source_authority: str,
    created_at: datetime,
    completeness: str,
    dependencies: Sequence[EvidenceBundleDependency],
    cached_from_source: str | None,
    cached_at: datetime | None,
) -> dict[str, Any]:
    return {
        "schema_version": "evidence-bundle-manifest/v1",
        "bundle_kind": bundle_kind,
        "source_authority": source_authority,
        "created_at": created_at.isoformat(),
        "completeness": completeness,
        "dependencies": [identity_payload(dep) for dep in dependencies],
        "cached_from_source": cached_from_source,
        "cached_at": cached_at.isoformat() if cached_at else None,
    }


def build_evidence_bundle(
    *,
    bundle_path: Path,
    bundle_kind: str,
    source_authority: str,
    created_at: datetime,
    completeness: str,
    dependencies: Sequence[EvidenceBundleDependency],
    files: Mapping[str, bytes],
    cached_from_source: str | None = None,
    cached_at: datetime | None = None,
) -> EvidenceBundleManifest:
    _now(created_at)
    if not dependencies or len({d.content_identity for d in dependencies}) != len(dependencies):
        raise ValueError("bundle requires unique dependencies")
    materialized = {}
    for dep in dependencies:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", dep.content_identity):
            raise ValueError("invalid bundle content identity")
        if completeness == "complete" and (not dep.causal_complete or not dep.materialized):
            raise ValueError("complete bundle requires materialized causal dependencies")
        if dep.materialized:
            materialized[dep.content_identity[7:] + ".parquet"] = dep
    if files.keys() != materialized.keys():
        raise ValueError("bundle files differ from declared dependencies")
    for name, dep in materialized.items():
        if len(files[name]) != dep.byte_length or _sha256(files[name]) != dep.checksum_sha256:
            raise ValueError("bundle dependency checksum mismatch")
    payload = _bundle_manifest_payload(
        bundle_kind=bundle_kind,
        source_authority=source_authority,
        created_at=created_at,
        completeness=completeness,
        dependencies=dependencies,
        cached_from_source=cached_from_source,
        cached_at=cached_at,
    )
    payload["schema_identity"] = _sha256(
        _canonical_json([dep.content_identity for dep in dependencies])
    )
    bundle_id = f"sha256:{_sha256(_canonical_json(payload))}"
    payload["bundle_id"] = bundle_id
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _canonical_json(payload))
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("bundle-manifest.json", _canonical_json(payload))
    return EvidenceBundleManifest(
        schema_version="evidence-bundle-manifest/v1",
        bundle_id=bundle_id,
        bundle_kind=bundle_kind,
        source_authority=source_authority,
        created_at=created_at,
        byte_length=bundle_path.stat().st_size,
        checksum_sha256=_sha256_file(bundle_path),
        schema_identity=payload["schema_identity"],
        completeness=completeness,
        dependencies=tuple(dependencies),
        cached_from_source=cached_from_source,
        cached_at=cached_at,
    )


def admit_evidence_bundle(
    *,
    bundle_path: Path,
    cache_root: Path,
    expected_checksum_sha256: str,
    cached_from_source: str,
    cached_at: datetime,
) -> EvidenceCacheEntry:
    _now(cached_at)
    try:
        with zipfile.ZipFile(bundle_path, "r") as archive:
            try:
                for member in ("manifest.json", "bundle-manifest.json"):
                    if archive.getinfo(member).file_size > 16 * 1024 * 1024:
                        raise ValueError("oversized bundle manifest")
                manifest = json.loads(archive.read("bundle-manifest.json"), object_pairs_hook=_unique_fields)
            except KeyError as exc:
                raise ValueError("bundle manifest is missing") from exc
            if expected_checksum_sha256 != _sha256_file(bundle_path):
                raise ValueError("bundle checksum mismatch")
            names = archive.namelist()
            if len(names) != len(set(names)) or archive.read("manifest.json") != archive.read("bundle-manifest.json"):
                raise ValueError("ambiguous bundle manifest or duplicate entries")
            if (
                f"sha256:{_sha256(_canonical_json({key: value for key, value in manifest.items() if key != 'bundle_id'}))}"
                != manifest["bundle_id"]
            ):
                raise ValueError("bundle identity mismatch")
            expected_names = {"manifest.json", "bundle-manifest.json"}
            identities = set()
            if manifest.get("schema_version") != "evidence-bundle-manifest/v1" or not manifest.get("dependencies"):
                raise ValueError("unsupported or empty bundle manifest")
            for dependency in manifest["dependencies"]:
                identity = dependency["content_identity"]
                if identity in identities or not re.fullmatch(r"sha256:[0-9a-f]{64}", identity):
                    raise ValueError("invalid or duplicate bundle dependency")
                identities.add(identity)
                if manifest["completeness"] == "complete" and (
                    dependency["materialized"] is not True or dependency["causal_complete"] is not True
                ):
                    raise ValueError("incomplete dependency in complete bundle")
                if dependency.get("materialized"):
                    name = dependency["content_identity"].removeprefix("sha256:") + ".parquet"
                    expected_names.add(name)
                    try:
                        length = archive.getinfo(name).file_size
                        with archive.open(name) as member:
                            digest = hashlib.file_digest(member, "sha256").hexdigest()
                    except KeyError as exc:
                        raise ValueError(f"bundle dependency missing: {name}") from exc
                    if length != dependency["byte_length"] or digest != dependency["checksum_sha256"]:
                        raise ValueError(f"bundle dependency checksum mismatch: {name}")
            if set(names) != expected_names:
                raise ValueError("undeclared bundle members")
    except zipfile.BadZipFile as exc:
        raise ValueError("bundle manifest is missing") from exc
    bundle_id = manifest["bundle_id"]
    cache_root.mkdir(parents=True, exist_ok=True)
    cached_path = cache_root / (bundle_id.removeprefix("sha256:") + ".zip")
    # Stage and recheck the actual copied bytes before exposing the cache entry.
    with tempfile.NamedTemporaryFile(dir=cache_root, delete=False) as staged:
        staged_path = Path(staged.name)
    try:
        with bundle_path.open("rb") as source, staged_path.open("wb") as target:
            while block := source.read(1024 * 1024):
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        if _sha256_file(staged_path) != expected_checksum_sha256:
            raise ValueError("staged bundle checksum mismatch")
        staged_path.replace(cached_path)
    finally:
        staged_path.unlink(missing_ok=True)
    return EvidenceCacheEntry(
        schema_version="evidence-cache-entry/v1",
        bundle_id=bundle_id,
        cached_from_source=cached_from_source,
        cached_at=cached_at,
        bundle_path=cached_path,
        checksum_sha256=_sha256_file(cached_path),
        byte_length=cached_path.stat().st_size,
        stale_at_view=False,
    )


def view_cached_evidence(
    entry: EvidenceCacheEntry, *, viewed_at: datetime, source_time: datetime | None = None
) -> dict[str, Any]:
    _now(viewed_at)
    stale = viewed_at > entry.cached_at
    return {
        "bundle_id": entry.bundle_id,
        "cached_from_source": entry.cached_from_source,
        "cached_at": entry.cached_at,
        "source_time": source_time,
        "bundle_path": entry.bundle_path,
        "checksum_sha256": entry.checksum_sha256,
        "byte_length": entry.byte_length,
        "stale": stale,
    }
