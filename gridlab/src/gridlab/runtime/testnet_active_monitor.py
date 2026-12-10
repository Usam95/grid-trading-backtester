"""Bounded snapshots for an active Testnet strategy run.

This monitor is deliberately observational. Callers provide already-redacted
readiness, strategy, and connectivity facts; this module never talks to a
venue, reads credentials, or participates in trading decisions.
"""

from __future__ import annotations

from collections import Counter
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
        self._last_sample_at: float | None = None
        self._last_reasons: tuple[str, ...] | None = ("before_first_monitor_sample",) if offset else None
        self._state_started: float | None = self._started if offset else None
        self._ready_seconds = 0.0
        self._longest_ready_seconds = 0.0
        self._cause_counts: Counter[str] = Counter()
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
        self._terminal_written = False
        self.monitor_error: str | None = None
        self._lock = threading.Lock()

    @property
    def due(self) -> bool:
        """Whether one sparse sample is due; safe to poll on every event."""
        return self._monotonic() >= self._next_due

    @property
    def elapsed_seconds(self) -> float:
        if self._terminal_elapsed is not None:
            return self._terminal_elapsed
        return max(0.0, self._monotonic() - self._started)

    def observe(
        self,
        reasons: tuple[str, ...],
        details: dict[str, Any],
        *,
        final: bool = False,
    ) -> tuple[Path, ...]:
        """Record if due and atomically write interval and/or terminal reports."""
        with self._lock:
            if self._terminal_written:
                return ()
            now = self._monotonic()
            elapsed = max(0.0, now - self._started)
            if not (final or now >= self._next_due):
                return ()
            try:
                safe_details = self._redacted_json(details)
                candidate_database = safe_details.get("sqlite_path")
                if isinstance(candidate_database, str):
                    self._database_path = Path(candidate_database)
                normalized_reasons = tuple(sorted({str(item) for item in reasons if item}))
                self._record_sample(now, normalized_reasons, safe_details)
                self._sample_resources()

                while self._next_due <= now:
                    self._next_due += _SAMPLE_SECONDS

                written: list[Path] = []
                due_interval = int(elapsed // _SNAPSHOT_SECONDS)
                while self._interval_written < due_interval:
                    self._interval_written += 1
                    destination = self._interval_path(self._interval_written)
                    self._atomic_write(destination, self._snapshot("active", elapsed))
                    written.append(destination)
                if final:
                    self._atomic_write(self.path, self._snapshot("terminal", elapsed))
                    self._terminal_written = True
                    self._terminal_elapsed = elapsed
                    written.append(self.path)
                return tuple(written)
            except Exception as error:  # observational failures must not steer runtime
                self.monitor_error = type(error).__name__
                return ()

    def _record_sample(
        self, now: float, reasons: tuple[str, ...], details: dict[str, Any]
    ) -> None:
        state_changed = self._last_reasons is not None and self._last_reasons != reasons
        if state_changed and self._state_started is not None:
            duration = max(0.0, now - self._state_started)
            if not self._last_reasons:
                self._ready_seconds += duration
                self._longest_ready_seconds = max(self._longest_ready_seconds, duration)
            for cause in self._last_reasons:
                self._cause_counts[cause] += duration
            self._transition_counts[
                f"{'|'.join(self._last_reasons) or 'ready'}->{'|'.join(reasons) or 'ready'}"
            ] += 1
        if self._last_reasons is None or state_changed:
            self._state_started = now
        self._last_reasons = reasons
        self._last_sample_at = now
        self._samples += 1
        self._last_details = details
        marked = details.get("marked_equity_quote")
        if isinstance(marked, (int, float)) and math.isfinite(marked) and marked > 0:
            self._marked_high = max(self._marked_high or marked, marked)
            self._maximum_drawdown = max(self._maximum_drawdown, (self._marked_high - marked) / self._marked_high)
        stride = max(1, math.ceil(self.active_seconds / 4096))
        for key, value in details.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                number = float(value)
                if math.isfinite(number):
                    bucket = self._numeric.setdefault(key, [])
                    if self._samples % stride == 0 and len(bucket) < 4096:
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
            self._thread_min = threads if self._thread_min is None else min(self._thread_min, threads)
            self._thread_max = threads if self._thread_max is None else max(self._thread_max, threads)
        self._last_resource_sample = {
            key: value for key, value in values.items()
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
        now = self._monotonic()
        current_duration = (
            max(0.0, now - self._state_started)
            if self._state_started is not None else 0.0
        )
        ready = self._ready_seconds
        longest = self._longest_ready_seconds
        causes = dict(self._cause_counts)
        if self._last_reasons is not None:
            if not self._last_reasons:
                ready += current_duration
                longest = max(longest, current_duration)
            for cause in self._last_reasons:
                causes[cause] = causes.get(cause, 0.0) + current_duration
        resources = dict(self._last_resource_sample)
        if self._samples > 1:
            resources["cpu_seconds_delta"] = round(self._cpu_seconds_delta, 6)
            resources["mean_cpu_percent"] = round(self._cpu_seconds_delta * 100 / elapsed, 3) if elapsed else None
        if self._peak_rss is not None:
            resources["peak_rss_bytes"] = self._peak_rss
        resources["thread_count_min"] = self._thread_min
        resources["thread_count_max"] = self._thread_max
        return {
            "schema_version": "testnet-active-run-monitor/v1",
            "state": state,
            "observed_at_utc": self._wall_clock().astimezone(timezone.utc).isoformat(),
            "active_seconds_limit": self.active_seconds,
            "elapsed_seconds": round(elapsed, 3),
            "samples": self._samples,
            "readiness": {
                "ready_seconds": round(ready, 3),
                "ready_percent": round(100 * ready / elapsed, 2) if elapsed else None,
                "longest_ready_seconds": round(longest, 3),
                "unready_seconds_by_cause": {
                    key: round(value, 3) for key, value in sorted(causes.items())
                },
                "transitions": dict(sorted(self._transition_counts.items())),
                "current_reasons": list(self._last_reasons or ()),
            },
            "numeric_samples": {
                key: self._distribution(values)
                for key, values in sorted(self._numeric.items())
            },
            "latest_redacted_details": self._last_details,
            "maximum_observed_marked_drawdown_percent": (
                round(self._maximum_drawdown * 100, 6) if self._marked_high is not None else None
            ),
            "resources": resources,
            "sqlite": _sqlite_sizes(self._database_path),
            "monitor_error": self.monitor_error,
        }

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
        return self.path.with_name(f"{self.path.stem}.interval-{index:04d}{self.path.suffix or '.json'}")

    @staticmethod
    def _atomic_write(destination: Path, payload: dict[str, Any]) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", delete=False,
                dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp",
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
