"""Focused tests for the synthetic recorded-workload matrix."""

import importlib.util
from pathlib import Path
import sys

import pytest
from gridlab.runtime.hourly_capture import HourlyCapture


MODULE = Path(__file__).with_name("recorded_matrix.py")
spec = importlib.util.spec_from_file_location("recorded_matrix", MODULE)
recorded_matrix = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(recorded_matrix)


def test_concurrent_modes_write_and_recover_real_gzip_and_wal(tmp_path):
    result = recorded_matrix._run_scenario(
        HourlyCapture, root=tmp_path, paper=1, testnet=1,
        rows=120, burst=30, slow_ms=1,
    )

    assert result["paper_recorders"] == result["testnet_recorders"] == 1
    assert result["synthetic_records"] == result["sqlite_rows"] == 240
    assert result["online_backup_attempted"] is True
    assert result["online_backup_rows"] >= 0
    assert result["records_per_second"] > 0
    assert result["recovery_seconds"] >= 0
    assert all(item["peak_wal_bytes"] > 0 for item in result["recorder_metrics"])
    for mode in ("paper", "testnet"):
        folder = tmp_path / mode / "recorder-1"
        assert (folder / "capture" / "segments.json").is_file()
        assert (folder / "online-backup.sqlite3").is_file()
        assert len(list((folder / "capture").glob("*.jsonl.gz"))) == 2
        assert len(list((folder / "events.sqlite3").parent.glob("events.sqlite3*"))) >= 1


def test_cli_requires_explicit_absolute_release_path(monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(MODULE), "relative-release"])
    with pytest.raises(SystemExit) as error:
        recorded_matrix.main()
    assert error.value.code == 2
