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
    ORDER_ACCEPTANCE = "ORDER_ACCEPTANCE"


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
        if self.schema_version not in {
            "paper-evidence-reference/v1",
            "paper-evidence-reference/v2",
        }:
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
    accepted_order_id: str | None = None
    accepted_quantity: Decimal | None = None
    accepted_price: Decimal | None = None
    strategy_intent_id: str | None = None
    epoch_id: str | None = None
    rung_id: str | None = None
    paired_rung_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {"paper-order-record/v1", "paper-order-record/v2"}:
            raise ValueError("invalid paper order schema")
        if self.execution_mode != "PAPER_SIMULATED":
            raise ValueError("paper orders must be labelled as paper simulated")
        if not self.order_id or not self.symbol or self.side not in {"BUY", "SELL"}:
            raise ValueError("paper order requires identity and side")
        if self.schema_version == "paper-order-record/v2" and (
            self.accepted_order_id is None
            or self.accepted_quantity != self.quantity
            or self.accepted_price != self.limit_price
            or not self.strategy_intent_id
            or not self.strategy_intent_id.startswith("sha256:")
            or not self.epoch_id
            or not self.rung_id
            or not self.paired_rung_id
        ):
            raise ValueError(
                "accepted Paper orders require their exact accepted identity and terms"
            )
        if self.accepted_order_id is not None and not self.accepted_order_id.startswith("sha256:"):
            raise ValueError("accepted Paper order identity must be a content identity")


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
    strategy_intent_id: str | None = None
    epoch_id: str | None = None
    rung_id: str | None = None
    paired_rung_id: str | None = None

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
    execution_profile: str = "PAPER_SIMULATED"
    fee_rate: Decimal | None = None
    fee_asset: str | None = None
    base_asset: str | None = None
    quote_asset: str | None = None
    market_data_policy_identity: str | None = None
    engineering_sequences_by_generation: tuple[tuple[str, int], ...] = ()
    engineering_seen_aggregate_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version not in {
            "paper-simulation-snapshot/v1",
            "paper-simulation-snapshot/v2",
        }:
            raise ValueError("invalid paper simulation snapshot")
        if self.schema_version == "paper-simulation-snapshot/v2" and (
            self.execution_profile != "ENGINEERING_PAPER" or self.fee_rate is None
        ):
            raise ValueError("engineering Paper snapshots require their exact fee policy")


@dataclass(frozen=True, slots=True)
class PaperSimulationIntegrity:
    """Validated in-process state identity and summary for Engineering Paper."""

    schema_version: str
    snapshot_identity: str
    order_count: int
    open_order_count: int
    fill_count: int
    base_holdings: Decimal
    quote_holdings: Decimal
    frozen: bool


class PaperSimulationEngine:
    """In-memory Paper simulator; AllocationProjection remains economic authority."""

    def __init__(
        self,
        *,
        participation_cap: Decimal,
        initial_base: Decimal = Decimal("0"),
        initial_quote: Decimal = Decimal("0"),
        state: PaperSimulationState | None = None,
        max_open_orders: int = 100,
        execution_profile: str = "PAPER_SIMULATED",
        fee_rate: Decimal | None = None,
        fee_asset: str | None = None,
        base_asset: str | None = None,
        quote_asset: str | None = None,
        market_data_policy_identity: str | None = None,
    ) -> None:
        if participation_cap <= 0:
            raise ValueError("participation cap must be positive")
        if max_open_orders <= 0:
            raise ValueError("max open orders must be positive")
        if execution_profile not in {"PAPER_SIMULATED", "ENGINEERING_PAPER"}:
            raise ValueError("unsupported Paper execution profile")
        if execution_profile == "ENGINEERING_PAPER":
            if (
                fee_rate is None
                or fee_asset is None
                or not base_asset
                or not quote_asset
                or market_data_policy_identity is None
            ):
                raise ValueError(
                    "ENGINEERING_PAPER requires explicit fee, asset, and market-data policy"
                )
            if not isinstance(fee_rate, Decimal):
                raise ValueError("Paper fee rate must be an exact Decimal")
            if not fee_rate.is_finite() or fee_rate < 0:
                raise ValueError("Paper fee rate must be a finite non-negative decimal")
            if base_asset == quote_asset or fee_asset not in {base_asset, quote_asset}:
                raise ValueError("Paper fee asset must be the configured base or quote asset")
            if not market_data_policy_identity.startswith("sha256:"):
                raise ValueError("ENGINEERING_PAPER market-data policy must be a content identity")
        elif any(
            value is not None
            for value in (fee_rate, fee_asset, base_asset, quote_asset, market_data_policy_identity)
        ):
            if fee_rate is None or fee_asset is None or not base_asset or not quote_asset:
                raise ValueError("custom Paper fees require a complete fee and asset policy")
            if not isinstance(fee_rate, Decimal):
                raise ValueError("Paper fee rate must be an exact Decimal")
            if (
                not fee_rate.is_finite()
                or fee_rate < 0
                or base_asset == quote_asset
                or fee_asset not in {base_asset, quote_asset}
            ):
                raise ValueError("invalid custom Paper fee and asset policy")
        self.execution_profile = execution_profile
        self.fee_rate = fee_rate
        self.fee_asset = fee_asset
        self.base_asset = base_asset
        self.quote_asset = quote_asset
        self.market_data_policy_identity = market_data_policy_identity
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
        if execution_profile == "ENGINEERING_PAPER" and any(
            order.state is PaperExecutionState.PARTIALLY_FILLED
            or (
                order.state is PaperExecutionState.ACKNOWLEDGED
                and (
                    order.schema_version != "paper-order-record/v2"
                    or order.accepted_order_id is None
                )
            )
            for order in self._state.orders
        ):
            raise ValueError(
                "ENGINEERING_PAPER cannot restore partial or unprovenanced open orders"
            )
        self._last_source_sequence = 0
        self._gap_active = False
        self._seen_events: set[str] = set()
        self._engineering_sequences_by_generation: dict[str, int] = {}
        self._engineering_seen_aggregate_ids: set[str] = set()

    @property
    def state(self) -> PaperSimulationState:
        return self._state

    def snapshot(self) -> PaperSimulationSnapshot:
        return PaperSimulationSnapshot(
            schema_version=(
                "paper-simulation-snapshot/v2"
                if self.execution_profile == "ENGINEERING_PAPER"
                else "paper-simulation-snapshot/v1"
            ),
            state=self._state,
            last_source_sequence=self._last_source_sequence,
            execution_profile=self.execution_profile,
            fee_rate=self.fee_rate,
            fee_asset=self.fee_asset,
            base_asset=self.base_asset,
            quote_asset=self.quote_asset,
            market_data_policy_identity=self.market_data_policy_identity,
            engineering_sequences_by_generation=tuple(
                sorted(self._engineering_sequences_by_generation.items())
            ),
            engineering_seen_aggregate_ids=tuple(sorted(self._engineering_seen_aggregate_ids)),
        )

    def compact_run_bound_trade_history(self, *, generation: str, symbol: str) -> None:
        """Retain the monotonic cursor for an externally bound generation and symbol."""
        cursor = self._engineering_sequences_by_generation.get(generation)
        if (
            self.execution_profile != "ENGINEERING_PAPER"
            or cursor is None
            or set(self._engineering_sequences_by_generation) != {generation}
        ):
            raise ValueError("Paper trade history has no single bound generation cursor")
        for identity in self._engineering_seen_aggregate_ids:
            asset, separator, identifier = identity.rpartition(":")
            if asset != symbol or not separator or not identifier.isdecimal() or int(identifier) > cursor:
                raise ValueError("Paper trade history is outside the bound cursor")
        self._engineering_seen_aggregate_ids.clear()

    def check_integrity(self) -> PaperSimulationIntegrity:
        """Validate actual ENGINEERING_PAPER state and identify its durable snapshot.

        The snapshot identity uses the same canonical codec envelope as
        ``EngineeringPaperSnapshotStore``. This check is deliberately local to
        the simulator: it does not accept caller assertions about health.
        """
        snapshot, integrity, _payload = self._prepare_current_snapshot()
        PaperSimulationEngine.restore(snapshot)
        return integrity

    def _prepare_current_snapshot(
        self,
    ) -> tuple[PaperSimulationSnapshot, PaperSimulationIntegrity, str]:
        if self.execution_profile != "ENGINEERING_PAPER":
            raise ValueError("simulator integrity check requires ENGINEERING_PAPER")
        state = self._state
        snapshot = self.snapshot()
        if (
            state.schema_version != "paper-simulation-state/v1"
            or not isinstance(state.frozen, bool)
            or not _finite_nonnegative(state.queue_ahead)
            or not _finite_nonnegative(state.liquidity_budget)
            or not _finite_positive(state.participation_cap)
            or state.participation_cap != self.participation_cap
            or not _finite_nonnegative(state.base_holdings)
            or not _finite_nonnegative(state.quote_holdings)
        ):
            raise ValueError(
                "Engineering Paper simulator state violates its numeric or schema invariants"
            )
        if (
            self.fee_rate is None
            or not _finite_nonnegative(self.fee_rate)
            or self.fee_asset not in {self.base_asset, self.quote_asset}
            or not self.base_asset
            or not self.quote_asset
            or self.base_asset == self.quote_asset
            or self.market_data_policy_identity is None
            or not self.market_data_policy_identity.startswith("sha256:")
        ):
            raise ValueError("Engineering Paper simulator assumptions are incomplete")
        if self._last_source_sequence != 0:
            raise ValueError("Engineering Paper cannot use the legacy cross-stream source sequence")
        if any(
            not generation
            or not isinstance(sequence, int)
            or isinstance(sequence, bool)
            or sequence <= 0
            for generation, sequence in self._engineering_sequences_by_generation.items()
        ):
            raise ValueError("Engineering Paper source sequence state is malformed")
        if any(
            not isinstance(identity, str) or not identity
            for identity in self._engineering_seen_aggregate_ids
        ):
            raise ValueError("Engineering Paper aggregate replay state is malformed")

        orders_by_id: dict[str, PaperOrderRecord] = {}
        accepted_ids: set[str] = set()
        for order in state.orders:
            if order.order_id in orders_by_id:
                raise ValueError("Engineering Paper contains a replayed order identity")
            orders_by_id[order.order_id] = order
            if (
                order.execution_mode != "PAPER_SIMULATED"
                or not order.symbol
                or order.side not in {"BUY", "SELL"}
                or not _finite_positive(order.quantity)
                or order.limit_price is None
                or not _finite_positive(order.limit_price)
            ):
                raise ValueError("Engineering Paper order terms are malformed")
            if order.state is PaperExecutionState.PARTIALLY_FILLED:
                raise ValueError("partial_grid_fills_are_not_supported")
            if order.state is PaperExecutionState.REFUSED:
                if not order.refusal_reason:
                    raise ValueError("Engineering Paper refusal is missing its reason")
                continue
            if (
                order.schema_version != "paper-order-record/v2"
                or not order.accepted_order_id
                or not order.strategy_intent_id
                or not order.strategy_intent_id.startswith("sha256:")
                or not order.epoch_id
                or not order.rung_id
                or not order.paired_rung_id
                or order.accepted_quantity != order.quantity
                or order.accepted_price != order.limit_price
            ):
                raise ValueError("Engineering Paper order lacks exact accepted-order provenance")
            expected_accepted_id = content_identity(
                "engineering-paper-simulated-accepted-order/v1",
                {
                    "order_id": order.order_id,
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": order.quantity,
                    "price": order.limit_price,
                    "fee_rate": self.fee_rate,
                    "fee_asset": self.fee_asset,
                    "base_asset": self.base_asset,
                    "quote_asset": self.quote_asset,
                    "market_data_policy_identity": self.market_data_policy_identity,
                    "strategy_intent_id": order.strategy_intent_id,
                    "epoch_id": order.epoch_id,
                    "rung_id": order.rung_id,
                    "paired_rung_id": order.paired_rung_id,
                },
            )
            if (
                order.accepted_order_id != expected_accepted_id
                or order.accepted_order_id in accepted_ids
            ):
                raise ValueError("Engineering Paper accepted-order identity mismatch or replay")
            acceptance_evidence = tuple(
                reference
                for reference in order.acknowledgements
                if reference.kind is PaperEvidenceKind.ORDER_ACCEPTANCE
            )
            if (
                len(acceptance_evidence) != 1
                or acceptance_evidence[0].schema_version != "paper-evidence-reference/v2"
                or acceptance_evidence[0].event_id != order.accepted_order_id
                or acceptance_evidence[0].source_event_key != order.order_id
                or acceptance_evidence[0].source_sequence != 1
            ):
                raise ValueError("Engineering Paper order lacks durable acceptance-time evidence")
            accepted_ids.add(order.accepted_order_id)

        fills_by_id: set[str] = set()
        filled_orders: set[str] = set()
        for fill in state.fills:
            if fill.fill_id in fills_by_id:
                raise ValueError("Engineering Paper contains a replayed fill identity")
            fills_by_id.add(fill.fill_id)
            filled_order = orders_by_id.get(fill.order_id)
            if (
                filled_order is None
                or filled_order.state is not PaperExecutionState.FILLED
                or filled_order.limit_price is None
                or fill.order_id in filled_orders
                or fill.execution_mode != "PAPER_SIMULATED"
                or fill.state is not PaperExecutionState.FILLED
                or fill.quantity != filled_order.quantity
                or not _finite_positive(fill.quantity)
                or not _finite_positive(fill.price)
                or not _finite_nonnegative(fill.fee)
                or (filled_order.side == "BUY" and fill.price > filled_order.limit_price)
                or (filled_order.side == "SELL" and fill.price < filled_order.limit_price)
                or len(fill.evidence) != 1
                or fill.evidence[0].schema_version != "paper-evidence-reference/v2"
                or fill.evidence[0].kind is not PaperEvidenceKind.TRADE
            ):
                raise ValueError("Engineering Paper fill is malformed, unsupported, or unbound")
            expected_fill_id = content_identity(
                "paper-fill-record/v1",
                {"order_id": fill.order_id, "event": fill.evidence[0].evidence_id},
            )
            if fill.fill_id != expected_fill_id or filled_order.fills != fill.evidence:
                raise ValueError("Engineering Paper fill identity or order evidence does not match")
            filled_orders.add(fill.order_id)
        if {
            order.order_id for order in state.orders if order.state is PaperExecutionState.FILLED
        } != filled_orders:
            raise ValueError("Engineering Paper filled orders and fill ledger do not reconcile")

        if state.fills and not state.balances:
            raise ValueError("Engineering Paper fills are missing their balance projection")
        if state.balances:
            balances = {balance.asset: balance for balance in state.balances}
            if (
                len(state.balances) != 2
                or len(balances) != 2
                or set(balances) != {self.base_asset, self.quote_asset}
            ):
                raise ValueError("Engineering Paper balances do not cover the configured assets")
            if any(
                not _finite_nonnegative(balance.available)
                or not _finite_nonnegative(balance.locked)
                or balance.locked != 0
                or balance.execution_mode != "PAPER_SIMULATED"
                or balance.schema_version != "paper-balance-record/v1"
                for balance in balances.values()
            ):
                raise ValueError("Engineering Paper balance records are malformed")
            if (
                balances[self.base_asset].available != state.base_holdings
                or balances[self.quote_asset].available != state.quote_holdings
            ):
                raise ValueError("Engineering Paper balances differ from simulator holdings")

        # Use the same versioned identity contract as the SQLite snapshot codec.
        from gridlab.runtime.paper_snapshot_identity import _encode_snapshot_document

        payload, snapshot_identity = _encode_snapshot_document(snapshot)
        integrity = PaperSimulationIntegrity(
            schema_version="paper-simulation-integrity/v1",
            snapshot_identity=snapshot_identity,
            order_count=len(state.orders),
            open_order_count=sum(
                order.state is PaperExecutionState.ACKNOWLEDGED for order in state.orders
            ),
            fill_count=len(state.fills),
            base_holdings=state.base_holdings,
            quote_holdings=state.quote_holdings,
            frozen=state.frozen,
        )
        return snapshot, integrity, payload

    @classmethod
    def restore(
        cls, snapshot: PaperSimulationSnapshot, *, max_open_orders: int = 100
    ) -> "PaperSimulationEngine":
        engine = cls(
            participation_cap=snapshot.state.participation_cap,
            state=snapshot.state,
            max_open_orders=max_open_orders,
            execution_profile=snapshot.execution_profile,
            fee_rate=snapshot.fee_rate,
            fee_asset=snapshot.fee_asset,
            base_asset=snapshot.base_asset,
            quote_asset=snapshot.quote_asset,
            market_data_policy_identity=snapshot.market_data_policy_identity,
        )
        engine._last_source_sequence = snapshot.last_source_sequence
        engine._engineering_sequences_by_generation = dict(
            snapshot.engineering_sequences_by_generation
        )
        engine._engineering_seen_aggregate_ids = set(snapshot.engineering_seen_aggregate_ids)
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
        if self.execution_profile == "ENGINEERING_PAPER":
            if not isinstance(request.quantity, Decimal) or not isinstance(
                request.limit_price, Decimal
            ):
                raise ValueError("ENGINEERING_PAPER requires exact Decimal order terms")
            if not request.quantity.is_finite() or not request.limit_price.is_finite():
                raise ValueError("ENGINEERING_PAPER order terms must be finite")
            if (
                not request.strategy_intent_id
                or not request.strategy_intent_id.startswith("sha256:")
                or not request.epoch_id
                or not request.rung_id
                or not request.paired_rung_id
            ):
                raise ValueError(
                    "ENGINEERING_PAPER requires exact strategy, epoch, and rung provenance"
                )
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
        accepted_order_id = (
            content_identity(
                "engineering-paper-simulated-accepted-order/v1",
                _engineering_paper_accepted_order_payload(
                    order_id=request.order_id,
                    symbol=request.symbol,
                    side=request.side,
                    quantity=request.quantity,
                    price=request.limit_price,
                    fee_rate=self.fee_rate,
                    fee_asset=self.fee_asset,
                    base_asset=self.base_asset,
                    quote_asset=self.quote_asset,
                    market_data_policy_identity=self.market_data_policy_identity,
                    strategy_intent_id=request.strategy_intent_id,
                    epoch_id=request.epoch_id,
                    rung_id=request.rung_id,
                    paired_rung_id=request.paired_rung_id,
                ),
            )
            if self.execution_profile == "ENGINEERING_PAPER"
            else None
        )
        acknowledgements = (
            (
                PaperEvidenceReference(
                    schema_version="paper-evidence-reference/v2",
                    kind=PaperEvidenceKind.ORDER_ACCEPTANCE,
                    event_id=accepted_order_id,
                    source_event_key=request.order_id,
                    source_sequence=1,
                    event_time=request.submitted_at,
                ),
            )
            if accepted_order_id is not None
            else ()
        )
        order = PaperOrderRecord(
            schema_version=(
                "paper-order-record/v2"
                if self.execution_profile == "ENGINEERING_PAPER"
                else "paper-order-record/v1"
            ),
            order_id=request.order_id,
            execution_mode="PAPER_SIMULATED",
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            limit_price=request.limit_price,
            state=PaperExecutionState.ACKNOWLEDGED,
            accepted_order_id=accepted_order_id,
            accepted_quantity=request.quantity
            if self.execution_profile == "ENGINEERING_PAPER"
            else None,
            accepted_price=request.limit_price
            if self.execution_profile == "ENGINEERING_PAPER"
            else None,
            acknowledgements=acknowledgements,
            strategy_intent_id=request.strategy_intent_id,
            epoch_id=request.epoch_id,
            rung_id=request.rung_id,
            paired_rung_id=request.paired_rung_id,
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
                    accepted_order_id=order.accepted_order_id,
                    accepted_quantity=order.accepted_quantity,
                    accepted_price=order.accepted_price,
                    strategy_intent_id=order.strategy_intent_id,
                    epoch_id=order.epoch_id,
                    rung_id=order.rung_id,
                    paired_rung_id=order.paired_rung_id,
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
        paper_evidence_details: tuple[tuple[str, Any], ...] = ()
        generation_identity: str | None = None
        if self.execution_profile == "ENGINEERING_PAPER":
            from gridlab.runtime.binance_public import BinanceAggregateTradeObservationRecord

            if not isinstance(event, BinanceAggregateTradeObservationRecord):
                raise ValueError(
                    "ENGINEERING_PAPER fills require reconciled REST aggregate-trade evidence"
                )
            generation = event.generation
            observation = event.observation
            if (
                generation.source_name != "binance-public"
                or generation.continuity != "new"
                or generation.predecessor_identity is not None
                or generation.ended_at is not None
                or not event.policy_identity.startswith("sha256:")
                or event.policy_identity != self.market_data_policy_identity
                or observation.schema_version != "binance-aggregate-trade-rest-observation/v2"
            ):
                raise ValueError(
                    "aggregate-trade evidence is outside the configured Paper source policy"
                )
            source_policy_identity = event.policy_identity
            trade = observation.aggregate_trade
            event = trade
            generation_identity = generation.source_identity
            aggregate_identity = f"{trade.symbol}:{trade.aggregate_id}"
            if aggregate_identity in self._engineering_seen_aggregate_ids:
                return ()
            # Keep reconciliation provenance attached to every simulated fill.
            paper_evidence_details = (
                ("market_data_generation_identity", generation_identity),
                ("source_policy_identity", source_policy_identity),
                (
                    "reconciliation_identity",
                    content_identity(
                        "paper-aggregate-trade-reconciliation-evidence/v1",
                        {
                            "policy_identity": source_policy_identity,
                            "generation_identity": generation_identity,
                            "request_identity": observation.request_identity,
                            "page_identity": observation.page_identity,
                            "aggregate_trade_identity": trade.normalized_content_identity,
                        },
                    ),
                ),
            )
            last_sequence = self._engineering_sequences_by_generation.get(generation_identity, 0)
            if int(trade.source_sequence) <= last_sequence:
                return ()
        elif (
            getattr(event, "source_sequence", None) is not None
            and int(event.source_sequence) <= self._last_source_sequence
        ):
            return ()
        if gap:
            self._gap_active = True
            self._state = self._state.__class__(**{**self._state.__dict__, "frozen": True})
            return ()
        if generation_identity is None:
            self._last_source_sequence = int(
                getattr(event, "source_sequence", self._last_source_sequence)
            )
        evidence = PaperEvidenceReference(
            schema_version=(
                "paper-evidence-reference/v2"
                if generation_identity is not None
                else "paper-evidence-reference/v1"
            ),
            kind=(
                PaperEvidenceKind.TRADE
                if generation_identity is not None
                else PaperEvidenceKind(str(event.kind))
            ),
            event_id=str(event.source_event_key),
            source_event_key=str(event.source_event_key),
            source_sequence=int(event.source_sequence),
            event_time=event.trade_time if hasattr(event, "trade_time") else event.event_time,
            details=(
                ("timer", timer.identity_payload() if timer is not None else None),
                *paper_evidence_details,
            ),
        )
        fills: list[PaperFillRecord] = []
        remaining_available = max(
            Decimal("0"),
            Decimal(str(getattr(event, "quantity", getattr(event, "ask_quantity", "0")))),
        )
        orders = list(self._state.orders)
        if generation_identity is not None:
            # The canonical grid reducer does not admit partial grid fills. Check
            # every candidate before changing any in-memory simulator state.
            available = remaining_available
            queue_ahead = self._state.queue_ahead
            for candidate in orders:
                if candidate.state not in {
                    PaperExecutionState.ACKNOWLEDGED,
                    PaperExecutionState.PARTIALLY_FILLED,
                }:
                    continue
                if not _paper_order_acceptance_precedes_trade(candidate, event):
                    continue
                assert candidate.limit_price is not None
                if candidate.side == "BUY" and not _trade_through_buy(event, candidate.limit_price):
                    continue
                if candidate.side == "SELL" and not _trade_through_sell(
                    event, candidate.limit_price
                ):
                    continue
                claimable = max(Decimal("0"), available - queue_ahead)
                claim = min(candidate.quantity, available * self.participation_cap, claimable)
                if claim > 0 and claim < candidate.quantity:
                    raise ValueError("partial_grid_fills_are_not_supported")
                available -= claim
                queue_ahead = max(Decimal("0"), queue_ahead - claim)
            self._engineering_sequences_by_generation[generation_identity] = int(
                event.source_sequence
            )
            self._engineering_seen_aggregate_ids.add(aggregate_identity)
        self._gap_active = False
        for idx, order in enumerate(orders):
            if order.state in {
                PaperExecutionState.CANCELLED,
                PaperExecutionState.REFUSED,
                PaperExecutionState.FILLED,
            }:
                continue
            if generation_identity is not None and not _paper_order_acceptance_precedes_trade(
                order, event
            ):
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
                notional = claim * fill_price
                if self.fee_rate is None:
                    fee_amount = claim * Decimal("0.001")
                    quote_debit = notional
                    base_credit = claim - fee_amount
                else:
                    fee_amount = (
                        claim if self.fee_asset == self.base_asset else notional
                    ) * self.fee_rate
                    quote_debit = notional + (
                        fee_amount if self.fee_asset == self.quote_asset else Decimal("0")
                    )
                    base_credit = claim - (
                        fee_amount if self.fee_asset == self.base_asset else Decimal("0")
                    )
                new_base = self._state.base_holdings + base_credit
                new_quote = self._state.quote_holdings - quote_debit
            else:  # SELL
                notional = claim * fill_price
                if self.fee_rate is None:
                    fee_amount = notional * Decimal("0.001")
                    base_debit = claim
                    quote_credit = notional - fee_amount
                else:
                    fee_amount = (
                        claim if self.fee_asset == self.base_asset else notional
                    ) * self.fee_rate
                    base_debit = claim + (
                        fee_amount if self.fee_asset == self.base_asset else Decimal("0")
                    )
                    quote_credit = notional - (
                        fee_amount if self.fee_asset == self.quote_asset else Decimal("0")
                    )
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
                    asset=self.base_asset or "BASE",
                    execution_mode="PAPER_SIMULATED",
                    available=new_base,
                    locked=Decimal("0"),
                    event_time=balance_time,
                ),
                PaperBalanceRecord(
                    schema_version="paper-balance-record/v1",
                    asset=self.quote_asset or "QUOTE",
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
                        accepted_order_id=o.accepted_order_id,
                        accepted_quantity=o.accepted_quantity,
                        accepted_price=o.accepted_price,
                        strategy_intent_id=o.strategy_intent_id,
                        epoch_id=o.epoch_id,
                        rung_id=o.rung_id,
                        paired_rung_id=o.paired_rung_id,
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


def _finite_nonnegative(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value >= 0


def _engineering_paper_accepted_order_payload(
    *,
    order_id: str,
    symbol: str,
    side: str,
    quantity: Decimal,
    price: Decimal,
    fee_rate: Decimal | None,
    fee_asset: str | None,
    base_asset: str | None,
    quote_asset: str | None,
    market_data_policy_identity: str | None,
    strategy_intent_id: str | None,
    epoch_id: str | None,
    rung_id: str | None,
    paired_rung_id: str | None,
) -> dict[str, object]:
    """Share the accepted-order identity contract with the local Paper adapter."""
    return {
        "order_id": order_id,
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "price": price,
        "fee_rate": fee_rate,
        "fee_asset": fee_asset,
        "base_asset": base_asset,
        "quote_asset": quote_asset,
        "market_data_policy_identity": market_data_policy_identity,
        "strategy_intent_id": strategy_intent_id,
        "epoch_id": epoch_id,
        "rung_id": rung_id,
        "paired_rung_id": paired_rung_id,
    }


def _finite_positive(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def _trade_through_buy(event: Any, limit_price: Decimal) -> bool:
    price = Decimal(str(getattr(event, "price", getattr(event, "ask_price", "0"))))
    return price < limit_price


def _trade_through_sell(event: Any, limit_price: Decimal) -> bool:
    price = Decimal(str(getattr(event, "price", getattr(event, "bid_price", "0"))))
    return price > limit_price


def _paper_order_acceptance_precedes_trade(order: PaperOrderRecord, event: Any) -> bool:
    """Require strict source-time causality for each accepted Paper order."""
    acceptances = tuple(
        reference
        for reference in order.acknowledgements
        if reference.kind is PaperEvidenceKind.ORDER_ACCEPTANCE
    )
    if len(acceptances) != 1:
        raise ValueError("Engineering Paper order lacks one durable acceptance-time identity")
    trade_time = getattr(event, "trade_time", None)
    if not isinstance(trade_time, DomainTime):
        raise ValueError("reconciled Paper trade requires its exact source trade time")
    return trade_time.value > acceptances[0].event_time.value


def _dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass(frozen=True, init=False)
class PaperModeAdapter:
    """ModeAdapter for deterministic local Paper acknowledgements."""

    _execution_policy: Any | None
    _profile: Any | None
    engine: PaperSimulationEngine | None
    _dispatch_count: int
    environment: str = "PAPER_SIMULATED"

    def __init__(
        self,
        engine: PaperSimulationEngine | None = None,
        *,
        execution_policy: Any | None = None,
        profile: Any | None = None,
    ) -> None:
        """Bind exact-mode use to the immutable Engineering Paper assumptions.

        The v1 adapter remains usable without policy configuration. A v2
        adapter requires both values and the profile's simulator identity must
        name that exact policy.
        """
        from gridlab.runtime.engineering_profile import EngineeringPaperProfile
        from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy

        if (execution_policy is None) != (profile is None):
            raise ValueError("Paper v2 adapter requires both execution policy and profile")
        if execution_policy is not None and not isinstance(
            execution_policy, EngineeringPaperExecutionPolicy
        ):
            raise TypeError("Paper execution policy must be an EngineeringPaperExecutionPolicy")
        if profile is not None and not isinstance(profile, EngineeringPaperProfile):
            raise TypeError("Paper profile must be an EngineeringPaperProfile")
        if (
            execution_policy is not None
            and profile is not None
            and profile.simulator_identity != execution_policy.identity
        ):
            raise ValueError("Paper profile simulator identity differs from execution policy")
        object.__setattr__(self, "_execution_policy", execution_policy)
        object.__setattr__(self, "_profile", profile)
        object.__setattr__(self, "engine", engine)
        object.__setattr__(self, "environment", "PAPER_SIMULATED")
        object.__setattr__(self, "_dispatch_count", 0)

    @property
    def dispatch_count(self) -> int:
        """Number of local acknowledgements produced by this adapter."""
        return self._dispatch_count

    @property
    def execution_policy_identity(self) -> str | None:
        """Exact simulator policy identity available for runtime interlocks."""
        if self._execution_policy is None:
            return None
        return self._execution_policy.identity

    def dispatch(self, command: Any, *, attempt_number: int, dispatched_at: DomainTime) -> Any:
        """Return a local acknowledgement; runtime processing owns durable effects."""
        from gridlab.runtime.contracts import (
            AdapterDispatchResult,
            CommandAcknowledgement,
            CommandDispatchObservation,
            RuntimeIngressItem,
            IngressItemKind,
            VenueOrderState,
        )

        object.__setattr__(self, "_dispatch_count", self._dispatch_count + 1)
        if command.schema_version == "runtime-command-intent/v2":
            if self._execution_policy is None or self._profile is None:
                raise ValueError(
                    "Engineering Paper v2 dispatch requires an explicit matching execution policy"
                )
            if (
                command.environment != "ENGINEERING_PAPER"
                or command.exact_order_intent is None
                or command.online_order_intent is None
                or command.strategy_intent_id is None
            ):
                raise ValueError(
                    "Engineering Paper v2 dispatch requires exact canonical order provenance"
                )
            if (
                command.online_order_intent.run_context.profile_identity
                != self._profile.profile_identity
            ):
                raise ValueError(
                    "Paper v2 command profile identity differs from the configured profile"
                )
            # Derive the simulator's deterministic accepted identity without
            # mutating simulator state. The runtime submits the exact request
            # and persists its snapshot and allocation effects atomically when
            # this acknowledgement is processed.
            venue_order_id = content_identity(
                "engineering-paper-simulated-accepted-order/v1",
                _engineering_paper_accepted_order_payload(
                    order_id=command.managed_order_id,
                    symbol=command.online_order_intent.symbol,
                    side=command.side,
                    quantity=command.quantity.decimal,
                    price=command.price.decimal,
                    fee_rate=self._execution_policy.fee_rate,
                    fee_asset=self._execution_policy.fee_asset,
                    base_asset=self._execution_policy.base_asset,
                    quote_asset=self._execution_policy.quote_asset,
                    market_data_policy_identity=self._profile.market_data_policy_identity,
                    strategy_intent_id=command.strategy_intent_id,
                    epoch_id=command.online_order_intent.grid_plan_epoch_id,
                    rung_id=command.online_order_intent.rung_id,
                    paired_rung_id=command.online_order_intent.paired_rung_id,
                ),
            )
        else:
            if command.schema_version != "runtime-command-intent/v1":
                raise ValueError("unsupported Paper command intent schema")
            command_id = command.command_id
            managed_order_id = command.managed_order_id
            venue_order_id = content_identity(
                "paper-venue-order/v1",
                {
                    "command_id": command_id,
                    "execution_mode": "PAPER_SIMULATED",
                },
            )
        command_id = command.command_id
        managed_order_id = command.managed_order_id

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
            source_event_key=f"{command_id}:{attempt_number}",
            source_sequence=attempt_number,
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
