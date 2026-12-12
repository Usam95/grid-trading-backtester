from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import BootstrapConfig, FeeConfig, FillConfig, SlippageConfig
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, Side
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.results.metrics import compute_metrics
from gridlab.strategy.base import Strategy


UTC = timezone.utc


def _metrics_result(*, equity: list[float], risk: list[float], invested: list[float],
                    periods_per_year: float = 8760.0, highs: list[float] | None = None,
                    lows: list[float] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        equity=equity,
        equity_high=highs if highs is not None else equity,
        equity_low=lows if lows is not None else equity,
        close=[100.0] * len(equity),
        closed_trades=[],
        periods_per_year=periods_per_year,
        initial_cash=equity[0],
        fees_paid=0.0,
        invested_frac=invested,
        risk_equity=risk,
        final_equity=equity[-1],
        realized_pnl=0.0,
        bars=len(equity),
        liquidated=False,
    )


def test_causal_drawdown_includes_opening_equity_and_exposure_counts_actual_samples() -> None:
    result = _metrics_result(
        equity=[100.0, 100.0, 100.0, 100.0],
        risk=[100.0, 120.0, 80.0, 100.0],
        invested=[0.0, 0.0, 1.0, 0.0],
    )
    metrics = compute_metrics(result)
    assert metrics["max_drawdown"] == -1 / 3
    assert metrics["bars"] == 4
    assert metrics["exposure_bars"] == 1


def test_flat_and_short_run_annualized_metrics_are_strict_json_safe() -> None:
    flat = _metrics_result(
        equity=[100.0] * 510,
        risk=[100.0] * 511,
        invested=[0.0] * 510,
    )
    flat_metrics = compute_metrics(flat)
    assert flat_metrics["bars"] == 510
    assert flat_metrics["exposure_bars"] == 0
    assert flat_metrics["cagr"] == 0.0

    short = _metrics_result(
        equity=[100.0, 101.0, 102.0, 103.0],
        risk=[100.0, 101.0, 102.0, 103.0],
        invested=[0.0, 0.2, 0.3, 0.4],
        periods_per_year=131400.0,
    )
    short_metrics = compute_metrics(short)
    assert short_metrics["cagr"] is None
    assert short_metrics["calmar"] is None
    json.dumps({"metrics": short_metrics}, allow_nan=False)


def test_engine_records_buy_fill_after_open_and_excludes_earlier_ohlc_peak() -> None:
    class BuyAtNinetyFive(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [EngineAction.place_limit(Side.BUY, 95.0, 1.0)]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

        def on_finish(self, ctx):  # type: ignore[no-untyped-def]
            return []

    start = datetime(2025, 1, 1, tzinfo=UTC)
    data = InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(start, 100, 101, 99, 100, 10, 0),
            Candle(start + timedelta(minutes=1), 100, 120, 80, 80, 10, 1),
        ],
    )
    cfg = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(maker=0.0, taker=0.0),
        slippage=SlippageConfig(spread_frac=0.0, impact_frac=0.0),
        fill=FillConfig(mode=FillMode.OPTIMISTIC),
    )
    result = BacktestEngine(cfg).run(data, BuyAtNinetyFive())
    metrics = compute_metrics(result)
    assert result.drawdown_policy_identity == "gridlab-causal-mark-v1"
    assert result.intrabar_order_ambiguous is True
    assert result.risk_equity[0] == 1000.0
    assert result.risk_equity.index(1000.0) < result.risk_equity.index(985.0)
    assert metrics["max_drawdown"] == -0.015


def test_close_sell_retains_pre_sale_high_to_low_inventory_bound() -> None:
    class CloseAtSecondBar(Strategy):
        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return [EngineAction.flatten()] if ctx.bar_index == 1 else []

        def on_finish(self, ctx):  # type: ignore[no-untyped-def]
            return []

    start = datetime(2025, 1, 1, tzinfo=UTC)
    data = InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(start, 100, 101, 99, 100, 10, 0),
            Candle(start + timedelta(minutes=1), 100, 120, 80, 100, 10, 1),
        ],
    )
    cfg = BacktestConfig(
        symbol="BTCUSDT",
        initial_cash=1000.0,
        bootstrap=BootstrapConfig(base_fraction=0.5),
        fees=FeeConfig(maker=0.0, taker=0.0),
        slippage=SlippageConfig(spread_frac=0.0, impact_frac=0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    result = BacktestEngine(cfg).run(data, CloseAtSecondBar())
    metrics = compute_metrics(result)
    assert result.final_base_holdings == 0
    assert result.intrabar_order_ambiguous is True
    assert min(result.risk_equity) <= 900.0
    assert metrics["max_drawdown"] <= -200.0 / 1100.0


def test_close_buy_does_not_inherit_the_candles_earlier_extrema() -> None:
    class BuyAtClose(Strategy):
        def on_bar(self, ctx):
            return [EngineAction.place_market(Side.BUY, 1.0)]

    data = InMemoryDataSource(
        "ETHUSDT",
        [Candle(datetime(2025, 1, 1, tzinfo=UTC), 100, 120, 80, 100, 10, 0)],
    )
    config = BacktestConfig(
        symbol="ETHUSDT",
        initial_cash=1000.0,
        fees=FeeConfig(taker=0.01),
        slippage=SlippageConfig(0.0, 0.0),
    )
    result = BacktestEngine(config).run(data, BuyAtClose())
    assert max(result.risk_equity) == 1000
    assert result.final_equity == 999
    assert compute_metrics(result)["max_drawdown"] == pytest.approx(-0.001)


def test_opening_gap_marks_retained_inventory_before_terminal_disposal() -> None:
    class DisposeAtFinish(Strategy):
        def on_bar(self, ctx):
            return []

        def on_finish(self, ctx):
            return [EngineAction.flatten()]

    start = datetime(2025, 1, 1, tzinfo=UTC)
    data = InMemoryDataSource(
        "ETHUSDT",
        [
            Candle(start, 100, 100, 100, 100, 10, 0),
            Candle(start + timedelta(minutes=1), 80, 90, 80, 90, 10, 1),
        ],
    )
    config = BacktestConfig(
        symbol="ETHUSDT",
        initial_cash=1000.0,
        bootstrap=BootstrapConfig(base_fraction=0.1),
        fees=FeeConfig(taker=0.01),
        slippage=SlippageConfig(0.0, 0.0),
    )
    result = BacktestEngine(config).run(data, DisposeAtFinish())
    assert result.final_base_holdings == 0
    assert result.final_equity == pytest.approx(988.1)
    assert min(result.risk_equity) == pytest.approx(979)
    assert result.risk_equity.count(result.final_equity) == 1
    assert compute_metrics(result)["max_drawdown"] == pytest.approx(-0.021)
