from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

import pytest

from gridlab.config.regime import RegimeIndicatorConfig
from gridlab.core.models import Candle
from gridlab.indicators.regime import (
    REGIME_CLASSIFIER_VERSION,
    classify_regime_snapshots,
    regime_warmup_bars,
)


def _candles_from_closes(
    closes: list[float],
    *,
    spread: float,
    volume: float = 1_000.0,
) -> list[Candle]:
    candles: list[Candle] = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    half_spread = spread / 2.0
    previous_close = closes[0]
    for index, close in enumerate(closes):
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=previous_close if index else close,
                high=close + half_spread,
                low=close - half_spread,
                close=close,
                volume=volume + index,
                index=index,
            )
        )
        previous_close = close
    return candles


def _trend_up_candles() -> list[Candle]:
    closes = [100.0 + (1.0 * index) for index in range(80)]
    return _candles_from_closes(closes, spread=0.2)


def _trend_down_candles() -> list[Candle]:
    closes = [180.0 - (1.0 * index) for index in range(80)]
    return _candles_from_closes(closes, spread=0.2)


def _trend_up_hysteresis_candles() -> list[Candle]:
    candles: list[Candle] = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    close = 100.0
    for index in range(60):
        close += 1.0
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=close - 0.2,
                high=close + 0.3,
                low=close - 0.3,
                close=close,
                volume=1_000.0 + index,
                index=index,
            )
        )
    for index in range(60, 120):
        if index % 2 == 0:
            close += 0.8
        else:
            close -= 0.8
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=close + 0.1,
                high=close + 0.5,
                low=close - 0.5,
                close=close,
                volume=1_000.0 + index,
                index=index,
            )
        )
    return candles


def _range_high_volatility_hysteresis_candles() -> list[Candle]:
    candles: list[Candle] = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(100):
        width = 0.2
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=100.0 + width / 2.0,
                low=100.0 - width / 2.0,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    for index in range(100, 140):
        width = 1.2
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=100.0 + width / 2.0,
                low=100.0 - width / 2.0,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    for index in range(140, 180):
        width = 0.8
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=100.0 + width / 2.0,
                low=100.0 - width / 2.0,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    return candles


def _range_normal_candles() -> list[Candle]:
    widths = [3.0 - 2.5 * (index / 89.0) for index in range(90)]
    candles = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, width in enumerate(widths):
        half = width / 2.0
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=100.0 + half,
                low=100.0 - half,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    return candles


def _range_high_volatility_candles() -> list[Candle]:
    widths = [0.3 + 4.5 * (index / 89.0) for index in range(90)]
    candles = []
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, width in enumerate(widths):
        half = width / 2.0
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=100.0 + half,
                low=100.0 - half,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    return candles


def _conflicting_candles() -> list[Candle]:
    closes = []
    close = 100.0
    for index in range(90):
        if index % 2 == 0:
            close += 1.5
        else:
            close -= 1.2
        closes.append(close)
    return _candles_from_closes(closes, spread=0.25)


def _missing_candles() -> list[Candle]:
    candles = _range_normal_candles()
    candles[-1] = Candle(
        timestamp=candles[-1].timestamp,
        open=candles[-1].open,
        high=candles[-1].high,
        low=candles[-1].low,
        close=float("nan"),
        volume=candles[-1].volume,
        index=candles[-1].index,
    )
    return candles


@pytest.mark.parametrize(
    "factory",
    [_trend_up_candles, _range_normal_candles, _conflicting_candles],
)
def test_regime_snapshots_are_no_lookahead(factory) -> None:
    config = RegimeIndicatorConfig()
    candles = factory()
    full = classify_regime_snapshots(candles, config)

    for index in range(len(candles)):
        truncated = classify_regime_snapshots(candles[: index + 1], config)
        assert truncated[-1] == full[index]


@pytest.mark.parametrize(
    "factory, expected_state",
    [
        (_trend_up_candles, "TREND_UP"),
        (_trend_down_candles, "TREND_DOWN"),
        (_range_normal_candles, "RANGE_NORMAL"),
        (_range_high_volatility_candles, "RANGE_HIGH_VOLATILITY"),
    ],
)
def test_clear_regime_fixtures_classify_as_expected(factory, expected_state) -> None:
    config = RegimeIndicatorConfig()
    snapshots = classify_regime_snapshots(factory(), config)
    final = snapshots[-1]

    assert final.state == expected_state
    assert final.warmup is False
    assert final.missing_values is False
    assert final.classifier_version == REGIME_CLASSIFIER_VERSION
    assert expected_state.lower().split("_")[0] in final.reason


def test_conflicting_indicators_return_uncertain() -> None:
    config = RegimeIndicatorConfig()
    final = classify_regime_snapshots(_conflicting_candles(), config)[-1]

    assert final.state == "UNCERTAIN"
    assert final.warmup is False
    assert final.missing_values is False
    assert "conflicting" in final.reason or "insufficient" in final.reason


def test_warmup_bars_remain_uncertain() -> None:
    config = RegimeIndicatorConfig()
    candles = _trend_up_candles()
    snapshots = classify_regime_snapshots(candles, config)
    warmup = regime_warmup_bars(config)

    assert warmup > 0
    assert all(snapshot.warmup for snapshot in snapshots[: warmup - 1])
    assert all(snapshot.state == "UNCERTAIN" for snapshot in snapshots[: warmup - 1])


def test_missing_indicator_data_fails_closed() -> None:
    config = RegimeIndicatorConfig()
    final = classify_regime_snapshots(_missing_candles(), config)[-1]

    assert final.state == "UNCERTAIN"
    assert final.missing_values is True
    assert "missing" in final.reason


def test_initial_invalid_candle_does_not_invent_indicator_history() -> None:
    config = RegimeIndicatorConfig()
    candles = _range_normal_candles()
    candles[0] = Candle(
        timestamp=candles[0].timestamp,
        open=candles[0].open,
        high=candles[0].high,
        low=candles[0].low,
        close=float("nan"),
        volume=candles[0].volume,
        index=candles[0].index,
    )

    first = classify_regime_snapshots(candles, config)[0]

    assert first.state == "UNCERTAIN"
    assert first.missing_values is True
    assert first.fast_ema is None
    assert first.rsi is None
    assert first.adx is None
    assert first.reason == "missing or non-finite candle values"


def test_zero_price_and_zero_range_remain_insufficient_without_nan() -> None:
    config = RegimeIndicatorConfig(
        fast_ema_period=2,
        slow_ema_period=3,
        ema_slope_lookback=1,
        rsi_period=2,
        adx_period=2,
        atr_period=2,
        volatility_window=2,
    )
    snapshots = classify_regime_snapshots(_candles_from_closes([0.0] * 8, spread=0.0), config)
    final = snapshots[-1]

    assert final.state == "UNCERTAIN"
    assert final.missing_values is False
    assert final.fast_ema == 0.0
    assert final.slow_ema == 0.0
    assert final.ema_relationship == "fast_below_slow"
    assert final.ema_slope is None
    assert final.atr == 0.0
    assert final.atr_pct is None
    assert final.volatility_percentile is None
    assert final.reason == "insufficient indicator history"


def test_finite_extreme_candle_values_fail_closed_when_derived_atr_overflows() -> None:
    config = RegimeIndicatorConfig(
        fast_ema_period=2,
        slow_ema_period=3,
        ema_slope_lookback=1,
        rsi_period=2,
        adx_period=2,
        atr_period=2,
        volatility_window=2,
    )
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    limit = float.fromhex("0x1.fffffffffffffp+1023")
    candles = [
        Candle(
            timestamp=start + timedelta(minutes=index),
            open=1e-308,
            high=limit,
            low=-limit,
            close=1e-308,
            volume=1_000.0 + index,
            index=index,
        )
        for index in range(4)
    ]

    final = classify_regime_snapshots(candles, config)[-1]

    assert final.atr is not None and not math.isfinite(final.atr)
    assert final.atr_pct is None
    assert final.volatility_percentile is None
    assert final.missing_values is True
    assert final.state == "UNCERTAIN"
    assert final.reason == "missing or non-finite indicator values"


def test_classifier_is_deterministic() -> None:
    config = RegimeIndicatorConfig()
    candles = _trend_up_candles()

    first = classify_regime_snapshots(candles, config)
    second = classify_regime_snapshots(candles, config)

    assert first == second


def test_trend_up_state_is_hysteretic_across_the_adx_band() -> None:
    config = RegimeIndicatorConfig()
    snapshots = classify_regime_snapshots(_trend_up_hysteresis_candles(), config)

    first_trend_up = next(index for index, snapshot in enumerate(snapshots) if snapshot.state == "TREND_UP")
    exit_index = next(index for index, snapshot in enumerate(snapshots[first_trend_up:], start=first_trend_up) if snapshot.state != "TREND_UP")

    in_band = snapshots[first_trend_up:exit_index]
    assert any(
        snapshot.adx is not None
        and config.adx_trend_exit_threshold <= snapshot.adx < config.adx_trend_enter_threshold
        for snapshot in in_band
    )
    assert all(snapshot.state == "TREND_UP" for snapshot in in_band)
    assert snapshots[100].adx is not None and snapshots[100].adx < config.adx_trend_enter_threshold
    assert snapshots[100].state == "TREND_UP"
    assert snapshots[exit_index].state != "TREND_UP"


def test_trend_up_exit_threshold_is_read_from_configuration() -> None:
    candles = _trend_up_hysteresis_candles()
    default_config = RegimeIndicatorConfig()
    tighter_exit_config = RegimeIndicatorConfig(adx_trend_exit_threshold=23.0)

    default_snapshots = classify_regime_snapshots(candles, default_config)
    tighter_snapshots = classify_regime_snapshots(candles, tighter_exit_config)
    first_trend_up = next(index for index, snapshot in enumerate(default_snapshots) if snapshot.state == "TREND_UP")

    default_exit_index = next(
        index
        for index, snapshot in enumerate(default_snapshots[first_trend_up:], start=first_trend_up)
        if snapshot.state != "TREND_UP"
    )
    tighter_exit_index = next(
        index
        for index, snapshot in enumerate(tighter_snapshots[first_trend_up:], start=first_trend_up)
        if snapshot.state != "TREND_UP"
    )

    assert tighter_exit_index < default_exit_index
    assert default_snapshots[100].state == "TREND_UP"
    assert tighter_snapshots[100].state != "TREND_UP"


def test_high_volatility_state_uses_enter_and_exit_percentiles() -> None:
    config = RegimeIndicatorConfig()
    snapshots = classify_regime_snapshots(_range_high_volatility_hysteresis_candles(), config)

    first_high_vol = next(index for index, snapshot in enumerate(snapshots) if snapshot.state == "RANGE_HIGH_VOLATILITY")
    exit_index = next(index for index, snapshot in enumerate(snapshots[first_high_vol:], start=first_high_vol) if snapshot.state != "RANGE_HIGH_VOLATILITY")

    in_band = snapshots[first_high_vol:exit_index]
    assert any(
        snapshot.volatility_percentile is not None
        and config.high_volatility_exit_percentile <= snapshot.volatility_percentile < config.high_volatility_enter_percentile
        for snapshot in in_band
    )
    assert all(snapshot.state == "RANGE_HIGH_VOLATILITY" for snapshot in in_band)
    assert snapshots[140].volatility_percentile is not None
    assert config.high_volatility_exit_percentile <= snapshots[140].volatility_percentile < config.high_volatility_enter_percentile
    assert snapshots[140].state == "RANGE_HIGH_VOLATILITY"
    assert snapshots[exit_index].state != "RANGE_HIGH_VOLATILITY"


def test_high_volatility_exit_threshold_is_read_from_configuration() -> None:
    candles = _range_high_volatility_hysteresis_candles()
    default_config = RegimeIndicatorConfig()
    tighter_exit_config = RegimeIndicatorConfig(high_volatility_exit_percentile=0.75)

    default_snapshots = classify_regime_snapshots(candles, default_config)
    tighter_snapshots = classify_regime_snapshots(candles, tighter_exit_config)
    first_high_vol = next(index for index, snapshot in enumerate(default_snapshots) if snapshot.state == "RANGE_HIGH_VOLATILITY")

    default_exit_index = next(
        index
        for index, snapshot in enumerate(default_snapshots[first_high_vol:], start=first_high_vol)
        if snapshot.state != "RANGE_HIGH_VOLATILITY"
    )
    tighter_exit_index = next(
        index
        for index, snapshot in enumerate(tighter_snapshots[first_high_vol:], start=first_high_vol)
        if snapshot.state != "RANGE_HIGH_VOLATILITY"
    )

    assert tighter_exit_index < default_exit_index
    assert default_snapshots[140].state == "RANGE_HIGH_VOLATILITY"
    assert tighter_snapshots[140].state != "RANGE_HIGH_VOLATILITY"


def test_regime_indicator_config_rejects_invalid_hysteresis_bounds() -> None:
    with pytest.raises(ValueError, match="adx_trend_exit_threshold"):
        RegimeIndicatorConfig(adx_trend_exit_threshold=25.0, adx_trend_enter_threshold=25.0)
    with pytest.raises(ValueError, match="high_volatility_exit_percentile"):
        RegimeIndicatorConfig(high_volatility_exit_percentile=0.8, high_volatility_enter_percentile=0.8)
    with pytest.raises(ValueError, match="fast_ema_period"):
        RegimeIndicatorConfig(fast_ema_period=21, slow_ema_period=21)
