"""Performance metrics.

Fixes the specific metric bugs found in the old engine:

* **Intrabar max drawdown** — drawdown is measured against per-bar equity highs
  and lows, not close-only, so it no longer understates the worst peak-to-trough.
* **Sane annualisation** — Sharpe/Sortino use an explicit `periods_per_year`
  (configurable, otherwise inferred once), not a per-call median guess.
* **Correct trade stats** — `avg_trade_pnl` is the mean of *actual* closed-trade
  PnLs (not equity delta / n_trades); `profit_factor` is reported as None when
  there are no losing trades instead of +inf.
* **Deflated Sharpe / PSR** — guards against backtest overfitting by discounting
  the Sharpe for the number of configurations tried.

A small `MetricRegistry` keeps the set open for extension (open/closed): new
metrics register a function without touching this module.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from gridlab.accounting.ledger import ClosedTrade


# --------------------------------------------------------------------------
# Normal distribution helpers (scipy-free)
# --------------------------------------------------------------------------


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Inverse normal CDF via Acklam's rational approximation."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    a = [
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    ]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    )


# --------------------------------------------------------------------------
# Metric context + registry
# --------------------------------------------------------------------------


@dataclass(slots=True)
class MetricContext:
    equity: np.ndarray
    equity_high: np.ndarray
    equity_low: np.ndarray
    close: np.ndarray
    returns: np.ndarray
    trades: list[ClosedTrade]
    periods_per_year: float
    initial_cash: float
    fees_paid: float
    n_trials: int = 1
    invested_frac: np.ndarray = field(default_factory=lambda: np.array([], dtype=float))
    risk_equity: np.ndarray = field(default_factory=lambda: np.array([], dtype=float))


MetricFn = Callable[[MetricContext], float | None]


class MetricRegistry:
    """Open/closed registry of metric functions keyed by name."""

    def __init__(self) -> None:
        self._fns: dict[str, MetricFn] = {}

    def register(self, name: str) -> Callable[[MetricFn], MetricFn]:
        def deco(fn: MetricFn) -> MetricFn:
            self._fns[name] = fn
            return fn

        return deco

    def compute_all(self, ctx: MetricContext) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for name, fn in self._fns.items():
            try:
                out[name] = fn(ctx)
            except Exception:  # a bad custom metric must not crash a run
                out[name] = None
        return out


REGISTRY = MetricRegistry()


# --------------------------------------------------------------------------
# Core metrics
# --------------------------------------------------------------------------


@REGISTRY.register("total_return")
def _total_return(c: MetricContext) -> float:
    if c.equity.size == 0 or c.initial_cash <= 0:
        return 0.0
    return float(c.equity[-1] / c.initial_cash - 1.0)


@REGISTRY.register("cagr")
def _cagr(c: MetricContext) -> float | None:
    if c.equity.size < 2 or c.initial_cash <= 0 or c.periods_per_year <= 0:
        return None
    years = c.equity.size / c.periods_per_year
    growth = c.equity[-1] / c.initial_cash
    if years <= 0 or growth <= 0 or not math.isfinite(growth):
        return None
    exponent = math.log(growth) / years
    if exponent > math.log(float.fromhex("0x1.fffffffffffffp+1023")):
        return None
    value = math.expm1(exponent)
    return float(value) if math.isfinite(value) else None


@REGISTRY.register("volatility_annual")
def _vol(c: MetricContext) -> float:
    if c.returns.size < 2:
        return 0.0
    return float(np.std(c.returns, ddof=1) * math.sqrt(c.periods_per_year))


@REGISTRY.register("sharpe")
def _sharpe(c: MetricContext) -> float:
    if c.returns.size < 2:
        return 0.0
    mu = float(np.mean(c.returns))
    sd = float(np.std(c.returns, ddof=1))
    if sd <= 0:
        return 0.0
    return mu / sd * math.sqrt(c.periods_per_year)


@REGISTRY.register("sortino")
def _sortino(c: MetricContext) -> float:
    if c.returns.size < 2:
        return 0.0
    mu = float(np.mean(c.returns))
    downside = c.returns[c.returns < 0]
    if downside.size == 0:
        return 0.0
    dd = float(np.sqrt(np.mean(downside**2)))
    if dd <= 0:
        return 0.0
    return mu / dd * math.sqrt(c.periods_per_year)


@REGISTRY.register("max_drawdown")
def _max_dd(c: MetricContext) -> float | None:
    """Causal drawdown over opening allocation and ordered execution marks."""
    marks = c.risk_equity if c.risk_equity.size else c.equity
    if marks.size == 0:
        return None
    peak = -math.inf
    max_dd = 0.0
    for value in marks:
        peak = max(peak, float(value))
        if peak > 0:
            max_dd = min(max_dd, (float(value) - peak) / peak)
    return float(max_dd)


@REGISTRY.register("intrabar_max_drawdown")
def _legacy_intrabar_max_dd(c: MetricContext) -> float:
    """Legacy OHLC envelope metric; chronology/state timing remain unresolved."""
    if c.equity_high.size == 0:
        return 0.0
    peak = -math.inf
    max_dd = 0.0
    for hi, lo in zip(c.equity_high, c.equity_low):
        peak = max(peak, hi)
        if peak > 0:
            max_dd = min(max_dd, (lo - peak) / peak)
    return float(max_dd)


@REGISTRY.register("max_drawdown_duration")
def _max_dd_duration(c: MetricContext) -> float:
    """Longest run (in bars) spent below a prior equity peak."""
    if c.equity.size == 0:
        return 0.0
    peak = c.equity[0]
    longest = 0
    current = 0
    for v in c.equity:
        if v >= peak:
            peak = v
            current = 0
        else:
            current += 1
            longest = max(longest, current)
    return float(longest)


@REGISTRY.register("calmar")
def _calmar(c: MetricContext) -> float | None:
    mdd = _max_dd(c)
    cagr = _cagr(c)
    if mdd is None or cagr is None or mdd >= 0:
        return None
    value = cagr / abs(mdd)
    return float(value) if math.isfinite(value) else None


@REGISTRY.register("fee_drag")
def _fee_drag(c: MetricContext) -> float:
    if c.initial_cash <= 0:
        return 0.0
    return float(c.fees_paid / c.initial_cash)


# --------------------------------------------------------------------------
# Trade-based metrics
# --------------------------------------------------------------------------


@REGISTRY.register("n_trades")
def _n_trades(c: MetricContext) -> float:
    return float(len(c.trades))


@REGISTRY.register("win_rate")
def _win_rate(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    wins = sum(1 for t in c.trades if t.is_win)
    return wins / len(c.trades)


@REGISTRY.register("avg_trade_pnl")
def _avg_trade_pnl(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    return float(np.mean([t.pnl for t in c.trades]))


@REGISTRY.register("avg_win")
def _avg_win(c: MetricContext) -> Optional[float]:
    wins = [t.pnl for t in c.trades if t.is_win]
    return float(np.mean(wins)) if wins else None


@REGISTRY.register("avg_loss")
def _avg_loss(c: MetricContext) -> Optional[float]:
    losses = [t.pnl for t in c.trades if not t.is_win]
    return float(np.mean(losses)) if losses else None


@REGISTRY.register("profit_factor")
def _profit_factor(c: MetricContext) -> Optional[float]:
    gross_win = sum(t.pnl for t in c.trades if t.pnl > 0)
    gross_loss = -sum(t.pnl for t in c.trades if t.pnl < 0)
    if gross_loss <= 0:
        return None  # undefined with no losing trades (not +inf)
    return float(gross_win / gross_loss)


@REGISTRY.register("expectancy")
def _expectancy(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    return float(np.mean([t.pnl for t in c.trades]))


@REGISTRY.register("largest_win")
def _largest_win(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    return float(max(t.pnl for t in c.trades))


@REGISTRY.register("largest_loss")
def _largest_loss(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    return float(min(t.pnl for t in c.trades))


@REGISTRY.register("avg_bars_held")
def _avg_bars_held(c: MetricContext) -> Optional[float]:
    if not c.trades:
        return None
    return float(np.mean([t.bars_held for t in c.trades]))


# --------------------------------------------------------------------------
# Overfitting-aware metrics
# --------------------------------------------------------------------------


@REGISTRY.register("psr")
def _psr(c: MetricContext) -> Optional[float]:
    """Probabilistic Sharpe Ratio vs SR*=0 (prob. true Sharpe > 0)."""
    return _probabilistic_sharpe(c.returns, sr_star=0.0)


@REGISTRY.register("deflated_sharpe")
def _deflated_sharpe(c: MetricContext) -> Optional[float]:
    """Deflated Sharpe Ratio accounting for `n_trials` configurations tried."""
    if c.returns.size < 3 or c.n_trials < 1:
        return None
    # Expected maximum (per-period) Sharpe from N independent trials, assuming
    # trial Sharpes ~ N(0, V) with V approximated as variance of the strategy's
    # own return-Sharpe estimator (1/T) — a standard, conservative heuristic.
    t = c.returns.size
    v = 1.0 / t
    n = max(1, c.n_trials)
    gamma = 0.5772156649  # Euler-Mascheroni
    if n == 1:
        sr_star = 0.0
    else:
        z1 = _norm_ppf(1.0 - 1.0 / n)
        z2 = _norm_ppf(1.0 - 1.0 / (n * math.e))
        sr_star = math.sqrt(v) * ((1.0 - gamma) * z1 + gamma * z2)
    return _probabilistic_sharpe(c.returns, sr_star=sr_star)


def _probabilistic_sharpe(returns: np.ndarray, sr_star: float) -> Optional[float]:
    t = returns.size
    if t < 3:
        return None
    sd = float(np.std(returns, ddof=1))
    if sd <= 0:
        return None
    sr = float(np.mean(returns)) / sd  # per-period (non-annualised)
    skew = float(_skew(returns))
    kurt = float(_kurtosis(returns))  # non-excess (Pearson)
    denom = math.sqrt(max(1e-12, 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr * sr))
    return _norm_cdf((sr - sr_star) * math.sqrt(t - 1) / denom)


def _skew(x: np.ndarray) -> float:
    m = np.mean(x)
    s = np.std(x)
    if s <= 0:
        return 0.0
    return float(np.mean(((x - m) / s) ** 3))


def _kurtosis(x: np.ndarray) -> float:
    m = np.mean(x)
    s = np.std(x)
    if s <= 0:
        return 3.0
    return float(np.mean(((x - m) / s) ** 4))


# --------------------------------------------------------------------------
# Grid economics — does this grid actually earn after costs?
# --------------------------------------------------------------------------
#
# Headline return hides whether a grid is a good *use of capital*. These metrics
# answer the questions a grid trader actually cares about: how hard the capital
# works, how much of the edge fees eat, how busy the grid is, and whether all
# that churn beats simply holding the asset.


def _years(c: MetricContext) -> float:
    if c.periods_per_year <= 0 or c.equity.size < 2:
        return 0.0
    return c.equity.size / c.periods_per_year


@REGISTRY.register("trades_per_day")
def _trades_per_day(c: MetricContext) -> Optional[float]:
    yrs = _years(c)
    if yrs <= 0 or not c.trades:
        return None
    return float(len(c.trades) / (yrs * 365.0))


@REGISTRY.register("return_over_buy_hold")
def _return_over_bh(c: MetricContext) -> Optional[float]:
    """Strategy total return minus a fee-free buy & hold of the same asset.

    Positive means the grid added value over just holding; negative means a
    plain hold would have beaten it. The single most honest grid sanity check.
    """
    if c.close.size < 2 or c.close[0] <= 0 or c.initial_cash <= 0:
        return None
    strat = c.equity[-1] / c.initial_cash - 1.0 if c.equity.size else 0.0
    bh = c.close[-1] / c.close[0] - 1.0
    return float(strat - bh)


@REGISTRY.register("fee_to_profit_ratio")
def _fee_to_profit(c: MetricContext) -> Optional[float]:
    """Fees paid as a fraction of gross realised profit (lower is better).

    >1 means costs exceeded the gross edge — the grid traded itself into a loss
    via fees. Undefined (None) when there is no realised gross profit yet.
    """
    gross_profit = sum(t.gross_pnl for t in c.trades if t.gross_pnl > 0)
    if gross_profit <= 0:
        return None
    return float(c.fees_paid / gross_profit)


@REGISTRY.register("avg_capital_utilization")
def _avg_capital_util(c: MetricContext) -> Optional[float]:
    """Mean fraction of equity deployed in the asset across the run.

    A grid that is mostly in cash earns little; one that is always fully
    invested behaves like buy & hold. This shows how the grid actually used
    capital, which drives the realistic, capital-aware return."""
    if c.invested_frac.size == 0:
        return None
    return float(np.mean(np.clip(c.invested_frac, 0.0, None)))


@REGISTRY.register("time_in_market_frac")
def _time_in_market(c: MetricContext) -> Optional[float]:
    if c.invested_frac.size == 0:
        return None
    return float(np.mean(c.invested_frac > 1e-4))


@REGISTRY.register("realized_grid_pnl")
def _realized_grid_pnl(c: MetricContext) -> Optional[float]:
    """Net PnL from completed grid round-trips (limit-exit trades only).

    Isolates the grid's bread-and-butter oscillation profit from PnL booked by
    stop-loss / liquidation / end-of-run flatten, so you can see how much the
    grid mechanic itself contributed."""
    if not c.trades:
        return None
    return float(sum(t.pnl for t in c.trades if t.exit_reason in ("limit", "grid")))


@REGISTRY.register("avg_round_trip_bps")
def _avg_round_trip_bps(c: MetricContext) -> Optional[float]:
    """Average per-trade return in basis points (grid 'profit per grid')."""
    if not c.trades:
        return None
    return float(np.mean([t.return_pct for t in c.trades]) * 10_000.0)


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------


def compute_metrics(result, n_trials: int = 1) -> dict[str, float | None]:
    """Compute the full metric set for an EngineResult."""
    equity = np.asarray(result.equity, dtype=float)
    eq_high = np.asarray(result.equity_high, dtype=float)
    eq_low = np.asarray(result.equity_low, dtype=float)
    close = np.asarray(result.close, dtype=float)
    if equity.size >= 2:
        returns = np.diff(equity) / np.where(equity[:-1] == 0, np.nan, equity[:-1])
        returns = np.nan_to_num(returns, nan=0.0, posinf=0.0, neginf=0.0)
    else:
        returns = np.array([], dtype=float)

    ctx = MetricContext(
        equity=equity,
        equity_high=eq_high,
        equity_low=eq_low,
        close=close,
        returns=returns,
        trades=result.closed_trades,
        periods_per_year=result.periods_per_year,
        initial_cash=result.initial_cash,
        fees_paid=result.fees_paid,
        n_trials=n_trials,
        invested_frac=np.asarray(getattr(result, "invested_frac", []), dtype=float),
        risk_equity=np.asarray(getattr(result, "risk_equity", []), dtype=float),
    )
    metrics = REGISTRY.compute_all(ctx)
    # Augment with non-registry scalars.
    metrics["final_equity"] = float(result.final_equity)
    metrics["realized_pnl"] = float(result.realized_pnl)
    metrics["fees_paid"] = float(result.fees_paid)
    metrics["bars"] = int(result.bars)
    metrics["liquidated"] = bool(result.liquidated)
    metrics["exposure_bars"] = int(np.count_nonzero(ctx.invested_frac > 0.0))
    return metrics
