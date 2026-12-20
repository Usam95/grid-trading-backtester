"""Exercise file-backed SQLite behavior, including a real unclean process exit."""
from contextlib import closing
import os
import sqlite3
import subprocess
import sys
import pytest

from gridlab.runtime.testnet_campaign_control import CampaignBlocked, new_campaign_journal


def test_new_journal_preserves_previous_files_and_refuses_unpatched_sqlite(tmp_path, monkeypatch):
    path = tmp_path / "campaign.sqlite3"
    monkeypatch.setenv("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "wal")
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 49, 1))
    with pytest.raises(CampaignBlocked, match="SQLite"):
        with new_campaign_journal(path):
            pytest.fail("unpatched WAL was allowed")
    assert not path.exists()
    monkeypatch.setenv("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "delete")
    for suffix in ("-wal", "-shm", "-journal", ""):
        root = tmp_path / ("case" + suffix)
        root.mkdir()
        target = root / path.name
        prior = root / (path.name + suffix)
        prior.write_bytes(b"untouched")
        with pytest.raises(CampaignBlocked):
            with new_campaign_journal(target):
                pytest.fail("prior state reused")
        assert prior.read_bytes() == b"untouched"


def test_remote_drive_refused_before_creation(tmp_path, monkeypatch):
    import ctypes

    monkeypatch.setenv("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "wal")
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 55, 0))
    if os.name == "nt":
        monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda root: 4)
    target = tmp_path / "test.sqlite"
    with pytest.raises(CampaignBlocked, match="local storage"):
        with new_campaign_journal(target):
            pytest.fail("unverified storage accepted")
    assert not target.exists()


def test_journal_lifetime_across_transient_writers(tmp_path):
    database = tmp_path / "campaign.sqlite3"
    with new_campaign_journal(database) as mode:
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("CREATE TABLE sample(id INTEGER)")
        if mode == "wal":
            assert (tmp_path / "campaign.sqlite3-wal").stat().st_size > 0
        with closing(sqlite3.connect(database)) as reader:
            assert reader.execute("SELECT count(*) FROM sample").fetchone() == (0,)
    assert not (tmp_path / "campaign.sqlite3-wal").exists()


def test_journal_recovery_keeps_committed_rows_only(tmp_path):
    path = tmp_path / "campaign.sqlite3"
    expected = os.environ.get("GRIDLAB_TESTNET_CAMPAIGN_JOURNAL", "delete")
    script = """
import os, sqlite3, sys
from pathlib import Path
from gridlab.runtime.testnet_campaign_control import new_campaign_journal
path = Path(sys.argv[1])
with new_campaign_journal(path) as mode:
    writer = sqlite3.connect(path)
    assert writer.execute("PRAGMA journal_mode").fetchone()[0] == mode == sys.argv[2]
    assert writer.execute("PRAGMA synchronous").fetchone()[0] >= 2
    writer.execute("CREATE TABLE fills(id TEXT PRIMARY KEY)")
    writer.execute("INSERT INTO fills VALUES ('committed')")
    writer.commit()
    writer.execute("INSERT INTO fills VALUES ('uncommitted')")
    os._exit(73)
"""
    result = subprocess.run([sys.executable, "-c", script, str(path), expected], timeout=30)
    assert result.returncode == 73
    if expected == "wal":
        assert (tmp_path / "campaign.sqlite3-wal").stat().st_size > 0
    with closing(sqlite3.connect(path)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert restored.execute("SELECT id FROM fills").fetchall() == [("committed",)]
        with closing(sqlite3.connect(tmp_path / "backup.sqlite3")) as target:
            restored.backup(target)
            assert target.execute("SELECT id FROM fills").fetchall() == [("committed",)]
