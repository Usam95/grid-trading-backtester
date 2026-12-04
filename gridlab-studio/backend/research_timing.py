"""Low-overhead, non-authoritative timings for one research trial.

Timing values are operational diagnostics.  They are deliberately kept out of
the result artifact, evidence identity, reuse key, and hard-gate inputs.  A
two-percent reconciliation tolerance is used only to explain the unavoidable
unattributed coordinator/clock overhead; it is not a research decision gate.
"""

from __future__ import annotations

import time
import os
from contextlib import contextmanager
from typing import Any, Iterator


RESEARCH_TIMING_SCHEMA_VERSION = "research-phase-timings/v1"
WALL_INTERVALS_ENVIRONMENT_VARIABLE = "GRIDLAB_TICKET95_RECORD_WALL_INTERVALS"
RESEARCH_PHASES = (
    "data_preparation",
    "canonical_replay",
    "evidence_construction",
    "model_projection",
    "hard_gate_evaluation",
    "artifact_encoding_compression",
    "staging",
    "verification",
    "persistence",
)
_RECONCILIATION_TOLERANCE = 0.02
# Wall-partition priority: when several intervals are active at one instant, the
# earliest category here owns that instant.  Coordinator leaves are disjoint on
# the coordinator thread; worker phases overlap across workers.
WALL_PARTITION_PRIORITY = (
    "coordinator_artifact_verification",
    "coordinator_durable_persistence",
    "coordinator_heartbeat",
    "coordinator_control",
    "canonical_replay",
    "evidence_construction",
    "hard_gate_evaluation",
    "model_projection",
    "data_preparation",
    "artifact_encoding_compression",
    "verification",
    "staging",
)
POOL_IDLE_WALL_CATEGORY = "pool_startup_dispatch_idle"

ELAPSED_SCOPE_DEFINITIONS = {
    "serial_trial_body_through_seal/v1": {
        "includes": ["trial execution", "coordinator processing through durable seal"],
        "excludes": [
            "queue wait before trial claim",
            "dispatch",
            "pipe wait",
            "result receipt",
        ],
    },
    "process_worker_function_through_staging/v1": {
        "includes": ["worker function from task start through artifact staging"],
        "excludes": [
            "queue wait",
            "dispatch",
            "pipe wait",
            "result receipt",
            "coordinator processing",
        ],
    },
    "process_worker_plus_post_receipt_coordinator/v1": {
        "includes": [
            "worker function elapsed",
            "coordinator callback after result receipt through artifact seal",
        ],
        "excludes": [
            "queue wait",
            "dispatch",
            "pipe wait",
            "result receipt latency",
            "final diagnostic write",
        ],
    },
}


def wall_interval_recording_enabled() -> bool:
    """Keep detailed wall intervals opt-in for the Ticket 95 profile harness."""
    return os.environ.get(WALL_INTERVALS_ENVIRONMENT_VARIABLE) == "1"


class ResearchTimingRecorder:
    """Collect bounded phase timings and size/count facts for one trial."""

    def __init__(
        self,
        *,
        record_wall_intervals: bool = False,
        elapsed_scope_id: str = "serial_trial_body_through_seal/v1",
    ) -> None:
        self._started = time.perf_counter()
        self._record_wall_intervals = record_wall_intervals
        self._elapsed_scope_id = elapsed_scope_id
        self._wall_intervals: list[list[Any]] = []
        self._durations = {phase: 0.0 for phase in RESEARCH_PHASES}
        self._counts: dict[str, int] = {}
        self._raw_bytes: dict[str, int] = {}
        self._compressed_bytes: dict[str, int] = {}
        self._peak_working_set_bytes = 0
        self._engine_timings: dict[str, float | int] = {}
        self._worker_phase_total_seconds: float | None = None
        self._worker_elapsed_seconds: float | None = None
        self._process_elapsed_seconds: float | None = None
        self._end_to_end_elapsed_seconds: float | None = None
        self._status = "RUNNING"

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        if name not in self._durations:
            raise ValueError(f"unknown research timing phase: {name}")
        started = time.perf_counter()
        try:
            yield
        finally:
            ended = time.perf_counter()
            self._durations[name] += max(ended - started, 0.0)
            if self._record_wall_intervals:
                self._wall_intervals.append([name, started, ended])

    def add_duration(self, name: str, seconds: float) -> None:
        if name not in self._durations:
            raise ValueError(f"unknown research timing phase: {name}")
        self._durations[name] += max(float(seconds), 0.0)

    def update_counts(self, **counts: int) -> None:
        for name, value in counts.items():
            self._counts[name] = max(int(value), 0)

    def update_raw_bytes(self, **counts: int) -> None:
        for name, value in counts.items():
            self._raw_bytes[name] = max(int(value), 0)

    def update_compressed_bytes(self, **counts: int) -> None:
        for name, value in counts.items():
            self._compressed_bytes[name] = max(int(value), 0)

    def update_peak_working_set(self, value: int) -> None:
        self._peak_working_set_bytes = max(self._peak_working_set_bytes, int(value), 0)

    def set_engine_timings(self, timing: Any) -> None:
        """Retain the engine's own diagnostic timings beside outer phases."""
        self._engine_timings = {
            "input_materialization_seconds": max(
                float(getattr(timing, "input_materialization_seconds", 0.0)), 0.0
            ),
            "strategy_preparation_seconds": max(
                float(getattr(timing, "strategy_preparation_seconds", 0.0)), 0.0
            ),
            "replay_seconds": max(float(getattr(timing, "replay_seconds", 0.0)), 0.0),
            "result_finalization_seconds": max(
                float(getattr(timing, "result_finalization_seconds", 0.0)), 0.0
            ),
            "compiled_cold_startup_seconds": max(
                float(getattr(timing, "compiled_cold_startup_seconds", 0.0)), 0.0
            ),
            "compiled_warm_replay_seconds": max(
                float(getattr(timing, "compiled_warm_replay_seconds", 0.0)), 0.0
            ),
            "compiled_order_conversion_seconds": max(
                float(getattr(timing, "compiled_order_conversion_seconds", 0.0)), 0.0
            ),
            "compiled_buffer_allocation_seconds": max(
                float(getattr(timing, "compiled_buffer_allocation_seconds", 0.0)), 0.0
            ),
            "compiled_matcher_execution_seconds": max(
                float(getattr(timing, "compiled_matcher_execution_seconds", 0.0)), 0.0
            ),
            "compiled_match_result_projection_seconds": max(
                float(getattr(timing, "compiled_match_result_projection_seconds", 0.0)),
                0.0,
            ),
            "compiled_match_calls": max(
                int(getattr(timing, "compiled_match_calls", 0)), 0
            ),
            "compiled_small_order_reference_seconds": max(
                float(getattr(timing, "compiled_small_order_reference_seconds", 0.0)),
                0.0,
            ),
            "compiled_small_order_reference_calls": max(
                int(getattr(timing, "compiled_small_order_reference_calls", 0)), 0
            ),
            "compiled_kernel_calls": max(
                int(getattr(timing, "compiled_kernel_calls", 0)), 0
            ),
        }

    def merge(self, diagnostics: dict[str, Any] | None) -> None:
        if not diagnostics:
            return
        phase_durations = diagnostics.get(
            "phase_durations", diagnostics.get("phase_timings", {})
        )
        if isinstance(phase_durations, dict):
            self._durations = {
                phase: max(float(phase_durations.get(phase, 0.0)), 0.0)
                for phase in RESEARCH_PHASES
            }
            self._worker_phase_total_seconds = sum(self._durations.values())
        for target, source in (
            (self._counts, diagnostics.get("record_counts", {})),
            (self._raw_bytes, diagnostics.get("raw_byte_counts", {})),
            (self._compressed_bytes, diagnostics.get("compressed_byte_counts", {})),
        ):
            if isinstance(source, dict):
                target.update({str(k): max(int(v), 0) for k, v in source.items()})
        self._engine_timings = dict(
            diagnostics.get("engine_timings", self._engine_timings)
        )
        intervals = diagnostics.get("wall_intervals")
        if isinstance(intervals, list):
            self._wall_intervals = [list(item) for item in intervals]
        self._peak_working_set_bytes = max(
            self._peak_working_set_bytes,
            int(diagnostics.get("peak_working_set_bytes", 0)),
        )
        self._worker_elapsed_seconds = _optional_seconds(
            diagnostics.get("worker_elapsed_seconds", self._worker_elapsed_seconds)
        )
        self._process_elapsed_seconds = _optional_seconds(
            diagnostics.get("process_elapsed_seconds", self._process_elapsed_seconds)
        )

    def finalize(
        self,
        *,
        status: str,
        worker_elapsed_seconds: float | None = None,
        process_elapsed_seconds: float | None = None,
        end_to_end_elapsed_seconds: float | None = None,
        peak_working_set_bytes: int | None = None,
    ) -> dict[str, Any]:
        if worker_elapsed_seconds is not None:
            self._worker_elapsed_seconds = max(float(worker_elapsed_seconds), 0.0)
        if process_elapsed_seconds is not None:
            self._process_elapsed_seconds = max(float(process_elapsed_seconds), 0.0)
        if end_to_end_elapsed_seconds is not None:
            self._end_to_end_elapsed_seconds = max(
                float(end_to_end_elapsed_seconds), 0.0
            )
        if peak_working_set_bytes is not None:
            self.update_peak_working_set(peak_working_set_bytes)
        if self._worker_elapsed_seconds is None:
            self._worker_elapsed_seconds = max(time.perf_counter() - self._started, 0.0)
        if self._process_elapsed_seconds is None:
            self._process_elapsed_seconds = self._worker_elapsed_seconds
        if self._end_to_end_elapsed_seconds is None:
            self._end_to_end_elapsed_seconds = self._worker_elapsed_seconds
        phase_total = sum(self._durations.values())
        elapsed = self._end_to_end_elapsed_seconds
        tolerance = max(0.01, elapsed * _RECONCILIATION_TOLERANCE)
        delta = elapsed - phase_total
        worker_phase_total = (
            phase_total
            if self._worker_phase_total_seconds is None
            else self._worker_phase_total_seconds
        )
        worker_elapsed = self._worker_elapsed_seconds
        worker_tolerance = max(0.01, worker_elapsed * _RECONCILIATION_TOLERANCE)
        worker_delta = worker_elapsed - worker_phase_total
        most_expensive = [
            name
            for name, _ in sorted(
                self._durations.items(), key=lambda item: item[1], reverse=True
            )[:3]
        ]
        self._status = status
        return {
            "schema_version": RESEARCH_TIMING_SCHEMA_VERSION,
            "identity_bearing": False,
            "status": status,
            "phase_durations": dict(self._durations),
            "phase_timings": dict(self._durations),
            "phases": {
                phase: {"duration_seconds": duration}
                for phase, duration in self._durations.items()
            },
            "phase_total_seconds": phase_total,
            "most_expensive_phases": most_expensive,
            "record_counts": dict(self._counts),
            "raw_byte_counts": dict(self._raw_bytes),
            "compressed_byte_counts": dict(self._compressed_bytes),
            "peak_working_set_bytes": self._peak_working_set_bytes,
            "process_peak_working_set_bytes": self._peak_working_set_bytes,
            "peak_working_set_scope": "process_lifetime",
            "per_trial_peak_working_set_bytes": None,
            "elapsed_scope_id": self._elapsed_scope_id,
            "engine_timings": dict(self._engine_timings),
            "wall_intervals": [list(item) for item in self._wall_intervals],
            "worker_elapsed_seconds": self._worker_elapsed_seconds,
            "process_elapsed_seconds": self._process_elapsed_seconds,
            "end_to_end_elapsed_seconds": self._end_to_end_elapsed_seconds,
            "unattributed_overhead_seconds": max(delta, 0.0),
            "reconciliation": {
                "basis": "end_to_end_elapsed_seconds",
                "phase_total_seconds": phase_total,
                "elapsed_seconds": elapsed,
                "delta_seconds": delta,
                "tolerance_seconds": tolerance,
                "within_tolerance": abs(delta) <= tolerance,
                "worker_phase_total_seconds": worker_phase_total,
                "worker_elapsed_seconds": worker_elapsed,
                "worker_delta_seconds": worker_delta,
                "worker_tolerance_seconds": worker_tolerance,
                "worker_within_tolerance": abs(worker_delta) <= worker_tolerance,
            },
            "limitations": [
                "Wall-clock timings are diagnostic-only and are excluded from evidence, reuse, gates, and candidate status."
            ],
        }


def partition_wall_window(
    window_start: float,
    window_end: float,
    intervals: list[tuple[str, float, float]],
) -> dict[str, Any]:
    """Split a wall window into exclusive categories that sum to the window.

    Each instant is owned by the highest-priority interval active at that instant
    (see WALL_PARTITION_PRIORITY); instants covered by no interval belong to
    POOL_IDLE_WALL_CATEGORY.  Times are perf-counter values from one host.
    """
    if window_end < window_start:
        raise ValueError("wall window end precedes its start")
    rank = {name: index for index, name in enumerate(WALL_PARTITION_PRIORITY)}
    events: list[tuple[float, int, str]] = []
    for name, start, end in intervals:
        clipped_start = max(float(start), window_start)
        clipped_end = min(float(end), window_end)
        if clipped_end <= clipped_start:
            continue
        events.append((clipped_start, 1, name))
        events.append((clipped_end, -1, name))
    events.sort(key=lambda event: (event[0], event[1]))

    active: dict[str, int] = {}
    totals: dict[str, float] = {}

    def owner() -> str:
        live = [name for name, count in active.items() if count > 0]
        if not live:
            return POOL_IDLE_WALL_CATEGORY
        return min(live, key=lambda name: (rank.get(name, len(rank)), name))

    cursor = window_start
    for instant, delta, name in events:
        if instant > cursor:
            category = owner()
            totals[category] = totals.get(category, 0.0) + (instant - cursor)
            cursor = instant
        active[name] = active.get(name, 0) + delta
    if window_end > cursor:
        category = owner()
        totals[category] = totals.get(category, 0.0) + (window_end - cursor)
    return {
        "window_seconds": window_end - window_start,
        "categories": totals,
        "attribution_only": True,
        "causal_or_removable_cost": False,
    }


def _optional_seconds(value: Any) -> float | None:
    return None if value is None else max(float(value), 0.0)
