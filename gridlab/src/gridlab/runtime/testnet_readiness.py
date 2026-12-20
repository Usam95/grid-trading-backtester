"""Bounded evidence for Testnet synchronization and read-only observation."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import math
from pathlib import Path
import threading
import time
from typing import Callable, Iterator, Mapping, NamedTuple, NotRequired, TypedDict

from gridlab.runtime.testnet_clock_policy import TESTNET_CLOCK_POLICY


class _Stage(TypedDict):
    stage: str
    kind: str
    start_monotonic: float
    end_monotonic: float
    elapsed_ms: float
    cumulative_ms: float
    remaining_ms: float | None
    outcome: str


class _ReadAttempts(TypedDict):
    attempts: int
    retries: int
    elapsed_ms: float
    backoff_ms: float
    max_latency_ms: float
    status: Counter[str]
    timestamp_rejections: NotRequired[int]
    max_reported_used_weight_1m: NotRequired[int]
    estimated_request_weight: NotRequired[int]


class _ClockSample(NamedTuple):
    elapsed_ms: float
    exact: dict[str, str]
    payload: dict[str, object]


class TestnetReadinessDeadline(TimeoutError):
    """A synchronization stage exhausted its monotonic budget."""


def _ms(seconds: float) -> float:
    return round(max(0.0, seconds) * 1000, 3)


def refusal_site(error: Exception) -> dict[str, object]:
    traceback = error.__traceback__
    while traceback is not None and traceback.tb_next is not None:
        traceback = traceback.tb_next
    return {
        "category": type(error).__name__,
        "file": Path(traceback.tb_frame.f_code.co_filename).name if traceback else None,
        "line": traceback.tb_lineno if traceback else None,
    }


class TestnetReadinessTrace:
    """Collect only labels, timing, counters, and pre-redacted decision evidence."""

    __test__ = False
    _MAX_SAMPLES = 2048
    _MAX_STAGES = 128

    def __init__(self, *, monotonic: Callable[[], float], startup_seconds: int) -> None:
        self.monotonic = monotonic
        self.started_at_utc = datetime.now(timezone.utc).isoformat()
        self.started = monotonic()
        self.started_cpu = time.process_time()
        self.startup_deadline = self.started + startup_seconds
        self.deadline: float | None = self.startup_deadline
        self.synchronized_at: float | None = None
        self.failed_stage: str | None = None
        self._lock = threading.Lock()
        self._stages: list[_Stage] = []
        self._stage_counts: Counter[str] = Counter()
        self._stage_outcomes: dict[str, Counter[str]] = {}
        self._attempts: dict[str, _ReadAttempts] = {}
        self._market_frames: Counter[str] = Counter()
        self._selected_bbo: Counter[str] = Counter()
        self._market_continuity: Counter[str] = Counter()
        self._rest_bbo_results: Counter[str] = Counter()
        self._rest_bbo_early_retries: Counter[str] = Counter()
        self._rest_bbo_timeline: list[dict[str, object]] = []
        self._market_last_frame: dict[str, float] = {}
        self._market_frame_gaps: dict[str, Counter[int]] = {}
        self._market_residence: dict[str, Counter[int]] = {
            "raw": Counter(),
            "handoff": Counter(),
        }
        self._market_peaks: Counter[str] = Counter()
        self._handoff_put_ms = 0.0
        self._market_stages: list[dict[str, object]] = []
        self._timeline: list[tuple[float, tuple[str, ...]]] = []
        self._transition_evidence: list[dict[str, object]] = []
        self._ready_seconds = 0.0
        self._longest_ready_seconds = 0.0
        self._last_sample: float | None = None
        self._last_state: tuple[str, ...] = ("initializing",)
        self._state_started: float = self.started
        self._interruptions: Counter[str] = Counter()
        self.last_evidence: dict[str, object] = {}
        self.clock_checks: Counter[str] = Counter()
        self._clock_observations: list[_ClockSample] = []

    def remaining(self) -> float:
        deadline = self.deadline
        if deadline is None:
            return math.inf
        return max(0.0, deadline - self.monotonic())

    def check(self) -> None:
        if self.remaining() <= 0:
            raise TestnetReadinessDeadline("Testnet synchronization deadline exceeded")

    def begin_observation(self, seconds: int) -> None:
        self.check()
        self.synchronized_at = self.monotonic()
        self.deadline = self.synchronized_at + seconds

    @contextmanager
    def stage(self, name: str, *, kind: str) -> Iterator[None]:
        begin = self.monotonic()
        outcome = "ok"
        try:
            self.check()
            yield
            self.check()
        except Exception as error:
            outcome = type(error).__name__
            with self._lock:
                self.failed_stage = name
            raise
        finally:
            end = self.monotonic()
            remaining = None if self.deadline is None else _ms(self.deadline - end)
            with self._lock:
                self._stage_counts[name] += 1
                self._stage_outcomes.setdefault(name, Counter())[outcome] += 1
                entry: _Stage = {
                    "stage": name,
                    "kind": kind,
                    "start_monotonic": round(begin, 6),
                    "end_monotonic": round(end, 6),
                    "elapsed_ms": _ms(end - begin),
                    "cumulative_ms": _ms(end - self.started),
                    "remaining_ms": remaining,
                    "outcome": outcome,
                }
                if len(self._stages) < self._MAX_STAGES:
                    self._stages.append(entry)
                elif outcome != "ok":
                    self._stages[-1] = entry

    def observe_read(self, event: dict[str, object]) -> None:
        """Receive redacted safe-GET timing only. Never retain signed material."""
        path = str(event["path"]).partition("?")[0]
        if not path.startswith("/api/v3/"):
            return
        duration = event.get("duration_seconds") or 0
        delay = event.get("backoff_seconds") or 0
        attempt = event.get("attempt", 1)
        if not (
            isinstance(duration, (int, float, str, Decimal))
            and isinstance(delay, (int, float, str, Decimal))
            and isinstance(attempt, (int, float, str, Decimal))
        ):
            raise TypeError("expected numeric safe-GET timing and attempt")
        elapsed = _ms(float(duration))
        backoff = _ms(float(delay))
        with self._lock:
            bucket = self._attempts.setdefault(
                path,
                {
                    "attempts": 0,
                    "retries": 0,
                    "elapsed_ms": 0.0,
                    "backoff_ms": 0.0,
                    "max_latency_ms": 0.0,
                    "status": Counter(),
                },
            )
            bucket["attempts"] += 1
            if int(attempt) > 1:
                bucket["retries"] += 1
            bucket["elapsed_ms"] += elapsed
            bucket["backoff_ms"] += backoff
            bucket["max_latency_ms"] = max(bucket["max_latency_ms"], elapsed)
            bucket["status"][str(event.get("status_category", "unknown"))] += 1
            if event.get("timestamp_rejected"):
                bucket["timestamp_rejections"] = bucket.get("timestamp_rejections", 0) + 1
            used_weight = event.get("used_weight")
            if isinstance(used_weight, int):
                bucket["max_reported_used_weight_1m"] = max(
                    used_weight,
                    bucket.get("max_reported_used_weight_1m", 0),
                )
            if path == "/api/v3/depth":
                # This safe-GET path is the fixed limit=5 confirmation read.
                # The connector's bootstrap uses a distinct limit=500 client.
                bucket["estimated_request_weight"] = 5 * bucket["attempts"]

    def observe_clock(self, report: Mapping[str, object]) -> None:
        names = (
            "sample_server_minus_host_offset_ms",
            "raw_local_clock_deviation_ms",
            "applied_correction_ms",
            "corrected_residual_ms",
            "sample_round_trip_ms",
            "validation_round_trip_ms",
            "uncertainty_ms",
            "validation_uncertainty_ms",
            "sample_spread_ms",
            "sample_age_seconds",
            "validation_age_seconds",
            "sample_wall_monotonic_disagreement_ms",
        )
        elapsed = self.monotonic() - self.started
        observed_at = datetime.fromisoformat(self.started_at_utc) + timedelta(seconds=elapsed)
        elapsed_ms = _ms(elapsed)
        observation: dict[str, object] = {
            "elapsed_ms": elapsed_ms,
            "observed_at_utc": observed_at.isoformat(),
            "calibration_evidence_id": report.get("calibration_evidence_id"),
            "validation_evidence_id": report.get("validation_evidence_id"),
            "reason": report.get("reason"),
            "accepted": report.get("placement_ready") is True,
            "clock_policy_version": TESTNET_CLOCK_POLICY.policy_version,
            "effective_bound_limit_ms": str(TESTNET_CLOCK_POLICY.effective_bound_ms),
            "measured_residual_limit_ms": str(TESTNET_CLOCK_POLICY.max_measured_residual_ms),
        }
        exact: dict[str, str] = {}
        for name in names:
            value = report.get(name)
            if isinstance(value, (str, int, float)):
                numeric = Decimal(str(value))
                if numeric.is_finite():
                    exact[name] = format(numeric, "f")
                    observation[name] = round(float(numeric), 3)
        if "validation_round_trip_ms" in exact:
            contribution = (Decimal(exact["validation_round_trip_ms"]) / 2).to_integral_value(
                rounding=ROUND_CEILING,
            )
            exact["validation_uncertainty_contribution_ms"] = format(contribution, "f")
            observation["validation_uncertainty_contribution_ms"] = float(contribution)
        if "corrected_residual_ms" in exact and "validation_uncertainty_ms" in exact:
            bound = abs(Decimal(exact["corrected_residual_ms"])) + Decimal(
                exact["validation_uncertainty_ms"]
            )
            exact["effective_bound_ms"] = format(bound, "f")
            observation["effective_bound_ms"] = round(float(bound), 3)
        observation["exact_measurements"] = exact
        with self._lock:
            self.clock_checks[str(observation["reason"] or "healthy")] += 1
            if len(self._clock_observations) < self._MAX_SAMPLES:
                self._clock_observations.append(_ClockSample(elapsed_ms, exact, observation))

    def _clock_distributions(self, observations) -> dict[str, object]:
        fields: dict[str, list[float]] = {}
        for observation in observations:
            for name, value in observation.items():
                if name != "elapsed_ms" and type(value) in (int, float):
                    fields.setdefault(name, []).append(value)
        distributions: dict[str, object] = {}
        for name, values in fields.items():
            values.sort()
            count = len(values)
            distributions[name] = {
                "count": count,
                "min": values[0],
                "max": values[-1],
                "p50": values[math.ceil(0.5 * count) - 1],
                "p95": values[math.ceil(0.95 * count) - 1],
            }
        return distributions

    def observe_market(self, event) -> None:
        kind = event["event"]
        with self._lock:
            if kind == "bbo_selected":
                self._selected_bbo[str(event["source"])] += 1
            elif kind == "market_continuity":
                self._market_continuity[str(event["reason"])] += 1
            elif kind == "rest_bbo_result":
                self._rest_bbo_results[str(event["outcome"])] += 1
                if len(self._rest_bbo_timeline) < self._MAX_SAMPLES:
                    self._rest_bbo_timeline.append(
                        {
                            "elapsed_ms": _ms(self.monotonic() - self.started),
                            "outcome": event["outcome"],
                            "detail": event["detail"],
                        }
                    )
            elif kind == "rest_bbo_early_retry":
                self._rest_bbo_early_retries[str(event["outcome"])] += 1
            if kind == "raw_frame_received":
                label = str(event["stream"])
                self._market_frames[label] += 1
                received = self.monotonic()
                previous = self._market_last_frame.get(label)
                self._market_last_frame[label] = received
                if previous is not None:
                    gap = min(300_000, int(_ms(received - previous)))
                    self._market_frame_gaps.setdefault(label, Counter())[gap] += 1
            if kind == "handoff_enqueued":
                self._handoff_put_ms += float(event["handoff_put_ms"])
            for key in ("raw_queue_peak_frames", "raw_queue_peak_bytes", "handoff_peak_frames"):
                self._market_peaks[key] = max(self._market_peaks[key], int(event.get(key, 0)))
            if kind in {"raw_frame_delivered", "handoff_dequeued"}:
                queue_name = "raw" if kind == "raw_frame_delivered" else "handoff"
                residence = max(0, int(event["residence_ms"]))
                self._market_residence[queue_name][min(residence, 300_000)] += 1
                self._market_peaks[f"{queue_name}_max_residence_ms"] = max(
                    self._market_peaks[f"{queue_name}_max_residence_ms"], residence
                )
            if kind in {"depth_snapshot_complete", "depth_bridge_complete", "depth_bridge_timeout"}:
                if len(self._market_stages) < 32:
                    self._market_stages.append(dict(event))

    @staticmethod
    def _distribution(histogram: Counter[int]) -> dict[str, int | None]:
        total = sum(histogram.values())
        percentile: dict[str, int | None] = {}
        for label, fraction in (("p50_ms", 0.5), ("p95_ms", 0.95)):
            seen = 0
            percentile[label] = None
            for sample, count in sorted(histogram.items()):
                seen += count
                if seen >= total * fraction:
                    percentile[label] = sample
                    break
        return {"count": total, **percentile, "max_ms": max(histogram) if total else None}

    def _market_report(self) -> dict[str, object]:
        signals = {}
        for name, histogram in self._market_residence.items():
            signals[name] = self._distribution(histogram)
            if histogram:
                signals[name]["max_ms"] = self._market_peaks[f"{name}_max_residence_ms"]
        return {
            "frames_by_stream": dict(self._market_frames),
            "selected_bbo_observations_by_source": dict(self._selected_bbo),
            "continuity_events": dict(self._market_continuity),
            "rest_bbo_results": dict(self._rest_bbo_results),
            "rest_bbo_early_retries": dict(self._rest_bbo_early_retries),
            "rest_bbo_timeline": list(self._rest_bbo_timeline),
            "interarrival_by_stream": {
                stream: self._distribution(histogram)
                for stream, histogram in self._market_frame_gaps.items()
            },
            "queue_peaks": dict(self._market_peaks),
            "handoff_put_elapsed_ms": round(self._handoff_put_ms, 3),
            "residence": signals,
            "depth_timing": list(self._market_stages),
        }

    def sample(self, reasons: tuple[str, ...], evidence: dict[str, object]) -> None:
        now = self._sampling_time()
        self._account_ready_interval(now)
        if reasons != self._last_state or self._last_sample is None:
            if self._last_sample is not None and not self._last_state and reasons:
                self._interruptions.update(reasons)
            if len(self._timeline) < self._MAX_SAMPLES:
                self._timeline.append((now, reasons))
                self._transition_evidence.append(
                    {
                        "start_ms": _ms(now - self.started),
                        "reasons": list(reasons),
                        **{name: value for name, value in evidence.items() if name != "clock"},
                    }
                )
            self._state_started = now
            self._last_state = reasons
        self._last_sample = now
        self.last_evidence = evidence

    def _sampling_time(self) -> float:
        now = self.monotonic()
        return min(now, self.deadline) if self.deadline is not None else now

    def _account_ready_interval(self, now: float) -> None:
        if self._last_sample is not None and not self._last_state:
            self._ready_seconds += max(0.0, now - self._last_sample)
            self._longest_ready_seconds = max(
                self._longest_ready_seconds, now - self._state_started
            )

    def finish_sampling(self) -> None:
        if self._last_sample is not None:
            now = self._sampling_time()
            self._account_ready_interval(now)
            self._last_sample = now

    def report(self) -> dict[str, object]:
        now = self.monotonic()
        first = self._timeline[0][0] if self._timeline else now
        last = self._last_sample if self._last_sample is not None else first
        measured = max(0.0, last - first)
        startup_end = self.synchronized_at if self.synchronized_at is not None else now
        with self._lock:
            stages = list(self._stages)
            attempts = {
                path: {**values, "status": dict(values["status"])}
                for path, values in sorted(self._attempts.items())
            }
            market = self._market_report()
            if measured:
                market["frames_per_observed_second_by_stream"] = {
                    stream: round(count / measured, 3)
                    for stream, count in self._market_frames.items()
                }
            elapsed_ms = sum(self._attempts[path]["elapsed_ms"] for path in attempts)
            backoff_ms = sum(self._attempts[path]["backoff_ms"] for path in attempts)
            clock_checks = dict(self.clock_checks)
            samples = list(self._clock_observations)
            stage_outcomes = {
                name: dict(outcomes) for name, outcomes in self._stage_outcomes.items()
            }
        last_end = self.started
        covered = 0.0
        for stage in sorted(stages, key=lambda span: span["start_monotonic"]):
            begin = max(last_end, stage["start_monotonic"])
            end = min(startup_end, stage["end_monotonic"])
            if end > begin:
                covered += end - begin
                last_end = end
        intervals = [
            (
                begin,
                self._timeline[index + 1][0] if index + 1 < len(self._timeline) else last,
                reasons,
            )
            for index, (begin, reasons) in enumerate(self._timeline)
        ]
        observation_start = self.synchronized_at if self.synchronized_at is not None else last
        scored_seconds = max(0.0, last - observation_start)
        scored_ready_seconds = math.fsum(
            max(0.0, end - max(begin, observation_start))
            for begin, end, reasons in intervals
            if not reasons
        )
        observation_ms = _ms(scored_seconds)
        observation_ready_ms = _ms(scored_ready_seconds)
        startup_ms = _ms(startup_end - self.started)
        observation_end_ms = _ms(last - self.started)
        clock_observations = []
        bounds_by_phase: dict[str, list[Decimal]] = {"startup": [], "scored": []}
        for sample in samples:
            phase = (
                "startup"
                if self.synchronized_at is None or sample.elapsed_ms < startup_ms
                else "after_scored_window"
                if sample.elapsed_ms > observation_end_ms
                else "scored"
            )
            clock_observations.append({**sample.payload, "phase": phase})
            if phase in bounds_by_phase and "effective_bound_ms" in sample.exact:
                bounds_by_phase[phase].append(Decimal(sample.exact["effective_bound_ms"]))
        clock_bound_comparison = {}
        for phase, bounds in bounds_by_phase.items():
            clock_bound_comparison[phase] = {
                "observations": len(bounds),
                "exceedances": {
                    str(limit): sum(bound > limit for bound in bounds) for limit in (500, 600, 750)
                },
            }
        recoveries = []
        interrupted_at = None
        for begin, end, reasons in intervals:
            if end <= observation_start:
                continue
            if reasons and interrupted_at is None:
                interrupted_at = max(begin, observation_start)
            elif not reasons and interrupted_at is not None:
                recoveries.append(_ms(begin - interrupted_at))
                interrupted_at = None
        return {
            "started_at_utc": self.started_at_utc,
            "startup_start_monotonic": self.started,
            "startup_deadline_monotonic": self.startup_deadline,
            "startup_ms": _ms(startup_end - self.started),
            "startup_unattributed_ms": _ms(startup_end - self.started - covered),
            "elapsed_ms": _ms(now - self.started),
            "process_cpu_ms": _ms(time.process_time() - self.started_cpu),
            "failed_stage": self.failed_stage,
            "stages": stages,
            "stage_counts": dict(self._stage_counts),
            "stage_outcomes": stage_outcomes,
            "safe_get_by_endpoint": attempts,
            "market": market,
            "network_attempt_ms": round(elapsed_ms, 3),
            "intentional_backoff_ms": round(backoff_ms, 3),
            "clock_validation_counts": clock_checks,
            "clock_observations": clock_observations,
            "clock_distributions": self._clock_distributions(clock_observations),
            "clock_historical_bound_comparison": clock_bound_comparison,
            "readiness": {
                "observed_ms": _ms(measured),
                "ready_ms": _ms(self._ready_seconds),
                "ready_percent": round(100 * self._ready_seconds / measured, 2)
                if measured
                else None,
                "longest_ready_ms": _ms(self._longest_ready_seconds),
                "interruptions_by_reason": dict(self._interruptions),
                "post_sync_observation_ms": observation_ms,
                "post_sync_ready_ms": round(observation_ready_ms, 3),
                "post_sync_unavailable_ms": round(
                    max(0.0, observation_ms - observation_ready_ms), 3
                ),
                "post_sync_duration_seconds_unrounded": scored_seconds,
                "post_sync_ready_seconds_unrounded": scored_ready_seconds,
                "post_sync_unavailable_seconds_unrounded": max(
                    0.0, scored_seconds - scored_ready_seconds
                ),
                "transition_evidence": self._transition_evidence,
                "post_sync_ready_percent": (
                    round(100 * observation_ready_ms / observation_ms, 2)
                    if observation_ms
                    else None
                ),
                "completed_recovery_ms": recoveries,
                "intervals": [
                    {
                        "start_ms": _ms(begin - self.started),
                        "duration_ms": _ms(end - begin),
                        "reasons": list(reasons),
                    }
                    for begin, end, reasons in intervals
                ],
                "last_evidence": self.last_evidence,
            },
        }
