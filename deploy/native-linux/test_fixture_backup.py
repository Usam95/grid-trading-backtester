"""Bounded online backup cadence against recorded Paper and Testnet journals."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
import sys
from pathlib import Path
import threading
import time

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_report_liveness import (
    capture_testnet_local_backup, verify_testnet_backup_for_restore,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "gridlab" / "tests"))

from test_testnet_executable_transport_rehearsal import (  # noqa: E402
    RehearsalVenue, run_recorded_campaign,
)
from test_ticket182_bundle import campaign as build_paper_campaign  # noqa: E402


def _schema(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()


def _has_table(path, table):
    try:
        return table in {row[1] for row in _schema(path) if row[0] == "table"}
    except sqlite3.Error:
        return False


def _paper_snapshot(source, destination):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        before = src.execute("PRAGMA data_version").fetchone()[0]
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst, pages=1, sleep=0.001)
            assert dst.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        after = src.execute("PRAGMA data_version").fetchone()[0]
    return before != after


def _paper_backups_while_campaign_runs(tmp_path, monkeypatch):
    from gridlab.runtime.paper_campaign_session import PaperRuntimeSession

    root = tmp_path / "paper-fixture"
    database = root / "runtime" / "BTCUSDT.sqlite3"
    results, errors = [], []
    stop = threading.Event()
    original_stop = PaperRuntimeSession.stop
    worker = None

    def backup_until_campaign_finishes():
        deadline = time.monotonic() + 8
        while not stop.is_set() and time.monotonic() < deadline and len(results) < 32:
            if database.is_file() and _has_table(database, "runtime_journal"):
                target = tmp_path / f"paper-online-backup-{len(results):02d}.sqlite3"
                try:
                    changed = _paper_snapshot(database, target)
                    results.append((target, changed, _schema(target)))
                except sqlite3.Error as exc:
                    errors.append(type(exc).__name__)
            else:
                time.sleep(0.002)
            time.sleep(0.002)

    def stop_and_start_backups(session, *args, **kwargs):
        nonlocal worker
        result = original_stop(session, *args, **kwargs)
        if worker is None:
            worker = threading.Thread(target=backup_until_campaign_finishes, daemon=True)
            worker.start()
        return result

    monkeypatch.setattr(PaperRuntimeSession, "stop", stop_and_start_backups)
    try:
        build_paper_campaign(root)
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=3)
    assert worker is not None and not worker.is_alive()
    assert not errors
    return database, results


def _testnet_backups_while_campaign_runs(tmp_path, monkeypatch):
    root = tmp_path / "testnet-fixture"
    directory = root / "real-io-rehearsal"
    database = directory / "campaign.sqlite3"
    artifacts = tmp_path / "testnet-concurrent-backups"
    results, errors = [], []
    stop, started = threading.Event(), threading.Event()
    original_record_request = RehearsalVenue.record_request
    worker = None

    def backup_until_campaign_finishes():
        deadline = time.monotonic() + 10
        while not stop.is_set() and time.monotonic() < deadline and len(results) < 32:
            if database.is_file() and _has_table(database, "testnet_campaign_executions"):
                try:
                    with closing(sqlite3.connect(
                        database.resolve().as_uri() + "?mode=ro", uri=True
                    )) as observer:
                        before = observer.execute("PRAGMA data_version").fetchone()[0]
                        backup = capture_testnet_local_backup(
                            database, artifacts,
                            captured_at=DomainTime(datetime.now(timezone.utc)
                                                   + timedelta(microseconds=len(results))),
                            pages_per_step=1, compression="gzip",
                        )
                        after = observer.execute("PRAGMA data_version").fetchone()[0]
                    restored = tmp_path / f"testnet-copy-{len(results)}.sqlite3"
                    verify_testnet_backup_for_restore(
                        backup.manifest_path, expected_account_scope_id=backup.account_scope_id,
                        expected_campaign_id=backup.campaign_id,
                        expected_generation_id=backup.generation_id,
                        expected_manifest_id=backup.manifest_id, restore_to=restored,
                    )
                    results.append((backup.backup_id, before != after, _schema(restored)))
                except (OSError, sqlite3.Error, ValueError) as exc:
                    errors.append(type(exc).__name__)
            else:
                time.sleep(0.005)
            time.sleep(0.002)

    def start_monitor_on_recorded_io(venue, method, path):
        nonlocal worker
        result = original_record_request(venue, method, path)
        if not started.is_set():
            started.set()
            worker = threading.Thread(target=backup_until_campaign_finishes, daemon=True)
            worker.start()
        return result

    monkeypatch.setattr(RehearsalVenue, "record_request", start_monitor_on_recorded_io)
    try:
        report = run_recorded_campaign(monkeypatch, root)
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=3)
    assert report["status"]["state"] == "STOPPED"
    assert worker is not None and not worker.is_alive()
    assert not errors
    return database, results


def test_recorded_paper_and_testnet_backups_keep_cadence_during_campaign_writes(
    tmp_path, monkeypatch,
):
    paper_database, paper_backups = _paper_backups_while_campaign_runs(tmp_path, monkeypatch)
    testnet_database, testnet_backups = _testnet_backups_while_campaign_runs(tmp_path, monkeypatch)

    assert paper_backups
    assert testnet_backups
    assert len({str(path) for path, _, _ in paper_backups}) == len(paper_backups)
    assert len({identity for identity, _, _ in testnet_backups}) == len(testnet_backups)
    assert any(changed for _, changed, _ in paper_backups), "no concurrent Paper commit observed"
    assert any(changed for _, changed, _ in testnet_backups), "no concurrent Testnet commit observed"
    assert all(schema == _schema(paper_database) for _, _, schema in paper_backups)
    assert _has_table(testnet_database, "testnet_campaign_executions")
    assert all(schema == _schema(testnet_database) for _, _, schema in testnet_backups)
