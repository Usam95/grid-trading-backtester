"""Exercise the global STOP bridge over disposable Unix sockets."""

from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import struct
import sys
import threading
import time
from uuid import UUID, uuid4, uuid5

import pytest


MODULE = Path(__file__).with_name("fixture_stop.py")
spec = importlib.util.spec_from_file_location("fixture_stop_test", MODULE)
fixture_stop = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(fixture_stop)


def _serve(path: Path, responses, requests, errors):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    try:
        for response in responses:
            connection, _ = server.accept()
            with connection:
                raw_peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                  struct.calcsize("3i"))
                requests.append((struct.unpack("3i", raw_peer)[1], json.loads(connection.recv(8192))))
                connection.sendall(json.dumps(response(requests[-1][1])).encode() + b"\n")
    except BaseException as exc:
        errors.append(exc)
    finally:
        server.close()


@pytest.mark.skipif(sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"),
                    reason="the bridge requires Linux SO_PEERCRED")
def test_global_stop_uses_both_local_clients_and_confirms_testnet_preview(tmp_path, monkeypatch):
    paper_path = tmp_path / "paper.sock"
    testnet_path = tmp_path / "testnet.sock"
    request_id = str(uuid4())
    paper_requests, testnet_peers, errors = [], [], []
    paper = threading.Thread(target=_serve, args=(paper_path,
        [lambda _: {"ok": True, "phase": "stop_requested"}], paper_requests, errors), daemon=True)
    testnet_run_id = "recorded-testnet-run"
    recording = {"schema": "recorded-testnet-operator/v1", "evidence_class": "synthetic-recorded",
                 "run_id": testnet_run_id,
                 "grids": {"BTCUSDT": {"status": "STOPPED", "health": {}}}}
    policy = {"schema": "recorded-testnet-operators/v1",
              "runs": {testnet_run_id: {"account_uids": [os.getuid()], "grid_uids": {}}}}
    controller = fixture_stop.recorded_operator.RecordedOperator(
        tmp_path / "recorded-testnet.sqlite3", recording, policy)
    testnet_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    testnet_server.bind(str(testnet_path))
    testnet_server.listen(4)

    def serve_real_controller():
        try:
            for _ in range(2):
                connection, _ = testnet_server.accept()
                with connection:
                    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                struct.calcsize("3i"))
                    testnet_peers.append(struct.unpack("3i", raw)[1])
                    fixture_stop.recorded_operator.serve_client(connection, controller)
        except BaseException as exc:
            errors.append(exc)
        finally:
            testnet_server.close()

    testnet = threading.Thread(target=serve_real_controller, daemon=True)
    paper.start()
    testnet.start()
    deadline = time.monotonic() + 2
    while not (paper_path.exists() and testnet_path.exists()) and time.monotonic() < deadline:
        time.sleep(0.005)
    assert paper_path.is_socket() and testnet_path.is_socket()
    monkeypatch.setattr(fixture_stop.paper_cli, "_service_uid", lambda: os.getuid())
    monkeypatch.setattr(fixture_stop, "_service_uid", lambda _: os.getuid())

    expiry = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    result = fixture_stop.run(
        database=tmp_path / "combined.sqlite3", request_id=request_id,
        reason="operator emergency", expires_at=expiry,
        paper_socket=paper_path, paper_server_user="fixture-paper",
        paper_run_id="paper-run", testnet_socket=testnet_path,
        testnet_server_user="fixture-testnet", testnet_run_id=testnet_run_id,
        ack_timeout_seconds=2,
    )

    paper.join(2)
    testnet.join(2)
    assert not errors
    assert result["status"] == "acknowledged"
    assert result["runtimes"]["paper"]["acknowledgement"]["phase"] == "stop_requested"
    assert result["runtimes"]["testnet"]["acknowledgement"]["phase"] == "recorded_stop"
    assert paper_requests[0][0] == os.getuid()
    assert testnet_peers == [os.getuid(), os.getuid()]
    assert paper_requests[0][1] == {
        "action": "stop", "run_id": "paper-run", "request_id": request_id,
        "reason": "operator emergency", "expires_at": expiry,
    }
    assert controller.status()["grids"]["BTCUSDT"]["operator_control"] == "stop"
    with sqlite3.connect(controller.database) as db:
        preview_id, = db.execute("SELECT preview_id FROM operator_previews").fetchone()
        confirm_id = str(uuid5(UUID(preview_id), "recorded-testnet-stop-confirm"))
        raw, = db.execute("SELECT request_json FROM operator_commands WHERE request_id=?",
                          (confirm_id,)).fetchone()
    confirmation = json.loads(raw)
    assert preview_id == request_id
    assert confirm_id != preview_id
    assert confirmation["action"] == "confirm"
    assert confirmation["preview_id"] == preview_id


def test_transport_rejects_noncanonical_request_id(tmp_path):
    expected_error = RuntimeError if sys.platform != "linux" else ValueError
    expected_message = "Linux SO_PEERCRED" if sys.platform != "linux" else "request ID must be a UUID"
    with pytest.raises(expected_error, match=expected_message):
        fixture_stop.run(
            database=tmp_path / "combined.sqlite3", request_id="not-a-uuid",
            reason="stop", expires_at="2026-12-24T12:01:00+00:00",
            paper_socket=tmp_path / "paper.sock", paper_server_user="fixture-paper",
            paper_run_id="paper-run", testnet_socket=tmp_path / "testnet.sock",
            testnet_server_user="fixture-testnet",
            testnet_run_id="testnet-run",
        )
