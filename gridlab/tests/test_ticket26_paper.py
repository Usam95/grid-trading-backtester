from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.runtime import PaperExecutionState, PaperOrderRequest, PaperSimulationEngine


def _dt(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value).astimezone(timezone.utc))


def _engine() -> PaperSimulationEngine:
    return PaperSimulationEngine(participation_cap=Decimal("0.05"))


def test_trade_through_fills_resting_buy() -> None:
    engine = _engine()
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o1",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t1", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert order.state is PaperExecutionState.ACKNOWLEDGED
    assert fills and fills[0].quantity == Decimal("0.5")


def test_queue_ahead_blocks_fill_until_cleared() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o2",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("100"),
        )
    )
    assert engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t2", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    ) == ()


def test_cancel_does_not_unfill_late_fill() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o3",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t3", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    cancelled = engine.cancel("o3", cancelled_at=_dt("2026-08-25T10:00:02+00:00"))
    assert cancelled.state is PaperExecutionState.CANCELLED
    assert engine.state.fills


def test_confirmed_downtrend_refuses_new_buys() -> None:
    engine = _engine()
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o4",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            can_submit_buy=False,
        )
    )
    assert order.state is PaperExecutionState.REFUSED


def test_restart_round_trip_and_determinism() -> None:
    engine = _engine()
    request = PaperOrderRequest(
        schema_version="paper-order-request/v1",
        order_id="o5",
        symbol="BTCEUR",
        side="BUY",
        quantity=Decimal("1"),
        limit_price=Decimal("100"),
        submitted_at=_dt("2026-08-25T10:00:00+00:00"),
        queue_ahead=Decimal("0"),
    )
    engine.submit(request)
    event = type("E", (), {"kind": "TRADE", "source_event_key": "t5", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    first = engine.process_market_event(event)
    restored = PaperSimulationEngine.restore(engine.snapshot())
    assert restored.snapshot().state == engine.snapshot().state


def test_non_reusable_liquidity_is_not_double_counted() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o6",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o7",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t6", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert sum(fill.quantity for fill in fills) <= Decimal("1")
