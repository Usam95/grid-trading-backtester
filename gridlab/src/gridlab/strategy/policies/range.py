"""Range policies: where the grid's lower/upper bounds come from."""

from __future__ import annotations

from typing import Optional

from gridlab.strategy.base import StrategyContext


class StaticRange:
    """Fixed bounds supplied at construction (classic grid)."""

    __slots__ = ("lower", "upper")

    def __init__(self, lower: float, upper: float) -> None:
        if lower >= upper:
            raise ValueError("lower must be < upper")
        self.lower = lower
        self.upper = upper

    def compute(self, ctx: StrategyContext) -> Optional[tuple[float, float]]:
        return (self.lower, self.upper)


class RollingRange:
    """Bounds derived from recent price extremes (Donchian-style).

    Reads precomputed rolling min/max from the candle's `extra` dict
    (`roll_low`, `roll_high`) which the GridStrategy populates from indicators.
    Returns ``None`` (warmup) until at least ``lookback`` bars have been seen,
    so the first adaptive range is only ever built from a full window of
    genuinely observed history — never a partial/undersized one.
    """

    __slots__ = ("pct", "low_key", "high_key", "lookback")

    def __init__(
        self,
        fallback_pct: float = 0.1,
        lookback: int = 1,
        low_key: str = "roll_low",
        high_key: str = "roll_high",
    ) -> None:
        self.pct = fallback_pct
        self.low_key = low_key
        self.high_key = high_key
        self.lookback = max(1, lookback)

    def compute(self, ctx: StrategyContext) -> Optional[tuple[float, float]]:
        history_bars = int(ctx.candle.extra.get("history_bars", 0))
        if ctx.bar_index + history_bars < self.lookback - 1:
            return None  # warmup: fewer than `lookback` bars observed so far
        lo = ctx.indicator(self.low_key, 0.0)
        hi = ctx.indicator(self.high_key, 0.0)
        if hi > lo > 0:
            return (lo, hi)
        p = ctx.candle.close
        return (p * (1 - self.pct), p * (1 + self.pct))


class ATRRange:
    """Volatility-adaptive bounds: center +/- atr_mult * ATR.

    Center is the current close (or an EMA if provided as `center` in extra).
    ATR is read from `extra['atr']`. Returns ``None`` (warmup) until at least
    ``atr_period`` bars have been observed and a positive ATR is available —
    an early low-sample ATR reading is not treated as a valid range.
    """

    __slots__ = ("atr_mult", "atr_key", "center_key", "atr_period")

    def __init__(
        self,
        atr_mult: float = 2.0,
        atr_period: int = 1,
        atr_key: str = "atr",
        center_key: str = "center",
    ) -> None:
        self.atr_mult = atr_mult
        self.atr_key = atr_key
        self.center_key = center_key
        self.atr_period = max(1, atr_period)

    def compute(self, ctx: StrategyContext) -> Optional[tuple[float, float]]:
        history_bars = int(ctx.candle.extra.get("history_bars", 0))
        if ctx.bar_index + history_bars < self.atr_period:
            return None  # warmup: ATR needs > atr_period observed bars
        atr = ctx.indicator(self.atr_key, 0.0)
        if atr <= 0:
            return None
        center = ctx.indicator(self.center_key, 0.0) or ctx.candle.close
        half = self.atr_mult * atr
        return (max(1e-9, center - half), center + half)
