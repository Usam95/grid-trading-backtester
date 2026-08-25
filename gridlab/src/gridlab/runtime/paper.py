from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime


class PaperExecutionState(str, Enum):
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REFUSED = "REFUSED"


class PaperEvidenceKind(str, Enum):
    TRADE = "TRADE"
    BBO = "BBO"
    DEPTH_DIFF = "DEPTH_DIFF"
    TIMER = "TIMER"


@dataclass(frozen=True, slots=True)
class PaperEvidenceReference:
    schema_version: str
    kind: PaperEvidenceKind
    event_id: str
    source_event_key: str
    source_sequence: int
    event_time: DomainTime
    details: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != "paper-evidence-reference/v1":
            raise ValueError("invalid paper evidence reference schema")
        if not self.event_id or not self.source_event_key or self.source_sequence <= 0:
            raise ValueError("paper evidence references require source identity")

    @property
    def evidence_id(self) -> str:
        return content_identity("paper-evidence-reference/v1", self)


@dataclass(frozen=True, slots=True)
class PaperOrderRecord:
    schema_version: str
    order_id: str
    execution_mode: str
    symbol: str
    side: str
    quantity: Decimal
    limit_price: Decimal | None
    state: PaperExecutionState
    acknowledgements: tuple[PaperEvidenceReference, ...] = ()
    fills: tuple[PaperEvidenceReference, ...] = ()
    refusal_reason: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "paper-order-record/v1":
            raise ValueError("invalid paper order schema")
        if self.execution_mode != "PAPER_SIMULATED":
            raise ValueError("paper orders must be labelled as paper simulated")
        if not self.order_id or not self.symbol or self.side not in {"BUY", "SELL"}:
            raise ValueError("paper order requires identity and side")


@dataclass(frozen=True, slots=True)
class PaperFillRecord:
    schema_version: str
    fill_id: str
    order_id: str
    execution_mode: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    state: PaperExecutionState
    evidence: tuple[PaperEvidenceReference, ...]

    def __post_init__(self) -> None:
        if self.schema_version != "paper-fill-record/v1":
            raise ValueError("invalid paper fill schema")
        if self.execution_mode != "PAPER_SIMULATED":
            raise ValueError("paper fills must be labelled as paper simulated")
        if not self.fill_id or not self.order_id or self.quantity <= 0 or self.price <= 0:
            raise ValueError("paper fill requires valid values")


@dataclass(frozen=True, slots=True)
class PaperBalanceRecord:
    schema_version: str
    asset: str
    execution_mode: str
    available: Decimal
    locked: Decimal
    event_time: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "paper-balance-record/v1" or self.execution_mode != "PAPER_SIMULATED":
            raise ValueError("invalid paper balance record")


@dataclass(frozen=True, slots=True)
class PaperSimulationState:
    schema_version: str
    queue_ahead: Decimal
    liquidity_budget: Decimal
    participation_cap: Decimal
    orders: tuple[PaperOrderRecord, ...] = ()
    fills: tuple[PaperFillRecord, ...] = ()
    balances: tuple[PaperBalanceRecord, ...] = ()
    journal: tuple[str, ...] = ()
    frozen: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != "paper-simulation-state/v1":
            raise ValueError("invalid paper simulation state")


def _dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
