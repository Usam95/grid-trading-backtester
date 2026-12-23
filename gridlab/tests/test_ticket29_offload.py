import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

from gridlab.runtime.evidence_archive import EvidenceArtifact, EvidenceHold, EvidenceRetentionClass, retention_deadline
from gridlab.runtime.evidence_offload import (
    CatalogueAcknowledgment, ObjectAcknowledgment, OffloadObject, capacity_warning,
    local_expiry_blockers, verify_offload,
)

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def fixture():
    data = {"segment": b"actual segment bytes", "manifest": b"actual manifest bytes"}
    objects = tuple(OffloadObject("sha256:" + str(i) * 64, role, role + "/v1", len(raw),
                                  hashlib.sha256(raw).hexdigest())
                    for i, (role, raw) in enumerate(data.items(), 1))
    acks = tuple(ObjectAcknowledgment(o, "version-" + o.role) for o in objects)
    artifact = EvidenceArtifact(
        "evidence-artifact/v1", "artifact", objects[0].identity,
        EvidenceRetentionClass.ONE_YEAR_DIAGNOSTIC, "paper", objects[0].schema_identity,
        objects[0].byte_length, objects[0].sha256, 1, "sequence", NOW - timedelta(days=366),
        retention_deadline(EvidenceRetentionClass.ONE_YEAR_DIAGNOSTIC, NOW - timedelta(days=366)),
        True, objects[1].identity,
    )
    return data, objects, acks, artifact


def verify(data, objects, acks):
    return verify_offload(objects, acks, open_remote=lambda ack: BytesIO(data[ack.object.role]),
                          supported_reader=lambda obj, stream: stream.read() == data[obj.role], verified_at=NOW)


def test_verified_bytes_publication_and_holds_gate_expiry():
    data, objects, acks, artifact = fixture()
    receipt = verify(data, objects, acks)
    publication = CatalogueAcknowledgment(receipt.receipt_id, "catalogue-v1", NOW)
    args = dict(expected=objects, receipt=receipt, publication=publication, requested_at=NOW,
                requested_by="operator", backup_satisfied=True)
    assert local_expiry_blockers(artifact, **args) == ()
    assert "catalogue acknowledgment missing" in local_expiry_blockers(artifact, **dict(args, publication=None))
    assert "verified offload missing" in local_expiry_blockers(artifact, **dict(args, receipt=None))
    assert "active or workspace evidence" in local_expiry_blockers(artifact, **dict(args, active=True))
    hold = EvidenceHold("evidence-preservation-hold/v1", "sha256:hold", "incident", "operator",
                        NOW, None, (artifact.content_identity,))
    assert "authenticated hold" in local_expiry_blockers(artifact, **dict(args, holds=(hold,)))
    assert "content-identity reference" in local_expiry_blockers(artifact, **dict(args, open_references=("run",)))
    assert local_expiry_blockers(replace(artifact, manifest_dependency_identity="other"), **args)
    assert local_expiry_blockers(artifact, **dict(args, backup_satisfied=False))


def test_interrupted_missing_corrupt_or_unreadable_offload_fails_closed():
    data, objects, acks, _ = fixture()
    with pytest.raises(ValueError, match="acknowledgments"):
        verify(data, objects, acks[:1])
    with pytest.raises(ValueError, match="checksum"):
        verify(dict(data, segment=b"truncated"), objects, acks)
    with pytest.raises(OSError):
        verify_offload(objects, acks, open_remote=lambda _: (_ for _ in ()).throw(OSError("interrupted")),
                       supported_reader=lambda *_: True, verified_at=NOW)
    with pytest.raises(ValueError, match="reader"):
        verify_offload(objects, acks, open_remote=lambda ack: BytesIO(data[ack.object.role]),
                       supported_reader=lambda *_: False, verified_at=NOW)


def test_capacity_warning_does_not_authorize_expiry():
    assert capacity_warning(free_bytes=100, reserve_bytes=10, warning_bytes=20) == "normal"
    assert capacity_warning(free_bytes=15, reserve_bytes=10, warning_bytes=20) == "warning"
    assert capacity_warning(free_bytes=5, reserve_bytes=10, warning_bytes=20) == "exhausted"
    with pytest.raises(ValueError):
        capacity_warning(free_bytes=5, reserve_bytes=20, warning_bytes=10)


def test_replay_expiry_cannot_bypass_publication_by_calling_archive_directly():
    from gridlab.runtime.evidence_archive import plan_deletion
    from gridlab.runtime.evidence_offload import ReplayPublication

    data, objects, acks, original = fixture()
    artifact = replace(original, replay_required=True)
    kwargs = dict(requested_at=NOW, requested_by="operator")
    assert not plan_deletion(artifact, **kwargs).eligible
    receipt = verify(data, objects, acks)
    proof = ReplayPublication(objects, receipt, None, True)
    assert not plan_deletion(artifact, replay_publication=proof, **kwargs).eligible
    proof = replace(proof, publication=CatalogueAcknowledgment(receipt.receipt_id, "v1", NOW))
    assert plan_deletion(artifact, replay_publication=proof, **kwargs).eligible
