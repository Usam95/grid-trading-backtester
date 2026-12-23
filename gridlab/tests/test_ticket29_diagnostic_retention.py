import hashlib
import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.runtime.diagnostic_retention import (
    DepthIncidentWindows,
    MetricObservation,
    ObservabilityRetention,
    RawDepthBuffer,
    RawDepthFrame,
    verify_depth_window,
)
from gridlab.canonical.events import DomainTime
from gridlab.runtime.health import DiagnosticRecord, HealthDimension, IncidentSeverity
from gridlab.runtime.evidence_archive import EvidenceRetentionClass

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_metrics_keep_full_window_and_hold_without_becoming_authority():
    held = set()
    store = ObservabilityRetention(
        EvidenceRetentionClass.METRICS_120D, max_records=1, held=lambda value: value.name in held
    )
    sample = MetricObservation("latency", (), 1.0, START)
    store.append(sample, now=START)
    with pytest.raises(OSError):
        store.append(sample, now=START)
    held.add("latency")
    store.expire(now=START + timedelta(days=120))
    assert store.records() == (sample,)
    held.clear()
    store.expire(now=START + timedelta(days=120))
    assert store.records() == ()
    with pytest.raises(TypeError):
        store.append({"schema_version": "trading-event/v1"}, now=START)


def test_collected_diagnostics_reject_metrics_and_other_authority():
    store = ObservabilityRetention(EvidenceRetentionClass.COLLECTED_DIAGNOSTICS_30D, max_records=3)
    with pytest.raises(TypeError):
        store.append(MetricObservation("latency", (), 1.0, START), now=START)


def test_collected_diagnostic_expires_at_thirty_days():
    record = DiagnosticRecord(
        "runtime-diagnostic-record/v1",
        HealthDimension.STORAGE,
        IncidentSeverity.INFO,
        "checked",
        "fake",
        "run",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        DomainTime(START),
        (),
    )
    store = ObservabilityRetention(EvidenceRetentionClass.COLLECTED_DIAGNOSTICS_30D, max_records=1)
    store.append(record, now=START)
    store.expire(now=START + timedelta(days=30, microseconds=-1))
    assert store.records() == (record,)
    store.expire(now=START + timedelta(days=30))
    assert store.records() == ()


def test_held_late_metric_is_preserved():
    store = ObservabilityRetention(
        EvidenceRetentionClass.METRICS_120D, max_records=1, held=lambda _: True
    )
    sample = MetricObservation("latency", (), 1.0, START)
    store.append(sample, now=START + timedelta(days=121))
    assert store.records() == (sample,)


def test_depth_gap_is_detected_after_all_frames_expire():
    ring = RawDepthBuffer("ETHUSDT", max_bytes=100)
    ring.append(frame(0))
    assert ring.snapshot(now=START + timedelta(minutes=5)) == ()
    ring.append(frame(2, 6))
    assert ring.incomplete


def frame(sequence, minutes=0, payload=b"raw"):
    return RawDepthFrame(
        "ETHUSDT",
        "generation",
        sequence,
        sequence + 1,
        sequence + 1,
        START + timedelta(minutes=minutes),
        payload,
        hashlib.sha256(payload).hexdigest(),
    )


def test_depth_retains_exact_frames_expires_by_elapsed_time_and_signals_overflow():
    ring = RawDepthBuffer("ETHUSDT", max_bytes=6)
    ring.append(frame(0))
    ring.append(frame(1, 1))
    assert ring.snapshot(now=START + timedelta(minutes=4)) == (frame(0), frame(1, 1))
    with pytest.raises(OSError):
        ring.append(frame(2, 2))
    assert ring.incomplete
    assert ring.snapshot(now=START + timedelta(minutes=5)) == (frame(1, 1),)
    ring.append(frame(2, 5))
    with pytest.raises(ValueError):
        RawDepthFrame("ETHUSDT", "generation", 1, 1, 2, START, b"raw", "wrong")


def test_incident_window_merges_and_verifies_exact_boundary_frames(tmp_path):
    ring = RawDepthBuffer("ETHUSDT", max_bytes=1000)
    windows = DepthIncidentWindows(ring, tmp_path, max_bytes=10000, max_incidents=2, max_windows=1)
    windows.append(frame(0, -6))
    windows.append(frame(1, -4, b"\x00exact\xff"))
    windows.append(frame(2, -1))
    path = windows.trigger("incident_a", at=START, severity="critical", scope="market")
    assert path is not None
    windows.append(frame(3, 1))
    assert (
        windows.trigger(
            "incident_b", at=START + timedelta(minutes=14), severity="warning", scope="order"
        )
        == path
    )
    with pytest.raises(OSError, match="identity capacity"):
        windows.trigger(
            "incident_c", at=START + timedelta(minutes=14), severity="critical", scope="order"
        )
    windows.append(frame(4, 29))
    manifest = verify_depth_window(path, max_bytes=10000)
    assert manifest["complete"] and manifest["incidents"] == ["incident_a", "incident_b"]
    rows = [json.loads(line) for line in (path / "frames.jsonl").read_bytes().splitlines()]
    assert base64.b64decode(rows[0]["payload_base64"]) == b"\x00exact\xff"
    assert rows[-1]["sequence"] == 4
    with pytest.raises(OSError, match="window capacity"):
        windows.trigger(
            "incident_c", at=START + timedelta(minutes=30), severity="critical", scope="order"
        )
    rows[0]["payload_base64"] = base64.b64encode(b"tampered").decode()
    (path / "frames.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(ValueError, match="checksum"):
        verify_depth_window(path, max_bytes=10000)


def test_incident_gaps_and_unrelated_warnings_are_explicit(tmp_path):
    ring = RawDepthBuffer("ETHUSDT", max_bytes=1000)
    windows = DepthIncidentWindows(ring, tmp_path, max_bytes=10000)
    windows.append(frame(0))
    assert windows.trigger("ignored", at=START, severity="warning", scope="ui") is None
    path = windows.trigger(
        "operator", at=START, severity="info", scope="ui", authenticated_operator=True
    )
    windows.append(frame(2, 1))
    windows.gap(START + timedelta(minutes=1), START + timedelta(minutes=2), "persistence_failure")
    windows.seal(now=START + timedelta(minutes=3))
    manifest = verify_depth_window(path, max_bytes=10000)
    assert not manifest["complete"]
    assert {gap["cause"] for gap in manifest["gaps"]} == {
        "missing_pretrigger",
        "depth_discontinuity",
        "persistence_failure",
        "capture_ended_early",
    }
    manifest["complete"] = True
    (path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="contradicts"):
        verify_depth_window(path, max_bytes=10000)
