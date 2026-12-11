"""Focused offline checks for the standalone Testnet monitor."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor
from gridlab.runtime.testnet_application import _ExtendedTestnetObservation


class FakeMonotonic:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class ActiveRunMonitorTests(unittest.TestCase):
    def test_active_observer_does_not_extend_evidence_while_computing_facts(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(path, 300, clock, resource_reader=lambda: {})
            session = SimpleNamespace(
                market_gap_open=False, private_gap_open=SimpleNamespace(is_set=lambda: False),
            )
            observer = _ExtendedTestnetObservation(session, monitor, clock=lambda: None)
            monitor.observe((), {}, valid_for_seconds=1.25)
            clock.value = 1.0
            facts = {
                "unknown_gates": [], "evidence_hold_seconds": 0.125,
                "source_evidence_hold_seconds": {"quote": 0.125},
            }

            def slow_facts():
                clock.advance(0.25)
                return (), facts

            with patch.object(observer, "_facts", side_effect=slow_facts):
                observer.capture()
            clock.value = 1.5
            monitor.observe((), {}, final=True)
            score = monitor.qualification_at(1)
            report = json.loads(path.read_text())
            self.assertEqual(score["ready_seconds"], 1.0)
            self.assertEqual(report["readiness"]["ready_seconds"], 1.25)
            self.assertEqual(report["readiness"]["unknown_seconds"], 298.75)
            gap = report["coverage_gap_diagnostics"]["recent"][-1]
            self.assertEqual(gap["elapsed_from_seconds"], 1.25)
            self.assertEqual(gap["elapsed_to_seconds"], 1.5)
            self.assertEqual(gap["previous_sample"]["fact_age_at_record_ms"], 250)
            self.assertEqual(gap["previous_sample"]["source_evidence_hold_seconds"], {"quote": 0.125})

    def test_six_hour_startup_writes_before_first_downsampled_numeric_value(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(path, 21_600, clock, resource_reader=lambda: {})
            monitor.observe((), {"quote_age_seconds": 0.125})
            startup = json.loads(path.with_name("run.startup.json").read_text())
            self.assertEqual(startup["samples"], 1)
            self.assertEqual(startup["numeric_samples"], {})
            self.assertEqual(startup["latest_redacted_details"]["quote_age_seconds"], 0.125)
            self.assertIsNone(startup["monitor_error"])
            for _ in range(5):
                clock.advance(1)
                monitor.observe((), {"quote_age_seconds": 0.250})
            clock.advance(1)
            monitor.observe((), {}, final=True)
            data = json.loads(path.read_text())
            self.assertEqual(data["numeric_samples"]["quote_age_seconds"]["count"], 1)
            self.assertEqual(data["numeric_samples"]["quote_age_seconds"]["p50"], 0.250)

    def test_exact_hour_union_unknown_and_threshold(self) -> None:
        scenarios = ((True, 0, 3559, 36, 5, None), (False, 0, 3564, 36, 0, True),
                     (False, 0.001, 3563.999, 36.001, 0, False))
        for missing_clock, extra, ready, unavailable, unknown, passed in scenarios:
            with self.subTest(missing_clock=missing_clock, extra=extra), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "run.json"
                clock = FakeMonotonic()
                monitor = TestnetActiveRunMonitor(path, 3600, clock, resource_reader=lambda: {})
                events = [
                    (0, (), ()), (100, ("quote",), ()), (108, ("quote", "account"), ()),
                    (112, ("account",), ()), (116, (), ()),
                    (200, (), ("clock",) if missing_clock else ()), (205, (), ()),
                    (500, ("transport",), ()), (520 + extra, (), ()),
                ]
                for at, failed, missing in events:
                    clock.value = at
                    monitor.observe(
                        failed, {}, unknown_reasons=missing, valid_for_seconds=3600, transition=True,
                    )
                clock.value = 3600
                monitor.observe((), {}, final=True)
                result = json.loads(path.read_text())["readiness"]
                self.assertEqual(result["ready_seconds"], ready)
                self.assertEqual(result["known_unavailable_seconds"], unavailable)
                self.assertEqual(result["unknown_seconds"], unknown)
                self.assertEqual(result["passes_99_percent"], passed)
                self.assertEqual(result["ready_percent"] is None, missing_clock)
                self.assertEqual(monitor.qualification_at(3600)["passes_99_percent"], passed)

    def test_quiet_recorded_observer_partitions_a_gap_across_a_summary_boundary(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(path, 600, clock, resource_reader=lambda: {})
            session = SimpleNamespace(
                market_gap_open=False, private_gap_open=SimpleNamespace(is_set=lambda: False),
            )
            observer = _ExtendedTestnetObservation(session, monitor, clock=lambda: None)
            facts = {"unknown_gates": [], "evidence_hold_seconds": 1.25}
            with patch.object(observer, "_facts", return_value=((), facts)) as supplied:
                # Quiet market fixture with independently renewed monitoring evidence.
                for second in range(299):
                    clock.value = float(second)
                    observer.capture()
                clock.value = 298.5
                observer.capture(force=True)
                clock.value = 301.25
                session.market_gap_open = True
                supplied.return_value = (
                    ("private_stream_gap", "public_market_gap"),
                    {**facts, "unknown_gates": ["account_evidence_missing"]},
                )
                observer.capture()
                clock.value = 302.25
                session.market_gap_open = False
                supplied.return_value = (), facts
                observer.capture()
                self.assertFalse(path.exists())
                missing_final = monitor.qualification_at(600)
                self.assertIsNone(missing_final["passes_99_percent"])
                self.assertEqual(missing_final["unknown_seconds"], 299.25)
                clock.value = 305.0
                observer.capture(final=True)
            at_300 = monitor.qualification_at(300)
            self.assertEqual(at_300["ready_seconds"], 299.75)
            self.assertEqual(at_300["unknown_seconds"], 0.25)
            saved = json.loads(path.with_name("run.interval-0001.json").read_text())
            self.assertEqual(saved["readiness_at_interval_boundary"], at_300)
            self.assertEqual(monitor.qualification_at(300), at_300)
            final = json.loads(path.read_text())
            readiness = final["readiness"]
            self.assertEqual(readiness["ready_seconds"], 301)
            self.assertEqual(readiness["known_unavailable_seconds"], 1.0)
            self.assertEqual(readiness["unknown_seconds"], 298)
            self.assertEqual(readiness["unobserved_after_cutoff_seconds"], 295.0)
            refused = next(item for item in readiness["intervals"] if item["failed"])
            self.assertEqual(refused["failed"], ["private_stream_gap", "public_market_gap"])
            self.assertEqual(refused["unknown"], ["account_evidence_missing"])

    def test_slow_snapshot_write_is_visible_without_backfilling_the_gap(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "slow.json"
            monitor = TestnetActiveRunMonitor(path, 300, clock, resource_reader=lambda: {})
            real_write = monitor._atomic_write

            def slow_write(destination, payload):
                real_write(destination, payload)
                if destination.name == "slow.startup.json":
                    clock.advance(1.5)

            monitor._atomic_write = slow_write
            monitor.observe((), {})
            monitor.observe((), {}, final=True)
            report = json.loads(path.read_text())
            self.assertEqual(report["readiness"]["ready_seconds"], 1.25)
            self.assertEqual(report["readiness"]["unobserved_after_cutoff_seconds"], 298.5)
            self.assertEqual(report["readiness"]["unknown_seconds"], 298.75)
            gap = report["coverage_gap_diagnostics"]["recent"][-1]
            self.assertEqual(gap["elapsed_from_seconds"], 1.25)
            self.assertEqual(gap["elapsed_to_seconds"], 1.5)
            self.assertEqual(gap["last_snapshot_write_ms"], 1500)
            self.assertEqual(gap["next_sample"]["callback_lateness_ms"], 500)

    def test_clock_coverage_expires_and_restart_preserves_original_window(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "restart.json"
            monitor = TestnetActiveRunMonitor(
                path, 3600, clock, resource_reader=lambda: {}, elapsed_before_monitor=100,
            )
            monitor.observe((), {}, valid_for_seconds=0.25)
            clock.advance(2)
            monitor.observe(("transport",), {}, unknown_reasons=("clock",), final=True)
            data = json.loads(path.read_text())["readiness"]
            self.assertEqual(data["ready_seconds"], 0.25)
            self.assertEqual(data["unknown_seconds"], 3599.75)
            self.assertEqual(data["unobserved_after_cutoff_seconds"], 3498)
            self.assertIsNone(data["passes_99_percent"])

    def test_snapshot_write_failure_retries_without_losing_interval_ledger(self) -> None:
        clock = FakeMonotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            monitor = TestnetActiveRunMonitor(path, 300, clock, resource_reader=lambda: {})
            write = monitor._atomic_write

            def unavailable(destination, payload):
                if ".interval-" in destination.name:
                    raise PermissionError("controlled snapshot failure")
                write(destination, payload)

            monitor._atomic_write = unavailable
            monitor.observe((), {}, valid_for_seconds=300)
            clock.advance(300)
            self.assertEqual(monitor.observe((), {}), ())
            self.assertEqual(monitor.monitor_error, "PermissionError")
            monitor._atomic_write = write
            paths = monitor.observe((), {}, final=True)
            self.assertEqual(len(paths), 2)
            interval, terminal = [json.loads(p.read_text()) for p in paths]
            self.assertEqual(interval["write_failures"], 1)
            self.assertEqual(terminal["readiness"]["ready_seconds"], 300)
            self.assertTrue(terminal["readiness"]["passes_99_percent"])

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
            self.assertEqual(monitor.observe((), {"strategy": "ACTIVE"}, valid_for_seconds=4), ())
            self.assertFalse(monitor.due)
            self.assertEqual(monitor.observe(("market_gap",), {"bbo_age_ms": 2}), ())
            clock.advance(4)
            self.assertTrue(monitor.due)
            monitor.observe(("market_gap",), {"bbo_age_ms": 6}, valid_for_seconds=5)
            clock.advance(5)
            monitor.observe((), {"bbo_age_ms": 3}, valid_for_seconds=2)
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
