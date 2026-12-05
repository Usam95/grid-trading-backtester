"""Ticket 77: compiled/reference execution parity at the engine boundary."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from random import Random

import pytest

from gridlab.api.facade import run_backtest
from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    BootstrapConfig,
    ConstraintConfig,
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    MarginConfig,
    SlippageConfig,
)
from gridlab.core.actions import ActionType, EngineAction
from gridlab.core.enums import FillMode, MarketType, OrderType, Side
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.compiled import CompiledKernelUnsupported
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.base import Strategy
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing
from gridlab.strategy.policies.range import StaticRange


def _data(rows: list[tuple[float, float, float, float, float]]) -> InMemoryDataSource:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
                index=index,
            )
            for index, (open_, high, low, close, volume) in enumerate(rows)
        ],
    )


def _config(**overrides: object) -> BacktestConfig:
    values: dict[str, object] = {
        "symbol": "BTCUSDT",
        "initial_cash": 1_000.0,
        "fees": FeeConfig(maker=0.001, taker=0.002),
        "slippage": SlippageConfig(spread_frac=0.0005, impact_frac=0.0005),
        "fill": FillConfig(mode=FillMode.CONSERVATIVE),
    }
    values.update(overrides)
    return BacktestConfig(**values)


class _SeedStrategy(Strategy):
    def __init__(self, start_actions: list[EngineAction]) -> None:
        self._start_actions = start_actions

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return list(self._start_actions)

    def on_bar(self, ctx):  # type: ignore[no-untyped-def]
        return []


class _BuyThenStop(_SeedStrategy):
    def on_bar(self, ctx):  # type: ignore[no-untyped-def]
        if ctx.bar_index == 1:
            return [EngineAction.place_stop(Side.SELL, 88.0, 1.0)]
        return []


class _CorpusStrategy(Strategy):
    def __init__(self, actions_by_bar: dict[int, list[EngineAction]], finish: bool) -> None:
        self._actions_by_bar = actions_by_bar
        self._finish = finish

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return list(self._actions_by_bar.get(-1, ()))

    def on_bar(self, ctx):  # type: ignore[no-untyped-def]
        return list(self._actions_by_bar.get(ctx.bar_index, ()))

    def on_finish(self, ctx):  # type: ignore[no-untyped-def]
        return [EngineAction.flatten()] if self._finish else []


def _assert_engine_parity(reference, compiled) -> None:  # type: ignore[no-untyped-def]
    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert compiled.timestamps == reference.timestamps
    assert compiled.close == reference.close
    assert compiled.equity == pytest.approx(reference.equity, abs=1e-12)
    assert compiled.equity_high == pytest.approx(reference.equity_high, abs=1e-12)
    assert compiled.equity_low == pytest.approx(reference.equity_low, abs=1e-12)
    assert compiled.invested_frac == pytest.approx(reference.invested_frac, abs=1e-12)
    assert compiled.rejections == reference.rejections
    assert compiled.liquidated == reference.liquidated
    assert compiled.fills == reference.fills
    assert compiled.closed_trades == reference.closed_trades
    assert compiled.events == reference.events
    assert compiled.final_equity == pytest.approx(reference.final_equity, abs=1e-12)
    assert compiled.fees_paid == pytest.approx(reference.fees_paid, abs=1e-12)
    assert compiled.realized_pnl == pytest.approx(reference.realized_pnl, abs=1e-12)
    assert compiled.final_base_holdings == reference.final_base_holdings


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_regime_aware_golden_replay_has_full_reference_parity() -> None:
    spec = {
        "symbol": "BTCUSDT",
        "initial_cash": 10_000.0,
        "grid": {
            "adaptation_mode": "regime_aware",
            "regime": {},
            "lower": 80.0,
            "upper": 120.0,
            "levels": 12,
            "spacing": "geometric",
            "direction": "neutral",
        },
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "fees": {"maker": 0.001, "taker": 0.002},
        "fill": {"mode": "conservative", "fill_on_touch": True},
        "data": {
            "kind": "synthetic",
            "n": 700,
            "start_price": 100.0,
            "seed": 41,
            "sigma": 0.012,
            "regime": "range",
            "interval_minutes": 1,
        },
    }

    reference = run_backtest(spec, execution="reference", include_trades=True)
    compiled = run_backtest(spec, execution="compiled", include_trades=True)

    assert compiled["economic_fingerprint"] == reference["economic_fingerprint"]
    assert compiled["metrics"] == reference["metrics"]
    assert compiled["benchmarks"] == reference["benchmarks"]
    assert compiled["equity_curve"] == reference["equity_curve"]
    assert compiled["price_curve"] == reference["price_curve"]
    assert compiled["trades"] == reference["trades"]
    assert compiled["rejections"] == reference["rejections"]
    assert compiled["execution_provenance"]["selected_path"] == "compiled"
    assert reference["execution_provenance"]["selected_path"] == "reference"
    assert compiled["execution_provenance"]["feature_matrix"]
    assert compiled["execution_provenance"]["kernel_version"]


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_adversarial_gap_partial_fill_stop_and_fee_path_has_parity() -> None:
    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (90.0, 91.0, 89.0, 90.0, 1.0),
            (90.0, 92.0, 87.0, 88.0, 10.0),
            (88.0, 89.0, 86.0, 87.0, 10.0),
        ]
    )
    config = _config(
        fill=FillConfig(
            mode=FillMode.CONSERVATIVE,
            fill_on_touch=True,
            fill_gaps_at_open=True,
            participation=0.4,
        )
    )
    strategy = _BuyThenStop([EngineAction.place_limit(Side.BUY, 95.0, 1.0)])

    reference = BacktestEngine(config).run(candles, strategy, execution="reference")
    compiled = BacktestEngine(config).run(
        candles,
        _BuyThenStop([EngineAction.place_limit(Side.BUY, 95.0, 1.0)]),
        execution="compiled",
    )

    _assert_engine_parity(reference, compiled)
    assert [fill.price for fill in compiled.fills] == pytest.approx([90.0, 90.0, 87.912])
    assert [fill.reason for fill in compiled.fills] == ["limit", "limit", "stop"]
    assert compiled.fees_paid > 0.0


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 127 compiled differential requires the optional numba dependency",
)
def test_gap_open_stop_pricing_has_forced_kernel_reference_parity() -> None:
    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (90.0, 92.0, 88.0, 89.0, 10.0),
            (88.0, 90.0, 86.0, 87.0, 10.0),
            (110.0, 116.0, 109.0, 114.0, 10.0),
        ]
    )
    actions = [
        EngineAction.place_stop(Side.SELL, 95.0, 0.1),  # gap down: open reference
        EngineAction.place_stop(Side.SELL, 88.0, 0.1),  # exact touch: stop reference
        EngineAction.place_stop(Side.SELL, 87.0, 0.1),  # later intrabar: stop reference
        EngineAction.place_stop(Side.SELL, 85.0, 0.1),  # no trigger
        EngineAction.place_stop(Side.BUY, 105.0, 0.1),   # gap up: open reference
        EngineAction.place_stop(Side.BUY, 112.0, 0.1),  # intrabar: stop reference
        EngineAction.place_stop(Side.BUY, 130.0, 0.1),  # no trigger
    ]
    config = _config(
        initial_cash=1_000.0,
        bootstrap=BootstrapConfig(base_fraction=0.5),
        slippage=SlippageConfig(spread_frac=0.0, impact_frac=0.001),
        fill=FillConfig(mode=FillMode.CONSERVATIVE, fill_gaps_at_open=False),
    )

    reference = BacktestEngine(config).run(
        candles, _SeedStrategy(actions), execution="reference"
    )
    compiled = BacktestEngine(config).run(
        candles, _SeedStrategy(actions), execution="compiled"
    )

    _assert_engine_parity(reference, compiled)
    assert compiled.timing.compiled_kernel_calls > 0
    stop_fills = [fill for fill in compiled.fills if fill.reason == "stop"]
    assert [fill.side for fill in stop_fills] == [
        Side.SELL,
        Side.SELL,
        Side.SELL,
        Side.BUY,
        Side.BUY,
    ]
    assert [fill.price for fill in stop_fills] == pytest.approx(
        [89.91, 87.912, 86.913, 110.11, 112.112]
    )


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_adversarial_extreme_prices_insufficient_holdings_and_terminal_state() -> None:
    config = _config(
        initial_cash=10.0,
        fees=FeeConfig(maker=0.002, taker=0.004),
        slippage=SlippageConfig(spread_frac=0.001, impact_frac=0.002),
    )
    candles = _data(
        [
            (1.0e12, 1.1e12, 9.0e11, 1.0e12, 1.0e6),
            (1.0e12, 1.0e12, 8.0e11, 8.5e11, 1.0e6),
            (1.0e-12, 2.0e-12, 1.0e-13, 1.5e-12, 1.0e6),
            (1.5e-12, 2.0e-12, 1.0e-12, 1.0e-12, 1.0e6),
        ]
    )
    actions = {
        -1: [
            EngineAction.place_limit(Side.BUY, 9.0e11, 1.0),
            EngineAction.place_limit(Side.SELL, 1.1e12, 1.0),
        ],
        2: [EngineAction.place_stop(Side.SELL, 1.0e-12, 0.1)],
    }
    reference = BacktestEngine(config).run(
        candles, _CorpusStrategy(actions, finish=True), execution="reference"
    )
    compiled = BacktestEngine(config).run(
        candles, _CorpusStrategy(actions, finish=True), execution="compiled"
    )

    _assert_engine_parity(reference, compiled)
    assert "insufficient_cash" in reference.rejections
    assert "insufficient_base" in reference.rejections
    assert reference.end_of_run_base_holdings_status == "no_remaining_base_holdings"


def test_unsupported_configuration_falls_back_with_visible_reason() -> None:
    config = _config(
        market_type=MarketType.FUTURES,
        margin=MarginConfig(leverage=2.0),
    )
    strategy = _SeedStrategy([EngineAction.place_market(Side.BUY, 1.0)])
    result = BacktestEngine(config).run(
        _data([(100.0, 101.0, 99.0, 100.0, 10.0)]),
        strategy,
        execution="auto",
    )

    assert result.execution_provenance.selected_path == "reference"
    assert result.execution_provenance.fallback_reason is not None
    assert "spot" in result.execution_provenance.fallback_reason
    with pytest.raises(CompiledKernelUnsupported, match="spot"):
        BacktestEngine(config).run(
            _data([(100.0, 101.0, 99.0, 100.0, 10.0)]),
            _SeedStrategy([EngineAction.place_market(Side.BUY, 1.0)]),
            execution="compiled",
        )


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_kernel_identity_changes_without_changing_economic_fingerprint() -> None:
    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (100.0, 101.0, 94.0, 95.0, 10.0),
            (95.0, 106.0, 94.0, 105.0, 10.0),
        ]
    )
    config = _config(fees=FeeConfig(maker=0.0, taker=0.0), slippage=SlippageConfig(0.0, 0.0))
    reference = BacktestEngine(config).run(
        candles,
        _SeedStrategy([EngineAction.place_limit(Side.BUY, 95.0, 1.0)]),
        execution="reference",
    )
    compiled = BacktestEngine(config).run(
        candles,
        _SeedStrategy([EngineAction.place_limit(Side.BUY, 95.0, 1.0)]),
        execution="compiled",
    )

    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert compiled.execution_provenance.identity != reference.execution_provenance.identity


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_initial_orders_have_next_candle_eligibility_in_both_matchers() -> None:
    candles = _data(
        [
            (100.0, 105.0, 94.0, 100.0, 10.0),
            (100.0, 105.0, 94.0, 100.0, 10.0),
        ]
    )
    actions = [EngineAction.place_limit(Side.BUY, 95.0, 0.1) for _ in range(5)]
    config = _config(
        initial_cash=1_000.0,
        fees=FeeConfig(maker=0.0, taker=0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )

    reference = BacktestEngine(config).run(
        candles, _SeedStrategy(actions), execution="reference"
    )
    compiled = BacktestEngine(config).run(
        candles, _SeedStrategy(actions), execution="compiled"
    )

    _assert_engine_parity(reference, compiled)
    assert reference.execution_provenance.selected_path == "reference"
    assert compiled.execution_provenance.selected_path == "compiled"
    assert [fill.bar_index for fill in reference.fills] == [1] * 5


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_optimistic_on_start_orders_keep_same_candle_eligibility_in_both_matchers() -> None:
    candles = _data(
        [
            (100.0, 105.0, 94.0, 100.0, 10.0),
            (100.0, 105.0, 94.0, 100.0, 10.0),
        ]
    )
    config = _config(
        fill=FillConfig(mode=FillMode.OPTIMISTIC),
        initial_cash=1_000.0,
        fees=FeeConfig(maker=0.0, taker=0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )
    strategy = _SeedStrategy([EngineAction.place_limit(Side.BUY, 95.0, 0.1)])

    reference = BacktestEngine(config).run(candles, strategy, execution="reference")
    compiled = BacktestEngine(config).run(
        candles, _SeedStrategy([EngineAction.place_limit(Side.BUY, 95.0, 0.1)]),
        execution="compiled",
    )

    _assert_engine_parity(reference, compiled)
    assert [fill.bar_index for fill in reference.fills] == [0]


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_order_lifecycle_eligibility_and_terminal_actions_have_full_parity() -> None:
    from gridlab.config.models import BootstrapConfig

    candles = _data(
        [
            (100.0, 105.0, 90.0, 100.0, 10.0),
            (100.0, 105.0, 90.0, 101.0, 10.0),
            (101.0, 104.0, 100.0, 102.0, 10.0),
        ]
    )
    starts = [EngineAction.place_limit(Side.BUY, 95.0, 0.1) for _ in range(5)]

    class LifecycleStrategy(_SeedStrategy):
        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.bar_index != 0:
                return []
            return [
                EngineAction.cancel(ctx.open_orders[0].id),
                EngineAction.place_limit(Side.BUY, 95.0, 0.1),
                EngineAction.place_limit(Side.SELL, 104.0, 0.1, reduce_only=True),
                EngineAction.place_stop(Side.SELL, 95.0, 0.1),
                EngineAction.place_market(Side.BUY, 0.1),
            ]

        def on_finish(self, ctx):  # type: ignore[no-untyped-def]
            return [EngineAction.flatten()]

    config = _config(
        initial_cash=1_000.0,
        fees=FeeConfig(maker=0.001, taker=0.002),
        slippage=SlippageConfig(0.0, 0.0),
        bootstrap=BootstrapConfig(base_fraction=0.5),
    )
    reference = BacktestEngine(config).run(
        candles, LifecycleStrategy(starts), execution="reference"
    )
    compiled = BacktestEngine(config).run(
        candles, LifecycleStrategy(starts), execution="compiled"
    )

    _assert_engine_parity(reference, compiled)
    assert compiled.execution_provenance.selected_path == "compiled"
    # Candle-zero equity includes both the independent bootstrap fill and the
    # strategy's immediate market action, including their taker fees.
    assert reference.equity[0] == pytest.approx(998.98)
    assert next(fill for fill in reference.fills if fill.reason == "bootstrap").bar_index == 0
    assert next(fill for fill in reference.fills if fill.reason == "market").bar_index == 0
    assert next(fill for fill in reference.fills if fill.reason == "stop").bar_index == 1
    assert all(fill.order_id != "o1" for fill in reference.fills)
    assert all(
        next(fill for fill in reference.fills if fill.order_id == f"o{order_id}").bar_index == 1
        for order_id in (2, 3, 4, 5, 6, 7, 8)
    )
    assert next(fill for fill in reference.fills if fill.reason == "flatten").bar_index == 2


def _generated_corpus_case(
    seed: int,
) -> tuple[InMemoryDataSource, BacktestConfig, dict[int, list[EngineAction]], bool]:
    rng = Random(seed)
    rows: list[tuple[float, float, float, float, float]] = []
    price = 100.0
    for _ in range(18):
        open_price = price + rng.choice((-1.0, 0.0, 1.0)) * rng.uniform(0.0, 8.0)
        close = max(1.0, open_price + rng.uniform(-7.0, 7.0))
        high = max(open_price, close) + rng.uniform(0.0, 5.0)
        low = max(0.01, min(open_price, close) - rng.uniform(0.0, 5.0))
        rows.append((open_price, high, low, close, rng.uniform(1.0, 25.0)))
        price = close

    actions_by_bar: dict[int, list[EngineAction]] = {
        -1: [
            EngineAction.place_limit(Side.BUY, 97.0, 0.35),
            EngineAction.place_limit(Side.SELL, 103.0, 0.15, reduce_only=True),
            EngineAction.place_stop(Side.SELL, 91.0, 0.1),
            EngineAction(
                type=ActionType.PLACE_ORDER,
                side=Side.BUY,
                order_type=OrderType.STOP_LIMIT,
                price=106.0,
                stop_price=104.0,
                qty=0.2,
            ),
        ],
        3: [EngineAction.place_market(Side.BUY, 0.1)],
        6: [EngineAction.place_limit(Side.BUY, 94.0, 0.25)],
        9: [EngineAction.cancel("o1")],
        12: [EngineAction.place_stop(Side.SELL, 88.0, 0.1)],
    }
    config = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(maker=0.0003 + seed % 3 * 0.0001, taker=0.001 + seed % 2 * 0.0005),
        slippage=SlippageConfig(spread_frac=0.0002, impact_frac=0.0003),
        fill=FillConfig(
            mode=FillMode.CONSERVATIVE if seed % 2 else FillMode.OPTIMISTIC,
            fill_on_touch=seed % 3 != 0,
            fill_gaps_at_open=seed % 4 != 0,
            participation=None if seed % 3 == 0 else 0.4,
        ),
        bootstrap=BootstrapConfig(base_fraction=0.25),
        constraints=ConstraintConfig(max_open_orders=8, min_order_qty=0.01),
        exchange_rules=ExchangeRulesConfig(
            enabled=seed % 2 == 0,
            tick_size=0.01,
            step_size=0.001,
            min_qty=0.001,
            min_notional=0.01,
        ),
    )
    return _data(rows), config, actions_by_bar, seed % 3 == 0


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_generated_differential_parity_corpus_covers_canonical_engine_outputs() -> None:
    """The corpus varies fill policy, fees, gaps, orders, constraints and paths."""
    for seed in range(24):
        data, config, actions_by_bar, finish = _generated_corpus_case(seed)
        reference = BacktestEngine(config).run(
            data,
            _CorpusStrategy(actions_by_bar, finish),
            execution="reference",
        )
        compiled = BacktestEngine(config).run(
            data,
            _CorpusStrategy(actions_by_bar, finish),
            execution="compiled",
        )

        _assert_engine_parity(reference, compiled)
        assert compiled.execution_provenance.selected_path == "compiled"


@pytest.mark.skipif(
    __import__("importlib.util").util.find_spec("numba") is None,
    reason="Ticket 77 compiled verification requires the optional numba dependency",
)
def test_regime_decision_outputs_remain_reference_owned() -> None:
    spec = {
        "symbol": "BTCUSDT",
        "initial_cash": 1_000.0,
        "grid": {
            "adaptation_mode": "regime_aware",
            "regime": {"range_lookback_bars": 4},
            "lower": 80.0,
            "upper": 120.0,
            "levels": 5,
            "spacing": "arithmetic",
            "direction": "long",
        },
        "sizing": {"mode": "fixed_base", "value": 0.5},
        "fees": {"maker": 0.001, "taker": 0.002},
        "fill": {"mode": "conservative", "fill_on_touch": True},
        "data": {
            "kind": "synthetic",
            "n": 80,
            "start_price": 100.0,
            "seed": 17,
            "sigma": 0.02,
            "regime": "range",
            "interval_minutes": 1,
        },
    }
    reference = run_backtest(spec, execution="reference", include_trades=True)
    compiled = run_backtest(spec, execution="compiled", include_trades=True)

    assert compiled == {
        **reference,
        "execution_provenance": compiled["execution_provenance"],
    }
    assert compiled["execution_provenance"]["selected_path"] == "compiled"


def test_grid_accounting_and_fee_asset_outputs_have_full_parity() -> None:
    config = _config(
        initial_cash=1_000.0,
        fees=FeeConfig(maker=0.001, taker=0.002),
        bootstrap=BootstrapConfig(base_fraction=0.25),
    )
    candles = _data(
        [
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (95.0, 96.0, 89.0, 90.0, 10.0),
            (90.0, 101.0, 89.0, 100.0, 10.0),
            (100.0, 101.0, 99.0, 100.0, 10.0),
        ]
    )

    def accounting() -> GridProjectionAccounting:
        return GridProjectionAccounting(
            GridProjectionAccountingContext(
                run_id="run:ticket77",
                allocation_id="allocation:ticket77",
                base_asset="BTC",
                quote_asset="USDT",
                venue_quantity_step=None,
                venue_minimum_quantity=None,
            )
        )

    def strategy() -> GridStrategy:
        return GridStrategy(
            range_policy=StaticRange(90.0, 110.0),
            spacing_policy=ArithmeticSpacing(),
            sizing_policy=FixedBaseSizing(0.5),
            levels=3,
            direction="long",
        )

    reference_accounting = accounting()
    compiled_accounting = accounting()
    reference = BacktestEngine(config).run(
        candles,
        strategy(),
        accounting=reference_accounting,
        execution="reference",
    )
    compiled = BacktestEngine(config).run(
        candles,
        strategy(),
        accounting=compiled_accounting,
        execution="compiled",
    )

    _assert_engine_parity(reference, compiled)
    assert compiled.allocation_projection == reference.allocation_projection
    assert compiled_accounting.projection == reference_accounting.projection
    assert compiled_accounting.available is reference_accounting.available
    assert compiled_accounting.projection is not None
    assert any(
        asset == "USDT"
        for cycle in compiled_accounting.projection.completed_cycles
        for asset, _ in cycle.attributable_fees
    )
