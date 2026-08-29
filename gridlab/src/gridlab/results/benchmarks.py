"""Benchmark strategies to contextualise grid results.

A grid's headline return is meaningless without a baseline. Buy-and-hold and
DCA are the two most relevant for crypto: a grid that underperforms simply
holding the asset (after fees) is not adding value, no matter how smooth its
equity curve looks.
"""

from __future__ import annotations

import math
import numpy as np


def _max_drawdown(equity: np.ndarray) -> float:
    if equity.size == 0:
        return 0.0
    peak = -math.inf
    mdd = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, (v - peak) / peak)
    return float(mdd)


def buy_and_hold(
    close: list[float] | np.ndarray,
    initial_cash: float,
    fee: float = 0.0005,
    *,
    acquisition_price: float | None = None,
) -> dict:
    """Buy at the first close with all cash (minus taker fee), hold to the end.

    ``acquisition_price`` lets a caller model an explicitly declared adverse
    entry adjustment (for example spread plus market impact) while keeping the
    benchmark's mark-to-market and fee semantics unchanged.  The default
    remains the historical first-close behaviour for existing callers.
    """
    c = np.asarray(close, dtype=float)
    if c.size == 0 or c[0] <= 0:
        return {
            "label": "buy_and_hold",
            "total_return": 0.0,
            "final_equity": initial_cash,
            "max_drawdown": 0.0,
            "equity_curve": [],
        }
    spend = initial_cash * (1.0 - fee)
    entry = c[0] if acquisition_price is None else float(acquisition_price)
    if entry <= 0:
        return {
            "label": "buy_and_hold",
            "total_return": 0.0,
            "final_equity": initial_cash,
            "max_drawdown": 0.0,
            "equity_curve": [],
        }
    qty = spend / entry
    equity = qty * c
    return {
        "label": "buy_and_hold",
        "total_return": float(equity[-1] / initial_cash - 1.0),
        "final_equity": float(equity[-1]),
        "max_drawdown": _max_drawdown(equity),
        "equity_curve": equity.tolist(),
    }


def dca_benchmark(
    close: list[float] | np.ndarray,
    initial_cash: float,
    installments: int = 12,
    fee: float = 0.0005,
) -> dict:
    """Dollar-cost average: split capital into N equal buys spaced over the run."""
    c = np.asarray(close, dtype=float)
    n = c.size
    if n == 0:
        return {
            "label": "dca",
            "total_return": 0.0,
            "final_equity": initial_cash,
            "max_drawdown": 0.0,
            "equity_curve": [],
        }
    installments = max(1, min(installments, n))
    idxs = np.linspace(0, n - 1, installments).astype(int)
    per = initial_cash / installments
    cash = initial_cash
    qty = 0.0
    equity = np.empty(n, dtype=float)
    buy_set = set(idxs.tolist())
    for i in range(n):
        if i in buy_set and cash > 0:
            spend = min(per, cash) * (1.0 - fee)
            if c[i] > 0:
                qty += spend / c[i]
            cash -= min(per, cash)
        equity[i] = cash + qty * c[i]
    return {
        "label": "dca",
        "total_return": float(equity[-1] / initial_cash - 1.0),
        "final_equity": float(equity[-1]),
        "max_drawdown": _max_drawdown(equity),
        "equity_curve": equity.tolist(),
    }
