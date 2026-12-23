"""Opt-in bounded public-feed probe of an isolated installed Paper service."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sys
import time
from uuid import uuid4


def probe(root, state, run):
    if sys.platform != "linux" or os.getuid() == 0 or not sys.flags.isolated:
        raise RuntimeError("requires isolated, non-root Linux")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    from paper_release import verify_release
    from paper_service import Controller, serve_one

    release = verify_release(root)
    policy = json.loads((root/"paper-policy.json").read_text())
    state.mkdir(mode=0o700, exist_ok=False)
    ctl = Controller(state, policy, release)

    def call(action, **fields):
        req = dict(action=action, run_id=run, **fields)
        if action in ("preview", "confirm", "pause", "stop"):
            req.update(request_id=str(uuid4()), expires_at=(
                datetime.now(timezone.utc)+timedelta(seconds=90)).isoformat())
        client, server = socket.socketpair()
        with client, server:
            client.sendall(json.dumps(req).encode()+b"\n")
            serve_one(server, ctl)
            result = json.loads(client.recv(65536))
        print(action, result, flush=True)
        if not result["ok"]:
            raise RuntimeError("Paper command refused")
        return result

    call("status")
    preview = call("preview", symbols=["BTCUSDT"], duration_seconds=90)
    call("confirm", digest=preview["digest"])
    try:
        until = time.monotonic()+80
        while time.monotonic() < until and ctl.worker.is_alive():
            with ctl.lock:
                if ctl.session:
                    grid = ctl.session.runtimes["BTCUSDT"]
                    if grid.runtime.projection().runtime_phase.value == "OPERATING":
                        break
            time.sleep(0.25)
        else:
            raise RuntimeError("no active grid before deadline")
        status = call("health")["grids"]["BTCUSDT"]
        if status["quote_age_ms"] is None or status["quote_age_ms"] < 0:
            raise RuntimeError("no calibrated quote")
        response = call("pause", grid="BTCUSDT", reason="bounded rehearsal")
        if not response["applied"]:
            raise RuntimeError("pause was not applied")
        if not call("health")["grids"]["BTCUSDT"]["paused"]:
            raise RuntimeError("pause was not reflected in the durable projection")
    finally:
        if ctl.worker.is_alive():
            call("stop", reason="bounded rehearsal complete")
        ctl.worker.join(timeout=120)
    if call("status").get("outcome") != "closed":
        raise RuntimeError("Paper STOP failed")
    call("health")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("run")
    parser.add_argument("--confirm-local-paper", required=True, action="store_true")
    args = parser.parse_args()
    probe(args.release.resolve(), args.state.resolve(), args.run)
