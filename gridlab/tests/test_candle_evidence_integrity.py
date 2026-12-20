from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.canonical.benchmarks import buy_and_hold_with_terminal_disposal
from gridlab.canonical.candle_simulation import (
    CandleLimitOrder,
    conservative_fill_assumptions,
    resolve_candle_limit_fills,
    build_observation_from_closed_candles,
)
from gridlab.canonical.events import DomainTime, EventSource
from test_candle_simulation import candles, policy, exact, BOUNDARY


def _buy():
    return CandleLimitOrder(
        "purchase", "BUY", exact("101", "price"), exact("1", "base_quantity"), 0
    )


def _fill(bar, *orders):
    return resolve_candle_limit_fills(
        orders=orders, candle=bar, mode=conservative_fill_assumptions()
    )


def test_ambiguous_orders_and_incomplete_bars_never_consume_volume():
    bar = candles(closes=["100"])[0]
    with pytest.raises(ValueError, match="duplicate"):
        _fill(bar, _buy(), replace(_buy(), side="SELL"))
    with pytest.raises(ValueError, match="complete"):
        _fill(replace(bar, complete=False), _buy())


def _observe(bars, **changes):
    return build_observation_from_closed_candles(
        policy=replace(policy(), **changes),
        candles=bars,
        decision_time=DomainTime(BOUNDARY),
        source=EventSource("fixture", "BTCEUR-1h"),
    )


def test_confirmations_bind_only_real_prior_candles():
    bars = candles(closes=["100", "101", "102", "103"])
    first, last = _observe(bars).confirmations
    changed = _observe(candles(closes=["100", "101", "102", "104"])).confirmations
    assert first == changed[0]
    assert last.observation_id != changed[1].observation_id
    assert first.decision_time == bars[-2].closed_at
    assert last.decision_time == bars[-1].closed_at


def test_missing_history_must_not_clone_a_confirmation():
    bars = candles(closes=["100", "101", "102", "103"])
    with pytest.raises(ValueError, match="confirmation"):
        _observe(bars, observation_window=timedelta(hours=2))


def test_unordered_interior_history_cannot_be_admitted():
    bars = candles(closes=["100", "101", "102", "103"])
    with pytest.raises(ValueError):
        _observe((bars[0], replace(bars[1], closed_at=bars[0].closed_at), *bars[2:]))
    with pytest.raises(ValueError):
        _observe((bars[0], replace(bars[1], sequence=1), *bars[2:]))


def test_required_window_and_source_chronology():
    bars = candles(closes=["100", "101", "102", "103"])
    for values in (bars[:1], bars[:3], tuple(reversed(bars))):
        with pytest.raises(ValueError):
            _observe(values)


def test_invalid_bar_or_resting_evidence():
    bar = candles(closes=["100"])[0]
    for changes in (
        dict(sequence=0),
        dict(sequence=True),
        dict(complete="false"),
        dict(open=bar.volume),
        dict(low=exact("0", "price")),
        dict(low=exact("101", "price")),
        dict(high=exact("99", "price")),
    ):
        with pytest.raises(ValueError):
            replace(bar, **changes)
    for changes in (
        dict(order_id=""),
        dict(order_id=" "),
        dict(side="SHORT"),
        dict(limit_price=bar.volume),
        dict(remaining_quantity=bar.high),
        dict(resting_after_sequence=-1),
        dict(resting_after_sequence=False),
    ):
        with pytest.raises(ValueError):
            replace(_buy(), **changes)


def test_prohibit_optimistic_assumptions():
    for changes in (
        dict(schema_version="other"),
        dict(eligible_volume_fraction=_buy().limit_price),
        dict(eligible_volume_fraction=exact("0")),
        dict(eligible_volume_fraction=exact("1.1")),
        dict(same_candle_resting_eligible=True),
        dict(favorable_gap_improvement=True),
        dict(strict_price_penetration=False),
    ):
        with pytest.raises(ValueError):
            replace(conservative_fill_assumptions(), **changes)


def test_resting_both_sides_and_exact_volume():
    bar = replace(candles(closes=["100"])[0], volume=exact("1", "base_quantity"))
    sell = replace(_buy(), order_id="sell", side="SELL")
    outcomes = _fill(
        bar,
        replace(_buy(), limit_price=exact("99", "price")),
        sell,
        replace(sell, order_id="touch", limit_price=bar.high),
        replace(sell, order_id="cross", limit_price=exact("99", "price")),
    )
    assert outcomes["purchase"].status == outcomes["sell"].status == "MISSED"
    assert outcomes["touch"].status == "TOUCHED"
    assert outcomes["cross"].filled_quantity.decimal == Decimal("0.05")
    assert (
        _fill(replace(bar, volume=exact("0", "base_quantity")), _buy())["purchase"].status
        == "EXHAUSTED_VOLUME"
    )


def test_reject_invalid_benchmark_economics():
    for prices, quote, changes in (
        ([], 1, {}),
        ([100], 0, {}),
        ([True], 1, {}),
        (["invalid"], 1, {}),
        ([100], "NaN", {}),
        ([100], 1, dict(starting_base=-1)),
        ([100], 1, dict(disposal_fee_rate=1)),
        ([100], 1, dict(acquisition_slippage_frac=-1)),
    ):
        with pytest.raises(ValueError):
            buy_and_hold_with_terminal_disposal(prices, quote, **changes)
    outcome = buy_and_hold_with_terminal_disposal(
        [100, 110], "100", acquisition_fee_rate="0.01", disposal_fee_rate="0.02", starting_base="1"
    )
    assert outcome["base_holdings"] == Decimal("1.99")
    assert outcome["final_quote_holdings"] == Decimal("214.522")
    assert outcome["fees_paid"] == Decimal("5.378")
