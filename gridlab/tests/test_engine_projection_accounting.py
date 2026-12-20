"""Ticket 48: real engine fills drive Ticket-08 paired-cycle evidence."""

from __future__ import annotations

from decimal import Decimal

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, FillConfig, SlippageConfig
from gridlab.api.facade import BacktestSpec, _build_config
from gridlab.accounting import (
    ManagedOrderState,
    apply_posting_batch,
    bind_replacement_order_batch,
    suppress_replacement_order_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.core.actions import EngineAction, GridOrderIntent
from gridlab.core.enums import FillMode, Side
from gridlab.core.models import Candle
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

from engine_candles import ds, make_candles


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
    assert result.paired_cycle_evidence_available is True, (
        accounting.unavailable_reason,
        len(result.fills),
        len(accounting.projection.completed_cycles),
    )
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


def test_same_bar_pair_binding_is_not_invalidated_by_earlier_replacement_intent():
    class SameBarFillReaction:
        def on_start(self, ctx):
            epoch_id = "epoch:same-bar-binding"
            actions = [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1.0,
                    client_tag="grid:1",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:1",
                        paired_rung_id="rung:2",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                ),
                EngineAction.place_limit(
                    Side.SELL,
                    110.0,
                    1.0,
                    client_tag="grid:3",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:3",
                        paired_rung_id="rung:2",
                        paired_price=100.0,
                        role="seeded_sell",
                    ),
                ),
            ]
            return actions

        def on_bar(self, ctx):
            if not ctx.fills_this_bar:
                return []
            epoch_id = "epoch:same-bar-binding"
            assert [fill.side for fill in ctx.fills_this_bar] == [Side.SELL, Side.BUY]
            buy_fill = next(fill for fill in ctx.fills_this_bar if fill.side is Side.BUY)
            # The engine's adverse candle path reports the seeded sell before
            # the origin buy. The fill reaction therefore submits this new
            # origin buy before binding the buy fill's paired rung sell.
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    80.0,
                    1.0,
                    client_tag="grid:0",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:0",
                        paired_rung_id="rung:1",
                        paired_price=90.0,
                        role="origin_buy",
                    ),
                ),
                EngineAction.place_limit(
                    Side.SELL,
                    100.0,
                    buy_fill.qty,
                    client_tag="grid:2",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:2",
                        paired_rung_id="rung:1",
                        paired_price=buy_fill.price,
                        role="paired_sell",
                        origin_order_id=buy_fill.order_id,
                    ),
                ),
            ]

        def on_finish(self, ctx):
            return []

    from gridlab.config.models import BootstrapConfig

    candles = make_candles([100.0, 90.0])
    candles[1] = Candle(
        timestamp=candles[1].timestamp,
        open=100.0,
        high=120.0,
        low=80.0,
        close=90.0,
        volume=1000.0,
        index=1,
    )
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        bootstrap=BootstrapConfig(base_fraction=0.5),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), SameBarFillReaction(), accounting=accounting
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None


def test_missing_same_bar_pair_order_still_fails_at_action_batch_boundary():
    class MissingPairReaction:
        def on_start(self, ctx):
            epoch_id = "epoch:missing-same-bar-pair"
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1.0,
                    client_tag="grid:1",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:1",
                        paired_rung_id="rung:2",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                ),
                EngineAction.place_limit(
                    Side.SELL,
                    110.0,
                    1.0,
                    client_tag="grid:3",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id="rung:3",
                        paired_rung_id="rung:2",
                        paired_price=100.0,
                        role="seeded_sell",
                    ),
                ),
            ]

        def on_bar(self, ctx):
            if not ctx.fills_this_bar:
                return []
            assert [fill.side for fill in ctx.fills_this_bar] == [Side.SELL, Side.BUY]
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    80.0,
                    1.0,
                    client_tag="grid:0",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:missing-same-bar-pair",
                        rung_id="rung:0",
                        paired_rung_id="rung:1",
                        paired_price=90.0,
                        role="origin_buy",
                    ),
                )
            ]

        def on_finish(self, ctx):
            return []

    from gridlab.config.models import BootstrapConfig

    candles = make_candles([100.0, 90.0])
    candles[1] = Candle(
        timestamp=candles[1].timestamp,
        open=100.0,
        high=120.0,
        low=80.0,
        close=90.0,
        volume=1000.0,
        index=1,
    )
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        bootstrap=BootstrapConfig(base_fraction=0.5),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), MissingPairReaction(), accounting=accounting
    )

    assert accounting.available is False
    assert accounting.unavailable_reason == "unbound_paired_order_obligation"
    assert result.paired_cycle_evidence_available is False


def test_completed_cycle_without_transition_replacement_intent_stays_unavailable():
    class CycleThenNoReplacement:
        def on_start(self, ctx):
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    90.0,
                    1.0,
                    client_tag="grid:0",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:transition-cycle",
                        rung_id="rung:0",
                        paired_rung_id="rung:1",
                        paired_price=100.0,
                        role="origin_buy",
                    ),
                )
            ]

        def on_bar(self, ctx):
            if not ctx.fills_this_bar:
                return []
            fill = ctx.fills_this_bar[0]
            if fill.side is not Side.BUY:
                # Models an epoch-transition boundary that does not issue the
                # completed cycle's original-epoch replacement buy.
                return []
            return [
                EngineAction.place_limit(
                    Side.SELL,
                    100.0,
                    fill.qty,
                    client_tag="grid:1",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:transition-cycle",
                        rung_id="rung:1",
                        paired_rung_id="rung:0",
                        paired_price=fill.price,
                        role="paired_sell",
                        origin_order_id=fill.order_id,
                    ),
                )
            ]

        def on_finish(self, ctx):
            return []

    candles = make_candles([100.0, 90.0, 105.0])
    candles[2] = Candle(
        timestamp=candles[2].timestamp,
        open=90.0,
        high=110.0,
        low=90.0,
        close=105.0,
        volume=1000.0,
        index=2,
    )
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(
        ds(candles, symbol="BTCUSDT"), CycleThenNoReplacement(), accounting=accounting
    )

    assert len(accounting.projection.completed_cycles) == 1
    replacement_id = accounting.projection.completed_cycles[0].replacement_order_id
    replacement = accounting.projection.managed_order(replacement_id)
    assert replacement.state is ManagedOrderState.ACTIVE
    assert accounting.available is False
    assert accounting.unavailable_reason == "unbound_paired_order_obligation"
    assert result.paired_cycle_evidence_available is False


def test_regime_buy_policy_remains_closed_when_snapshot_evidence_is_missing():
    from types import SimpleNamespace

    from gridlab.config.regime import RegimeAdaptationConfig
    from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy

    policy = RegimeAwareTransitionPolicy(RegimeAdaptationConfig())
    context = SimpleNamespace(
        candle=SimpleNamespace(extra={"regime_state": "UNCERTAIN"}, timestamp=None),
        bar_index=0,
    )

    assert policy.allow(Side.BUY, context) is False
    assert policy.replacement_buy_denial(context) is None
    policy.snapshots = [
        SimpleNamespace(
            schema_version="regime-indicator-snapshot/v1",
            bar_index=0,
            timestamp=None,
            state="RANGE_NORMAL",
            classifier_version="regime-indicator-classifier/v2",
        )
    ]
    assert policy.allow(Side.BUY, context) is False
    assert policy.replacement_buy_denial(context) is None
    context.candle.extra["regime_state"] = "RANGE_NORMAL"
    assert policy.allow(Side.BUY, context) is True
    context.candle.extra["regime_state"] = "UNKNOWN"
    assert policy.allow(Side.BUY, context) is False
    context.candle.extra.clear()
    assert policy.allow(Side.BUY, context) is True
    assert policy.allow(Side.SELL, context) is True
    from gridlab.accounting.allocation import _order_transition_allowed

    assert _order_transition_allowed(ManagedOrderState.SUPPRESSED, ManagedOrderState.ACTIVE) is False


def test_precomputed_regime_snapshot_seeds_buy_without_candle_extra():
    from dataclasses import replace

    from gridlab.config.regime import RegimeAdaptationConfig
    from gridlab.indicators.regime import classify_regime_snapshots
    from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy

    candles = make_candles([100.0, 100.0])
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    policy = RegimeAwareTransitionPolicy(RegimeAdaptationConfig())
    snapshots = tuple(
        replace(snapshot, state="RANGE_NORMAL")
        for snapshot in classify_regime_snapshots(candles, policy.regime.indicators)
    )
    policy.prepare_run(candles, config, precomputed_snapshots=snapshots)
    strategy = GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=3,
        direction="long",
        filter_policy=policy,
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting)

    assert all("regime_state" not in candle.extra for candle in candles)
    assert any(
        item.side == "BUY" and item.state is ManagedOrderState.ACTIVE
        for item in accounting.projection.managed_orders
    )
    assert len(result.fills) == 0


def test_real_regime_policy_refusal_is_explicitly_bound_to_cycle_fill_and_position(tmp_path):
    from dataclasses import replace
    from gridlab.config.regime import RegimeAdaptationConfig
    from gridlab.indicators.regime import classify_regime_snapshots
    from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy

    candles = make_candles([100.0, 90.0, 105.0])
    candles[2] = Candle(
        timestamp=candles[2].timestamp,
        open=90.0,
        high=110.0,
        low=90.0,
        close=105.0,
        volume=1000.0,
        index=2,
        extra={"regime_state": "UNCERTAIN"},
    )
    candles[0].extra["regime_state"] = "RANGE_NORMAL"
    candles[1].extra["regime_state"] = "RANGE_NORMAL"
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    policy = RegimeAwareTransitionPolicy(RegimeAdaptationConfig())
    snapshots = classify_regime_snapshots(candles, policy.regime.indicators)
    snapshots = tuple(
        replace(snapshot, state=state)
        for snapshot, state in zip(
            snapshots, ("RANGE_NORMAL", "RANGE_NORMAL", "UNCERTAIN"), strict=True
        )
    )
    policy.prepare_run(
        candles,
        config,
        precomputed_snapshots=snapshots,
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=3,
        direction="long",
        filter_policy=policy,
    )
    class RecordingAccounting(GridProjectionAccounting):
        def __init__(self, context):
            super().__init__(context)
            self.batches = []

        def _apply(self, batch):
            super()._apply(batch)
            if self.available and self.projection.last_batch == batch:
                self.batches.append(batch)

    accounting = RecordingAccounting(_accounting().context)

    result = BacktestEngine(config).run(ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting)

    assert result.paired_cycle_evidence_available is True
    assert len(accounting.projection.completed_cycles) == 1
    cycle = accounting.projection.completed_cycles[0]
    replacement = accounting.projection.managed_order(cycle.replacement_order_id)
    assert replacement.state is ManagedOrderState.SUPPRESSED
    assert accounting._accepted_managed_order_ids.isdisjoint({cycle.replacement_order_id})
    assert len(accounting.projection.replacement_suppressions) == 1
    suppression = accounting.projection.replacement_suppressions[0]
    causal_fill = next(fill for fill in accounting.projection.fills if fill.fill_id == suppression.causal_fill_id)
    assert causal_fill.order_id == suppression.causal_order_id
    assert causal_fill.paired_obligation_id == cycle.pair_obligation_id
    assert suppression.policy_id == "regime-aware-filter/v1"
    assert suppression.reason == "adaptation_policy_blocks_exposure_increasing_buy"
    assert suppression.observed_state == "UNCERTAIN"
    assert suppression.processing_position == accounting.projection.processing_position
    assert accounting.projection.last_batch.replacement_suppression_evidence == suppression
    assert apply_posting_batch(accounting.projection, accounting.projection.last_batch) == accounting.projection
    with pytest.raises(ValueError, match="policy decision identity"):
        replace(suppression, policy_decision_id="forged")
    with pytest.raises(ValueError, match="immutable contract"):
        apply_posting_batch(
            accounting.projection,
            bind_replacement_order_batch(
                run_id=accounting.context.run_id,
                allocation_id=accounting.context.allocation_id,
                grid_plan_epoch_id=cycle.origin_epoch_id,
                source_event_id="engine:late-bind-after-suppression",
                event_time=DomainTime(candles[-1].timestamp),
                processing_position=accounting.projection.processing_position + 1,
                cycle_id=cycle.cycle_id,
                accepted_order_id="late-accepted-order",
            ),
        )
    from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection, _encode_batch, _encode_projection

    assert _decode_batch(_encode_batch(accounting.projection.last_batch)) == accounting.projection.last_batch
    assert _decode_projection(_encode_projection(accounting.projection)) == accounting.projection
    from gridlab.persistence.allocation_journal import SQLiteAllocationJournal

    journal = SQLiteAllocationJournal(
        tmp_path / "suppression-journal.sqlite3",
        accounting.context.run_id,
        accounting.context.allocation_id,
    )
    for batch in accounting.batches:
        journal.append(batch)
    assert journal.projection() == accounting.projection
    assert journal.rebuild_projection() == accounting.projection
    assert journal.replay() == tuple(accounting.batches)

    bound_cycle = replace(cycle, replacement_order_id="accepted-replacement")
    bound_order = replace(replacement, order_id="accepted-replacement", state=ManagedOrderState.ACTIVE)
    bound_projection = replace(
        accounting.projection,
        completed_cycles=(bound_cycle,),
        managed_orders=tuple(
            bound_order if item.order_id == replacement.order_id else item
            for item in accounting.projection.managed_orders
        ),
        replacement_suppressions=(),
    )
    forged_bound_suppression = replace(
        suppression,
        replacement_order_id="accepted-replacement",
        processing_position=bound_projection.processing_position + 1,
    )
    with pytest.raises(ValueError, match="bound accepted order"):
        apply_posting_batch(
            bound_projection,
            suppress_replacement_order_batch(
                run_id=bound_projection.run_id,
                allocation_id=bound_projection.allocation_id,
                source_event_id="engine:invalid-suppress-bound-order",
                event_time=DomainTime(candles[-1].timestamp),
                processing_position=forged_bound_suppression.processing_position,
                evidence=forged_bound_suppression,
            ),
        )


def test_suppression_envelope_accepts_two_sell_fills_from_one_strategy_batch():
    from dataclasses import replace
    from gridlab.config.regime import RegimeAdaptationConfig
    from gridlab.indicators.regime import classify_regime_snapshots
    from gridlab.strategy.policies.base import GridPlan
    from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy

    class TwoOriginGrid(GridStrategy):
        def on_start(self, ctx):
            self.plan = GridPlan(lower=50.0, upper=130.0, levels=[50.0, 70.0, 90.0, 110.0, 130.0])
            return [
                EngineAction.place_limit(
                    Side.BUY,
                    price,
                    1.0,
                    client_tag=f"grid:{rung}",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id="epoch:two-cycle",
                        rung_id=f"rung:{rung}",
                        paired_rung_id=f"rung:{rung + 1}",
                        paired_price=paired_price,
                        role="origin_buy",
                    ),
                )
                for rung, price, paired_price in ((0, 50.0, 70.0), (2, 90.0, 110.0))
            ]

    candles = make_candles([100.0, 90.0, 100.0])
    candles[1] = Candle(
        timestamp=candles[1].timestamp,
        open=100.0,
        high=105.0,
        low=45.0,
        close=90.0,
        volume=1000.0,
        index=1,
        extra={"regime_state": "RANGE_NORMAL"},
    )
    candles[2] = Candle(
        timestamp=candles[2].timestamp,
        open=90.0,
        high=110.0,
        low=65.0,
        close=100.0,
        volume=1000.0,
        index=2,
        extra={"regime_state": "UNCERTAIN"},
    )
    candles[0].extra["regime_state"] = "RANGE_NORMAL"
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    policy = RegimeAwareTransitionPolicy(RegimeAdaptationConfig())
    snapshots = classify_regime_snapshots(candles, policy.regime.indicators)
    snapshots = tuple(
        replace(snapshot, state=state)
        for snapshot, state in zip(
            snapshots, ("RANGE_NORMAL", "RANGE_NORMAL", "UNCERTAIN"), strict=True
        )
    )
    policy.prepare_run(
        candles,
        config,
        precomputed_snapshots=snapshots,
    )
    strategy = TwoOriginGrid(
        range_policy=StaticRange(50.0, 130.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=5,
        direction="long",
        filter_policy=policy,
    )
    accounting = _accounting()

    result = BacktestEngine(config).run(ds(candles, symbol="BTCUSDT"), strategy, accounting=accounting)

    assert result.paired_cycle_evidence_available is True, (
        accounting.unavailable_reason,
        len(result.fills),
        len(accounting.projection.completed_cycles),
    )
    assert len(accounting.projection.completed_cycles) == 2
    assert len(accounting.projection.replacement_suppressions) == 2
    assert all(
        item.observed_state == "UNCERTAIN"
        and item.action_batch_id == accounting.projection.replacement_suppressions[0].action_batch_id
        and len(item.action_batch_fill_ids) == 2
        for item in accounting.projection.replacement_suppressions
    )
    assert all(
        accounting.projection.managed_order(cycle.replacement_order_id).state is ManagedOrderState.SUPPRESSED
        for cycle in accounting.projection.completed_cycles
    )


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
