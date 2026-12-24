"""Recorded-only operator authorization and durable preview tests."""

from datetime import datetime, timedelta, timezone
import json
import socket
import uuid

import pytest

import recorded_operator as operator


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
RUN = "recorded-testnet"
ACCOUNT_UID = 1200
GRID_UID = 1201


def test_cli_start_preview(monkeypatch, tmp_path):
    seen = []
    def exchange(path, uid, request):
        seen.append(request)
        return {"ok": True}
    monkeypatch.setattr(operator, "exchange", exchange)
    assert operator.main(["client", "preview", "--socket", str(tmp_path / "sock"),
                          "--server-uid", "997", "--run-id", RUN,
                          "--request-id", str(uuid.uuid4()), "--expires-at", _expires(),
                          "--target", "start", "--reason", "offline"]) == 0
    assert seen[0]["target"] == "start"


def _recording():
    return {
        "schema": "recorded-testnet-operator/v1",
        "evidence_class": "synthetic-recorded",
        "run_id": RUN,
        "grids": {
            "BTCUSDT": {"status": "recorded-active", "health": {"feed_age_ms": 125,
                                                                     "recording_gaps": []}},
            "ETHUSDT": {"status": "recorded-paused", "health": {"feed_age_ms": 240,
                                                                      "recording_gaps": ["gap-1"]}},
        },
    }


def _policy():
    return {"schema": "recorded-testnet-operators/v1", "runs": {RUN: {
        "account_uids": [ACCOUNT_UID], "grid_uids": {"BTCUSDT": [GRID_UID]},
    }}}


def _controller(tmp_path, *, now=lambda: NOW):
    return operator.RecordedOperator(tmp_path / "operator.sqlite3", _recording(), _policy(), now=now)


def _expires(seconds=60):
    return (NOW + timedelta(seconds=seconds)).isoformat()


def _preview(controller, *, uid=ACCOUNT_UID, target="pause", grid="BTCUSDT", request_id=None,
             expires_at=None):
    request_id = request_id or str(uuid.uuid4())
    result = controller.request(uid, {"action": "preview", "run_id": RUN, "grid": grid,
                                      "request_id": request_id, "expires_at": expires_at or _expires(),
                                      "target": target, "reason": "recorded rehearsal"})
    return request_id, result


def test_per_grid_status_health_are_recorded_and_labeled(tmp_path):
    controller = _controller(tmp_path)

    result = controller.request(GRID_UID, {"action": "health", "run_id": RUN, "grid": "BTCUSDT"})

    assert result["evidence_class"] == "synthetic-recorded"
    assert result["live_actions_enabled"] is False
    assert result["phase"] == "frozen"
    assert result["grids"]["BTCUSDT"]["health"] == {"feed_age_ms": 125, "recording_gaps": []}


def test_preview_confirmation_records_only_scoped_pause_and_replay_is_idempotent(tmp_path):
    controller = _controller(tmp_path)
    preview_id, preview = _preview(controller, uid=GRID_UID)
    confirmation_id = str(uuid.uuid4())
    confirmation = {"action": "confirm", "run_id": RUN, "grid": "BTCUSDT",
                    "request_id": confirmation_id, "preview_id": preview_id,
                    "digest": preview["digest"], "nonce": preview["nonce"]}

    result = controller.request(GRID_UID, confirmation)
    replay = controller.request(GRID_UID, confirmation)
    status = controller.request(ACCOUNT_UID, {"action": "status", "run_id": RUN})

    assert result["phase"] == "recorded_pause"
    assert replay == result
    assert status["grids"]["BTCUSDT"]["operator_control"] == "pause"
    assert status["grids"]["ETHUSDT"]["operator_control"] == "none"
    with pytest.raises(ValueError, match="used"):
        controller.request(GRID_UID, {**confirmation, "request_id": str(uuid.uuid4())})


def test_stop_invalidates_outstanding_start(tmp_path):
    controller = _controller(tmp_path)
    def confirm(pair):
        key, preview = pair
        return controller.request(ACCOUNT_UID, {
            "action": "confirm", "run_id": RUN, "request_id": str(uuid.uuid4()),
            "preview_id": key, "digest": preview["digest"], "nonce": preview["nonce"],
        })
    start = _preview(controller, target="start", grid=None)
    confirm(_preview(controller, target="stop", grid=None))
    with pytest.raises(ValueError):
        confirm(start)


def test_scoped_stop_is_durable_but_restart_stays_frozen(tmp_path):
    controller = _controller(tmp_path)
    preview_id, preview = _preview(controller, target="stop")
    confirmation = {"action": "confirm", "run_id": RUN, "grid": "BTCUSDT",
                    "request_id": str(uuid.uuid4()), "preview_id": preview_id,
                    "digest": preview["digest"], "nonce": preview["nonce"]}
    controller.request(ACCOUNT_UID, confirmation)

    restored = _controller(tmp_path)
    status = restored.request(ACCOUNT_UID, {"action": "status", "run_id": RUN})

    assert status["phase"] == "frozen"
    assert status["grids"]["BTCUSDT"]["operator_control"] == "stop"
    assert status["grids"]["ETHUSDT"]["operator_control"] == "none"


def test_explicit_start_requires_fresh_account_preview_and_never_unfreezes(tmp_path):
    controller = _controller(tmp_path)
    preview_id, preview = _preview(controller, target="start", grid=None)
    confirmation = {"action": "confirm", "run_id": RUN, "grid": None,
                    "request_id": str(uuid.uuid4()), "preview_id": preview_id,
                    "digest": preview["digest"], "nonce": preview["nonce"]}

    result = controller.request(ACCOUNT_UID, confirmation)
    status = controller.request(ACCOUNT_UID, {"action": "status", "run_id": RUN})

    assert result["phase"] == "recorded_start_authorized"
    assert result["identity"] == preview["identity"]
    assert result["live_actions_enabled"] is False
    assert status["phase"] == "frozen"
    assert all(grid["operator_control"] == "start_authorized"
               for grid in status["grids"].values())
    with pytest.raises(ValueError, match="used"):
        controller.request(ACCOUNT_UID, {**confirmation, "request_id": str(uuid.uuid4())})


def test_identity_change_and_restart_invalidate_or_reject_start_preview(tmp_path):
    controller = _controller(tmp_path)
    preview_id, preview = _preview(controller, target="start", grid=None)
    changed = _policy()
    changed["runs"][RUN]["account_uids"] = [ACCOUNT_UID, ACCOUNT_UID + 1]
    with pytest.raises(ValueError, match="identity changed"):
        operator.RecordedOperator(tmp_path / "operator.sqlite3", _recording(), changed, now=lambda: NOW)

    restarted = _controller(tmp_path)
    confirm = {"action": "confirm", "run_id": RUN, "grid": None,
               "request_id": str(uuid.uuid4()), "preview_id": preview_id,
               "digest": preview["digest"], "nonce": preview["nonce"]}
    with pytest.raises(ValueError, match="absent, expired, used or mismatched"):
        restarted.request(ACCOUNT_UID, confirm)


def test_expired_preview_and_pending_preview_after_restart_fail_closed(tmp_path):
    now = [NOW]
    controller = _controller(tmp_path, now=lambda: now[0])
    preview_id, preview = _preview(controller, expires_at=_expires(10))
    now[0] += timedelta(seconds=10)
    with pytest.raises(ValueError, match="expired"):
        controller.request(ACCOUNT_UID, {"action": "confirm", "run_id": RUN, "grid": "BTCUSDT",
                                         "request_id": str(uuid.uuid4()), "preview_id": preview_id,
                                         "digest": preview["digest"], "nonce": preview["nonce"]})

    now[0] = NOW
    preview_id, preview = _preview(controller)
    restored = _controller(tmp_path, now=lambda: now[0])
    with pytest.raises(ValueError, match="absent, expired, used or mismatched"):
        restored.request(ACCOUNT_UID, {"action": "confirm", "run_id": RUN, "grid": "BTCUSDT",
                                       "request_id": str(uuid.uuid4()), "preview_id": preview_id,
                                       "digest": preview["digest"], "nonce": preview["nonce"]})


def test_grid_uid_cannot_read_or_control_another_grid_or_account_scope(tmp_path):
    controller = _controller(tmp_path)
    with pytest.raises(PermissionError):
        controller.request(GRID_UID, {"action": "health", "run_id": RUN, "grid": "ETHUSDT"})
    with pytest.raises(PermissionError):
        _preview(controller, uid=GRID_UID, grid=None)


def test_recorded_input_rejects_credential_fields(tmp_path):
    path = tmp_path / "recording.json"
    document = _recording()
    document["grids"]["BTCUSDT"]["health"]["api_key"] = "never-store"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="credential material"):
        operator.load_recording(path)


def test_client_request_has_no_identity_override_and_carries_preview_nonce():
    import argparse

    args = argparse.Namespace(action="confirm", run_id=RUN, grid="BTCUSDT",
                              request_id=str(uuid.uuid4()), expires_at=None, target=None,
                              reason=None, preview_id=str(uuid.uuid4()), digest="a" * 64,
                              nonce="synthetic-nonce")
    request = operator.build_client_request(args)

    assert request["action"] == "confirm"
    assert request["nonce"] == "synthetic-nonce"
    assert "uid" not in request and "operator" not in request


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="requires Linux SO_PEERCRED")
def test_socket_transport_uses_os_peer_credentials(tmp_path):
    left, right = socket.socketpair()
    try:
        assert operator._peer_uid(left) == operator.os.getuid()
    finally:
        left.close()
        right.close()
