"""Offline Linux checks against an installed Paper release and a copied probe."""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


def check_listener(root, state, run_id):
    """Run the real listener and client with disposable paths and the current test UID."""
    import pwd
    import paper_cli

    sock = state / "operator.sock"
    paper_cli.SOCKET_PATH = str(sock)
    paper_cli.SERVICE_USER = pwd.getpwuid(os.getuid()).pw_name
    # Avoid installing a service account, system unit or persistent state on the host.
    code = (
        "import sys;from pathlib import Path;sys.dont_write_bytecode=True;"
        "sys.path.insert(0,sys.argv[1]);import paper_service as app;"
        "app.STATE=Path(sys.argv[2]);app.SOCKET=app.STATE/'operator.sock';app.main()"
    )
    process = subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(root), str(state)])
    try:
        deadline = time.monotonic() + 10
        while not sock.is_socket():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("operator listener failed to start")
            time.sleep(0.05)
        if sock.stat().st_mode & 0o777 != 0o660:
            raise RuntimeError("unexpected operator socket mode")
        status = paper_cli.exchange({"action": "status", "run_id": run_id})
        if not status["ok"] or status["phase"] != "frozen":
            raise RuntimeError("unexpected startup phase")
        if paper_cli.exchange({"action":"status", "run_id":"unapproved"})["ok"]:
            raise RuntimeError("unauthorized run visible")
    finally:
        process.terminate()
        process.wait(timeout=10)
    if process.returncode or sock.exists():
        raise RuntimeError("unclean service shutdown")


def run(root, probe):
    if sys.platform != "linux" or not sys.flags.isolated or os.getuid() == 0:
        raise RuntimeError("run with the installed isolated interpreter as a non-root user")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    from paper_release import verify_release

    identities = verify_release(root)
    from paper_service import Controller, serve_one
    from gridlab.canonical.events import DomainTime
    from gridlab.runtime.paper_campaign_recovery import recover_stopped_campaign
    from gridlab.runtime.paper_campaign_workers import run_isolated_campaign
    from websockets.sync.client import connect

    assert callable(connect) and callable(run_isolated_campaign)
    for name in ("testnet", "testnet_signing", "testnet_transport", "testnet_private_api"):
        if importlib.util.find_spec("gridlab.runtime."+name) is not None:
            raise RuntimeError("executable venue module present")

    policy = json.loads((root / "paper-policy.json").read_text())
    run_id = next(iter(policy["runs"]))
    with tempfile.TemporaryDirectory() as work:
        state = Path(work)
        check_listener(root, state, run_id)
        check_listener(root, state, run_id)
        control = Controller(state, policy, identities)
        assert not control.active

        def exchange(frame):
            client, server = socket.socketpair()
            with client, server:
                client.sendall(frame+b"\n")
                serve_one(server, control)
                return json.loads(client.recv(65536))

        request = {"run_id":run_id, "action":"status"}
        result = exchange(json.dumps(request).encode())
        assert result["ok"] and result["phase"] == "frozen"
        assert not exchange(b'{"action":"status","action":"health","run_id":"pilot"}')["ok"]
        assert not exchange(json.dumps(dict(request,operator_id="root")).encode())["ok"]
        assert not exchange(json.dumps(dict(request,run_id=uuid4().hex)).encode())["ok"]

        original = json.loads((probe/"probe.json").read_text())
        folder = state/run_id
        folder.mkdir()
        target = folder/"runtime"
        target.mkdir()
        shutil.copyfile(probe/"runtime"/"preview.json", target/"preview.json")
        for db in (probe/"runtime").glob("*.sqlite3"):
            from contextlib import closing
            with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(target/db.name)) as dest:
                    src.backup(dest)
        assert len(list(target.glob("*USDT.sqlite3"))) == 5
        for _ in range(2):
            totals = recover_stopped_campaign(
                target, expected_digest=original["preview"],
                source_identity=original["source"], build_identity=original["build"],
                clock=lambda: DomainTime(datetime.now(timezone.utc)),
            )
            assert totals == {"USDT":Decimal("500")}
        health = exchange(json.dumps(dict(request,action="health")).encode())
        assert len(health["grids"]) == 5
        print(json.dumps({"release":identities,"linux_uid":os.getuid(),"grids":len(health["grids"]),
                          "recovery_usdt":str(totals["USDT"]),"recoveries":2,"peer_credentials":True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("probe", type=Path)
    args = parser.parse_args()
    run(args.release.resolve(), args.probe.resolve())
