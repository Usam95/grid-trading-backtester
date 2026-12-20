"""Engine event loop: fills, eligibility modes, conservation, flatten, liquidation."""

from __future__ import annotations

from decimal import Decimal

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    BootstrapConfig,
    FeeConfig,
    FillConfig,
    MarginConfig,
    SlippageConfig,
)
from gridlab.core.actions import ActionType, EngineAction
from gridlab.core.enums import FillMode, MarketType, OrderType, PositionSide, Side
from gridlab.core.events import OrderPlacedEvent
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import Strategy

from engine_candles import ds, make_candles


class SeedOnceStrategy(Strategy):
    """Places a fixed set of orders on start, then does nothing."""

    def __init__(self, actions):
        self._actions = actions

    def on_start(self, ctx):
        return list(self._actions)

    def on_bar(self, ctx):
        return []


class FlattenAtEnd(SeedOnceStrategy):
    def on_finish(self, ctx):
        return [EngineAction.flatten()]


def _cfg(**kw):
    base = dict(initial_cash=1000.0, fees=FeeConfig(0.0, 0.0), slippage=SlippageConfig(0.0, 0.0))
    base.update(kw)
    return BacktestConfig(**base)


def test_spot_short_bootstrap_is_rejected_before_engine_run_side_effects():
    candles = make_candles([100.0, 101.0])

    class RunMustNotStart(Strategy):
        started = False

        def on_start(self, ctx):
            self.started = True
            raise AssertionError("strategy ran before invalid config was rejected")

        def on_bar(self, ctx):
            return []

    strategy = RunMustNotStart()
    result = None

    with pytest.raises(
        ValueError, match="^SPOT market cannot bootstrap a short position$"
    ):
        result = BacktestEngine(
            _cfg(
                bootstrap=BootstrapConfig(
                    base_fraction=0.5,
                    side=PositionSide.SHORT,
                )
            )
        ).run(ds(candles), strategy)

    assert strategy.started is False
    assert result is None


def test_spot_long_and_futures_short_bootstrap_configs_remain_valid():
    spot_long = _cfg(
        bootstrap=BootstrapConfig(base_fraction=0.5, side=PositionSide.LONG)
    )
    futures_short = _cfg(
        market_type=MarketType.FUTURES,
        bootstrap=BootstrapConfig(base_fraction=0.5, side=PositionSide.SHORT),
    )

    assert spot_long.bootstrap.side is PositionSide.LONG
    assert futures_short.bootstrap.side is PositionSide.SHORT


def test_futures_short_bootstrap_still_emits_a_bootstrap_sell_fill():
    result = BacktestEngine(
        _cfg(
            market_type=MarketType.FUTURES,
            bootstrap=BootstrapConfig(base_fraction=0.5, side=PositionSide.SHORT),
        )
    ).run(ds(make_candles([100.0, 100.0])), SeedOnceStrategy([]))

    assert len(result.fills) == 1
    assert result.fills[0].reason == "bootstrap"
    assert result.fills[0].side is Side.SELL
    assert result.fills[0].qty == pytest.approx(5.0)


def test_buy_limit_fills_next_bar_conservative():
    # Price path: 100 (seed), then dips to 95 on bar 1.
    candles = make_candles([100.0, 95.0, 96.0])
    strat = SeedOnceStrategy([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    # One buy fill at 95.
    assert len(res.fills) == 1
    assert res.fills[0].side is Side.BUY
    assert res.fills[0].price == pytest.approx(95.0)


def test_conservative_on_start_order_waits_for_the_candle_after_its_snapshot():
    # The initial rung is derived from candle 0's close. Its own wick cannot
    # fill it; the same level is eligible when candle 1 arrives.
    candles = make_candles([100.0, 100.0])
    candles[0].low = 94.0
    candles[1].low = 94.0

    class SeedFromSnapshot(Strategy):
        def on_start(self, ctx):
            return [EngineAction.place_limit(Side.BUY, ctx.candle.close - 5.0, 1.0)]

        def on_bar(self, ctx):
            return []

    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), SeedFromSnapshot())

    assert [fill.bar_index for fill in res.fills] == [1]


def test_conservative_fills_precede_observation_and_new_orders_wait_until_next_candle():
    candles = make_candles([100.0, 100.0, 100.0])
    for candle in candles:
        candle.low = 94.0

    class ObserveAndReplenish(Strategy):
        def on_start(self, ctx):
            return [EngineAction.place_limit(Side.BUY, 95.0, 1.0)]

        def on_bar(self, ctx):
            if ctx.bar_index == 0:
                assert ctx.fills_this_bar == ()
                assert ctx.account.base_inventory == 0.0
            elif ctx.bar_index == 1:
                assert [fill.bar_index for fill in ctx.fills_this_bar] == [1]
                assert ctx.account.base_inventory == pytest.approx(1.0)
                return [EngineAction.place_limit(Side.BUY, 95.0, 1.0)]
            elif ctx.bar_index == 2:
                assert [fill.bar_index for fill in ctx.fills_this_bar] == [2]
                assert ctx.account.base_inventory == pytest.approx(2.0)
            return []

    result = BacktestEngine(
        _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    ).run(ds(candles), ObserveAndReplenish())

    assert [fill.bar_index for fill in result.fills] == [1, 2]
    assert result.equity[0] == pytest.approx(1000.0)
    assert result.equity[1] == pytest.approx(1005.0)
    assert result.equity[2] == pytest.approx(1010.0)


def test_conservative_fill_eligibility_property_covers_varied_creation_bars_and_order_types():
    candles = make_candles([100.0] * 9)
    for candle in candles:
        candle.high = 120.0
        candle.low = 80.0

    class GeneratedRestingOrders(Strategy):
        def on_start(self, ctx):
            return [EngineAction.place_limit(Side.BUY, 95.0, 0.05)]

        def on_bar(self, ctx):
            if ctx.bar_index >= len(candles) - 1:
                return []
            order_type = (OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LIMIT)[
                ctx.bar_index % 3
            ]
            if order_type is OrderType.LIMIT:
                return [EngineAction.place_limit(Side.BUY, 95.0, 0.05)]
            if order_type is OrderType.STOP:
                return [EngineAction.place_stop(Side.SELL, 105.0, 0.05)]
            return [
                EngineAction(
                    ActionType.PLACE_ORDER,
                    side=Side.BUY,
                    order_type=OrderType.STOP_LIMIT,
                    price=100.0,
                    stop_price=105.0,
                    qty=0.05,
                )
            ]

    config = _cfg(
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        bootstrap=BootstrapConfig(base_fraction=0.5),
    )
    result = BacktestEngine(config).run(ds(candles), GeneratedRestingOrders())
    created_bar_by_order = {
        event.order_id: event.bar_index
        for event in result.events
        if isinstance(event, OrderPlacedEvent)
    }
    non_bootstrap_fills = [fill for fill in result.fills if fill.reason != "bootstrap"]

    assert len(non_bootstrap_fills) == len(created_bar_by_order)
    assert all(
        fill.bar_index > created_bar_by_order[fill.order_id]
        for fill in non_bootstrap_fills
    )
    assert all(
        fill.bar_index == created_bar_by_order[fill.order_id] + 1
        for fill in non_bootstrap_fills
    )


def test_flat_run_trade_pnl_equals_equity_change():
    # Buy at 95, sell at 105, flatten at end (already flat) -> equity == sum pnl.
    candles = make_candles([100.0, 95.0, 105.0, 100.0])
    strat = FlattenAtEnd(
        [
            EngineAction.place_limit(Side.BUY, 95.0, 1.0),
            EngineAction.place_limit(Side.SELL, 105.0, 1.0),
        ]
    )
    cfg = _cfg(fees=FeeConfig(0.001, 0.001), fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    equity_change = res.final_equity - res.initial_cash
    # SELL at 105 needs inventory from the BUY at 95; both should fill.
    sum_pnl = sum(t.pnl for t in res.closed_trades)
    assert equity_change == pytest.approx(sum_pnl, abs=1e-9)


def test_market_order_fills_immediately():
    candles = make_candles([100.0, 100.0])
    strat = SeedOnceStrategy([EngineAction.place_market(Side.BUY, 1.0)])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    assert len(res.fills) == 1
    assert res.fills[0].reason == "market"


def test_optimistic_fills_same_bar():
    # In optimistic mode an order placed on bar 0 can fill on bar 0.
    candles = make_candles([100.0, 100.0])
    candles[0].low = 94.0

    class SeedOnBar(Strategy):
        def __init__(self):
            self.done = False

        def on_bar(self, ctx):
            if not self.done:
                self.done = True
                return [EngineAction.place_limit(Side.BUY, 95.0, 1.0)]
            return []

    cfg = _cfg(fill=FillConfig(mode=FillMode.OPTIMISTIC))
    res = BacktestEngine(cfg).run(ds(candles), SeedOnBar())
    assert len(res.fills) == 1


def test_optimistic_on_start_order_keeps_same_bar_eligibility():
    candles = make_candles([100.0, 100.0])
    candles[0].low = 94.0
    strategy = SeedOnceStrategy([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])
    cfg = _cfg(fill=FillConfig(mode=FillMode.OPTIMISTIC))

    res = BacktestEngine(cfg).run(ds(candles), strategy)

    assert [fill.bar_index for fill in res.fills] == [0]


def test_spot_sell_seed_without_inventory_is_rejected():
    candles = make_candles([100.0, 105.0])
    candles[1].high = 106.0
    strat = SeedOnceStrategy([EngineAction.place_limit(Side.SELL, 105.0, 1.0)])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    assert len(res.fills) == 0
    assert res.rejections.get("insufficient_base", 0) >= 1


def test_bootstrap_inventory_enables_sell():
    from gridlab.config.models import BootstrapConfig

    candles = make_candles([100.0, 105.0])
    candles[1].high = 106.0
    strat = SeedOnceStrategy([EngineAction.place_limit(Side.SELL, 105.0, 1.0)])
    cfg = _cfg(
        fill=FillConfig(mode=FillMode.CONSERVATIVE), bootstrap=BootstrapConfig(base_fraction=0.5)
    )
    res = BacktestEngine(cfg).run(ds(candles), strat)
    # Bootstrap remains an independent candle-0 open-price acquisition. The
    # strategy's on_start sell is derived from candle 0 and waits until bar 1.
    bootstrap = next(f for f in res.fills if f.reason == "bootstrap")
    sell = next(f for f in res.fills if f.side is Side.SELL and f.reason == "limit")
    assert bootstrap.bar_index == 0
    assert bootstrap.price == pytest.approx(candles[0].open)
    assert sell.bar_index == 1


def test_engine_result_reports_executed_quote_turnover_by_fill_role():
    """Turnover comes from actual bootstrap, ordinary, and terminal fills."""
    from gridlab.config.models import BootstrapConfig

    candles = make_candles([100.0, 125.0])
    strategy = FlattenAtEnd([EngineAction.place_market(Side.BUY, 2.0)])
    cfg = _cfg(
        initial_cash=1000.0,
        fees=FeeConfig(0.01, 0.01),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        bootstrap=BootstrapConfig(base_fraction=0.1),
    )

    result = BacktestEngine(cfg).run(ds(candles), strategy)

    # Bootstrap: 1 x 100; ordinary market fill: 2 x 100; terminal flatten:
    # 3 x 125. Fees are deliberately excluded from quote notional.
    assert result.executed_quote_notional == pytest.approx(675.0)
    assert result.bootstrap_executed_quote_notional == pytest.approx(100.0)
    assert result.strategy_or_other_executed_quote_notional == pytest.approx(200.0)
    assert result.flatten_or_margin_liquidation_executed_quote_notional == pytest.approx(375.0)
    assert result.executed_quote_notional == pytest.approx(
        result.bootstrap_executed_quote_notional
        + result.strategy_or_other_executed_quote_notional
        + result.flatten_or_margin_liquidation_executed_quote_notional
    )
    assert result.turnover_ratio == pytest.approx(0.675)


def test_effective_order_high_water_counts_only_accepted_open_orders():
    candles = make_candles([100.0, 100.0])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    one = BacktestEngine(cfg).run(
        ds(candles), SeedOnceStrategy([EngineAction.place_limit(Side.BUY, 90.0, 0.01)])
    )
    several = BacktestEngine(cfg).run(
        ds(make_candles([100.0, 100.0])),
        SeedOnceStrategy([
            EngineAction.place_limit(Side.BUY, 90.0, 0.01),
            EngineAction.place_limit(Side.BUY, 89.0, 0.01),
            EngineAction.place_limit(Side.BUY, 88.0, 0.01),
            EngineAction.place_limit(Side.BUY, 87.0, 1_000_000_000.0),
        ]),
    )
    assert one.max_concurrent_effective_orders == 1
    assert several.max_concurrent_effective_orders == 3


def test_execution_metrics_are_preserved_by_public_facade():
    from gridlab.api.facade import result_to_dict

    result = BacktestEngine(_cfg()).run(
        ds(make_candles([100.0, 100.0])),
        SeedOnceStrategy([EngineAction.place_market(Side.BUY, 1.0)]),
    )
    payload = result_to_dict(result, {}, {})
    assert payload["executed_quote_notional"] == pytest.approx(result.executed_quote_notional)
    assert payload["turnover_ratio"] == pytest.approx(result.turnover_ratio)
    assert payload["max_concurrent_effective_orders"] == result.max_concurrent_effective_orders


def test_engine_turnover_changes_with_the_executed_fill_path():
    candles = make_candles([100.0, 125.0])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))

    one_unit_run = BacktestEngine(cfg).run(
        ds(candles), FlattenAtEnd([EngineAction.place_market(Side.BUY, 1.0)])
    )
    two_unit_run = BacktestEngine(cfg).run(
        ds(candles), FlattenAtEnd([EngineAction.place_market(Side.BUY, 2.0)])
    )

    assert one_unit_run.executed_quote_notional == pytest.approx(225.0)
    assert two_unit_run.executed_quote_notional == pytest.approx(450.0)
    assert one_unit_run.turnover_ratio == pytest.approx(0.225)
    assert two_unit_run.turnover_ratio == pytest.approx(0.45)
    assert two_unit_run.executed_quote_notional > one_unit_run.executed_quote_notional


def test_engine_reports_retained_base_holdings_separately_from_a_flat_end_state():
    """End-of-run holdings are not evidence of canonical terminal disposal."""
    candles = make_candles([100.0, 125.0])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))

    retained = BacktestEngine(cfg).run(
        ds(candles), SeedOnceStrategy([EngineAction.place_market(Side.BUY, 1.0)])
    )
    flat = BacktestEngine(cfg).run(
        ds(candles), FlattenAtEnd([EngineAction.place_market(Side.BUY, 1.0)])
    )

    assert retained.final_base_holdings == pytest.approx(1.0)
    assert retained.end_of_run_base_holdings_status == "retained_base_holdings"
    assert flat.final_base_holdings == pytest.approx(0.0)
    assert flat.end_of_run_base_holdings_status == "no_remaining_base_holdings"


def test_engine_preserves_a_tiny_nonzero_base_residual_as_retained_holdings():
    candles = make_candles([100.0])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))

    result = BacktestEngine(cfg).run(
        ds(candles),
        SeedOnceStrategy([EngineAction.place_market(Side.BUY, 1e-16)]),
    )

    assert result.final_base_holdings == Decimal("1E-16")
    assert result.end_of_run_base_holdings_status == "retained_base_holdings"


def test_futures_liquidation_triggers():
    # 10x long, price crashes -> liquidation.
    candles = make_candles([100.0, 100.0, 50.0])
    candles[2].low = 50.0
    strat = SeedOnceStrategy([EngineAction.place_market(Side.BUY, 5.0)])
    cfg = BacktestConfig(
        initial_cash=100.0,
        market_type=MarketType.FUTURES,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        margin=MarginConfig(leverage=10.0, maintenance_margin_frac=0.005),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    res = BacktestEngine(cfg).run(ds(candles), strat)
    assert res.liquidated
