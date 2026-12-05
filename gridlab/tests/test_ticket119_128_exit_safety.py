from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

from gridlab.accounting.ledger import Ledger, SpotInventoryViolation
from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    BootstrapConfig,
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
from gridlab.strategy.policies.sizing import FixedBaseSizing, FixedQuoteSizing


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


class _FractionalExitStrategy(Strategy):
    """Use a participation-limited resting buy to create fractional holdings."""

    def __init__(self) -> None:
        self._residual_close_attempted = False
        self.pending_exit_at_bar3: tuple[float, float] | None = None

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return [
            EngineAction.place_limit(Side.BUY, 99.5, 0.03, client_tag="fractional-buy"),
            *(
                EngineAction.place_limit(Side.BUY, 1.0, 0.01, client_tag=f"kernel:{i}")
                for i in range(5)
            ),
        ]

    def on_bar(self, ctx):  # type: ignore[no-untyped-def]
        active_exit = next(
            (
                order
                for order in ctx.open_orders
                if order.client_tag == "grid:take" and order.side is Side.SELL
            ),
            None,
        )
        if ctx.bar_index == 3:
            self.pending_exit_at_bar3 = (
                ctx.account.base_inventory,
                active_exit.remaining_qty if active_exit is not None else 0.0,
            )
        if active_exit is not None:
            return []
        if ctx.account.base_inventory <= 0:
            return []
        if ctx.account.base_inventory < 0.01 and self._residual_close_attempted:
            return []
        if ctx.account.base_inventory < 0.01:
            self._residual_close_attempted = True
        return [
            EngineAction.place_limit(
                Side.SELL,
                105.0,
                ctx.account.base_inventory,
                reduce_only=True,
                client_tag="grid:take",
            )
        ]


def _fractional_exit_run(
    *, execution: str, step_size: float, close_volume: float = 10.0
):
    candles = _data(
        [
            (100.0, 101.0, 100.0, 100.0, 100.0),
            (100.0, 101.0, 99.0, 100.0, 0.05),
            (100.0, 106.0, 100.0, 100.0, close_volume),
            (100.0, 101.0, 100.0, 100.0, 10.0),
        ]
    )
    config = _config(
        initial_cash=100.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5),
        exchange_rules=ExchangeRulesConfig(
            enabled=step_size > 0,
            tick_size=0.01,
            step_size=step_size,
            min_qty=step_size,
            min_notional=0.0,
        )
    )
    strategy = _FractionalExitStrategy()
    result = BacktestEngine(config).run(candles, strategy, execution=execution)
    return result, strategy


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


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled kernel requires optional numba")
def test_fractional_spot_exit_floors_to_venue_step_and_preserves_residual_with_parity() -> None:
    reference, reference_strategy = _fractional_exit_run(execution="reference", step_size=0.01)
    compiled, compiled_strategy = _fractional_exit_run(execution="compiled", step_size=0.01)

    reference_exit = [fill for fill in reference.fills if fill.client_tag == "grid:take"]
    compiled_exit = [fill for fill in compiled.fills if fill.client_tag == "grid:take"]
    assert [fill.qty for fill in reference_exit] == pytest.approx([0.02])
    assert [fill.qty for fill in compiled_exit] == pytest.approx([0.02])
    assert [
        fill.qty for fill in reference.fills if fill.client_tag == "fractional-buy"
    ] == pytest.approx([0.025])
    assert float(reference.final_base_holdings) == pytest.approx(0.005)
    assert float(compiled.final_base_holdings) == pytest.approx(0.005)
    assert compiled.timing.compiled_kernel_calls > 0
    assert compiled.fills == reference.fills
    assert compiled.events == reference.events
    assert compiled.economic_fingerprint == reference.economic_fingerprint
    assert len(
        [
            event for event in reference.events
            if getattr(event, "client_tag", None) == "grid:take"
        ]
    ) == 1


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled kernel requires optional numba")
def test_participation_capped_reduce_only_fill_stays_step_aligned_and_order_remains_open() -> None:
    reference, reference_strategy = _fractional_exit_run(
        execution="reference", step_size=0.01, close_volume=0.03
    )
    compiled, compiled_strategy = _fractional_exit_run(
        execution="compiled", step_size=0.01, close_volume=0.03
    )

    reference_exit = [fill for fill in reference.fills if fill.client_tag == "grid:take"]
    compiled_exit = [fill for fill in compiled.fills if fill.client_tag == "grid:take"]
    assert [fill.qty for fill in reference_exit] == pytest.approx([0.01])
    assert [fill.qty for fill in compiled_exit] == pytest.approx([0.01])
    assert all(round(fill.qty / 0.01) * 0.01 == pytest.approx(fill.qty) for fill in reference_exit)
    assert float(reference.final_base_holdings) == pytest.approx(0.015)
    assert reference_strategy.pending_exit_at_bar3 == pytest.approx((0.015, 0.01))
    assert compiled_strategy.pending_exit_at_bar3 == pytest.approx((0.015, 0.01))
    assert compiled.timing.compiled_kernel_calls > 0
    assert compiled.fills == reference.fills
    assert compiled.events == reference.events
    assert compiled.economic_fingerprint == reference.economic_fingerprint


def test_no_participation_reduce_only_fill_is_step_aligned_with_fractional_holdings() -> None:
    class FractionalHoldingsStrategy(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_limit(Side.SELL, 100.0, 0.01, client_tag="regular:trim"),
                EngineAction.place_limit(
                    Side.SELL,
                    105.0,
                    0.02,
                    reduce_only=True,
                    client_tag="grid:take",
                ),
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    result = BacktestEngine(
        _config(
            base_asset="BTC",
            initial_cash=4.0,
            bootstrap=BootstrapConfig(base_fraction=1.0),
            fees=FeeConfig(maker=0.375, taker=0.375, buy_fee_asset="base"),
            exchange_rules=ExchangeRulesConfig(
                enabled=True,
                tick_size=0.01,
                step_size=0.01,
                min_qty=0.01,
                min_notional=0.0,
            ),
        )
    ).run(
        _data(
            [
                (100.0, 100.0, 100.0, 100.0, 1.0),
                (100.0, 100.0, 100.0, 100.0, 1.0),
                (100.0, 106.0, 100.0, 100.0, 1.0),
            ]
        ),
        FractionalHoldingsStrategy(),
    )

    bootstrap_fill = next(fill for fill in result.fills if fill.reason == "bootstrap")
    assert bootstrap_fill.qty == pytest.approx(0.04)
    assert bootstrap_fill.fee == pytest.approx(0.015)
    sell_fill = next(fill for fill in result.fills if fill.side is Side.SELL)
    reduce_only_fill = next(fill for fill in result.fills if fill.client_tag == "grid:take")
    assert sell_fill.client_tag == "regular:trim"
    assert sell_fill.qty == pytest.approx(0.01)
    assert reduce_only_fill.qty == pytest.approx(0.01)
    assert reduce_only_fill.qty / 0.01 == pytest.approx(round(reduce_only_fill.qty / 0.01))
    assert float(result.final_base_holdings) > 0.0


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled kernel requires optional numba")
def test_substep_participation_cap_keeps_reduce_only_order_pending() -> None:
    reference, reference_strategy = _fractional_exit_run(
        execution="reference", step_size=0.01, close_volume=0.01
    )
    compiled, compiled_strategy = _fractional_exit_run(
        execution="compiled", step_size=0.01, close_volume=0.01
    )

    assert not [fill for fill in reference.fills if fill.client_tag == "grid:take"]
    assert not [fill for fill in compiled.fills if fill.client_tag == "grid:take"]
    assert float(reference.final_base_holdings) == pytest.approx(0.025)
    assert reference_strategy.pending_exit_at_bar3 == pytest.approx((0.025, 0.02))
    assert compiled_strategy.pending_exit_at_bar3 == pytest.approx((0.025, 0.02))
    assert compiled.timing.compiled_kernel_calls > 0
    assert compiled.fills == reference.fills
    assert compiled.events == reference.events
    assert compiled.economic_fingerprint == reference.economic_fingerprint


def test_fractional_spot_exit_without_declared_step_keeps_exact_close_quantity() -> None:
    result, _ = _fractional_exit_run(execution="reference", step_size=0.0)

    exit_fills = [fill for fill in result.fills if fill.client_tag == "grid:take"]
    assert [fill.qty for fill in exit_fills] == pytest.approx([0.025])
    assert result.final_base_holdings == 0


@pytest.mark.parametrize(
    ("quantity", "min_qty", "min_notional", "reason"),
    [
        (0.005, 0.01, 0.1, "min_qty"),
        (0.01, 0.001, 2.0, "min_notional"),
    ],
)
def test_zero_step_reduce_only_placement_still_enforces_venue_minimums(
    quantity: float, min_qty: float, min_notional: float, reason: str
) -> None:
    class BelowMinimumExit(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_limit(
                    Side.SELL,
                    105.0,
                    quantity,
                    reduce_only=True,
                    client_tag="grid:take",
                )
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    config = _config(
        initial_cash=4.0,
        bootstrap=BootstrapConfig(base_fraction=1.0),
        exchange_rules=ExchangeRulesConfig(
            enabled=True,
            tick_size=0.01,
            step_size=0.0,
            min_qty=min_qty,
            min_notional=min_notional,
        ),
    )
    result = BacktestEngine(config).run(
        _data([(100.0, 100.0, 100.0, 100.0, 10.0), (100.0, 106.0, 99.0, 100.0, 10.0)]),
        BelowMinimumExit(),
    )

    assert result.rejections.get(reason, 0) == 1
    assert float(result.final_base_holdings) == pytest.approx(0.04)
    assert not any(
        getattr(event, "client_tag", None) == "grid:take"
        and type(event).__name__ == "OrderPlacedEvent"
        for event in result.events
    )


@pytest.mark.parametrize(
    ("min_qty", "min_notional", "reason"),
    [(0.01, 0.1, "min_qty"), (0.001, 1.0, "min_notional")],
)
def test_zero_step_reduce_only_fill_still_enforces_venue_minimums(
    min_qty: float, min_notional: float, reason: str
) -> None:
    class PartialExit(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                EngineAction.place_limit(
                    Side.SELL, 105.0, 0.02, reduce_only=True, client_tag="grid:take"
                )
            ]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            return []

    config = _config(
        initial_cash=4.0,
        bootstrap=BootstrapConfig(base_fraction=1.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5),
        exchange_rules=ExchangeRulesConfig(
            enabled=True,
            tick_size=0.01,
            step_size=0.0,
            min_qty=min_qty,
            min_notional=min_notional,
        ),
    )
    result = BacktestEngine(config).run(
        _data(
            [
                (100.0, 100.0, 100.0, 100.0, 10.0),
                (100.0, 106.0, 99.0, 100.0, 0.01),
            ]
        ),
        PartialExit(),
    )

    assert result.rejections.get(reason, 0) == 1
    assert not [fill for fill in result.fills if fill.client_tag == "grid:take"]
    assert float(result.final_base_holdings) == pytest.approx(0.04)


def test_reduce_only_spot_close_below_step_is_rejected_with_residual_visible() -> None:
    class TinyClose(Strategy):
        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [EngineAction.place_limit(Side.BUY, 100.0, 0.01, client_tag="tiny-buy")]

        def on_bar(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.account.base_inventory <= 0:
                return []
            return [
                EngineAction.place_limit(
                    Side.SELL, 105.0, ctx.account.base_inventory,
                    reduce_only=True, client_tag="grid:take",
                )
            ]

    config = _config(
        initial_cash=100.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5),
        exchange_rules=ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.01, min_qty=0.01, min_notional=0.0
        )
    )
    result = BacktestEngine(config).run(
        _data([(100.0, 101.0, 100.0, 100.0, 10.0), (100.0, 101.0, 99.0, 100.0, 0.01)]),
        TinyClose(),
    )

    assert float(result.final_base_holdings) == pytest.approx(0.005)
    assert result.rejections.get("min_qty", 0) == 1
    assert not any(
        getattr(event, "client_tag", None) == "grid:take"
        for event in result.events
        if hasattr(event, "qty")
    )


def test_grid_exit_size_tracks_venue_step_without_repeated_replacement() -> None:
    class ExitSizingGrid(GridStrategy):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            super().__init__(*args, **kwargs)
            self.exit_action_quantities = []

        def on_start(self, ctx):  # type: ignore[no-untyped-def]
            return [
                *super().on_start(ctx),
                EngineAction.place_limit(Side.BUY, 1.0, 0.01, client_tag="kernel:one"),
                EngineAction.place_limit(Side.BUY, 1.0, 0.01, client_tag="kernel:two"),
            ]

        def _manage_exits(self, ctx):  # type: ignore[no-untyped-def]
            actions = super()._manage_exits(ctx)
            self.exit_action_quantities.extend(
                action.qty
                for action in actions
                if action.client_tag in {"grid:stop", "grid:take"}
            )
            return actions

    grid = GridConfig(
        levels=5,
        lower=90.0,
        upper=100.0,
        direction="long",
        take_profit_frac=0.05,
    )
    strategy = ExitSizingGrid.from_config(grid, FixedBaseSizing(0.03))
    config = _config(
        fill=FillConfig(mode=FillMode.CONSERVATIVE, participation=0.5),
        exchange_rules=ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.01, min_qty=0.01, min_notional=0.0
        ),
    )
    result = BacktestEngine(config).run(
        _data(
            [
                (100.0, 100.0, 100.0, 100.0, 10.0),
                (100.0, 100.0, 97.0, 99.0, 0.05),
                (100.0, 102.0, 100.0, 101.0, 10.0),
                (100.0, 102.0, 100.0, 101.0, 10.0),
            ]
        ),
        strategy,
    )

    take_places = [
        event for event in result.events
        if getattr(event, "client_tag", None) == "grid:take"
        and type(event).__name__ == "OrderPlacedEvent"
    ]
    take_cancels = [
        event for event in result.events
        if type(event).__name__ == "OrderCancelledEvent"
        and event.order_id == take_places[0].order_id
    ]
    assert [event.qty for event in take_places] == pytest.approx([0.02])
    assert strategy.exit_action_quantities == pytest.approx([0.02])
    assert all(
        round(quantity / 0.01) * 0.01 == pytest.approx(quantity)
        for quantity in strategy.exit_action_quantities
    )
    assert len(take_cancels) == 1
    assert float(result.final_base_holdings) == pytest.approx(0.005)
    assert strategy.untradeable_exit_base_qty == pytest.approx(0.005)
