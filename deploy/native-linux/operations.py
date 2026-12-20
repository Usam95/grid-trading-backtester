"""Local read-only observer and offline SQLite copy operations. No exchange client."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shutil
import signal
import socketserver
import sqlite3
import time


def _filesystem_id(path):
    return os.statvfs(path).f_fsid


def verify_volume(path, expected):
    """Require the administrator-pinned filesystem, never the underlying directory."""
    if path.resolve(strict=True) != path or not path.is_mount():
        raise ValueError("state volume is not mounted")
    actual = _filesystem_id(path)
    if not actual or str(actual) != expected or actual in (
        _filesystem_id(path.parent), _filesystem_id(Path("/"))
    ):
        raise ValueError("unexpected state filesystem")


def read(path):
    if path.is_symlink() or path.stat().st_size > 16_777_216:
        raise ValueError("unsafe input")
    return json.loads(path.read_text(encoding="utf-8"))


def _instant(value):
    # Python 3.10 in the standalone rehearsal needs an explicit UTC offset.
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError("UTC required")
    return instant


def _unlatched(database, status):
    """Observe the same STOP and settlement holds as the campaign dispatch gate."""
    expected = sorted((p["grid_id"], p["effective_profile_id"]) for p in status["profiles"])
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        metadata = db.execute(
            "SELECT schema_version,campaign_id,generation_id,manifest_id "
            "FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone()
        session = db.execute(
            "SELECT campaign_id,generation_id,deadline FROM testnet_campaign_placement_session "
            "WHERE singleton=1"
        ).fetchone()
        profiles = db.execute(
            "SELECT grid_id,profile_id FROM testnet_admission_allocations ORDER BY grid_id"
        ).fetchall()
        return (
            metadata == ("testnet-shared-admission/v2", status["campaign_id"],
                         status["generation_id"], status["manifest_id"])
            and session == (status["campaign_id"], status["generation_id"], status["deadline"])
            and profiles == expected
            and not any(db.execute(statement).fetchone() for statement in (
                "SELECT 1 FROM testnet_campaign_stops LIMIT 1",
                "SELECT 1 FROM testnet_campaign_executions WHERE status IN ('UNRESOLVED','CONFLICT') LIMIT 1",
                "SELECT 1 FROM testnet_campaign_execution_conflicts LIMIT 1",
                "SELECT 1 FROM testnet_campaign_settlement_quarantines LIMIT 1",
                "SELECT 1 FROM testnet_campaign_reconciliation_holds WHERE cleared_at IS NULL LIMIT 1",
            ))
        )


def probe(directory, reserve):
    now = datetime.now(timezone.utc)
    free = shutil.disk_usage(directory.parent).free
    result = dict(utc=now.isoformat(), free_bytes=free, healthy=free >= reserve,
                  ready=False, order_authority=False, evidence=False)
    try:
        status = read(directory / "status.json")
        report = read(directory / "readiness.json")
        database = directory.absolute() / "campaign.sqlite3"
        if database.resolve() != database or not database.is_file():
            return result
        result["database_bytes"] = database.stat().st_size
        failures = report["write_failures"]
        if type(failures) is not int or failures < 0:
            raise ValueError
        result.update(write_failures=failures, reconciled=status.get("reconciled") is True,
                      monitor_ok=failures == 0 and report["monitor_error"] is None)
        identity = ("campaign_id", "generation_id", "manifest_id", "source_revision")
        if not all(isinstance(status[key], str) and status[key] and status[key] == report[key]
                   for key in identity):
            return result
        if status["state"] == "STOPPED":
            result["financial_ok"] = False
            ledger = read(directory / "financial-terminal.json")
            result["financial_ok"] = (
                all(ledger[key] == status[key] for key in identity)
                and status["order_authority"] is False
                and status["private_handoff_pending"] is False
                and ledger["account_stop_state"]["status"] == "STOPPED"
                and ledger["source_coverage_complete"] is True
                and ledger["report_readiness"]["consistent"] is True
                and ledger["report_readiness"]["status"] == "CONSISTENT"
                and ledger["report_readiness"]["reason_codes"] == []
                and all(ledger[key] == [] for key in (
                    "conflict_execution_ids", "quarantined_command_ids", "unresolved_execution_ids",
                    "reconciliation_hold_reasons", "reason_codes",
                ))
                and ledger["unexplained_native_differences"] == {}
                and ledger["unsettled_native_deltas"] == {}
                and result["reconciled"]
            )
            result["evidence"] = True
            return result
        display = read(directory / "active-display.json")
        if not all(status[key] == display[key] for key in identity):
            return result
        profiles = status["profiles"]
        scopes = {"shared", *(profile["symbol"] for profile in profiles)}
        if not (
            status["schema_version"] == display["schema_version"] == "testnet-executable-campaign-status/v1"
            and report["schema_version"] == "testnet-executable-campaign-monitor/v1"
            and type(profiles) is list and profiles and profiles == display["profiles"]
            and all(isinstance(key, str) and key for key in scopes)
            and all(isinstance(p[key], str) and p[key] for p in profiles
                    for key in ("grid_id", "effective_profile_id"))
            and len({p["grid_id"] for p in profiles}) == len(profiles)
            and len(scopes) == len(profiles) + 1
            and type(report["samples"]) is int and report["samples"] > 0
            and status["started_at"] == display["started_at"]
            and status["deadline"] == display["deadline"]
            and _instant(status["started_at"]) == _instant(report["started_at_utc"])
            and _instant(status["deadline"]) == _instant(report["deadline_at_utc"])
        ):
            return result
        sample = _instant(report["last_sample_at_utc"])
        expiry = _instant(report["valid_until_utc"])
        # A concurrent publication or STOP must not reuse an older positive result.
        unlatched = _unlatched(database, status)
        if (read(directory / "status.json") != status or read(directory / "readiness.json") != report
                or read(directory / "active-display.json") != display):
            return result
        now = datetime.now(timezone.utc)
        fresh = (
            _instant(status["started_at"]) <= sample <= now < expiry <= _instant(status["deadline"])
            and (expiry - sample).total_seconds() <= 1.25
            and 0 <= now.timestamp() - (directory / "active-display.json").stat().st_mtime < 5
        )
        result.update(evidence=True, fresh=fresh, account_ready=display["account_ready"] is True,
                      private_ready=display["private_ready"] is True)
        result["ready"] = (
            result["healthy"] and result["monitor_ok"] and result["account_ready"] and result["private_ready"]
            and fresh and status["state"] == display["state"] == "ACTIVE"
            and report["state"] == "running" and report["terminal_reason"] is None
            and status["order_authority"] is True and display["order_authority"] is False
            and report["current_reasons"] == {scope: [] for scope in scopes}
            and report["current_states"] == {scope: "ready" for scope in scopes}
            and unlatched
            # Use a new SQLite snapshot after the JSON rereads. STOP and
            # settlement latches can change independently of those files.
            and _unlatched(database, status)
            and datetime.now(timezone.utc) < expiry
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, sqlite3.Error, RuntimeError):
        result["ready"] = False
    return result


def observe(directory, socket, reserve):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(1)
            super().setup()

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path not in ("/health", "/ready", "/metrics"):
                self.send_error(404)
                return
            data = probe(directory, reserve)
            ok = data["ready" if self.path == "/ready" else "healthy"]
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    class Local(socketserver.UnixStreamServer):
        def handle_error(self, *args):
            print('{"event":"probe_error"}', flush=True)

    stopping = False

    def stop(*args):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    with socket.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if socket.is_socket():
            socket.unlink()
        with Local(str(socket), Handler) as server:
            server.timeout = 0.25
            next_log = 0.0
            while not stopping:
                if time.monotonic() >= next_log:
                    print(json.dumps(probe(directory, reserve)), flush=True)
                    next_log = time.monotonic() + 30
                server.handle_request()
        socket.unlink()
        print('{"event":"observer_stopped"}', flush=True)


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def check(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("database integrity")
    row = db.execute("SELECT campaign_id,generation_id,schema_version FROM testnet_admission_metadata WHERE singleton=1").fetchone()
    if not row or not all(row):
        raise ValueError("campaign metadata unavailable")
    return row


def copy_database(source, destination, expected=None):
    """Quiesced owner only. A copy never replaces existing state."""
    if source.is_symlink() or not source.is_file() or source.resolve() == destination.resolve():
        raise ValueError("unsafe path")
    if expected is not None:
        if digest(source) != expected or any(
            Path(str(source) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")
        ):
            raise ValueError("backup digest or unexpected sidecars")
    if any(Path(str(destination) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("destination sidecars exist")
    options = "?mode=ro&immutable=1" if expected is not None else "?mode=ro"
    with closing(sqlite3.connect(source.resolve().as_uri() + options, uri=True)) as src:
        identity = check(src)
        destination.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            if check(dst) != identity:
                raise ValueError("copy identity")
    with destination.open("rb") as file:
        os.fsync(file.fileno())
    handle = os.open(destination.parent, os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
    return digest(destination)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("verify-volume")
    observer = commands.add_parser("observe")
    observer.add_argument("directory", type=Path)
    observer.add_argument("socket", type=Path)
    observer.add_argument("--reserve", type=int, default=2**30)
    for name in ("backup", "restore"):
        command = commands.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("destination", type=Path)
        if name == "restore":
            command.add_argument("sha256")
    args = parser.parse_args()
    if args.action == "verify-volume":
        verify_volume(Path("/var/lib/gridlab"), os.environ.get("GRIDLAB_VOLUME_FSID"))
    elif args.action == "observe":
        if args.reserve <= 0 or args.directory.is_symlink():
            parser.error("invalid observer settings")
        observe(args.directory, args.socket, args.reserve)
    else:
        print(copy_database(args.source, args.destination, getattr(args, "sha256", None)))


if __name__ == "__main__":
    main()
