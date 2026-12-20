from __future__ import annotations

import math

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, FillConfig, GridConfig, SlippageConfig
from gridlab.config.regime import RegimeAdaptationConfig
from gridlab.core.enums import FillMode
from gridlab.core.models import AccountState
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.sizing import FixedBaseSizing

from engine_candles import ds, make_candles


def _cfg() -> BacktestConfig:
    return BacktestConfig(
        initial_cash=10_000.0,
        fees=FeeConfig(0.0002, 0.0005),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )


def _regime_grid(
    *,
    range_lookback_bars: int = 25,
    range_policy: str = "rolling",
    direction: str = "long",
) -> tuple[GridConfig, BacktestConfig]:
    grid = GridConfig(
        levels=6,
        lower=90.0,
        upper=110.0,
        spacing="arithmetic",
        direction=direction,
        adaptation_mode="regime_aware",
        regime=RegimeAdaptationConfig(
            range_policy=range_policy,
            range_lookback_bars=range_lookback_bars,
            range_atr_multiplier=5.0,
            spacing_atr_multiplier=1.0,
            gates={
                "persistence_bars": 3,
                "minimum_epoch_age_bars": 0,
                "cooldown_bars": 0,
                "minimum_center_shift_atr": 0.3,
                "minimum_range_width_change_fraction": 0.3,
            },
        ),
    )
    return grid, _cfg()


def _swingy_closes(n: int = 200) -> list[float]:
    closes = [100.0 + (i * 0.25) + (3.0 * math.sin(i / 4.0)) for i in range(n)]
    if n > 30:
        closes[30] = 75.0
    if n > 50:
        closes[50] = 190.0
    return closes


def _swingy_candles(n: int = 200):
    return make_candles(_swingy_closes(n))


def _epoch_bounds(candles, bar_index: int, lookback: int) -> tuple[float, float]:
    window = [c.close for c in candles[bar_index - lookback + 1 : bar_index + 1]]
    return min(window), max(window)


def test_different_lookback_values_produce_materially_different_roll_bounds() -> None:
    candles_20 = _swingy_candles(120)
    candles_60 = _swingy_candles(120)

    policy_20 = GridStrategy.from_config(
        GridConfig(
            levels=6,
            lower=90.0,
            upper=110.0,
            spacing="arithmetic",
            direction="long",
            adaptation_mode="regime_aware",
            regime=RegimeAdaptationConfig(range_policy="rolling", range_lookback_bars=20),
        ),
        FixedBaseSizing(1.0),
    )._regime_policy
    policy_60 = GridStrategy.from_config(
        GridConfig(
            levels=6,
            lower=90.0,
            upper=110.0,
            spacing="arithmetic",
            direction="long",
            adaptation_mode="regime_aware",
            regime=RegimeAdaptationConfig(range_policy="rolling", range_lookback_bars=60),
        ),
        FixedBaseSizing(1.0),
    )._regime_policy
    assert policy_20 is not None
    assert policy_60 is not None

    policy_20.prepare_run(candles_20, _cfg())
    policy_60.prepare_run(candles_60, _cfg())

    bar_index = 80
    assert (
        abs(candles_20[bar_index].extra["roll_low"] - candles_60[bar_index].extra["roll_low"])
        > 1e-6
    )
    assert (
        abs(candles_20[bar_index].extra["roll_high"] - candles_60[bar_index].extra["roll_high"])
        > 1e-6
    )
    assert candles_20[bar_index].extra["roll_low"] != pytest.approx(
        candles_60[bar_index].extra["roll_low"]
    )
    assert candles_20[bar_index].extra["roll_high"] != pytest.approx(
        candles_60[bar_index].extra["roll_high"]
    )


def test_roll_bounds_do_not_leak_future_candles() -> None:
    candles = _swingy_candles(60)
    policy = GridStrategy.from_config(
        GridConfig(
            levels=6,
            lower=90.0,
            upper=110.0,
            spacing="arithmetic",
            direction="long",
            adaptation_mode="regime_aware",
            regime=RegimeAdaptationConfig(range_policy="rolling", range_lookback_bars=20),
        ),
        FixedBaseSizing(1.0),
    )._regime_policy
    assert policy is not None

    policy.prepare_run(candles, _cfg())
    before = candles[30].extra.copy()

    mutated = list(candles)
    mutated[50] = type(mutated[50])(
        timestamp=mutated[50].timestamp,
        open=9999.0,
        high=9999.0,
        low=9999.0,
        close=9999.0,
        volume=mutated[50].volume,
        index=50,
    )
    policy_mutated = GridStrategy.from_config(
        GridConfig(
            levels=6,
            lower=90.0,
            upper=110.0,
            spacing="arithmetic",
            direction="long",
            adaptation_mode="regime_aware",
            regime=RegimeAdaptationConfig(range_policy="rolling", range_lookback_bars=20),
        ),
        FixedBaseSizing(1.0),
    )._regime_policy
    assert policy_mutated is not None
    policy_mutated.prepare_run(mutated, _cfg())
    after = mutated[30].extra

    assert before["roll_low"] == pytest.approx(after["roll_low"])
    assert before["roll_high"] == pytest.approx(after["roll_high"])


def test_preview_and_replay_share_the_same_effective_range() -> None:
    grid, cfg = _regime_grid(range_lookback_bars=25, range_policy="rolling")
    candles = _swingy_candles(200)
    strategy = GridStrategy.from_config(grid, FixedBaseSizing(1.0))
    BacktestEngine(cfg).run(ds(candles), strategy)

    assert strategy.epochs
    first_epoch = strategy.epochs[0]
    bar_index = first_epoch["bar_index"]
    expected_lower, expected_upper = _epoch_bounds(
        candles, bar_index, grid.regime.range_lookback_bars
    )

    assert strategy._regime_policy is not None
    candle = candles[bar_index]
    account = AccountState(
        cash=cfg.initial_cash,
        equity=cfg.initial_cash,
        available_cash=cfg.initial_cash,
        last_price=candle.close,
        bar_index=bar_index,
        timestamp=candle.timestamp,
    )
    ctx = StrategyContext(candle, account, (), (), bar_index)
    candidate = strategy._regime_policy.build_candidate_grid(grid, ctx)
    assert candidate is not None
    lower, upper, _levels = candidate

    assert lower == pytest.approx(first_epoch["lower"])
    assert upper == pytest.approx(first_epoch["upper"])
    assert lower == pytest.approx(expected_lower)
    assert upper == pytest.approx(expected_upper)


def test_changing_lookback_changes_actual_grid_execution_evidence() -> None:
    grid_15, cfg = _regime_grid(range_lookback_bars=15, range_policy="rolling", direction="neutral")
    grid_50, _ = _regime_grid(range_lookback_bars=50, range_policy="rolling", direction="neutral")

    candles_15 = _swingy_candles(200)
    candles_50 = _swingy_candles(200)
    strat_15 = GridStrategy.from_config(grid_15, FixedBaseSizing(1.0))
    strat_50 = GridStrategy.from_config(grid_50, FixedBaseSizing(1.0))

    BacktestEngine(cfg).run(ds(candles_15), strat_15)
    BacktestEngine(cfg).run(ds(candles_50), strat_50)

    bar_index = 80
    assert (
        abs(candles_15[bar_index].extra["roll_low"] - candles_50[bar_index].extra["roll_low"])
        > 1e-6
    )
    assert (
        abs(candles_15[bar_index].extra["roll_high"] - candles_50[bar_index].extra["roll_high"])
        > 1e-6
    )
