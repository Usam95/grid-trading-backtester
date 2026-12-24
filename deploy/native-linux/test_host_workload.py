"""Focused tests for the disposable host workload fixture."""

from pathlib import Path
import sys

import pytest


import host_workload

MODULE = Path(host_workload.__file__)


def test_comparison_rejects_equal_count_corruption(tmp_path):
    db = host_workload._open_db(tmp_path / "test.sqlite3")
    try:
        db.execute("INSERT INTO events VALUES(0,0,?)", (b"original",))
        host_workload._compare(db, [b"original"])
        with pytest.raises(ValueError, match="payload"):
            host_workload._compare(db, [b"modified"])
        with pytest.raises(ValueError):
            host_workload._compare(db, [])
    finally:
        db.close()


def test_utc_parser_requires_utc_offset():
    assert host_workload._utc("2026-12-24T12:00:00Z").isoformat() == "2026-12-24T12:00:00+00:00"
    with pytest.raises(ValueError, match="must be UTC"):
        host_workload._utc("2026-12-24T12:00:00+01:00")


def test_fixture_rejects_unapproved_modes_before_creating_state(tmp_path):
    from datetime import datetime, timedelta, timezone

    start = datetime.now(timezone.utc) + timedelta(minutes=1)
    with pytest.raises(ValueError, match="mode must be paper or testnet"):
        host_workload.run("live", tmp_path / "state", 1, start, start + timedelta(minutes=1))
    assert not (tmp_path / "state").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="kill/recovery fixture uses Linux process semantics")
def test_killed_writer_leaves_verified_prefix_and_recoverable_wal(tmp_path):
    result = host_workload._kill_recovery(tmp_path)

    assert result["exit_code"] != 0
    assert result["recovery_evidence_verified"]
    assert result["sqlite_integrity"] == "ok"
    assert result["sqlite_rows_recovered"] == 2
    assert result["sealed_capture_prefix_rows"] == 1
    assert result["capture_complete"] is False
    assert result["recovery_seconds"] >= 0
    assert result["resume_authorized"] is False


def test_cli_rejects_relative_workdir(monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(MODULE), "--mode", "paper", "--workdir", "relative",
                                       "--recorders", "1", "--start-utc", "2026-12-24T12:00:00Z",
                                       "--close-utc", "2026-12-24T13:00:00Z"])
    with pytest.raises(SystemExit) as error:
        host_workload.main()
    assert error.value.code == 2
