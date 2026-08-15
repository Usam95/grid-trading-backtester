"""Engine event loop: fills, eligibility modes, conservation, flatten, liquidation."""

from __future__ import annotations

from decimal import Decimal

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, FillConfig, MarginConfig, SlippageConfig
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, MarketType, Side
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import Strategy

from conftest import ds, make_candles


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


def test_conservative_does_not_fill_on_seed_bar_if_only_seed_bar_touches():
    # Bar 0 already touches 95 but order seeded "before" bar 0 (created_bar=-1)
    # so it IS eligible on bar 0 in conservative mode (seeds are pre-bar).
    candles = make_candles([100.0, 100.0])
    candles[0].low = 94.0  # bar 0 dips to 94
    strat = SeedOnceStrategy([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])
    cfg = _cfg(fill=FillConfig(mode=FillMode.CONSERVATIVE))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    assert len(res.fills) == 1  # seed eligible on bar 0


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
    # bootstrap buy + the sell
    assert any(f.reason == "bootstrap" for f in res.fills)
    assert any(f.side is Side.SELL and f.reason == "limit" for f in res.fills)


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
