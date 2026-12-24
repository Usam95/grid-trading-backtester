"""Observe both local operator sockets and durably retain local alerts only."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import stat
import struct
import sys
import time
from uuid import uuid4


MAX_REQUEST = 4096
MAX_RESPONSE = 65536
SCHEMA = "gridlab-fixture-alert/v1"


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate response field")
    return result


def connect_peer(path: Path, expected_server_uid: int, *, timeout=2.0) -> dict:
    """Authenticate a socket peer without sending a command or requesting status."""
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("observer requires Linux Unix peer credentials")
    if type(expected_server_uid) is not int or expected_server_uid <= 0:
        raise ValueError("expected server UID must be an unprivileged UID")
    path = Path(path)
    if path.is_symlink() or not path.is_socket():
        raise ValueError("operator endpoint is not a Unix socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(path))
        peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[1] != expected_server_uid:
            raise PermissionError("unexpected operator service UID")
    # Closing without a frame causes the service to reject the empty request;
    # this confirms liveness only and never reaches the operator controller.
    return {"connected": True, "evidence": "authenticated_peer_liveness_only"}


class AlertJournal:
    """Append-only hash-chained local alert file owned by the observer UID."""

    def __init__(self, path: Path, *, owner_uid=None, owner_check=None,
                 private_check=None, sync_directory=None):
        self.path = Path(path)
        if owner_uid is None:
            if not hasattr(os, "geteuid"):
                raise RuntimeError("alert journal requires POSIX observer identity")
            owner_uid = os.geteuid()
        self.owner_uid = owner_uid
        self.owner_check = owner_check or (lambda metadata: metadata.st_uid == self.owner_uid)
        self.private_check = private_check or (lambda metadata: not metadata.st_mode & 0o077)
        self.sync_directory = sync_directory or self._sync_directory
        if self.owner_uid <= 0:
            raise PermissionError("alert journal must be owned by an unprivileged observer")
        self._check_directory()
        self._ensure_file()

    def _check_directory(self):
        parent = self.path.parent
        metadata = parent.lstat()
        if (not stat.S_ISDIR(metadata.st_mode) or not self.owner_check(metadata)
                or not self.private_check(metadata)):
            raise PermissionError("alert directory must be observer-owned and private")

    def _ensure_file(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.path, flags, 0o600)
        except FileExistsError:
            self._open_checked(os.O_RDONLY)
            return
        try:
            os.fsync(descriptor)
            self._check_file_stat(os.fstat(descriptor))
        finally:
            os.close(descriptor)
        self.sync_directory()

    def _check_file_stat(self, metadata):
        if (not stat.S_ISREG(metadata.st_mode) or not self.owner_check(metadata)
                or not self.private_check(metadata)):
            raise PermissionError("alert file must be observer-owned, regular and private")

    def _open_checked(self, flags):
        descriptor = os.open(self.path, flags | getattr(os, "O_NOFOLLOW", 0))
        try:
            self._check_file_stat(os.fstat(descriptor))
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    def _sync_directory(self):
        descriptor = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def records(self) -> list[dict]:
        descriptor = self._open_checked(os.O_RDONLY)
        try:
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                raw = source.read()
        finally:
            os.close(descriptor)
        records, previous = [], "0" * 64
        for expected_sequence, line in enumerate(raw.splitlines(), 1):
            if not line:
                raise ValueError("empty alert journal record")
            record = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_pairs)
            digest = record.pop("digest", None)
            if (record.get("schema") != SCHEMA or record.get("sequence") != expected_sequence
                    or record.get("previous_digest") != previous
                    or digest != hashlib.sha256(_canonical(record)).hexdigest()):
                raise ValueError("alert journal chain verification failed")
            record["digest"] = digest
            previous = digest
            records.append(record)
        if raw and not raw.endswith(b"\n"):
            raise ValueError("alert journal has an incomplete final record")
        return records

    def deliver(self, source: str, kind: str, detail: str) -> str:
        if source not in {"paper", "testnet", "observer"} or not kind or len(kind) > 80:
            raise ValueError("invalid alert classification")
        if not isinstance(detail, str) or not detail or len(detail) > 160 or not detail.isprintable():
            raise ValueError("invalid alert detail")
        records = self.records()
        body = {"schema": SCHEMA, "sequence": len(records) + 1,
                "alert_id": str(uuid4()), "observed_at": datetime.now(timezone.utc).isoformat(),
                "source": source, "kind": kind, "detail": detail,
                "previous_digest": records[-1]["digest"] if records else "0" * 64}
        record = dict(body, digest=hashlib.sha256(_canonical(body)).hexdigest())
        line = _canonical(record) + b"\n"
        descriptor = self._open_checked(os.O_WRONLY | os.O_APPEND)
        try:
            if os.write(descriptor, line) != len(line):
                raise OSError("short alert journal write")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        self.sync_directory()
        if not any(item["alert_id"] == body["alert_id"] for item in self.records()):
            raise OSError("alert was not durably readable after delivery")
        return body["alert_id"]

    def recover(self, alert_id: str) -> dict:
        records = self.records()
        selected = next((record for record in records if record["alert_id"] == alert_id), None)
        if selected is None:
            raise KeyError(alert_id)
        return {"recovered": True, "alert_id": alert_id, "sequence": selected["sequence"],
                "record_count": len(records), "digest": selected["digest"]}


def observe_once(configs: dict, journal: AlertJournal, *, query=connect_peer) -> dict:
    """Check both authenticated socket peers and durably alert on failures."""
    if set(configs) != {"paper", "testnet"}:
        raise ValueError("both Paper and Testnet socket configurations are required")
    result = {"observed": {}, "alerts": []}
    for source in ("paper", "testnet"):
        config = configs[source]
        try:
            response = query(config["socket"], config["server_uid"])
            if response.get("connected") is not True:
                raise ValueError("peer_not_authenticated")
            result["observed"][source] = {"ok": True, "evidence": response["evidence"]}
        except Exception as exc:
            result["observed"][source] = {"ok": False, "error": type(exc).__name__}
            result["alerts"].append(journal.deliver(source, "peer_liveness_failed", type(exc).__name__))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    poll = commands.add_parser("poll", help="check both local service peers without an operator command")
    for name in ("paper", "testnet"):
        poll.add_argument(f"--{name}-socket", type=Path, required=True)
        poll.add_argument(f"--{name}-server-uid", type=int, required=True)
    poll.add_argument("--alert-file", type=Path, required=True)
    poll.add_argument("--interval-seconds", type=float, default=30)
    poll.add_argument("--once", action="store_true")
    poll.add_argument("--peer-only", action="store_true",
                      help="explicitly select the only supported mode: peer liveness, with no status request")
    recover = commands.add_parser("recover", help="verify a delivered alert after restart")
    recover.add_argument("--alert-file", type=Path, required=True)
    recover.add_argument("--alert-id", required=True)
    args = parser.parse_args(argv)
    try:
        journal = AlertJournal(args.alert_file)
        if args.command == "recover":
            print(json.dumps(journal.recover(args.alert_id), sort_keys=True))
            return 0
        if not 0.1 <= args.interval_seconds <= 3600:
            parser.error("interval must be between 0.1 and 3600 seconds")
        configs = {name: {"socket": getattr(args, f"{name}_socket"),
                          "server_uid": getattr(args, f"{name}_server_uid")}
                   for name in ("paper", "testnet")}
        stopping = False
        def stop(*_):
            nonlocal stopping
            stopping = True
        signal.signal(signal.SIGTERM, stop)
        while True:
            result = observe_once(configs, journal)
            print(json.dumps(result, sort_keys=True), flush=True)
            if args.once or stopping:
                return 0 if all(value["ok"] for value in result["observed"].values()) else 1
            time.sleep(args.interval_seconds)
    except (OSError, ValueError, KeyError) as exc:
        print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
