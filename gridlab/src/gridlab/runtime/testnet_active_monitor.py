"""Bounded snapshots for an active Testnet strategy run.

This monitor is deliberately observational. Callers provide already-redacted
readiness, strategy, and connectivity facts; this module never talks to a
venue, reads credentials, or participates in trading decisions.
"""

from __future__ import annotations

from collections import Counter, deque
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable


_SAMPLE_SECONDS = 1.0
_SNAPSHOT_SECONDS = 300.0
_MAX_DETAIL_BYTES = 32_768
_MICROSECONDS = 1_000_000
_MAX_INTERVALS = 8192
_MAX_RECENT_COVERAGE_GAPS = 320
_HEARTBEAT_SECONDS = 10.0


def _process_resources() -> dict[str, int | float | None]:
    """Best-effort current-process measurements, with a Windows API fallback."""
    result: dict[str, int | float | None] = {
        "cpu_seconds": None,
        "rss_bytes": None,
        "thread_count": threading.active_count(),
    }
    try:
        result["cpu_seconds"] = time.process_time()
    except (OSError, RuntimeError):
        pass

    try:
        import psutil  # type: ignore[import-not-found]

        process = psutil.Process()
        result["rss_bytes"] = int(process.memory_info().rss)
        result["thread_count"] = int(process.num_threads())
        cpu = process.cpu_times()
        result["cpu_seconds"] = float(cpu.user + cpu.system)
        return result
    except (ImportError, OSError, RuntimeError):
        pass

    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class MemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(MemoryCounters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            if psapi.GetProcessMemoryInfo(
                kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
            ):
                result["rss_bytes"] = int(counters.WorkingSetSize)
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    return result


def _sqlite_sizes(database: Path | None) -> dict[str, int | None]:
    if database is None:
        return {"database_bytes": None, "wal_bytes": None}
    try:
        db_size = database.stat().st_size
    except OSError:
        db_size = None
    try:
        wal_size = database.with_name(database.name + "-wal").stat().st_size
    except OSError:
        wal_size = None
    return {"database_bytes": db_size, "wal_bytes": wal_size}


class TestnetActiveRunMonitor:
    """Collect one-second summaries and atomic 300-second/terminal snapshots.

    ``observe`` accepts caller-prepared, redacted state. At most one sample is
    retained per due tick, and only bounded counters, transition durations,
    numeric distributions, and the most recent details enter each snapshot.
    Monitoring errors are swallowed and exposed as ``monitor_error`` so they
    cannot interrupt the active run or its STOP/reconciliation path.
    """

    __test__ = False

    def __init__(
        self,
        path: Path,
        active_seconds: int,
        monotonic: Callable[[], float] = time.monotonic,
        *,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        resource_reader: Callable[[], dict[str, int | float | None]] = _process_resources,
        elapsed_before_monitor: float = 0.0,
        provenance: dict[str, Any] | None = None,
        initial_failed_reasons: tuple[str, ...] = (),
        hourly_summaries: bool = False,
        start_on_first_sample: bool = False,
    ) -> None:
        if active_seconds <= 0:
            raise ValueError("active_seconds must be positive")
        self.path = Path(path)
        self.active_seconds = int(active_seconds)
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._resource_reader = resource_reader
        now = monotonic()
        offset = max(0.0, min(elapsed_before_monitor, active_seconds))
        self._started = now - offset
        self._next_due = now
        self._next_heartbeat = now
        self._provenance = self._redacted_json(provenance or {})
        self._start_on_first_sample = start_on_first_sample
        self._valid_until: int = 0
        self._coverage_gap_count = 0
        self._coverage_gaps: deque[dict[str, Any]] = deque(maxlen=_MAX_RECENT_COVERAGE_GAPS)
        self._last_sample_diagnostics: dict[str, Any] = {}
        self._last_write_ms: float | None = None
        self._accounted_until: int = 0
        self._initial_failed_reasons = initial_failed_reasons
        self._last_reasons: tuple[str, ...] = ()
        self._last_unknown: tuple[str, ...] = ("before_first_monitor_sample",)
        self._intervals: deque[tuple[int, int, tuple[str, ...], tuple[str, ...]]] = deque(
            maxlen=_MAX_INTERVALS
        )
        self._discarded = 0
        self._durations: Counter[str] = Counter()
        self._cause_counts: Counter[str] = Counter()
        self._current_ready = 0
        self._longest_ready = 0
        self._marked_high: float | None = None
        self._maximum_drawdown = 0.0
        self._terminal_elapsed: float | None = None
        self._transition_counts: Counter[str] = Counter()
        self._numeric: dict[str, list[float]] = {}
        self._samples = 0
        self._last_details: dict[str, Any] = {}
        self._database_path: Path | None = None
        self._last_cpu: float | None = None
        self._cpu_seconds_delta = 0.0
        self._peak_rss: int | None = None
        self._thread_min: int | None = None
        self._thread_max: int | None = None
        self._last_resource_sample: dict[str, int | float | None] = {}
        self._interval_written = int(offset // _SNAPSHOT_SECONDS)
        self._hourly_summaries = hourly_summaries
        self._hour_written = int(offset // 3600)
        self._terminal_written = False
        self.monitor_error: str | None = None
        self._write_failures = 0
        self._lock = threading.Lock()

    @property
    def due(self) -> bool:
        """Whether one sparse sample is due; safe to poll on every event."""
        return self._monotonic() >= self._next_due

    @property
    def elapsed_seconds(self) -> float:
        if self._start_on_first_sample:
            return 0.0
        if self._terminal_elapsed is not None:
            return self._terminal_elapsed
        return min(self.active_seconds, max(0.0, self._monotonic() - self._started))

    def evidence_observation_time(self) -> float:
        """Return the monotonic time at which the caller starts reading its facts."""
        return self._monotonic()

    def observe(
        self,
        reasons: tuple[str, ...],
        details: dict[str, Any],
        *,
        final: bool = False,
        unknown_reasons: tuple[str, ...] = (),
        valid_for_seconds: float = 1.25,
        evidence_observed_monotonic: float | None = None,
        transition: bool = False,
    ) -> tuple[Path, ...]:
        """Record if due and atomically write interval and/or terminal reports."""
        with self._lock:
            if self._terminal_written:
                return ()
            now = self._monotonic()
            if not (final or transition or now >= self._next_due):
                return ()
            if self._start_on_first_sample:
                # The exploratory window starts at its first sample. Setup time
                # is outside that window and receives no readiness credit.
                self._started = self._next_due = now
                self._start_on_first_sample = False
                self._provenance["active_since_utc"] = (
                    self._wall_clock().astimezone(timezone.utc).isoformat()
                )
            elapsed = min(self.active_seconds, max(0.0, now - self._started))
            observed = now if evidence_observed_monotonic is None else evidence_observed_monotonic
            try:
                safe_details = self._redacted_json(details)
                if not math.isfinite(valid_for_seconds) or valid_for_seconds < 0:
                    raise ValueError("invalid monitor evidence lifetime")
                if not math.isfinite(observed) or observed > now:
                    raise ValueError("invalid monitor evidence observation time")
            except (TypeError, ValueError, OverflowError) as error:
                self.monitor_error = type(error).__name__
                safe_details, unknown_reasons, valid_for_seconds = {}, ("monitor_sample_failed",), 0
                observed = now
            facts_age_at_record = now - observed
            candidate_database = safe_details.get("sqlite_path")
            if isinstance(candidate_database, str):
                self._database_path = Path(candidate_database)
            self._record_sample(
                round(elapsed * _MICROSECONDS),
                tuple(sorted(set(reasons))),
                tuple(sorted(set(unknown_reasons))),
                safe_details,
                round(max(0.0, valid_for_seconds - facts_age_at_record) * _MICROSECONDS),
                sample_diagnostics={
                    "sample_count": self._samples + 1,
                    "recorded_elapsed_seconds": elapsed,
                    "callback_lateness_ms": round(max(0.0, observed - self._next_due) * 1000, 3),
                    "fact_age_at_record_ms": round(facts_age_at_record * 1000, 3),
                    **{
                        key: safe_details[key]
                        for key in (
                            "decision_at_utc",
                            "quote_identity",
                            "quote_source",
                            "quote_received_at_utc",
                            "closed_kline_identity",
                            "closed_kline_received_at_utc",
                            "account_evidence_identity",
                            "account_received_at_utc",
                            "clock_evidence_ids",
                            "allocation_processing_position",
                            "source_evidence_hold_seconds",
                            "runtime_processing_ms",
                            "clock_refresh_ms",
                            "account_and_kline_refresh_ms",
                            "clock_worker_pending",
                            "clock_worker_last_ms",
                            "previous_dispatch_ms",
                            "previous_monitor_capture_ms",
                            "public_transport_gap",
                            "private_transport_gap",
                        )
                        if key in safe_details
                    },
                },
            )
            self._sample_resources()
            if now >= self._next_due:
                missed_ticks = math.floor((now - self._next_due) / _SAMPLE_SECONDS)
                self._next_due += (missed_ticks + 1) * _SAMPLE_SECONDS
            self._last_write_ms = 0.0
            written: list[Path] = []
            due_interval = int(elapsed // _SNAPSHOT_SECONDS)
            while self._interval_written < due_interval:
                index = self._interval_written + 1
                destination = self._interval_path(index)
                snapshot = self._snapshot("active", elapsed)
                snapshot["readiness_at_interval_boundary"] = self.qualification_at(
                    int(index * _SNAPSHOT_SECONDS)
                )
                if not self._write(destination, snapshot):
                    break
                self._interval_written = index
                written.append(destination)
            due_hour = int(elapsed // 3600)
            while self._hourly_summaries and self._hour_written < due_hour:
                hour = self._hour_written + 1
                path = self.path.with_name(f"{self.path.stem}.hour-{hour:04d}.json")
                if not self._write(
                    path,
                    {
                        "schema_version": "testnet-exploratory-hour/v1",
                        "hour": hour,
                        "observed_at_utc": self._wall_clock().astimezone(timezone.utc).isoformat(),
                        "readiness_at_hour_boundary": self.qualification_at(hour * 3600),
                        "samples": self._samples,
                        "latest_redacted_details": self._last_details,
                        "resources": dict(self._last_resource_sample),
                        "sqlite": _sqlite_sizes(self._database_path),
                        "provenance": self._provenance,
                    },
                ):
                    break
                self._hour_written = hour
                written.append(path)
            if self._samples == 1:
                startup = self.path.with_name(f"{self.path.stem}.startup.json")
                self._write(startup, self._snapshot("startup", elapsed))
            if now >= self._next_heartbeat or transition:
                heartbeat = self.path.with_name(f"{self.path.stem}.heartbeat.json")
                if self._write(heartbeat, self._snapshot("heartbeat", elapsed)):
                    self._next_heartbeat = now + _HEARTBEAT_SECONDS
                else:
                    self._next_heartbeat = now + _SAMPLE_SECONDS
            if final and self._write(self.path, self._snapshot("terminal", elapsed)):
                self._terminal_written = True
                self._terminal_elapsed = elapsed
                written.append(self.path)
            return tuple(written)

    def qualification_at(self, seconds: int) -> dict[str, Any]:
        """Score the original prefix, retaining any time without defensible evidence."""
        cutoff = seconds * _MICROSECONDS
        if not 0 < seconds <= self.active_seconds:
            raise ValueError("qualification cutoff is outside the active window")
        ready = 0
        unavailable = 0
        for start, end, failed, missing in self._intervals:
            duration = max(0, min(cutoff, end) - start)
            if failed:
                unavailable += duration
            elif not missing:
                ready += duration
        unknown = cutoff - ready - unavailable
        return {
            "cutoff_seconds": seconds,
            "ready_seconds": ready / _MICROSECONDS,
            "known_unavailable_seconds": unavailable / _MICROSECONDS,
            "unknown_seconds": unknown / _MICROSECONDS,
            "ready_percent": (100 * ready / cutoff) if unknown == 0 else None,
            "passes_99_percent": ready * 100 >= cutoff * 99 if unknown == 0 else None,
        }

    def write_first_hour_checkpoint(self, report: dict[str, Any]) -> bool:
        destination = self.path.with_name(f"{self.path.stem}.first-hour.json")
        return self._write(
            destination,
            {
                "schema_version": "testnet-first-hour-checkpoint/v1",
                "observed_at_utc": self._wall_clock().astimezone(timezone.utc).isoformat(),
                "provenance": self._provenance,
                **report,
            },
        )

    def write_kline_conflict(self, index: int, details: dict[str, Any]) -> bool:
        destination = self.path.with_name(f"{self.path.stem}.kline-conflict-{index:04d}.json")
        return self._write(
            destination,
            {
                "schema_version": "testnet-kline-overlap-conflict/v1",
                "observed_at_utc": self._wall_clock().astimezone(timezone.utc).isoformat(),
                "provenance": self._provenance,
                "details": details,
            },
        )

    @staticmethod
    def _classification(failed: tuple[str, ...], unknown: tuple[str, ...]) -> str:
        if failed:
            return "known_unavailable"
        return "unknown" if unknown else "ready"

    def _append_interval(
        self,
        end: int,
        failed: tuple[str, ...],
        unknown: tuple[str, ...],
    ) -> None:
        start = self._accounted_until
        if end <= start:
            return
        duration = end - start
        self._accounted_until = end
        classification = self._classification(failed, unknown)
        self._durations[classification] += duration
        for reason in failed:
            self._cause_counts[reason] += duration
        if classification == "ready":
            self._current_ready += duration
            self._longest_ready = max(self._longest_ready, self._current_ready)
        else:
            self._current_ready = 0
        if self._intervals and self._intervals[-1][2:] == (failed, unknown):
            start = self._intervals.pop()[0]
        elif len(self._intervals) == _MAX_INTERVALS:
            self._discarded += 1
        self._intervals.append((start, end, failed, unknown))

    def _record_sample(
        self,
        elapsed: int,
        reasons: tuple[str, ...],
        unknown: tuple[str, ...],
        details: dict[str, Any],
        lifetime: int,
        *,
        sample_diagnostics: dict[str, Any],
    ) -> None:
        prior = self._classification(self._last_reasons, self._last_unknown)
        next_classification = self._classification(reasons, unknown)
        if not self._samples:
            self._append_interval(
                elapsed,
                self._initial_failed_reasons,
                ("before_first_monitor_sample",),
            )
        else:
            self._append_interval(
                min(elapsed, self._valid_until), self._last_reasons, self._last_unknown
            )
            if elapsed > self._valid_until:
                self._coverage_gap_count += 1
                self._coverage_gaps.append(
                    {
                        "elapsed_from_seconds": self._valid_until / _MICROSECONDS,
                        "elapsed_to_seconds": elapsed / _MICROSECONDS,
                        "previous_sample": self._last_sample_diagnostics,
                        "next_sample": sample_diagnostics,
                        "last_snapshot_write_ms": self._last_write_ms,
                    }
                )
            self._append_interval(elapsed, (), ("monitor_coverage_expired",))
        if prior != next_classification or (self._last_reasons, self._last_unknown) != (
            reasons,
            unknown,
        ):
            self._transition_counts[
                f"{prior}:{'|'.join(self._last_reasons or self._last_unknown)}"
                f"->{next_classification}:{'|'.join(reasons or unknown)}"
            ] += 1
        self._last_reasons = reasons
        self._last_unknown = unknown
        self._valid_until = elapsed + lifetime
        self._samples += 1
        self._last_details = details
        self._last_sample_diagnostics = sample_diagnostics
        marked = details.get("marked_equity_quote")
        if isinstance(marked, (int, float)) and math.isfinite(marked) and marked > 0:
            self._marked_high = max(self._marked_high or marked, marked)
            self._maximum_drawdown = max(
                self._maximum_drawdown, (self._marked_high - marked) / self._marked_high
            )
        stride = max(1, math.ceil(self.active_seconds / 4096))
        if self._samples % stride:
            return
        for key, value in details.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                number = float(value)
                if math.isfinite(number):
                    bucket = self._numeric.setdefault(key, [])
                    if len(bucket) < 4096:
                        bucket.append(number)

    def _sample_resources(self) -> None:
        try:
            values = self._resource_reader()
        except Exception:
            return
        cpu = values.get("cpu_seconds")
        if isinstance(cpu, (int, float)) and math.isfinite(float(cpu)):
            if self._last_cpu is not None:
                self._cpu_seconds_delta += max(0.0, float(cpu) - self._last_cpu)
            self._last_cpu = float(cpu)
        rss = values.get("rss_bytes")
        if isinstance(rss, int) and rss >= 0:
            self._peak_rss = max(self._peak_rss or rss, rss)
        threads = values.get("thread_count")
        if isinstance(threads, int) and threads >= 0:
            self._thread_min = (
                threads if self._thread_min is None else min(self._thread_min, threads)
            )
            self._thread_max = (
                threads if self._thread_max is None else max(self._thread_max, threads)
            )
        self._last_resource_sample = {
            key: value
            for key, value in values.items()
            if value is None or isinstance(value, (int, float))
        }

    @staticmethod
    def _redacted_json(details: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(details, dict):
            raise TypeError("details must be a dict")
        encoded = json.dumps(details, allow_nan=False, sort_keys=True)
        if len(encoded.encode("utf-8")) > _MAX_DETAIL_BYTES:
            raise ValueError("details exceed the bounded monitor sample size")
        return json.loads(encoded)

    def _snapshot(self, state: str, elapsed: float) -> dict[str, Any]:
        limit = self.active_seconds * _MICROSECONDS
        ready = self._durations["ready"]
        unavailable = self._durations["known_unavailable"]
        cutoff = self._accounted_until
        unobserved = max(0, limit - cutoff) if state == "terminal" else 0
        unknown = self._durations["unknown"] + unobserved
        complete = state == "terminal" and unknown == 0 and cutoff == limit
        intervals = tuple(self._intervals)
        if state == "heartbeat":
            intervals = intervals[-64:]
        coverage_gaps = tuple(self._coverage_gaps)
        if state == "heartbeat":
            coverage_gaps = coverage_gaps[-16:]
        resources = dict(self._last_resource_sample)
        if self._samples > 1:
            resources["cpu_seconds_delta"] = round(self._cpu_seconds_delta, 6)
            resources["mean_cpu_percent"] = (
                round(self._cpu_seconds_delta * 100 / elapsed, 3) if elapsed else None
            )
        if self._peak_rss is not None:
            resources["peak_rss_bytes"] = self._peak_rss
        resources["thread_count_min"] = self._thread_min
        resources["thread_count_max"] = self._thread_max
        return {
            "schema_version": "testnet-active-run-monitor/v2",
            "state": state,
            "observed_at_utc": self._wall_clock().astimezone(timezone.utc).isoformat(),
            "active_seconds_limit": self.active_seconds,
            "elapsed_seconds": round(elapsed, 3),
            "samples": self._samples,
            "provenance": self._provenance,
            "readiness": {
                "ready_seconds": ready / _MICROSECONDS,
                "known_unavailable_seconds": unavailable / _MICROSECONDS,
                "unknown_seconds": unknown / _MICROSECONDS,
                "unobserved_after_cutoff_seconds": unobserved / _MICROSECONDS,
                "ready_percent": 100 * ready / limit if complete else None,
                "passes_99_percent": ready * 100 >= limit * 99 if complete else None,
                "longest_ready_seconds": self._longest_ready / _MICROSECONDS,
                "unready_seconds_by_cause": {
                    key: value / _MICROSECONDS for key, value in sorted(self._cause_counts.items())
                },
                "transitions": dict(sorted(self._transition_counts.items())),
                "current_reasons": list(self._last_reasons or ()),
                "current_unknown_reasons": list(self._last_unknown),
                "intervals": [
                    {
                        "start_seconds": start / _MICROSECONDS,
                        "end_seconds": end / _MICROSECONDS,
                        "failed": failed,
                        "unknown": missing,
                    }
                    for start, end, failed, missing in intervals
                ],
                "discarded_intervals": self._discarded + (len(self._intervals) - len(intervals)),
            },
            "numeric_samples": {
                key: self._distribution(values) for key, values in sorted(self._numeric.items())
            },
            "latest_redacted_details": self._last_details,
            "coverage_gap_diagnostics": {
                "count": self._coverage_gap_count,
                "omitted_from_snapshot": self._coverage_gap_count - len(coverage_gaps),
                "recent": coverage_gaps,
            },
            "maximum_observed_marked_drawdown_percent": (
                round(self._maximum_drawdown * 100, 6) if self._marked_high is not None else None
            ),
            "resources": resources,
            "sqlite": _sqlite_sizes(self._database_path),
            "monitor_error": self.monitor_error,
            "write_failures": self._write_failures,
        }

    def _write(self, path: Path, payload: dict[str, Any]) -> bool:
        started = self._monotonic()
        try:
            self._atomic_write(path, payload)
        except (OSError, ValueError, TypeError) as error:
            self.monitor_error = type(error).__name__
            self._write_failures += 1
            return False
        finally:
            self._last_write_ms = round(
                (self._last_write_ms or 0.0) + (self._monotonic() - started) * 1000, 3
            )
        return True

    @staticmethod
    def _distribution(values: list[float]) -> dict[str, float | int]:
        ordered = sorted(values)
        count = len(ordered)
        return {
            "count": count,
            "min": ordered[0],
            "max": ordered[-1],
            "p50": ordered[max(0, math.ceil(0.50 * count) - 1)],
            "p95": ordered[max(0, math.ceil(0.95 * count) - 1)],
        }

    def _interval_path(self, index: int) -> Path:
        return self.path.with_name(
            f"{self.path.stem}.interval-{index:04d}{self.path.suffix or '.json'}"
        )

    @staticmethod
    def _atomic_write(destination: Path, payload: dict[str, Any]) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                delete=False,
                dir=destination.parent,
                prefix=f".{destination.name}.",
                suffix=".tmp",
            ) as handle:
                temporary = handle.name
                json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass
