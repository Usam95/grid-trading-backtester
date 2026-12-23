import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.runtime.diagnostic_retention import (
    MetricObservation,
    ObservabilityRetention,
    RawDepthBuffer,
    RawDepthFrame,
)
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
