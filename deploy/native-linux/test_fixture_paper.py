"""Offline socket integration through the real Paper controller and session."""

import os
from pathlib import Path
import socket

import pytest

import fixture_paper
import paper_service


def test_recorded_preview_pause_grid_stop_and_account_stop_over_socket(tmp_path, monkeypatch):
    uid = os.getuid() if hasattr(os, "getuid") else 1200
    if not hasattr(socket, "SO_PEERCRED"):
        # Windows can exercise the exact frame and Controller boundary; the
        # Linux fixture run uses the kernel peer credentials without patching.
        monkeypatch.setattr(paper_service, "peer_uid", lambda _connection: uid)
    policy = {"schema": "paper-operators/v1", "runs": {"offline-pilot": {
        "account_uids": [uid], "grid_uids": {"BTCUSDT": [uid], "ETHUSDT": [uid]},
    }}}
    release = {"source_identity": "sha256:" + "1" * 64,
               "build_identity": "sha256:" + "2" * 64}
    controller = fixture_paper.build_controller(paper_service, tmp_path, policy, release)

    result = fixture_paper.exercise(paper_service, controller, "offline-pilot", uid, uid)

    assert result["health_grids"] == 2
    assert result["pause_acknowledgement"] == {"ETHUSDT": "APPLIED"}
    assert result["grid_stop"] is True
    assert result["account_stop"] is True
    assert result["session_phase"] == "stopped"
    assert len(controller.fixture_transport.calls) == 9


def test_real_prepared_preview_is_deterministic_without_network(tmp_path):
    transport = fixture_paper.DeterministicPaperTransport()
    prepared = fixture_paper.prepare_recorded({"run_id": "offline-pilot",
                                               "symbols": list(fixture_paper.SYMBOLS),
                                               "duration_seconds": 180}, transport)

    assert prepared.preview.campaign == "offline-pilot"
    assert [plan.symbol for plan in prepared.preview.plans] == list(fixture_paper.SYMBOLS)
    assert len(transport.calls) == 9
    assert all(isinstance(call, str) or call[1] == "klines" for call in transport.calls)


def test_fixture_command_requires_verified_release_path():
    with pytest.raises((FileNotFoundError, RuntimeError)):
        fixture_paper.run(Path("not-an-installed-release"))
