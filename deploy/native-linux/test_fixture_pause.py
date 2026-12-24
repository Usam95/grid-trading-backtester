"""Focused pause fence tests against synthetic recorded requests only."""

import os
import socket

import pytest

import fixture_pause


def test_recorded_pause_fences_new_post_and_survives_frozen_restart(tmp_path):
    uid = os.getuid() if hasattr(os, "getuid") else 1200

    report = fixture_pause.exercise(tmp_path / "operator.sqlite3", uid=uid)

    assert report["evidence_class"] == "synthetic-recorded-request-fence"
    assert report["qualification"] is False
    assert report["live_actions_enabled"] is False
    assert report["explicit_fixture_activation"] is True
    assert report["pre_activation_post_rejected"] is True
    assert report["unknown_grid_rejected"] is True
    assert report["paused_post_rejected"] is True
    assert all(report["post_stop_rejected"].values())
    assert all(report["restart_post_rejected"].values())
    assert report["reconciliation_requests_allowed"] is True
    assert report["frozen_after_restart"] is True
    assert report["requests"][0]["result"] == "rejected-not-activated"
    assert report["requests"][1]["result"] == "rejected-paused"
    assert report["requests"][2:5] == [
        {"method": "GET", "path": "/api/v3/openOrders", "grid": "BTCUSDT", "result": "recorded-200"},
        {"method": "DELETE", "path": "/api/v3/order", "grid": "BTCUSDT", "result": "recorded-200"},
        {"method": "POST", "path": "/api/v3/order", "grid": "ETHUSDT", "result": "recorded-200"},
    ]
    assert all("?" not in item["path"] for item in report["requests"])
    assert all(set(item) == {"method", "path", "grid", "result"} for item in report["requests"])


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux SO_PEERCRED")
def test_linux_socket_test_uses_kernel_peer_credentials_when_available():
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert fixture_pause.recorded_operator._peer_uid(right) == os.getuid()
    finally:
        left.close()
        right.close()
