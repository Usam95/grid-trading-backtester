from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    BootstrapConfig,
    FeeConfig,
    FillConfig,
    GridConfig,
    MarginConfig,
    SlippageConfig,
)
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, MarketType, Side
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.research.execution_policy import engine_execution_assumptions
from gridlab.strategy.base import Strategy
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.sizing import FixedBaseSizing, FixedQuoteSizing


UTC = timezone.utc


def _data(rows: list[tuple[float, float, float, float, float]]) -> InMemoryDataSource:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    return InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(start + timedelta(minutes=i), open_, high, low, close, volume, i)
            for i, (open_, high, low, close, volume) in enumerate(rows)
        ],
    )


def _config(**overrides: object) -> BacktestConfig:
    values: dict[str, object] = {
        "symbol": "BTCUSDT",
        "initial_cash": 1_000.0,
        "fees": FeeConfig(maker=0.0, taker=0.0),
        "slippage": SlippageConfig(spread_frac=0.0, impact_frac=0.0),
        "fill": FillConfig(mode=FillMode.CONSERVATIVE),
    }
    values.update(overrides)
    return BacktestConfig(**values)


class _StartOrder(Strategy):
    def __init__(self, actions: list[EngineAction]) -> None:
        self.actions = actions

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return list(self.actions)


def test_optimistic_resting_fills_arrive_at_next_callback_once_and_finish_boundary() -> None:
    class ObservingStrategy(_StartOrder):
        def __init__(self) -> None:
            super().__init__([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])
            self.bar_fills: list[tuple[int, tuple[str, ...]]] = []
            self.finish_fills: tuple[str, ...] = ()

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            self.bar_fills.append((ctx.bar_index, tuple(fill.order_id for fill in ctx.fills_this_bar)))
            return []

        def on_finish(self, ctx):  # type: ignore[no-untyped-def]
            self.finish_fills = tuple(fill.order_id for fill in ctx.fills_this_bar)
            return []

    strategy = ObservingStrategy()
    result = BacktestEngine(_config(fill=FillConfig(mode=FillMode.OPTIMISTIC))).run(
        _data([(100, 101, 94, 100, 10), (100, 101, 99, 100, 10)]), strategy
    )

    assert strategy.bar_fills == [(0, ()), (1, ("o1",))]
    assert strategy.finish_fills == ()
    assert [fill.order_id for fill in result.fills] == ["o1"]


def test_optimistic_final_resting_fill_is_delivered_to_on_finish_without_extra_bar() -> None:
    class FinishObserver(_StartOrder):
        def __init__(self) -> None:
            super().__init__([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])
            self.bar_count = 0
            self.finish_fills: tuple[str, ...] = ()

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            self.bar_count += 1
            return []

        def on_finish(self, ctx):  # type: ignore[no-untyped-def]
            self.finish_fills = tuple(fill.order_id for fill in ctx.fills_this_bar)
            return []

    strategy = FinishObserver()
    BacktestEngine(_config(fill=FillConfig(mode=FillMode.OPTIMISTIC))).run(
        _data([(100, 101, 94, 100, 10)]), strategy
    )

    assert strategy.bar_count == 1
    assert strategy.finish_fills == ("o1",)


def test_optimistic_five_level_grid_pairs_the_95_buy_at_grid_two() -> None:
    candles = _data([(100, 101, 94, 100, 10), (100, 101, 99, 100, 10)])
    config = _config(fill=FillConfig(mode=FillMode.OPTIMISTIC))
    grid_config = GridConfig(levels=5, lower=90, upper=110, direction="long")
    strategy = GridStrategy.from_config(grid_config, FixedBaseSizing(0.1))

    result = BacktestEngine(config).run(candles, strategy)

    assert any(fill.side is Side.BUY and fill.price == 95.0 for fill in result.fills)
    assert any(
        getattr(event, "client_tag", None) == "grid:2"
        and getattr(event, "side", None) is Side.SELL
        for event in result.events
    )


def test_optimistic_final_grid_fill_is_paired_from_on_finish() -> None:
    config = _config(fill=FillConfig(mode=FillMode.OPTIMISTIC))
    grid_config = GridConfig(levels=5, lower=90, upper=110, direction="long")
    strategy = GridStrategy.from_config(grid_config, FixedBaseSizing(0.1))

    result = BacktestEngine(config).run(_data([(100, 101, 94, 100, 10)]), strategy)

    assert any(fill.side is Side.BUY and fill.price == 95.0 for fill in result.fills)
    assert any(
        getattr(event, "client_tag", None) == "grid:2"
        and getattr(event, "side", None) is Side.SELL
        for event in result.events
    )


def test_partial_buy_resize_replaces_paired_sell_to_cover_cumulative_quantity() -> None:
    candles = _data(
        [
            (100, 101, 99, 100, 10),
            (96, 99, 94, 96, 0.5),
            (96, 99, 94, 96, 0.3),
        ]
    )
    config = _config(fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5))
    grid_config = GridConfig(levels=5, lower=90, upper=110, direction="long")
    strategy = GridStrategy.from_config(grid_config, FixedBaseSizing(1.0))

    result = BacktestEngine(config).run(candles, strategy)

    buys = [fill for fill in result.fills if fill.side is Side.BUY and fill.client_tag == "grid:1"]
    assert [fill.qty for fill in buys] == pytest.approx([0.25, 0.15])
    paired_places = [
        event for event in result.events
        if getattr(event, "client_tag", None) == "grid:2"
        and getattr(event, "side", None) is Side.SELL
    ]
    assert [event.qty for event in paired_places] == pytest.approx([0.25, 0.40])
    assert strategy.pending_paired_sell_quantities[1] == pytest.approx(0.15)


def test_partial_paired_sell_is_subtracted_once_before_a_later_buy_slice() -> None:
    class ObservingGrid(GridStrategy):
        observed_pair_coverage: tuple[float, float] | None = None
        coverage_before_replace: tuple[float, float] | None = None

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            actions = super().on_bar(ctx)
            if ctx.bar_index == 3:
                active = sum(
                    order.remaining_qty
                    for order in ctx.open_orders
                    if order.client_tag == "grid:2" and order.side is Side.SELL
                )
                self.coverage_before_replace = (
                    active,
                    self.pending_paired_sell_quantities.get(1, 0.0),
                )
            if ctx.bar_index == 4:
                active = sum(
                    order.remaining_qty
                    for order in ctx.open_orders
                    if order.client_tag == "grid:2" and order.side is Side.SELL
                )
                self.observed_pair_coverage = (
                    active,
                    self.pending_paired_sell_quantities.get(1, 0.0),
                )
            return actions

    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (96.0, 99.0, 94.0, 96.0, 0.5),
            (96.0, 101.0, 96.0, 100.0, 0.2),
            (96.0, 99.0, 94.0, 96.0, 0.3),
            (96.0, 99.0, 96.0, 98.0, 10.0),
        ]
    )
    config = _config(fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5))
    strategy = ObservingGrid.from_config(
        GridConfig(levels=5, lower=90, upper=110, direction="long"),
        FixedBaseSizing(1.0),
    )

    result = BacktestEngine(config).run(candles, strategy)

    buys = [fill.qty for fill in result.fills if fill.side is Side.BUY and fill.client_tag == "grid:1"]
    paired_sells = [
        fill.qty for fill in result.fills if fill.side is Side.SELL and fill.client_tag == "grid:2"
    ]
    placements = [
        event.qty for event in result.events
        if getattr(event, "client_tag", None) == "grid:2"
        and getattr(event, "side", None) is Side.SELL
    ]
    assert buys == pytest.approx([0.25, 0.15])
    assert paired_sells == pytest.approx([0.1])
    assert placements == pytest.approx([0.25, 0.30])
    assert strategy.coverage_before_replace == pytest.approx((0.15, 0.15))
    assert strategy.observed_pair_coverage == pytest.approx((0.30, 0.0))
    assert sum(buys) - sum(paired_sells) == pytest.approx(sum(strategy.observed_pair_coverage))


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled kernel requires optional numba")
def test_optimistic_twelve_level_grid_fill_delivery_has_forced_kernel_parity() -> None:
    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 100.0),
            (100.0, 101.0, 80.0, 85.0, 100.0),
            (85.0, 120.0, 80.0, 110.0, 100.0),
        ]
    )
    config = _config(
        initial_cash=10_000,
        fill=FillConfig(mode=FillMode.OPTIMISTIC),
    )
    grid_config = GridConfig(levels=12, lower=80, upper=120, direction="long")

    reference = BacktestEngine(config).run(
        candles,
        GridStrategy.from_config(grid_config, FixedBaseSizing(0.1)),
        execution="reference",
    )
    compiled = BacktestEngine(config).run(
        candles,
        GridStrategy.from_config(grid_config, FixedBaseSizing(0.1)),
        execution="compiled",
    )

    assert compiled.execution_provenance.selected_path == "compiled"
    assert compiled.timing.compiled_kernel_calls > 0
    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert compiled.fills == reference.fills
    assert compiled.events == reference.events
    assert any(
        getattr(event, "side", None) is Side.SELL
        and (getattr(event, "client_tag", "") or "").startswith("grid:")
        for event in compiled.events
    )


def test_partial_spot_buy_releases_only_filled_principal_reservation() -> None:
    class ReservationStrategy(_StartOrder):
        def __init__(self) -> None:
            super().__init__([EngineAction.place_limit(Side.BUY, 90.0, 1.0, client_tag="first")])

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.bar_index == 1:
                return [EngineAction.place_limit(Side.BUY, 50.0, 0.2, client_tag="second")]
            return []

    config = _config(
        initial_cash=100.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE, fill_gaps_at_open=True, participation=0.5),
    )
    result = BacktestEngine(config).run(
        _data([(100, 101, 99, 100, 10), (80, 80, 70, 80, 1)]),
        ReservationStrategy(),
    )

    assert result.fills[0].price == pytest.approx(80.0)
    assert result.fills[0].qty == pytest.approx(0.5)
    assert any(getattr(event, "client_tag", None) == "second" for event in result.events)
    assert result.rejections.get("insufficient_cash", 0) == 0


def test_partial_spot_sell_releases_filled_base_before_next_order_check() -> None:
    class SellReservationStrategy(_StartOrder):
        def __init__(self) -> None:
            super().__init__(
                [
                    EngineAction.place_market(Side.BUY, 2.0),
                    EngineAction.place_limit(Side.SELL, 110.0, 1.0, client_tag="first-sell"),
                ]
            )

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.bar_index == 1:
                return [EngineAction.place_limit(Side.SELL, 120.0, 0.75, client_tag="second-sell")]
            return []

    result = BacktestEngine(
        _config(fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5))
    ).run(
        _data([(100.0, 101.0, 99.0, 100.0, 10.0), (100.0, 110.0, 99.0, 100.0, 1.0)]),
        SellReservationStrategy(),
    )

    assert result.fills[1].side is Side.SELL
    assert result.fills[1].qty == pytest.approx(0.5)
    assert any(
        getattr(event, "client_tag", None) == "second-sell"
        for event in result.events
    )
    assert result.rejections.get("insufficient_base", 0) == 0


def test_partial_futures_buy_resizes_remaining_margin_at_original_limit_price() -> None:
    class FuturesReservationStrategy(_StartOrder):
        def __init__(self) -> None:
            super().__init__([EngineAction.place_limit(Side.BUY, 90.0, 1.0, client_tag="first")])

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.bar_index == 1:
                return [EngineAction.place_limit(Side.BUY, 50.0, 0.2, client_tag="second")]
            return []

    config = _config(
        initial_cash=50.0,
        market_type=MarketType.FUTURES,
        margin=MarginConfig(leverage=2.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE, fill_gaps_at_open=True, participation=0.5),
    )
    result = BacktestEngine(config).run(
        _data([(100.0, 101.0, 99.0, 100.0, 10.0), (80.0, 80.0, 70.0, 80.0, 1.0)]),
        FuturesReservationStrategy(),
    )

    assert result.fills[0].price == pytest.approx(80.0)
    assert result.fills[0].qty == pytest.approx(0.5)
    assert any(getattr(event, "client_tag", None) == "second" for event in result.events)
    assert result.rejections.get("insufficient_cash", 0) == 0


def test_invalid_ohlc_rejected_before_strategy_preparation_or_bootstrap() -> None:
    class TrackingStrategy(Strategy):
        prepared = False
        started = False

        def prepare_run(self, candles, config=None):  # type: ignore[no-untyped-def]
            self.prepared = True

        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            self.started = True
            return []

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    strategy = TrackingStrategy()
    config = _config(bootstrap=BootstrapConfig(base_fraction=0.5))

    with pytest.raises(ValueError, match=r"OHLC.*candle index 0"):
        BacktestEngine(config).run(_data([(100, 90, 110, 200, 1)]), strategy)

    assert not strategy.prepared
    assert not strategy.started


@pytest.mark.parametrize("offset", [-1, 0], ids=["reversed", "duplicate"])
def test_direct_replay_rejects_non_increasing_timestamps_before_strategy_preparation(offset: int) -> None:
    class TrackingStrategy(Strategy):
        prepared = False

        def prepare_run(self, candles, config=None):  # type: ignore[no-untyped-def]
            self.prepared = True

        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return []

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    data = _data([(100, 101, 99, 100, 10), (100, 101, 99, 100, 10)])
    data._candles[1] = Candle(
        data._candles[0].timestamp + timedelta(minutes=offset), 100, 101, 99, 100, 10, 1
    )
    strategy = TrackingStrategy()

    with pytest.raises(ValueError, match="timestamps"):
        BacktestEngine(_config(bootstrap=BootstrapConfig(base_fraction=0.5))).run(data, strategy)

    assert not strategy.prepared


def test_effective_engine_assumptions_are_versioned_and_bind_cost_and_venue_rules() -> None:
    base = engine_execution_assumptions(_config())
    changed = engine_execution_assumptions(
        _config(fees=FeeConfig(maker=0.001, taker=0.002))
    )
    closed = engine_execution_assumptions(
        _config(), closure_evidence="source_declares_closed_bars"
    )

    assert base["policy"]["semantics_version"]
    assert base["policy"]["ordering_policy"]["version"] == "engine-two-leg-trigger-sorted/v1"
    assert base["policy"]["effective_configuration"]["fees"]["maker"] == 0.0
    assert changed["policy_identity"] != base["policy_identity"]
    assert closed["policy_identity"] == base["policy_identity"]
    assert closed["closure_evidence"] == "source_declares_closed_bars"


def test_optimistic_facade_emits_matching_effective_assumption_identity() -> None:
    from gridlab.api.facade import BacktestSpec, _build_config, run_backtest

    spec = BacktestSpec.from_dict(
        {
            "symbol": "BTCUSDT",
            "initial_cash": 1_000,
            "fill": {"mode": "optimistic"},
            "grid": {"levels": 3, "lower": 90, "upper": 110, "direction": "long"},
            "sizing": {"mode": "fixed_quote", "value": 100},
            "data": {"kind": "synthetic", "n": 8, "seed": 2},
        }
    )
    result = run_backtest(spec)
    expected = engine_execution_assumptions(_build_config(spec))

    assert result["execution_assumptions"] == expected
    assert expected["policy"]["fill_mode"] == "optimistic"
    assert expected["policy"]["resting_order_eligibility"] == "placement_candle"
    assert expected["policy"]["fee_asset_policy"]["sell_fee_asset"] == "quote"


def test_unfunded_legacy_recenter_retains_old_epoch_and_backed_order() -> None:
    class ScheduledRecenter:
        def should_recenter(self, plan, ctx):  # type: ignore[no-untyped-def]
            return ctx.bar_index >= 2

    class TwoPlanGrid(GridStrategy):
        def _candidate_plan(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.bar_index < 2:
                levels = [80.0, 100.0, 120.0]
            else:
                levels = [20.0, 40.0, 60.0, 80.0, 100.0]
            self._last_candidate_activation_rung_index = 1 if ctx.bar_index < 2 else 2
            self._last_candidate_logical_levels = tuple(levels)
            self._last_candidate_buy_prices = tuple(levels)
            self._last_candidate_sell_prices = tuple(levels)
            return levels[0], levels[-1], levels

    strategy = TwoPlanGrid.from_config(
        GridConfig(levels=3, lower=80, upper=120, direction="long"),
        FixedQuoteSizing(500.0),
    )
    strategy.recenter_policy = ScheduledRecenter()
    result = BacktestEngine(_config()).run(
        _data(
            [
                (100, 101, 99, 100, 100),
                (100, 101, 79, 80, 100),
                (90, 91, 89, 90, 100),
            ]
        ),
        strategy,
    )

    assert len(strategy.epochs) == 1
    assert strategy.plan is not None and strategy.plan.lower == 80.0
    assert any(
        type(event).__name__ == "OrderPlacedEvent"
        and getattr(event, "client_tag", None) == "grid:1"
        and getattr(event, "side", None) is Side.SELL
        for event in result.events
    )
    assert not any(type(event).__name__ == "OrderCancelledEvent" for event in result.events)
