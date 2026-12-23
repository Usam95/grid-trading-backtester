from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from gridlab.runtime import (
    EvidenceArtifact,
    EvidenceBundleDependency,
    EvidenceBundleManifest,
    EvidenceHold,
    EvidenceRetentionClass,
    admit_evidence_bundle,
    build_evidence_bundle,
    delete_compacted_evidence,
    compact_lossless_parquet,
    plan_deletion,
    retention_deadline,
    view_cached_evidence,
)


SCHEMA = pa.schema(
    [
        pa.field("source_event_key", pa.string(), nullable=False),
        pa.field("source_sequence", pa.int64(), nullable=False),
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("event_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("received_time", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("price", pa.string(), nullable=False),
        pa.field("quantity", pa.string(), nullable=False),
        pa.field("side", pa.string(), nullable=False),
        pa.field("content_identity", pa.string(), nullable=False),
        pa.field("causation_event_id", pa.string(), nullable=True),
    ]
)


def _records() -> list[dict[str, object]]:
    first = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc)
    second = first + timedelta(minutes=1)
    return [
        {
            "source_event_key": "trade-1",
            "source_sequence": 1,
            "symbol": "BTCEUR",
            "event_time": first,
            "received_time": first + timedelta(seconds=2),
            "price": "100.00",
            "quantity": "0.10",
            "side": "BUY",
            "content_identity": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
            "causation_event_id": None,
        },
        {
            "source_event_key": "trade-2",
            "source_sequence": 2,
            "symbol": "BTCEUR",
            "event_time": second,
            "received_time": second + timedelta(seconds=1),
            "price": "101.00",
            "quantity": "0.20",
            "side": "SELL",
            "content_identity": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
            "causation_event_id": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
        },
    ]


def _write_raw(path: Path, records: list[dict[str, object]]) -> str:
    payload = "".join(
        json.dumps(record, sort_keys=True, default=str) + "\n" for record in records
    ).encode("utf-8")
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def _artifact_from_compaction(tmp_path: Path, *, retention_class: EvidenceRetentionClass, started_at: datetime) -> tuple[EvidenceArtifact, Path]:
    raw_path = tmp_path / f"{retention_class.value}.jsonl"
    parquet_path = tmp_path / f"{retention_class.value}.parquet"
    records = _records()
    expected_raw_checksum = _write_raw(raw_path, records)
    result = compact_lossless_parquet(
        raw_path,
        parquet_path,
        records=records,
        schema=SCHEMA,
        source_authority="official Binance public archive",
        retention_class=retention_class,
        started_at=started_at,
        expected_raw_checksum_sha256=expected_raw_checksum,
        requested_at=started_at + timedelta(minutes=10),
        manifest_dependency_identity="sha256:manifest-dependency",
        requested_by="operator-1",
    )
    return result.artifact, result.parquet_path


def test_compaction_verifies_checksum_and_preserves_order_before_raw_deletion(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(minutes=10)
    artifact, parquet_path = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.TEMPORARY_REBUILDABLE,
        started_at=started_at,
    )

    assert artifact.record_count == 2
    assert artifact.causal_completeness is True
    assert artifact.retention_deadline == retention_deadline(
        EvidenceRetentionClass.TEMPORARY_REBUILDABLE, started_at
    )
    assert parquet_path.is_file()
    assert not (tmp_path / "temporary-rebuildable.jsonl").exists()

    reopened = pq.read_table(parquet_path).to_pylist()
    assert [row["source_sequence"] for row in reopened] == [1, 2]
    assert [row["content_identity"] for row in reopened] == [
        "sha256:1111111111111111111111111111111111111111111111111111111111111111",
        "sha256:2222222222222222222222222222222222222222222222222222222222222222",
    ]


def test_compaction_rejects_reordered_input_despite_valid_raw_checksum(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    raw = tmp_path / "closed.jsonl"
    checksum = _write_raw(raw, _records())
    with pytest.raises(ValueError, match="raw records"):
        compact_lossless_parquet(raw, raw.with_suffix(".parquet"), records=_records()[::-1],
            schema=SCHEMA, source_authority="archive", started_at=start,
            requested_at=start + timedelta(days=1), expected_raw_checksum_sha256=checksum,
            retention_class=EvidenceRetentionClass.TEMPORARY_REBUILDABLE)
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == checksum


@pytest.mark.parametrize("changed", ["raw", "parquet"])
def test_delayed_expiry_revalidates_both_files(tmp_path, changed):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    artifact, parquet = _artifact_from_compaction(tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER, started_at=start)
    raw = parquet.with_suffix(".jsonl")
    (raw if changed == "raw" else parquet).write_bytes(b"replaced")
    with pytest.raises(ValueError, match="checksum"):
        delete_compacted_evidence(raw, artifact, requested_at=start + timedelta(days=8),
                                  requested_by="operator")
    assert raw.exists()


def test_replay_raw_copy_survives_expiry_without_catalogue_ack(tmp_path):
    from gridlab.runtime.evidence_offload import (
        CatalogueAcknowledgment, ObjectAcknowledgment, OffloadObject, ReplayPublication, verify_offload,
    )

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    now = start + timedelta(days=366)
    raw = tmp_path / "source.jsonl"
    parquet = raw.with_suffix(".parquet")
    checksum = _write_raw(raw, _records())
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(json.dumps({"raw_sha256": checksum}).encode())
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    result = compact_lossless_parquet(raw, parquet, records=_records(), schema=SCHEMA,
        source_authority="archive", started_at=start, requested_at=now,
        retention_class=EvidenceRetentionClass.ONE_YEAR_DIAGNOSTIC,
        expected_raw_checksum_sha256=checksum, manifest_dependency_identity="sha256:" + digest,
        replay_required=True)
    assert not result.raw_deleted and raw.exists()
    artifact = result.artifact
    objects = (
        OffloadObject(artifact.content_identity, "segment", artifact.schema_identity,
                      artifact.byte_length, artifact.checksum_sha256),
        OffloadObject("sha256:" + digest, "manifest", "manifest/v1", manifest.stat().st_size, digest),
    )
    remote = tmp_path / "remote"
    remote.mkdir()
    for role, source in (("segment", parquet), ("manifest", manifest)):
        (remote / role).write_bytes(source.read_bytes())
    receipt = verify_offload(objects, tuple(ObjectAcknowledgment(obj, "v1") for obj in objects),
        open_remote=lambda ack: (remote / ack.object.role).open("rb"),
        supported_reader=lambda obj, stream: (
            pq.read_table(stream).to_pylist() == _records() if obj.role == "segment"
            else json.load(stream)["raw_sha256"] == checksum),
        verified_at=now)
    proof = ReplayPublication(objects, receipt, None, True)
    kwargs = dict(requested_at=now, requested_by="operator")
    assert not delete_compacted_evidence(raw, artifact, replay_publication=proof, **kwargs).raw_deleted
    assert raw.exists()
    proof = replace(proof, publication=CatalogueAcknowledgment(receipt.receipt_id, "v1", now))
    assert delete_compacted_evidence(raw, artifact, replay_publication=proof, **kwargs).raw_deleted
    assert parquet.exists() and (remote / "segment").exists()


@pytest.mark.parametrize(
    ("retention_class", "expected_deadline_delta"),
    [
        (EvidenceRetentionClass.SYSTEM_LIFE_AUTHORITATIVE, None),
        (EvidenceRetentionClass.SYSTEM_LIFE_PROMOTION, None),
        (EvidenceRetentionClass.ONE_YEAR_DIAGNOSTIC, timedelta(days=365)),
        (EvidenceRetentionClass.METRICS_120D, timedelta(days=120)),
        (EvidenceRetentionClass.COLLECTED_DIAGNOSTICS_30D, timedelta(days=30)),
        (EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER, timedelta(days=7)),
        (EvidenceRetentionClass.TEMPORARY_REBUILDABLE, timedelta(minutes=5)),
    ],
)
def test_retention_classes_produce_distinct_clocks_and_outcomes(
    tmp_path: Path,
    retention_class: EvidenceRetentionClass,
    expected_deadline_delta: timedelta | None,
) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc)
    artifact, _ = _artifact_from_compaction(
        tmp_path,
        retention_class=retention_class,
        started_at=started_at,
    )
    assert artifact.retention_class is retention_class
    assert artifact.source_authority == "official Binance public archive"
    assert artifact.retention_deadline == (
        None if expected_deadline_delta is None else started_at + expected_deadline_delta
    )
    requested_at = (
        started_at + timedelta(days=8)
        if expected_deadline_delta is None
        else started_at + expected_deadline_delta + timedelta(minutes=1)
    )
    plan = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
    )
    if expected_deadline_delta is None:
        assert plan.eligible is False
        assert "system-life retention" in plan.blocked_reasons
    else:
        assert plan.eligible is True
        assert plan.provider_recoverable is True


def test_compaction_fails_closed_on_checksum_mismatch_and_keeps_raw(tmp_path: Path) -> None:
    raw_path = tmp_path / "raw.jsonl"
    parquet_path = tmp_path / "raw.parquet"
    records = _records()
    expected_raw_checksum = _write_raw(raw_path, records)

    with pytest.raises(ValueError, match="raw evidence checksum mismatch"):
        compact_lossless_parquet(
            raw_path,
            parquet_path,
            records=records,
            schema=SCHEMA,
            source_authority="official Binance public archive",
            retention_class=EvidenceRetentionClass.TEMPORARY_REBUILDABLE,
            started_at=datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc),
            expected_raw_checksum_sha256=expected_raw_checksum[:-1]
            + ("0" if expected_raw_checksum[-1] != "0" else "1"),
        )

    assert raw_path.is_file()
    assert not parquet_path.exists()


@pytest.mark.parametrize("kind", list(EvidenceRetentionClass))
def test_artifact_cannot_override_policy_deadline(tmp_path: Path, kind: EvidenceRetentionClass) -> None:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    artifact, _ = _artifact_from_compaction(tmp_path, retention_class=kind, started_at=start)
    with pytest.raises(ValueError, match="retention policy"):
        replace(artifact, retention_deadline=start)
    if artifact.retention_deadline is not None:
        with pytest.raises(ValueError, match="retention policy"):
            replace(artifact, retention_deadline=None)


def test_retention_plans_distinguish_provider_recoverable_and_confirmed_expired(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(days=8)
    artifact, _ = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER,
        started_at=started_at,
    )
    requested_at = started_at + timedelta(days=8)

    provider_recoverable = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        provider_delete_confirmed=False,
    )
    confirmed_expired = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        provider_delete_confirmed=True,
    )

    assert provider_recoverable.eligible is True
    assert provider_recoverable.provider_recoverable is True
    assert provider_recoverable.confirmed_expired is False
    assert confirmed_expired.eligible is True
    assert confirmed_expired.provider_recoverable is False
    assert confirmed_expired.confirmed_expired is True
    assert provider_recoverable.tombstone.tombstone_id != confirmed_expired.tombstone.tombstone_id


def test_retention_plans_block_active_hold_reference_and_system_life(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(days=8)
    artifact, _ = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER,
        started_at=started_at,
    )
    requested_at = started_at + timedelta(days=8)
    hold = EvidenceHold(
        schema_version="evidence-preservation-hold/v1",
        hold_id="sha256:" + "a" * 64,
        reason="incident-review",
        actor="operator-1",
        started_at=requested_at - timedelta(minutes=5),
        expires_at=requested_at + timedelta(days=1),
        content_identities=(artifact.content_identity,),
    )

    blocked = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        holds=[hold],
        open_references=["sha256:reference-1"],
        active_run_identifiers=["run-1"],
        active_incident_identifiers=["incident-1"],
        active_reconciliation_identifiers=["recon-1"],
        active_authority_identifiers=["authority-1"],
        active_migration=True,
        active_restore=True,
    )
    system_life_artifact, _ = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.SYSTEM_LIFE_AUTHORITATIVE,
        started_at=started_at,
    )
    system_life_blocked = plan_deletion(
        system_life_artifact,
        requested_at=requested_at,
        requested_by="operator-1",
    )

    assert blocked.eligible is False
    assert "authenticated hold" in blocked.blocked_reasons
    assert "content-identity reference" in blocked.blocked_reasons
    assert "open run incident reconciliation or authority" in blocked.blocked_reasons
    assert "migration in progress" in blocked.blocked_reasons
    assert "restore in progress" in blocked.blocked_reasons
    assert system_life_blocked.eligible is False
    assert "system-life retention" in system_life_blocked.blocked_reasons


def test_deletion_is_idempotent_and_tombstone_stable(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(days=8)
    artifact, _ = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER,
        started_at=started_at,
    )
    raw_path = tmp_path / f"{EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER.value}.jsonl"
    requested_at = started_at + timedelta(days=8)

    first = delete_compacted_evidence(
        raw_path,
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        provider_delete_confirmed=False,
    )
    second = delete_compacted_evidence(
        raw_path,
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        provider_delete_confirmed=False,
    )

    assert first.tombstone.tombstone_id == second.tombstone.tombstone_id
    assert first.raw_deleted is True
    assert second.raw_deleted is False
    assert not raw_path.exists()


def test_bundle_download_verification_and_offline_cache_view(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(days=8)
    artifact, parquet_path = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER,
        started_at=started_at,
    )
    dependency = EvidenceBundleDependency(
        schema_version="evidence-bundle-dependency/v1",
        content_identity=artifact.content_identity,
        schema_identity=artifact.schema_identity,
        byte_length=parquet_path.stat().st_size,
        checksum_sha256=artifact.checksum_sha256,
        source_authority=artifact.source_authority,
        retention_class=artifact.retention_class,
        hold_status="clear",
        causal_complete=artifact.causal_completeness,
        materialized=True,
    )
    bundle_path = tmp_path / "bundle.zip"
    manifest = build_evidence_bundle(
        bundle_path=bundle_path,
        bundle_kind="complete",
        source_authority=artifact.source_authority,
        created_at=started_at + timedelta(days=8),
        completeness="complete",
        dependencies=[dependency],
        files={artifact.content_identity.removeprefix("sha256:") + ".parquet": parquet_path.read_bytes()},
    )
    assert isinstance(manifest, EvidenceBundleManifest)
    assert manifest.checksum_sha256 == hashlib.sha256(bundle_path.read_bytes()).hexdigest()

    cache_root = tmp_path / "cache"
    cached = admit_evidence_bundle(
        bundle_path=bundle_path,
        cache_root=cache_root,
        expected_checksum_sha256=manifest.checksum_sha256,
        cached_from_source="local-studio-download",
        cached_at=started_at + timedelta(days=8, seconds=30),
    )
    assert cached.bundle_path.is_file()
    assert ":" not in cached.bundle_path.name
    assert cached.bundle_path.read_bytes() == bundle_path.read_bytes()
    extra = tmp_path / "extra.zip"
    extra.write_bytes(bundle_path.read_bytes())
    with zipfile.ZipFile(extra, "a") as archive:
        archive.writestr("extra.txt", b"undeclared")
    with pytest.raises(ValueError, match="undeclared"):
        admit_evidence_bundle(bundle_path=extra, cache_root=cache_root,
            expected_checksum_sha256=hashlib.sha256(extra.read_bytes()).hexdigest(),
            cached_from_source="local-studio-download", cached_at=started_at + timedelta(days=9))
    assert cached.bundle_path.read_bytes() == bundle_path.read_bytes()
    assert cached.cached_from_source == "local-studio-download"

    view = view_cached_evidence(
        cached,
        viewed_at=started_at + timedelta(days=9),
        source_time=artifact.retention_started_at,
    )
    assert view["stale"] is True
    assert view["cached_from_source"] == "local-studio-download"
    assert view["source_time"] == artifact.retention_started_at

    tampered = tmp_path / "tampered.zip"
    tampered.write_bytes(bundle_path.read_bytes() + b"x")
    with pytest.raises(ValueError, match="bundle checksum mismatch"):
        admit_evidence_bundle(
            bundle_path=tampered,
            cache_root=cache_root,
            expected_checksum_sha256=manifest.checksum_sha256,
            cached_from_source="local-studio-download",
            cached_at=started_at + timedelta(days=8, seconds=30),
        )


def test_fault_cases_and_concurrent_holds_are_deterministic(tmp_path: Path) -> None:
    started_at = datetime(2026, 8, 25, 8, 0, tzinfo=timezone.utc) - timedelta(days=8)
    artifact, parquet_path = _artifact_from_compaction(
        tmp_path,
        retention_class=EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER,
        started_at=started_at,
    )
    requested_at = started_at + timedelta(days=8)
    raw_path = tmp_path / f"{EvidenceRetentionClass.LOCAL_DIAGNOSTIC_BUFFER.value}.jsonl"

    dependency = EvidenceBundleDependency(
        schema_version="evidence-bundle-dependency/v1",
        content_identity=artifact.content_identity,
        schema_identity=artifact.schema_identity,
        byte_length=parquet_path.stat().st_size,
        checksum_sha256=artifact.checksum_sha256,
        source_authority=artifact.source_authority,
        retention_class=artifact.retention_class,
        hold_status="clear",
        causal_complete=artifact.causal_completeness,
        materialized=True,
    )
    bundle_path = tmp_path / "bundle.zip"
    manifest = build_evidence_bundle(
        bundle_path=bundle_path,
        bundle_kind="complete",
        source_authority=artifact.source_authority,
        created_at=requested_at,
        completeness="complete",
        dependencies=[dependency],
        files={artifact.content_identity.removeprefix("sha256:") + ".parquet": parquet_path.read_bytes()},
    )
    tampered = tmp_path / "tampered-download.zip"
    tampered.write_bytes(bundle_path.read_bytes() + b"x")
    with pytest.raises(ValueError, match="bundle checksum mismatch"):
        admit_evidence_bundle(
            bundle_path=tampered,
            cache_root=tmp_path / "cache",
            expected_checksum_sha256=manifest.checksum_sha256,
            cached_from_source="local-studio-download",
            cached_at=requested_at,
        )

    with pytest.raises(ValueError, match="raw evidence checksum mismatch"):
        compact_lossless_parquet(
            raw_path,
            tmp_path / "interrupted.parquet",
            records=_records(),
            schema=SCHEMA,
            source_authority="official Binance public archive",
            retention_class=EvidenceRetentionClass.TEMPORARY_REBUILDABLE,
            started_at=requested_at,
            expected_raw_checksum_sha256="0" * 64,
        )

    with pytest.raises(ValueError, match="bundle manifest is missing"):
        broken_bundle = tmp_path / "broken-upload.zip"
        with open(broken_bundle, "wb") as handle:
            handle.write(b"not a bundle")
        admit_evidence_bundle(
            bundle_path=broken_bundle,
            cache_root=tmp_path / "cache2",
            expected_checksum_sha256="0" * 64,
            cached_from_source="local-studio-download",
            cached_at=requested_at,
        )

    hold_a = EvidenceHold(
        schema_version="evidence-preservation-hold/v1",
        hold_id="sha256:" + "a" * 64,
        reason="incident-a",
        actor="operator-1",
        started_at=requested_at - timedelta(minutes=1),
        expires_at=requested_at + timedelta(days=1),
        content_identities=(artifact.content_identity,),
    )
    hold_b = EvidenceHold(
        schema_version="evidence-preservation-hold/v1",
        hold_id="sha256:" + "b" * 64,
        reason="incident-b",
        actor="operator-2",
        started_at=requested_at - timedelta(minutes=1),
        expires_at=requested_at + timedelta(days=1),
        content_identities=(artifact.content_identity,),
    )
    concurrent = plan_deletion(
        artifact,
        requested_at=requested_at,
        requested_by="operator-1",
        holds=[hold_a, hold_b],
    )
    assert concurrent.eligible is False
    assert concurrent.blocked_reasons.count("authenticated hold") == 1
