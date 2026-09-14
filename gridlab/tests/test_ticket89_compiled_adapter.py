"""Ticket 89: deterministic small-book selection and bounded workspaces."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FillConfig
from gridlab.core.enums import FillMode, OrderStatus, OrderType, Side
from gridlab.core.models import Candle, Order
from gridlab.engine.compiled import (
    NUMBA_AVAILABLE,
    SMALL_ORDER_BOOK_MAX,
    CompiledMatcher,
    select_execution,
)
from gridlab.engine.engine import BacktestEngine
from tools.benchmark_ticket79 import (
    _QualificationStrategy,
    _config,
    _normalise_bars,
    _raw_bars,
)


def _candle() -> Candle:
    return Candle(
        timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.0,
        volume=10.0,
        index=0,
    )


def _order(index: int) -> Order:
    return Order(
        symbol="BTCUSDT",
        side=Side.BUY if index % 2 == 0 else Side.SELL,
        type=OrderType.LIMIT,
        qty=1.0,
        price=90.0 + index,
        id=f"o{index}",
        status=OrderStatus.OPEN,
        created_bar=-1,
    )


@pytest.mark.skipif(not NUMBA_AVAILABLE, reason="Ticket 89 requires the optional numba dependency")
def test_small_order_selection_is_reference_and_skips_kernel_startup() -> None:
    selection = select_execution(_config(), "compiled")
    matcher = selection.matcher
    assert matcher is not None
    assert selection.provenance.matcher_strategy.startswith("reference-small-order")

    assert matcher.prepare() == 0.0
    matches = matcher.match(
        (_order(0),),
        _candle(),
        bar_index=1,
        conservative=True,
        participation=None,
        slippage_fraction=0.0,
        fill_on_touch=True,
        fill_gaps_at_open=True,
    )

    assert matches == ()
    assert matcher.small_order_reference_calls == 1
    assert matcher.compiled_kernel_calls == 0
    assert matcher.cold_compile_seconds == 0.0
    assert matcher.buffer_allocation_seconds == 0.0


@pytest.mark.skipif(not NUMBA_AVAILABLE, reason="Ticket 89 requires the optional numba dependency")
def test_small_order_path_honors_per_call_fill_and_slippage_settings() -> None:
    selection = select_execution(_config(), "compiled")
    matcher = selection.matcher
    assert matcher is not None
    matcher.prepare()
    exact_limit = Order(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        qty=1.0,
        price=99.0,
        id="exact-limit",
        status=OrderStatus.OPEN,
        created_bar=-1,
    )

    assert matcher.match(
        (exact_limit,),
        _candle(),
        bar_index=1,
        conservative=True,
        participation=None,
        slippage_fraction=0.0,
        fill_on_touch=False,
        fill_gaps_at_open=True,
    ) == ()
    assert matcher.match(
        (exact_limit,),
        _candle(),
        bar_index=1,
        conservative=True,
        participation=None,
        slippage_fraction=0.0,
        fill_on_touch=True,
        fill_gaps_at_open=True,
    )[0].price == 99.0

    stop = Order(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.STOP,
        qty=1.0,
        stop_price=100.0,
        id="stop",
        status=OrderStatus.OPEN,
        created_bar=-1,
    )
    assert matcher.match(
        (stop,),
        _candle(),
        bar_index=1,
        conservative=True,
        participation=None,
        slippage_fraction=0.1,
        fill_on_touch=True,
        fill_gaps_at_open=True,
    )[0].price == pytest.approx(110.0)


@pytest.mark.skipif(not NUMBA_AVAILABLE, reason="Ticket 89 requires the optional numba dependency")
def test_large_order_workspace_is_reused_after_one_bounded_allocation() -> None:
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1_000.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    selected = select_execution(config, "compiled")
    matcher = selected.matcher
    assert isinstance(matcher, CompiledMatcher)
    matcher.prepare()
    orders = tuple(_order(index) for index in range(SMALL_ORDER_BOOK_MAX + 1))

    matcher.match(
        orders,
        _candle(),
        bar_index=1,
        conservative=True,
        participation=None,
        slippage_fraction=0.0,
        fill_on_touch=True,
        fill_gaps_at_open=True,
    )
    capacity = matcher._capacity
    order_types_id = id(matcher._order_types)
    allocation_seconds = matcher.buffer_allocation_seconds

    matcher.match(
        orders,
        _candle(),
        bar_index=2,
        conservative=True,
        participation=None,
        slippage_fraction=0.0,
        fill_on_touch=True,
        fill_gaps_at_open=True,
    )

    assert capacity == SMALL_ORDER_BOOK_MAX + 1
    assert id(matcher._order_types) == order_types_id
    assert matcher._capacity == capacity
    assert matcher.buffer_allocation_seconds == allocation_seconds
    assert matcher.compiled_kernel_calls == 2


@pytest.mark.parametrize("bars", [128, 2_000, 12_000])
@pytest.mark.skipif(not NUMBA_AVAILABLE, reason="Ticket 89 requires the optional numba dependency")
def test_short_representative_and_long_ranges_retain_economic_parity(bars: int) -> None:
    data = _normalise_bars(_raw_bars(bars, seed=89))
    reference = BacktestEngine(_config()).run(
        data,
        _QualificationStrategy(),
        execution="reference",
    )
    compiled = BacktestEngine(_config()).run(
        data,
        _QualificationStrategy(),
        execution="compiled",
    )

    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert compiled.fills == reference.fills
    assert compiled.closed_trades == reference.closed_trades
    assert compiled.events == reference.events
    assert compiled.final_base_holdings == reference.final_base_holdings
    assert compiled.execution_provenance.matcher_strategy.startswith(
        "reference-small-order"
    )
    assert compiled.timing.compiled_small_order_reference_calls == bars
    assert compiled.timing.compiled_kernel_calls == 0
    assert compiled.timing.compiled_cold_startup_seconds == 0.0


def test_reference_execution_provenance_remains_explicit() -> None:
    selection = select_execution(_config(), "reference")
    assert selection.matcher is None
    assert selection.provenance.selected_path == "reference"
    assert selection.provenance.matcher_strategy == (
        "python-reference-resting-order-resolution"
    )
    assert selection.provenance.as_dict()["matcher_strategy"] == (
        "python-reference-resting-order-resolution"
    )
