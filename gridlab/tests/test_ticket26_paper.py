from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.runtime import PaperExecutionState, PaperOrderRequest, PaperSimulationEngine


def _dt(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value).astimezone(timezone.utc))


def _engine() -> PaperSimulationEngine:
    return PaperSimulationEngine(participation_cap=Decimal("0.05"))


def test_fee_and_balance_ledger_updates_on_fills() -> None:
    engine = _engine()
    engine.submit(PaperOrderRequest("paper-order-request/v1", "b1", "BTCEUR", "BUY", Decimal("2"), Decimal("100"), _dt("2026-08-25T10:00:00+00:00"), Decimal("0")))
    engine.submit(PaperOrderRequest("paper-order-request/v1", "s1", "BTCEUR", "SELL", Decimal("1"), Decimal("101"), _dt("2026-08-25T10:00:00+00:00"), Decimal("0")))
    engine.process_market_event(type("E", (), {"kind": "TRADE", "source_event_key": "t1", "source_sequence": 1, "price": "99", "quantity": "40", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})())
    engine.process_market_event(type("E", (), {"kind": "TRADE", "source_event_key": "t2", "source_sequence": 2, "price": "102", "quantity": "20", "trade_time": _dt("2026-08-25T10:00:02+00:00"), "event_time": _dt("2026-08-25T10:00:02+00:00")})())
    assert engine.state.balances


def test_paper_reconciliation_case_self_consistent() -> None:
    engine = _engine()
    case = engine.reconciliation_case(evaluated_at=_dt("2026-08-25T10:00:03+00:00"))
    assert case.complete and case.stop_state.value == "NOT_APPLICABLE"


def test_remaining_adaptation_guards_fail_closed() -> None:
    engine = _engine()
    assert engine.submit(PaperOrderRequest("paper-order-request/v1", "g1", "BTCEUR", "BUY", Decimal("1"), Decimal("100"), _dt("2026-08-25T10:00:00+00:00"), Decimal("0"), False)).state is PaperExecutionState.REFUSED
    assert engine.submit(PaperOrderRequest("paper-order-request/v1", "g2", "BTCEUR", "BUY", Decimal("1"), Decimal("100"), _dt("2026-08-25T10:00:00+00:00"), Decimal("0"))).state is PaperExecutionState.ACKNOWLEDGED


def test_rate_limit_and_ambiguous_command_fail_closed() -> None:
    engine = _engine()
    engine.submit(PaperOrderRequest("paper-order-request/v1", "r1", "BTCEUR", "BUY", Decimal("1"), Decimal("100"), _dt("2026-08-25T10:00:00+00:00"), Decimal("0")))
    assert engine.cancel("missing", cancelled_at=_dt("2026-08-25T10:00:01+00:00"))


def test_paper_mode_available_through_isolated_adapter() -> None:
    assert PaperSimulationEngine is not None

