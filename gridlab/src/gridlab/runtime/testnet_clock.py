"""Bounded Binance Spot Testnet clock discipline.

This module provides an application-local effective clock. It never changes the
operating-system clock and is intentionally imported only by Testnet runtime
composition code. Other environments can omit it and retain their own clock.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, Mapping, NoReturn, TypeGuard
from urllib.parse import urlsplit

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.clock_ports import ClockCalibration
from gridlab.runtime.testnet_clock_policy import (
    CLOCK_UNCERTAINTY_REASON,
    CONSECUTIVE_UNCERTAINTY_FAILURES_FOR_REFRESH as _CONSECUTIVE_UNCERTAINTY_FAILURES_FOR_REFRESH,
    FAILED_REFRESH_RETRY_SECONDS,
    FAILED_VALIDATION_RETRY_SECONDS,
    MAX_ABSOLUTE_OFFSET_MS,
    MAX_CORRECTION_UNCERTAINTY_MS,
    MAX_EFFECTIVE_OFFSET_MS,
    MAX_MEASURED_RESIDUAL_MS,
    MAX_SAMPLE_AGE_SECONDS,
    MAX_SAMPLE_OFFSET_SPREAD_MS,
    MAX_SAMPLE_ROUND_TRIP_MS,
    MAX_WALL_MONOTONIC_DISAGREEMENT_MS,
    REFRESH_INTERVAL_SECONDS,
    SAMPLE_COUNT,
    TESTNET_CLOCK_POLICY,
    evaluate_clock_policy,
)
from gridlab.runtime.testnet_rules import server_time_ms
from gridlab.runtime.testnet_transport import (
    TestnetReadRetryPolicy,
    TestnetRestTransport,
    TestnetTransportError,
    request_safe_get,
)

if TYPE_CHECKING:
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence


def _is_rest_evidence(response: object) -> TypeGuard[TestnetRestEvidence]:
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence

    return type(response) is TestnetRestEvidence


UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ALLOWED_TESTNET_HOSTS = {"testnet.binance.vision", "api1.testnet.binance.vision"}


class TestnetClockUnavailable(RuntimeError):
    """The Testnet server-time source cannot provide a bounded clock estimate."""


setattr(TestnetClockUnavailable, "__test__", False)


@dataclass(frozen=True, slots=True)
class TestnetClockSample:
    request_sent_at: DomainTime
    response_received_at: DomainTime
    request_started_monotonic: float
    response_received_monotonic: float
    server_time_ms: int
    round_trip_ms: Decimal
    server_minus_local_ms: Decimal
    wall_monotonic_disagreement_ms: Decimal
    evidence_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.request_sent_at, DomainTime) or not isinstance(
            self.response_received_at, DomainTime
        ):
            raise TypeError("Testnet clock sample requires typed local timestamps")
        if self.response_received_at.value < self.request_sent_at.value:
            raise ValueError("Testnet clock response precedes its request")
        if type(self.server_time_ms) is not int or self.server_time_ms <= 0:
            raise ValueError("Testnet server time must be a positive integer")
        if any(
            not isinstance(value, Decimal) or not value.is_finite()
            for value in (
                self.round_trip_ms,
                self.server_minus_local_ms,
                self.wall_monotonic_disagreement_ms,
            )
        ):
            raise TypeError("Testnet clock measurements must be finite Decimals")
        if self.round_trip_ms < 0 or self.wall_monotonic_disagreement_ms < 0:
            raise ValueError("Testnet clock timing measurements cannot be negative")
        if any(
            type(value) not in (int, float) or not math.isfinite(float(value))
            for value in (
                self.request_started_monotonic,
                self.response_received_monotonic,
            )
        ):
            raise ValueError("Testnet monotonic timestamps must be finite numbers")
        if self.response_received_monotonic < self.request_started_monotonic:
            raise ValueError("Testnet monotonic response precedes its request")
        if not self.evidence_id.startswith("sha256:"):
            raise ValueError("Testnet clock sample identity is required")

    @property
    def midpoint_monotonic(self) -> float:
        return (self.request_started_monotonic + self.response_received_monotonic) / 2.0


@dataclass(frozen=True, slots=True)
class TestnetClockCheck:
    healthy: bool
    residual_ms: Decimal
    uncertainty_ms: Decimal
    round_trip_ms: Decimal
    evidence_id: str
    reason: str | None


@dataclass(frozen=True, slots=True)
class _Calibration:
    selected_sample: TestnetClockSample
    sample_count: int
    sample_spread_ms: Decimal
    uncertainty_ms: Decimal
    completed_monotonic: float
    evidence_id: str
    timestamp_rejection_generation: int


def _epoch_microseconds(value: datetime) -> int:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise TypeError("clock timestamps must be timezone-aware datetimes")
    delta = value.astimezone(UTC) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _domain_time_from_epoch_microseconds(value: int) -> DomainTime:
    seconds, microseconds = divmod(value, 1_000_000)
    return DomainTime(
        datetime.fromtimestamp(seconds, tz=UTC) + timedelta(microseconds=microseconds)
    )


def _decimal_ms_from_seconds(value: float) -> Decimal:
    return Decimal(str(value)) * Decimal("1000")


def _ceil_ms(value: Decimal) -> Decimal:
    return value.to_integral_value(rounding=ROUND_CEILING)


class BinanceSpotTestnetClock(ClockCalibration):
    """Estimate and apply a bounded Testnet server-time offset in this process.

    ``now`` returns effective UTC derived from the accepted Binance server-time
    sample and monotonic elapsed time. Refresh and validation perform network I/O
    explicitly; ``now`` itself never performs I/O. The last estimate remains
    available for reads and cancellation after a failed refresh, while new order
    placement requires a fresh, successful validation.
    """

    def __init__(
        self,
        transport: TestnetRestTransport,
        *,
        local_clock: Callable[[], DomainTime],
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        retry_policy: TestnetReadRetryPolicy = TestnetReadRetryPolicy(),
        read_deadline: Callable[[], float | None] | None = None,
        read_observer: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        base_url = getattr(transport, "base_url", None)
        parsed = urlsplit(base_url) if isinstance(base_url, str) else None
        if (
            parsed is None
            or parsed.scheme != "https"
            or (parsed.hostname or "").lower() not in _ALLOWED_TESTNET_HOSTS
        ):
            raise ValueError("Testnet clock requires the fixed Binance Spot Testnet REST host")
        if not callable(local_clock) or not callable(monotonic) or not callable(sleep):
            raise TypeError("Testnet clock dependencies must be callable")
        self._transport = transport
        self._local_clock = local_clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._retry_policy = retry_policy
        self._read_deadline = read_deadline
        self._read_observer = read_observer
        self._lock = threading.RLock()
        self._calibration: _Calibration | None = None
        self._last_check: TestnetClockCheck | None = None
        self._refresh_error: str | None = None
        self._next_refresh_monotonic = 0.0
        self._retry_at_monotonic = 0.0
        self._consecutive_uncertainty_failures = 0
        self._timestamp_rejection_generation = 0
        self._check_monotonic_by_id: dict[str, float] = {}

    def now(self) -> DomainTime:
        """Return effective Testnet UTC using the last sample and monotonic time."""
        with self._lock:
            calibration = self._calibration
        if calibration is None:
            # Keep authenticated reads and cancellation attempts possible when
            # calibration is unavailable. Placement remains fail-closed because
            # require_placement_ready requires a validated calibration.
            return self._local_clock()
        elapsed = self._monotonic() - calibration.selected_sample.midpoint_monotonic
        if not math.isfinite(elapsed) or elapsed < 0:
            return self._local_clock()
        elapsed_us = int((Decimal(str(elapsed)) * Decimal("1000000")).to_integral_value())
        server_us = calibration.selected_sample.server_time_ms * 1000
        return _domain_time_from_epoch_microseconds(server_us + elapsed_us)

    def synchronize(self) -> _Calibration:
        """Collect a bounded sample set and install its lowest-latency estimate."""
        calibration = self._prepare_calibration()
        self._install_calibration(calibration)
        return calibration

    def renew(self) -> tuple[DomainTime, object, TestnetClockCheck]:
        """Check a candidate independently before replacing the current clock mapping."""
        from gridlab.runtime.testnet_private_api import TestnetRestEvidence

        calibration = self._prepare_calibration()
        sent = self._candidate_time(calibration)
        try:
            response = request_safe_get(
                self._transport,
                "/api/v3/time",
                policy=self._retry_policy,
                monotonic=self._monotonic,
                sleep=self._sleep,
                read_deadline=self._read_deadline,
                read_observer=self._read_observer,
            )
        except TestnetTransportError:
            self._reject_calibration("clock_renewal_validation_transport_failed")
        evidence = TestnetRestEvidence(
            "GET",
            "/api/v3/time",
            response.json_body,
            response.raw,
            self._candidate_time(calibration),
            response.status_code,
        )
        check = self._evaluate_check(evidence, sent, calibration=calibration, refresh_error=None)
        self._install_calibration(calibration, check=check)
        return sent, evidence, check

    def _candidate_time(self, calibration: _Calibration) -> DomainTime:
        value_ms = self._server_time_at(calibration, self._monotonic())
        return _domain_time_from_epoch_microseconds(int((value_ms * 1000).to_integral_value()))

    def _prepare_calibration(self) -> _Calibration:
        with self._lock:
            timestamp_rejection_generation = self._timestamp_rejection_generation
        sample_deadline = self._monotonic() + self._retry_policy.total_deadline_seconds

        def shared_deadline() -> float:
            external = self._read_deadline() if self._read_deadline is not None else None
            return min(sample_deadline, external) if external is not None else sample_deadline

        samples: list[TestnetClockSample] = []
        failures: list[str] = []
        for _ in range(SAMPLE_COUNT):
            if self._monotonic() >= shared_deadline():
                failures.append("read_deadline_exhausted")
                break
            try:
                sample = self._sample(read_deadline=shared_deadline)
            except Exception as exc:
                failures.append(type(exc).__name__)
                continue
            if (
                sample.round_trip_ms <= MAX_SAMPLE_ROUND_TRIP_MS
                and abs(sample.server_minus_local_ms) <= MAX_ABSOLUTE_OFFSET_MS
                and sample.wall_monotonic_disagreement_ms <= MAX_WALL_MONOTONIC_DISAGREEMENT_MS
            ):
                samples.append(sample)
            else:
                failures.append("sample_outside_quality_bounds")

        if len(samples) < 2:
            return self._reject_calibration(
                "fewer_than_two_usable_server_time_samples"
                + (":" + ",".join(failures) if failures else "")
            )
        offsets = [sample.server_minus_local_ms for sample in samples]
        spread = max(offsets) - min(offsets)
        if spread > MAX_SAMPLE_OFFSET_SPREAD_MS:
            return self._reject_calibration("server_time_sample_offsets_disagree")

        selected = min(samples, key=lambda sample: (sample.round_trip_ms, sample.evidence_id))
        uncertainty = _ceil_ms(
            selected.round_trip_ms / Decimal("2")
            + spread / Decimal("2")
            + selected.wall_monotonic_disagreement_ms
            + Decimal("1")
        )
        if uncertainty > MAX_CORRECTION_UNCERTAINTY_MS:
            return self._reject_calibration("clock_calibration_uncertainty_exceeded")

        completed = self._monotonic()
        evidence_id = content_identity(
            "binance-spot-testnet-clock-calibration/v1",
            {
                "selected_sample": selected.evidence_id,
                "sample_ids": tuple(sample.evidence_id for sample in samples),
                "sample_count": len(samples),
                "sample_spread_ms": format(spread, "f"),
                "uncertainty_ms": format(uncertainty, "f"),
            },
        )
        calibration = _Calibration(
            selected_sample=selected,
            sample_count=len(samples),
            sample_spread_ms=spread,
            uncertainty_ms=uncertainty,
            completed_monotonic=completed,
            evidence_id=evidence_id,
            timestamp_rejection_generation=timestamp_rejection_generation,
        )
        with self._lock:
            self._require_consistent_calibration(calibration)
        return calibration

    def _require_consistent_calibration(self, calibration: _Calibration) -> None:
        if calibration.timestamp_rejection_generation != self._timestamp_rejection_generation:
            raise TestnetClockUnavailable("clock_timestamp_rejected_during_calibration")
        prior = self._calibration
        if prior is not None:
            selected = calibration.selected_sample
            prior_now = self._server_time_at(prior, selected.midpoint_monotonic)
            measured_step_ms = Decimal(selected.server_time_ms) - prior_now
            allowed_step = prior.uncertainty_ms + calibration.uncertainty_ms + Decimal("100")
            if abs(measured_step_ms) > allowed_step:
                self._reject_calibration("server_time_recalibration_step_exceeds_uncertainty")

    def _install_calibration(
        self,
        calibration: _Calibration,
        *,
        check: TestnetClockCheck | None = None,
    ) -> None:
        with self._lock:
            self._require_consistent_calibration(calibration)
            self._calibration = calibration
            self._refresh_error = None
            self._next_refresh_monotonic = (
                calibration.completed_monotonic + REFRESH_INTERVAL_SECONDS
            )
            self._retry_at_monotonic = 0.0
            self._consecutive_uncertainty_failures = 0
            self._last_check = None
            if check is not None:
                self._publish_check(check)

    def refresh_if_due(self) -> bool:
        """Refresh explicitly when due; failures invalidate placement readiness."""
        if not self.refresh_due:
            return False
        try:
            self.synchronize()
        except TestnetClockUnavailable:
            return False
        return True

    def observe(self, response: object, *, request_started_at: DomainTime) -> TestnetClockCheck:
        """Validate an independent `/api/v3/time` observation against this estimate."""
        with self._lock:
            check = self._evaluate_check(
                response,
                request_started_at,
                calibration=self._calibration,
                refresh_error=self._refresh_error,
            )
            self._publish_check(check)
            return check

    def record_timestamp_rejection(self) -> None:
        """Fail closed after Binance rejects a signed timestamp; recovery recalibrates."""
        with self._lock:
            self._timestamp_rejection_generation += 1
            self._refresh_error = "clock_timestamp_rejected"
            self._last_check = None
            self._retry_at_monotonic = self._monotonic() + FAILED_REFRESH_RETRY_SECONDS

    def _evaluate_check(
        self,
        response: object,
        request_started_at: DomainTime,
        *,
        calibration: _Calibration | None,
        refresh_error: str | None,
    ) -> TestnetClockCheck:
        if not isinstance(request_started_at, DomainTime):
            raise TypeError("Testnet clock validation requires a typed request timestamp")
        if not _is_rest_evidence(response):
            raise TypeError("Testnet clock validation requires typed REST evidence")
        make_check = partial(
            self._make_check,
            calibration=calibration,
            response=response,
            request_started_at=request_started_at,
        )
        if (
            response.method != "GET"
            or response.path != "/api/v3/time"
            or response.status_code != 200
            or not isinstance(response.body, Mapping)
        ):
            return make_check(
                healthy=False,
                residual_ms=Decimal("0"),
                uncertainty_ms=Decimal("0"),
                round_trip_ms=Decimal("0"),
                reason="server_time_observation_invalid",
            )
        try:
            server_ms = server_time_ms(response.body)
        except (TypeError, ValueError):
            return make_check(
                healthy=False,
                residual_ms=Decimal("0"),
                uncertainty_ms=Decimal("0"),
                round_trip_ms=Decimal("0"),
                reason="server_time_observation_malformed",
            )
        round_trip = response.received_at.value - request_started_at.value
        if round_trip < timedelta(0):
            return make_check(
                healthy=False,
                residual_ms=Decimal("0"),
                uncertainty_ms=Decimal("0"),
                round_trip_ms=Decimal("0"),
                reason="server_time_observation_preceded_request",
            )
        round_trip_ms = Decimal(
            _epoch_microseconds(response.received_at.value)
            - _epoch_microseconds(request_started_at.value)
        ) / Decimal("1000")
        midpoint_us = (
            _epoch_microseconds(request_started_at.value)
            + _epoch_microseconds(response.received_at.value)
        ) / Decimal("2")
        residual_ms = Decimal(server_ms) - midpoint_us / Decimal("1000")

        sample_age = (
            self._monotonic() - calibration.completed_monotonic
            if calibration is not None
            else float("inf")
        )
        current_uncertainty = _ceil_ms(round_trip_ms / Decimal("2"))
        uncertainty = (
            calibration.uncertainty_ms + current_uncertainty
            if calibration is not None
            else Decimal("0")
        )
        reason = None
        if calibration is None:
            reason = "clock_not_synchronized"
        elif refresh_error is not None:
            reason = "clock_refresh_failed"
        elif not math.isfinite(sample_age) or sample_age < 0 or sample_age > MAX_SAMPLE_AGE_SECONDS:
            reason = "clock_calibration_stale"
        elif round_trip_ms > MAX_SAMPLE_ROUND_TRIP_MS:
            reason = "clock_round_trip_exceeded"
        else:
            reason = evaluate_clock_policy(residual_ms, uncertainty).reason_code
        return make_check(
            healthy=reason is None,
            residual_ms=residual_ms,
            uncertainty_ms=uncertainty,
            round_trip_ms=round_trip_ms,
            reason=reason,
        )

    def require_placement_ready(self) -> None:
        if not self.placement_ready:
            report = self.report()
            raise TestnetClockUnavailable(
                "Testnet order placement requires fresh validated clock evidence"
                + (f": {report['reason']}" if report.get("reason") else "")
            )

    @property
    def placement_ready(self) -> bool:
        with self._lock:
            now = self._monotonic()
            calibration = self._calibration
            check = self._last_check
            error = self._refresh_error
            return (
                calibration is not None
                and check is not None
                and check.healthy
                and error is None
                and 0 <= now - calibration.completed_monotonic <= MAX_SAMPLE_AGE_SECONDS
                and 0 <= now - self._check_monotonic(check.evidence_id) <= MAX_SAMPLE_AGE_SECONDS
            )

    @property
    def refresh_due(self) -> bool:
        now = self._monotonic()
        with self._lock:
            calibration = self._calibration
            return (
                calibration is None
                or self._refresh_error is not None
                or now >= self._next_refresh_monotonic
                or (
                    self._consecutive_uncertainty_failures
                    >= _CONSECUTIVE_UNCERTAINTY_FAILURES_FOR_REFRESH
                    and now - calibration.completed_monotonic >= FAILED_REFRESH_RETRY_SECONDS
                )
            ) and now >= self._retry_at_monotonic

    @property
    def early_recalibration_due(self) -> bool:
        """Whether repeated policy failures trigger early calibration refresh."""
        now = self._monotonic()
        with self._lock:
            calibration = self._calibration
            return (
                calibration is not None
                and self._refresh_error is None
                and now >= self._retry_at_monotonic
                and now - calibration.completed_monotonic >= FAILED_REFRESH_RETRY_SECONDS
                and now < self._next_refresh_monotonic
                and self._consecutive_uncertainty_failures
                >= _CONSECUTIVE_UNCERTAINTY_FAILURES_FOR_REFRESH
            )

    @property
    def validation_retry_due(self) -> bool:
        """A low-quality observation needs a new check, independent of calibration."""
        now = self._monotonic()
        with self._lock:
            calibration = self._calibration
            check = self._last_check
            return (
                calibration is not None
                and self._refresh_error is None
                and 0 <= now - calibration.completed_monotonic <= MAX_SAMPLE_AGE_SECONDS
                and check is not None
                and not check.healthy
                and now - self._check_monotonic(check.evidence_id)
                >= FAILED_VALIDATION_RETRY_SECONDS
            )

    def report(self) -> dict[str, Any]:
        with self._lock:
            now = self._monotonic()
            calibration = self._calibration
            check = self._last_check
            error = self._refresh_error
            check_age = None if check is None else now - self._check_monotonic(check.evidence_id)
        if calibration is None:
            return {
                "source": "binance-spot-testnet-server-time",
                "clock_policy": TESTNET_CLOCK_POLICY.report(),
                "early_recalibration_due": self.early_recalibration_due,
                "healthy": False,
                "placement_ready": False,
                "reason": error or "clock_not_synchronized",
                "validation_reason": check.reason if check is not None else None,
                "raw_local_clock_deviation_ms": None,
                "applied_correction_ms": None,
                "calibration_quality": {
                    "healthy": False,
                    "sample_count": 0,
                    "sample_round_trip_ms": None,
                    "sample_spread_ms": None,
                    "uncertainty_ms": None,
                    "sample_age_seconds": None,
                    "validation_round_trip_ms": None,
                    "validation_uncertainty_ms": None,
                    "validation_age_seconds": None,
                },
            }
        sample = calibration.selected_sample
        age_seconds = now - calibration.completed_monotonic
        healthy = (
            error is None
            and check is not None
            and check.healthy
            and 0 <= age_seconds <= MAX_SAMPLE_AGE_SECONDS
            and check_age is not None
            and 0 <= check_age <= MAX_SAMPLE_AGE_SECONDS
        )
        reason = error
        if reason is None:
            if (
                not math.isfinite(age_seconds)
                or age_seconds < 0
                or age_seconds > MAX_SAMPLE_AGE_SECONDS
            ):
                reason = "clock_calibration_stale"
            elif check is None:
                reason = "clock_not_validated"
            elif (
                check_age is None
                or not math.isfinite(check_age)
                or check_age < 0
                or check_age > MAX_SAMPLE_AGE_SECONDS
            ):
                reason = "clock_validation_stale"
            elif not check.healthy:
                reason = check.reason or "clock_validation_unhealthy"
        raw_local_deviation_ms = self._measure_raw_local_deviation_ms(calibration)
        applied_correction_ms = (
            -raw_local_deviation_ms if raw_local_deviation_ms is not None else None
        )
        sample_age_report = round(age_seconds, 3) if math.isfinite(age_seconds) else None
        check_age_report = (
            round(check_age, 3) if check_age is not None and math.isfinite(check_age) else None
        )
        return {
            "source": "binance-spot-testnet-server-time",
            "clock_policy": TESTNET_CLOCK_POLICY.report(),
            "early_recalibration_due": self.early_recalibration_due,
            "healthy": healthy,
            "placement_ready": self.placement_ready,
            "reason": reason,
            "validation_reason": check.reason if check is not None else None,
            "raw_local_clock_deviation_ms": (
                format(raw_local_deviation_ms, "f") if raw_local_deviation_ms is not None else None
            ),
            "applied_correction_ms": (
                format(applied_correction_ms, "f") if applied_correction_ms is not None else None
            ),
            "calibration_quality": {
                "healthy": healthy,
                "sample_count": calibration.sample_count,
                "sample_round_trip_ms": format(sample.round_trip_ms, "f"),
                "sample_spread_ms": format(calibration.sample_spread_ms, "f"),
                "uncertainty_ms": format(calibration.uncertainty_ms, "f"),
                "sample_age_seconds": sample_age_report,
                "validation_round_trip_ms": (
                    format(check.round_trip_ms, "f") if check is not None else None
                ),
                "validation_uncertainty_ms": (
                    format(check.uncertainty_ms, "f") if check is not None else None
                ),
                "validation_age_seconds": check_age_report,
            },
            "server_minus_host_offset_ms": (
                format(applied_correction_ms, "f") if applied_correction_ms is not None else None
            ),
            "local_clock_ahead_by_ms": (
                format(raw_local_deviation_ms, "f") if raw_local_deviation_ms is not None else None
            ),
            "sample_server_minus_host_offset_ms": format(sample.server_minus_local_ms, "f"),
            "corrected_residual_ms": (
                format(check.residual_ms, "f") if check is not None else None
            ),
            "uncertainty_ms": format(calibration.uncertainty_ms, "f"),
            "validation_uncertainty_ms": (
                format(check.uncertainty_ms, "f") if check is not None else None
            ),
            "sample_round_trip_ms": format(sample.round_trip_ms, "f"),
            "sample_count": calibration.sample_count,
            "sample_spread_ms": format(calibration.sample_spread_ms, "f"),
            "sample_wall_monotonic_disagreement_ms": format(
                sample.wall_monotonic_disagreement_ms, "f"
            ),
            "sample_age_seconds": sample_age_report,
            "validation_round_trip_ms": (
                format(check.round_trip_ms, "f") if check is not None else None
            ),
            "validation_age_seconds": check_age_report,
            "refresh_interval_seconds": REFRESH_INTERVAL_SECONDS,
            "maximum_sample_age_seconds": MAX_SAMPLE_AGE_SECONDS,
            "calibration_evidence_id": calibration.evidence_id,
            "validation_evidence_id": check.evidence_id if check is not None else None,
        }

    def _sample(
        self,
        *,
        read_deadline: Callable[[], float | None] | None = None,
    ) -> TestnetClockSample:
        sent_at = self._local_clock()
        sent_monotonic = self._monotonic()
        response = request_safe_get(
            self._transport,
            "/api/v3/time",
            policy=self._retry_policy,
            monotonic=self._monotonic,
            sleep=self._sleep,
            read_deadline=read_deadline or self._read_deadline,
            read_observer=self._read_observer,
        )
        received_monotonic = self._monotonic()
        received_at = self._local_clock()
        if not 200 <= response.status_code < 300 or not isinstance(response.json_body, Mapping):
            raise TestnetClockUnavailable("Binance Spot Testnet server-time read was unsuccessful")
        if not math.isfinite(sent_monotonic) or not math.isfinite(received_monotonic):
            raise TestnetClockUnavailable("Testnet clock monotonic sample is invalid")
        monotonic_elapsed = received_monotonic - sent_monotonic
        wall_elapsed_ms = Decimal(
            _epoch_microseconds(received_at.value) - _epoch_microseconds(sent_at.value)
        ) / Decimal("1000")
        round_trip_ms = _decimal_ms_from_seconds(monotonic_elapsed)
        if monotonic_elapsed < 0 or wall_elapsed_ms < 0:
            raise TestnetClockUnavailable("Testnet clock moved backward during sampling")
        disagreement = abs(wall_elapsed_ms - round_trip_ms)
        server_ms = server_time_ms(response.json_body)
        midpoint_local_us = (
            _epoch_microseconds(sent_at.value) + _epoch_microseconds(received_at.value)
        ) / Decimal("2")
        offset_ms = Decimal(server_ms * 1000) / Decimal("1000") - midpoint_local_us / Decimal(
            "1000"
        )
        raw_hash = hashlib.sha256(response.raw.encode("utf-8")).hexdigest()
        evidence_id = content_identity(
            "binance-spot-testnet-clock-sample/v1",
            {
                "request_sent_at": sent_at,
                "response_received_at": received_at,
                "server_time_ms": server_ms,
                "round_trip_ms": format(round_trip_ms, "f"),
                "server_minus_local_ms": format(offset_ms, "f"),
                "wall_monotonic_disagreement_ms": format(disagreement, "f"),
                "response_sha256": "sha256:" + raw_hash,
            },
        )
        return TestnetClockSample(
            request_sent_at=sent_at,
            response_received_at=received_at,
            request_started_monotonic=sent_monotonic,
            response_received_monotonic=received_monotonic,
            server_time_ms=server_ms,
            round_trip_ms=round_trip_ms,
            server_minus_local_ms=offset_ms,
            wall_monotonic_disagreement_ms=disagreement,
            evidence_id=evidence_id,
        )

    def _make_check(
        self,
        *,
        healthy: bool,
        residual_ms: Decimal,
        uncertainty_ms: Decimal,
        round_trip_ms: Decimal,
        response: object,
        request_started_at: DomainTime,
        reason: str | None,
        calibration: _Calibration | None,
    ) -> TestnetClockCheck:
        response_identity = (
            hashlib.sha256(response.raw_payload.encode("utf-8")).hexdigest()
            if _is_rest_evidence(response)
            else "invalid"
        )
        evidence_id = content_identity(
            "binance-spot-testnet-clock-check/v1",
            {
                "calibration_id": calibration.evidence_id if calibration is not None else None,
                "request_started_at": request_started_at,
                "response_received_at": getattr(response, "received_at", None),
                "response_sha256": "sha256:" + response_identity,
                "residual_ms": format(residual_ms, "f"),
                "uncertainty_ms": format(uncertainty_ms, "f"),
                "round_trip_ms": format(round_trip_ms, "f"),
                "healthy": healthy,
                "reason": reason,
            },
        )
        return TestnetClockCheck(
            healthy=healthy,
            residual_ms=residual_ms,
            uncertainty_ms=uncertainty_ms,
            round_trip_ms=round_trip_ms,
            evidence_id=evidence_id,
            reason=reason,
        )

    def _publish_check(self, check: TestnetClockCheck) -> None:
        self._last_check = check
        self._check_monotonic_by_id = {check.evidence_id: self._monotonic()}
        if check.reason == CLOCK_UNCERTAINTY_REASON:
            self._consecutive_uncertainty_failures += 1
        else:
            self._consecutive_uncertainty_failures = 0

    def _reject_calibration(self, reason: str) -> NoReturn:
        with self._lock:
            self._refresh_error = reason
            self._last_check = None
            self._retry_at_monotonic = self._monotonic() + FAILED_REFRESH_RETRY_SECONDS
        raise TestnetClockUnavailable(reason)

    def _check_monotonic(self, evidence_id: str) -> float:
        with self._lock:
            return self._check_monotonic_by_id.get(evidence_id, float("inf"))

    def _measure_raw_local_deviation_ms(
        self,
        calibration: _Calibration,
    ) -> Decimal | None:
        before = self._monotonic()
        local_time = self._local_clock()
        after = self._monotonic()
        if not math.isfinite(before) or not math.isfinite(after) or after < before:
            return None
        effective_time_ms = self._server_time_at(calibration, (before + after) / 2.0)
        local_time_ms = Decimal(_epoch_microseconds(local_time.value)) / Decimal("1000")
        return local_time_ms - effective_time_ms

    @staticmethod
    def _server_time_at(calibration: _Calibration, monotonic_at: float) -> Decimal:
        elapsed = Decimal(str(monotonic_at - calibration.selected_sample.midpoint_monotonic))
        return Decimal(calibration.selected_sample.server_time_ms) + elapsed * Decimal("1000")


__all__ = [
    "BinanceSpotTestnetClock",
    "MAX_ABSOLUTE_OFFSET_MS",
    "MAX_CORRECTION_UNCERTAINTY_MS",
    "MAX_EFFECTIVE_OFFSET_MS",
    "MAX_MEASURED_RESIDUAL_MS",
    "MAX_SAMPLE_AGE_SECONDS",
    "MAX_SAMPLE_OFFSET_SPREAD_MS",
    "MAX_SAMPLE_ROUND_TRIP_MS",
    "REFRESH_INTERVAL_SECONDS",
    "SAMPLE_COUNT",
    "TestnetClockCheck",
    "TestnetClockSample",
    "TestnetClockUnavailable",
]
