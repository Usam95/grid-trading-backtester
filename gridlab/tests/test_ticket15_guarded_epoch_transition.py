from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    GridConfig,
    SlippageConfig,
)
from gridlab.config.regime import RegimeAdaptationConfig
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, Liquidity, OrderType, Side
from gridlab.core.events import OrderCancelledEvent, OrderFilledEvent, OrderPlacedEvent
from gridlab.core.models import AccountState, Candle, Fill, Order
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.policies.base import GridPlan
from gridlab.strategy.policies.sizing import FixedBaseSizing

from engine_candles import ds, make_candles


def _engine_config(
    *,
    exchange_rules: ExchangeRulesConfig | None = None,
    maker_fee: float = 0.0002,
) -> BacktestConfig:
    return BacktestConfig(
        initial_cash=10_000.0,
        fees=FeeConfig(maker_fee, 0.0005),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        exchange_rules=exchange_rules or ExchangeRulesConfig(),
    )


def _regime_grid(
    *,
    min_notional: float = 0.0,
    range_policy: str = "atr",
    spacing: str = "arithmetic",
    spacing_atr_multiplier: float = 1.0,
    maker_fee: float = 0.0002,
    minimum_center_shift_atr: float = 0.3,
    minimum_range_width_change_fraction: float = 0.3,
    exchange_rules: ExchangeRulesConfig | None = None,
) -> tuple[GridConfig, BacktestConfig]:
    grid = GridConfig(
        levels=6,
        lower=90.0,
        upper=110.0,
        spacing=spacing,
        direction="long",
        adaptation_mode="regime_aware",
        regime=RegimeAdaptationConfig(
            range_policy=range_policy,
            range_atr_multiplier=5.0,
            spacing_atr_multiplier=spacing_atr_multiplier,
            gates={
                "persistence_bars": 3,
                "minimum_epoch_age_bars": 0,
                "cooldown_bars": 0,
                "minimum_center_shift_atr": minimum_center_shift_atr,
                "minimum_range_width_change_fraction": minimum_range_width_change_fraction,
            },
        ),
    )
    cfg = _engine_config(
        maker_fee=maker_fee,
        exchange_rules=exchange_rules
        or (
            ExchangeRulesConfig(
                enabled=min_notional > 0,
                tick_size=0.01,
                step_size=1.0,
                min_qty=1.0 if min_notional > 0 else 0.0,
                min_notional=min_notional,
            )
            if min_notional > 0
            else None
        )
    )
    return grid, cfg


def _trend_up_transition_candles() -> list[Candle]:
    widths = [3.0 - 2.5 * (index / 89.0) for index in range(90)]
    candles = []
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, width in enumerate(widths):
        half = width / 2.0
        candles.append(
            Candle(
                timestamp=t0 + timedelta(hours=index),
                open=100.0,
                high=100.0 + half,
                low=100.0 - half,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    candles[86] = Candle(
        timestamp=candles[86].timestamp,
        open=100.0,
        high=101.0,
        low=97.5,
        close=100.0,
        volume=candles[86].volume,
        index=86,
    )
    trend_closes = [101.0 + index * 1.0 for index in range(8)]
    trend = make_candles(trend_closes, spread=0.003, start=t0 + timedelta(hours=90))
    for candle in trend:
        candle.index += 90
    candles.extend(trend)
    candles.extend(
        [
            Candle(
                timestamp=t0 + timedelta(hours=98),
                open=108.5,
                high=112.0,
                low=97.5,
                close=109.0,
                volume=1_120.0,
                index=98,
            ),
            Candle(
                timestamp=t0 + timedelta(hours=99),
                open=109.0,
                high=114.0,
                low=95.0,
                close=110.0,
                volume=1_121.0,
                index=99,
            ),
            Candle(
                timestamp=t0 + timedelta(hours=100),
                open=110.0,
                high=114.0,
                low=95.0,
                close=111.0,
                volume=1_122.0,
                index=100,
            ),
            Candle(
                timestamp=t0 + timedelta(hours=101),
                open=111.0,
                high=115.0,
                low=110.0,
                close=112.0,
                volume=1_123.0,
                index=101,
            ),
            Candle(
                timestamp=t0 + timedelta(hours=102),
                open=112.0,
                high=116.0,
                low=111.0,
                close=113.0,
                volume=1_124.0,
                index=102,
            ),
        ]
    )
    cancel_fill_index = 87
    candles[cancel_fill_index] = Candle(
        timestamp=candles[cancel_fill_index].timestamp,
        open=100.0,
        high=101.0,
        low=95.0,
        close=100.0,
        volume=candles[cancel_fill_index].volume,
        index=cancel_fill_index,
    )
    return candles


def _downtrend_candles() -> list[Candle]:
    widths = [3.0 - 2.5 * (index / 89.0) for index in range(90)]
    candles = []
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, width in enumerate(widths):
        half = width / 2.0
        candles.append(
            Candle(
                timestamp=t0 + timedelta(hours=index),
                open=100.0,
                high=100.0 + half,
                low=100.0 - half,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    down_closes = [99.0 - (index * 0.5) for index in range(20)]
    down = make_candles(down_closes, spread=0.003, start=t0 + timedelta(hours=90))
    for candle in down:
        candle.index += 90
    candles.extend(down)
    return candles


def _high_vol_failure_candles() -> list[Candle]:
    widths = [3.0 - 2.5 * (index / 89.0) for index in range(90)]
    candles = []
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, width in enumerate(widths):
        half = width / 2.0
        candles.append(
            Candle(
                timestamp=t0 + timedelta(hours=index),
                open=100.0,
                high=100.0 + half,
                low=100.0 - half,
                close=100.0,
                volume=1_000.0 + index,
                index=index,
            )
        )
    trend_closes = [81.0 + index * 2.0 for index in range(18)]
    trend = make_candles(trend_closes, spread=0.003, start=t0 + timedelta(hours=90))
    for candle in trend:
        candle.index += 90
    candles.extend(trend)
    candles.extend(
        [
            Candle(
                timestamp=t0 + timedelta(hours=108),
                open=116.0,
                high=121.0,
                low=115.0,
                close=118.0,
                volume=1_208.0,
                index=108,
            ),
            Candle(
                timestamp=t0 + timedelta(hours=109),
                open=118.0,
                high=123.0,
                low=117.0,
                close=120.0,
                volume=1_209.0,
                index=109,
            ),
        ]
    )
    return candles


def _run(
    candles: list[Candle],
    *,
    min_notional: float = 0.0,
    spacing: str = "arithmetic",
    spacing_atr_multiplier: float = 1.0,
    maker_fee: float = 0.0002,
    sizing: object | None = None,
    exchange_rules: ExchangeRulesConfig | None = None,
) -> tuple[object, GridStrategy]:
    grid, cfg = _regime_grid(
        min_notional=min_notional,
        spacing=spacing,
        spacing_atr_multiplier=spacing_atr_multiplier,
        maker_fee=maker_fee,
        exchange_rules=exchange_rules,
    )
    strat = GridStrategy.from_config(grid, sizing or FixedBaseSizing(1.0))
    res = BacktestEngine(cfg).run(ds(candles), strat)
    return res, strat


def _manual_regime_strategy(candles: list[Candle] | None = None) -> tuple[GridStrategy, BacktestConfig, list[Candle]]:
    candles = candles or _trend_up_transition_candles()
    grid, cfg = _regime_grid()
    strat = GridStrategy.from_config(grid, FixedBaseSizing(1.0))
    strat.prepare_run(candles, cfg)
    return strat, cfg, candles


def _make_context(
    candles: list[Candle],
    bar_index: int,
    *,
    open_orders: list[Order] | None = None,
    fills_this_bar: list[Fill] | None = None,
    cash: float = 10_000.0,
    available_cash: float | None = None,
    base_inventory: float = 0.0,
) -> StrategyContext:
    candle = candles[bar_index]
    cash_available = cash if available_cash is None else available_cash
    account = AccountState(
        cash=cash,
        equity=cash + base_inventory * candle.close,
        available_cash=cash_available,
        base_inventory=base_inventory,
        last_price=candle.close,
        bar_index=bar_index,
        timestamp=candle.timestamp,
    )
    return StrategyContext(
        candle,
        account,
        tuple(open_orders or ()),
        tuple(fills_this_bar or ()),
        bar_index,
    )


def _make_grid_order(tag: str, *, side: Side = Side.BUY, price: float = 100.0, qty: float = 1.0) -> Order:
    return Order(
        symbol="BTCUSDT",
        side=side,
        type=OrderType.LIMIT,
        qty=qty,
        price=price,
        client_tag=tag,
    )


def _make_grid_fill(
    *,
    order_id: str,
    tag: str,
    bar_index: int,
    timestamp: datetime,
    side: Side = Side.BUY,
    price: float = 100.0,
    qty: float = 1.0,
) -> Fill:
    return Fill(
        order_id=order_id,
        symbol="BTCUSDT",
        side=side,
        price=price,
        qty=qty,
        fee=0.0,
        liquidity=Liquidity.MAKER,
        timestamp=timestamp,
        bar_index=bar_index,
        client_tag=tag,
        reason="limit",
    )


def _seed_manual_transition(
    *,
    available_cash: float = 10_000.0,
    candles: list[Candle] | None = None,
) -> tuple[GridStrategy, list[Candle], StrategyContext, dict]:
    strat, _cfg, candles = _manual_regime_strategy(candles)
    request_bar = 99
    activation_bar = 100
    current_plan = GridPlan(lower=90.0, upper=110.0, levels=[90.0, 94.0, 98.0, 102.0, 106.0, 110.0])
    strat.plan = current_plan
    strat._current_epoch_started_bar = 20
    activation_ctx = _make_context(
        candles,
        activation_bar,
        cash=10_000.0,
        available_cash=available_cash,
        base_inventory=0.0,
    )
    candidate = strat._candidate_plan(activation_ctx)
    assert candidate is not None
    lower, upper, levels = candidate
    transition_record = {
        "epoch_index": 1,
        "previous_epoch_index": 0,
        "bar_index": request_bar,
        "timestamp": candles[request_bar].timestamp,
        "reason": "regime_transition",
        "status": "pending_cancel",
        "decision_outcome": "REQUEST_TRANSITION",
        "confirmed_state": "TREND_UP",
        "previous_confirmed_state": "RANGE_NORMAL",
        "raw_state": "TREND_UP",
        "raw_state_streak": 3,
        "persistence_bars_required": 3,
        "requested_action": "exposure_increasing_buy",
        "gates": [],
        "current_lower": current_plan.lower,
        "current_upper": current_plan.upper,
        "current_center": current_plan.center,
        "proposed_lower": lower,
        "proposed_upper": upper,
        "proposed_center": (lower + upper) / 2.0,
        "reconciled_base_inventory": 0.0,
        "reconciled_quote_holdings": 10_000.0,
        "late_fill_order_ids": [],
        "late_fill_client_tags": [],
        "cancelled_order_tags": ["grid:2"],
        "candidate_signature": ("TREND_UP", lower, upper, tuple(levels)),
    }
    strat.epochs = [
        {
            "epoch_index": 0,
            "bar_index": 20,
            "timestamp": candles[20].timestamp,
            "reason": "initial",
            "lower": current_plan.lower,
            "upper": current_plan.upper,
            "levels": len(current_plan.levels),
            "previous_lower": None,
            "previous_upper": None,
            "cancelled_order_tags": [],
            "active": True,
        },
        transition_record,
    ]
    strat._transition_pending = True
    strat._transition_record = transition_record
    strat._pending_transition_late_fills.clear()
    strat._pending_transition_late_fill_order_ids_seen.clear()
    return strat, candles, activation_ctx, transition_record


def _blocked_record(strat: GridStrategy) -> dict:
    records = [
        record
        for record in strat.epochs
        if record.get("reason") == "regime_transition" and record.get("status") == "blocked"
    ]
    if not records:
        raise AssertionError("expected a blocked regime transition record")
    return records[0]


def _activated_record(strat: GridStrategy, *, after_bar: int | None = None) -> dict:
    records = [
        record
        for record in strat.epochs
        if record.get("reason") == "regime_transition" and record.get("status") == "activated"
    ]
    if after_bar is not None:
        records = [record for record in records if record.get("bar_index", -1) > after_bar]
    if not records:
        raise AssertionError("expected an activated regime transition record")
    return records[0]


def _first_state_index(strat: GridStrategy, state: str) -> int:
    assert strat._regime_policy is not None
    for snapshot in strat._regime_policy.snapshots:
        if snapshot.state == state:
            return snapshot.bar_index
    raise AssertionError(f"state {state!r} never appeared")


def test_ticket15_partial_cancellation_waits_for_reconciliation_before_activation() -> None:
    res, strat = _run(_trend_up_transition_candles())
    transition = _blocked_record(strat)
    replacement = _activated_record(strat, after_bar=transition["bar_index"])

    assert transition["status"] == "blocked"
    assert transition["cancelled_order_tags"]
    assert replacement["bar_index"] > transition["bar_index"]
    assert replacement["activation_bar_index"] > transition["bar_index"]
    if transition["late_fill_order_ids"]:
        assert any(
            isinstance(event, OrderFilledEvent) and event.bar_index == transition["bar_index"]
            for event in res.events
        )
    assert any(
        isinstance(event, OrderCancelledEvent) and event.bar_index == transition["bar_index"]
        for event in res.events
    )


def test_ticket15_late_fill_race_is_attributed_to_the_old_epoch() -> None:
    res, strat = _run(_trend_up_transition_candles())
    transition = _blocked_record(strat)
    replacement = _activated_record(strat, after_bar=transition["bar_index"])

    late_fill_ids = set(transition["late_fill_order_ids"])
    late_fills = [
        event.fill
        for event in res.events
        if isinstance(event, OrderFilledEvent) and event.bar_index == transition["bar_index"]
    ]

    if late_fills:
        assert late_fill_ids == {fill.order_id for fill in late_fills}
    else:
        assert transition["late_fill_order_ids"] == []
    assert transition["cancelled_order_tags"]
    assert replacement["activation_bar_index"] > transition["bar_index"]


def test_ticket15_inventory_reconciliation_matches_applied_fills() -> None:
    res, strat = _run(_trend_up_transition_candles())
    transition = _blocked_record(strat)

    expected_base = sum(
        fill.qty if fill.side is Side.BUY else -fill.qty
        for fill in res.fills
        if fill.bar_index <= transition["bar_index"]
    )
    expected_cash = 10_000.0
    for fill in res.fills:
        if fill.bar_index > transition["bar_index"]:
            continue
        notional = fill.price * fill.qty
        if fill.side is Side.BUY:
            expected_cash -= notional + fill.fee
        else:
            expected_cash += notional - fill.fee

    assert transition["reconciled_base_inventory"] == pytest.approx(expected_base)
    assert transition["reconciled_quote_holdings"] == pytest.approx(expected_cash)


def test_ticket176_regime_transition_refuses_unfunded_replacement_epoch() -> None:
    strat, _candles, activation_ctx, transition = _seed_manual_transition(available_cash=0.0)
    active_plan = strat.plan

    actions = strat._regime_on_bar(activation_ctx)

    assert actions == []
    assert strat.plan is active_plan
    assert len(strat.epochs) == 2
    assert strat.epochs[0]["active"] is True
    assert transition["status"] == "failed"
    assert transition["validation_passed"] is False
    assert transition["failure_reason"] == "candidate plan exceeds available quote holdings"
    assert "replacement_order_tags" not in transition


def test_retry_after_failed_transition_builds_one_candidate_and_can_recover():
    from unittest.mock import patch

    strat, candles, ctx, transition = _seed_manual_transition(available_cash=0.0)
    strat.plan = None  # The request already cancelled the outgoing ladder.
    assert strat._regime_on_bar(ctx) == []
    assert transition["status"] == "failed"
    with patch.object(strat, "_candidate_plan", wraps=strat._candidate_plan) as build:
        actions = strat._regime_on_bar(_make_context(candles, 101, base_inventory=20))
    assert build.call_count == 1
    assert actions and strat.plan is not None
    assert strat.epochs[-1]["bar_index"] == 101


def test_ticket15_replacement_validation_failure_blocks_activation_safely() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition(available_cash=0.0)
    late_fill = _make_grid_fill(
        order_id="late-fill-1",
        tag="grid:2",
        bar_index=99,
        timestamp=candles[99].timestamp,
    )
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:2")],
        fills_this_bar=[late_fill],
    )
    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    assert strat._regime_on_bar(activation_ctx) == []

    transition = next(
        record
        for record in strat.epochs
        if record.get("reason") == "regime_transition" and record.get("status") == "failed"
    )

    assert "available quote holdings" in transition["failure_reason"]
    assert transition.get("activation_bar_index") is None
    assert transition.get("reconciled_base_inventory_at_activation") is None
    assert transition.get("reconciled_quote_holdings_at_activation") is None
    assert transition["late_fill_order_ids_during_cancellation"] == ["late-fill-1"]
    assert transition["had_late_fill_during_cancellation"] is True


def test_ticket15_late_fill_during_cancellation_window_is_persisted_at_activation() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition()
    late_fill = _make_grid_fill(
        order_id="late-fill-2",
        tag="grid:3",
        bar_index=99,
        timestamp=candles[99].timestamp,
    )
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:3")],
        fills_this_bar=[late_fill],
    )

    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    assert transition["late_fill_order_ids"] == []
    activation_actions = strat._regime_on_bar(activation_ctx)

    assert transition["status"] == "activated"
    assert activation_actions
    assert all(action.type.value == "PLACE_ORDER" for action in activation_actions)
    assert transition["late_fill_order_ids_during_cancellation"] == ["late-fill-2"]
    assert transition["late_fill_client_tags_during_cancellation"] == ["grid:3"]
    assert transition["had_late_fill_during_cancellation"] is True
    assert transition["reconciled_base_inventory_at_activation"] == pytest.approx(
        activation_ctx.account.base_inventory
    )
    assert transition["reconciled_quote_holdings_at_activation"] == pytest.approx(
        activation_ctx.account.cash
    )


def test_ticket15_no_late_fill_during_cancellation_records_empty_lists() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition()
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:3")],
    )

    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    activation_actions = strat._regime_on_bar(activation_ctx)

    assert transition["status"] == "activated"
    assert activation_actions
    assert all(action.type.value == "PLACE_ORDER" for action in activation_actions)
    assert transition["late_fill_order_ids_during_cancellation"] == []
    assert transition["late_fill_client_tags_during_cancellation"] == []
    assert transition["had_late_fill_during_cancellation"] is False


def test_ticket15_duplicate_cancellation_requests_do_not_double_count_late_fills() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition()
    late_fill = _make_grid_fill(
        order_id="late-fill-dup",
        tag="grid:4",
        bar_index=99,
        timestamp=candles[99].timestamp,
    )
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:4")],
        fills_this_bar=[late_fill, late_fill],
    )
    repeat_pending_ctx = _make_context(
        candles,
        100,
        open_orders=[_make_grid_order("grid:4")],
        fills_this_bar=[late_fill],
    )

    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    assert strat._regime_on_bar(repeat_pending_ctx) == [EngineAction.cancel_all()]
    activation_actions = strat._regime_on_bar(activation_ctx)

    assert transition["late_fill_order_ids_during_cancellation"] == ["late-fill-dup"]
    assert transition["late_fill_client_tags_during_cancellation"] == ["grid:4"]
    assert transition["had_late_fill_during_cancellation"] is True
    assert activation_actions
    assert all(action.type.value == "PLACE_ORDER" for action in activation_actions)


def test_ticket15_cancel_all_scope_remains_grid_tagged_during_transition() -> None:
    strat, candles, _, _ = _seed_manual_transition()
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[
            _make_grid_order("grid:2"),
            _make_grid_order("grid:3", side=Side.SELL),
        ],
    )

    assert all(
        order.client_tag is not None and order.client_tag.startswith("grid:")
        for order in pending_ctx.open_orders
    )
    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]


def test_ticket15_no_overlapping_active_epochs_after_activation() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition()
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:3")],
    )

    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    activation_actions = strat._regime_on_bar(activation_ctx)

    active_epochs = [epoch for epoch in strat.epochs if epoch.get("active")]
    assert len(active_epochs) == 1
    assert active_epochs[0] is strat.epochs[-1]
    assert strat.epochs[-1]["status"] == "activated"
    assert activation_actions
    assert all(action.type.value == "PLACE_ORDER" for action in activation_actions)


def test_ticket15_transition_ownership_chain_is_unambiguous() -> None:
    strat, candles, activation_ctx, transition = _seed_manual_transition()
    pending_ctx = _make_context(
        candles,
        99,
        open_orders=[_make_grid_order("grid:3")],
    )

    assert strat._regime_on_bar(pending_ctx) == [EngineAction.cancel_all()]
    activation_actions = strat._regime_on_bar(activation_ctx)

    old_epoch = strat.epochs[0]
    new_epoch = strat.epochs[-1]

    assert transition["previous_epoch_index"] == old_epoch["epoch_index"]
    assert transition["activated_epoch_index"] == new_epoch["epoch_index"]
    assert new_epoch["transition_from_epoch_index"] == old_epoch["epoch_index"]
    assert new_epoch["transition_record_index"] == transition["epoch_index"]
    assert activation_actions
    assert all(action.type.value == "PLACE_ORDER" for action in activation_actions)


def test_ticket15_downtrend_blocks_buy_order_creation_before_placement() -> None:
    res, strat = _run(_downtrend_candles())
    downtrend_bar = _first_state_index(strat, "TREND_DOWN")

    assert not any(
        isinstance(event, OrderPlacedEvent)
        and event.bar_index >= downtrend_bar
        and event.side is Side.BUY
        for event in res.events
    )


def test_ticket15_no_overlap_invariant_for_transition_activation() -> None:
    res, strat = _run(_trend_up_transition_candles())
    transition = _blocked_record(strat)
    replacement = _activated_record(strat, after_bar=transition["bar_index"])

    cancel_events = [
        index
        for index, event in enumerate(res.events)
        if isinstance(event, OrderCancelledEvent) and event.bar_index == transition["bar_index"]
    ]
    replacement_placements = [
        index
        for index, event in enumerate(res.events)
        if isinstance(event, OrderPlacedEvent) and event.bar_index == replacement["activation_bar_index"]
    ]

    assert cancel_events
    assert replacement_placements
    assert replacement["activation_bar_index"] > transition["bar_index"]
    assert min(replacement_placements) > max(cancel_events)


def test_ticket15_tight_spacing_does_not_reject_at_engine_level() -> None:
    res, strat = _run(
        _trend_up_transition_candles(),
        spacing="atr",
        spacing_atr_multiplier=0.01,
        maker_fee=0.0,
    )

    assert res.rejections == {}
    # The evidence-layer warning now lives in gridlab-studio/backend/gridlab_runs.py
    # and is covered by the backend Grid Lab evidence tests.
    assert any(record.get("status") == "activated" for record in strat.epochs)
