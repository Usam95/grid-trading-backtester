from __future__ import annotations

from gridlab.config.config import BacktestConfig
from gridlab.config.models import BootstrapConfig, FeeConfig, FillConfig, GridConfig
from gridlab.core.enums import FillMode, Side
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.sizing import FixedQuoteSizing

from engine_candles import ds, make_candles


def test_boundary_valid_fixed_long_grid_seeds_and_fills_in_canonical_engine():
    candles = make_candles([100.0, 100.0, 95.0, 100.0])
    config = BacktestConfig(
        initial_cash=1_000.0,
        bootstrap=BootstrapConfig(base_fraction=0.5),
        fees=FeeConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    strategy = GridStrategy.from_config(
        GridConfig(
            levels=4,
            lower=90.0,
            upper=110.0,
            direction="long",
            adaptation_mode="fixed",
        ),
        FixedQuoteSizing(10.0),
    )

    result = BacktestEngine(config).run(ds(candles), strategy)

    assert result.fills
    assert any(fill.reason == "limit" and fill.side is Side.BUY for fill in result.fills)
