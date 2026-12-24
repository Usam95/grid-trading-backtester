"""Recorded-only Testnet operator socket; it cannot reach a venue or start a run."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import struct
import sys
import threading
from uuid import UUID

MAX_REQUEST = 4096
MAX_RESPONSE = 65536
MAX_REASON = 160
MAX_EXPIRY = timedelta(minutes=5)
_ACTIONS = {"status", "health", "preview", "confirm"}
_FORBIDDEN_KEY = re.compile(r"(?i)(api.?key|secret|signature|authorization|credential|private.?key)")


def utc_now():
    return datetime.now(timezone.utc)


def _unique_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate request key")
    return value


def _no_secrets(value):
    if isinstance(value, dict):
        if any(_FORBIDDEN_KEY.search(str(key)) for key in value):
            raise ValueError("recording contains forbidden credential material")
        for item in value.values():
            _no_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _no_secrets(item)


def load_recording(path: Path) -> dict:
    if path.is_symlink() or path.stat().st_size > MAX_RESPONSE:
        raise ValueError("unsafe recorded status input")
    document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    _no_secrets(document)
    if (set(document) != {"schema", "evidence_class", "run_id", "grids"}
            or document["schema"] != "recorded-testnet-operator/v1"
            or document["evidence_class"] != "synthetic-recorded"
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", document["run_id"])
            or not isinstance(document["grids"], dict) or not document["grids"]):
        raise ValueError("invalid synthetic Testnet recording")
    for symbol, facts in document["grids"].items():
        if (not re.fullmatch(r"[A-Z0-9]{1,20}", symbol)
                or not isinstance(facts, dict)
                or set(facts) != {"status", "health"}
                or not isinstance(facts["status"], str)
                or not isinstance(facts["health"], dict)):
            raise ValueError("invalid per-grid recorded status")
    return document


def validate_policy(document, run_id, symbols):
    if (set(document) != {"schema", "runs"}
            or document["schema"] != "recorded-testnet-operators/v1"
            or set(document["runs"]) != {run_id}):
        raise ValueError("invalid recorded operator policy")
    grants = document["runs"][run_id]
    if (set(grants) != {"account_uids", "grid_uids"}
            or not isinstance(grants["grid_uids"], dict)
            or not set(grants["grid_uids"]) <= set(symbols)):
        raise ValueError("invalid recorded operator scope")
    for uids in (grants["account_uids"], *grants["grid_uids"].values()):
        if (not isinstance(uids, list) or not uids
                or any(type(uid) is not int or not 0 < uid < 2**32 - 1 for uid in uids)):
            raise ValueError("invalid authorized operator UID")
    return grants


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


class RecordedOperator:
    """Durable control overlay on synthetic recorded facts, frozen on restart."""

    def __init__(self, database: Path, recording: dict, policy: dict, *, now=utc_now):
        self.database = Path(database)
        self.recording = recording
        self.run_id = recording["run_id"]
        self.grids = recording["grids"]
        self.grants = validate_policy(policy, self.run_id, self.grids)
        self.identity = hashlib.sha256(_canonical({"recording": recording, "policy": policy}).encode()).hexdigest()
        self.now = now
        self.lock = threading.RLock()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operator_commands(
                    request_id TEXT PRIMARY KEY, uid INTEGER NOT NULL,
                    request_json TEXT NOT NULL, result_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operator_previews(
                    preview_id TEXT PRIMARY KEY, uid INTEGER NOT NULL,
                    target TEXT NOT NULL, grid TEXT, reason TEXT NOT NULL,
                    digest TEXT NOT NULL, nonce TEXT NOT NULL, expires_at TEXT NOT NULL,
                    identity TEXT NOT NULL, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grid_controls(
                    grid TEXT PRIMARY KEY, control TEXT NOT NULL, reason TEXT NOT NULL,
                    request_id TEXT NOT NULL, changed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operator_meta(
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(operator_previews)")}
            expected_columns = {"preview_id", "uid", "target", "grid", "reason", "digest",
                                "nonce", "expires_at", "identity", "state"}
            if columns != expected_columns:
                raise ValueError("incompatible recorded operator state; remain frozen")
            prior_identity = db.execute(
                "SELECT value FROM operator_meta WHERE key='deployment_identity'"
            ).fetchone()
            if prior_identity and prior_identity[0] != self.identity:
                raise ValueError("recording, policy or release identity changed; remain frozen")
            db.execute("INSERT OR IGNORE INTO operator_meta VALUES('deployment_identity',?)",
                       (self.identity,))
            # A process restart never resumes an operator preview or campaign.
            db.execute("UPDATE operator_previews SET state='restart_invalidated' WHERE state='pending'")

    def _authorize(self, uid, grid):
        if type(uid) is not int or uid not in self.grants["account_uids"] and uid not in self.grants["grid_uids"].get(grid, []):
            raise PermissionError("unauthorized recorded operator scope")
        if grid is not None and grid not in self.grids:
            raise ValueError("unknown recorded grid")
        if grid is None and uid not in self.grants["account_uids"]:
            raise PermissionError("account authorization required for all-grid scope")

    def request(self, uid: int, request: dict) -> dict:
        if not isinstance(request, dict) or request.get("action") not in _ACTIONS:
            raise ValueError("unsupported recorded operator request")
        action = request["action"]
        expected = {
            "status": {"action", "run_id", "grid"},
            "health": {"action", "run_id", "grid"},
            "preview": {"action", "run_id", "grid", "request_id", "expires_at", "target", "reason"},
            "confirm": {"action", "run_id", "grid", "request_id", "preview_id", "digest", "nonce"},
        }[action]
        if set(request) - {"grid"} != expected - {"grid"} or request.get("run_id") != self.run_id:
            raise ValueError("request fields or run scope do not match")
        grid = request.get("grid")
        self._authorize(uid, grid)
        if action in ("status", "health"):
            return self.status(grid, health=action == "health")
        request_id = str(UUID(request["request_id"]))
        if request_id != request["request_id"]:
            raise ValueError("request ID must be canonical UUID")
        raw = _canonical(request)
        with self.lock, closing(sqlite3.connect(self.database, timeout=5)) as db:
            db.execute("PRAGMA synchronous=FULL")
            old = db.execute("SELECT uid,request_json,result_json FROM operator_commands WHERE request_id=?",
                             (request_id,)).fetchone()
            if old:
                if old[0:2] != (uid, raw):
                    raise ValueError("request ID replay conflicts with prior command")
                return json.loads(old[2])
            now = self.now()
            if action == "preview":
                self._expiry(request["expires_at"], now)
                if (request["target"] not in {"start", "pause", "stop"}
                        or (request["target"] == "start" and grid is not None)
                        or not isinstance(request["reason"], str)
                        or not request["reason"].strip() or len(request["reason"]) > MAX_REASON
                        or not request["reason"].isprintable()):
                    raise ValueError("invalid scoped control preview")
                nonce = secrets.token_urlsafe(24)
                material = {"run_id": self.run_id, "uid": uid, "target": request["target"],
                            "grid": grid, "reason": request["reason"], "nonce": nonce,
                            "expires_at": request["expires_at"], "identity": self.identity,
                            "evidence_class": "synthetic-recorded"}
                digest = hashlib.sha256(_canonical(material).encode()).hexdigest()
                db.execute("INSERT INTO operator_previews VALUES(?,?,?,?,?,?,?,?,?, 'pending')",
                           (request_id, uid, request["target"], grid, request["reason"], digest,
                            nonce, request["expires_at"], self.identity))
                result = {"ok": True, "phase": "previewed", "preview_id": request_id,
                          "digest": digest, "nonce": nonce, "expires_at": request["expires_at"],
                          "identity": self.identity,
                          "evidence_class": "synthetic-recorded", "live_actions_enabled": False}
            else:
                preview_id = str(UUID(request["preview_id"]))
                row = db.execute("SELECT uid,target,grid,reason,digest,nonce,expires_at,identity,state "
                                 "FROM operator_previews WHERE preview_id=?", (preview_id,)).fetchone()
                if (row is None or row[0] != uid or row[4] != request["digest"]
                        or row[5] != request["nonce"] or row[7] != self.identity or row[8] != "pending"
                        or now >= self._expiry(row[6], now, allow_expired=True)):
                    raise ValueError("preview is absent, expired, used or mismatched")
                _, target, target_grid, reason, _, _, _, _, _ = row
                if target_grid != grid:
                    raise ValueError("confirmation scope differs from preview")
                scopes = [target_grid] if target_grid else sorted(self.grids)
                if target == "stop":
                    db.execute("UPDATE operator_previews SET state='stop_invalidated' "
                               "WHERE state='pending' AND target != 'stop' "
                               "AND (? IS NULL OR grid IS NULL OR grid=?)", (target_grid, target_grid))
                control = "start_authorized" if target == "start" else target
                for symbol in scopes:
                    db.execute("INSERT INTO grid_controls VALUES(?,?,?,?,?) ON CONFLICT(grid) DO UPDATE SET "
                               "control=excluded.control,reason=excluded.reason,request_id=excluded.request_id,"
                               "changed_at=excluded.changed_at",
                               (symbol, control, reason, request_id, now.isoformat()))
                db.execute("UPDATE operator_previews SET state='confirmed' WHERE preview_id=?", (preview_id,))
                result = {"ok": True, "phase": "recorded_" + control, "grids": scopes,
                          "identity": self.identity,
                          "evidence_class": "synthetic-recorded", "live_actions_enabled": False}
            db.execute("INSERT INTO operator_commands VALUES(?,?,?,?)",
                       (request_id, uid, raw, _canonical(result)))
            db.commit()
            return result

    @staticmethod
    def _expiry(value, now, *, allow_expired=False):
        if not isinstance(value, str):
            raise ValueError("expiry must be UTC")
        try:
            expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("expiry must be UTC") from exc
        if expiry.utcoffset() != timedelta(0) or expiry > now + MAX_EXPIRY:
            raise ValueError("expiry must be UTC and within five minutes")
        if not allow_expired and expiry <= now:
            raise ValueError("preview expired")
        return expiry

    def status(self, grid=None, *, health=False):
        symbols = [grid] if grid else sorted(self.grids)
        with closing(sqlite3.connect(self.database)) as db:
            rows = {row[0]: {"control": row[1], "reason": row[2], "changed_at": row[4]}
                    for row in db.execute("SELECT grid,control,reason,request_id,changed_at FROM grid_controls")}
        values = {symbol: {"recorded_status": self.grids[symbol]["status"],
                           "operator_control": rows.get(symbol, {}).get("control", "none"),
                           "phase": "frozen"} for symbol in symbols}
        if health:
            for symbol in symbols:
                values[symbol]["health"] = self.grids[symbol]["health"]
        return {"ok": True, "run_id": self.run_id, "phase": "frozen", "grids": values,
                "evidence_class": "synthetic-recorded", "live_actions_enabled": False}


def _peer_uid(connection):
    if not hasattr(socket, "SO_PEERCRED"):
        raise OSError("Linux SO_PEERCRED is required")
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _, uid, _ = struct.unpack("3i", raw)
    return uid


def serve_client(connection, controller):
    connection.settimeout(5)
    uid = _peer_uid(connection)
    data = bytearray()
    while b"\n" not in data:
        part = connection.recv(min(1024, MAX_REQUEST + 1 - len(data)))
        if not part:
            raise ValueError("incomplete request")
        data.extend(part)
        if len(data) > MAX_REQUEST:
            raise ValueError("request exceeds byte limit")
    line, trailing = bytes(data).split(b"\n", 1)
    if trailing:
        raise ValueError("unexpected trailing request data")
    request = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_pairs,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid number")))
    response = controller.request(uid, request)
    encoded = _canonical(response).encode() + b"\n"
    if len(encoded) > MAX_RESPONSE:
        raise ValueError("response exceeds byte limit")
    connection.sendall(encoded)


def run_server(socket_path: Path, controller: RecordedOperator):
    if sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("recorded operator requires Linux SO_PEERCRED")
    socket_path = Path(socket_path)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    if socket_path.exists() or socket_path.is_symlink():
        raise FileExistsError("operator socket path already exists")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(socket_path))
        os.chmod(socket_path, 0o660)
        server.listen(16)
        while True:
            connection, _ = server.accept()
            with connection:
                try:
                    serve_client(connection, controller)
                except Exception as exc:
                    payload = _canonical({"ok": False, "error": type(exc).__name__}).encode() + b"\n"
                    try:
                        connection.sendall(payload[:MAX_RESPONSE])
                    except OSError:
                        # A disconnected client must not disable later STOP requests.
                        pass
    finally:
        server.close()
        if socket_path.is_socket():
            socket_path.unlink()


def build_client_request(args):
    request = {"action": args.action, "run_id": args.run_id}
    if args.grid is not None:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", args.grid):
            raise ValueError("invalid grid")
        request["grid"] = args.grid
    if args.action == "preview":
        if args.target not in {"start", "pause", "stop"} or not args.reason or not args.request_id or not args.expires_at:
            raise ValueError("preview requires target, reason, request ID and expiry")
        request.update(request_id=str(UUID(args.request_id)), expires_at=args.expires_at,
                       target=args.target, reason=args.reason)
    elif args.action == "confirm":
        if not all((args.request_id, args.preview_id, args.digest, args.nonce)):
            raise ValueError("confirm requires request ID, preview ID, digest and nonce")
        if not re.fullmatch(r"[0-9a-f]{64}", args.digest):
            raise ValueError("confirmation digest must be SHA256")
        request.update(request_id=str(UUID(args.request_id)), preview_id=str(UUID(args.preview_id)),
                       digest=args.digest, nonce=args.nonce)
    elif any((args.request_id, args.expires_at, args.target, args.reason,
              args.preview_id, args.digest, args.nonce)):
        raise ValueError("mutation fields do not apply to a read request")
    return request


def exchange(socket_path: Path, expected_server_uid: int, request: dict) -> dict:
    if (sys.platform != "linux" or not hasattr(socket, "SO_PEERCRED")
            or type(expected_server_uid) is not int or expected_server_uid < 0):
        raise RuntimeError("client requires Linux SO_PEERCRED and an expected server UID")
    socket_path = Path(socket_path)
    if socket_path.is_symlink() or not socket_path.is_socket():
        raise ValueError("operator endpoint is not a Unix socket")
    encoded = _canonical(request).encode() + b"\n"
    if len(encoded) > MAX_REQUEST:
        raise ValueError("request exceeds byte limit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(socket_path))
        peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[1] != expected_server_uid:
            raise PermissionError("unexpected operator service UID")
        client.sendall(encoded)
        response = bytearray()
        while b"\n" not in response:
            chunk = client.recv(min(4096, MAX_RESPONSE + 1 - len(response)))
            if not chunk:
                raise ValueError("incomplete operator response")
            response.extend(chunk)
            if len(response) > MAX_RESPONSE:
                raise ValueError("response exceeds byte limit")
        line, trailing = bytes(response).split(b"\n", 1)
        if trailing:
            raise ValueError("unexpected trailing response data")
    result = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError("invalid operator response")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="serve the synthetic recorded Testnet facts")
    serve.add_argument("--recording", type=Path, required=True)
    serve.add_argument("--policy", type=Path, required=True)
    serve.add_argument("--state", type=Path, required=True)
    serve.add_argument("--socket", type=Path, required=True)
    client = sub.add_parser("client", help="issue one scoped recorded operator request")
    client.add_argument("action", choices=sorted(_ACTIONS))
    client.add_argument("--socket", type=Path, required=True)
    client.add_argument("--server-uid", type=int, required=True)
    client.add_argument("--run-id", required=True)
    client.add_argument("--grid")
    client.add_argument("--request-id")
    client.add_argument("--expires-at")
    client.add_argument("--target", choices=("start", "pause", "stop"))
    client.add_argument("--reason")
    client.add_argument("--preview-id")
    client.add_argument("--digest")
    client.add_argument("--nonce")
    args = parser.parse_args(argv)
    if args.command == "serve":
        if sys.platform != "linux":
            parser.error("serve only on Linux with SO_PEERCRED")
        policy = json.loads(args.policy.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
        controller = RecordedOperator(args.state / "operator.sqlite3", load_recording(args.recording), policy)
        run_server(args.socket, controller)
        return 0
    request = build_client_request(args)
    result = exchange(args.socket, args.server_uid, request)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
