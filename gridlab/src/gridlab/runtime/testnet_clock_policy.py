"""Versioned quantitative clock policy for Binance Spot Testnet."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class TestnetClockPolicy:
    policy_version: str = "binance-spot-testnet-clock/v2"
    effective_bound_ms: Decimal = Decimal("800")
    max_measured_residual_ms: Decimal = Decimal("500")
    sample_count: int = 3
    max_sample_round_trip_ms: Decimal = Decimal("1000")
    max_sample_offset_spread_ms: Decimal = Decimal("500")
    max_absolute_offset_ms: Decimal = Decimal("5000")
    max_correction_uncertainty_ms: Decimal = Decimal("500")
    refresh_interval_seconds: Decimal = Decimal("60")
    max_sample_age_seconds: Decimal = Decimal("90")
    failed_refresh_retry_seconds: Decimal = Decimal("5")
    failed_validation_retry_seconds: Decimal = Decimal("0.5")
    consecutive_uncertainty_failures_for_refresh: int = 2
    max_wall_monotonic_disagreement_ms: Decimal = Decimal("100")

    def report(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "scope": "binance-spot-testnet",
            "effective_bound_ms": format(self.effective_bound_ms, "f"),
            "max_combined_uncertainty_ms": format(self.effective_bound_ms, "f"),
            "max_measured_residual_ms": format(self.max_measured_residual_ms, "f"),
            "calibration": {
                "sample_count": self.sample_count,
                "max_sample_round_trip_ms": format(self.max_sample_round_trip_ms, "f"),
                "max_sample_offset_spread_ms": format(self.max_sample_offset_spread_ms, "f"),
                "max_absolute_offset_ms": format(self.max_absolute_offset_ms, "f"),
                "max_correction_uncertainty_ms": format(self.max_correction_uncertainty_ms, "f"),
                "max_wall_monotonic_disagreement_ms": format(
                    self.max_wall_monotonic_disagreement_ms, "f"
                ),
            },
            "validation_max_round_trip_ms": format(self.max_sample_round_trip_ms, "f"),
            "refresh_interval_seconds": format(self.refresh_interval_seconds, "f"),
            "max_sample_age_seconds": format(self.max_sample_age_seconds, "f"),
            "failed_refresh_retry_seconds": format(self.failed_refresh_retry_seconds, "f"),
            "failed_validation_retry_seconds": format(self.failed_validation_retry_seconds, "f"),
            "consecutive_uncertainty_failures_for_refresh": self.consecutive_uncertainty_failures_for_refresh,
        }


@dataclass(frozen=True, slots=True)
class ClockPolicyEvaluation:
    accepted: bool
    reason_code: str | None
    measured_residual_ms: Decimal
    uncertainty_ms: Decimal
    combined_effective_bound_ms: Decimal
    policy: TestnetClockPolicy

    def report(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy.policy_version,
            "effective_bound_ms": format(self.policy.effective_bound_ms, "f"),
            "max_measured_residual_ms": format(self.policy.max_measured_residual_ms, "f"),
            "measured_residual_ms": format(self.measured_residual_ms, "f"),
            "uncertainty_ms": format(self.uncertainty_ms, "f"),
            "combined_effective_bound_ms": format(self.combined_effective_bound_ms, "f"),
            "accepted": self.accepted,
            "reason_code": self.reason_code,
        }


TESTNET_CLOCK_POLICY = TestnetClockPolicy()

SAMPLE_COUNT = TESTNET_CLOCK_POLICY.sample_count
MAX_SAMPLE_ROUND_TRIP_MS = TESTNET_CLOCK_POLICY.max_sample_round_trip_ms
MAX_SAMPLE_OFFSET_SPREAD_MS = TESTNET_CLOCK_POLICY.max_sample_offset_spread_ms
MAX_ABSOLUTE_OFFSET_MS = TESTNET_CLOCK_POLICY.max_absolute_offset_ms
MAX_CORRECTION_UNCERTAINTY_MS = TESTNET_CLOCK_POLICY.max_correction_uncertainty_ms
MAX_EFFECTIVE_OFFSET_MS = TESTNET_CLOCK_POLICY.effective_bound_ms
MAX_MEASURED_RESIDUAL_MS = TESTNET_CLOCK_POLICY.max_measured_residual_ms
REFRESH_INTERVAL_SECONDS = float(TESTNET_CLOCK_POLICY.refresh_interval_seconds)
MAX_SAMPLE_AGE_SECONDS = float(TESTNET_CLOCK_POLICY.max_sample_age_seconds)
FAILED_REFRESH_RETRY_SECONDS = float(TESTNET_CLOCK_POLICY.failed_refresh_retry_seconds)
FAILED_VALIDATION_RETRY_SECONDS = float(TESTNET_CLOCK_POLICY.failed_validation_retry_seconds)
CONSECUTIVE_UNCERTAINTY_FAILURES_FOR_REFRESH = (
    TESTNET_CLOCK_POLICY.consecutive_uncertainty_failures_for_refresh
)
MAX_WALL_MONOTONIC_DISAGREEMENT_MS = TESTNET_CLOCK_POLICY.max_wall_monotonic_disagreement_ms
CLOCK_UNCERTAINTY_REASON = "clock_combined_uncertainty_exceeded"


def evaluate_clock_policy(
    measured_residual_ms: Decimal,
    uncertainty_ms: Decimal,
    *,
    policy: TestnetClockPolicy = TESTNET_CLOCK_POLICY,
) -> ClockPolicyEvaluation:
    """Apply the independent residual ceiling and combined effective bound."""
    if not isinstance(policy, TestnetClockPolicy):
        raise TypeError("clock policy must be a TestnetClockPolicy")
    if any(
        not isinstance(value, Decimal) or not value.is_finite()
        for value in (measured_residual_ms, uncertainty_ms)
    ):
        raise TypeError("clock policy measurements must be finite Decimals")
    if uncertainty_ms < 0:
        raise ValueError("clock uncertainty cannot be negative")
    combined = abs(measured_residual_ms) + uncertainty_ms
    reason = None
    if abs(measured_residual_ms) > policy.max_measured_residual_ms:
        reason = "clock_corrected_residual_exceeded"
    elif uncertainty_ms > policy.effective_bound_ms:
        reason = CLOCK_UNCERTAINTY_REASON
    elif combined > policy.effective_bound_ms:
        reason = "clock_effective_bound_exceeded"
    return ClockPolicyEvaluation(
        accepted=reason is None,
        reason_code=reason,
        measured_residual_ms=measured_residual_ms,
        uncertainty_ms=uncertainty_ms,
        combined_effective_bound_ms=combined,
        policy=policy,
    )


__all__ = [
    "ClockPolicyEvaluation",
    "TESTNET_CLOCK_POLICY",
    "TestnetClockPolicy",
    "evaluate_clock_policy",
]
