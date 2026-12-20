"""The backtest engine: one correct event loop, one order book, one ledger.

Design goals (fixing the old engine):

* **One engine** — no fast/slow divergence. An optional Numba kernel can
  accelerate resting-order resolution behind this same interface and is
  parity-tested against this Python reference loop.
* **Pluggable fill model** — OPTIMISTIC (same-bar) vs CONSERVATIVE (next-bar
  eligibility + adverse intrabar path) selected by config, so lookahead bias is
  a deliberate choice, not an accident.
* **Single ledger** — equity curve and trade list derive from the same fills,
  including bootstrap inventory and forced liquidations.
* **Correct stops** — stop orders fill at the trigger price (+slippage), and
  liquidation is checked against intrabar extremes.

The engine is I/O-free: it consumes candles and a strategy and returns an
`EngineResult` of plain arrays + records, ready for the metrics/report layer or
JSON serialization.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from datetime import datetime
from math import ulp
from numbers import Real
from time import monotonic, perf_counter
from typing import Callable, Optional, Sequence

from gridlab.config.config import BacktestConfig
from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.accounting.allocation import AllocationProjection
from gridlab.canonical.order_decisions import OrderDecisionInput
from gridlab.canonical.events import DomainTime
from gridlab.core.actions import ActionType, EngineAction
from gridlab.core.enums import (
    FillMode,
    Liquidity,
    MarketType,
    OrderStatus,
    OrderType,
    Side,
)
from gridlab.core.events import (
    LiquidationEvent,
    OrderCancelledEvent,
    OrderFilledEvent,
    OrderPlacedEvent,
)
from gridlab.core.models import AccountState, Candle, Fill, Order
from gridlab.accounting.ledger import ClosedTrade, Ledger
from gridlab.data.source import DataSource
from gridlab.execution.constraints import ConstraintChecker, RejectReason
from gridlab.execution.fees import FeeModel
from gridlab.execution.fills import resolve_fill
from gridlab.execution.exchange_rules import ExchangeQuantizer
from gridlab.execution.margin import MarginModel
from gridlab.execution.slippage import SlippageModel
from gridlab.engine.projection_accounting import GridProjectionAccounting
from gridlab.engine.compiled import ExecutionProvenance, select_execution
from gridlab.strategy.base import Strategy, StrategyContext


@dataclass(slots=True)
class EngineTiming:
    """Diagnostic timings for engine-owned stages of one replay.

    Evidence construction, serialization, and persistence happen outside the
    canonical engine and are intentionally not folded into these timings.
    These values live only on the raw engine result; identity-bearing API and
    persisted evidence payloads must remain deterministic.
    """

    input_materialization_seconds: float = 0.0
    strategy_preparation_seconds: float = 0.0
    replay_seconds: float = 0.0
    result_finalization_seconds: float = 0.0
    compiled_cold_startup_seconds: float = 0.0
    compiled_warm_replay_seconds: float = 0.0
    compiled_order_conversion_seconds: float = 0.0
    compiled_buffer_allocation_seconds: float = 0.0
    compiled_matcher_execution_seconds: float = 0.0
    compiled_match_result_projection_seconds: float = 0.0
    compiled_match_calls: int = 0
    compiled_small_order_reference_seconds: float = 0.0
    compiled_small_order_reference_calls: int = 0
    compiled_kernel_calls: int = 0


@dataclass(frozen=True, slots=True)
class HistoricalCandleFacts:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    index: int


@dataclass(frozen=True, slots=True)
class HistoricalDecisionBoundary:
    """Immutable engine facts supplied to an exact-decision input provider.

    The provider must attach real canonical epoch and cause identities. This
    boundary deliberately contains no synthesized event or epoch identity.
    """

    phase: str
    bar_index: int
    candle: HistoricalCandleFacts
    fills_this_bar: tuple[Fill, ...]
    run_id: str
    allocation_id: str
    fee_policy_id: str
    allocation: AllocationProjection

    def __post_init__(self) -> None:
        if self.phase not in {"initial", "bar", "finish"}:
            raise ValueError("unsupported historical decision boundary phase")
        object.__setattr__(self, "fills_this_bar", tuple(self.fills_this_bar))


@dataclass(slots=True)
class EngineResult:
    """Raw output of a run. The results layer turns this into metrics/report."""

    config: BacktestConfig
    symbol: str
    timestamps: list[datetime]
    equity: list[float]
    equity_high: list[float]
    equity_low: list[float]
    close: list[float]
    invested_frac: list[float]
    closed_trades: list[ClosedTrade]
    fills: list[Fill]
    events: list[object]
    rejections: dict[str, int]
    initial_cash: float
    final_equity: float
    fees_paid: float
    realized_pnl: float
    periods_per_year: float
    bars: int
    # Ordered allocation-equity marks used for versioned historical risk.
    risk_equity: list[float] = field(default_factory=list)
    drawdown_policy_identity: str | None = None
    intrabar_order_ambiguous: bool = False
    timing: EngineTiming = field(default_factory=EngineTiming)
    liquidated: bool = False
    executed_quote_notional: float = 0.0
    bootstrap_executed_quote_notional: float = 0.0
    strategy_or_other_executed_quote_notional: float = 0.0
    # Generic engine flatten and futures margin liquidation are deliberately
    # distinct from the canonical operator-run terminal-disposal evidence.
    flatten_or_margin_liquidation_executed_quote_notional: float = 0.0
    turnover_ratio: float | None = None
    max_concurrent_effective_orders: int = 0
    final_base_holdings: Decimal = Decimal("0")
    # This is an observation of ledger state, not a claim that terminal
    # disposal was requested, authorized, or reconciled.
    end_of_run_base_holdings_status: str = "no_remaining_base_holdings"
    allocation_projection: AllocationProjection | None = None
    paired_cycle_evidence_available: bool = False
    paired_cycle_evidence_unavailable_reason: str | None = "not_requested"
    execution_provenance: ExecutionProvenance = field(default_factory=ExecutionProvenance.reference)

    @property
    def economic_fingerprint(self) -> str:
        """Fingerprint canonical economic outputs, independent of backend."""
        return content_identity(
            "gridlab-economic-fingerprint/v1",
            _economic_identity_payload(
                {
                    "symbol": self.symbol,
                    "bars": self.bars,
                    "timestamps": self.timestamps,
                    "close": self.close,
                    "equity": self.equity,
                    "equity_high": self.equity_high,
                    "equity_low": self.equity_low,
                    "invested_frac": self.invested_frac,
                    "fills": self.fills,
                    "closed_trades": self.closed_trades,
                    "rejections": self.rejections,
                    "initial_cash": self.initial_cash,
                    "final_equity": self.final_equity,
                    "fees_paid": self.fees_paid,
                    "realized_pnl": self.realized_pnl,
                    "liquidated": self.liquidated,
                    "final_base_holdings": self.final_base_holdings,
                    "end_of_run_base_holdings_status": self.end_of_run_base_holdings_status,
                }
            ),
        )


def _economic_identity_payload(value: object) -> object:
    """Normalize float representation noise without hiding economic changes.

    The reference ledger can retain NumPy scalar intermediates while the
    compiled adapter returns Python floats. Fifteen significant digits retain
    materially distinct engine outputs while making the backend-independent
    fingerprint insensitive to that implementation detail.
    """

    def normalize(item: object) -> object:
        if isinstance(item, Real) and not isinstance(item, (bool, int)):
            return {"float": format(float(item), ".15g")}
        if isinstance(item, dict):
            return {str(key): normalize(child) for key, child in item.items()}
        if isinstance(item, list):
            return [normalize(child) for child in item]
        return item

    return normalize(identity_payload(value))


class BacktestEngine:
    def __init__(self, config: BacktestConfig) -> None:
        self.config = config
        self.fee_model = FeeModel(config.fees)
        self.slip_model = SlippageModel(config.slippage)
        self.margin_model = MarginModel(config.margin)
        self.quantizer = ExchangeQuantizer(config.exchange_rules)
        self.constraints = ConstraintChecker(
            config.constraints,
            config.market_type,
            config.margin.allow_short,
            leverage=config.margin.leverage,
        )

    # ------------------------------------------------------------------ run

    def run(
        self,
        data: DataSource,
        strategy: Strategy,
        *,
        accounting: GridProjectionAccounting | None = None,
        exact_order_decision_provider: Callable[
            [HistoricalDecisionBoundary], Sequence[OrderDecisionInput]
        ]
        | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        execution: str = "auto",
    ) -> EngineResult:
        cfg = self.config
        input_started = perf_counter()
        candles: list[Candle] = list(data.candles())
        input_materialization_seconds = perf_counter() - input_started
        n = len(candles)

        # Validate source chronology at the shared replay boundary. This must
        # precede strategy preparation: adaptive strategies may cache state and
        # Spot bootstrap may create inventory before the first matching pass.
        for candle_index in range(1, n):
            previous = candles[candle_index - 1].timestamp
            current = candles[candle_index].timestamp
            if current <= previous:
                kind = "duplicate" if current == previous else "reversed"
                raise ValueError(
                    f"{kind} candle timestamps at indices {candle_index - 1} and {candle_index}"
                )

        for candle_index, candle in enumerate(candles):
            if not (
                candle.low <= candle.open <= candle.high
                and candle.low <= candle.close <= candle.high
            ):
                raise ValueError(f"invalid OHLC values at candle index {candle_index}")

        if exact_order_decision_provider is not None and accounting is None:
            raise ValueError("exact historical decisions require canonical allocation accounting")
        if exact_order_decision_provider is not None and not candles:
            raise ValueError("exact historical decisions require at least one source observation")
        if exact_order_decision_provider is not None and cfg.bootstrap.base_fraction > 0:
            raise ValueError(
                "bootstrap inventory lacks canonical rung provenance in exact decision mode"
            )

        def exact_decision_inputs(
            *, phase: str, candle: Candle, bar_index: int, fills: Sequence[Fill]
        ) -> tuple[OrderDecisionInput, ...]:
            if exact_order_decision_provider is None:
                return ()
            assert accounting is not None
            projection = accounting.decision_snapshot
            if projection is None:
                raise RuntimeError(
                    "exact historical decisions require an available started allocation projection"
                )
            context = accounting.context
            if not context.fee_policy_id:
                raise RuntimeError(
                    "exact historical decisions require an explicit fee-policy identity"
                )
            boundary = HistoricalDecisionBoundary(
                phase=phase,
                bar_index=bar_index,
                candle=HistoricalCandleFacts(
                    timestamp=candle.timestamp,
                    open=candle.open,
                    high=candle.high,
                    low=candle.low,
                    close=candle.close,
                    volume=candle.volume,
                    index=candle.index,
                ),
                fills_this_bar=tuple(fills),
                run_id=context.run_id,
                allocation_id=context.allocation_id,
                fee_policy_id=context.fee_policy_id,
                allocation=projection,
            )
            requests = tuple(exact_order_decision_provider(boundary))
            if any(not isinstance(item, OrderDecisionInput) for item in requests):
                raise TypeError("exact decision provider must return OrderDecisionInput values")
            if any(
                item.run_id != context.run_id
                or item.allocation_id != context.allocation_id
                or item.fee_policy_id != context.fee_policy_id
                or item.allocation is not projection
                for item in requests
            ):
                raise ValueError(
                    "exact decision inputs must bind this run, allocation, and current projection snapshot"
                )
            return requests

        progress_stride = max(1, n // 100) if n else 1
        last_progress_report = monotonic()

        def report_progress(completed: int, *, force: bool = False) -> None:
            nonlocal last_progress_report
            if progress_callback is None:
                return
            now = monotonic()
            if (
                force
                or completed == 0
                or completed == n
                or completed % progress_stride == 0
                or now - last_progress_report >= 2.0
            ):
                progress_callback(min(max(completed, 0), n), n)
                last_progress_report = now

        report_progress(0, force=True)

        prepare_run = getattr(strategy, "prepare_run", None)
        prepare_run_cached = getattr(strategy, "prepare_run_cached", None)
        prepared_data = getattr(data, "prepared_data", None)
        preparation_started = perf_counter()
        if callable(prepare_run_cached) and prepared_data is not None:
            prepare_run_cached(candles, cfg, prepared_data)
        elif callable(prepare_run):
            prepare_run(candles, cfg)
        strategy_preparation_seconds = perf_counter() - preparation_started

        execution_selection = select_execution(cfg, execution)
        matcher = execution_selection.matcher
        compiled_cold_startup_seconds = 0.0
        if matcher is not None:
            compiled_cold_startup_seconds = matcher.prepare()

        replay_started = perf_counter()

        ledger = Ledger(
            cfg.initial_cash,
            cfg.market_type,
            cfg.symbol,
            base_asset=cfg.base_asset,
            quote_asset=cfg.quote_currency,
        )
        open_orders: dict[str, Order] = {}
        max_concurrent_effective_orders = 0
        reserved_cash: dict[str, float] = {}  # order_id -> reserved quote
        reserved_base: dict[str, float] = {}  # order_id -> reserved base (spot sells)
        order_seq = 0

        timestamps: list[datetime] = []
        equity_curve: list[float] = []
        equity_high: list[float] = []
        equity_low: list[float] = []
        closes: list[float] = []
        invested_curve: list[float] = []  # per-bar fraction of equity in the asset
        risk_equity_curve: list[float] = [float(cfg.initial_cash)]
        fills_log: list[Fill] = []
        exact_fill_cursor = 0
        events: list[object] = []
        rejections: dict[str, int] = {}
        liquidated = False
        intrabar_order_ambiguous = False

        conservative = cfg.fill.mode is FillMode.CONSERVATIVE
        part = cfg.fill.participation

        # -- helpers --------------------------------------------------------

        def reserved_cash_total() -> float:
            return sum(reserved_cash.values())

        def reserved_base_total() -> float:
            return sum(reserved_base.values())

        def make_account(candle: Candle, idx: int) -> AccountState:
            price = candle.close
            equity = ledger.equity(price)
            if cfg.market_type is MarketType.SPOT:
                avail_cash = ledger.cash - reserved_cash_total()
                used_margin = 0.0
            else:
                pos = ledger.net_position()
                used_margin = self.margin_model.initial_margin(pos.qty * price) if pos else 0.0
                avail_cash = equity - used_margin - reserved_cash_total()
            return AccountState(
                cash=ledger.cash,
                equity=equity,
                available_cash=avail_cash,
                base_inventory=ledger.net_qty,
                used_margin=used_margin,
                reserved_cash=reserved_cash_total(),
                unrealized_pnl=ledger.unrealized_pnl(price),
                last_price=price,
                bar_index=idx,
                timestamp=candle.timestamp,
            )

        def record_rejection(reason: RejectReason) -> None:
            rejections[reason.value] = rejections.get(reason.value, 0) + 1

        def reserve_for(order: Order, price_ref: float) -> bool:
            """Reserve cash/base for a newly accepted order. Returns False if blocked."""
            if order.side is Side.BUY:
                if cfg.market_type is MarketType.SPOT:
                    need = order.remaining_qty * (order.price or price_ref)
                else:
                    need = self.margin_model.initial_margin(
                        order.remaining_qty * (order.price or price_ref)
                    )
                reserved_cash[order.id] = need
            else:  # SELL
                if cfg.market_type is MarketType.SPOT and not cfg.margin.allow_short:
                    reserved_base[order.id] = order.remaining_qty
                else:
                    need = self.margin_model.initial_margin(
                        order.remaining_qty * (order.price or price_ref)
                    )
                    reserved_cash[order.id] = need
            return True

        def release_reservation(order_id: str) -> None:
            reserved_cash.pop(order_id, None)
            reserved_base.pop(order_id, None)

        def place_order(action: EngineAction, candle: Candle, idx: int, created_bar: int) -> None:
            nonlocal order_seq, max_concurrent_effective_orders
            price_ref = candle.close
            limit_price = action.price if action.price is not None else price_ref

            # Exchange symbol filters: round price to tick and qty to lot size,
            # then drop the order if it no longer clears the venue minimums.
            q_qty = action.qty
            q_price = action.price
            q_stop = action.stop_price
            if self.quantizer.enabled:
                ref_price = action.price if action.price is not None else price_ref
                if action.reduce_only:
                    # Preserve reduce-only price behavior. Spot sells with a
                    # declared lot step close only a venue-valid portion of
                    # currently owned base; any residual stays in the ledger.
                    if action.price is not None and ref_price > 0:
                        q_price = self.quantizer.quantize_price(ref_price)
                        limit_price = q_price
                    if action.stop_price is not None:
                        q_stop = self.quantizer.quantize_price(action.stop_price)
                    if cfg.market_type is MarketType.SPOT and action.side is Side.SELL:
                        closeable_qty = min(q_qty, ledger.long_qty)
                        res = self.quantizer.apply(ref_price, closeable_qty, side=Side.SELL)
                        if not res.ok:
                            record_rejection(
                                RejectReason.MIN_NOTIONAL
                                if res.reason == "min_notional"
                                else RejectReason.MIN_QTY
                            )
                            if accounting is not None and action.grid_intent is not None:
                                accounting.rejected_order(action.grid_intent)
                            return
                        q_qty = res.qty
                else:
                    res = self.quantizer.apply(
                        ref_price,
                        action.qty,
                        side=action.side if action.grid_intent is not None else None,
                    )
                    if not res.ok:
                        record_rejection(
                            RejectReason.MIN_NOTIONAL
                            if res.reason == "min_notional"
                            else RejectReason.MIN_QTY
                        )
                        if accounting is not None and action.grid_intent is not None:
                            accounting.rejected_order(action.grid_intent)
                        return
                    q_qty = res.qty
                    if action.price is not None:
                        q_price = res.price
                        limit_price = q_price
                    if action.stop_price is not None:
                        q_stop = self.quantizer.quantize_price(action.stop_price)

            acct = make_account(candle, idx)
            reason = self.constraints.check(
                side=action.side,
                qty=q_qty,
                price=limit_price,
                base_inventory=ledger.net_qty,
                equity=acct.equity,
                last_price=price_ref,
                open_orders=len(open_orders),
                available_cash=acct.available_cash,
                available_base=acct.available_cash
                if cfg.market_type is not MarketType.SPOT
                else (ledger.long_qty - reserved_base_total()),
            )
            if action.reduce_only:
                # reduce-only orders never need fresh cash/inventory checks beyond qty
                if reason in (
                    RejectReason.INSUFFICIENT_CASH,
                    RejectReason.INSUFFICIENT_BASE,
                    RejectReason.MAX_INVENTORY,
                    RejectReason.MAX_EXPOSURE,
                    RejectReason.SHORT_NOT_ALLOWED,
                ):
                    reason = RejectReason.OK
            if reason is not RejectReason.OK:
                record_rejection(reason)
                if accounting is not None and action.grid_intent is not None:
                    accounting.rejected_order(action.grid_intent)
                return
            order_seq += 1
            oid = f"o{order_seq}"
            order = Order(
                symbol=cfg.symbol,
                side=action.side,
                type=action.order_type,
                qty=q_qty,
                price=q_price,
                stop_price=q_stop,
                tif=action.tif,
                reduce_only=action.reduce_only,
                id=oid,
                client_tag=action.client_tag,
                status=OrderStatus.OPEN,
                created_at=candle.timestamp,
                created_bar=created_bar,
            )
            if accounting is not None and action.grid_intent is not None:
                order.grid_provenance = accounting.accepted_order(
                    order,
                    action.grid_intent,
                    event_time=DomainTime(candle.timestamp),
                )
            # Market orders execute immediately at the reference price.
            if order.type is OrderType.MARKET:
                _execute(
                    order,
                    self.slip_model.apply(price_ref, order.side),
                    Liquidity.TAKER,
                    candle,
                    idx,
                    "market",
                )
                return
            if not action.reduce_only:
                reserve_for(order, price_ref)
            open_orders[oid] = order
            max_concurrent_effective_orders = max(
                max_concurrent_effective_orders,
                sum(1 for active in open_orders.values() if active.is_active),
            )
            events.append(
                OrderPlacedEvent(
                    idx, candle.timestamp, oid, order.side, limit_price, order.qty, order.client_tag
                )
            )

        def cancel_order(oid: str, idx: int, ts: datetime, why: str = "cancel") -> None:
            order = open_orders.pop(oid, None)
            if order is None:
                return
            order.status = OrderStatus.CANCELLED
            if accounting is not None:
                accounting.cancelled_order(order, event_time=DomainTime(ts))
            release_reservation(oid)
            events.append(OrderCancelledEvent(idx, ts, oid, why))

        def restore_spot_sell_reservation_coverage(idx: int, ts: datetime) -> None:
            """Give Spot exits priority while keeping regular sell reservations backed."""
            if cfg.market_type is not MarketType.SPOT:
                return
            if ledger.long_qty <= 1e-15:
                for order in tuple(open_orders.values()):
                    if order.is_active and order.reduce_only and order.side is Side.SELL:
                        cancel_order(order.id, idx, ts, "no_reducible_base_holdings")
            while reserved_base_total() > ledger.long_qty + 1e-12:
                candidates = [
                    order
                    for order in open_orders.values()
                    if order.is_active
                    and order.side is Side.SELL
                    and not order.reduce_only
                    and order.id in reserved_base
                ]
                if not candidates:
                    break

                def reservation_priority(order: Order) -> tuple[float, int]:
                    price = order.price if order.price is not None else order.stop_price or 0.0
                    try:
                        sequence = int(order.id[1:])
                    except ValueError:
                        sequence = 0
                    return price, sequence

                cancel_order(
                    max(candidates, key=reservation_priority).id,
                    idx,
                    ts,
                    "inventory_consumed_by_exit",
                )

        def _execute(
            order: Order,
            price: float,
            liq: Liquidity,
            candle: Candle,
            idx: int,
            reason: str,
            qty_override: Optional[float] = None,
        ) -> float:
            """Fill (part of) an order at `price`. Returns filled qty."""
            nonlocal intrabar_order_ambiguous
            qty = (
                order.remaining_qty
                if qty_override is None
                else min(qty_override, order.remaining_qty)
            )
            if cfg.market_type is MarketType.SPOT and order.reduce_only and order.side is Side.SELL:
                if ledger.long_qty <= 1e-15:
                    cancel_order(
                        order.id,
                        idx,
                        candle.timestamp,
                        "no_reducible_base_holdings",
                    )
                    return 0.0
                if cfg.exchange_rules.enabled:
                    closeable_qty = min(order.remaining_qty, ledger.long_qty)
                    venue_available = (
                        self.quantizer.quantize_qty(closeable_qty)
                        if cfg.exchange_rules.step_size > 0
                        else closeable_qty
                    )
                    if venue_available <= 0:
                        record_rejection(RejectReason.MIN_QTY)
                        cancel_order(
                            order.id,
                            idx,
                            candle.timestamp,
                            "reduce_only_quantity_below_venue_step",
                        )
                        return 0.0
                    if (
                        cfg.exchange_rules.min_qty > 0
                        and venue_available + 1e-12 < cfg.exchange_rules.min_qty
                    ):
                        record_rejection(RejectReason.MIN_QTY)
                        cancel_order(
                            order.id,
                            idx,
                            candle.timestamp,
                            "reduce_only_quantity_below_venue_minimum",
                        )
                        return 0.0
                    if (
                        cfg.exchange_rules.min_notional > 0
                        and venue_available * price + 1e-9 < cfg.exchange_rules.min_notional
                    ):
                        record_rejection(RejectReason.MIN_NOTIONAL)
                        cancel_order(
                            order.id,
                            idx,
                            candle.timestamp,
                            "reduce_only_quantity_below_venue_minimum",
                        )
                        return 0.0
                qty = min(qty, ledger.long_qty)
            if qty <= 0:
                return 0.0
            # Partial-fill liquidity cap.
            if part is not None and candle.volume > 0 and order.type is not OrderType.MARKET:
                cap = part * candle.volume
                qty = min(qty, cap)
            if (
                cfg.market_type is MarketType.SPOT
                and order.reduce_only
                and order.side is Side.SELL
                and cfg.exchange_rules.enabled
            ):
                # Check the actual matched portion against venue minima after
                # holdings and participation caps; a zero step means exact
                # quantities, not disabled minimum validation.
                if cfg.exchange_rules.step_size > 0:
                    qty = self.quantizer.quantize_qty(qty)
                if qty <= 0:
                    record_rejection(RejectReason.MIN_QTY)
                    return 0.0
                if cfg.exchange_rules.min_qty > 0 and qty + 1e-12 < cfg.exchange_rules.min_qty:
                    record_rejection(RejectReason.MIN_QTY)
                    return 0.0
                if (
                    cfg.exchange_rules.min_notional > 0
                    and qty * price + 1e-9 < cfg.exchange_rules.min_notional
                ):
                    record_rejection(RejectReason.MIN_NOTIONAL)
                    return 0.0
            if qty <= 0:
                return 0.0
            # Repeated FIFO subtraction can leave an unquantized resting SELL
            # two float steps above the remaining lots. Never charge fees or
            # credit proceeds on that residue. Larger discrepancies and venue
            # quantities still go through the strict ledger invariant.
            if (
                cfg.market_type is MarketType.SPOT
                and order.side is Side.SELL
                and not order.reduce_only
                and not cfg.exchange_rules.enabled
                and qty == order.remaining_qty
            ):
                owned = ledger.long_qty
                if 0 < owned < qty and qty - owned <= min(2 * ulp(owned), 1e-15):
                    qty = owned
            fee, fee_asset = self.fee_model.native_fee(
                side=order.side,
                quantity=qty,
                price=price,
                liquidity=liq,
                base_asset=cfg.base_asset,
                quote_asset=cfg.quote_currency,
            )
            fill = Fill(
                order_id=order.id,
                symbol=order.symbol,
                side=order.side,
                price=price,
                qty=qty,
                fee=fee,
                liquidity=liq,
                timestamp=candle.timestamp,
                bar_index=idx,
                client_tag=order.client_tag,
                reason=reason,
                grid_provenance=order.grid_provenance,
                fee_asset=fee_asset,
            )
            ledger.apply_fill(fill, bar_index=idx)
            # Execution price is an ordered, known observation after this fill.
            # Candle extrema remain a separately declared ambiguous envelope.
            risk_equity_curve.append(ledger.equity(price))
            if candle.high != candle.low:
                intrabar_order_ambiguous = True
            fills_log.append(fill)
            events.append(OrderFilledEvent(idx, candle.timestamp, fill))
            order.filled_qty += qty
            # Release reservation proportionally / fully when done.
            if order.remaining_qty <= 1e-15:
                order.status = OrderStatus.FILLED
                release_reservation(order.id)
                open_orders.pop(order.id, None)
            else:
                order.status = OrderStatus.PARTIALLY_FILLED
                # Retain only the principal or margin needed for the unfilled
                # remainder, preserving the original limit price where present.
                # reserve_for replaces the prior amount without touching any
                # separately modeled fee coverage.
                if not order.reduce_only:
                    reserve_for(order, price)
            if accounting is not None:
                accounting.filled_order(fill, order)
            if cfg.market_type is MarketType.SPOT and order.side is Side.SELL:
                restore_spot_sell_reservation_coverage(idx, candle.timestamp)
            return qty

        def match_resting(candle: Candle, idx: int) -> tuple[Fill, ...]:
            """Resolve resting limit/stop orders against this candle.

            Uses an adverse two-segment intrabar path so fills and liquidation
            are sequenced pessimistically in conservative mode.
            """
            fills_start = len(fills_log)
            if execution_selection.matcher is not None:
                orders = tuple(open_orders.values())
                matches = execution_selection.matcher.match(
                    orders,
                    candle,
                    bar_index=idx,
                    conservative=conservative,
                    participation=part,
                    slippage_fraction=self.slip_model.total_frac,
                    fill_on_touch=cfg.fill.fill_on_touch,
                    fill_gaps_at_open=cfg.fill.fill_gaps_at_open,
                )
                for match in matches:
                    order = orders[match.order_index]
                    if order.is_active:
                        _execute(
                            order,
                            match.price,
                            match.liquidity,
                            candle,
                            idx,
                            match.reason,
                            qty_override=match.qty,
                        )
                return tuple(fills_log[fills_start:])

            down_bar = candle.close <= candle.open
            # Segment order: (first extreme reached, then second). For a down
            # bar the high is reached first; for an up bar the low is first.
            # Build eligible order list.
            eligible = [
                o
                for o in list(open_orders.values())
                if o.is_active and (not conservative or o.created_bar < idx)
            ]

            def try_fill(o: Order) -> None:
                res = resolve_fill(
                    o, candle, cfg.fill, self.slip_model, market_ref_price=candle.open
                )
                if res.filled:
                    _execute(o, res.price, res.liquidity, candle, idx, res.reason)

            # Process in two passes following the adverse path. For a down bar the
            # price rises to the high first (sell limits / buy stops), then falls
            # to the low (buy limits / sell stops). For an up bar, vice versa.
            upward_leg = sorted(
                (o for o in eligible if _hits_high_leg(o)),
                key=_trigger_price,
            )
            downward_leg = sorted(
                (o for o in eligible if not _hits_high_leg(o)),
                key=_trigger_price,
                reverse=True,
            )
            if down_bar:
                first_pass, second_pass = upward_leg, downward_leg
            else:
                first_pass, second_pass = downward_leg, upward_leg

            for o in first_pass:
                if o.is_active:
                    try_fill(o)
            for o in second_pass:
                if o.is_active:
                    try_fill(o)
            return tuple(fills_log[fills_start:])

        def check_liquidation(candle: Candle, idx: int) -> None:
            nonlocal liquidated
            if cfg.market_type is not MarketType.FUTURES:
                return
            pos = ledger.net_position()
            if pos is None:
                return
            liq_price = self.margin_model.liquidation_price(
                pos.side, pos.entry_price, pos.qty, ledger.cash
            )
            if liq_price is None:
                return
            breached = (
                (candle.low <= liq_price) if pos.side.name == "LONG" else (candle.high >= liq_price)
            )
            if not breached:
                return
            equity_before = ledger.equity(liq_price)
            fee_rate = self.fee_model.rate(Liquidity.TAKER) + cfg.margin.liquidation_fee_frac
            fill = ledger.force_flatten_fill(
                liq_price,
                fee_rate,
                candle.timestamp,
                idx,
                "liquidation",
                fee_asset=cfg.quote_currency,
            )
            if fill is not None:
                ledger.apply_fill(fill, bar_index=idx)
                fills_log.append(fill)
                if accounting is not None:
                    accounting.unprovenanced_fill(fill)
                # Cancel all open orders on liquidation.
                for oid in list(open_orders.keys()):
                    cancel_order(oid, idx, candle.timestamp, "liquidation")
                equity_after = ledger.equity(candle.close)
                events.append(
                    LiquidationEvent(
                        idx,
                        candle.timestamp,
                        cfg.symbol,
                        pos.side,
                        pos.qty,
                        liq_price,
                        equity_before,
                        equity_after,
                    )
                )
                liquidated = True

        def apply_actions(
            actions: list[EngineAction], candle: Candle, idx: int, created_bar: int
        ) -> None:
            if accounting is not None:
                accounting.begin_order_batch(idx)
            for a in actions:
                if a.type is ActionType.PLACE_ORDER:
                    place_order(a, candle, idx, created_bar)
                elif a.type is ActionType.CANCEL_ORDER:
                    cancel_order(a.order_id, idx, candle.timestamp)
                elif a.type is ActionType.CANCEL_ALL:
                    for oid in list(open_orders.keys()):
                        cancel_order(oid, idx, candle.timestamp)
                elif a.type is ActionType.FLATTEN:
                    _flatten(candle, idx)
                elif a.type is ActionType.SUPPRESS_REPLACEMENT and accounting is not None:
                    accounting.suppress_replacement(
                        a.replacement_suppression, event_time=DomainTime(candle.timestamp)
                    )
            if accounting is not None:
                accounting.end_order_batch()

        def _flatten(candle: Candle, idx: int) -> None:
            net = ledger.net_qty
            if abs(net) <= 1e-15:
                return
            side = Side.SELL if net > 0 else Side.BUY
            price = self.slip_model.apply(candle.close, side)
            tmp = Order(
                symbol=cfg.symbol,
                side=side,
                type=OrderType.MARKET,
                qty=abs(net),
                id="flatten",
                reduce_only=True,
                created_bar=idx,
                status=OrderStatus.OPEN,
            )
            _execute(tmp, price, Liquidity.TAKER, candle, idx, "flatten")

        def record_intrabar_extrema(candle: Candle) -> None:
            """Record conservative high-then-low marks while inventory is stable.

            OHLC candles do not reveal whether the low or high came first. The
            declared policy orders high before low to retain the conservative
            peak-to-trough bound when no intrabar fill changes the allocation.
            """
            nonlocal intrabar_order_ambiguous
            net = ledger.net_qty
            if cfg.market_type is MarketType.SPOT:
                base_cash = ledger.cash
                marks = (
                    base_cash + max(net, 0.0) * candle.high,
                    base_cash + max(net, 0.0) * candle.low,
                )
            else:
                marks = (
                    ledger.cash + ledger.unrealized_pnl(candle.high),
                    ledger.cash + ledger.unrealized_pnl(candle.low),
                )
            risk_equity_curve.extend(marks)
            if candle.high != candle.low:
                intrabar_order_ambiguous = True

        def record_equity(candle: Candle) -> None:
            net = ledger.net_qty
            if cfg.market_type is MarketType.SPOT:
                base_cash = ledger.cash
                equity_high.append(base_cash + max(net, 0.0) * candle.high)
                equity_low.append(base_cash + max(net, 0.0) * candle.low)
            else:
                equity_high.append(ledger.cash + ledger.unrealized_pnl(candle.high))
                equity_low.append(ledger.cash + ledger.unrealized_pnl(candle.low))
            timestamps.append(candle.timestamp)
            eq = ledger.equity(candle.close)
            risk_equity_curve.append(eq)
            equity_curve.append(eq)
            closes.append(candle.close)
            # Fraction of equity currently deployed in the asset (capital usage).
            if cfg.market_type is MarketType.SPOT:
                invested = max(net, 0.0) * candle.close
            else:
                invested = abs(net) * candle.close
            invested_curve.append(invested / eq if eq > 0 else 0.0)

        # -- bootstrap inventory -------------------------------------------

        if n and accounting is not None:
            accounting.start(
                initial_quote_allocation=cfg.initial_cash,
                event_time=DomainTime(candles[0].timestamp),
            )
        elif accounting is not None:
            accounting.no_candles()

        if n and cfg.bootstrap.base_fraction > 0:
            c0 = candles[0]
            spend = cfg.bootstrap.base_fraction * cfg.initial_cash
            qty = spend / c0.open if c0.open > 0 else 0.0
            if self.quantizer.enabled:
                qty = self.quantizer.quantize_qty(qty)  # respect exchange lot size
            if qty > 0:
                side = Side.BUY if cfg.bootstrap.side.name == "LONG" else Side.SELL
                price = self.slip_model.apply(c0.open, side)
                fee, fee_asset = self.fee_model.native_fee(
                    side=side,
                    quantity=qty,
                    price=price,
                    liquidity=Liquidity.TAKER,
                    base_asset=cfg.base_asset,
                    quote_asset=cfg.quote_currency,
                )
                boot = Fill(
                    order_id="bootstrap",
                    symbol=cfg.symbol,
                    side=side,
                    price=price,
                    qty=qty,
                    fee=fee,
                    liquidity=Liquidity.TAKER,
                    timestamp=c0.timestamp,
                    bar_index=0,
                    reason="bootstrap",
                    fee_asset=fee_asset,
                )
                ledger.apply_fill(boot, bar_index=0)
                risk_equity_curve.append(ledger.equity(c0.open))
                fills_log.append(boot)
                events.append(OrderFilledEvent(0, c0.timestamp, boot))
                if accounting is not None:
                    accounting.bootstrap_fill(boot)

        # -- on_start (seed orders) ----------------------------------------

        if n:
            exact_inputs = exact_decision_inputs(
                phase="initial", candle=candles[0], bar_index=0, fills=()
            )
            ctx0 = StrategyContext(
                candles[0],
                make_account(candles[0], 0),
                tuple(open_orders.values()),
                (),
                0,
                exact_inputs,
                exact_order_decision_provider is not None,
            )
            # Seed orders are derived from the candle-zero snapshot, so their
            # first eligible OHLC observation is candle 1 in conservative mode.
            # Bootstrap inventory above remains a separate open-price fill.
            apply_actions(strategy.on_start(ctx0), candles[0], 0, created_bar=0)
            exact_fill_cursor = len(fills_log)

        # -- main loop ------------------------------------------------------

        optimistic_pending_fills: tuple[Fill, ...] = ()
        for idx, candle in enumerate(candles):
            bar_fills_start = len(fills_log)
            # Open is observed before any order on this candle can change the
            # allocation; later BUYs cannot inherit earlier prices.
            risk_equity_curve.append(ledger.equity(candle.open))

            if conservative:
                match_resting(candle, idx)
                check_liquidation(candle, idx)
                if len(fills_log) == bar_fills_start:
                    record_intrabar_extrema(candle)
                fills_this_bar = tuple(fills_log[bar_fills_start:])
                exact_fills = tuple(fills_log[exact_fill_cursor:])
                exact_inputs = exact_decision_inputs(
                    phase="bar", candle=candle, bar_index=idx, fills=exact_fills
                )
                ctx = StrategyContext(
                    candle,
                    make_account(candle, idx),
                    tuple(open_orders.values()),
                    fills_this_bar,
                    idx,
                    exact_inputs,
                    exact_order_decision_provider is not None,
                )
                apply_actions(strategy.on_bar(ctx), candle, idx, created_bar=idx)
                exact_fill_cursor = len(fills_log)
            else:  # optimistic same-bar
                exact_fills = tuple(fills_log[exact_fill_cursor:])
                exact_inputs = exact_decision_inputs(
                    phase="bar", candle=candle, bar_index=idx, fills=exact_fills
                )
                ctx = StrategyContext(
                    candle,
                    make_account(candle, idx),
                    tuple(open_orders.values()),
                    optimistic_pending_fills,
                    idx,
                    exact_inputs,
                    exact_order_decision_provider is not None,
                )
                optimistic_pending_fills = ()
                extrema_mark_start = len(risk_equity_curve)
                record_intrabar_extrema(candle)
                apply_actions(strategy.on_bar(ctx), candle, idx, created_bar=idx - 1)
                exact_fill_cursor = len(fills_log)
                fill_count_before_matching = len(fills_log)
                optimistic_pending_fills = match_resting(candle, idx)
                if len(fills_log) > fill_count_before_matching:
                    del risk_equity_curve[extrema_mark_start:extrema_mark_start + 2]
                check_liquidation(candle, idx)

            record_equity(candle)
            report_progress(idx + 1)

        report_progress(n, force=True)

        # -- on_finish (optional flatten) ----------------------------------

        if n:
            last = candles[-1]
            exact_fills = tuple(fills_log[exact_fill_cursor:])
            exact_inputs = exact_decision_inputs(
                phase="finish", candle=last, bar_index=n - 1, fills=exact_fills
            )
            ctx_end = StrategyContext(
                last,
                make_account(last, n - 1),
                tuple(open_orders.values()),
                optimistic_pending_fills if not conservative else (),
                n - 1,
                exact_inputs,
                exact_order_decision_provider is not None,
            )
            finish_fills_start = len(fills_log)
            apply_actions(strategy.on_finish(ctx_end), last, n - 1, created_bar=n - 1)
            if equity_curve:
                equity_curve[-1] = ledger.equity(last.close)
                # Retain the execution mark and record the terminal close only
                # when it contributes a different observed equity value.
                if len(fills_log) > finish_fills_start and risk_equity_curve:
                    terminal_close_mark = ledger.equity(last.close)
                    if terminal_close_mark != risk_equity_curve[-1]:
                        risk_equity_curve.append(terminal_close_mark)

        replay_seconds = perf_counter() - replay_started
        if matcher is not None:
            compiled_cold_startup_seconds = matcher.cold_compile_seconds
        compiled_warm_replay_seconds = (
            max(replay_seconds - compiled_cold_startup_seconds, 0.0) if matcher is not None else 0.0
        )

        finalization_started = perf_counter()
        if accounting is not None:
            accounting.finalize()
        periods = cfg.periods_per_year or _infer_periods_per_year(timestamps)
        final_equity = equity_curve[-1] if equity_curve else cfg.initial_cash
        (
            executed_quote_notional,
            bootstrap_quote_notional,
            grid_quote_notional,
            end_of_run_quote_notional,
            turnover_ratio,
        ) = _turnover_evidence(fills_log, cfg.initial_cash)
        final_base_holdings = _final_base_holdings(fills_log)
        end_of_run_base_holdings_status = (
            "no_remaining_base_holdings"
            if final_base_holdings == Decimal("0")
            else "retained_base_holdings"
        )
        result_finalization_seconds = perf_counter() - finalization_started

        return EngineResult(
            config=cfg,
            symbol=cfg.symbol,
            timestamps=timestamps,
            equity=equity_curve,
            equity_high=equity_high,
            equity_low=equity_low,
            close=closes,
            invested_frac=invested_curve,
            risk_equity=risk_equity_curve,
            drawdown_policy_identity="gridlab-causal-mark-v1",
            intrabar_order_ambiguous=intrabar_order_ambiguous,
            closed_trades=ledger.closed_trades,
            fills=fills_log,
            events=events,
            rejections=rejections,
            initial_cash=cfg.initial_cash,
            final_equity=final_equity,
            fees_paid=ledger.fees_paid,
            realized_pnl=ledger.realized_pnl,
            periods_per_year=periods,
            bars=n,
            timing=EngineTiming(
                input_materialization_seconds=input_materialization_seconds,
                strategy_preparation_seconds=strategy_preparation_seconds,
                replay_seconds=replay_seconds,
                result_finalization_seconds=result_finalization_seconds,
                compiled_cold_startup_seconds=compiled_cold_startup_seconds,
                compiled_warm_replay_seconds=compiled_warm_replay_seconds,
                compiled_order_conversion_seconds=(
                    matcher.order_conversion_seconds if matcher is not None else 0.0
                ),
                compiled_buffer_allocation_seconds=(
                    matcher.buffer_allocation_seconds if matcher is not None else 0.0
                ),
                compiled_matcher_execution_seconds=(
                    matcher.matcher_execution_seconds if matcher is not None else 0.0
                ),
                compiled_match_result_projection_seconds=(
                    matcher.match_result_projection_seconds if matcher is not None else 0.0
                ),
                compiled_match_calls=matcher.match_calls if matcher is not None else 0,
                compiled_small_order_reference_seconds=(
                    matcher.small_order_reference_seconds if matcher is not None else 0.0
                ),
                compiled_small_order_reference_calls=(
                    matcher.small_order_reference_calls if matcher is not None else 0
                ),
                compiled_kernel_calls=matcher.compiled_kernel_calls if matcher is not None else 0,
            ),
            execution_provenance=execution_selection.provenance.with_timings(
                cold_compile_seconds=compiled_cold_startup_seconds,
                warm_replay_seconds=compiled_warm_replay_seconds,
            ),
            liquidated=liquidated,
            executed_quote_notional=executed_quote_notional,
            bootstrap_executed_quote_notional=bootstrap_quote_notional,
            strategy_or_other_executed_quote_notional=grid_quote_notional,
            flatten_or_margin_liquidation_executed_quote_notional=end_of_run_quote_notional,
            turnover_ratio=turnover_ratio,
            max_concurrent_effective_orders=max_concurrent_effective_orders,
            final_base_holdings=final_base_holdings,
            end_of_run_base_holdings_status=end_of_run_base_holdings_status,
            allocation_projection=(
                accounting.projection if accounting is not None and accounting.available else None
            ),
            paired_cycle_evidence_available=(
                accounting.available if accounting is not None else False
            ),
            paired_cycle_evidence_unavailable_reason=(
                accounting.unavailable_reason if accounting is not None else "not_requested"
            ),
        )


def _hits_high_leg(order: Order) -> bool:
    """True if the order is resolved on the upward leg of the bar.

    Sell limits and buy stops trigger as price rises (upward leg); buy limits
    and sell stops trigger as price falls (downward leg).
    """
    if order.type is OrderType.LIMIT:
        return order.side is Side.SELL
    if order.type in (OrderType.STOP, OrderType.STOP_LIMIT):
        return order.side is Side.BUY
    return False


def _trigger_price(order: Order) -> float:
    if order.type is OrderType.LIMIT:
        return float(order.price or 0.0)
    return float(order.stop_price or order.price or 0.0)


def _turnover_evidence(
    fills: list[Fill], quote_allocation: float
) -> tuple[float, float, float, float, float | None]:
    """Derive one run's executed quote notional directly from canonical fills."""
    bootstrap = sum(abs(fill.notional) for fill in fills if fill.reason == "bootstrap")
    terminal = sum(
        abs(fill.notional) for fill in fills if fill.reason in {"flatten", "liquidation"}
    )
    grid = sum(
        abs(fill.notional)
        for fill in fills
        if fill.reason != "bootstrap" and fill.reason not in {"flatten", "liquidation"}
    )
    executed = bootstrap + grid + terminal
    return (
        executed,
        bootstrap,
        grid,
        terminal,
        executed / quote_allocation if quote_allocation > 0 else None,
    )


def _final_base_holdings(fills: list[Fill]) -> Decimal:
    """Preserve the engine's executed base flow at a deterministic decimal boundary."""
    return sum(
        (
            Decimal(str(fill.qty)) if fill.side is Side.BUY else -Decimal(str(fill.qty))
            for fill in fills
        ),
        start=Decimal("0"),
    )


def _infer_periods_per_year(timestamps: list[datetime]) -> float:
    if len(timestamps) < 2:
        return 365.0
    secs = [(timestamps[i + 1] - timestamps[i]).total_seconds() for i in range(len(timestamps) - 1)]
    secs = [s for s in secs if s > 0]
    if not secs:
        return 365.0
    secs.sort()
    median = secs[len(secs) // 2]
    year_seconds = 365.0 * 24 * 3600
    return year_seconds / median
