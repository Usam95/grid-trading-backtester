"""Focused offline checks for the standalone Testnet monitor."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor


class FakeMonotonic:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class ActiveRunMonitorTests(unittest.TestCase):
    def test_due_sampling_and_readiness_accounting(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(
                path, 300, monotonic=clock,
                wall_clock=lambda: datetime(2026, 12, 10, tzinfo=timezone.utc),
                resource_reader=lambda: {"cpu_seconds": clock.value / 10, "rss_bytes": 100, "thread_count": 2},
            )
            self.assertTrue(monitor.due)
            self.assertEqual(monitor.observe((), {"strategy": "ACTIVE"}), ())
            self.assertFalse(monitor.due)
            self.assertEqual(monitor.observe(("market_gap",), {"bbo_age_ms": 2}), ())
            clock.advance(4)
            self.assertTrue(monitor.due)
            monitor.observe(("market_gap",), {"bbo_age_ms": 6})
            clock.advance(5)
            monitor.observe((), {"bbo_age_ms": 3})
            clock.advance(2)
            emitted = monitor.observe((), {"bbo_age_ms": 4}, final=True)
            self.assertEqual(emitted, (path,))
            report = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(report["state"], "terminal")
            self.assertEqual(report["samples"], 4)
            self.assertEqual(report["readiness"]["ready_seconds"], 6.0)
            self.assertEqual(report["readiness"]["unready_seconds_by_cause"]["market_gap"], 5.0)
            self.assertEqual(report["numeric_samples"]["bbo_age_ms"]["max"], 6.0)
            self.assertEqual(report["resources"]["peak_rss_bytes"], 100)
            self.assertEqual(monitor.observe((), {}, final=True), ())

    def test_writes_periodic_and_terminal_files_atomically(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(
                path, 600, monotonic=clock,
                wall_clock=lambda: datetime(2026, 12, 10, tzinfo=timezone.utc),
                resource_reader=lambda: {},
            )
            monitor.observe((), {"connectivity": "ok"})
            clock.advance(300)
            interval = monitor.observe((), {"connectivity": "ok"})
            self.assertEqual(interval, (Path(directory) / "run.interval-0001.json",))
            self.assertEqual(json.loads(interval[0].read_text())["state"], "active")
            clock.advance(300)
            terminal = monitor.observe((), {"connectivity": "ok"}, final=True)
            self.assertEqual(
                terminal,
                (Path(directory) / "run.interval-0002.json", path),
            )
            self.assertEqual(json.loads(path.read_text())["elapsed_seconds"], 600.0)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_bad_optional_details_do_not_escape_monitor(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            monitor = TestnetActiveRunMonitor(
                Path(directory) / "run.json", 5, monotonic=clock,
                resource_reader=lambda: {},
            )
            self.assertEqual(monitor.observe((), {"not_json": object()}), ())
            self.assertEqual(monitor.monitor_error, "TypeError")

    def test_sqlite_main_and_wal_sizes_are_reported(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "runtime.sqlite3"
            wal = root / "runtime.sqlite3-wal"
            database.write_bytes(b"database")
            wal.write_bytes(b"wal-bytes")
            output = root / "monitor.json"
            monitor = TestnetActiveRunMonitor(
                output, 5, monotonic=clock,
                wall_clock=lambda: datetime(2026, 12, 10, tzinfo=timezone.utc),
                resource_reader=lambda: {},
            )
            monitor.observe((), {"sqlite_path": str(database)}, final=True)
            sqlite = json.loads(output.read_text(encoding="utf-8"))["sqlite"]
            self.assertEqual(sqlite, {"database_bytes": 8, "wal_bytes": 9})


if __name__ == "__main__":
    unittest.main()
