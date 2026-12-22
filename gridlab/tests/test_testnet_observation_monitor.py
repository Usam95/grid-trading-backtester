from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.runtime.testnet_observation_monitor import (
    ObservationEvidence,
    TestnetObservationMonitor,
)


class FakeTime:
    def __init__(self) -> None:
        self.monotonic = 100.0
        self.wall = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)

    def advance(self, seconds: float) -> None:
        self.monotonic += seconds
        self.wall = datetime.fromtimestamp(self.wall.timestamp() + seconds, timezone.utc)


def evidence(value: str, *reasons: str) -> ObservationEvidence:
    return ObservationEvidence(value, reasons)  # type: ignore[arg-type]


@pytest.mark.parametrize("shorter", ["shared", "ETHUSDT"])
def test_campaign_identity_and_earliest_validity_survive_heartbeat(tmp_path, shorter):
    clock = FakeTime()
    start = clock.wall
    identity = dict(
        campaign_id="fixture",
        generation_id="generation",
        manifest_id="manifest",
        source_revision="revision",
    )
    path = tmp_path / "readiness.json"
    monitor = TestnetObservationMonitor(
        path,
        ("BTCUSDT", "ETHUSDT"),
        started_at_utc=start,
        executable_campaign=True,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=3,
        checkpoint_seconds=1,
        **identity,
    )
    initial = monitor.snapshot()
    assert initial["valid_until_utc"] == start.isoformat()
    assert set(initial["current_states"].values()) == {"unknown"}
    ready = evidence("ready")
    monitor.sample(ready, {"BTCUSDT": ready, "ETHUSDT": ready})
    first = json.loads(path.read_text())
    assert all(first[key] == value for key, value in identity.items())
    assert first["valid_until_utc"] == (start + timedelta(seconds=1.25)).isoformat()
    # A shorter lifetime must publish even when every classification is unchanged.
    clock.advance(0.125)
    origin = clock.monotonic
    stamp = clock.wall
    clock.advance(0.125)
    fresh = {
        key: ObservationEvidence("ready", valid_for_seconds=0.625 if key == shorter else 2)
        for key in ("shared", "BTCUSDT", "ETHUSDT")
    }
    monitor.sample(fresh.pop("shared"), fresh, evidence_at_monotonic=origin, observed_at_utc=stamp)
    expiry = (start + timedelta(seconds=0.75)).isoformat()
    assert json.loads(path.read_text())["valid_until_utc"] == expiry
    clock.advance(0.5)
    monitor.heartbeat()
    expired = json.loads(path.read_text())
    assert expired["valid_until_utc"] == expiry
    assert expired["current_states"].keys() == expired["current_reasons"].keys()
    assert expired["current_states"][shorter] == "unknown"
    assert expired["current_reasons"][shorter] == ["source_expired"]
    clock.advance(0.25)
    monitor.sample(evidence("refused", "stop"), {"ETHUSDT": ready, "BTCUSDT": ready})
    assert json.loads(path.read_text())["current_states"]["shared"] == "refused"
    checkpoint = json.loads((tmp_path / "readiness.checkpoint-00001.json").read_text())
    assert all(checkpoint[key] == value for key, value in identity.items())
    monitor.finish()
    terminal = json.loads(path.read_text())
    assert all(terminal[key] == value for key, value in identity.items())
    assert terminal["valid_until_utc"] == clock.wall.isoformat()


def test_validity_never_outlives_deadline_or_uses_delayed_wall_clock(tmp_path):
    clock = FakeTime()
    start = clock.wall
    monitor = TestnetObservationMonitor(
        tmp_path / "readiness.json",
        ("ETHUSDT",),
        started_at_utc=start,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=2,
        checkpoint_seconds=2,
    )
    clock.advance(1.5)
    clock.wall += timedelta(seconds=2)
    monitor.sample(evidence("ready"), {"ETHUSDT": evidence("ready")})
    snapshot = monitor.snapshot()
    assert "campaign_id" not in snapshot
    assert snapshot["valid_until_utc"] == snapshot["deadline_at_utc"]


def test_background_status_failure_cannot_grant_campaign_readiness(tmp_path, monkeypatch):
    import threading

    clock = FakeTime()
    path = tmp_path / "readiness.json"
    monitor = TestnetObservationMonitor(
        path,
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        executable_campaign=True,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=1,
        checkpoint_seconds=1,
        background_status=True,
    )
    attempted = threading.Event()
    original = monitor._atomic_write

    def fail(destination, payload):
        if destination == path and payload["state"] == "running":
            attempted.set()
            raise OSError("fixture")
        original(destination, payload)

    monkeypatch.setattr(monitor, "_atomic_write", fail)
    monitor.sample(evidence("ready"), {"BTCUSDT": evidence("ready")})
    assert attempted.wait(2)
    clock.advance(1)
    monitor.finish("deadline")
    assert monitor.snapshot()["write_failures"] == 1
    assert json.loads(path.read_text())["monitor_error"] == "OSError"
    assert not monitor._writer.is_alive()


def test_slow_live_flush_cannot_block_sampling_or_overwrite_terminal(tmp_path, monkeypatch):
    import threading

    clock = FakeTime()
    path = tmp_path / "readiness.json"
    monitor = TestnetObservationMonitor(
        path,
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        executable_campaign=True,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=3,
        checkpoint_seconds=3,
        background_status=True,
    )
    entered, release = threading.Event(), threading.Event()
    writes = []
    original = monitor._atomic_write

    def stall(destination, payload):
        if destination == path and payload["state"] == "running":
            writes.append(payload["samples"])
            entered.set()
            assert release.wait(5)
        original(destination, payload)

    monkeypatch.setattr(monitor, "_atomic_write", stall)
    ready = evidence("ready")
    try:
        for i in range(6):
            monitor.sample(ready, {"BTCUSDT": ready})
            assert entered.wait(1)
            clock.advance(0.5)
        assert monitor.snapshot()["readiness"]["intersection"]["ready"] == 3
    finally:
        release.set()
    monitor.finish("deadline")
    assert writes in ([1], [1, 6])
    assert json.loads(path.read_text())["state"] == "terminal"
    assert json.loads((tmp_path / "readiness.terminal.json").read_text())["samples"] == 6
    assert json.loads((tmp_path / "readiness.checkpoint-00003.json").read_text())["samples"] == 6


def test_executable_samples_batch_only_unchanged_fresh_publications(tmp_path):
    clock = FakeTime()
    path = tmp_path / "readiness.json"
    monitor = TestnetObservationMonitor(
        path,
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        executable_campaign=True,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    ready = evidence("ready")
    for i in range(4):
        monitor.sample(ready, {"BTCUSDT": ready})
        clock.advance(0.125)
    assert monitor.snapshot()["samples"] == 4
    assert json.loads(path.read_text())["samples"] == 1
    monitor.sample(ready, {"BTCUSDT": ready})
    assert json.loads(path.read_text())["samples"] == 5
    clock.advance(0.05)
    monitor.sample(evidence("refused", "account_stop"), {"BTCUSDT": ready})
    assert json.loads(path.read_text())["current_reasons"]["shared"] == ["account_stop"]
    clock.advance(0.05)
    monitor.sample(ready, {"BTCUSDT": ObservationEvidence("ready", valid_for_seconds=0.02)})
    clock.advance(0.03)
    monitor.heartbeat()
    assert json.loads(path.read_text())["current_reasons"]["BTCUSDT"] == ["source_expired"]
    assert monitor.snapshot()["readiness"]["intersection"]["unknown"] == pytest.approx(0.01)


def test_watchdog_advances_without_replacing_fresh_status_until_expiry(tmp_path):
    clock = FakeTime()
    path = tmp_path / "readiness.json"
    monitor = TestnetObservationMonitor(
        path,
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        executable_campaign=True,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    monitor.sample(
        evidence("ready"), {"BTCUSDT": ObservationEvidence("ready", valid_for_seconds=0.4)}
    )
    before = path.read_bytes()
    clock.advance(0.25)
    monitor.heartbeat()
    assert monitor.snapshot()["readiness"]["intersection"]["ready"] == 0.25
    assert path.read_bytes() == before
    clock.advance(0.25)
    monitor.heartbeat()
    expired = json.loads(path.read_text())
    assert expired["readiness"]["intersection"]["ready"] == 0.4
    assert expired["readiness"]["intersection"]["unknown"] == 0.1
    assert expired["current_reasons"]["BTCUSDT"] == ["source_expired"]
    assert expired["samples"] == 1


def test_six_hour_scorer_reconciles_every_hour_across_five_symbols(tmp_path, monkeypatch):
    clock = FakeTime()
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
    monitor = TestnetObservationMonitor(
        tmp_path / "r.json",
        symbols,
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=21600,
        checkpoint_seconds=300,
    )
    # Accelerate scoring only. Keep real checkpoint and terminal writes.
    monkeypatch.setattr(monitor, "_write_heartbeat", lambda elapsed: None)
    ready = evidence("ready")
    for second in range(21600):
        grids = dict.fromkeys(symbols, ready)
        if second % 3600 < 30:
            grids["BTCUSDT"] = evidence("refused", "book_stale")
        monitor.sample(ready, grids)
        clock.advance(1)
    monitor.finish("deadline")
    final = json.loads((tmp_path / "r.terminal.json").read_text())
    assert final["checkpoint_count"] == 72
    assert len(final["hourly_deltas"]) == 6
    for hour in final["hourly_deltas"]:
        for key in (*symbols, "intersection", "shared"):
            refused = 30 if key in ("BTCUSDT", "intersection") else 0
            counts = hour["readiness"][key]
            assert (counts["ready"], counts["refused"], counts["unknown"]) == (
                3600 - refused,
                refused,
                0,
            )
    assert final["readiness"]["intersection"]["passes_threshold"]


def test_sub_microsecond_unknown_is_not_rounded_into_qualification(tmp_path):
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "r.json",
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=1,
        checkpoint_seconds=1,
    )
    clock.advance(0.0000002)
    monitor.sample(evidence("ready"), {"BTCUSDT": evidence("ready")})
    clock.advance(1)
    monitor.finish("deadline")
    assert not monitor.snapshot()["readiness"]["intersection"]["passes_threshold"]


def test_collection_delay_consumes_evidence_lifetime(tmp_path):
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "r.json",
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    origin = clock.monotonic
    clock.advance(1)
    monitor.sample(
        evidence("ready"),
        {"BTCUSDT": ObservationEvidence("ready", valid_for_seconds=0.5)},
        evidence_at_monotonic=origin,
    )
    clock.advance(1)
    monitor.heartbeat()
    result = monitor.snapshot()["readiness"]
    assert result["BTCUSDT"]["unknown"] == 2
    assert result["shared"]["ready"] == 0.25


def test_source_expiry_and_component_incidents_are_independent(tmp_path):
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "r.json",
        ("BTCUSDT", "ETHUSDT"),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=4,
        checkpoint_seconds=2,
    )
    ready = evidence("ready")
    grids = {"BTCUSDT": ObservationEvidence("ready", valid_for_seconds=0.25), "ETHUSDT": ready}
    monitor.sample(
        ready, grids, components={"clock": ready, "account": evidence("refused", "balance_gap")}
    )
    clock.advance(1)
    monitor.sample(ready, {k: ready for k in grids}, components={"clock": ready, "account": ready})
    clock.advance(2)
    monitor.heartbeat()
    observed = monitor.snapshot()
    assert observed["current_reasons"]["shared"] == ["sample_expired"]
    assert observed["readiness"]["intersection"]["ready"] == 1.5
    assert observed["readiness"]["ETHUSDT"]["ready"] == 2.25
    assert observed["health"]["account"]["refused"] == 1
    assert observed["health"]["account"]["recovery_p95_seconds"] == 1
    assert observed["health"]["clock"]["unknown"] == 0.75
    with pytest.raises(ValueError):
        monitor.sample(ready, grids, completed_at_monotonic=100)
    monitor.finish("deadline")
    final = json.loads((tmp_path / "r.json").read_text())
    assert final["health"]["account"]["unknown"] == 1.75
    assert not final["readiness"]["intersection"]["passes_threshold"]


def test_nominal_monitor_uses_start_evidence_and_never_credits_a_delayed_sample(tmp_path):
    clock = FakeTime()
    origin = clock.monotonic
    start = clock.wall
    clock.advance(0.3)
    monitor = TestnetObservationMonitor(
        tmp_path / "start.json",
        ("BTCUSDT",),
        started_at_utc=start,
        started_at_monotonic=origin,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=3,
        checkpoint_seconds=1,
    )
    ready = evidence("ready")
    monitor.sample(ready, {"BTCUSDT": ready}, completed_at_monotonic=origin, observed_at_utc=start)
    clock.advance(0.7)
    monitor.sample(ready, {"BTCUSDT": ready})
    clock.advance(1)
    monitor.sample(ready, {"BTCUSDT": ready})
    clock.advance(1)
    monitor.finish("deadline")
    result = monitor.snapshot()
    assert result["readiness"]["intersection"]["passes_threshold"]
    assert result["readiness"]["intersection"]["ready"] == 3


def test_slow_samples_expire_to_unknown_and_checkpoint_is_atomic(tmp_path) -> None:
    clock = FakeTime()
    path = tmp_path / "status.json"
    monitor = TestnetObservationMonitor(
        path,
        ("ETHUSDT", "BTCUSDT"),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=150,
        checkpoint_seconds=60,
        sample_lifetime_seconds=1.25,
    )

    monitor.heartbeat()
    assert json.loads(path.read_text())["readiness"]["intersection"]["unknown"] == 0
    monitor.sample(
        evidence("ready"),
        {"ETHUSDT": evidence("ready"), "BTCUSDT": evidence("ready")},
        metrics={
            "queue_age_ms": 4.5,
            "clock": {"valid": True, "observed_at_utc": "2026-12-11T12:00:00+00:00"},
            "symbols": {"BTCUSDT": {"private_frames": 0, "reasons": ["account_stale"]}},
        },
    )
    clock.advance(2)
    monitor.heartbeat()
    status = json.loads(path.read_text())
    assert status["readiness"]["shared"]["ready"] == 1.25
    assert status["readiness"]["shared"]["unknown"] == 0.75
    assert status["readiness"]["intersection"]["unknown"] == 0.75
    assert status["metrics"]["queue_age_ms"] == 4.5
    assert status["metrics"]["clock"]["valid"] is True
    assert status["metrics"]["symbols"]["BTCUSDT"]["reasons"] == ["account_stale"]

    clock.advance(58)
    monitor.heartbeat()
    checkpoint = json.loads((tmp_path / "status.checkpoint-00060.json").read_text())
    assert checkpoint["window_end_at_utc"].endswith("12:01:00+00:00")
    assert checkpoint["window_end_at_berlin"].endswith("13:01:00+01:00")
    assert checkpoint["missed_intervals"]["count"] > 0


def test_refusal_precedes_unknown_for_intersection_but_grid_scores_stay_separate(tmp_path) -> None:
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "report.json",
        ("BTCUSDT", "ETHUSDT"),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
        duration_seconds=150,
        checkpoint_seconds=60,
    )
    monitor.sample(
        evidence("ready"),
        {"BTCUSDT": evidence("refused", "venue_clock_refused"), "ETHUSDT": evidence("ready")},
    )
    clock.advance(1)
    report = monitor.snapshot()
    assert report["readiness"]["BTCUSDT"]["refused"] == 1
    assert report["readiness"]["ETHUSDT"]["ready"] == 1
    assert report["readiness"]["intersection"]["refused"] == 1


def test_six_hour_first_hour_and_terminal_unknown_tail(tmp_path) -> None:
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "report.json",
        ("ETHUSDT",),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    monitor.sample(evidence("ready"), {"ETHUSDT": evidence("ready")})
    clock.advance(3600)
    monitor.heartbeat()
    checkpoint = json.loads((tmp_path / "report.checkpoint-03600.json").read_text())
    assert checkpoint["checkpoint_count"] == 12
    assert (
        checkpoint["first_hour_checkpoint"]["intersection"]["passes_first_hour_checkpoint"] is False
    )
    assert checkpoint["first_hour_checkpoint"]["intersection"]["known_coverage_percent"] == (
        pytest.approx(round(100 * 1.25 / 3600, 6))
    )
    assert checkpoint["readiness"]["intersection"]["unknown"] == pytest.approx(3598.75)
    clock.advance(120)
    monitor.finish("test_stop")
    terminal = json.loads((tmp_path / "report.terminal.json").read_text())
    assert terminal["elapsed_seconds"] == 3720
    assert terminal["readiness"]["intersection"]["unknown"] == pytest.approx(21_598.75)
    assert terminal["readiness"]["intersection"]["unknown_observed_seconds"] == 3718.75
    assert terminal["not_observed_seconds"] == 17_880
    assert terminal["readiness"]["intersection"]["passes_threshold"] is False
    assert terminal["readiness"]["intersection"]["known_coverage_percent"] == (
        pytest.approx(round(100 * 1.25 / 21_600, 6))
    )
    assert terminal["window_end_at_berlin"].endswith("14:02:00+01:00")
    clock.advance(10)
    monitor.finish("retry")
    retried = json.loads((tmp_path / "report.terminal.json").read_text())
    assert retried["elapsed_seconds"] == 3720
    assert retried["terminal_reason"] == "test_stop"
    assert retried["readiness"] == terminal["readiness"]


def test_deadline_finish_emits_final_checkpoint_with_unknown_unobserved_tail(tmp_path) -> None:
    clock = FakeTime()
    monitor = TestnetObservationMonitor(
        tmp_path / "readiness.json",
        ("BTCUSDT",),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    monitor.sample(evidence("ready"), {"BTCUSDT": evidence("ready")})
    clock.advance(21_600 - 0.578)

    monitor.finish("deadline")

    checkpoint = json.loads((tmp_path / "readiness.checkpoint-21600.json").read_text())
    terminal = json.loads((tmp_path / "readiness.terminal.json").read_text())
    assert checkpoint["elapsed_seconds"] == 21_600
    assert checkpoint["checkpoint_count"] == 72
    assert terminal["elapsed_seconds"] == 21_600
    assert terminal["terminal_reason"] == "deadline"
    assert terminal["readiness"]["shared"]["unknown"] == pytest.approx(21_598.75)
    assert terminal["readiness"]["shared"]["unknown_observed_seconds"] == pytest.approx(21_598.75)
    assert terminal["not_observed_seconds"] == 0


@pytest.mark.parametrize("blocked,failures", [(9, 0), (12, 0), (40, 1)])
def test_background_windows_contention_remains_bounded(tmp_path, monkeypatch, blocked, failures):
    import time

    clock = FakeTime()
    path = tmp_path / "readiness.json"
    path.write_text('{"samples": 1}')
    monitor = TestnetObservationMonitor(
        path, ("ETHUSDT",), started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic, wall_clock=lambda: clock.wall,
        background_status=True,
    )
    replace = os.replace
    attempts = 0

    def contend(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts <= blocked:
            error = PermissionError("reader still owns destination")
            error.winerror = 5
            raise error
        replace(source, destination)

    monkeypatch.setattr(os, "replace", contend)
    monkeypatch.setattr(time, "sleep", clock.advance)
    monkeypatch.setattr(time, "monotonic", lambda: clock.monotonic)
    monitor._atomic_write(path, {"samples": 2})
    result = monitor.snapshot()
    assert result["write_failures"] == failures
    assert result["replace_retries"] == min(blocked, 32 if failures == 0 else attempts - 1)
    assert clock.monotonic - 100 < 3.0
    assert json.loads(path.read_text()) == {"samples": 2 - failures}
    assert not list(tmp_path.glob("*.tmp"))
    if failures:
        assert result["monitor_error"] == "PermissionError"
        assert result["last_write_failure_site"]["winerror"] == 5


@pytest.mark.parametrize("blocked_attempts,expected_failures", [(1, 0), (5, 0), (8, 1)])
def test_monitor_handles_bounded_status_file_contention(
    tmp_path, monkeypatch, blocked_attempts, expected_failures
):
    clock = FakeTime()
    path = tmp_path / "status.json"
    monitor = TestnetObservationMonitor(
        path,
        ("ETHUSDT",),
        started_at_utc=clock.wall,
        monotonic=lambda: clock.monotonic,
        wall_clock=lambda: clock.wall,
    )
    monitor.heartbeat()
    real_replace = os.replace
    attempts = 0

    def replace_with_contention(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts <= blocked_attempts:
            raise PermissionError("recorded file contention")
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", replace_with_contention)
    clock.advance(1)
    monitor.sample(evidence("ready"), {"ETHUSDT": evidence("ready")})
    assert monitor.snapshot()["write_failures"] == expected_failures
    assert json.loads(path.read_text())["samples"] == 1 - expected_failures
    assert not list(tmp_path.glob("*.tmp"))
    assert attempts == min(blocked_attempts + 1, 8)
    assert monitor.snapshot()["replace_retries"] == min(blocked_attempts, 7)
    if expected_failures:
        assert monitor.snapshot()["last_write_failure_site"]["operation"] == "replace"


@pytest.mark.parametrize("duration,checkpoint", [(0, 60), (21601, 300), (60, 0), (60, 61)])
def test_rejects_unbounded_or_invalid_timing(tmp_path, duration, checkpoint) -> None:
    with pytest.raises(ValueError):
        TestnetObservationMonitor(
            tmp_path / "report.json",
            ("ETHUSDT",),
            duration_seconds=duration,
            checkpoint_seconds=checkpoint,
        )
