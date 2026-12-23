import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.diagnostic_buffer import LocalDiagnosticBuffer
from gridlab.runtime.health import DiagnosticRecord, HealthDimension, IncidentSeverity


def record():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return DiagnosticRecord(
        schema_version="runtime-diagnostic-record/v1",
        dimension=HealthDimension.STORAGE,
        severity=IncidentSeverity.INFO,
        message="storage checked",
        environment="fake",
        run_id="sha256:" + "1" * 64,
        configuration_id=None,
        release_id=None,
        event_id=None,
        command_id=None,
        order_id=None,
        cycle_id=None,
        reconciliation_id=None,
        incident_id=None,
        recorded_at=DomainTime(now),
        fields=(),
    )


def test_rotation_and_retention_only_manage_diagnostic_files(tmp_path):
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    unrelated = tmp_path / "journal.jsonl"
    unrelated.write_text("authoritative")
    buffer = LocalDiagnosticBuffer(tmp_path, "process1", clock=lambda: now[0])
    buffer.append(record())
    now[0] += timedelta(hours=24)
    buffer.append(record())
    closed = list(tmp_path.glob("*.gz"))
    assert len(closed) == 1
    assert json.loads(gzip.decompress(closed[0].read_bytes()))["message"] == "storage checked"
    buffer.close()
    now[0] += timedelta(days=8)
    buffer.cleanup()
    assert not list(tmp_path.glob("*.gz"))
    assert unrelated.read_text() == "authoritative"


def test_size_rotation_and_hold(tmp_path):
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    held = set()
    buffer = LocalDiagnosticBuffer(
        tmp_path,
        "process2",
        clock=lambda: now[0],
        segment_bytes=1000,
        total_bytes=5000,
        held=lambda p: p in held,
    )
    buffer.append(record())
    buffer.append(record())
    buffer.append(record())
    closed = list(tmp_path.glob("*.gz"))
    assert closed
    held.update(closed)
    buffer.close()
    now[0] += timedelta(days=8)
    buffer.cleanup()
    assert all(p.exists() for p in closed)


def test_incomplete_raw_is_never_deleted(tmp_path):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    buffer = LocalDiagnosticBuffer(tmp_path, "process3", clock=lambda: now)
    buffer.append(record())
    raw = buffer.active
    assert raw is not None
    raw.write_bytes(b'{"partial"')
    with pytest.raises(ValueError):
        buffer.close()
    buffer.cleanup()
    assert raw.exists()


def test_diagnostic_sink_rejects_non_diagnostic_authority(tmp_path):
    buffer = LocalDiagnosticBuffer(tmp_path, "process4")
    with pytest.raises(TypeError):
        buffer.append({"schema_version": "trading-event/v1"})
    assert not list(tmp_path.iterdir())


def test_protected_capacity_refuses_repeated_writes_without_growth(tmp_path):
    buffer = LocalDiagnosticBuffer(
        tmp_path, "process5", segment_bytes=1000, total_bytes=1100, held=lambda _: True
    )
    protected = tmp_path / "protected.bin"
    protected.write_bytes(b"x" * 1000)
    for _ in range(3):
        with pytest.raises(OSError, match="capacity"):
            buffer.append(record())
    assert list(tmp_path.iterdir()) == [protected]
    assert protected.stat().st_size == 1000


def test_compression_capacity_failure_preserves_active_without_growth(tmp_path):
    buffer = LocalDiagnosticBuffer(
        tmp_path, "process6", segment_bytes=1000, total_bytes=1100, held=lambda _: True
    )
    buffer.append(record())
    active = buffer.active
    assert active is not None
    (tmp_path / "protected.bin").write_bytes(b"x" * (1100 - active.stat().st_size))
    size = active.stat().st_size
    for _ in range(3):
        with pytest.raises(OSError, match="capacity"):
            buffer.close()
        assert buffer.active == active
        assert active.stat().st_size == size
    assert not list(tmp_path.glob("*.gz"))


def test_cleanup_rejects_oversized_expanded_segment(tmp_path):
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    buffer = LocalDiagnosticBuffer(
        tmp_path, "process7", clock=lambda: now[0], segment_bytes=1000, total_bytes=5000
    )
    buffer.append(record())
    buffer.close()
    closed = next(tmp_path.glob("*.gz"))
    closed.write_bytes(gzip.compress(b"x" * 1001))
    now[0] += timedelta(days=8)
    with pytest.raises(ValueError, match="expanded"):
        buffer.cleanup()
    assert closed.exists()
