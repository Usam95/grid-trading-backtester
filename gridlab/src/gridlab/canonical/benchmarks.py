"""Canonical benchmark lifecycle calculations.

Benchmark evidence uses the same explicit asset lifecycle as the engine:
acquire base, hold it, and dispose it at the terminal boundary.  The domain
keeps asset arithmetic exact until the compatibility result is serialized.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _benchmark_decimal(value: object, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric, not boolean")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


def _benchmark_rate(value: object, field: str) -> Decimal:
    result = _benchmark_decimal(value, field)
    if result < 0 or result >= 1:
        raise ValueError(f"{field} must be between 0 (inclusive) and 1 (exclusive)")
    return result


def buy_and_hold_with_terminal_disposal(
    close: list[float],
    initial_quote: Decimal | float | str,
    *,
    acquisition_fee_rate: Decimal | float | str = Decimal("0.0005"),
    disposal_fee_rate: Decimal | float | str = Decimal("0.0005"),
    acquisition_slippage_frac: Decimal | float | str = Decimal("0"),
    disposal_slippage_frac: Decimal | float | str = Decimal("0"),
    starting_base: Decimal | float | str = Decimal("0"),
) -> dict[str, object]:
    """Run a source-exact buy/hold/dispose baseline.

    The benchmark acquires base with the declared quote allocation at the
    first evaluation price, holds that exact quantity through the window, and
    disposes every base unit at the terminal evaluation price.  Intermediate
    marks value held base at market price; disposal costs apply once, at the
    terminal conversion.
    """
    prices = [_benchmark_decimal(value, "benchmark.close") for value in list(close)]
    if not prices or any(price <= 0 for price in prices):
        raise ValueError("buy-and-hold benchmark has no valid candle data")
    quote = _benchmark_decimal(initial_quote, "allocation.quote")
    if quote <= 0:
        raise ValueError("allocation.quote must be positive")
    acquisition_fee = _benchmark_rate(acquisition_fee_rate, "acquisition_fee_rate")
    disposal_fee = _benchmark_rate(disposal_fee_rate, "disposal_fee_rate")
    acquisition_slippage = _benchmark_rate(
        acquisition_slippage_frac, "acquisition_slippage_frac"
    )
    disposal_slippage = _benchmark_rate(
        disposal_slippage_frac, "disposal_slippage_frac"
    )
    starting_base_quantity = _benchmark_decimal(starting_base, "starting_holdings.base")
    if starting_base_quantity < 0:
        raise ValueError("starting_holdings.base cannot be negative")

    acquisition_market_price = prices[0]
    acquisition_price = acquisition_market_price * (Decimal("1") + acquisition_slippage)
    acquisition_fee_quote = quote * acquisition_fee
    acquired_base = (quote - acquisition_fee_quote) / acquisition_price
    base_holdings = starting_base_quantity + acquired_base
    initial_equity = quote + starting_base_quantity * acquisition_market_price
    terminal_market_price = prices[-1]
    terminal_disposal_price = terminal_market_price * (Decimal("1") - disposal_slippage)
    terminal_gross_proceeds = base_holdings * terminal_disposal_price
    terminal_disposal_fee_quote = terminal_gross_proceeds * disposal_fee
    terminal_disposal_quote_proceeds = (
        terminal_gross_proceeds - terminal_disposal_fee_quote
    )

    # Disposal is a terminal event, not a repeated mark-to-market charge.
    equity_curve = [base_holdings * price for price in prices[:-1]]
    equity_curve.append(terminal_disposal_quote_proceeds)
    peak: Decimal | None = None
    max_drawdown = Decimal("0")
    for value in equity_curve:
        peak = value if peak is None else max(peak, value)
        if peak > 0:
            max_drawdown = min(max_drawdown, (value - peak) / peak)

    final_quote_holdings = terminal_disposal_quote_proceeds
    total_fees = acquisition_fee_quote + terminal_disposal_fee_quote
    return {
        "label": "buy_and_hold",
        "total_return": final_quote_holdings / initial_equity - Decimal("1"),
        "final_equity": final_quote_holdings,
        "max_drawdown": max_drawdown,
        "equity_curve": equity_curve,
        "acquisition_market_price": acquisition_market_price,
        "acquisition_price": acquisition_price,
        "acquisition_slippage_frac": acquisition_slippage,
        "acquisition_fee_rate": acquisition_fee,
        "acquisition_fee_quote": acquisition_fee_quote,
        "base_holdings": base_holdings,
        "terminal_disposal_market_price": terminal_market_price,
        "terminal_disposal_price": terminal_disposal_price,
        "terminal_disposal_slippage_frac": disposal_slippage,
        "terminal_disposal_fee_rate": disposal_fee,
        "terminal_disposal_gross_quote_proceeds": terminal_gross_proceeds,
        "terminal_disposal_fee_quote": terminal_disposal_fee_quote,
        "terminal_disposal_quote_proceeds": terminal_disposal_quote_proceeds,
        "final_base_holdings": Decimal("0"),
        "final_quote_holdings": final_quote_holdings,
        "fees_paid": total_fees,
    }
