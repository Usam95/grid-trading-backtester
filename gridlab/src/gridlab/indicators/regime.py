"""Past-only regime indicator snapshots and execution classifier.

This module is intentionally separate from :mod:`gridlab.research.regime_classifiers`
so historical panel labeling and bar-by-bar execution classification remain
distinct contracts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Sequence, Literal, cast

from gridlab.config.regime import RegimeIndicatorConfig
from gridlab.core.models import Candle


REGIME_SNAPSHOT_SCHEMA_VERSION = "regime-indicator-snapshot/v1"
REGIME_CLASSIFIER_VERSION = "regime-indicator-classifier/v2"

RegimeState = Literal[
    "RANGE_NORMAL",
    "RANGE_HIGH_VOLATILITY",
    "TREND_UP",
    "TREND_DOWN",
    "UNCERTAIN",
]

_EMA_RELATION_FLAT_BAND = 0.01
_EMA_SLOPE_FLAT_BAND = 0.01
# These flat-band checks classify whether EMA evidence is directional or flat.
# They are separate from the trend/volatility hysteresis thresholds below.


@dataclass(frozen=True, slots=True)
class RegimeIndicatorSnapshot:
    schema_version: str
    classifier_version: str
    bar_index: int
    timestamp: datetime | None
    fast_ema: float | None
    slow_ema: float | None
    ema_relationship: str | None
    ema_slope: float | None
    rsi: float | None
    adx: float | None
    atr: float | None
    atr_pct: float | None
    volatility_percentile: float | None
    warmup: bool
    missing_values: bool
    state: RegimeState
    reason: str


def regime_warmup_bars(config: RegimeIndicatorConfig) -> int:
    return max(
        config.fast_ema_period,
        config.slow_ema_period,
        config.ema_slope_lookback + 1,
        config.rsi_period,
        config.adx_period,
        config.atr_period,
        config.volatility_window,
    )


def classify_regime_snapshots(
    candles: Sequence[Candle],
    config: RegimeIndicatorConfig,
) -> list[RegimeIndicatorSnapshot]:
    snapshots: list[RegimeIndicatorSnapshot] = []

    fast_alpha = 2.0 / (config.fast_ema_period + 1.0)
    slow_alpha = 2.0 / (config.slow_ema_period + 1.0)
    warmup_bars = regime_warmup_bars(config)

    fast_ema: float | None = None
    slow_ema: float | None = None
    fast_ema_history: list[float] = []

    avg_gain: float | None = None
    avg_loss: float | None = None

    atr_rma: float | None = None
    plus_dm_rma: float | None = None
    minus_dm_rma: float | None = None
    adx_rma: float | None = None

    volatility_history: list[float] = []
    prev_valid_close: float | None = None
    prev_valid_high: float | None = None
    prev_valid_low: float | None = None
    previous_state: RegimeState = "UNCERTAIN"

    for index, candle in enumerate(candles):
        valid = _candle_is_valid(candle)
        current_close = float(candle.close) if valid else None
        current_high = float(candle.high) if valid else None
        current_low = float(candle.low) if valid else None

        if (
            valid
            and current_close is not None
            and current_high is not None
            and current_low is not None
        ):
            fast_ema = _ema_update(fast_ema, current_close, fast_alpha)
            slow_ema = _ema_update(slow_ema, current_close, slow_alpha)
            if fast_ema is not None:
                fast_ema_history.append(fast_ema)

            if prev_valid_close is None:
                delta = 0.0
            else:
                delta = current_close - prev_valid_close
            gain = max(delta, 0.0)
            loss = max(-delta, 0.0)
            avg_gain = _rma_update(avg_gain, gain, config.rsi_period)
            avg_loss = _rma_update(avg_loss, loss, config.rsi_period)

            if prev_valid_close is None or prev_valid_high is None or prev_valid_low is None:
                true_range = current_high - current_low
                plus_dm = 0.0
                minus_dm = 0.0
            else:
                up_move = current_high - prev_valid_high
                down_move = prev_valid_low - current_low
                plus_dm = up_move if up_move > down_move and up_move > 0.0 else 0.0
                minus_dm = down_move if down_move > up_move and down_move > 0.0 else 0.0
                true_range = max(
                    current_high - current_low,
                    abs(current_high - prev_valid_close),
                    abs(current_low - prev_valid_close),
                )

            atr_rma = _rma_update(atr_rma, true_range, config.atr_period)
            plus_dm_rma = _rma_update(plus_dm_rma, plus_dm, config.adx_period)
            minus_dm_rma = _rma_update(minus_dm_rma, minus_dm, config.adx_period)

            if atr_rma is None or current_close == 0.0 or not math.isfinite(current_close):
                atr_pct = None
            else:
                atr_pct = atr_rma / abs(current_close)
                if not math.isfinite(atr_pct):
                    atr_pct = None

            if atr_pct is not None:
                volatility_history.append(atr_pct)
                window = volatility_history[-config.volatility_window :]
                volatility_percentile = _percentile_rank(window, atr_pct)
            else:
                volatility_percentile = None

            rsi_value = _rsi_value(avg_gain, avg_loss)
            adx_dx = _adx_value(atr_rma, plus_dm_rma, minus_dm_rma, adx_rma)
            if adx_dx is not None:
                adx_rma = _rma_update(adx_rma, adx_dx, config.adx_period)

            if fast_ema is not None and fast_ema_history:
                ema_slope = _ema_slope(fast_ema_history, config.ema_slope_lookback)
            else:
                ema_slope = None

            if fast_ema is None or slow_ema is None:
                ema_relationship = None
            else:
                ema_relationship = _ema_relationship(fast_ema, slow_ema)

            missing_values = not all(
                value is None or math.isfinite(value)
                for value in (
                    fast_ema,
                    slow_ema,
                    ema_slope,
                    rsi_value,
                    adx_rma,
                    atr_rma,
                    atr_pct,
                    volatility_percentile,
                )
            )

            warmup = index + 1 < warmup_bars
            state, reason = _classify_state(
                warmup=warmup,
                missing_values=missing_values,
                previous_state=previous_state,
                fast_ema=fast_ema,
                slow_ema=slow_ema,
                ema_relationship=ema_relationship,
                ema_slope=ema_slope,
                rsi=rsi_value,
                adx=adx_rma,
                atr=atr_rma,
                atr_pct=atr_pct,
                volatility_percentile=volatility_percentile,
                required_history=warmup_bars,
                observed_history=index + 1,
                config=config,
            )
            previous_state = state

            snapshots.append(
                RegimeIndicatorSnapshot(
                    schema_version=REGIME_SNAPSHOT_SCHEMA_VERSION,
                    classifier_version=REGIME_CLASSIFIER_VERSION,
                    bar_index=index,
                    timestamp=candle.timestamp,
                    fast_ema=fast_ema,
                    slow_ema=slow_ema,
                    ema_relationship=ema_relationship,
                    ema_slope=ema_slope,
                    rsi=rsi_value,
                    adx=adx_rma,
                    atr=atr_rma,
                    atr_pct=atr_pct,
                    volatility_percentile=volatility_percentile,
                    warmup=warmup,
                    missing_values=missing_values,
                    state=state,
                    reason=reason,
                )
            )

            prev_valid_close = current_close
            prev_valid_high = current_high
            prev_valid_low = current_low
            continue

        warmup = index + 1 < warmup_bars
        reason = "missing or non-finite candle values"
        snapshots.append(
            RegimeIndicatorSnapshot(
                schema_version=REGIME_SNAPSHOT_SCHEMA_VERSION,
                classifier_version=REGIME_CLASSIFIER_VERSION,
                bar_index=index,
                timestamp=candle.timestamp,
                fast_ema=fast_ema,
                slow_ema=slow_ema,
                ema_relationship=None,
                ema_slope=_ema_slope(fast_ema_history, config.ema_slope_lookback)
                if fast_ema_history
                else None,
                rsi=_rsi_value(avg_gain, avg_loss),
                adx=adx_rma,
                atr=atr_rma,
                atr_pct=None,
                volatility_percentile=None,
                warmup=warmup,
                missing_values=True,
                state="UNCERTAIN",
                reason=reason,
            )
        )
        previous_state = "UNCERTAIN"

    return snapshots


def _candle_is_valid(candle: Candle) -> bool:
    values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
    if any(value is None or not math.isfinite(float(value)) for value in values):
        return False
    return float(candle.high) >= float(candle.low)


def _ema_update(previous: float | None, value: float, alpha: float) -> float:
    if previous is None:
        return value
    return alpha * value + (1.0 - alpha) * previous


def _rma_update(previous: float | None, value: float, period: int) -> float:
    if previous is None:
        return value
    return previous + (value - previous) / float(period)


def _rsi_value(avg_gain: float | None, avg_loss: float | None) -> float | None:
    if avg_gain is None or avg_loss is None:
        return None
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    value = 100.0 - (100.0 / (1.0 + rs))
    return value if math.isfinite(value) else None


def _adx_value(
    atr_rma: float | None,
    plus_dm_rma: float | None,
    minus_dm_rma: float | None,
    adx_rma: float | None,
) -> float | None:
    if atr_rma is None or plus_dm_rma is None or minus_dm_rma is None:
        return None
    if atr_rma == 0.0:
        return None
    plus_di = 100.0 * plus_dm_rma / atr_rma
    minus_di = 100.0 * minus_dm_rma / atr_rma
    total = plus_di + minus_di
    if total == 0.0:
        return 0.0 if adx_rma is None else adx_rma
    dx = 100.0 * abs(plus_di - minus_di) / total
    return dx if math.isfinite(dx) else None


def _ema_slope(history: Sequence[float], lookback: int) -> float | None:
    if len(history) <= lookback:
        return None
    earlier = history[-(lookback + 1)]
    current = history[-1]
    if earlier == 0.0:
        return None
    slope = (current - earlier) / abs(earlier)
    return slope if math.isfinite(slope) else None


def _ema_relationship(fast_ema: float, slow_ema: float) -> str:
    if slow_ema == 0.0:
        return "fast_above_slow" if fast_ema > slow_ema else "fast_below_slow"
    relative_distance = abs(fast_ema - slow_ema) / abs(slow_ema)
    if relative_distance <= _EMA_RELATION_FLAT_BAND:
        return "flat"
    return "fast_above_slow" if fast_ema > slow_ema else "fast_below_slow"


def _percentile_rank(values: Sequence[float], current: float) -> float | None:
    if not values:
        return None
    count = sum(1 for value in values if value <= current)
    percentile = count / float(len(values))
    return percentile if math.isfinite(percentile) else None


def _trend_up_remains(
    *,
    trend_up_core: bool,
    adx: float | None,
    config: RegimeIndicatorConfig,
) -> bool:
    return trend_up_core and adx is not None and adx >= config.adx_trend_exit_threshold


def _trend_down_remains(
    *,
    trend_down_core: bool,
    adx: float | None,
    config: RegimeIndicatorConfig,
) -> bool:
    return trend_down_core and adx is not None and adx >= config.adx_trend_exit_threshold


def _high_volatility_remains(
    *,
    range_core: bool,
    volatility_percentile: float | None,
    config: RegimeIndicatorConfig,
) -> bool:
    return (
        range_core
        and volatility_percentile is not None
        and volatility_percentile >= config.high_volatility_exit_percentile
    )


def _classify_state(
    *,
    warmup: bool,
    missing_values: bool,
    previous_state: RegimeState,
    fast_ema: float | None,
    slow_ema: float | None,
    ema_relationship: str | None,
    ema_slope: float | None,
    rsi: float | None,
    adx: float | None,
    atr: float | None,
    atr_pct: float | None,
    volatility_percentile: float | None,
    required_history: int,
    observed_history: int,
    config: RegimeIndicatorConfig,
) -> tuple[RegimeState, str]:
    if missing_values:
        return "UNCERTAIN", "missing or non-finite indicator values"
    if warmup:
        return "UNCERTAIN", f"warmup: need {required_history} bars, have {observed_history}"
    if (
        fast_ema is None
        or slow_ema is None
        or ema_relationship is None
        or ema_slope is None
        or rsi is None
        or adx is None
        or atr is None
        or atr_pct is None
        or volatility_percentile is None
    ):
        return "UNCERTAIN", "insufficient indicator history"

    trend_up_core = ema_relationship == "fast_above_slow" and ema_slope > 0.0
    trend_down_core = ema_relationship == "fast_below_slow" and ema_slope < 0.0
    range_core = (
        ema_relationship == "flat"
        and abs(ema_slope) <= _EMA_SLOPE_FLAT_BAND
        and adx < config.adx_trend_enter_threshold
    )

    if previous_state == "TREND_UP" and _trend_up_remains(
        trend_up_core=trend_up_core,
        adx=adx,
        config=config,
    ):
        return "TREND_UP", _reason_for_state(
            "TREND_UP", fast_ema, slow_ema, ema_slope, rsi, adx, atr, atr_pct, volatility_percentile
        ) + (
            f"; sticky above adx_exit={config.adx_trend_exit_threshold:.2f}"
            if adx is not None and adx >= config.adx_trend_exit_threshold
            else ""
        )
    if previous_state == "TREND_DOWN" and _trend_down_remains(
        trend_down_core=trend_down_core,
        adx=adx,
        config=config,
    ):
        return "TREND_DOWN", _reason_for_state(
            "TREND_DOWN",
            fast_ema,
            slow_ema,
            ema_slope,
            rsi,
            adx,
            atr,
            atr_pct,
            volatility_percentile,
        ) + (
            f"; sticky above adx_exit={config.adx_trend_exit_threshold:.2f}"
            if adx is not None and adx >= config.adx_trend_exit_threshold
            else ""
        )
    if previous_state == "RANGE_HIGH_VOLATILITY" and _high_volatility_remains(
        range_core=range_core,
        volatility_percentile=volatility_percentile,
        config=config,
    ):
        # The exit path is intentionally driven only by the volatility percentile so the
        # operator can widen/narrow the hysteresis band without also changing the ATR
        # confirmation rule used for initial entry.
        return "RANGE_HIGH_VOLATILITY", _reason_for_state(
            "RANGE_HIGH_VOLATILITY",
            fast_ema,
            slow_ema,
            ema_slope,
            rsi,
            adx,
            atr,
            atr_pct,
            volatility_percentile,
        ) + f"; sticky above vol_exit={config.high_volatility_exit_percentile:.2f}"

    trend_up = (
        trend_up_core
        and rsi >= config.rsi_trend_up_threshold
        and adx >= config.adx_trend_enter_threshold
    )
    trend_down = (
        trend_down_core
        and rsi <= config.rsi_trend_down_threshold
        and adx >= config.adx_trend_enter_threshold
    )
    high_vol = (
        range_core
        and volatility_percentile >= config.high_volatility_enter_percentile
        and (
            config.high_volatility_atr_pct_threshold is None
            or atr_pct >= config.high_volatility_atr_pct_threshold
        )
    )
    normal_range = range_core and volatility_percentile < config.high_volatility_enter_percentile

    candidates: list[RegimeState] = [
        state
        for state, enabled in cast(
            "tuple[tuple[RegimeState, bool], ...]",
            (
                ("TREND_UP", trend_up),
                ("TREND_DOWN", trend_down),
                ("RANGE_HIGH_VOLATILITY", high_vol),
                ("RANGE_NORMAL", normal_range),
            ),
        )
        if enabled
    ]
    if len(candidates) == 1:
        state = candidates[0]
        return state, _reason_for_state(
            state, fast_ema, slow_ema, ema_slope, rsi, adx, atr, atr_pct, volatility_percentile
        )
    if len(candidates) > 1:
        return "UNCERTAIN", ("conflicting regime signals: " + ", ".join(candidates))

    if trend_up_core or trend_down_core or range_core:
        return "UNCERTAIN", _insufficient_reason(
            fast_ema,
            slow_ema,
            ema_relationship,
            ema_slope,
            rsi,
            adx,
            atr,
            atr_pct,
            volatility_percentile,
        )

    return "UNCERTAIN", _insufficient_reason(
        fast_ema,
        slow_ema,
        ema_relationship,
        ema_slope,
        rsi,
        adx,
        atr,
        atr_pct,
        volatility_percentile,
    )


def _reason_for_state(
    state: RegimeState,
    fast_ema: float,
    slow_ema: float,
    ema_slope: float,
    rsi: float,
    adx: float,
    atr: float,
    atr_pct: float,
    volatility_percentile: float,
) -> str:
    if state == "TREND_UP":
        return (
            f"trend_up: fast_ema={fast_ema:.6f} above slow_ema={slow_ema:.6f}, "
            f"ema_slope={ema_slope:.6f}, rsi={rsi:.2f}, adx={adx:.2f}"
        )
    if state == "TREND_DOWN":
        return (
            f"trend_down: fast_ema={fast_ema:.6f} below slow_ema={slow_ema:.6f}, "
            f"ema_slope={ema_slope:.6f}, rsi={rsi:.2f}, adx={adx:.2f}"
        )
    if state == "RANGE_HIGH_VOLATILITY":
        return (
            f"range_high_volatility: ema_slope={ema_slope:.6f}, rsi={rsi:.2f}, "
            f"adx={adx:.2f}, atr={atr:.6f}, atr_pct={atr_pct:.6f}, vol_pct={volatility_percentile:.3f}"
        )
    if state == "RANGE_NORMAL":
        return (
            f"range_normal: ema_slope={ema_slope:.6f}, rsi={rsi:.2f}, "
            f"adx={adx:.2f}, atr={atr:.6f}, atr_pct={atr_pct:.6f}, vol_pct={volatility_percentile:.3f}"
        )
    return "uncertain"


def _insufficient_reason(
    fast_ema: float | None,
    slow_ema: float | None,
    ema_relationship: str | None,
    ema_slope: float | None,
    rsi: float | None,
    adx: float | None,
    atr: float | None,
    atr_pct: float | None,
    volatility_percentile: float | None,
) -> str:
    evidence = []
    if ema_relationship in {"fast_above_slow", "fast_below_slow"}:
        evidence.append(f"ema_relationship={ema_relationship}")
    if ema_relationship == "flat":
        evidence.append("ema_relationship=flat")
    if ema_slope is not None:
        evidence.append(f"ema_slope={ema_slope:.6f}")
    if rsi is not None:
        evidence.append(f"rsi={rsi:.2f}")
    if adx is not None:
        evidence.append(f"adx={adx:.2f}")
    if atr is not None:
        evidence.append(f"atr={atr:.6f}")
    if atr_pct is not None:
        evidence.append(f"atr_pct={atr_pct:.6f}")
    if volatility_percentile is not None:
        evidence.append(f"vol_pct={volatility_percentile:.3f}")
    if fast_ema is not None and slow_ema is not None:
        evidence.append(f"fast_ema={fast_ema:.6f}")
        evidence.append(f"slow_ema={slow_ema:.6f}")
    if not evidence:
        return "insufficient indicator evidence"
    return "insufficient or conflicting signals: " + ", ".join(evidence)
