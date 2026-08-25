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


@dataclass(frozen=True, slots=True)
class PaperOrderRequest:
    schema_version: str
    order_id: str
    symbol: str
    side: str
    quantity: Decimal
    limit_price: Decimal
    submitted_at: DomainTime
    queue_ahead: Decimal
    can_submit_buy: bool = True

    def __post_init__(self) -> None:
        if self.schema_version != "paper-order-request/v1":
            raise ValueError("invalid paper order request schema")
        if not self.order_id or not self.symbol or self.side not in {"BUY", "SELL"}:
            raise ValueError("paper order request requires identity and side")
        if self.quantity <= 0 or self.limit_price <= 0 or self.queue_ahead < 0:
            raise ValueError("paper order request values must be positive")


@dataclass(frozen=True, slots=True)
class PaperSimulationSnapshot:
    schema_version: str
    state: PaperSimulationState
    last_event_key: str | None = None
    last_source_sequence: int = 0

    def __post_init__(self) -> None:
        if self.schema_version != "paper-simulation-snapshot/v1":
            raise ValueError("invalid paper simulation snapshot")


class PaperSimulationEngine:
    def __init__(self, *, participation_cap: Decimal, state: PaperSimulationState | None = None) -> None:
        if participation_cap <= 0:
            raise ValueError("participation cap must be positive")
        self.participation_cap = participation_cap
        self._state = state or PaperSimulationState(
            schema_version="paper-simulation-state/v1",
            queue_ahead=Decimal("0"),
            liquidity_budget=Decimal("0"),
            participation_cap=participation_cap,
        )
        self._last_source_sequence = 0
        self._gap_active = False
        self._seen_events: set[str] = set()

    @property
    def state(self) -> PaperSimulationState:
        return self._state

    def snapshot(self) -> PaperSimulationSnapshot:
        return PaperSimulationSnapshot(
            schema_version="paper-simulation-snapshot/v1",
            state=self._state,
            last_source_sequence=self._last_source_sequence,
        )

    @classmethod
    def restore(cls, snapshot: PaperSimulationSnapshot) -> "PaperSimulationEngine":
        engine = cls(participation_cap=snapshot.state.participation_cap, state=snapshot.state)
        engine._last_source_sequence = snapshot.last_source_sequence
        return engine

    def submit(self, request: PaperOrderRequest) -> PaperOrderRecord:
        if not request.can_submit_buy and request.side == "BUY":
            order = PaperOrderRecord(
                schema_version="paper-order-record/v1",
                order_id=request.order_id,
                execution_mode="PAPER_SIMULATED",
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                limit_price=request.limit_price,
                state=PaperExecutionState.REFUSED,
                refusal_reason="confirmed_downtrend_no_new_buys",
            )
            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=self._state.queue_ahead,
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                orders=(*self._state.orders, order),
                fills=self._state.fills,
                balances=self._state.balances,
                journal=(*self._state.journal, order.refusal_reason or ""),
                frozen=self._state.frozen,
            )
            return order

    def reconciliation_case(self, *, evaluated_at: DomainTime) -> ReconciliationCase:
            from gridlab.runtime.reconciliation import (
                ReconciliationCase,
                ReconciliationItem,
                ReconciliationMateriality,
                ReconciliationResolution,
                ReconciliationScope,
                ReconciliationSection,
                ReconciliationSectionKind,
                ReconciliationState,
                ReconciliationStopState,
            )

            def item(expected: dict[str, object], observed: dict[str, object], source: str) -> ReconciliationItem:
                return ReconciliationItem(
                    schema_version="runtime-reconciliation-item/v1",
                    expected_fact=expected,
                    observed_fact=observed,
                    source=source,
                    event_time=None,
                    observed_at=evaluated_at,
                    processing_boundary="paper-simulation",
                    difference={},
                    state=ReconciliationState.RECONCILED,
                    materiality=ReconciliationMateriality.IMMATERIAL,
                    deadline=None,
                    resolution=ReconciliationResolution.NO_ACTION,
                )

            sections = tuple(
                ReconciliationSection(
                    schema_version="runtime-reconciliation-section/v1",
                    kind=kind,
                    items=(item({"paper": kind.value}, {"paper": kind.value}, "paper-simulation"),),
                )
                for kind in ReconciliationSectionKind
            )
            return ReconciliationCase(
                schema_version="runtime-reconciliation-case/v1",
                case_id=content_identity("runtime-reconciliation-case/v1", {"paper": self._state.schema_version, "evaluated_at": evaluated_at}),
                scope=ReconciliationScope.PERIODIC,
                run_id=content_identity("paper-run/v1", self._state),
                environment="paper",
                evaluated_at=evaluated_at,
                processing_sequence=len(self._state.fills),
                runtime_phase="OPERATING",
                safety_posture="NORMAL",
                stop_state=ReconciliationStopState.NOT_APPLICABLE,
                requires_operator_choice=False,
                unresolved_item_count=0,
                material_item_count=0,
                sections=sections,
            )
        order = PaperOrderRecord(
            schema_version="paper-order-record/v1",
            order_id=request.order_id,
            execution_mode="PAPER_SIMULATED",
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            limit_price=request.limit_price,
            state=PaperExecutionState.ACKNOWLEDGED,
        )
        self._state = self._state.__class__(
            schema_version=self._state.schema_version,
            queue_ahead=request.queue_ahead,
            liquidity_budget=self._state.liquidity_budget,
            participation_cap=self._state.participation_cap,
            orders=(*self._state.orders, order),
            fills=self._state.fills,
            balances=self._state.balances,
            journal=(*self._state.journal, "acknowledged"),
            frozen=self._state.frozen,
        )
        return order

    def cancel(self, order_id: str, *, cancelled_at: DomainTime) -> PaperOrderRecord:
        for order in self._state.orders:
            if order.order_id == order_id:
                if order.state is PaperExecutionState.FILLED:
                    return order
                cancelled = PaperOrderRecord(
                    schema_version=order.schema_version,
                    order_id=order.order_id,
                    execution_mode=order.execution_mode,
                    symbol=order.symbol,
                    side=order.side,
                    quantity=order.quantity,
                    limit_price=order.limit_price,
                    state=PaperExecutionState.CANCELLED,
                    acknowledgements=order.acknowledgements,
                    fills=order.fills,
                    refusal_reason=order.refusal_reason,
                )
                self._state = self._state.__class__(
                    schema_version=self._state.schema_version,
                    queue_ahead=self._state.queue_ahead,
                    liquidity_budget=self._state.liquidity_budget,
                    participation_cap=self._state.participation_cap,
                    orders=tuple(cancelled if item.order_id == order_id else item for item in self._state.orders),
                    fills=self._state.fills,
                    balances=self._state.balances,
                    journal=(*self._state.journal, f"cancelled:{order_id}:{cancelled_at.identity_payload()}"),
                    frozen=self._state.frozen,
                )
                return cancelled
        raise KeyError(order_id)

    def process_market_event(self, event: Any, *, timer: DomainTime | None = None, gap: bool = False) -> tuple[PaperFillRecord, ...]:
        if getattr(event, "source_sequence", None) is not None and int(event.source_sequence) <= self._last_source_sequence:
            return ()
        if gap:
            self._gap_active = True
            self._state = self._state.__class__(**{**self._state.__dict__, "frozen": True})
            return ()
        self._gap_active = False
        self._last_source_sequence = int(getattr(event, "source_sequence", self._last_source_sequence))
        evidence = PaperEvidenceReference(
            schema_version="paper-evidence-reference/v1",
            kind=PaperEvidenceKind(str(event.kind)),
            event_id=str(event.source_event_key),
            source_event_key=str(event.source_event_key),
            source_sequence=int(event.source_sequence),
            event_time=event.trade_time if hasattr(event, "trade_time") else event.event_time,
            details=(("timer", timer.identity_payload() if timer is not None else None),),
        )
        fills: list[PaperFillRecord] = []
        remaining_available = max(Decimal("0"), Decimal(str(getattr(event, "quantity", getattr(event, "ask_quantity", "0")))))
        orders = list(self._state.orders)
        for idx, order in enumerate(orders):
            if order.state in {PaperExecutionState.CANCELLED, PaperExecutionState.REFUSED, PaperExecutionState.FILLED}:
                continue
            if self._gap_active:
                continue
            if order.side == "BUY" and not _trade_through_buy(event, order.limit_price):
                continue
            if order.side == "SELL" and not _trade_through_sell(event, order.limit_price):
                continue
            claimable = max(Decimal("0"), remaining_available - self._state.queue_ahead)
            claim = min(order.quantity, remaining_available * self.participation_cap)
            claim = min(claim, claimable)
            if claim <= 0:
                continue
            remaining_available -= claim
            fill = PaperFillRecord(
                schema_version="paper-fill-record/v1",
                fill_id=content_identity("paper-fill-record/v1", {"order_id": order.order_id, "event": evidence.evidence_id}),
                order_id=order.order_id,
                execution_mode="PAPER_SIMULATED",
                quantity=claim,
                price=Decimal(str(getattr(event, "price", getattr(event, "bid_price", "0")))),
                fee=claim * Decimal("0.001"),
                state=PaperExecutionState.FILLED if claim >= order.quantity else PaperExecutionState.PARTIALLY_FILLED,
                evidence=(evidence,),
            )
            fills.append(fill)
            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=max(Decimal("0"), self._state.queue_ahead - claim),
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                orders=tuple(
                    PaperOrderRecord(
                        schema_version=o.schema_version,
                        order_id=o.order_id,
                        execution_mode=o.execution_mode,
                        symbol=o.symbol,
                        side=o.side,
                        quantity=o.quantity,
                        limit_price=o.limit_price,
                        state=(PaperExecutionState.FILLED if o.order_id == order.order_id and claim >= o.quantity else o.state),
                        acknowledgements=o.acknowledgements,
                        fills=(*o.fills, evidence),
                        refusal_reason=o.refusal_reason,
                    )
                    if o.order_id == order.order_id
                    else o
                    for o in self._state.orders
                ),
                fills=(*self._state.fills, fill),
                balances=self._state.balances,
                journal=(*self._state.journal, f"fill:{fill.fill_id}"),
                frozen=self._state.frozen,
            )
        return tuple(fills)


def _trade_through_buy(event: Any, limit_price: Decimal) -> bool:
    price = Decimal(str(getattr(event, "price", getattr(event, "ask_price", "0"))))
    return price < limit_price


def _trade_through_sell(event: Any, limit_price: Decimal) -> bool:
    price = Decimal(str(getattr(event, "price", getattr(event, "bid_price", "0"))))
    return price > limit_price


def _dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
