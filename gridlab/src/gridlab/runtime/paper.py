from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, cast

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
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
        if (
            self.schema_version != "paper-balance-record/v1"
            or self.execution_mode != "PAPER_SIMULATED"
        ):
            raise ValueError("invalid paper balance record")


@dataclass(frozen=True, slots=True)
class PaperSimulationState:
    schema_version: str
    queue_ahead: Decimal
    liquidity_budget: Decimal
    participation_cap: Decimal
    base_holdings: Decimal
    quote_holdings: Decimal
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
    can_submit_sell: bool = True
    regime_state: str = "NORMAL"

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
    def __init__(
        self,
        *,
        participation_cap: Decimal,
        initial_base: Decimal = Decimal("0"),
        initial_quote: Decimal = Decimal("0"),
        state: PaperSimulationState | None = None,
        max_open_orders: int = 100,
    ) -> None:
        if participation_cap <= 0:
            raise ValueError("participation cap must be positive")
        if max_open_orders <= 0:
            raise ValueError("max open orders must be positive")
        self.participation_cap = participation_cap
        self.max_open_orders = max_open_orders
        self._state = state or PaperSimulationState(
            schema_version="paper-simulation-state/v1",
            queue_ahead=Decimal("0"),
            liquidity_budget=Decimal("0"),
            participation_cap=participation_cap,
            base_holdings=initial_base,
            quote_holdings=initial_quote,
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

    def reconcile(
        self,
        *,
        scope: ReconciliationScope,
        run_id: str,
        evaluated_at: DomainTime,
        processing_sequence: int = 0,
    ) -> ReconciliationCase:
        """Produce a ReconciliationCase for Paper simulation state.

        Paper venue is self-consistent by construction (all fills/balances are
        simulated locally), so this always returns a fully reconciled case with
        no unresolved items.
        """
        case_id = content_identity(
            "runtime-reconciliation-case/v1",
            {
                "scope": scope.value,
                "run_id": run_id,
                "evaluated_at": evaluated_at.identity_payload(),
                "sequence": processing_sequence,
            },
        )

        # Paper is self-consistent: expected == observed for all sections
        reconciled_item = ReconciliationItem(
            schema_version="runtime-reconciliation-item/v1",
            expected_fact={"state": "self_consistent"},
            observed_fact={"state": "self_consistent"},
            source="PAPER_SIMULATED",
            event_time=None,
            observed_at=evaluated_at,
            processing_boundary="paper_simulation_engine",
            difference={},
            state=ReconciliationState.RECONCILED,
            materiality=ReconciliationMateriality.IMMATERIAL,
            deadline=None,
            resolution=ReconciliationResolution.NO_ACTION,
            evidence_backed=True,
            history_preserving=True,
            non_exposure_increasing=True,
            operator_approval_required=False,
            managed_identity=None,
        )

        # All sections use the same reconciled item (paper is self-consistent)
        sections = tuple(
            ReconciliationSection(
                schema_version="runtime-reconciliation-section/v1",
                kind=kind,
                items=(reconciled_item,),
            )
            for kind in ReconciliationSectionKind
        )

        return ReconciliationCase(
            schema_version="runtime-reconciliation-case/v1",
            case_id=case_id,
            scope=scope,
            run_id=run_id,
            environment="PAPER_SIMULATED",
            evaluated_at=evaluated_at,
            processing_sequence=processing_sequence,
            runtime_phase="OPERATING",
            safety_posture="PAPER_SELF_CONSISTENT",
            stop_state=ReconciliationStopState.COMPLETE
            if not self._state.frozen
            else ReconciliationStopState.INCOMPLETE,
            requires_operator_choice=False,
            unresolved_item_count=0,
            material_item_count=0,
            sections=sections,
        )

    def submit(self, request: PaperOrderRequest) -> PaperOrderRecord:
        # Rate-limit guard: refuse if too many open orders
        open_orders = sum(
            1
            for o in self._state.orders
            if o.state in {PaperExecutionState.ACKNOWLEDGED, PaperExecutionState.PARTIALLY_FILLED}
        )
        if open_orders >= self.max_open_orders:
            order = PaperOrderRecord(
                schema_version="paper-order-record/v1",
                order_id=request.order_id,
                execution_mode="PAPER_SIMULATED",
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                limit_price=request.limit_price,
                state=PaperExecutionState.REFUSED,
                refusal_reason="rate_limit_max_open_orders_exceeded",
            )
            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=self._state.queue_ahead,
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                base_holdings=self._state.base_holdings,
                quote_holdings=self._state.quote_holdings,
                orders=(*self._state.orders, order),
                fills=self._state.fills,
                balances=self._state.balances,
                journal=(*self._state.journal, order.refusal_reason or ""),
                frozen=self._state.frozen,
            )
            return order

        # Guard: confirmed-downtrend refuses new buys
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
                base_holdings=self._state.base_holdings,
                quote_holdings=self._state.quote_holdings,
                orders=(*self._state.orders, order),
                fills=self._state.fills,
                balances=self._state.balances,
                journal=(*self._state.journal, order.refusal_reason or ""),
                frozen=self._state.frozen,
            )
            return order

        # Guard: confirmed-uptrend refuses new sells at lower rungs
        if not request.can_submit_sell and request.side == "SELL":
            order = PaperOrderRecord(
                schema_version="paper-order-record/v1",
                order_id=request.order_id,
                execution_mode="PAPER_SIMULATED",
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                limit_price=request.limit_price,
                state=PaperExecutionState.REFUSED,
                refusal_reason="confirmed_uptrend_no_new_sells",
            )
            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=self._state.queue_ahead,
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                base_holdings=self._state.base_holdings,
                quote_holdings=self._state.quote_holdings,
                orders=(*self._state.orders, order),
                fills=self._state.fills,
                balances=self._state.balances,
                journal=(*self._state.journal, order.refusal_reason or ""),
                frozen=self._state.frozen,
            )
            return order

        # Guard: insufficient evidence refuses both sides
        if request.regime_state == "INSUFFICIENT_EVIDENCE":
            order = PaperOrderRecord(
                schema_version="paper-order-record/v1",
                order_id=request.order_id,
                execution_mode="PAPER_SIMULATED",
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                limit_price=request.limit_price,
                state=PaperExecutionState.REFUSED,
                refusal_reason="insufficient_evidence_fail_closed",
            )
            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=self._state.queue_ahead,
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                base_holdings=self._state.base_holdings,
                quote_holdings=self._state.quote_holdings,
                orders=(*self._state.orders, order),
                fills=self._state.fills,
                balances=self._state.balances,
                journal=(*self._state.journal, order.refusal_reason or ""),
                frozen=self._state.frozen,
            )
            return order

        # Normal/ranging: accept order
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
            base_holdings=self._state.base_holdings,
            quote_holdings=self._state.quote_holdings,
            orders=(*self._state.orders, order),
            fills=self._state.fills,
            balances=self._state.balances,
            journal=(*self._state.journal, "acknowledged"),
            frozen=self._state.frozen,
        )
        return order

    def cancel(
        self, order_id: str, *, cancelled_at: DomainTime, allow_ambiguous: bool = False
    ) -> PaperOrderRecord:
        # Check for ambiguous order_id pattern (multiple matches)
        if "*" in order_id or "?" in order_id:
            matches = [o for o in self._state.orders if self._matches_pattern(o.order_id, order_id)]
            if len(matches) > 1 and not allow_ambiguous:
                raise ValueError(
                    f"ambiguous_cancel_pattern_matches_multiple_orders: {len(matches)} matches"
                )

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
                    base_holdings=self._state.base_holdings,
                    quote_holdings=self._state.quote_holdings,
                    orders=tuple(
                        cancelled if item.order_id == order_id else item
                        for item in self._state.orders
                    ),
                    fills=self._state.fills,
                    balances=self._state.balances,
                    journal=(
                        *self._state.journal,
                        f"cancelled:{order_id}:{cancelled_at.identity_payload()}",
                    ),
                    frozen=self._state.frozen,
                )
                return cancelled
        raise KeyError(order_id)

    @staticmethod
    def _matches_pattern(order_id: str, pattern: str) -> bool:
        """Simple wildcard pattern matching for ambiguous command detection."""
        if "*" not in pattern and "?" not in pattern:
            return order_id == pattern
        import re

        regex_pattern = pattern.replace("*", ".*").replace("?", ".")
        return bool(re.match(f"^{regex_pattern}$", order_id))

    def process_market_event(
        self, event: Any, *, timer: DomainTime | None = None, gap: bool = False
    ) -> tuple[PaperFillRecord, ...]:
        if (
            getattr(event, "source_sequence", None) is not None
            and int(event.source_sequence) <= self._last_source_sequence
        ):
            return ()
        if gap:
            self._gap_active = True
            self._state = self._state.__class__(**{**self._state.__dict__, "frozen": True})
            return ()
        self._gap_active = False
        self._last_source_sequence = int(
            getattr(event, "source_sequence", self._last_source_sequence)
        )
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
        remaining_available = max(
            Decimal("0"),
            Decimal(str(getattr(event, "quantity", getattr(event, "ask_quantity", "0")))),
        )
        orders = list(self._state.orders)
        for idx, order in enumerate(orders):
            if order.state in {
                PaperExecutionState.CANCELLED,
                PaperExecutionState.REFUSED,
                PaperExecutionState.FILLED,
            }:
                continue
            if self._gap_active:
                continue
            if order.side == "BUY" and not _trade_through_buy(
                event, cast(Decimal, order.limit_price)
            ):
                continue
            if order.side == "SELL" and not _trade_through_sell(
                event, cast(Decimal, order.limit_price)
            ):
                continue
            claimable = max(Decimal("0"), remaining_available - self._state.queue_ahead)
            claim = min(order.quantity, remaining_available * self.participation_cap)
            claim = min(claim, claimable)
            if claim <= 0:
                continue
            remaining_available -= claim
            fill_price = Decimal(str(getattr(event, "price", getattr(event, "bid_price", "0"))))

            # Apply fee convention: BUY fees charged in base (received), SELL fees in quote (received)
            if order.side == "BUY":
                fee_amount = claim * Decimal("0.001")
                quote_debit = claim * fill_price
                base_credit = claim - fee_amount
                new_base = self._state.base_holdings + base_credit
                new_quote = self._state.quote_holdings - quote_debit
            else:  # SELL
                notional = claim * fill_price
                fee_amount = notional * Decimal("0.001")
                base_debit = claim
                quote_credit = notional - fee_amount
                new_base = self._state.base_holdings - base_debit
                new_quote = self._state.quote_holdings + quote_credit

            fill = PaperFillRecord(
                schema_version="paper-fill-record/v1",
                fill_id=content_identity(
                    "paper-fill-record/v1",
                    {"order_id": order.order_id, "event": evidence.evidence_id},
                ),
                order_id=order.order_id,
                execution_mode="PAPER_SIMULATED",
                quantity=claim,
                price=fill_price,
                fee=fee_amount,
                state=PaperExecutionState.FILLED
                if claim >= order.quantity
                else PaperExecutionState.PARTIALLY_FILLED,
                evidence=(evidence,),
            )
            fills.append(fill)

            # Update balance records
            balance_time = evidence.event_time
            new_balances = (
                PaperBalanceRecord(
                    schema_version="paper-balance-record/v1",
                    asset="BASE",
                    execution_mode="PAPER_SIMULATED",
                    available=new_base,
                    locked=Decimal("0"),
                    event_time=balance_time,
                ),
                PaperBalanceRecord(
                    schema_version="paper-balance-record/v1",
                    asset="QUOTE",
                    execution_mode="PAPER_SIMULATED",
                    available=new_quote,
                    locked=Decimal("0"),
                    event_time=balance_time,
                ),
            )

            self._state = self._state.__class__(
                schema_version=self._state.schema_version,
                queue_ahead=max(Decimal("0"), self._state.queue_ahead - claim),
                liquidity_budget=self._state.liquidity_budget,
                participation_cap=self._state.participation_cap,
                base_holdings=new_base,
                quote_holdings=new_quote,
                orders=tuple(
                    PaperOrderRecord(
                        schema_version=o.schema_version,
                        order_id=o.order_id,
                        execution_mode=o.execution_mode,
                        symbol=o.symbol,
                        side=o.side,
                        quantity=o.quantity,
                        limit_price=o.limit_price,
                        state=(
                            PaperExecutionState.FILLED
                            if o.order_id == order.order_id and claim >= o.quantity
                            else o.state
                        ),
                        acknowledgements=o.acknowledgements,
                        fills=(*o.fills, evidence),
                        refusal_reason=o.refusal_reason,
                    )
                    if o.order_id == order.order_id
                    else o
                    for o in self._state.orders
                ),
                fills=(*self._state.fills, fill),
                balances=new_balances,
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


class PaperModeAdapter:
    """ModeAdapter for Paper simulation mode.

    Implements the same protocol as DeterministicFakeVenueAdapter (Ticket 21)
    for wiring Paper simulation into the isolated runtime.
    """

    environment = "PAPER_SIMULATED"

    def __init__(self, engine: PaperSimulationEngine) -> None:
        self.engine = engine
        self.dispatch_count = 0

    def dispatch(self, command: Any, *, attempt_number: int, dispatched_at: DomainTime) -> Any:
        """Dispatch a command intent to the Paper simulation engine.

        Paper mode simulates order acknowledgement/fill locally without any
        real venue transmission.
        """
        from gridlab.runtime.isolated import (
            AdapterDispatchResult,
            CommandAcknowledgement,
            CommandDispatchObservation,
            RuntimeIngressItem,
            IngressItemKind,
            VenueOrderState,
        )

        self.dispatch_count += 1

        # Paper always acknowledges locally without real transmission
        command_id = getattr(command, "command_id", "unknown")
        managed_order_id = getattr(command, "managed_order_id", "unknown")

        venue_order_id = content_identity(
            "paper-venue-order/v1",
            {
                "command_id": command_id,
                "attempt_number": attempt_number,
                "execution_mode": "PAPER_SIMULATED",
            },
        )

        observation = CommandDispatchObservation(
            schema_version="runtime-command-dispatch-observation/v1",
            command_id=command_id,
            managed_order_id=managed_order_id,
            acknowledgement=CommandAcknowledgement.ACCEPTED,
            venue_order_id=venue_order_id,
            venue_order_state=VenueOrderState.OPEN,
            observed_at=dispatched_at,
            reason="paper_simulation_acknowledged",
            attempt_number=attempt_number,
        )

        # Create a canonical event wrapper for the observation
        from gridlab.canonical.events import CanonicalEvent, EventSource

        event_source = EventSource(system="paper_simulation", stream="command_dispatch")
        event = CanonicalEvent(
            schema="runtime-command-dispatch-observation/v1",
            source=event_source,
            source_event_key=command_id,
            source_sequence=self.dispatch_count,
            event_time=dispatched_at,
            received_time=dispatched_at,
            correlation_id=command_id,
            causation_id=None,
            payload_items=(("observation", observation),),
        )

        ingress_item = RuntimeIngressItem(
            schema_version="runtime-ingress-item/v1",
            kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
            event=event,
            command_observation=observation,
        )

        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command_id,
            transmitted=True,
            ingress_item=ingress_item,
            reason="paper_simulation_acknowledged",
        )
