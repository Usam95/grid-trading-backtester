from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.config.config import BacktestConfig
from gridlab.config.models import BootstrapConfig
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import Strategy
from gridlab.core.actions import GridOrderIntent
from gridlab.core.enums import OrderType, Side
from gridlab.core.models import Order

from engine_candles import ds, make_candles


class _NoActionStrategy(Strategy):
    def __init__(self):
        self.contexts = []

    def on_start(self, ctx):
        self.contexts.append(ctx)
        return []

    def on_bar(self, _ctx):
        self.contexts.append(_ctx)
        return []


def _accounting() -> GridProjectionAccounting:
    return GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket117",
            allocation_id="allocation:ticket117",
            base_asset="BTC",
            quote_asset="USDT",
            venue_quantity_step=None,
            venue_minimum_quantity=None,
            fee_policy_id="fee-policy:ticket117",
        )
    )


def test_exact_decision_snapshot_is_absent_until_started_and_is_immutable():
    accounting = _accounting()

    assert accounting.decision_snapshot is None

    accounting.start(
        initial_quote_allocation=100,
        event_time=DomainTime(datetime(2026, 1, 1, tzinfo=timezone.utc)),
    )
    first = accounting.decision_snapshot

    assert first is accounting.projection
    assert first is not None
    assert first.run_id == "run:ticket117"
    assert first.allocation_id == "allocation:ticket117"
    with pytest.raises((AttributeError, TypeError)):
        first.processing_position = 99

    accounting._mark_unavailable("test_unavailable")
    assert accounting.decision_snapshot is None
    assert first.processing_position == 1


def test_exact_mode_requires_accounting_and_supplies_real_projection_snapshots():
    candles = make_candles([100.0])
    data = ds(candles, symbol="BTCUSDT")
    engine = BacktestEngine(BacktestConfig(symbol="BTCUSDT", initial_cash=1000.0))

    with pytest.raises(ValueError, match="require canonical allocation accounting"):
        engine.run(data, _NoActionStrategy(), exact_order_decision_provider=lambda _boundary: ())

    accounting = _accounting()
    boundaries = []
    strategy = _NoActionStrategy()

    def provide(boundary):
        boundaries.append(boundary)
        return ()

    result = engine.run(
        data,
        strategy,
        accounting=accounting,
        exact_order_decision_provider=provide,
        execution="reference",
    )

    assert result.bars == 1
    assert [item.phase for item in boundaries] == ["initial", "bar", "finish"]
    assert all(item.allocation is not None for item in boundaries)
    assert all(item.allocation is accounting.projection for item in boundaries)
    assert all(item.run_id == "run:ticket117" for item in boundaries)
    assert all(item.allocation_id == "allocation:ticket117" for item in boundaries)
    assert all(item.fee_policy_id == "fee-policy:ticket117" for item in boundaries)
    assert all(ctx.exact_decision_mode for ctx in strategy.contexts)
    with pytest.raises((AttributeError, TypeError)):
        boundaries[0].candle.close = 0


def test_exact_provider_cannot_return_untyped_or_stale_inputs():
    candles = make_candles([100.0])
    data = ds(candles, symbol="BTCUSDT")
    engine = BacktestEngine(BacktestConfig(symbol="BTCUSDT", initial_cash=1000.0))

    with pytest.raises(TypeError, match="must return OrderDecisionInput"):
        engine.run(
            data,
            _NoActionStrategy(),
            accounting=_accounting(),
            exact_order_decision_provider=lambda _boundary: (object(),),
            execution="reference",
        )


def test_exact_mode_rejects_bootstrap_before_inventory_or_ledger_mutation():
    candles = make_candles([100.0])
    data = ds(candles, symbol="BTCUSDT")
    engine = BacktestEngine(
        BacktestConfig(
            symbol="BTCUSDT",
            initial_cash=1000.0,
            bootstrap=BootstrapConfig(base_fraction=0.25),
        )
    )
    accounting = _accounting()
    provider_calls = []

    with pytest.raises(ValueError, match="bootstrap inventory lacks canonical rung provenance"):
        engine.run(
            data,
            _NoActionStrategy(),
            accounting=accounting,
            exact_order_decision_provider=lambda boundary: provider_calls.append(boundary) or (),
            execution="reference",
        )

    assert provider_calls == []
    assert accounting.decision_snapshot is None
    assert accounting.projection.processing_position == 0


def test_exact_order_preserves_declared_principal_when_accepted_notional_differs():
    accounting = _accounting()
    accounting.start(
        initial_quote_allocation=100,
        event_time=DomainTime(datetime(2026, 1, 1, tzinfo=timezone.utc)),
    )
    intent = GridOrderIntent(
        grid_plan_epoch_id="epoch:exact",
        rung_id="rung:buy",
        paired_rung_id="rung:sell",
        paired_price=161.0,
        role="origin_buy",
        fixed_quote_principal=Decimal("20"),
        strategy_intent_id="intent:exact-1",
    )
    order = Order(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        qty=0.124998,
        price=160.0,
        id="order:exact-1",
    )

    accounting.accepted_order(
        order,
        intent,
        event_time=DomainTime(datetime(2026, 1, 1, tzinfo=timezone.utc)),
    )

    assert Decimal(str(order.qty)) * Decimal(str(order.price)) == Decimal("19.99968000")
    assert accounting.available is True
    managed = accounting.projection.managed_order(order.id)
    assert managed.fixed_quote_principal == Decimal("20")
