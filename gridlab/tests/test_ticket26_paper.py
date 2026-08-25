from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.runtime import (
    PaperBalanceRecord,
    PaperEvidenceKind,
    PaperEvidenceReference,
    PaperExecutionState,
    PaperFillRecord,
    PaperOrderRecord,
    PaperSimulationState,
)


def _dt(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value).astimezone(timezone.utc))


def test_paper_records_are_locally_simulated_and_labelled() -> None:
    evidence = PaperEvidenceReference(
        schema_version="paper-evidence-reference/v1",
        kind=PaperEvidenceKind.TRADE,
        event_id="trade-1",
        source_event_key="src-1",
        source_sequence=1,
        event_time=_dt("2026-08-25T10:00:00+00:00"),
    )
    order = PaperOrderRecord(
        schema_version="paper-order-record/v1",
        order_id="order-1",
        execution_mode="PAPER_SIMULATED",
        symbol="BTCEUR",
        side="BUY",
        quantity=Decimal("0.1"),
        limit_price=Decimal("100"),
        state=PaperExecutionState.ACKNOWLEDGED,
        acknowledgements=(evidence,),
    )
    fill = PaperFillRecord(
        schema_version="paper-fill-record/v1",
        fill_id="fill-1",
        order_id="order-1",
        execution_mode="PAPER_SIMULATED",
        quantity=Decimal("0.05"),
        price=Decimal("99"),
        fee=Decimal("0.01"),
        state=PaperExecutionState.PARTIALLY_FILLED,
        evidence=(evidence,),
    )
    balance = PaperBalanceRecord(
        schema_version="paper-balance-record/v1",
        asset="EUR",
        execution_mode="PAPER_SIMULATED",
        available=Decimal("1000"),
        locked=Decimal("0"),
        event_time=_dt("2026-08-25T10:00:00+00:00"),
    )
    state = PaperSimulationState(
        schema_version="paper-simulation-state/v1",
        queue_ahead=Decimal("2"),
        liquidity_budget=Decimal("0.5"),
        participation_cap=Decimal("0.05"),
        orders=(order,),
        fills=(fill,),
        balances=(balance,),
        journal=("admitted",),
    )

    assert order.execution_mode == "PAPER_SIMULATED"
    assert fill.evidence[0].evidence_id.startswith("sha256:")
    assert state.frozen is False


def test_paper_rejects_invalid_label_or_identity() -> None:
    try:
        PaperOrderRecord(
            schema_version="paper-order-record/v1",
            order_id="",
            execution_mode="LIVE",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=None,
            state=PaperExecutionState.REFUSED,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("expected paper order validation to fail closed")
