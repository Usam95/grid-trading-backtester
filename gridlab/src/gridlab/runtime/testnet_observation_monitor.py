"""Bounded, local scoring for order-disabled Testnet observations.

This module accepts facts already collected by its caller. It has no venue,
credential, strategy, or command interface. Evidence remains unknown after its
short validity window, so slow or missing samples cannot earn readiness time.
"""

from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Callable, Literal, Mapping
from zoneinfo import ZoneInfo

from gridlab.runtime.testnet_health import HealthDurations


ObservationClass = Literal["ready", "refused", "unknown"]
_BERLIN = ZoneInfo("Europe/Berlin")
_MAX_REASONS = 32
_MAX_MISSED_INTERVALS = 256


@dataclass(frozen=True, slots=True)
class ObservationEvidence:
    """One caller-classified, redacted observation for a scope."""

    classification: ObservationClass
    reasons: tuple[str, ...] = ()
    valid_for_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.valid_for_seconds is not None and (
            not math.isfinite(self.valid_for_seconds) or self.valid_for_seconds < 0
        ):
            raise ValueError("invalid evidence lifetime")
        if self.classification not in ("ready", "refused", "unknown"):
            raise ValueError("invalid observation classification")
        if (
            not isinstance(self.reasons, tuple)
            or len(self.reasons) > _MAX_REASONS
            or any(
                not isinstance(item, str) or not item or len(item) > 160 for item in self.reasons
            )
        ):
            raise ValueError("observation reasons must be bounded non-empty strings")


class TestnetObservationMonitor:
    """Score a fixed six-hour window and atomically publish partial evidence.

    ``sample`` should be called after all facts for that sampling round have
    been read. The previous classification expires after ``sample_lifetime``;
    any gap before the next completed sample is counted as unknown.
    """

    __test__ = False

    def __init__(
        self,
        path: str | Path,
        symbols: tuple[str, ...],
        *,
        started_at_utc: datetime | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        duration_seconds: int = 21_600,
        checkpoint_seconds: int = 300,
        sample_lifetime_seconds: float = 1.25,
        readiness_threshold_percent: float = 99.0,
        executable_campaign: bool = False,
        background_status: bool = False,
        started_at_monotonic: float | None = None,
        campaign_id: str | None = None,
        generation_id: str | None = None,
        manifest_id: str | None = None,
        source_revision: str | None = None,
    ) -> None:
        if (
            not symbols
            or len(symbols) > 5
            or len(set(symbols)) != len(symbols)
            or any(
                not isinstance(s, str) or not s or len(s) > 20 or not s.isascii() or not s.isalnum()
                for s in symbols
            )
        ):
            raise ValueError(
                "symbols must be a tuple of one to five unique ASCII alphanumeric symbols"
            )
        if type(duration_seconds) is not int or not 1 <= duration_seconds <= 21_600:
            raise ValueError("observation duration must be between 1 and 21600 seconds")
        if type(checkpoint_seconds) is not int or not 1 <= checkpoint_seconds <= duration_seconds:
            raise ValueError("checkpoint interval must be positive and no longer than the duration")
        if not math.isfinite(sample_lifetime_seconds) or sample_lifetime_seconds <= 0:
            raise ValueError("sample lifetime must be positive and finite")
        if (
            not math.isfinite(readiness_threshold_percent)
            or not 0 < readiness_threshold_percent <= 100
        ):
            raise ValueError("readiness threshold must be in (0, 100]")
        started_at_utc = started_at_utc or wall_clock()
        if started_at_utc.tzinfo is None or started_at_utc.utcoffset() is None:
            raise ValueError("start time must be timezone aware")
        self.path = Path(path)
        self._identity: dict[str, str] = {}
        for key, value in (
            ("campaign_id", campaign_id),
            ("generation_id", generation_id),
            ("manifest_id", manifest_id),
            ("source_revision", source_revision),
        ):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"invalid readiness identity: {key}")
                self._identity[key] = value
        self.symbols = tuple(sorted(symbols))
        self.duration_seconds = duration_seconds
        self.checkpoint_seconds = checkpoint_seconds
        self.sample_lifetime_seconds = float(sample_lifetime_seconds)
        self.readiness_threshold_percent = float(readiness_threshold_percent)
        self._schema_version = (
            "testnet-executable-campaign-monitor/v1"
            if executable_campaign
            else "testnet-order-disabled-observation-monitor/v1"
        )
        self._started_wall = started_at_utc.astimezone(timezone.utc)
        self.started_at_utc = self._started_wall
        self._mono_start = monotonic() if started_at_monotonic is None else started_at_monotonic
        if not math.isfinite(self._mono_start) or self._mono_start > monotonic():
            raise ValueError("monitor start cannot be in the future")
        self.started_at_monotonic = self._mono_start
        self.deadline_monotonic = self._mono_start + duration_seconds
        self.deadline_at_utc = self._started_wall + timedelta(seconds=duration_seconds)
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self._cursor = 0.0
        self._valid_until = 0.0
        self._valid_until_utc = self._started_wall
        self._published_until_utc = self._started_wall
        self._expiries: dict[str, float] = {}
        self._components: dict[str, ObservationEvidence] = {}
        self._health: dict[str, HealthDurations] = {}
        self._states: dict[str, ObservationEvidence] = {
            "shared": ObservationEvidence("unknown", ("before_first_sample",)),
            **{s: ObservationEvidence("unknown", ("before_first_sample",)) for s in self.symbols},
        }
        self._durations = {
            scope: {key: 0.0 for key in ("ready", "refused", "unknown")}
            for scope in ("shared", *self.symbols, "intersection")
        }
        self._missed_count = 0
        self._missed: list[dict[str, object]] = []
        self._active_missed: dict[str, tuple[int, tuple[str, ...], float]] = {}
        self._samples = 0
        self._next_checkpoint = checkpoint_seconds
        self._checkpoint_count = 0
        self._first_hour_checkpoint: dict[str, object] | None = None
        self._last_sample_utc: datetime | None = None
        self._last_error: str | None = None
        self._terminal_reason: str | None = None
        self._terminal_elapsed: float | None = None
        self._write_failures = 0
        self._replace_retries = 0
        self._write_failure_site: dict[str, str | int | None] | None = None
        self._coalesce_heartbeats = executable_campaign
        self._background_status = background_status
        self._writer: threading.Thread | None = None
        self._pending_status: dict[str, object] | None = None
        self._status_wakeup = threading.Condition()
        self._closing_status = False
        self._replaced_status = 0
        self._active_flush: float | None = None
        self._peak_flush_ms = 0.0
        self._last_published_sample = -math.inf
        self._published_until = -math.inf
        self._metrics: dict[str, object] = {}
        self._hourly_deltas: list[dict[str, object]] = []
        self._hourly_baseline = {scope: dict(counts) for scope, counts in self._durations.items()}

    @property
    def finished(self) -> bool:
        return self.elapsed_seconds >= self.duration_seconds or self._terminal_reason is not None

    @property
    def elapsed_seconds(self) -> float:
        if self._terminal_elapsed is not None:
            return self._terminal_elapsed
        return min(float(self.duration_seconds), max(0.0, self._monotonic() - self._mono_start))

    def sample(
        self,
        shared: ObservationEvidence,
        grids: Mapping[str, ObservationEvidence],
        *,
        completed_at_monotonic: float | None = None,
        evidence_at_monotonic: float | None = None,
        observed_at_utc: datetime | None = None,
        metrics: Mapping[str, object] | None = None,
        components: Mapping[str, ObservationEvidence] | None = None,
    ) -> Path:
        """Accept one completed sample and advance the bounded score."""
        with self._lock:
            if self._terminal_reason is not None:
                raise RuntimeError("observation monitor is terminal")
            if not isinstance(shared, ObservationEvidence) or set(grids) != set(self.symbols):
                raise ValueError("sample must provide shared evidence and every configured symbol")
            if any(not isinstance(item, ObservationEvidence) for item in grids.values()):
                raise TypeError("grid evidence must be ObservationEvidence")
            safe_metrics = self._safe_metrics(metrics)
            now = self._monotonic() if completed_at_monotonic is None else completed_at_monotonic
            if not math.isfinite(now) or now < self._mono_start:
                raise ValueError("sample time must be finite and at or after the campaign start")
            elapsed = min(float(self.duration_seconds), now - self._mono_start)
            components = dict(components or {})
            collected = now if evidence_at_monotonic is None else evidence_at_monotonic
            if not math.isfinite(collected) or not self._mono_start <= collected <= now:
                raise ValueError("invalid evidence collection time")
            origin = collected - self._mono_start
            stamp = observed_at_utc or self._wall_clock()
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError("sample timestamp must be timezone aware")
            if now > self._monotonic() or elapsed < self._cursor:
                raise ValueError("sample is outside the unscored window")
            if (
                len(components) > 48
                or any(
                    not isinstance(key, str)
                    or not key
                    or len(key) > 64
                    or key in self._durations
                    or not isinstance(item, ObservationEvidence)
                    for key, item in components.items()
                )
                or (self._samples and components.keys() != self._components.keys())
            ):
                raise ValueError("expected a fixed bounded set of component observations")
            if not self._samples:
                for key in components:
                    self._components[key] = ObservationEvidence("unknown", ("before_first_sample",))
                    self._health[key] = HealthDurations()
                    self._health[key].add(0, self._cursor, "unknown", ("before_first_sample",))
            self._advance(elapsed)
            # Keep full-resolution scoring and the event log. Only the live
            # status replacement may be coalesced, never a changed refusal,
            # an expired source, a checkpoint or a terminal record.
            unchanged = (
                self._coalesce_heartbeats
                and not self._write_failures
                and elapsed < self._last_published_sample + 0.5
                and elapsed
                < min(
                    self._published_until,
                    self._valid_until,
                    min(self._expiries.values(), default=math.inf),
                )
                and safe_metrics == self._metrics
                and all(
                    (prior.classification, prior.reasons) == (new.classification, new.reasons)
                    for key, new in {"shared": shared, **grids, **components}.items()
                    for prior in (self._states.get(key) or self._components[key],)
                )
            )
            self._states = {"shared": shared, **dict(grids)}
            self._components = components
            self._valid_until = min(
                float(self.duration_seconds), origin + self.sample_lifetime_seconds
            )
            self._expiries = {
                key: origin + value.valid_for_seconds
                for key, value in {**self._states, **components}.items()
                if value.valid_for_seconds is not None
            }
            self._metrics = safe_metrics
            self._samples += 1
            self._last_sample_utc = stamp.astimezone(timezone.utc)
            valid_until = min(self._valid_until, min(self._expiries.values(), default=math.inf))
            # Anchor to evidence collection, never publication. Clock corrections
            # cannot extend the monotonic validity window or the campaign deadline.
            self._valid_until_utc = min(
                self._started_wall + timedelta(microseconds=int(valid_until * 1_000_000)),
                self._last_sample_utc
                + timedelta(microseconds=int((valid_until - origin) * 1_000_000)),
            )
            if (
                unchanged
                and valid_until >= self._last_published_sample + 0.5
                and self._valid_until_utc >= self._published_until_utc
            ):
                return self.path
            failures = self._write_failures
            self._write_heartbeat(elapsed)
            self._published_until = valid_until
            self._published_until_utc = self._valid_until_utc
            self._last_published_sample = elapsed if failures == self._write_failures else -math.inf
            return self.path

    def heartbeat(self, *, at_monotonic: float | None = None) -> Path:
        """Advance expiry and persist current status without adding facts."""
        with self._lock:
            if at_monotonic is not None and not math.isfinite(at_monotonic):
                raise ValueError("heartbeat time must be finite")
            elapsed = self.elapsed_seconds
            if self._terminal_elapsed is None and at_monotonic is not None:
                elapsed = min(
                    float(self.duration_seconds), max(0.0, at_monotonic - self._mono_start)
                )
            self._advance(elapsed)
            # The watchdog still scores every tick. Only suppress a redundant
            # status replacement while the last sample is fresh and unchanged.
            if (
                self._coalesce_heartbeats
                and self._terminal_reason is None
                and not self._write_failures
                and elapsed < self._last_published_sample + 0.5
                and elapsed < self._published_until
                and elapsed < self._valid_until
                and elapsed < min(self._expiries.values(), default=math.inf)
            ):
                return self.path
            if elapsed >= self.duration_seconds and self._terminal_reason is None:
                self._drain_status()
                self._terminal_reason = "duration_elapsed"
                self._terminal_elapsed = elapsed
                self._atomic_write(
                    self.path.with_name(f"{self.path.stem}.terminal{self.path.suffix or '.json'}"),
                    self._payload(state="terminal", elapsed=elapsed),
                )
            if self._terminal_reason:
                if self._drain_status():
                    self._atomic_write(self.path, self._payload(state="terminal", elapsed=elapsed))
            else:
                self._write_heartbeat(elapsed)
            return self.path

    def snapshot(self) -> dict[str, object]:
        """Return the bounded current status payload without writing it."""
        with self._lock:
            elapsed = self.elapsed_seconds
            self._advance(elapsed)
            return self._payload(
                state="terminal" if self._terminal_reason else "running", elapsed=elapsed
            )

    def finish(self, reason: str = "operator_or_observer_stop") -> Path:
        """Seal elapsed time and mark any unobserved campaign tail unknown.

        A caller that reports ``deadline`` has reached the scheduled endpoint;
        close the score at the full duration even when its polling loop woke a
        fraction early. The interval after the last sample remains unknown.
        """
        if not isinstance(reason, str) or not reason or len(reason) > 160:
            raise ValueError("terminal reason must be a bounded non-empty string")
        with self._lock:
            if self._terminal_elapsed is None:
                elapsed = max(self._cursor, self.elapsed_seconds)
                if reason == "deadline":
                    self._advance(elapsed)
                    self._valid_until = min(self._valid_until, self._cursor)
                    elapsed = float(self.duration_seconds)
                self._advance(elapsed)
                self._terminal_reason = reason
                self._terminal_elapsed = elapsed
                if elapsed < self.duration_seconds:
                    self._add_interval(
                        elapsed,
                        float(self.duration_seconds),
                        self._unknown_states("observer_terminated"),
                    )
                    self._cursor = float(self.duration_seconds)
            elapsed = self._terminal_elapsed
            drained = self._drain_status()
            payload = self._payload(state="terminal", elapsed=elapsed)
            self._atomic_write(
                self.path.with_name(f"{self.path.stem}.terminal{self.path.suffix or '.json'}"),
                payload,
            )
            if drained:
                self._atomic_write(self.path, payload)
            return self.path

    def _unknown_states(self, reason: str) -> dict[str, ObservationEvidence]:
        return {key: ObservationEvidence("unknown", (reason,)) for key in self._states}

    def _effective(
        self, key: str, evidence: ObservationEvidence, elapsed: float
    ) -> ObservationEvidence:
        if self._samples and elapsed >= self._valid_until:
            return ObservationEvidence("unknown", ("sample_expired",))
        if elapsed >= self._expiries.get(key, math.inf):
            return ObservationEvidence("unknown", ("source_expired",))
        return evidence

    def _intersection(self) -> ObservationEvidence:
        facts = tuple(self._states.values())
        refused = tuple(
            reason for item in facts if item.classification == "refused" for reason in item.reasons
        )
        if refused:
            return ObservationEvidence("refused", tuple(dict.fromkeys(refused))[:_MAX_REASONS])
        if any(item.classification == "unknown" for item in facts):
            return ObservationEvidence("unknown", ("scope_evidence_unknown",))
        if all(item.classification == "ready" for item in facts):
            return ObservationEvidence("ready")
        return ObservationEvidence("unknown", ("intersection_unclassified",))

    def _add_interval(
        self, start: float, end: float, states: Mapping[str, ObservationEvidence]
    ) -> None:
        if end <= start:
            return
        intersection = (
            self._intersection() if states is self._states else self._intersection_for(states)
        )
        values = {**states, "intersection": intersection}
        for key, evidence in self._components.items():
            observed = self._effective(key, evidence, start)
            if (
                self._terminal_reason
                and self._terminal_elapsed is not None
                and start >= self._terminal_elapsed
            ):
                observed = ObservationEvidence("unknown", ("observer_terminated",))
            self._health[key].add(start, end, observed.classification, observed.reasons)
        for scope, item in values.items():
            self._durations[scope][item.classification] += end - start
        for scope, item in states.items():
            prior_state = self._active_missed.get(scope)
            continuing = (
                item.classification == "unknown"
                and prior_state is not None
                and prior_state[2] == round(start, 6)
                and prior_state[1] == item.reasons
            )
            if continuing and prior_state is not None:
                index = prior_state[0]
                if index >= 0:
                    self._missed[index]["end_elapsed_seconds"] = round(end, 6)
                self._active_missed[scope] = (index, item.reasons, round(end, 6))
            elif item.classification == "unknown":
                self._missed_count += 1
                if len(self._missed) < _MAX_MISSED_INTERVALS:
                    self._missed.append(
                        {
                            "scope": scope,
                            "start_elapsed_seconds": round(start, 6),
                            "end_elapsed_seconds": round(end, 6),
                            "reasons": list(item.reasons),
                        }
                    )
                    self._active_missed[scope] = (
                        len(self._missed) - 1,
                        item.reasons,
                        round(end, 6),
                    )
                else:
                    self._active_missed[scope] = (-1, item.reasons, round(end, 6))
            else:
                self._active_missed.pop(scope, None)

    @staticmethod
    def _intersection_for(states: Mapping[str, ObservationEvidence]) -> ObservationEvidence:
        facts = tuple(states.values())
        refused = tuple(
            reason for item in facts if item.classification == "refused" for reason in item.reasons
        )
        if refused:
            return ObservationEvidence("refused", tuple(dict.fromkeys(refused))[:_MAX_REASONS])
        if any(item.classification == "unknown" for item in facts):
            return ObservationEvidence("unknown", ("scope_evidence_unknown",))
        return ObservationEvidence("ready")

    def _advance(self, elapsed: float) -> None:
        target = min(float(self.duration_seconds), max(self._cursor, elapsed))
        while self._cursor < target:
            boundary = min(target, self._next_checkpoint)
            if self._cursor < self._valid_until < boundary:
                boundary = self._valid_until
            for expiry in self._expiries.values():
                if self._cursor < expiry < boundary:
                    boundary = expiry
            states = {
                key: self._effective(key, item, self._cursor) for key, item in self._states.items()
            }
            self._add_interval(self._cursor, boundary, states)
            self._cursor = boundary
            if self._cursor >= self._next_checkpoint:
                while self._cursor >= self._next_checkpoint:
                    self._checkpoint_count += 1
                    snapshot = self._payload(state="checkpoint", elapsed=self._cursor)
                    if self._cursor == 3600:
                        self._first_hour_checkpoint = snapshot["readiness"]  # type: ignore[assignment]
                        snapshot = self._payload(state="checkpoint", elapsed=self._cursor)
                    if self._cursor % 3600 == 0:
                        current = self._durations_payload()
                        delta = {
                            scope: {
                                kind: round(
                                    float(counts[kind]) - float(self._hourly_baseline[scope][kind]),
                                    6,
                                )
                                for kind in ("ready", "refused", "unknown")
                            }
                            for scope, counts in current.items()
                        }
                        self._hourly_deltas.append(
                            {
                                "hour": int(self._cursor // 3600),
                                "elapsed_from_seconds": int(self._cursor - 3600),
                                "elapsed_to_seconds": int(self._cursor),
                                "readiness": delta,
                            }
                        )
                        self._hourly_baseline = {
                            scope: dict(counts) for scope, counts in self._durations.items()
                        }
                        snapshot = self._payload(state="checkpoint", elapsed=self._cursor)
                    stamp = int(self._cursor)
                    self._atomic_write(
                        self.path.with_name(
                            f"{self.path.stem}.checkpoint-{stamp:05d}{self.path.suffix or '.json'}"
                        ),
                        snapshot,
                    )
                    self._next_checkpoint += self.checkpoint_seconds

    def _payload(self, *, state: str, elapsed: float) -> dict[str, object]:
        observed_at = self._wall_clock()
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            observed_at = self._started_wall + timedelta(seconds=elapsed)
        durations = self._durations_payload()
        required = float(self.duration_seconds)
        coverage_window = elapsed if state == "checkpoint" else required
        not_observed = required - elapsed if state == "terminal" else 0.0
        readiness: dict[str, object] = {}
        for scope, counts in durations.items():
            # Display rounding must never grant threshold credit.
            ready = self._durations[scope]["ready"]
            refused = float(counts["refused"])
            unknown = self._durations[scope]["unknown"]
            readiness[scope] = {
                **counts,
                "unknown_observed_seconds": round(max(0.0, unknown - not_observed), 6),
                "ready_percent_of_campaign": round(100 * ready / required, 6),
                "ready_percent_of_elapsed": round(100 * ready / elapsed, 6) if elapsed else 0.0,
                "known_coverage_percent": round(100 * (ready + refused) / coverage_window, 6),
                "passes_threshold": (
                    state == "terminal"
                    and elapsed >= self.duration_seconds
                    and unknown == 0
                    and 100 * ready / required >= self.readiness_threshold_percent
                    and not self._write_failures
                ),
                "passes_first_hour_checkpoint": (
                    elapsed == 3600
                    and unknown == 0
                    and 100 * ready / 3600 >= self.readiness_threshold_percent
                    and not self._write_failures
                ),
            }
        current = {key: self._effective(key, item, elapsed) for key, item in self._states.items()}
        expiry = self._valid_until_utc
        if state == "terminal":
            expiry = min(expiry, self._started_wall + timedelta(seconds=elapsed), observed_at)
        return {
            **self._identity,
            "schema_version": self._schema_version,
            "valid_until_utc": expiry.astimezone(timezone.utc).isoformat(),
            "state": state,
            "started_at_utc": self._started_wall.isoformat(),
            "started_at_berlin": self._started_wall.astimezone(_BERLIN).isoformat(),
            "deadline_at_utc": self.deadline_at_utc.isoformat(),
            "deadline_at_berlin": self.deadline_at_utc.astimezone(_BERLIN).isoformat(),
            "observed_at_utc": observed_at.astimezone(timezone.utc).isoformat(),
            "observed_at_berlin": observed_at.astimezone(_BERLIN).isoformat(),
            "elapsed_seconds": round(elapsed, 3),
            "not_observed_seconds": round(not_observed, 6),
            "window_end_at_utc": (self._started_wall + timedelta(seconds=elapsed)).isoformat(),
            "window_end_at_berlin": (self._started_wall + timedelta(seconds=elapsed))
            .astimezone(_BERLIN)
            .isoformat(),
            "duration_seconds": self.duration_seconds,
            "checkpoint_seconds": self.checkpoint_seconds,
            "checkpoint_count": self._checkpoint_count,
            "checkpoints_expected": self.duration_seconds // self.checkpoint_seconds,
            "samples": self._samples,
            "last_sample_at_utc": self._last_sample_utc.isoformat()
            if self._last_sample_utc
            else None,
            "last_sample_at_berlin": self._last_sample_utc.astimezone(_BERLIN).isoformat()
            if self._last_sample_utc
            else None,
            "readiness": readiness,
            "first_hour_checkpoint": self._first_hour_checkpoint,
            "hourly_deltas": self._hourly_deltas,
            "missed_intervals": {
                "count": self._missed_count,
                "omitted": max(0, self._missed_count - len(self._missed)),
                "recent": self._missed[-32:],
            },
            "current_states": {key: item.classification for key, item in current.items()},
            "current_reasons": {key: list(item.reasons) for key, item in current.items()},
            "health": {key: stats.payload() for key, stats in self._health.items()},
            "metrics": dict(self._metrics),
            "terminal_reason": self._terminal_reason,
            "monitor_error": self._last_error,
            "replace_retries": self._replace_retries,
            "last_write_failure_site": self._write_failure_site,
            "superseded_live_publications": self._replaced_status,
            "peak_live_flush_ms": round(self._peak_flush_ms, 3),
            "write_failures": self._write_failures,
        }

    def _durations_payload(self) -> dict[str, dict[str, float]]:
        return {
            scope: {key: round(value, 6) for key, value in counts.items()}
            for scope, counts in self._durations.items()
        }

    def _write_heartbeat(self, elapsed: float) -> None:
        payload = self._payload(state="running", elapsed=elapsed)
        if not self._background_status:
            self._atomic_write(self.path, payload)
            return
        # The owner still scores every observation. Only one pending copy of
        # the live display is needed. Checkpoints never enter this queue.
        with self._status_wakeup:
            if self._writer is None:
                self._writer = threading.Thread(
                    target=self._publish_status, name="testnet-status", daemon=True
                )
                self._writer.start()
            if self._pending_status is not None:
                self._replaced_status += 1
            self._pending_status = deepcopy(payload)
            self._status_wakeup.notify()

    def _publish_status(self):
        while True:
            with self._status_wakeup:
                self._status_wakeup.wait_for(
                    lambda: self._closing_status or self._pending_status is not None
                )
                if self._closing_status:
                    return
                if self._pending_status is None:
                    continue
                payload, self._pending_status = self._pending_status, None
                started = time.monotonic()
                self._active_flush = started
            try:
                self._atomic_write(self.path, payload)
            except Exception as exc:
                self._last_error = type(exc).__name__
                self._write_failures += 1
            finally:
                self._peak_flush_ms = max(self._peak_flush_ms, (time.monotonic() - started) * 1000)
                self._active_flush = None

    def _drain_status(self):
        if self._writer is None:
            return True
        with self._status_wakeup:
            if self._closing_status:
                return not self._writer.is_alive()
            self._closing_status = True
            self._pending_status = None
            self._status_wakeup.notify()
        self._writer.join(timeout=4)
        if self._writer.is_alive():
            self._last_error = "status_writer_timeout"
            self._write_failures += 1
            return False
        return True

    @staticmethod
    def _safe_metrics(metrics: Mapping[str, object] | None) -> dict[str, object]:
        if metrics is None:
            return {}

        def copy(value: object, depth: int = 0) -> object:
            if depth > 5:
                raise ValueError("metrics exceed the bounded nesting depth")
            if value is None or isinstance(value, bool):
                return value
            if isinstance(value, str):
                if len(value) > 512:
                    raise ValueError("metric string exceeds its size limit")
                return value
            if isinstance(value, int):
                return value
            if isinstance(value, float):
                if not math.isfinite(value):
                    raise ValueError("metric numbers must be finite")
                return value
            if isinstance(value, Mapping):
                if len(value) > 128 or any(
                    not isinstance(key, str) or not key or len(key) > 64 for key in value
                ):
                    raise ValueError("metric object exceeds its key bounds")
                return {key: copy(item, depth + 1) for key, item in value.items()}
            if isinstance(value, (tuple, list)):
                if len(value) > 128:
                    raise ValueError("metric array exceeds its item bound")
                return [copy(item, depth + 1) for item in value]
            raise ValueError("metric contains an unsupported value")

        if len(metrics) > 128:
            raise ValueError("metrics exceed the bounded metric count")
        copied = copy(metrics)
        encoded = json.dumps(copied, allow_nan=False, sort_keys=True)
        if len(encoded.encode("utf-8")) > 32_768:
            raise ValueError("metrics exceed the bounded sample size")
        return copied  # type: ignore[return-value]

    def _atomic_write(self, destination: Path, payload: dict[str, object]) -> None:
        temporary: str | None = None
        operation = "prepare"
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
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
                operation = "serialize"
                json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
                handle.write("\n")
                handle.flush()
                operation = "sync"
                os.fsync(handle.fileno())
            operation = "replace"
            # Background publication can wait for a transient Windows reader
            # without delaying the runtime owner. Terminal drain remains bounded.
            retry_until = time.monotonic() + 3.0
            for attempt, retry_delay in enumerate((0.01, 0.02, 0.04, 0.08) + (0.1,) * 29):
                try:
                    os.replace(temporary, destination)
                except PermissionError as exc:
                    windows_status = (
                        self._background_status
                        and destination == self.path
                        and getattr(exc, "winerror", None) in (5, 32, 33)
                    )
                    if attempt >= 7 and (
                        not windows_status
                        or attempt == 32
                        or time.monotonic() + retry_delay > retry_until
                    ):
                        raise
                    # A Windows reader can briefly hold the existing status file.
                    self._replace_retries += 1
                    time.sleep(retry_delay)
                else:
                    temporary = None
                    break
        except (OSError, ValueError, TypeError) as error:
            self._write_failure_site = {
                "operation": operation,
                "winerror": getattr(error, "winerror", None),
            }
            self._last_error = type(error).__name__
            self._write_failures += 1
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass
