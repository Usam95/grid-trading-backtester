"""Verification and local expiry decisions for closed replay evidence.

Transport, catalogue publication and deletion belong to their respective owners.
This seam reads streams and returns decisions without modifying source files.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import BinaryIO

from gridlab.canonical._identity import content_identity
from gridlab.runtime.evidence_archive import EvidenceArtifact, EvidenceHold, plan_deletion

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CHUNK = 1024 * 1024


@dataclass(frozen=True, slots=True)
class OffloadObject:
    identity: str
    role: str  # segment or manifest
    schema_identity: str
    byte_length: int
    sha256: str

    def __post_init__(self) -> None:
        if (not self.identity or self.role not in ("segment", "manifest") or not self.schema_identity
                or type(self.byte_length) is not int or self.byte_length <= 0
                or not isinstance(self.sha256, str) or not _DIGEST.fullmatch(self.sha256)):
            raise ValueError("invalid replay offload object")


@dataclass(frozen=True, slots=True)
class ObjectAcknowledgment:
    object: OffloadObject
    provider_version: str


@dataclass(frozen=True, slots=True)
class VerifiedOffload:
    receipt_id: str
    acknowledgments: tuple[ObjectAcknowledgment, ...]
    verified_at: datetime


@dataclass(frozen=True, slots=True)
class CatalogueAcknowledgment:
    receipt_id: str
    catalogue_version: str
    published_at: datetime


def _utc(at: datetime) -> None:
    if not isinstance(at, datetime) or at.utcoffset() != timedelta(0):
        raise ValueError("offload clock must be UTC")


def verify_offload(
    expected: Sequence[OffloadObject], acknowledgments: Sequence[ObjectAcknowledgment], *,
    open_remote: Callable[[ObjectAcknowledgment], BinaryIO],
    supported_reader: Callable[[OffloadObject, BinaryIO], bool], verified_at: datetime,
) -> VerifiedOffload:
    """Verify every acknowledged immutable version against the sealed inventory."""
    _utc(verified_at)
    objects = tuple(expected)
    acks = tuple(acknowledgments)
    if (not objects or not any(o.role == "manifest" for o in objects)
            or not any(o.role == "segment" for o in objects)
            or len({o.identity for o in objects}) != len(objects)
            or len(acks) != len(objects) or tuple(a.object for a in acks) != objects
            or any(not isinstance(a.provider_version, str) or not a.provider_version.strip() for a in acks)):
        raise ValueError("complete ordered segment and manifest acknowledgments required")
    for ack in acks:
        digest = hashlib.sha256()
        size = 0
        with open_remote(ack) as stream:
            while chunk := stream.read(min(_CHUNK, ack.object.byte_length - size + 1)):
                size += len(chunk)
                if size > ack.object.byte_length:
                    raise ValueError("remote object length mismatch")
                digest.update(chunk)
        if size != ack.object.byte_length or digest.hexdigest() != ack.object.sha256:
            raise ValueError("remote object checksum or length mismatch")
        with open_remote(ack) as stream:
            if supported_reader(ack.object, stream) is not True:
                raise ValueError("remote supported reader rejected object")
    receipt_id = content_identity("verified-evidence-offload/v1", {
        "acknowledgments": acks, "verified_at": verified_at,
    })
    return VerifiedOffload(receipt_id, acks, verified_at)


@dataclass(frozen=True, slots=True)
class ReplayPublication:
    expected: tuple[OffloadObject, ...]
    receipt: VerifiedOffload | None
    publication: CatalogueAcknowledgment | None
    backup_satisfied: bool = False

    def blockers(self, artifact: EvidenceArtifact, requested_at: datetime) -> tuple[str, ...]:
        return _publication_blockers(artifact, expected=self.expected, receipt=self.receipt,
            publication=self.publication, requested_at=requested_at, backup_satisfied=self.backup_satisfied)


def local_expiry_blockers(
    artifact: EvidenceArtifact, *, expected: Sequence[OffloadObject],
    receipt: VerifiedOffload | None, publication: CatalogueAcknowledgment | None,
    requested_at: datetime, requested_by: str, holds: Sequence[EvidenceHold] = (),
    open_references: Sequence[str] = (), active: bool = False, workspace: bool = False,
    backup_satisfied: bool = False,
) -> tuple[str, ...]:
    """Return fail-closed blockers for an eligible local closed copy. Never delete."""
    _utc(requested_at)
    proof = ReplayPublication(tuple(expected), receipt, publication, backup_satisfied)
    blockers = list(plan_deletion(artifact, requested_at=requested_at, requested_by=requested_by,
                                  holds=holds, open_references=open_references,
                                  replay_publication=proof).blocked_reasons)
    if active or workspace:
        blockers.append("active or workspace evidence")
    if not artifact.replay_required:
        blockers.extend(proof.blockers(artifact, requested_at))
    return tuple(blockers)


def _publication_blockers(artifact, *, expected, receipt, publication, requested_at, backup_satisfied):
    blockers = []
    if backup_satisfied is not True:
        blockers.append("backup requirements unsatisfied")
    if (not any(o.role == "segment" and o.identity == artifact.content_identity
                and o.sha256 == artifact.checksum_sha256.removeprefix("sha256:")
                and o.byte_length == artifact.byte_length and o.schema_identity == artifact.schema_identity
                for o in expected)
            or not artifact.manifest_dependency_identity
            or not any(o.role == "manifest" and o.identity == artifact.manifest_dependency_identity for o in expected)):
        blockers.append("offload inventory conflicts with artifact dependencies")
    if receipt is None:
        blockers.append("verified offload missing")
    else:
        calculated = content_identity("verified-evidence-offload/v1", {
            "acknowledgments": receipt.acknowledgments, "verified_at": receipt.verified_at,
        })
        if (calculated != receipt.receipt_id or tuple(a.object for a in receipt.acknowledgments) != tuple(expected)
                or receipt.verified_at > requested_at or not expected
                or not any(o.role == "segment" for o in expected)
                or not any(o.role == "manifest" for o in expected)):
            blockers.append("verified offload conflicts with inventory or clock")
    if publication is None:
        blockers.append("catalogue acknowledgment missing")
    else:
        _utc(publication.published_at)
        if (receipt is None or publication.receipt_id != receipt.receipt_id
                or not publication.catalogue_version.strip() or publication.published_at > requested_at
                or publication.published_at < receipt.verified_at):
            blockers.append("catalogue acknowledgment conflicts with receipt or clock")
    return tuple(blockers)


def capacity_warning(*, free_bytes: int, reserve_bytes: int, warning_bytes: int) -> str:
    """Report pressure without granting deletion authority."""
    if (any(type(n) is not int or n < 0 for n in (free_bytes, reserve_bytes, warning_bytes))
            or warning_bytes < reserve_bytes):
        raise ValueError("invalid capacity thresholds")
    return "exhausted" if free_bytes <= reserve_bytes else "warning" if free_bytes <= warning_bytes else "normal"
