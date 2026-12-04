"""Shared declared-candle fixture for the Ticket 17 computed evidence tests.

The series is synthetic but deliberately *realistic* in the ways the evidence
depends on:

* it spans the full calendar the canonical walk-forward fold geometry requires,
  so symbols are verified rather than rejected;
* trend and volatility both change over the calendar, so the nine analytical
  cells are genuinely different rather than nine copies of one number;
* bars gap between one close and the next open, so the adverse-execution fill
  assumptions have something to bite on. A smooth gapless series lets several
  stress settings "pass" without ever changing the execution path, which is the
  exact failure this fixture exists to prevent.

Bars are weekly rather than daily. The fold geometry is defined in months, so
the calendar span is fixed, but the *bar count* inside it is free — and every
bar is an engine iteration multiplied across five symbols, eight folds and two
walk-forward paths. Weekly bars keep the suite honest and runnable.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from gridlab.research.panel_robustness import REQUIRED_MONTHS

START = datetime(2016, 1, 1, tzinfo=timezone.utc)
STEP_DAYS = 7
#: Two months of headroom beyond the fold requirement.
DEFAULT_BARS = int((REQUIRED_MONTHS + 2) * 31 / STEP_DAYS)
PANEL_BASE_ASSETS = {
    "BTCEUR": "BTC",
    "ETHEUR": "ETH",
    "SOLEUR": "SOL",
    "XRPEUR": "XRP",
    "ADAEUR": "ADA",
}


def candles(
    seed: int,
    *,
    bars: int = DEFAULT_BARS,
    start: datetime = START,
    start_price: float = 100.0,
    drift: float = 0.0,
    step_days: int = STEP_DAYS,
) -> list[dict[str, object]]:
    """A gapped series whose trend and volatility regimes both vary over time."""
    records: list[dict[str, object]] = []
    price = start_price
    for index in range(bars):
        previous = price
        # Volatility cycles slowly, so the expanding-quantile classifier sees
        # genuinely different regimes rather than one constant level.
        amplitude = 0.020 + 0.014 * math.sin((index + seed * 7) / 31.0)
        wave = math.sin((index + seed * 3) / 4.3) + 0.6 * math.cos((index + seed) / 14.0)
        price *= 1.0 + amplitude * wave + drift
        price = max(price, 1.0)
        # The open gaps away from the previous close: without this,
        # fill_on_touch and fill_gaps_at_open have nothing to change.
        open_price = previous * (1.0 + 0.006 * math.sin(index * 1.7 + seed))
        high = max(open_price, price) * (1.0 + amplitude)
        low = min(open_price, price) * (1.0 - amplitude)
        records.append(
            {
                "timestamp": (start + timedelta(days=index * step_days)).isoformat(),
                "open": open_price,
                "high": high,
                "low": low,
                "close": price,
                "volume": 40.0 + 10.0 * math.sin(index / 5.0),
            }
        )
    return records


def next_start(records: list[dict[str, object]], step_days: int = STEP_DAYS) -> datetime:
    """The first timestamp that would continue ``records`` without overlapping.

    Tests that append "future" candles must not restart the calendar, or they
    silently re-label the same months and so prove nothing about lookahead.
    """
    last = datetime.fromisoformat(str(records[-1]["timestamp"]))
    return last + timedelta(days=step_days)


def panel_base(symbol: str = "BTCEUR", **spec: object) -> dict[str, object]:
    """A base spec carrying declared candles for every panel symbol."""
    from gridlab.research.panel_robustness import PANEL_SYMBOLS

    symbols = tuple(dict.fromkeys((symbol, *PANEL_SYMBOLS)))
    panel_data = {
        name: {"kind": "dataframe", "records": candles(index + 1)}
        for index, name in enumerate(symbols)
    }
    base: dict[str, object] = {
        "symbol": symbol,
        "base_asset": PANEL_BASE_ASSETS.get(symbol),
        "quote_asset": "EUR",
        "initial_cash": 250.0,
        "grid": {"levels": 10, "lower": 70.0, "upper": 150.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "fees": {"maker": 0.0002, "taker": 0.0005},
        "data": panel_data[symbol],
        "panel_data": panel_data,
        "panel_contract": {
            "asset_metadata": {
                name: {
                    "base_asset": PANEL_BASE_ASSETS[name],
                    "quote_asset": "EUR",
                }
                for name in symbols
                if name in PANEL_BASE_ASSETS
            }
        },
        # One point: the panel measures breadth across symbols, not a parameter
        # sweep, and every extra point multiplies eight folds by two paths.
        "panel_space": {"grid.levels": [10]},
    }
    base.update(spec)
    return base
