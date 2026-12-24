"""Measure bounded synthetic recorder overlap against an installed Linux release.

This is an offline capacity rehearsal. It uses synthetic records and does not
qualify Paper or Testnet runtime behavior or authorize venue access.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time


def _tree_bytes(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


def _run_scenario(capture_type, *, root: Path, paper: int, testnet: int,
                  rows: int, burst: int, slow_ms: float) -> dict:
    participants = [("paper", i) for i in range(paper)] + [("testnet", i) for i in range(testnet)]
    if not participants:
        raise ValueError("scenario must include at least one recorder")
    barrier = threading.Barrier(len(participants) + 1)
    close_barrier = threading.Barrier(len(participants))
    failures: list[str] = []
    totals: dict[tuple[str, int], dict] = {}
    started = time.monotonic()
    try:
        import resource
        cpu_before = resource.getrusage(resource.RUSAGE_SELF)
    except ImportError:
        resource = None
        cpu_before = None
    utc_start = datetime.now(timezone.utc).replace(minute=59, second=50, microsecond=0)
    # This intentionally crosses a UTC-hour boundary and includes out-of-order
    # interleaving between independent recorder writers, never within one writer.

    def writer(mode: str, index: int) -> None:
        key = (mode, index)
        folder = root / mode / f"recorder-{index + 1}"
        folder.mkdir(parents=True)
        capture_dir = folder / "capture"
        db_path = folder / "events.sqlite3"
        inserted = 0
        max_lag_ms = 0.0
        max_trade_age_ms = 0.0
        max_wal_bytes = 0
        try:
            db = sqlite3.connect(db_path, timeout=30)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, created_ns INTEGER, payload BLOB)")
            db.commit()
            with capture_type(capture_dir) as capture:
                barrier.wait(timeout=30)
                for base in range(0, rows, burst):
                    batch = min(burst, rows - base)
                    values = []
                    for offset in range(batch):
                        seq = base + offset
                        created_ns = time.time_ns()
                        event_at = utc_start + timedelta(seconds=seq / 10)
                        payload = json.dumps({"mode": mode, "recorder": index,
                                              "sequence": seq, "kind": "trade",
                                              "price": "42000.12500000",
                                              "quantity": "0.00125000",
                                              "created_ns": created_ns}, separators=(",", ":")).encode() + b"\n"
                        capture.write(payload, at=event_at)
                        if slow_ms:
                            time.sleep(slow_ms / 1000)
                        values.append((seq, created_ns, payload))
                    before = time.monotonic_ns()
                    db.executemany("INSERT INTO events VALUES(?,?,?)", values)
                    db.commit()
                    max_lag_ms = max(max_lag_ms, (time.monotonic_ns() - before) / 1e6)
                    max_trade_age_ms = max(max_trade_age_ms,
                        max((time.time_ns() - created_ns) / 1e6 for _, created_ns, _ in values))
                    wal_path = db_path.with_name(db_path.name + "-wal")
                    max_wal_bytes = max(max_wal_bytes, wal_path.stat().st_size if wal_path.exists() else 0)
                    inserted += batch
                # All recorder close operations begin together to model coincident closes.
                close_barrier.wait(timeout=30)
            db.close()
            totals[key] = {"records": inserted, "max_commit_duration_ms": round(max_lag_ms, 3),
                           "max_trade_age_at_commit_ms": round(max_trade_age_ms, 3),
                           "peak_wal_bytes": max_wal_bytes}
        except BaseException as exc:
            failures.append(f"{mode}/{index}: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=writer, args=item, daemon=True) for item in participants]
    for thread in threads:
        thread.start()

    # Online backup while recorders are active, using SQLite's supported API.
    barrier.wait(timeout=30)
    backup_start = time.monotonic()
    while time.monotonic() - backup_start < 0.1:
        for mode, index in participants:
            source = root / mode / f"recorder-{index + 1}" / "events.sqlite3"
            if source.exists():
                dest_path = root / mode / f"recorder-{index + 1}" / "online-backup.sqlite3"
                try:
                    with sqlite3.connect(source, timeout=30) as src, sqlite3.connect(dest_path) as dst:
                        src.backup(dst, pages=32, sleep=0.001)
                except sqlite3.Error as exc:
                    failures.append(f"backup {mode}/{index}: {exc}")
        time.sleep(0.005)
    for thread in threads:
        thread.join(timeout=60)
    if any(thread.is_alive() for thread in threads):
        failures.append("recorder thread did not finish")
    if failures:
        raise RuntimeError("; ".join(failures))

    from gridlab.runtime.hourly_capture import verified_lines
    recovery_start = time.monotonic()
    verified = 0
    database_rows = 0
    backup_rows = 0
    for mode, index in participants:
        folder = root / mode / f"recorder-{index + 1}"
        verified += sum(1 for _ in verified_lines(folder / "capture"))
        with sqlite3.connect(folder / "events.sqlite3") as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError(f"SQLite integrity check failed for {mode}/{index}")
            database_rows += db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        with sqlite3.connect(folder / "online-backup.sqlite3") as backup:
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError(f"online backup integrity check failed for {mode}/{index}")
            backup_rows += backup.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    recovery_seconds = time.monotonic() - recovery_start
    elapsed = time.monotonic() - started
    try:
        if resource is None:
            raise ImportError
        usage = resource.getrusage(resource.RUSAGE_SELF)
        cpu_seconds = ((usage.ru_utime + usage.ru_stime)
                       - (cpu_before.ru_utime + cpu_before.ru_stime))
        peak_rss_kib = usage.ru_maxrss
    except ImportError:  # Allows the offline logic to be unit-tested on Windows.
        cpu_seconds, peak_rss_kib = None, None
    return {"paper_recorders": paper, "testnet_recorders": testnet,
            "recorders": len(participants), "synthetic_records": verified,
            "sqlite_rows": database_rows, "elapsed_seconds": round(elapsed, 6),
            "online_backup_rows": backup_rows,
            "records_per_second": round(verified / elapsed, 3),
            "process_cpu_seconds": round(cpu_seconds, 6) if cpu_seconds is not None else None,
            "process_peak_rss_kib_so_far": peak_rss_kib,
            "recovery_seconds": round(recovery_seconds, 6),
            "online_backup_attempted": True, "recorder_metrics": [totals[key] for key in participants]}


def run(release: Path, *, rows: int = 1000, burst: int = 25,
        slow_ms: float = 0.0, scenarios: tuple[int, ...] = (1, 2, 5)) -> dict:
    if sys.platform != "linux" or not sys.flags.isolated or os.getuid() == 0:
        raise RuntimeError("use the installed isolated Linux release interpreter as a non-root service user")
    if rows < 1 or rows > 100_000 or burst < 1 or burst > rows or slow_ms < 0 or slow_ms > 1000:
        raise ValueError("workload outside bounded limits")
    release = release.resolve(strict=True)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(release))
    from gridlab.runtime.hourly_capture import HourlyCapture

    results = []
    with tempfile.TemporaryDirectory(prefix="gridlab-recorded-matrix-") as temporary:
        root = Path(temporary)
        for count in scenarios:
            if count not in (1, 2, 5):
                raise ValueError("scenario counts must be selected from 1, 2, 5")
            # Each scenario is measured in each isolated mode and under overlap.
            for paper, testnet in ((count, 0), (0, count), (count, count)):
                scenario_root = root / f"p{paper}-t{testnet}"
                scenario_root.mkdir()
                before = _tree_bytes(scenario_root)
                result = _run_scenario(HourlyCapture, root=scenario_root, paper=paper,
                                       testnet=testnet, rows=rows, burst=burst, slow_ms=slow_ms)
                result["disk_growth_bytes"] = _tree_bytes(scenario_root) - before
                results.append(result)
    return {"kind": "offline-synthetic-recorder-measurement", "evidence_class": "injected-local",
            "release": str(release), "rows_per_recorder": rows, "burst_records": burst,
            "injected_slow_disk_ms_per_capture_write": slow_ms, "results": results,
            "qualification": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path, help="absolute staged release root containing gridlab/runtime/hourly_capture.py")
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--burst", type=int, default=25)
    parser.add_argument("--slow-ms", type=float, default=0.0, help="injected delay after each gzip record write")
    args = parser.parse_args()
    if not args.release.is_absolute():
        parser.error("release must be an absolute path")
    print(json.dumps(run(args.release, rows=args.rows, burst=args.burst, slow_ms=args.slow_ms),
                     sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
