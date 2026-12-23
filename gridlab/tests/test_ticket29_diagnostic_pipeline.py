import json
import threading
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.diagnostic_buffer import LocalDiagnosticBuffer
from gridlab.runtime.health import (
    DiagnosticRecord, DiagnosticRetentionPolicy, DiagnosticRing, HealthDimension, IncidentSeverity,
)


def record(message="observed"):
    return DiagnosticRecord(
        schema_version="runtime-diagnostic-record/v1", dimension=HealthDimension.STORAGE,
        severity=IncidentSeverity.INFO, message=message, environment="fake", run_id="run",
        configuration_id=None, release_id=None, event_id=None, command_id=None,
        order_id=None, cycle_id=None, reconciliation_id=None, incident_id=None,
        recorded_at=DomainTime(datetime(2026, 1, 1, tzinfo=timezone.utc)), fields=(),
    )


def policy():
    return DiagnosticRetentionPolicy("runtime-diagnostic-retention-policy/v1", 2, 1)


def test_optional_sink_failure_is_bounded_and_does_not_stop_ring():
    class Sink:
        broken = True

        def append(self, item):
            if self.broken:
                raise OSError("secret message")

        def close(self):
            raise OSError("secret close")

    sink = Sink()
    ring = DiagnosticRing(policy(), sink=sink)
    for _ in range(3):
        ring.append(record())
        ring._queue.join()
    assert len(ring.records()) == 2
    health = ring.sink_health()
    assert (health.write_failures, health.consecutive_failures, health.last_error_type) == (3, 3, "OSError")
    assert "secret" not in repr(health)
    sink.broken = False
    ring.append(record())
    ring._queue.join()
    assert ring.sink_health().consecutive_failures == 0
    ring.close_sink()
    assert ring.sink_health().write_failures == 4
    assert not ring.sink_health().configured
    with pytest.raises(TypeError):
        ring.append({"schema": "trading-event"})


def test_local_sink_serializes_redacted_message_and_preserves_partial_frame(tmp_path):
    sink = LocalDiagnosticBuffer(tmp_path, "process")
    ring = DiagnosticRing(policy(), sink=sink)
    ring.append(record("Bearer abcdef1234567890"))
    ring._queue.join()
    assert sink.active is not None
    assert json.loads(sink.active.read_text())["message"] == "[REDACTED]"
    sink.active.write_bytes(b'{"partial"')
    ring.append(record())
    ring._queue.join()
    assert sink.active.read_bytes() == b'{"partial"'
    assert ring.sink_health().last_error_type == "ValueError"
    ring.close_sink()
    assert sink.active.exists()


def test_slow_sink_cannot_block_producer_and_queue_is_bounded():
    entered, release = threading.Event(), threading.Event()

    class SlowSink:
        def append(self, item):
            entered.set()
            assert release.wait(5)

        def close(self):
            pass

    ring = DiagnosticRing(policy(), sink=SlowSink())
    try:
        ring.append(record())
        assert entered.wait(2)
        for _ in range(10):
            ring.append(record())
        assert ring.sink_health().dropped_records == 8
        assert len(ring.records()) == 2
    finally:
        release.set()
        ring.close_sink()
