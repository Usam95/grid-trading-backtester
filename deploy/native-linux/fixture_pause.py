"""Recorded pause fence for synthetic order requests; no venue client exists."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recorded_operator

RUN = "recorded-pause-fixture"
PAUSED_GRID = "BTCUSDT"
OPEN_GRID = "ETHUSDT"


class RecordedOrderTransport:
    """Tiny recorded request boundary enforcing pause before write dispatch."""

    def __init__(self, controller):
        self.controller = controller
        self.requests = []
        self.activated = False
        self.started_frozen = any(
            value["operator_control"] != "none"
            for value in controller.status()["grids"].values()
        )

    def activate(self):
        controls = [entry["operator_control"] for entry in self.controller.status()["grids"].values()]
        if self.started_frozen or not controls or any(value != "start_authorized" for value in controls):
            raise PermissionError("fixture activation requires explicit account START confirmation")
        self.activated = True

    def request(self, method, path, *, grid):
        method = method.upper()
        if method not in {"GET", "POST", "DELETE"} or not path.startswith("/") or "?" in path:
            raise ValueError("unsupported or unsanitized recorded order request")
        if grid not in self.controller.grids:
            raise ValueError("unknown recorded grid")
        control = self.controller.status(grid)["grids"][grid]["operator_control"]
        if method == "POST" and not self.activated:
            self.requests.append({"method": method, "path": path, "grid": grid,
                                  "result": "rejected-not-activated"})
            raise PermissionError("new order POST fenced until explicit fixture activation")
        if method == "POST" and control != "start_authorized":
            self.requests.append({"method": method, "path": path, "grid": grid,
                                  "result": "rejected-paused" if control == "pause"
                                  else "rejected-stopped"})
            raise PermissionError("new order POST fenced by recorded grid control")
        self.requests.append({"method": method, "path": path, "grid": grid, "result": "recorded-200"})
        return {"status": 200, "recorded": True}


def _recording():
    return {"schema": "recorded-testnet-operator/v1", "evidence_class": "synthetic-recorded",
            "run_id": RUN,
            "grids": {PAUSED_GRID: {"status": "recorded-active", "health": {"feed_age_ms": 100}},
                      OPEN_GRID: {"status": "recorded-active", "health": {"feed_age_ms": 100}}}}


def _policy(uid):
    return {"schema": "recorded-testnet-operators/v1", "runs": {RUN: {
        "account_uids": [uid], "grid_uids": {PAUSED_GRID: [uid]},
    }}}


def _socket_request(uid, controller, request):
    if not hasattr(socket, "AF_UNIX") or not hasattr(socket, "SO_PEERCRED"):
        return controller.request(uid, request)
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.settimeout(3)
        # Serve concurrently: both ends of a socket pair have to exchange frames.
        import threading

        result = []
        worker = threading.Thread(target=lambda: result.append(
            _serve_one(server, controller)), daemon=True)
        worker.start()
        client.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
        payload = bytearray()
        while b"\n" not in payload:
            chunk = client.recv(4096)
            if not chunk:
                raise ValueError("incomplete recorded operator response")
            payload.extend(chunk)
        worker.join(timeout=3)
        if worker.is_alive() or not result:
            raise RuntimeError("recorded operator socket did not finish")
        return json.loads(bytes(payload).split(b"\n", 1)[0])
    finally:
        client.close()
        server.close()


def _serve_one(connection, controller):
    try:
        recorded_operator.serve_client(connection, controller)
        return True
    except Exception:
        return False


def exercise(database: Path, *, uid: int | None = None, now=None) -> dict:
    """Confirm a scoped recorded pause, then probe only the local request wrapper."""
    if uid is None:
        uid = os.getuid() if hasattr(os, "getuid") else 1200
    if now is None:
        def now():
            return datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    recording, policy = _recording(), _policy(uid)
    controller = recorded_operator.RecordedOperator(database, recording, policy, now=now)
    expires = (now() + timedelta(minutes=2)).isoformat()
    transport = RecordedOrderTransport(controller)
    preactivation_blocked = False
    try:
        transport.request("POST", "/api/v3/order", grid=OPEN_GRID)
    except PermissionError:
        preactivation_blocked = True
    if not preactivation_blocked:
        raise RuntimeError("recorded transport allowed POST before fixture activation")
    unknown_grid_rejected = False
    try:
        transport.request("GET", "/api/v3/openOrders", grid="DOGEUSDT")
    except ValueError:
        unknown_grid_rejected = True
    if not unknown_grid_rejected:
        raise RuntimeError("recorded transport accepted an unknown grid")

    def preview_and_confirm(target, grid):
        preview_id = str(uuid4())
        preview = _socket_request(uid, controller, {
            "action": "preview", "run_id": RUN, "grid": grid,
            "request_id": preview_id, "expires_at": expires,
            "target": target, "reason": "recorded request fence rehearsal",
        })
        if not preview.get("ok"):
            raise RuntimeError(f"recorded {target} preview failed")
        confirmed = _socket_request(uid, controller, {
            "action": "confirm", "run_id": RUN, "grid": grid,
            "request_id": str(uuid4()), "preview_id": preview_id,
            "digest": preview["digest"], "nonce": preview["nonce"],
        })
        return preview, confirmed

    start_preview, start_confirmed = preview_and_confirm("start", None)
    if start_confirmed.get("phase") != "recorded_start_authorized":
        raise RuntimeError("recorded explicit START confirmation failed")
    transport.activate()

    paused_preview, confirmed = preview_and_confirm("pause", PAUSED_GRID)
    if confirmed.get("phase") != "recorded_pause" or not paused_preview.get("digest"):
        raise RuntimeError("recorded pause confirmation failed")
    blocked = False
    try:
        transport.request("POST", "/api/v3/order", grid=PAUSED_GRID)
    except PermissionError:
        blocked = True
    if not blocked:
        raise RuntimeError("paused grid accepted a new recorded POST")
    allowed = [transport.request("GET", "/api/v3/openOrders", grid=PAUSED_GRID),
               transport.request("DELETE", "/api/v3/order", grid=PAUSED_GRID),
               transport.request("POST", "/api/v3/order", grid=OPEN_GRID)]

    stop_preview, stopped = preview_and_confirm("stop", None)
    if stopped.get("phase") != "recorded_stop" or not stop_preview.get("digest"):
        raise RuntimeError("recorded account STOP confirmation failed")
    post_stop = {}
    for symbol in (PAUSED_GRID, OPEN_GRID):
        try:
            transport.request("POST", "/api/v3/order", grid=symbol)
        except PermissionError:
            post_stop[symbol] = True
        else:
            post_stop[symbol] = False
    if not all(post_stop.values()):
        raise RuntimeError("account STOP allowed a new recorded POST")

    restored = recorded_operator.RecordedOperator(database, recording, policy, now=now)
    restored_transport = RecordedOrderTransport(restored)
    restart_blocked = {}
    for symbol in (PAUSED_GRID, OPEN_GRID):
        try:
            restored_transport.request("POST", "/api/v3/order", grid=symbol)
        except PermissionError:
            restart_blocked[symbol] = True
        else:
            restart_blocked[symbol] = False
    if not all(restart_blocked.values()):
        raise RuntimeError("frozen restart released a POST fence")
    restored_get = restored_transport.request("GET", "/api/v3/openOrders", grid=PAUSED_GRID)
    restored_delete = restored_transport.request("DELETE", "/api/v3/order", grid=PAUSED_GRID)
    status = restored.status()
    if (status["phase"] != "frozen" or status["grids"][PAUSED_GRID]["operator_control"] != "stop"
            or status["grids"][OPEN_GRID]["operator_control"] != "stop"):
        raise RuntimeError("restart did not remain frozen after recorded account STOP")
    requests = transport.requests + restored_transport.requests
    return {"evidence_class": "synthetic-recorded-request-fence", "qualification": False,
            "live_actions_enabled": False, "explicit_fixture_activation": transport.activated,
            "pre_activation_post_rejected": preactivation_blocked,
            "unknown_grid_rejected": unknown_grid_rejected,
            "paused_grid": PAUSED_GRID, "open_grid": OPEN_GRID,
            "paused_post_rejected": blocked, "post_stop_rejected": post_stop,
            "restart_post_rejected": restart_blocked,
            "reconciliation_requests_allowed": len(allowed) == 3 and restored_get["status"] == 200
            and restored_delete["status"] == 200,
            "frozen_after_restart": status["phase"] == "frozen", "requests": requests}


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="new local RecordedOperator SQLite state")
    args = parser.parse_args(argv)
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED") or os.getuid() == 0:
        parser.error("requires an authorized non-root Linux user with SO_PEERCRED")
    if args.database.exists() or args.database.is_symlink():
        parser.error("database path must be new")
    result = exercise(args.database)
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
