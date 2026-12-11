from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper import (
    PaperBalanceRecord,
    PaperExecutionState,
    PaperOrderRequest,
    PaperSimulationEngine,
)
from gridlab.runtime.paper_snapshot_codec import encode_snapshot


def _engine() -> PaperSimulationEngine:
    return PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        initial_base=Decimal("1"),
        initial_quote=Decimal("1000"),
        execution_profile="ENGINEERING_PAPER",
        fee_rate=Decimal("0.001"),
        fee_asset="BTC",
        base_asset="BTC",
        quote_asset="EUR",
        market_data_policy_identity="sha256:" + "4" * 64,
    )


def _request() -> PaperOrderRequest:
    return PaperOrderRequest(
        schema_version="paper-order-request/v1",
        order_id="order-1",
        symbol="BTCEUR",
        side="BUY",
        quantity=Decimal("0.1"),
        limit_price=Decimal("101"),
        submitted_at=DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc)),
        queue_ahead=Decimal("0"),
        strategy_intent_id="sha256:" + "a" * 64,
        epoch_id="epoch-1",
        rung_id="rung-1",
        paired_rung_id="rung-2",
    )


def test_integrity_check_returns_durable_snapshot_identity_and_summary() -> None:
    engine = _engine()
    engine.submit(_request())

    result = engine.check_integrity()

    assert result.schema_version == "paper-simulation-integrity/v1"
    assert result.snapshot_identity == json.loads(encode_snapshot(engine.snapshot()))["identity"]
    assert result.order_count == 1
    assert result.open_order_count == 1
    assert result.fill_count == 0
    assert result.base_holdings == Decimal("1")
    assert result.quote_holdings == Decimal("1000")
    assert result.frozen is False
    assert engine.check_integrity() == result


@pytest.mark.parametrize("corruption", ["malformed", "replay", "partial"])
def test_integrity_check_fails_closed_for_malformed_replayed_or_unsupported_state(
    corruption: str,
) -> None:
    engine = _engine()
    order = engine.submit(_request())
    if corruption == "malformed":
        order = replace(order, quantity=Decimal("-0.1"), accepted_quantity=Decimal("-0.1"))
        engine._state = replace(engine.state, orders=(order,))
        expected = "order terms are malformed"
    elif corruption == "replay":
        engine._state = replace(engine.state, orders=(order, order))
        expected = "replayed order identity"
    else:
        order = replace(order, state=PaperExecutionState.PARTIALLY_FILLED)
        engine._state = replace(engine.state, orders=(order,))
        expected = "partial_grid_fills_are_not_supported"

    with pytest.raises(ValueError, match=expected):
        engine.check_integrity()


def test_integrity_check_rejects_malformed_balances_before_the_first_fill() -> None:
    engine = _engine()
    occurred = DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc))
    balances = (
        PaperBalanceRecord(
            schema_version="paper-balance-record/v1",
            asset="BTC",
            execution_mode="PAPER_SIMULATED",
            available=Decimal("NaN"),
            locked=Decimal("0"),
            event_time=occurred,
        ),
        PaperBalanceRecord(
            schema_version="paper-balance-record/v1",
            asset="EUR",
            execution_mode="PAPER_SIMULATED",
            available=Decimal("1000"),
            locked=Decimal("0"),
            event_time=occurred,
        ),
    )
    engine._state = replace(engine.state, balances=balances)

    with pytest.raises(ValueError, match="balance records are malformed"):
        engine.check_integrity()
