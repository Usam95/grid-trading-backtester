"""Canonical inputs shared by single-grid and multi-grid Testnet planning."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from gridlab.canonical._identity import content_identity
from gridlab.canonical.configuration import AdaptationPolicy
from gridlab.canonical.values import ExactDecimal


DEFAULT_TESTNET_GEOMETRY = ("0.025", "0.03", "0.03", "0.01")


@dataclass(frozen=True, slots=True)
class TestnetGridBootstrapPolicy:
    policy_id: str
    adaptation_policy: AdaptationPolicy
    maker_fee: ExactDecimal
    taker_fee: ExactDecimal
    stop_price_ratio: ExactDecimal
    lower_bound_ratio: ExactDecimal
    upper_bound_ratio: ExactDecimal

    def __post_init__(self) -> None:
        if not self.policy_id:
            raise ValueError("Testnet bootstrap policy requires an identity")
        for fee in (self.maker_fee, self.taker_fee):
            if fee.kind != "fee_rate" or fee.decimal < 0:
                raise ValueError("Testnet bootstrap fees require non-negative exact fee rates")
        ratios = (self.stop_price_ratio, self.lower_bound_ratio, self.upper_bound_ratio)
        if any(value.kind != "ratio" or value.decimal <= 0 for value in ratios):
            raise ValueError("Testnet bootstrap range coefficients require positive exact ratios")
        if not (
            self.stop_price_ratio.decimal
            < self.lower_bound_ratio.decimal
            < self.upper_bound_ratio.decimal
        ):
            raise ValueError("Testnet bootstrap range coefficients are not ordered")


def default_testnet_bootstrap_policy(
    geometry: tuple[str, str, str, str] = DEFAULT_TESTNET_GEOMETRY,
) -> TestnetGridBootstrapPolicy:
    """Resolve the current supported price-relative Testnet policy."""
    normal_width, high_width, max_width, upward_shift = geometry
    return TestnetGridBootstrapPolicy(
        policy_id=content_identity("binance-spot-testnet-bootstrap-policy/v1", geometry),
        adaptation_policy=AdaptationPolicy(
            schema_version="adaptation-policy/v1",
            observation_window=timedelta(minutes=5),
            maximum_observation_age=timedelta(minutes=5),
            trend_threshold=ExactDecimal.parse("0.005", kind="ratio"),
            high_volatility_threshold=ExactDecimal.parse("0.008", kind="ratio"),
            confirmation_count=2,
            hysteresis=ExactDecimal.parse("0.001", kind="ratio"),
            minimum_epoch_residence=timedelta(minutes=5),
            transition_cooldown=timedelta(minutes=2),
            transition_expiry=timedelta(minutes=5),
            maximum_transitions_per_day=2,
            normal_width=ExactDecimal.parse(normal_width, kind="ratio"),
            high_volatility_width=ExactDecimal.parse(high_width, kind="ratio"),
            maximum_width=ExactDecimal.parse(max_width, kind="ratio"),
            maximum_upward_shift=ExactDecimal.parse(upward_shift, kind="ratio"),
        ),
        maker_fee=ExactDecimal.parse("0.001", kind="fee_rate"),
        taker_fee=ExactDecimal.parse("0.001", kind="fee_rate"),
        stop_price_ratio=ExactDecimal.parse("0.75", kind="ratio"),
        lower_bound_ratio=ExactDecimal.parse("0.80", kind="ratio"),
        upper_bound_ratio=ExactDecimal.parse("1.20", kind="ratio"),
    )
