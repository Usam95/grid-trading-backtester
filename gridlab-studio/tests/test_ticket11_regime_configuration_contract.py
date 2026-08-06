from __future__ import annotations

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from backend.app import app
from backend.schemas import (
    GridSpec,
    RegimeActionPolicySpec,
    RegimeConfigurationPresentation,
    RegimeGateSpec,
    RegimeIndicatorSpec,
    RegimeSpec,
)
from gridlab.config.models import GridConfig


def _regime_spec() -> RegimeSpec:
    return RegimeSpec(
        schema_version="regime-adaptation-config/v2",
        range_policy="atr",
        range_lookback_bars=100,
        range_atr_multiplier=2.5,
        spacing_atr_multiplier=1.5,
        indicators=RegimeIndicatorSpec(
            schema_version="regime-indicators/v2",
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
        gates=RegimeGateSpec(
            schema_version="regime-gates/v3",
            persistence_bars=4,
            minimum_epoch_age_bars=2,
            cooldown_bars=1,
            minimum_center_shift_atr=0.25,
            minimum_range_width_change_fraction=0.25,
        ),
        action_policy=RegimeActionPolicySpec(
            schema_version="regime-action-policy/v1",
            range_normal_allowed_actions=[
                "hold",
                "exposure_increasing_buy",
                "exposure_increasing_sell",
            ],
            range_high_volatility_allowed_actions=[
                "hold",
                "exposure_increasing_buy",
                "exposure_increasing_sell",
            ],
            trend_up_allowed_actions=["hold", "exposure_increasing_buy", "reduce_only_sell"],
            trend_down_allowed_actions=["hold", "reduce_only_sell"],
            uncertain_allowed_actions=["hold"],
        ),
    )


def test_regime_grid_spec_round_trips_to_grid_config() -> None:
    spec = GridSpec(
        levels=8,
        lower=90.0,
        upper=110.0,
        spacing="atr",
        direction="neutral",
        adaptation_mode="regime_aware",
        regime=_regime_spec(),
    )
    payload = spec.model_dump(exclude_none=True)
    config = GridConfig(**payload)

    assert isinstance(config, GridConfig)
    assert config.effective_adaptation_mode == "regime_aware"
    assert config.regime is not None
    assert config.regime.fingerprint.startswith("sha256:")


def test_legacy_payload_still_parses_and_matches_previous_grid_config() -> None:
    legacy_spec = GridSpec(
        levels=6,
        lower=80.0,
        upper=120.0,
        direction="long",
        adaptive=True,
        range_policy="rolling",
        lookback=20,
        atr_period=5,
        recenter_drift_frac=0.2,
    )
    parsed = GridConfig(**legacy_spec.model_dump(exclude_none=True))
    expected = GridConfig(
        levels=6,
        lower=80.0,
        upper=120.0,
        direction="long",
        adaptive=True,
        range_policy="rolling",
        lookback=20,
        atr_period=5,
        recenter_drift_frac=0.2,
    )

    assert parsed == expected
    assert parsed.effective_adaptation_mode == "legacy_price_drift"
    assert parsed.fingerprint == expected.fingerprint


def test_grid_spec_rejects_contradictory_adaptation_modes() -> None:
    with pytest.raises(ValidationError, match="cannot be combined with adaptive=True"):
        GridSpec(
            levels=8,
            lower=90.0,
            upper=110.0,
            adaptation_mode="regime_aware",
            adaptive=True,
            regime=_regime_spec(),
        )
    with pytest.raises(ValidationError, match="requires regime configuration"):
        GridSpec(
            levels=8,
            lower=90.0,
            upper=110.0,
            adaptation_mode="regime_aware",
        )
    with pytest.raises(ValidationError, match="cannot be combined with legacy adaptive fields"):
        GridSpec(
            levels=8,
            lower=90.0,
            upper=110.0,
            adaptation_mode="fixed",
            range_policy="rolling",
        )


def test_studio_configuration_exposes_effective_regime_defaults() -> None:
    with TestClient(app) as client:
        response = client.get("/api/studio/configuration")

    assert response.status_code == 200, response.text
    configuration = response.json()

    assert configuration["adaptation_modes"] == [
        "fixed",
        "legacy_price_drift",
        "regime_aware",
    ]
    assert isinstance(
        RegimeConfigurationPresentation.model_validate(configuration["regime_defaults"]),
        RegimeConfigurationPresentation,
    )
    assert configuration["regime_defaults"]["adaptation_mode"] == "regime_aware"
    assert configuration["regime_defaults"]["range_lookback_bars"] == 100
    assert (
        "exposure_increasing_buy"
        not in configuration["regime_defaults"]["action_policy"]["trend_down_allowed_actions"]
    )
    assert configuration["regime_defaults"]["action_policy"]["uncertain_allowed_actions"] == [
        "hold"
    ]
