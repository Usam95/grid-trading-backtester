"""Compare the resting-order kernel, its Python body and the reference matcher."""

from datetime import datetime, timezone
from math import nextafter

import numpy as np
import pytest

from gridlab.config.models import FillConfig, SlippageConfig
from gridlab.core.enums import Liquidity, OrderStatus, OrderType, Side
from gridlab.core.models import Candle, Order
from gridlab.engine.compiled import (
    NUMBA_AVAILABLE,
    SMALL_ORDER_BOOK_MAX,
    CompiledMatcher,
    CompiledOrderMatch,
    _match_resting_orders,
)
from gridlab.execution.slippage import SlippageModel

pytestmark = pytest.mark.skipif(not NUMBA_AVAILABLE, reason="Numba is an optional dependency")


def _bar(close: float, volume: float) -> Candle:
    return Candle(
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        open=100.0,
        high=105.0,
        low=95.0,
        close=close,
        volume=volume,
        index=7,
    )


def _book() -> list[Order]:
    buy, sell = Side.BUY, Side.SELL
    limit, stop, both = OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LIMIT
    return [
        Order("ETHUSDT", buy, limit, 2, price=95),
        Order("ETHUSDT", sell, limit, 2, price=105),
        Order("ETHUSDT", buy, stop, 2, stop_price=105),
        Order("ETHUSDT", sell, stop, 2, stop_price=95),
        Order("ETHUSDT", buy, limit, 2, price=102),
        Order("ETHUSDT", sell, limit, 2, price=98),
        Order("ETHUSDT", buy, stop, 2, stop_price=98),
        Order("ETHUSDT", sell, stop, 2, stop_price=102),
        Order("ETHUSDT", buy, both, 2, price=95, stop_price=104),
        Order("ETHUSDT", sell, both, 2, price=105, stop_price=96),
        Order("ETHUSDT", buy, both, 2, stop_price=103),
        Order("ETHUSDT", sell, both, 2, stop_price=97),
        Order("ETHUSDT", buy, limit, 2, price=100, created_bar=7),
        Order("ETHUSDT", sell, OrderType.MARKET, 2),
        Order("ETHUSDT", buy, limit, 2, price=99, filled_qty=2, status=OrderStatus.FILLED),
        Order("ETHUSDT", buy, limit, 2, price=nextafter(95, 0)),
        Order("ETHUSDT", sell, limit, 2, price=nextafter(105, 110)),
        Order("ETHUSDT", buy, stop, 2, stop_price=nextafter(105, 110)),
        Order("ETHUSDT", sell, both, 2, price=100, stop_price=nextafter(95, 0)),
        Order("ETHUSDT", buy, both, 2, price=94, stop_price=104),
        Order("ETHUSDT", sell, both, 2, price=106, stop_price=96),
        Order(
            "ETHUSDT",
            buy,
            limit,
            2,
            price=nextafter(95, 100),
            status=OrderStatus.PARTIALLY_FILLED,
            filled_qty=1.75,
        ),
        Order("ETHUSDT", sell, limit, 2, price=nextafter(105, 100)),
    ]


def _kernel_matches(kernel, orders, bar, cfg, conservative, fraction):
    """Provide fresh native buffers so neither invocation can reuse the other's results."""
    n = len(orders)
    codes = {OrderType.LIMIT: 0, OrderType.STOP: 1, OrderType.STOP_LIMIT: 2, OrderType.MARKET: 3}
    indices = np.full(n, -1, dtype=np.int64)
    prices = np.full(n, np.nan)
    quantities = np.full(n, np.nan)
    liquidity = np.full(n, -1, dtype=np.int8)
    reasons = np.full(n, -1, dtype=np.int8)
    count = kernel(
        np.array([codes[o.type] for o in orders], dtype=np.int8),
        np.array([1 if o.side is Side.BUY else -1 for o in orders], dtype=np.int8),
        np.array([o.price for o in orders], dtype=np.float64),
        np.array([o.stop_price for o in orders], dtype=np.float64),
        np.array([o.remaining_qty for o in orders], dtype=np.float64),
        np.array([o.created_bar for o in orders], dtype=np.int64),
        bar.open,
        bar.high,
        bar.low,
        bar.close,
        bar.volume,
        bar.index,
        int(conservative),
        int(cfg.fill_on_touch),
        int(cfg.fill_gaps_at_open),
        -1.0 if cfg.participation is None else cfg.participation,
        fraction,
        np.empty(n, dtype=np.int64),
        np.empty(n, dtype=np.int64),
        indices,
        prices,
        quantities,
        liquidity,
        reasons,
    )
    assert 0 <= count <= n
    assert np.all(indices[count:] == -1)
    assert len(set(indices[:count])) == count
    return tuple(
        CompiledOrderMatch(
            int(indices[i]),
            float(prices[i]),
            float(quantities[i]),
            {0: Liquidity.MAKER, 1: Liquidity.TAKER}[int(liquidity[i])],
            {0: "limit", 1: "stop", 2: "stop_limit"}[int(reasons[i])],
        )
        for i in range(count)
    )


def _parity(matcher, orders, bar, cfg, conservative, slip):
    expected = matcher._match_small_order_reference(
        orders,
        bar,
        bar_index=bar.index,
        conservative=conservative,
        participation=cfg.participation,
        fill_config=cfg,
        slippage=slip,
    )
    args = (orders, bar, cfg, conservative, slip.total_frac)
    assert _kernel_matches(_match_resting_orders.py_func, *args) == expected
    assert _kernel_matches(_match_resting_orders, *args) == expected
    assert _match_resting_orders.nopython_signatures
    assert (
        matcher.match(
            orders,
            bar,
            bar_index=bar.index,
            conservative=conservative,
            participation=cfg.participation,
            slippage_fraction=slip.total_frac,
            fill_on_touch=cfg.fill_on_touch,
            fill_gaps_at_open=cfg.fill_gaps_at_open,
        )
        == expected
    )
    return expected


@pytest.mark.parametrize("close", [99.0, 100.0, 101.0])
@pytest.mark.parametrize("touch", [False, True])
@pytest.mark.parametrize("gaps", [False, True])
@pytest.mark.parametrize("conservative", [False, True])
def test_resting_fill_prices_trigger_order_and_participation(close, touch, gaps, conservative):
    cfg = FillConfig(fill_on_touch=touch, fill_gaps_at_open=gaps, participation=0.25)
    slip = SlippageModel(SlippageConfig(spread_frac=0.002, impact_frac=0.003))
    matcher = CompiledMatcher(cfg, slip)
    matcher.prepare()
    matches = _parity(matcher, _book(), _bar(close, 3.0), cfg, conservative, slip)
    assert matcher.compiled_kernel_calls == 1
    # Equal trigger prices preserve input order, including across order types.
    high = [5, 6, 10] + ([8] if touch else []) + [22] + ([1] if touch else []) + [2]
    low = [4, 7] + ([] if conservative else [12]) + [11] + ([9] if touch else []) + [21]
    low += ([0] if touch else []) + [3]
    assert [m.order_index for m in matches] == (high + low if close <= 100 else low + high)
    by_id = {m.order_index: m for m in matches}
    assert all(m.qty == (0.25 if m.order_index == 21 else 0.75) for m in matches)
    for i, reference in [(2, 105), (3, 95), (6, 100), (7, 100)]:
        adverse = 1.005 if i in (2, 6) else 0.995
        assert by_id[i] == CompiledOrderMatch(i, reference * adverse, 0.75, Liquidity.TAKER, "stop")
    for i, level in [(4, 102), (5, 98), (10, 103), (11, 97)]:
        assert by_id[i].price == (100 if gaps else level)
        assert by_id[i].liquidity is (Liquidity.MAKER if i < 10 else Liquidity.TAKER)


def test_threshold_and_reused_buffers_preserve_exact_remaining_quantities():
    slip = SlippageModel(SlippageConfig(spread_frac=0, impact_frac=0))
    matcher = CompiledMatcher(FillConfig(), SlippageModel(SlippageConfig()))
    matcher.prepare()
    book = _book()
    threshold = SMALL_ORDER_BOOK_MAX
    for count in (0, threshold, threshold + 1, len(book), threshold + 1, threshold):
        for volume, participation in ((0.0, 0.1), (10.0, None)):
            cfg = FillConfig(
                fill_on_touch=False, fill_gaps_at_open=False, participation=participation
            )
            matches = _parity(matcher, book[:count], _bar(100.0, volume), cfg, True, slip)
            assert all(m.qty == book[m.order_index].remaining_qty for m in matches)
            assert all(
                m.price == (105 if m.order_index == 2 else 95)
                for m in matches
                if m.order_index in (2, 3)
            )
    assert matcher.small_order_reference_calls == 4
    assert matcher.compiled_kernel_calls == 6


def test_positive_volume_cap_rounding_to_zero_does_not_emit_zero_quantity_fills():
    cfg = FillConfig(participation=0.25)
    slip = SlippageModel(SlippageConfig())
    matcher = CompiledMatcher(cfg, slip)
    book = _book()
    bar = _bar(100.0, nextafter(0.0, 1.0))
    with pytest.raises(RuntimeError, match="prepared before replay"):
        matcher.match(
            book,
            bar,
            bar_index=bar.index,
            conservative=True,
            participation=cfg.participation,
            slippage_fraction=slip.total_frac,
            fill_on_touch=True,
            fill_gaps_at_open=True,
        )
    matcher.prepare()
    assert matcher.prepare() == 0.0
    for count in (SMALL_ORDER_BOOK_MAX, SMALL_ORDER_BOOK_MAX + 1):
        assert _parity(matcher, book[:count], bar, cfg, True, slip) == ()
        # A zero-volume candle disables the cap. A positive volume whose
        # cap underflows must still suppress the fill on either side of the threshold.
        uncapped = _parity(matcher, book[:count], _bar(100.0, 0.0), cfg, True, slip)
        assert len(uncapped) == count
        assert all(m.qty == 2.0 for m in uncapped)


def test_cancelled_order_with_remaining_quantity_stays_inactive_across_threshold():
    cfg = FillConfig()
    slip = SlippageModel(SlippageConfig())
    matcher = CompiledMatcher(cfg, slip)
    matcher.prepare()
    bar = _bar(100.0, 10.0)
    cancelled = Order(
        "ETHUSDT",
        Side.BUY,
        OrderType.LIMIT,
        2.0,
        price=100.0,
        filled_qty=0.25,
        status=OrderStatus.CANCELLED,
    )
    untouched = [
        Order("ETHUSDT", Side.BUY, OrderType.LIMIT, 1.0, price=90.0)
        for _ in range(SMALL_ORDER_BOOK_MAX - 1)
    ]
    active = Order("ETHUSDT", Side.SELL, OrderType.LIMIT, 1.0, price=101.0)
    assert cancelled.remaining_qty == 1.75 and not cancelled.is_active
    expected = (CompiledOrderMatch(1, 101.0, 1.0, Liquidity.MAKER, "limit"),)
    for book in ([cancelled, active, *untouched[:-1]], [cancelled, active, *untouched]):
        assert (
            matcher.match(
                book,
                bar,
                bar_index=bar.index,
                conservative=True,
                participation=None,
                slippage_fraction=slip.total_frac,
                fill_on_touch=True,
                fill_gaps_at_open=True,
            )
            == expected
        )
    assert matcher.small_order_reference_calls == matcher.compiled_kernel_calls == 1
