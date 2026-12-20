"""Real subprocess termination coverage for backup and restore publication."""

from __future__ import annotations

import sqlite3
import subprocess
import sys

from gridlab.runtime.testnet_report_liveness import (
    capture_testnet_local_backup,
    verify_testnet_backup_for_restore,
)
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store


def _backup_args(bundle):
    return {
        "expected_account_scope_id": bundle.account_scope_id,
        "expected_campaign_id": bundle.campaign_id,
        "expected_generation_id": bundle.generation_id,
        "expected_manifest_id": bundle.manifest_id,
    }


def test_process_death_during_backup_publishes_no_partial_backup_then_restart_succeeds(tmp_path):
    source = tmp_path / "source.sqlite3"
    manifest, _ = _open_store(source, _manifest())
    output = tmp_path / "backups"
    script = r"""
import os, sys
from pathlib import Path
from datetime import datetime, timezone
import gridlab.runtime.testnet_report_liveness as backup
from gridlab.canonical.events import DomainTime
original = backup._snapshot_identity
calls = 0
def interrupt(connection):
    global calls
    calls += 1
    # Source snapshot and SQLite backup have completed; terminate while the
    # unpublicized temporary database is being verified.
    if calls == 2:
        os._exit(79)
    return original(connection)
backup._snapshot_identity = interrupt
backup.capture_testnet_local_backup(Path(sys.argv[1]), Path(sys.argv[2]),
    captured_at=DomainTime(datetime(2026, 12, 11, tzinfo=timezone.utc)), pages_per_step=1)
"""
    result = subprocess.run([sys.executable, "-c", script, str(source), str(output)], timeout=30)
    assert result.returncode == 79
    assert not list(output.glob("*.json"))
    assert not list(output.glob("*.sqlite3"))
    with sqlite3.connect(source) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)

    bundle = capture_testnet_local_backup(
        source, output, captured_at=NOW, pages_per_step=1, compression="gzip",
    )
    restored_path = tmp_path / "restored.sqlite3"
    restored = verify_testnet_backup_for_restore(
        bundle.manifest_path, **_backup_args(bundle), restore_to=restored_path,
    )
    assert restored.restored_path == restored_path
    with sqlite3.connect(restored_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_process_death_during_restore_never_publishes_target_then_restart_restores(tmp_path):
    source = tmp_path / "source.sqlite3"
    manifest, _ = _open_store(source, _manifest())
    bundle = capture_testnet_local_backup(
        source, tmp_path / "backups", captured_at=NOW, pages_per_step=1, compression="gzip",
    )
    target = tmp_path / "restored.sqlite3"
    script = r"""
import os, sys
from pathlib import Path
import gridlab.runtime.testnet_report_liveness as backup
original = backup._decompress_gzip
def interrupt(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(80)
backup._decompress_gzip = interrupt
backup.verify_testnet_backup_for_restore(Path(sys.argv[1]),
    expected_account_scope_id=sys.argv[2], expected_campaign_id=sys.argv[3],
    expected_generation_id=sys.argv[4], expected_manifest_id=sys.argv[5],
    restore_to=Path(sys.argv[6]))
"""
    result = subprocess.run([
        sys.executable, "-c", script, str(bundle.manifest_path), bundle.account_scope_id,
        bundle.campaign_id, bundle.generation_id, manifest.manifest_id, str(target),
    ], timeout=30)
    assert result.returncode == 80
    assert not target.exists()
    restored = verify_testnet_backup_for_restore(
        bundle.manifest_path, **_backup_args(bundle), restore_to=target,
    )
    assert restored.restored_path == target
    assert not list(tmp_path.glob(".testnet-restore-*.partial"))
    with sqlite3.connect(target) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
