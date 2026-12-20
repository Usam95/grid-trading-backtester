from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_liveness import (
    TestnetBackupError,
    TestnetReportLiveness,
    assess_testnet_report_liveness,
    capture_testnet_local_backup,
    verify_testnet_backup_for_restore,
)
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store


def test_bounded_backup_restore_verification_and_quiet_source_liveness(tmp_path: Path) -> None:
    source = tmp_path / "source.sqlite3"
    manifest, _ = _open_store(source, _manifest())
    artifact_dir = tmp_path / "backup"
    backup = capture_testnet_local_backup(
        source, artifact_dir, captured_at=NOW, max_bytes=8 * 1024 * 1024, pages_per_step=1,
    )
    assert backup.artifact_path.is_file() and backup.manifest_path.is_file()
    raw_manifest = json.loads(backup.manifest_path.read_text(encoding="utf-8"))
    assert str(source) not in json.dumps(raw_manifest)
    assert not any(key in json.dumps(raw_manifest).lower() for key in ("api_key", "api_secret", "password"))
    verified = verify_testnet_backup_for_restore(
        backup.manifest_path,
        expected_account_scope_id=backup.account_scope_id,
        expected_campaign_id=backup.campaign_id,
        expected_generation_id=backup.generation_id,
        expected_manifest_id=manifest.manifest_id,
    )
    assert verified.backup_id == backup.backup_id
    assert verified.allocation_positions == backup.allocation_positions
    with pytest.raises(TestnetBackupError, match="another account scope"):
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id="different-scope",
            expected_campaign_id=backup.campaign_id,
            expected_generation_id=backup.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )

    with backup.artifact_path.open("ab") as artifact:
        artifact.write(b"tamper")
    with pytest.raises(TestnetBackupError, match="checksum or length"):
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id=backup.account_scope_id,
            expected_campaign_id=backup.campaign_id,
            expected_generation_id=backup.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )

    bounded_dir = tmp_path / "bounded"
    with pytest.raises(TestnetBackupError, match="byte limit"):
        capture_testnet_local_backup(source, bounded_dir, captured_at=NOW, max_bytes=1024)
    assert not list(bounded_dir.glob("*.sqlite3"))
    assert not list(bounded_dir.glob("*.json"))

    now = DomainTime(NOW.value + timedelta(minutes=5))
    quiet = assess_testnet_report_liveness(
        now=now,
        heartbeat_at=DomainTime(NOW.value + timedelta(minutes=4, seconds=30)),
        heartbeat_healthy=True,
        heartbeat_max_age=timedelta(seconds=60),
        source_observed_at=DomainTime(NOW.value + timedelta(minutes=4)),
        source_synchronized=True,
        source_quiet=True,
        source_max_age=timedelta(minutes=2),
    )
    assert quiet.status is TestnetReportLiveness.QUIET_SYNCHRONIZED
    assert quiet.report_allowed
    stale = assess_testnet_report_liveness(
        now=now,
        heartbeat_at=DomainTime(NOW.value + timedelta(minutes=3)),
        heartbeat_healthy=True,
        heartbeat_max_age=timedelta(seconds=60),
        source_observed_at=DomainTime(NOW.value + timedelta(minutes=4)),
        source_synchronized=True,
        source_quiet=True,
        source_max_age=timedelta(minutes=2),
    )
    assert stale.status is TestnetReportLiveness.HEARTBEAT_STALE
    assert not stale.report_allowed

    with sqlite3.connect(source) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_gzip_backup_is_sealed_and_bounded_before_restore(tmp_path: Path) -> None:
    source = tmp_path / "source.sqlite3"
    manifest, _ = _open_store(source, _manifest())
    backup = capture_testnet_local_backup(
        source, tmp_path / "compressed", captured_at=NOW,
        max_bytes=8 * 1024 * 1024, pages_per_step=1, compression="gzip",
    )

    assert backup.compression == "gzip"
    assert backup.schema_version == "testnet-local-backup/v2"
    assert backup.artifact_path.name.endswith(".sqlite3.gz")
    assert backup.raw_byte_length is not None and backup.raw_byte_length > backup.byte_length
    assert backup.raw_checksum_sha256 is not None
    raw_manifest = json.loads(backup.manifest_path.read_text(encoding="utf-8"))
    assert raw_manifest["compression"] == "gzip"
    assert raw_manifest["raw_checksum_sha256"] == backup.raw_checksum_sha256

    restored_database = tmp_path / "restored.sqlite3"
    verified = verify_testnet_backup_for_restore(
        backup.manifest_path,
        expected_account_scope_id=backup.account_scope_id,
        expected_campaign_id=backup.campaign_id,
        expected_generation_id=backup.generation_id,
        expected_manifest_id=manifest.manifest_id,
        restore_to=restored_database,
    )
    assert verified.backup_id == backup.backup_id
    assert verified.raw_byte_length == backup.raw_byte_length
    assert verified.allocation_positions == backup.allocation_positions
    assert verified.restored_path == restored_database
    with sqlite3.connect(restored_database) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute(
            "SELECT manifest_id FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone() == (manifest.manifest_id,)

    with pytest.raises(TestnetBackupError, match="already exists"):
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id=backup.account_scope_id,
            expected_campaign_id=backup.campaign_id,
            expected_generation_id=backup.generation_id,
            expected_manifest_id=manifest.manifest_id,
            restore_to=restored_database,
        )

    with pytest.raises(TestnetBackupError, match="decompressed backup"):
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id=backup.account_scope_id,
            expected_campaign_id=backup.campaign_id,
            expected_generation_id=backup.generation_id,
            expected_manifest_id=manifest.manifest_id,
            max_bytes=backup.byte_length,
        )
    assert not list((tmp_path / "compressed").glob(".testnet-restore-verify-*.partial"))

    with backup.artifact_path.open("ab") as artifact:
        artifact.write(b"tamper")
    corrupt_restore_target = tmp_path / "corrupt-restore.sqlite3"
    with pytest.raises(TestnetBackupError, match="checksum or length"):
        verify_testnet_backup_for_restore(
            backup.manifest_path,
            expected_account_scope_id=backup.account_scope_id,
            expected_campaign_id=backup.campaign_id,
            expected_generation_id=backup.generation_id,
            expected_manifest_id=manifest.manifest_id,
            restore_to=corrupt_restore_target,
        )
    assert not corrupt_restore_target.exists()
