"""Run a bounded synthetic recorder and recovery workload for GridLab183."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamps must be UTC")
    return parsed.astimezone(timezone.utc)


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tree_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def _open_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, created_ns INTEGER NOT NULL, payload BLOB NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS exports(seq INTEGER PRIMARY KEY, exported_ns INTEGER NOT NULL)")
    db.commit()
    return db


def _compare(db, lines):
    rows = db.execute("SELECT payload FROM events ORDER BY seq")
    for (payload,), line in zip(rows, lines, strict=True):
        if payload != line:
            raise ValueError("capture payload differs from journal")


def _crash_child(root: str, ready) -> None:
    """Leave one sealed capture prefix and live WAL for the parent to recover."""
    from gridlab.runtime.hourly_capture import HourlyCapture

    folder = Path(root)
    folder.mkdir(parents=True, exist_ok=True)
    db = _open_db(folder / "events.sqlite3")
    start = datetime.now(timezone.utc).replace(minute=59, second=59, microsecond=0)
    with HourlyCapture(folder / "capture") as capture:
        for seq, at in ((0, start), (1, start + timedelta(seconds=2))):
            payload = json.dumps({"sequence": seq, "kind": "fill", "synthetic": True}).encode() + b"\n"
            capture.write(payload, at=at)
            db.execute("INSERT INTO events VALUES(?,?,?)", (seq, time.time_ns(), payload))
            db.commit()
        ready.set()
        while True:
            time.sleep(1)


def _kill_recovery(root: Path) -> dict:
    folder = root / "kill-recovery"
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    process = ctx.Process(target=_crash_child, args=(str(folder), ready), daemon=True)
    process.start()
    if not ready.wait(15):
        process.kill()
        process.join(5)
        raise RuntimeError("crash-recovery fixture did not reach its sealed-prefix checkpoint")
    killed_at = _iso()
    process.kill()
    process.join(15)
    if process.is_alive():
        raise RuntimeError("crash-recovery fixture did not stop after kill")
    from gridlab.runtime.hourly_capture import verified_lines

    recovery_started = time.monotonic()
    lines = list(verified_lines(folder / "capture", require_complete=False))
    with sqlite3.connect(folder / "events.sqlite3", timeout=30) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        rows = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    manifest = json.loads((folder / "capture" / "segments.json").read_bytes())
    return {"kill_time_utc": killed_at, "exit_code": process.exitcode,
            "sqlite_integrity": integrity, "sqlite_rows_recovered": rows,
            "sealed_capture_prefix_rows": len(lines), "capture_complete": manifest["complete"],
            "recovery_seconds": round(time.monotonic() - recovery_started, 6),
            "recovery_evidence_verified": (process.exitcode == -9 and integrity == "ok"
                                           and rows == 2 and len(lines) == 1
                                           and manifest["complete"] is False),
            "resume_authorized": False}


def run(mode: str, workdir: Path, recorders: int, start_utc: datetime,
        close_utc: datetime, *, records_per_recorder: int = 1000, burst: int = 25,
        export_outage_ms: int = 3000, backup_interval_ms: int = 250) -> dict:
    if mode not in ("paper", "testnet") or recorders not in (1, 2, 5):
        raise ValueError("mode must be paper or testnet; recorders must be 1, 2 or 5")
    if sys.platform != "linux" or not sys.flags.isolated or os.getuid() == 0:
        raise RuntimeError("use the staged isolated Linux interpreter as a non-root service user")
    if records_per_recorder < 2 or records_per_recorder > 100_000:
        raise ValueError("records per recorder must be in [2, 100000]")
    if burst < 1 or burst > records_per_recorder:
        raise ValueError("burst must be in [1, records_per_recorder]")
    if export_outage_ms < 0 or export_outage_ms > 300_000 or backup_interval_ms < 25 or backup_interval_ms > 60_000:
        raise ValueError("outage or backup interval outside bounded limits")
    now = datetime.now(timezone.utc)
    if start_utc <= now or close_utc <= start_utc or close_utc - start_utc > timedelta(hours=24):
        raise ValueError("start must be future UTC; close must be later and within 24 hours")
    if not workdir.is_absolute():
        raise ValueError("workdir must be absolute")
    workdir.mkdir(parents=True, exist_ok=False)
    release = Path(__file__).resolve().parents[2]
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(release))
    from gridlab.runtime.hourly_capture import HourlyCapture, verified_lines

    total_target = recorders * records_per_recorder
    folders = [workdir / f"recorder-{number:02d}" for number in range(1, recorders + 1)]
    db_paths = [folder / "events.sqlite3" for folder in folders]
    for folder, db_path in zip(folders, db_paths, strict=True):
        folder.mkdir()
        db = _open_db(db_path)
        db.close()

    ready = threading.Barrier(recorders + 1)
    close_ready = threading.Barrier(recorders)
    start_gate = threading.Event()
    errors: list[str] = []
    recorder_results: list[dict] = [{} for _ in range(recorders)]
    export_stats: dict = {"paused": False, "outage_start_utc": None, "outage_end_utc": None,
                          "resumed": False, "max_export_lag_ms": 0.0, "exported_rows": 0}
    backup_stats: list[dict] = []
    backup_stop = threading.Event()
    disk_before = _tree_bytes(workdir)
    try:
        import resource
        cpu_before = resource.getrusage(resource.RUSAGE_SELF)
    except ImportError:
        resource, cpu_before = None, None

    def recorder(number: int) -> None:
        db_path = db_paths[number]
        try:
            with closing(_open_db(db_path)) as db, HourlyCapture(folders[number] / "capture") as capture:
                ready.wait(timeout=30)
                if not start_gate.wait(timeout=30):
                    raise RuntimeError("start gate timed out")
                for base in range(0, records_per_recorder, burst):
                    batch = min(burst, records_per_recorder - base)
                    values = []
                    for offset in range(batch):
                        seq = base + offset
                        created_ns = time.time_ns()
                        event_at = start_utc + (close_utc - start_utc) * seq / records_per_recorder
                        payload = json.dumps({"mode": mode, "recorder": number,
                                              "sequence": seq, "kind": "fill",
                                              "burst": base // burst, "synthetic": True,
                                              "price": "42000.12500000", "quantity": "0.00125000",
                                              "created_ns": created_ns}, separators=(",", ":")).encode() + b"\n"
                        capture.write(payload, at=event_at)
                        values.append((seq, created_ns, payload))
                    capture.flush()
                    commit_started = time.monotonic_ns()
                    db.executemany("INSERT INTO events VALUES(?,?,?)", values)
                    time.sleep(0.002)  # Inject storage delay while holding the writer.
                    db.commit()
                    recorder_results[number]["max_commit_ms"] = max(
                        recorder_results[number].get("max_commit_ms", 0),
                        (time.monotonic_ns() - commit_started) / 1e6)
                    recorder_results[number]["max_record_age_at_commit_ms"] = max(
                        recorder_results[number].get("max_record_age_at_commit_ms", 0),
                        max((time.time_ns() - created) / 1e6 for _, created, _ in values))
                    wal_path = db_path.with_name(db_path.name + "-wal")
                    recorder_results[number]["peak_wal_bytes"] = max(
                        recorder_results[number].get("peak_wal_bytes", 0),
                        wal_path.stat().st_size if wal_path.exists() else 0)
                    recorder_results[number]["committed_rows"] = base + batch
                close_ready.wait(timeout=30)
                deadline = close_utc.timestamp()
                if time.time() > deadline:
                    raise RuntimeError("workload missed common close deadline")
                time.sleep(max(0, deadline - time.time()))
            recorder_results[number]["close_utc"] = _iso()
        except BaseException as exc:
            errors.append(f"recorder-{number + 1}: {type(exc).__name__}: {exc}")

    def export_worker() -> None:
        try:
            # Wait for the synchronized start, then inject one bounded outage once
            # the fixture has generated the first half of the declared workload.
            start_gate.wait()
            paused = False
            while export_stats["exported_rows"] < total_target:
                total_events = 0
                for db_path in db_paths:
                    with closing(sqlite3.connect(db_path, timeout=30)) as db:
                        total_events += db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                if (not paused and export_outage_ms and total_events >= max(1, total_target // 2)):
                    paused = True
                    export_stats["paused"] = True
                    export_stats["outage_start_utc"] = _iso()
                    time.sleep(export_outage_ms / 1000)
                    export_stats["outage_end_utc"] = _iso()
                    export_stats["paused"] = False
                for db_path in db_paths:
                    with closing(sqlite3.connect(db_path, timeout=30)) as db:
                        rows = db.execute("SELECT seq, created_ns FROM events WHERE seq NOT IN (SELECT seq FROM exports) LIMIT 500").fetchall()
                        if rows:
                            now_ns = time.time_ns()
                            db.executemany("INSERT OR IGNORE INTO exports VALUES(?,?)",
                                           [(seq, now_ns) for seq, _ in rows])
                            db.commit()
                            export_stats["max_export_lag_ms"] = max(
                                export_stats["max_export_lag_ms"],
                                max((now_ns - created) / 1e6 for _, created in rows))
                exported = 0
                for path in db_paths:
                    with closing(sqlite3.connect(path, timeout=30)) as db:
                        exported += db.execute("SELECT COUNT(*) FROM exports").fetchone()[0]
                export_stats["exported_rows"] = exported
                if export_stats["exported_rows"] < total_target:
                    time.sleep(0.01)
            export_stats["resumed"] = True
        except BaseException as exc:
            errors.append(f"exporter: {type(exc).__name__}: {exc}")

    def backup_worker() -> None:
        start_gate.wait()
        while not backup_stop.is_set():
            for index, source_path in enumerate(db_paths):
                dest_path = folders[index] / "backup.sqlite3"
                began = _iso()
                source_rows = 0
                try:
                    with closing(sqlite3.connect(source_path, timeout=30)) as src:
                        source_rows = src.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                        with closing(sqlite3.connect(dest_path, timeout=30)) as dst:
                            src.backup(dst, pages=64, sleep=0.001)
                            backup_rows = dst.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                        source_rows_at_end = src.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                    backup_stats.append({"recorder": index + 1, "start_utc": began, "end_utc": _iso(),
                                         "source_rows_at_start": source_rows,
                                         "snapshot_rows": backup_rows,
                                         "source_rows_at_end": source_rows_at_end,
                                         "observed_row_lag": max(0, source_rows_at_end - backup_rows)})
                except sqlite3.Error as exc:
                    errors.append(f"backup-{index + 1}: {exc}")
            backup_stop.wait(backup_interval_ms / 1000)

    recorders_threads = [threading.Thread(target=recorder, args=(number,), daemon=True)
                         for number in range(recorders)]
    exporter = threading.Thread(target=export_worker, daemon=True)
    backuper = threading.Thread(target=backup_worker, daemon=True)
    for thread in recorders_threads:
        thread.start()
    ready.wait(timeout=30)
    start_delay = (start_utc - datetime.now(timezone.utc)).total_seconds()
    if not 0 < start_delay < 29:
        raise RuntimeError("common start missed or outside synchronization window")
    exporter.start()
    backuper.start()
    time.sleep(max(0, start_utc.timestamp() - time.time()))
    monotonic_start = time.monotonic()
    actual_start = _iso()
    start_gate.set()
    for thread in recorders_threads:
        thread.join(timeout=max(30, (close_utc - datetime.now(timezone.utc)).total_seconds() + 30))
    if any(thread.is_alive() for thread in recorders_threads):
        errors.append("recorder thread did not reach common close")
    exporter.join(timeout=export_outage_ms / 1000 + 60)
    if exporter.is_alive():
        errors.append("exporter did not drain after outage")
    backup_stop.set()
    backuper.join(timeout=30)
    if errors:
        raise RuntimeError("; ".join(errors))

    capture_rows = 0
    sqlite_rows = 0
    integrity = []
    compact_start = time.monotonic()
    for folder, db_path in zip(folders, db_paths, strict=True):
        capture_rows += sum(1 for _ in verified_lines(folder / "capture"))
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            _compare(db, verified_lines(folder / "capture"))
            db.execute("VACUUM")
            _compare(db, verified_lines(folder / "capture"))
            integrity.append(db.execute("PRAGMA integrity_check").fetchone()[0])
            sqlite_rows += db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        with closing(sqlite3.connect(folder / "backup.sqlite3")) as backup:
            _compare(backup, verified_lines(folder / "capture"))
            if backup.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("backup integrity failure")
    compact_time = time.monotonic() - compact_start
    recovery = _kill_recovery(workdir)
    elapsed = time.monotonic() - monotonic_start
    try:
        cpu = resource.getrusage(resource.RUSAGE_SELF)
        cpu_seconds = cpu.ru_utime + cpu.ru_stime - cpu_before.ru_utime - cpu_before.ru_stime
        peak_rss_kib = cpu.ru_maxrss
    except AttributeError:
        cpu_seconds = peak_rss_kib = None
    if (capture_rows != total_target or sqlite_rows != total_target
            or integrity != ["ok"] * recorders or export_stats["exported_rows"] != total_target
            or (export_outage_ms and not export_stats["outage_end_utc"])
            or not recovery["recovery_evidence_verified"] or backuper.is_alive()):
        raise RuntimeError("incomplete or inconsistent workload evidence")
    return {"kind": "gridlab183-offline-fixture-workload", "evidence_class": "injected-local",
            "actual_start_utc": actual_start,
            "injected_writer_delay_ms": 2, "compaction_and_verification_seconds": compact_time,
            "qualification": False, "mode": mode, "workdir": str(workdir),
            "recorders": recorders, "records_per_recorder": records_per_recorder,
            "start_utc": start_utc.isoformat(), "close_utc": close_utc.isoformat(),
            "recorder_close_times_utc": [item.get("close_utc") for item in recorder_results],
            "synthetic_fill_rows": capture_rows, "sqlite_rows": sqlite_rows,
            "export": export_stats, "backup_snapshots": backup_stats,
            "sqlite_integrity": integrity, "kill_recovery": recovery,
            "elapsed_seconds": round(elapsed, 6),
            "throughput_records_per_second": round(capture_rows / elapsed, 3),
            "process_cpu_seconds": round(cpu_seconds, 6) if cpu_seconds is not None else None,
            "process_peak_rss_kib": peak_rss_kib,
            "disk_growth_bytes": _tree_bytes(workdir) - disk_before,
            "recorder_metrics": recorder_results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("paper", "testnet"))
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--recorders", required=True, type=int, choices=(1, 2, 5))
    parser.add_argument("--start-utc", required=True)
    parser.add_argument("--close-utc", required=True)
    parser.add_argument("--records-per-recorder", type=int, default=1000)
    parser.add_argument("--burst", type=int, default=25)
    parser.add_argument("--export-outage-ms", type=int, default=3000)
    parser.add_argument("--backup-interval-ms", type=int, default=250)
    args = parser.parse_args()
    if not args.workdir.is_absolute():
        parser.error("workdir must be absolute")
    try:
        result = run(args.mode, args.workdir, args.recorders,
                     _utc(args.start_utc), _utc(args.close_utc),
                     records_per_recorder=args.records_per_recorder,
                     burst=args.burst, export_outage_ms=args.export_outage_ms,
                     backup_interval_ms=args.backup_interval_ms)
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
