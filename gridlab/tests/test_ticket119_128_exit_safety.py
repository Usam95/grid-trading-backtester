from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

from gridlab.accounting.ledger import Ledger, SpotInventoryViolation
from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    GridConfig,
    SlippageConfig,
)
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, Liquidity, MarketType, Side
from gridlab.core.models import Candle, Fill
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import Strategy
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.sizing import FixedQuoteSizing


UTC = timezone.utc


def _data(rows: list[tuple[float, float, float, float, float]]) -> InMemoryDataSource:
    start = datetime(2025, 2, 1, tzinfo=UTC)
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


class _KernelGrid(GridStrategy):
    """Keep enough inert resting orders open to exercise the compiled kernel."""

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return [
            *super().on_start(ctx),
            EngineAction.place_limit(Side.BUY, 1.0, 0.001, client_tag="kernel:one"),
            EngineAction.place_limit(Side.BUY, 1.0, 0.001, client_tag="kernel:two"),
        ]


def _exit_reproduction(*, exit_kind: str, execution: str):
    if exit_kind == "stop":
        class StopExitStrategy(Strategy):
            def on_start(self, ctx):  # type: ignore[no-untyped-def]
                return [
                    EngineAction.place_market(Side.BUY, 2.0),
                    EngineAction.place_limit(Side.SELL, 100.0, 1.0, client_tag="grid:2"),
                    EngineAction.place_limit(Side.SELL, 100.0, 1.0, client_tag="regular:second"),
                    EngineAction.place_stop(
                        Side.SELL, 85.5, 2.0, reduce_only=True, client_tag="grid:stop"
                    ),
                    EngineAction.place_limit(Side.BUY, 1.0, 0.001, client_tag="kernel:one"),
                    EngineAction.place_limit(Side.BUY, 1.0, 0.001, client_tag="kernel:two"),
                ]

            def on_bar(self, ctx):  # type: ignore[no-untyped-def]
                return []

        candles = _data(
            [
                (100.0, 100.0, 99.0, 100.0, 10.0),
                (100.0, 101.0, 99.0, 100.0, 10.0),
                (100.0, 101.0, 99.0, 100.0, 10.0),
                (100.0, 101.0, 99.0, 100.0, 10.0),
                (100.0, 101.0, 85.0, 90.0, 10.0),
            ]
        )
        return BacktestEngine(_config()).run(candles, StopExitStrategy(), execution=execution)

    candles = _data(
        [
            (100.0, 100.0, 100.0, 100.0, 10.0),
            (100.0, 100.0, 94.0, 98.0, 10.0),
            (98.0, 101.0, 97.0, 100.0, 10.0),
            (100.0, 101.0, 99.0, 100.0, 10.0),
            (100.0, 116.0, 100.0, 100.0, 10.0),
        ]
    )
    grid = GridConfig(
        levels=5,
        lower=90.0,
        upper=110.0,
        direction="long",
        take_profit_frac=0.05,
    )
    strategy = _KernelGrid.from_config(grid, FixedQuoteSizing(100.0))
    result = BacktestEngine(_config()).run(candles, strategy, execution=execution)
    return result


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled kernel requires optional numba")
@pytest.mark.parametrize("exit_kind", ["take", "stop"])
def test_stale_global_exit_cannot_create_spot_short_and_has_kernel_parity(exit_kind: str) -> None:
    reference = _exit_reproduction(exit_kind=exit_kind, execution="reference")
    compiled = _exit_reproduction(exit_kind=exit_kind, execution="compiled")

    assert compiled.execution_provenance.selected_path == "compiled"
    assert compiled.timing.compiled_kernel_calls > 0
    assert compiled.fills == reference.fills
    assert compiled.events == reference.events
    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert compiled.final_base_holdings == reference.final_base_holdings == 0
    assert compiled.fees_paid == reference.fees_paid == 0
    assert compiled.final_equity == pytest.approx(
        1_005.2631578947369 if exit_kind == "take" else 1_000.0
    )
    assert all(trade.side.value == "LONG" for trade in compiled.closed_trades)

    exit_tag = "grid:take" if exit_kind == "take" else "grid:stop"
    placed = next(event for event in compiled.events if getattr(event, "client_tag", None) == exit_tag)
    assert not any(fill.order_id == placed.order_id for fill in compiled.fills)
    cancellation = next(
        event for event in compiled.events
        if getattr(event, "order_id", None) == placed.order_id
        and getattr(event, "reason", None) == "no_reducible_base_holdings"
    )
    assert cancellation is not None


def test_exit_priority_cancels_highest_reserved_regular_sell_first() -> None:
    class ReservationStrategy(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_market(Side.BUY, 2.0),
                EngineAction.place_limit(Side.SELL, 110.0, 0.75, client_tag="lower"),
                EngineAction.place_limit(Side.SELL, 120.0, 0.75, client_tag="higher"),
                EngineAction.place_limit(
                    Side.SELL, 105.0, 1.0, reduce_only=True, client_tag="grid:take"
                ),
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    result = BacktestEngine(_config()).run(
        _data([(100.0, 100.0, 99.0, 100.0, 10.0), (100.0, 121.0, 99.0, 110.0, 10.0)]),
        ReservationStrategy(),
    )

    cancelled = [
        (event.order_id, event.reason)
        for event in result.events
        if hasattr(event, "reason") and event.reason == "inventory_consumed_by_exit"
    ]
    placed = {
        event.client_tag: event.order_id
        for event in result.events
        if hasattr(event, "client_tag")
    }
    assert cancelled == [(placed["higher"], "inventory_consumed_by_exit")]
    assert result.final_base_holdings >= 0
    assert "lower" in {
        event.client_tag for event in result.events if hasattr(event, "client_tag")
    }


def test_exit_priority_breaks_equal_price_ties_by_highest_order_sequence() -> None:
    class ReservationStrategy(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_market(Side.BUY, 2.0),
                EngineAction.place_limit(Side.SELL, 110.0, 0.75, client_tag="first"),
                EngineAction.place_limit(Side.SELL, 110.0, 0.75, client_tag="second"),
                EngineAction.place_limit(
                    Side.SELL, 105.0, 1.0, reduce_only=True, client_tag="grid:take"
                ),
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    result = BacktestEngine(_config()).run(
        _data([(100.0, 100.0, 99.0, 100.0, 10.0), (100.0, 111.0, 99.0, 110.0, 10.0)]),
        ReservationStrategy(),
    )

    placed = {
        event.client_tag: event.order_id
        for event in result.events
        if hasattr(event, "client_tag")
    }
    cancelled_for_exit = [
        event.order_id
        for event in result.events
        if getattr(event, "reason", None) == "inventory_consumed_by_exit"
    ]
    assert cancelled_for_exit == [placed["second"]]
    assert result.final_base_holdings >= 0


def test_reduce_only_spot_sell_fill_is_clamped_to_owned_base() -> None:
    class OversizedExit(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_market(Side.BUY, 1.0),
                EngineAction.place_limit(
                    Side.SELL, 105.0, 2.0, reduce_only=True, client_tag="grid:take"
                ),
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    result = BacktestEngine(_config()).run(
        _data([(100.0, 100.0, 99.0, 100.0, 10.0), (100.0, 105.0, 99.0, 100.0, 10.0)]),
        OversizedExit(),
    )

    exit_fills = [fill for fill in result.fills if fill.client_tag == "grid:take"]
    assert [fill.qty for fill in exit_fills] == pytest.approx([1.0])
    assert result.final_base_holdings == 0
    assert all(trade.side.value == "LONG" for trade in result.closed_trades)


def test_spot_ledger_rejects_oversell_before_mutating_fees_or_lots() -> None:
    ledger = Ledger(1_000.0, MarketType.SPOT, "BTCUSDT", base_asset="BTC", quote_asset="USDT")
    timestamp = datetime(2025, 2, 1, tzinfo=UTC)
    ledger.apply_fill(
        Fill(
            "buy", "BTCUSDT", Side.BUY, 100.0, 1.0, 0.1, Liquidity.MAKER,
            timestamp, 0, fee_asset="USDT",
        ),
        bar_index=0,
    )
    before = (ledger.cash, ledger.long_qty, ledger.fees_paid, ledger.open_lot_count)

    with pytest.raises(SpotInventoryViolation, match="Spot sell fill exceeds owned base holdings"):
        ledger.apply_fill(
            Fill(
                "oversell", "BTCUSDT", Side.SELL, 110.0, 1.1, 0.2,
                Liquidity.MAKER, timestamp, 1, fee_asset="USDT",
            ),
            bar_index=1,
        )

    assert (ledger.cash, ledger.long_qty, ledger.fees_paid, ledger.open_lot_count) == before
