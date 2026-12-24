"""Run only with local fixtures. Never import the venue adapter or use system services."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

import operations
from operations import copy_database, probe


HERE = Path(__file__).resolve().parent
PY = [sys.executable, "-B"]


def wait_for(predicate):
    for _ in range(100):
        if predicate():
            return
        time.sleep(0.05)
    raise RuntimeError("timeout")


def refused(action):
    try:
        action()
    except (ValueError, FileExistsError, sqlite3.OperationalError):
        return
    raise AssertionError("unexpected acceptance")


def volume_guard(path):
    # A writable directory on the OS filesystem is insufficient even when its
    # filesystem identifier matches the supplied value.
    fsid = str(os.statvfs(path).f_fsid)
    refused(lambda: operations.verify_volume(path, fsid))
    with patch.object(Path, "is_mount", return_value=True):
        with patch.object(operations, "_filesystem_id", side_effect=lambda p: 42 if p == path else 7):
            operations.verify_volume(path, "42")
            for expected in ("", "0", "43", "42 ", "-1"):
                refused(lambda: operations.verify_volume(path, expected))
        with patch.object(operations, "_filesystem_id", return_value=42):
            refused(lambda: operations.verify_volume(path, "42"))
    for service in ("campaign", "observer"):
        unit = (HERE / f"gridlab-{service}.service").read_text().splitlines()
        assert "AssertPathIsMountPoint=/var/lib/gridlab" in unit
        assert "BindsTo=var-lib-gridlab.mount" in unit
        assert "After=var-lib-gridlab.mount" in unit
        assert any(line.startswith("ExecStartPre=") and line.endswith("operations.py verify-volume")
                   for line in unit)
    print("PASS missing, wrong and OS filesystem refusals, unit dependencies")


def database(path):
    db = path / "campaign.sqlite3"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        conn.executescript("""
            CREATE TABLE testnet_admission_metadata(singleton, campaign_id, generation_id, schema_version);
            INSERT INTO testnet_admission_metadata VALUES (1,'campaign','generation','v1');
            CREATE TABLE postings(id INTEGER PRIMARY KEY, amount TEXT);
            INSERT INTO postings VALUES(1,'0.12340000');
        """)
        code = """
import sqlite3,time
db = sqlite3.connect("campaign.sqlite3")
db.execute("INSERT INTO postings VALUES(2,'0.5000')")
db.commit()
db.execute("INSERT INTO postings VALUES(3,'0.7000')")
print("open",flush=True)
time.sleep(20)
"""
        with subprocess.Popen(PY + ["-c", code], cwd=path, stdout=subprocess.PIPE) as writer:
            try:
                assert writer.stdout.readline() == b"open\n"
                assert conn.execute("SELECT COUNT(*) FROM postings").fetchone() == (2,)
                conn.execute("PRAGMA busy_timeout=1")
                refused(lambda: conn.execute("BEGIN IMMEDIATE"))
            finally:
                writer.kill()
                writer.wait()
        copy = path / "copy.db"
        checksum = copy_database(db, copy)
        refused(lambda: copy_database(db, copy))
        refused(lambda: copy_database(copy, path / "bad", "0" * 64))
        restored = path / "restored.db"
        copy_database(copy, restored, checksum)
        (path / "copy.db-wal").touch()
        refused(lambda: copy_database(copy, path / "unexpected", checksum))
        with closing(sqlite3.connect(restored)) as other:
            assert other.execute("SELECT * FROM postings ORDER BY id").fetchall() == [
                (1, "0.12340000"), (2, "0.5000")]
            assert restored.stat().st_mode & 0o077 == 0
            other.execute("PRAGMA max_page_count=4")
            try:
                other.execute("INSERT INTO postings VALUES(4,zeroblob(1000000))")
            except sqlite3.DatabaseError as exc:
                assert "full" in str(exc)
            else:
                raise AssertionError("expected SQLITE_FULL")
            assert other.execute("SELECT COUNT(*) FROM postings").fetchone() == (2,)
    print("PASS WAL, lock contention, reader, killed writer, exact fixture amounts, backup, restore, disk full")


def observer_evidence(path, get):
    profile = dict(grid_id="eth", symbol="ETHUSDT", effective_profile_id="profile")
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=10)
    deadline = now + timedelta(seconds=60)
    identity = dict(campaign_id="campaign", generation_id="generation", manifest_id="manifest",
                    source_revision="1" * 40)
    status = dict(**identity, state="ACTIVE", profiles=[profile], order_authority=True,
                  schema_version="testnet-executable-campaign-status/v1",
                  started_at=start.isoformat(), deadline=deadline.isoformat())
    display = dict(status, order_authority=False, account_ready=True, private_ready=True)
    report = dict(**identity, schema_version="testnet-executable-campaign-monitor/v1",
                  state="running", samples=5, started_at_utc=start.isoformat(),
                  deadline_at_utc=deadline.isoformat(), terminal_reason=None,
                  current_reasons={"shared": [], "ETHUSDT": []},
                  current_states={"shared": "ready", "ETHUSDT": "ready"},
                  write_failures=0, monitor_error=None)

    def save(name, value):
        (path / name).write_text(json.dumps(value))

    def check_ready(expected, **changes):
        sampled = datetime.now(timezone.utc)
        save("readiness.json", report | dict(
            last_sample_at_utc=sampled.isoformat(),
            valid_until_utc=(sampled + timedelta(seconds=1)).isoformat(),
        ) | changes)
        assert get("ready") == expected, changes

    save("status.json", status)
    save("active-display.json", display)
    with closing(sqlite3.connect(path / "campaign.sqlite3")) as db:
        db.executescript("""
            ALTER TABLE testnet_admission_metadata ADD COLUMN manifest_id;
            UPDATE testnet_admission_metadata SET schema_version='testnet-shared-admission/v2', manifest_id='manifest';
            CREATE TABLE testnet_admission_allocations(grid_id,profile_id);
            INSERT INTO testnet_admission_allocations VALUES('eth','profile');
            CREATE TABLE testnet_campaign_placement_session(singleton,campaign_id,generation_id,deadline);
            CREATE TABLE testnet_campaign_stops(scope);
            CREATE TABLE testnet_campaign_executions(status);
            CREATE TABLE testnet_campaign_execution_conflicts(id);
            CREATE TABLE testnet_campaign_settlement_quarantines(id);
            CREATE TABLE testnet_campaign_reconciliation_holds(cleared_at);
        """)
        db.execute("INSERT INTO testnet_campaign_placement_session VALUES (1,'campaign','generation',?)",
                   (status["deadline"],))
        db.commit()
        check_ready(200)
        check_ready(503, current_reasons={"shared": []}, current_states={"shared": "ready"})
        check_ready(503, current_states={"shared": "ready", "ETHUSDT": "unknown"})
        check_ready(503, current_reasons={"shared": [], "ETHUSDT": ["quote_stale"]})
        check_ready(503, samples=0)
        check_ready(503, write_failures=1)
        check_ready(503, monitor_error="fixture")
        check_ready(503, terminal_reason="account_stop")
        check_ready(503, last_sample_at_utc=(deadline - timedelta(seconds=1)).isoformat())
        check_ready(503, valid_until_utc=deadline.isoformat())
        check_ready(503, last_sample_at_utc=(now - timedelta(seconds=1.3)).isoformat())
        check_ready(503, valid_until_utc=now.isoformat())
        check_ready(503, deadline_at_utc=(deadline + timedelta(seconds=1)).isoformat())
        for field in identity:
            check_ready(503, **{field: "foreign"})
        save("active-display.json", dict(display, generation_id="foreign"))
        check_ready(503)
        save("active-display.json", display)
        save("status.json", dict(status, order_authority=False))
        check_ready(503)
        save("status.json", status)
        for statement in (
            "UPDATE testnet_admission_metadata SET generation_id='foreign'",
            "UPDATE testnet_admission_allocations SET profile_id='foreign'",
            "DELETE FROM testnet_campaign_placement_session",
            "INSERT INTO testnet_campaign_stops VALUES ('grid:eth')",
            "INSERT INTO testnet_campaign_executions VALUES ('UNRESOLVED')",
            "INSERT INTO testnet_campaign_execution_conflicts VALUES (1)",
            "INSERT INTO testnet_campaign_settlement_quarantines VALUES (1)",
            "INSERT INTO testnet_campaign_reconciliation_holds VALUES (NULL)",
        ):
            # Use a separate in-memory rollback snapshot of this disposable fixture.
            with closing(sqlite3.connect(":memory:")) as clean:
                db.backup(clean)
                db.execute(statement)
                db.commit()
                check_ready(503)
                clean.backup(db)
        check_ready(200)
        # Commit STOP during the last JSON reread without changing any JSON.
        original_read = operations.read
        reads = 0

        def stop_during_reread(file):
            nonlocal reads
            data = original_read(file)
            if file.name == "active-display.json":
                reads += 1
                if reads == 2:
                    db.execute("INSERT INTO testnet_campaign_stops VALUES ('account')")
                    db.commit()
            return data

        assert probe(path, 1)["ready"]
        with patch.object(operations, "read", stop_during_reread):
            result = probe(path, 1)
        assert reads == 2 and result["fresh"] and not result["ready"]
        check_ready(503)
    save("status.json", dict(status, order_authority=False, state="STOPPED",
                             reconciled=True, private_handoff_pending=False))
    check_ready(503, state="terminal", terminal_reason="account_stop")
    ledger = dict(**identity, source_coverage_complete=True, conflict_execution_ids=[],
                  quarantined_command_ids=[], unresolved_execution_ids=[], reconciliation_hold_reasons=[],
                  reason_codes=[], unexplained_native_differences={}, unsettled_native_deltas={},
                  account_stop_state={"status": "STOPPED"},
                  report_readiness=dict(consistent=True, status="CONSISTENT", reason_codes=[]))
    save("financial-terminal.json", ledger)
    assert probe(path, 1)["financial_ok"]
    for fields in ({"source_revision": "foreign"}, {"reconciliation_hold_reasons": ["pending"]},
                   {"unexplained_native_differences": {"USDT": "0.00000001"}}):
        save("financial-terminal.json", ledger | fields)
        assert not probe(path, 1)["financial_ok"]


def observer(path):
    sock = path / "status.sock"
    command = PY + [str(HERE / "operations.py"), "observe", str(path), str(sock), "--reserve", "1"]

    def get(route):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(sock))
            client.sendall(f"GET /{route} HTTP/1.0\r\n\r\n".encode())
            return int(client.recv(1024).split()[1])

    assert not probe(path, 2**60)["healthy"]
    for crash in (True, False):
        with subprocess.Popen(command, stdout=subprocess.DEVNULL) as process:
            try:
                def listening():
                    if process.poll() is not None:
                        raise RuntimeError("observer exited before accepting requests")
                    try:
                        return get("health") == 200
                    except (FileNotFoundError, ConnectionRefusedError):
                        # A killed observer leaves its old socket until restart.
                        return False

                wait_for(listening)
                assert get("health") == 200 and get("metrics") == 200 and get("ready") == 503
                assert subprocess.run(command, stderr=subprocess.DEVNULL, timeout=3).returncode != 0
                assert get("health") == 200
                if crash:
                    process.kill()
                    assert process.wait(timeout=3) == -signal.SIGKILL
                    continue
                observer_evidence(path, get)
                process.terminate()
                assert process.wait(timeout=3) == 0 and not sock.exists()
            finally:
                if process.poll() is None:
                    process.kill()
    print("PASS local endpoints, fail-closed readiness, exclusive lock, abrupt exit, restart, SIGTERM")


def controller(path):
    fixture = """
from campaign import supervise
import sys
from pathlib import Path
child = [sys.executable, '-c', "from pathlib import Path; import time; Path('started').touch()\\nfor i in range(100):\\n if Path('stop').exists(): break\\n time.sleep(.05)"]
stop = [sys.executable, '-c', "from pathlib import Path; Path('stop').touch()"]
sys.exit(supervise(child, stop, Path('campaign.sqlite3')))
"""
    with subprocess.Popen(PY + ["-c", fixture], cwd=path, env={"PYTHONPATH": str(HERE)}) as supervisor:
        try:
            wait_for(lambda: (path / "started").exists())
            supervisor.terminate()
            assert supervisor.wait(timeout=4) == 0 and (path / "stop").exists()
        finally:
            if supervisor.poll() is None:
                supervisor.kill()
    print("PASS SIGTERM to supervised STOP using a stand-in child")


if __name__ == "__main__":
    from campaign import supported_stage

    assert all(supported_stage(stage) for stage in (
        "t05", "t06", "t07", "t07auto", "t07auto2", "t07auto3", "t07final",
    ))
    assert not any(supported_stage(stage) for stage in (
        "prod", "t07auto4", "", "t07auto ", "t07final ", "t07final --retry-evidence",
    ))
    if not __debug__:
        raise RuntimeError("assertions required")
    os.umask(0o077)
    with TemporaryDirectory() as root:
        work = Path(root) / "gríd"
        work.mkdir()
        volume_guard(work)
        database(work)
        observer(work)
        controller(work)
