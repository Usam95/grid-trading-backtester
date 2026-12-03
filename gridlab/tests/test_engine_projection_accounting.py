"""Ticket 48: real engine fills drive Ticket-08 paired-cycle evidence."""

from __future__ import annotations

from decimal import Decimal

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, FillConfig, SlippageConfig
from gridlab.api.facade import BacktestSpec, _build_config
from gridlab.accounting import ManagedOrderState
from gridlab.core.actions import EngineAction, GridOrderIntent
from gridlab.core.enums import FillMode, Side
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.range import StaticRange
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.sizing import PercentEquitySizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing

from conftest import ds, make_candles


def _fixed_long_grid() -> GridStrategy:
    return GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=3,
        direction="long",
    )


def _accounting() -> GridProjectionAccounting:
    return GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket48",
            allocation_id="allocation:ticket48",
            base_asset="BTC",
            quote_asset="USDT",
            venue_quantity_step="0.00000001",
            venue_minimum_quantity="0.00000001",
        )
    )


def _accounting_without_venue_filters() -> GridProjectionAccounting:
    return GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket48-no-filters",
            allocation_id="allocation:ticket48-no-filters",
            base_asset="BTC",
            quote_asset="USDT",
            venue_quantity_step=None,
            venue_minimum_quantity=None,
        )
    )


def test_real_grid_buy_and_accepted_paired_sell_complete_one_ticket08_cycle():
    candles = make_candles([100.0, 90.0, 100.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = _accounting_without_venue_filters()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"),
        _fixed_long_grid(),
        accounting=accounting,
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert accounting.unavailable_reason is None
    assert result.allocation_projection is accounting.projection
    assert result.paired_cycle_evidence_available is True
    assert result.paired_cycle_evidence_unavailable_reason is None
    assert len(result.allocation_projection.completed_cycles) == 1

    cycle = result.allocation_projection.completed_cycles[0]
    assert cycle.acquisition_quote_quantity == 90
    assert cycle.proceeds_quote_quantity == 100
    assert cycle.realized_quote_result == 10
    assert cycle.replacement_order_id == "o3"

    origin_fill, paired_fill = [fill for fill in result.fills if fill.reason == "limit"]
    assert origin_fill.grid_provenance is not None
    assert origin_fill.grid_provenance.role == "origin_buy"
    assert paired_fill.grid_provenance is not None
    assert paired_fill.grid_provenance.role == "paired_sell"
    assert paired_fill.grid_provenance.origin_order_id == origin_fill.order_id
    assert paired_fill.grid_provenance.paired_obligation_id == cycle.pair_obligation_id


def test_base_asset_buy_fee_reduces_inventory_and_paired_sell_quantity():
    candles = make_candles([100.0, 90.0, 100.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        base_asset="BTC",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(maker=0.01, taker=0.0, buy_fee_asset="base"),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"),
        _fixed_long_grid(),
        accounting=accounting,
    )

    assert accounting.available, (
        accounting.unavailable_reason,
        [(fill.side, fill.qty, fill.fee_asset, fill.fee) for fill in result.fills],
        [item.paired_base_quantity for item in accounting.projection.pair_obligations],
    )
    origin, paired = [fill for fill in result.fills if fill.reason == "limit"]
    assert (origin.side, origin.qty, origin.fee_asset, origin.fee) == (
        Side.BUY, 1.0, "BTC", 0.01,
    )
    assert (paired.side, paired.qty, paired.fee_asset) == (Side.SELL, 0.99, "USDT")
    assert accounting.projection.balance("BTC") == 0
    assert accounting.projection.fee_paid("BTC") == Decimal("0.01")
    assert len(accounting.projection.completed_cycles) == 1
    assert accounting.projection.completed_cycles[0].realized_quote_result == Decimal("8.01")
    assert result.final_equity == 1008.01


def test_base_fee_policy_requires_declared_spot_assets_and_bounded_rate():
    with pytest.raises(ValueError, match="declared base asset"):
        BacktestConfig(fees=FeeConfig(buy_fee_asset="base"))
    with pytest.raises(ValueError, match="below one"):
        FeeConfig(maker=1.0, buy_fee_asset="base")
    config = _build_config(BacktestSpec(
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        fees={"maker": 0.001, "taker": 0.001, "buy_fee_asset": "base"},
    ))
    assert config.base_asset == "BTC"
    assert config.quote_currency == "EUR"
    assert config.fees.buy_fee_asset == "base"


def test_actual_order_decimal_scale_is_used_when_venue_filters_are_unavailable():
    candles = make_candles([100.0, 90.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = _accounting_without_venue_filters()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), _fixed_long_grid(), accounting=accounting
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert result.allocation_projection is not None
    origin = result.allocation_projection.managed_order("o1")
    assert str(origin.venue_quantity_step) == "0.1"
    assert origin.venue_minimum_quantity == 0
    origin_fill = next(fill for fill in result.fills if fill.order_id == "o1")
    assert origin_fill.grid_provenance is not None
    assert origin_fill.grid_provenance.quantity_precision_provenance == "simulation_float_roundtrip"


def test_real_grid_execution_completes_two_ticket08_cycles_without_ambiguous_binding():
    candles = make_candles([100.0, 90.0, 100.0, 90.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"),
        _fixed_long_grid(),
        accounting=accounting,
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None
    assert len(result.allocation_projection.completed_cycles) == 2
    assert [
        cycle.realized_quote_result for cycle in result.allocation_projection.completed_cycles
    ] == [
        10,
        10,
    ]


def test_adjacent_seed_buys_fill_in_downward_path_order_before_pairing():
    candles = make_candles([100.0, 90.0, 95.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=5,
        direction="long",
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert result.allocation_projection is not None
    initial_buy_fills = [
        fill
        for fill in result.fills
        if fill.grid_provenance is not None
        and fill.grid_provenance.role == "origin_buy"
    ][:2]
    assert [fill.price for fill in initial_buy_fills] == [95.0, 90.0]
    assert result.allocation_projection.managed_order("o2").state is ManagedOrderState.FILLED
    assert len(result.allocation_projection.completed_cycles) == 1


def test_replacement_acceptance_with_changed_percent_equity_size_fails_closed():
    candles = make_candles([100.0, 90.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=PercentEquitySizing(0.1),
        levels=3,
        direction="long",
    )
    accounting = _accounting_without_venue_filters()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting
    )

    assert accounting.available is False
    assert accounting.unavailable_reason == "accepted_replacement_order_contract_mismatch"
    assert result.paired_cycle_evidence_available is False


def test_projection_accounting_is_optional_for_non_grid_strategies():
    class NoOrders:
        def on_start(self, ctx):
            return []

        def on_bar(self, ctx):
            return []

        def on_finish(self, ctx):
            return []

    config = BacktestConfig(
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )
    result = BacktestEngine(config).run(ds(make_candles([100.0])), NoOrders())

    assert result.allocation_projection is None
    assert result.paired_cycle_evidence_available is False
    assert result.paired_cycle_evidence_unavailable_reason == "not_requested"


def test_projection_accounting_is_unavailable_when_no_candles_were_executed():
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds([], symbol="BTCUSDT"), _fixed_long_grid(), accounting=accounting
    )

    assert result.paired_cycle_evidence_available is False
    assert result.allocation_projection is None
    assert result.paired_cycle_evidence_unavailable_reason == "no_candles_executed"


def test_unprovenanced_inventory_fill_fails_cycle_projection_closed():
    class MarketBuy:
        def on_start(self, ctx):
            return [EngineAction.place_market(Side.BUY, 1.0)]

        def on_bar(self, ctx):
            return []

        def on_finish(self, ctx):
            return []

    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(make_candles([100.0]), symbol="BTCUSDT"), MarketBuy(), accounting=accounting
    )

    assert result.paired_cycle_evidence_available is False
    assert result.paired_cycle_evidence_unavailable_reason == (
        "unprovenanced_inventory_changing_fill"
    )


def test_rejected_initial_origin_buy_does_not_invalidate_cycle_projection():
    class RejectedGridBuy:
        def on_start(self, ctx):
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1000.0,
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:rejected",
                        rung_id="rung:buy",
                        paired_rung_id="rung:sell",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                )
            ]

        def on_bar(self, ctx):
            return []

        def on_finish(self, ctx):
            return []

    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(make_candles([100.0]), symbol="BTCUSDT"),
        RejectedGridBuy(),
        accounting=accounting,
    )

    assert result.paired_cycle_evidence_available is True
    assert result.paired_cycle_evidence_unavailable_reason is None


def test_rejected_seeded_sell_does_not_invalidate_cycle_projection():
    accounting = _accounting()
    accounting.rejected_order(
        GridOrderIntent(
            grid_plan_epoch_id="epoch:seed",
            rung_id="rung:sell",
            paired_rung_id="rung:buy",
            paired_price=90.0,
            role="seeded_sell",
        )
    )

    assert accounting.available is True


def test_rejected_paired_sell_for_existing_obligation_fails_closed():
    accounting = _accounting()
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    BacktestEngine(config).run(
        ds(make_candles([100.0, 90.0]), symbol="BTCUSDT"),
        _fixed_long_grid(),
        accounting=accounting,
    )
    obligation = accounting.projection.pair_obligations[0]

    accounting.rejected_order(
        GridOrderIntent(
            grid_plan_epoch_id=obligation.origin_epoch_id,
            rung_id=obligation.paired_rung_id,
            paired_rung_id=obligation.origin_rung_id,
            paired_price=100.0,
            role="paired_sell",
            origin_order_id=obligation.origin_order_id,
        )
    )

    assert accounting.available is False
    assert accounting.unavailable_reason == "grid_order_rejected"


def test_recenter_cancellation_closes_old_epoch_order_and_keeps_projection_available():
    class RecenterWithoutFills:
        def on_start(self, ctx):
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1.0,
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:old",
                        rung_id="rung:buy",
                        paired_rung_id="rung:sell",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                )
            ]

        def on_bar(self, ctx):
            if ctx.bar_index != 0:
                return []
            return [
                EngineAction.cancel_all(),
                EngineAction.place_limit(
                    Side.BUY,
                    80.0,
                    1.0,
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:new",
                        rung_id="rung:buy",
                        paired_rung_id="rung:sell",
                        paired_price=90.0,
                        role="origin_buy",
                    ),
                ),
            ]

        def on_finish(self, ctx):
            return []

    accounting = _accounting()
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )

    result = BacktestEngine(config).run(
        ds(make_candles([100.0]), symbol="BTCUSDT"),
        RecenterWithoutFills(),
        accounting=accounting,
    )

    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None
    old_order = result.allocation_projection.managed_order("o1")
    new_order = result.allocation_projection.managed_order("o2")
    assert old_order.grid_plan_epoch_id == "epoch:old"
    assert old_order.state is ManagedOrderState.CANCELLED
    assert new_order.grid_plan_epoch_id == "epoch:new"
    assert new_order.state is ManagedOrderState.ACTIVE
    assert result.allocation_projection.completed_cycles == ()


def test_partial_grid_fills_fail_closed_instead_of_fabricating_a_cycle():
    candles = make_candles([100.0, 90.0, 100.0, 100.0])
    for candle in candles:
        candle.volume = 0.25
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=1.0),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"),
        _fixed_long_grid(),
        accounting=accounting,
    )

    assert accounting.available is False
    assert accounting.unavailable_reason == "partial_grid_fills_are_not_supported"
    assert result.paired_cycle_evidence_available is False
    assert result.paired_cycle_evidence_unavailable_reason == (
        "partial_grid_fills_are_not_supported"
    )
    assert result.allocation_projection is None


def test_unbound_virtual_pair_obligation_fails_closed_at_end_of_run():
    class OriginBuyWithoutPairReaction:
        def on_start(self, ctx):
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1.0,
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:unbound",
                        rung_id="rung:buy",
                        paired_rung_id="rung:sell",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                )
            ]

        def on_bar(self, ctx):
            return []

        def on_finish(self, ctx):
            return []

    accounting = _accounting()
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )

    result = BacktestEngine(config).run(
        ds(make_candles([100.0, 90.0]), symbol="BTCUSDT"),
        OriginBuyWithoutPairReaction(),
        accounting=accounting,
    )

    assert result.paired_cycle_evidence_available is False
    assert result.paired_cycle_evidence_unavailable_reason == (
        "unbound_paired_order_obligation"
    )
    assert result.allocation_projection is None


def test_bootstrap_and_seeded_sell_do_not_become_completed_cycles():
    from gridlab.config.models import BootstrapConfig

    candles = make_candles([100.0, 110.0, 110.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        bootstrap=BootstrapConfig(base_fraction=0.5),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=3,
        direction="neutral",
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting
    )

    assert any(fill.reason == "bootstrap" for fill in result.fills)
    assert any(
        fill.side.value == "SELL"
        and fill.grid_provenance is not None
        and fill.grid_provenance.role == "seeded_sell"
        for fill in result.fills
    )
    assert accounting.available is True
    assert len(accounting.projection.completed_cycles) == 0
