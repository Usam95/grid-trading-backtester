from __future__ import annotations

from dataclasses import asdict
import os
from pathlib import Path
import subprocess
import sys

import pytest

from gridlab.config.models import GridConfig
from gridlab.config.regime import (
    ACTION_OPTIONS,
    RegimeActionPolicyConfig,
    RegimeAdaptationConfig,
    RegimeGateConfig,
    RegimeIndicatorConfig,
)


def _regime_config() -> RegimeAdaptationConfig:
    return RegimeAdaptationConfig(
        range_policy="atr",
        range_lookback_bars=100,
        range_atr_multiplier=2.5,
        spacing_atr_multiplier=1.5,
        indicators=RegimeIndicatorConfig(
            fast_ema_period=21,
            slow_ema_period=42,
            ema_slope_lookback=5,
            rsi_period=14,
            rsi_trend_up_threshold=60.0,
            rsi_trend_down_threshold=40.0,
            adx_period=14,
            adx_trend_enter_threshold=25.0,
            adx_trend_exit_threshold=20.0,
            atr_period=14,
            volatility_window=20,
            high_volatility_enter_percentile=0.8,
            high_volatility_exit_percentile=0.65,
            high_volatility_atr_pct_threshold=0.01,
        ),
        gates=RegimeGateConfig(
            persistence_bars=4,
            minimum_epoch_age_bars=2,
            cooldown_bars=1,
            minimum_center_shift_atr=0.25,
            minimum_range_width_change_fraction=0.25,
        ),
        action_policy=RegimeActionPolicyConfig(
            range_normal_allowed_actions=(
                "hold",
                "exposure_increasing_buy",
                "exposure_increasing_sell",
            ),
            range_high_volatility_allowed_actions=(
                "hold",
                "exposure_increasing_buy",
                "exposure_increasing_sell",
            ),
            trend_up_allowed_actions=("hold", "exposure_increasing_buy", "reduce_only_sell"),
            trend_down_allowed_actions=("hold", "reduce_only_sell"),
            uncertain_allowed_actions=("hold",),
        ),
    )


def test_regime_aware_grid_config_round_trips_cleanly() -> None:
    regime = _regime_config()
    config = GridConfig(
        levels=8,
        lower=90.0,
        upper=110.0,
        spacing="atr",
        direction="neutral",
        adaptation_mode="regime_aware",
        regime=regime,
    )
    round_tripped = GridConfig(**asdict(config))

    assert round_tripped == config
    assert config.effective_adaptation_mode == "regime_aware"
    assert config.fingerprint == round_tripped.fingerprint
    assert config.regime is not None
    assert config.regime.range_lookback_bars == 100
    assert config.regime.fingerprint.startswith("sha256:")


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"range_policy": "bogus"}, "range_policy"),
        ({"range_lookback_bars": 0}, "range_lookback_bars"),
        ({"range_lookback_bars": 1.5}, "range_lookback_bars"),
        ({"range_atr_multiplier": 0.0}, "range_atr_multiplier"),
        ({"spacing_atr_multiplier": 0.0}, "spacing_atr_multiplier"),
        ({"gates": {"minimum_center_shift_atr": 0.0}}, "minimum_center_shift_atr"),
        (
            {"gates": {"minimum_range_width_change_fraction": 0.0}},
            "minimum_range_width_change_fraction",
        ),
    ],
)
def test_regime_aware_nested_config_rejects_invalid_values(kwargs, expected) -> None:
    with pytest.raises(ValueError, match=expected):
        RegimeAdaptationConfig(**kwargs)


@pytest.mark.parametrize(
    "factory, expected",
    [
        (lambda: RegimeIndicatorConfig(fast_ema_period=21, slow_ema_period=21), "fast_ema_period"),
        (lambda: RegimeGateConfig(persistence_bars=0), "persistence_bars"),
        (lambda: RegimeActionPolicyConfig(trend_down_allowed_actions=()), "trend_down_allowed_actions"),
    ],
)
def test_regime_config_groups_validate_invalid_ranges(factory, expected) -> None:
    with pytest.raises(ValueError, match=expected):
        factory()


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        (
            {
                "adaptation_mode": "regime_aware",
                "adaptive": True,
                "regime": _regime_config(),
            },
            "cannot be combined with adaptive=True",
        ),
        (
            {
                "adaptation_mode": "legacy_price_drift",
                "adaptive": False,
            },
            "requires adaptive=True",
        ),
        (
            {
                "adaptation_mode": "fixed",
                "adaptive": True,
            },
            "cannot be combined with adaptive=True",
        ),
        (
            {
                "adaptation_mode": "regime_aware",
                "regime": _regime_config(),
                "range_policy": "rolling",
            },
            "cannot include legacy adaptive fields",
        ),
    ],
)
def test_grid_config_rejects_contradictory_adaptation_modes(kwargs, expected) -> None:
    with pytest.raises(ValueError, match=expected):
        GridConfig(levels=6, lower=80.0, upper=120.0, **kwargs)


def test_legacy_grid_config_payload_still_behaves_like_before() -> None:
    legacy = GridConfig(
        levels=6,
        lower=80.0,
        upper=120.0,
        direction="long",
        adaptive=True,
        lookback=20,
        atr_period=5,
        recenter_drift_frac=0.2,
    )
    round_tripped = GridConfig(**asdict(legacy))

    assert legacy.effective_adaptation_mode == "legacy_price_drift"
    assert legacy.regime is None
    assert round_tripped == legacy
    assert round_tripped.fingerprint == legacy.fingerprint


def test_configuration_fingerprint_is_deterministic_across_processes() -> None:
    config = GridConfig(
        levels=8,
        lower=90.0,
        upper=110.0,
        spacing="atr",
        direction="neutral",
        adaptation_mode="regime_aware",
        regime=_regime_config(),
    )
    script = """
from gridlab.config.models import GridConfig
from gridlab.config.regime import RegimeAdaptationConfig

config = GridConfig(
    levels=8,
    lower=90.0,
    upper=110.0,
    spacing="atr",
    direction="neutral",
    adaptation_mode="regime_aware",
    regime=RegimeAdaptationConfig(
        range_policy="atr",
        range_atr_multiplier=2.5,
        spacing_atr_multiplier=1.5,
    ),
)
print(config.fingerprint)
"""
    first = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": (
                str(Path(__file__).resolve().parents[1] / "src")
                + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
            ),
        },
    ).stdout.strip()
    second = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": (
                str(Path(__file__).resolve().parents[1] / "src")
                + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
            ),
        },
    ).stdout.strip()

    assert config.fingerprint.startswith("sha256:")
    assert first == second
    assert first != GridConfig(
        levels=8,
        lower=90.0,
        upper=110.0,
        spacing="atr",
        direction="neutral",
        adaptation_mode="regime_aware",
        regime=RegimeAdaptationConfig(range_policy="rolling"),
    ).fingerprint


def test_regime_action_policy_defaults_are_fail_closed() -> None:
    policy = RegimeActionPolicyConfig()

    assert "exposure_increasing_buy" not in policy.trend_down_allowed_actions
    assert policy.uncertain_allowed_actions == ("hold",)


def test_regime_action_policy_canonicalizes_order_and_duplicates() -> None:
    policy = RegimeActionPolicyConfig(
        uncertain_allowed_actions=(
            "exposure_increasing_buy",
            "hold",
            "hold",
        )
    )

    assert policy.uncertain_allowed_actions == (
        "hold",
        "exposure_increasing_buy",
    )
    assert tuple(option["key"] for option in ACTION_OPTIONS) == (
        "hold",
        "exposure_increasing_buy",
        "exposure_increasing_sell",
        "reduce_only_sell",
    )


def test_regime_action_policy_identity_is_order_robust_but_content_sensitive() -> None:
    first = RegimeAdaptationConfig(
        action_policy=RegimeActionPolicyConfig(
            uncertain_allowed_actions=("exposure_increasing_buy", "hold")
        )
    )
    reordered = RegimeAdaptationConfig(
        action_policy=RegimeActionPolicyConfig(
            uncertain_allowed_actions=("hold", "exposure_increasing_buy")
        )
    )
    reduced = RegimeAdaptationConfig(
        action_policy=RegimeActionPolicyConfig(uncertain_allowed_actions=("hold",))
    )

    assert first.action_policy.uncertain_allowed_actions == reordered.action_policy.uncertain_allowed_actions
    assert first.fingerprint == reordered.fingerprint
    assert first.fingerprint != reduced.fingerprint
