"""Past-only regime classifiers used by Ticket 17 evidence.

Both classifiers are deliberately *past-only*: the label for a calendar month is
derived exclusively from closes that occurred strictly before that month began.
Appending future candles can therefore never change an earlier month's label,
which is asserted directly by the no-lookahead regression test.

The names are contractual. ``ema-slope-v1`` really is an exponential moving
average slope and ``expanding-quantile-v1`` really is a quantile taken over an
expanding history — earlier revisions of this module labelled a simple
first-to-last close difference with these names, which was the same class of
defect as the fixture they replaced.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

TREND_CLASSIFIER = "ema-slope-v1"
VOLATILITY_CLASSIFIER = "expanding-quantile-v1"

TRENDS = ("DOWNTREND", "SIDEWAYS", "UPTREND")
VOLATILITIES = ("LOW", "NORMAL", "HIGH")


@dataclass(frozen=True)
class TrendParameters:
    """Parameters of ``ema-slope-v1``."""

    span: int = 20
    lookback: int = 20
    flat_band: float = 0.02
    minimum_observations: int = 40

    def as_identity(self) -> dict[str, object]:
        return {
            "classifier": TREND_CLASSIFIER,
            "span": self.span,
            "lookback": self.lookback,
            "flat_band": self.flat_band,
            "minimum_observations": self.minimum_observations,
        }


@dataclass(frozen=True)
class VolatilityParameters:
    """Parameters of ``expanding-quantile-v1``."""

    window: int = 20
    lower_quantile: float = 1 / 3
    upper_quantile: float = 2 / 3
    minimum_observations: int = 40

    def as_identity(self) -> dict[str, object]:
        return {
            "classifier": VOLATILITY_CLASSIFIER,
            "window": self.window,
            "lower_quantile": self.lower_quantile,
            "upper_quantile": self.upper_quantile,
            "minimum_observations": self.minimum_observations,
        }


def exponential_moving_average(values: Sequence[float], span: int) -> list[float]:
    """Standard EMA with the conventional ``2 / (span + 1)`` smoothing factor."""
    if span < 1:
        raise ValueError("span must be >= 1")
    alpha = 2.0 / (span + 1.0)
    out: list[float] = []
    current: float | None = None
    for value in values:
        current = float(value) if current is None else alpha * float(value) + (1 - alpha) * current
        out.append(current)
    return out


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile over an already sorted sequence."""
    if not sorted_values:
        raise ValueError("quantile of an empty sequence is undefined")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = q * (len(sorted_values) - 1)
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return float(sorted_values[lower]) * (1 - weight) + float(sorted_values[upper]) * weight


def classify_trend(past_closes: Sequence[float], params: TrendParameters) -> str | None:
    """Label the trend from closes strictly preceding the period.

    Returns ``None`` when there is not enough history to classify, which the
    caller must report as insufficient coverage rather than defaulting.
    """
    if len(past_closes) < max(params.minimum_observations, params.lookback + 1):
        return None
    ema = exponential_moving_average(past_closes, params.span)
    recent, earlier = ema[-1], ema[-1 - params.lookback]
    if earlier == 0:
        return None
    slope = (recent - earlier) / abs(earlier)
    if slope > params.flat_band:
        return "UPTREND"
    if slope < -params.flat_band:
        return "DOWNTREND"
    return "SIDEWAYS"


def realized_volatility(past_closes: Sequence[float], window: int) -> float | None:
    """Mean absolute log-free return over the trailing ``window`` closes."""
    if len(past_closes) < window + 1:
        return None
    tail = past_closes[-(window + 1) :]
    returns = []
    for index in range(1, len(tail)):
        previous = float(tail[index - 1])
        if previous == 0:
            return None
        returns.append(abs(float(tail[index]) / previous - 1.0))
    if not returns:
        return None
    return sum(returns) / len(returns)


def classify_volatility(
    past_closes: Sequence[float],
    volatility_history: Sequence[float],
    params: VolatilityParameters,
) -> str | None:
    """Label volatility against quantiles of its own expanding past history.

    ``volatility_history`` holds every realized-volatility observation seen
    before this period. Thresholds therefore widen as history accumulates and
    are never informed by future observations.
    """
    if len(past_closes) < params.minimum_observations:
        return None
    current = realized_volatility(past_closes, params.window)
    if current is None or len(volatility_history) < params.minimum_observations:
        return None
    ordered = sorted(float(value) for value in volatility_history)
    low = quantile(ordered, params.lower_quantile)
    high = quantile(ordered, params.upper_quantile)
    if current > high:
        return "HIGH"
    if current < low:
        return "LOW"
    return "NORMAL"
