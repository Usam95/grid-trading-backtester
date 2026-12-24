"""Offline tests for the transport-independent global STOP coordinator."""

from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading
import time

import pytest

from combined_control import CombinedStopCoordinator


NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
REQUEST = "618ab2cb-d72e-4e31-b83c-b406712e1f6b"


def expiry(seconds=60):
    return (NOW + timedelta(seconds=seconds)).isoformat()


def test_global_stop_calls_both_scopes_and_replay_does_not_repeat(tmp_path):
    calls = []

    def paper_stop(**request):
        calls.append(("paper", request))
        return {"ok": True, "phase": "stop_requested"}

    def testnet_stop(**request):
        calls.append(("testnet", request))
        return {"ok": True, "phase": "stop_requested"}

    database = tmp_path / "combined.sqlite3"
    coordinator = CombinedStopCoordinator(database, paper_stop, testnet_stop, now=lambda: NOW)
    result = coordinator.request(REQUEST, "operator emergency", expiry())
    assert set(scope for scope, _ in calls) == {"paper", "testnet"}
    assert result["runtimes"]["paper"]["status"] == "acknowledged"
    assert result["runtimes"]["testnet"]["status"] == "acknowledged"

    replay = CombinedStopCoordinator(
        database, lambda **_: pytest.fail("Paper STOP replayed"),
        lambda **_: pytest.fail("Testnet STOP replayed"), now=lambda: NOW,
    ).request(REQUEST, "operator emergency", expiry())
    assert replay["replayed"] is True
    assert len(calls) == 2
    with pytest.raises(ValueError, match="different STOP"):
        coordinator.request(REQUEST, "changed reason", expiry())


def test_scopes_are_attempted_independently_and_failures_are_durable(tmp_path):
    entered = threading.Event()
    finished = threading.Event()

    def slow_paper(**_):
        entered.set()
        time.sleep(0.3)
        finished.set()
        return {"ok": True}

    def failed_testnet(**_):
        assert entered.wait(0.1)
        raise OSError("offline transport")

    database = tmp_path / "combined.sqlite3"
    coordinator = CombinedStopCoordinator(
        database, slow_paper, failed_testnet, now=lambda: NOW, timeout_seconds=0.15
    )
    result = coordinator.request(REQUEST, "emergency", expiry())

    assert not finished.is_set()
    assert result["runtimes"]["paper"] == {"status": "timeout"}
    assert result["runtimes"]["testnet"] == {
        "status": "transport_error", "error": "OSError"
    }
    assert result["status"] == "partial_failure"
    persisted = coordinator.get(REQUEST)
    assert persisted["runtimes"] == result["runtimes"]


def test_late_second_ack_cannot_use_a_fresh_timeout_window(tmp_path):
    late_finished = threading.Event()

    def paper_stop(**_):
        time.sleep(0.035)
        return {"ok": True, "phase": "stop_requested"}

    def testnet_stop(**_):
        time.sleep(0.07)
        late_finished.set()
        return {"ok": True, "phase": "recorded_stop"}

    coordinator = CombinedStopCoordinator(
        tmp_path / "combined.sqlite3", paper_stop, testnet_stop,
        now=lambda: NOW, timeout_seconds=0.05,
    )
    result = coordinator.request(REQUEST, "emergency", expiry())

    assert result["runtimes"]["paper"]["status"] == "acknowledged"
    assert result["runtimes"]["testnet"] == {"status": "timeout"}
    assert late_finished.wait(0.2)
    assert coordinator.get(REQUEST)["runtimes"]["testnet"] == {"status": "timeout"}


def test_fast_scope_is_persisted_while_other_transport_is_still_waiting(tmp_path):
    release_paper = threading.Event()
    result = {}
    database = tmp_path / "combined.sqlite3"

    def paper_stop(**_):
        assert release_paper.wait(1)
        return {"ok": True, "phase": "stop_requested"}

    def testnet_stop(**_):
        return {"ok": True, "phase": "recorded_stop"}

    coordinator = CombinedStopCoordinator(
        database, paper_stop, testnet_stop, now=lambda: NOW, timeout_seconds=0.5
    )
    request_thread = threading.Thread(
        target=lambda: result.update(coordinator.request(REQUEST, "emergency", expiry())),
        daemon=True,
    )
    request_thread.start()
    deadline = time.monotonic() + 0.3
    testnet_status = "pending"
    paper_status = {"status": "pending"}
    while time.monotonic() < deadline:
        with sqlite3.connect(database) as db:
            row = db.execute("SELECT paper_json,testnet_json FROM combined_stops WHERE request_id=?",
                             (REQUEST,)).fetchone()
        if row is None:
            time.sleep(0.005)
            continue
        paper_status, testnet_json = row
        testnet_status = json.loads(testnet_json)["status"]
        if testnet_status == "acknowledged":
            break
        time.sleep(0.005)

    assert testnet_status == "acknowledged"
    assert json.loads(paper_status) == {"status": "pending"}
    release_paper.set()
    request_thread.join(1)
    assert not request_thread.is_alive()
    assert result["status"] == "acknowledged"


@pytest.mark.parametrize("seconds", [0, 301])
def test_expired_or_overlong_request_is_rejected_without_transport(tmp_path, seconds):
    calls = []
    coordinator = CombinedStopCoordinator(
        tmp_path / "combined.sqlite3", lambda **_: calls.append("paper"),
        lambda **_: calls.append("testnet"), now=lambda: NOW,
    )
    with pytest.raises(ValueError, match="expiry"):
        coordinator.request(REQUEST, "emergency", expiry(seconds))
    assert calls == []
