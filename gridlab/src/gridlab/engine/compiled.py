"""Optional compiled acceleration for the canonical engine boundary.

The compiled function in this module is deliberately a narrow kernel: it only
resolves already-accepted resting orders against one candle.  The Python
reference engine remains authoritative for strategy decisions, reservations,
constraints, accounting, regime transitions, safety posture, grid plan epochs,
and terminal disposal.  This boundary prevents a second, silently simplified
trading engine from becoming authoritative.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import perf_counter
from typing import Sequence

import numpy as np

from gridlab.canonical._identity import content_identity
from gridlab.config.config import BacktestConfig
from gridlab.config.models import FillConfig, SlippageConfig
from gridlab.core.enums import FillMode, Liquidity, OrderType, Side
from gridlab.core.models import Candle, Order
from gridlab.execution.fills import resolve_fill
from gridlab.execution.slippage import SlippageModel

try:  # Numba is an optional acceleration dependency.
    from numba import njit

    NUMBA_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised by the reference fallback.
    NUMBA_AVAILABLE = False

    def _fallback_njit(*args, **kwargs):  # type: ignore[no-untyped-def]
        def decorate(function):  # type: ignore[no-untyped-def]
            return function

        return decorate

    njit = _fallback_njit


KERNEL_VERSION = "gridlab-numba-resting-order-match/v4"
EXECUTION_SCOPE = "canonical-resting-order-resolution"
SUPPORTED_FEATURE_MATRIX = (
    ("adapter_workspace", "bounded-reusable-order-and-match-buffers/v1"),
    ("small_order_policy", "reference-matcher-at-most-four-active-orders/v1"),
    ("market_type", "spot"),
    ("fill_modes", (FillMode.CONSERVATIVE.value, FillMode.OPTIMISTIC.value)),
    (
        "resting_order_types",
        (
            OrderType.LIMIT.value,
            OrderType.STOP.value,
            OrderType.STOP_LIMIT.value,
        ),
    ),
    ("market_orders", "reference-engine-immediate-path"),
    ("fees", "reference-engine-quote-asset-maker-taker-model"),
    ("slippage", "reference-engine-aggressive-fill-model"),
    ("partial_fills", "participation-capped-per-order-per-bar"),
    (
        "delegated_to_reference",
        (
            "strategy_decisions",
            "reservations",
            "constraints",
            "base_quote_holdings",
            "ledger_accounting",
            "grid_plan_epochs",
            "regime_decisions",
            "safety_postures",
            "terminal_disposal",
            "evidence_and_identity_inputs",
        ),
    ),
)


def supported_feature_identity() -> str:
    return content_identity("gridlab-compiled-feature-matrix/v1", SUPPORTED_FEATURE_MATRIX)


class CompiledKernelUnsupported(ValueError):
    """The requested compiled path cannot safely represent this run."""


@dataclass(frozen=True, slots=True)
class ExecutionProvenance:
    """Visible backend selection and identity for one engine execution."""

    schema_version: str
    requested_path: str
    selected_path: str
    kernel_version: str | None
    feature_matrix: str
    execution_scope: str
    matcher_strategy: str
    fallback_reason: str | None = None
    cold_compile_seconds: float = 0.0
    warm_replay_seconds: float = 0.0

    @classmethod
    def reference(
        cls,
        *,
        requested_path: str = "reference",
        fallback_reason: str | None = None,
    ) -> "ExecutionProvenance":
        return cls(
            schema_version="gridlab-execution-provenance/v1",
            requested_path=requested_path,
            selected_path="reference",
            kernel_version=None,
            feature_matrix=supported_feature_identity(),
            execution_scope=EXECUTION_SCOPE,
            matcher_strategy="python-reference-resting-order-resolution",
            fallback_reason=fallback_reason,
        )

    @property
    def identity(self) -> str:
        """Identity of the selected implementation, excluding timings."""
        return content_identity(
            "gridlab-execution-implementation/v1",
            {
                "schema_version": self.schema_version,
                "selected_path": self.selected_path,
                "kernel_version": self.kernel_version,
                "feature_matrix": self.feature_matrix,
                "execution_scope": self.execution_scope,
                "matcher_strategy": self.matcher_strategy,
            },
        )

    def with_timings(
        self, *, cold_compile_seconds: float, warm_replay_seconds: float
    ) -> "ExecutionProvenance":
        return replace(
            self,
            cold_compile_seconds=cold_compile_seconds,
            warm_replay_seconds=warm_replay_seconds,
        )

    def as_dict(self, *, include_timings: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "requested_path": self.requested_path,
            "selected_path": self.selected_path,
            "kernel_version": self.kernel_version,
            "feature_matrix": self.feature_matrix,
            "execution_scope": self.execution_scope,
            "matcher_strategy": self.matcher_strategy,
            "fallback_reason": self.fallback_reason,
            "implementation_identity": self.identity,
        }
        if include_timings:
            payload.update(
                {
                    "cold_compile_seconds": self.cold_compile_seconds,
                    "warm_replay_seconds": self.warm_replay_seconds,
                }
            )
        return payload


@dataclass(frozen=True, slots=True)
class CompiledOrderMatch:
    order_index: int
    price: float
    qty: float
    liquidity: Liquidity
    reason: str


@dataclass(slots=True)
class ExecutionSelection:
    provenance: ExecutionProvenance
    matcher: "CompiledMatcher | None" = None


def select_execution(config: BacktestConfig, requested_path: str) -> ExecutionSelection:
    """Select a safe engine backend, never silently narrowing semantics."""
    requested = requested_path.strip().lower()
    if requested not in {"auto", "reference", "compiled"}:
        raise ValueError("execution must be auto|reference|compiled")
    if requested == "reference":
        return ExecutionSelection(ExecutionProvenance.reference())

    reasons: list[str] = []
    if not NUMBA_AVAILABLE:
        reasons.append("numba optional dependency is unavailable")
    if config.market_type.value.lower() != "spot":
        reasons.append("compiled kernel currently supports spot market runs only")
    if reasons:
        reason = "; ".join(reasons)
        if requested == "compiled":
            raise CompiledKernelUnsupported(reason)
        return ExecutionSelection(
            ExecutionProvenance.reference(
                requested_path=requested,
                fallback_reason=f"compiled execution unavailable: {reason}",
            )
        )

    return ExecutionSelection(
        ExecutionProvenance(
            schema_version="gridlab-execution-provenance/v1",
            requested_path=requested,
            selected_path="compiled",
            kernel_version=KERNEL_VERSION,
            feature_matrix=supported_feature_identity(),
            execution_scope=EXECUTION_SCOPE,
            matcher_strategy=("reference-small-order-else-numba-reusable-resting-order-workspace"),
        ),
        matcher=CompiledMatcher(config.fill, SlippageModel(config.slippage)),
    )


SMALL_ORDER_BOOK_MAX = 4


class CompiledMatcher:
    """Select a canonical small-book matcher or the compiled kernel."""

    def __init__(self, fill_config: FillConfig, slippage: SlippageModel) -> None:
        self._fill_config = fill_config
        self._slippage = slippage
        self.cold_compile_seconds = 0.0
        self.warm_replay_seconds = 0.0
        self.order_conversion_seconds = 0.0
        self.buffer_allocation_seconds = 0.0
        self.matcher_execution_seconds = 0.0
        self.match_result_projection_seconds = 0.0
        self.match_calls = 0
        self.small_order_reference_seconds = 0.0
        self.small_order_reference_calls = 0
        self.compiled_kernel_calls = 0
        self._prepared = False
        self._kernel_prepared = False
        self._capacity = 0
        self._order_types = np.empty(0, dtype=np.int8)
        self._sides = np.empty(0, dtype=np.int8)
        self._prices = np.empty(0, dtype=np.float64)
        self._stops = np.empty(0, dtype=np.float64)
        self._created_bars = np.empty(0, dtype=np.int64)
        self._remaining = np.empty(0, dtype=np.float64)
        self._upward = np.empty(0, dtype=np.int64)
        self._downward = np.empty(0, dtype=np.int64)
        self._matched_indices = np.empty(0, dtype=np.int64)
        self._matched_prices = np.empty(0, dtype=np.float64)
        self._matched_qtys = np.empty(0, dtype=np.float64)
        self._liquidities = np.empty(0, dtype=np.int8)
        self._reasons = np.empty(0, dtype=np.int8)

    def _ensure_capacity(self, count: int) -> None:
        if count <= self._capacity:
            return
        started = perf_counter()
        self._capacity = count
        self._order_types = np.empty(count, dtype=np.int8)
        self._sides = np.empty(count, dtype=np.int8)
        self._prices = np.empty(count, dtype=np.float64)
        self._stops = np.empty(count, dtype=np.float64)
        self._created_bars = np.empty(count, dtype=np.int64)
        self._remaining = np.empty(count, dtype=np.float64)
        self._upward = np.empty(count, dtype=np.int64)
        self._downward = np.empty(count, dtype=np.int64)
        self._matched_indices = np.empty(count, dtype=np.int64)
        self._matched_prices = np.empty(count, dtype=np.float64)
        self._matched_qtys = np.empty(count, dtype=np.float64)
        self._liquidities = np.empty(count, dtype=np.int8)
        self._reasons = np.empty(count, dtype=np.int8)
        self.buffer_allocation_seconds += max(perf_counter() - started, 0.0)

    def prepare(self) -> float:
        if self._prepared:
            return 0.0
        if not NUMBA_AVAILABLE:
            raise CompiledKernelUnsupported("numba optional dependency is unavailable")
        self._prepared = True
        return 0.0

    def _prepare_kernel(self) -> None:
        if self._kernel_prepared:
            return
        empty_i8 = np.empty(0, dtype=np.int8)
        empty_i64 = np.empty(0, dtype=np.int64)
        empty_f64 = np.empty(0, dtype=np.float64)
        started = perf_counter()
        _match_resting_orders(
            empty_i8,
            empty_i8,
            empty_f64,
            empty_f64,
            empty_f64,
            empty_i64,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            0,
            1,
            1,
            -1.0,
            0.0,
            empty_i64,
            empty_i64,
            empty_i64,
            empty_f64,
            empty_f64,
            empty_i8,
            empty_i8,
        )
        self.cold_compile_seconds = max(perf_counter() - started, 0.0)
        self._kernel_prepared = True

    def match(
        self,
        orders: Sequence[Order],
        candle: Candle,
        *,
        bar_index: int,
        conservative: bool,
        participation: float | None,
        slippage_fraction: float,
        fill_on_touch: bool,
        fill_gaps_at_open: bool,
    ) -> tuple[CompiledOrderMatch, ...]:
        self.match_calls += 1
        if not self._prepared:
            raise RuntimeError("compiled matcher must be prepared before replay")
        if not orders:
            return ()

        count = len(orders)
        if count <= SMALL_ORDER_BOOK_MAX:
            started = perf_counter()
            fill_config = self._fill_config
            if (
                fill_on_touch != fill_config.fill_on_touch
                or fill_gaps_at_open != fill_config.fill_gaps_at_open
            ):
                fill_config = replace(
                    fill_config,
                    fill_on_touch=fill_on_touch,
                    fill_gaps_at_open=fill_gaps_at_open,
                )
            slippage = self._slippage
            if slippage_fraction != slippage.total_frac:
                slippage = SlippageModel(
                    SlippageConfig(spread_frac=float(slippage_fraction), impact_frac=0.0)
                )
            matches = self._match_small_order_reference(
                orders,
                candle,
                bar_index=bar_index,
                conservative=conservative,
                participation=participation,
                fill_config=fill_config,
                slippage=slippage,
            )
            elapsed = max(perf_counter() - started, 0.0)
            self.small_order_reference_calls += 1
            self.small_order_reference_seconds += elapsed
            self.matcher_execution_seconds += elapsed
            return matches

        self._prepare_kernel()
        self.compiled_kernel_calls += 1
        self._ensure_capacity(count)
        order_types = self._order_types[:count]
        sides = self._sides[:count]
        prices = self._prices[:count]
        stops = self._stops[:count]
        created_bars = self._created_bars[:count]
        remaining = self._remaining[:count]
        started = perf_counter()
        for index, order in enumerate(orders):
            order_types[index] = _order_type_code(order.type)
            sides[index] = 1 if order.side is Side.BUY else -1
            prices[index] = np.nan if order.price is None else float(order.price)
            stops[index] = np.nan if order.stop_price is None else float(order.stop_price)
            created_bars[index] = order.created_bar
            remaining[index] = order.remaining_qty if order.is_active else 0.0
        self.order_conversion_seconds += max(perf_counter() - started, 0.0)

        started = perf_counter()
        matched_count = _match_resting_orders(
            order_types,
            sides,
            prices,
            stops,
            remaining,
            created_bars,
            float(candle.open),
            float(candle.high),
            float(candle.low),
            float(candle.close),
            float(candle.volume),
            bar_index,
            1 if conservative else 0,
            1 if fill_on_touch else 0,
            1 if fill_gaps_at_open else 0,
            -1.0 if participation is None else float(participation),
            float(slippage_fraction),
            self._upward,
            self._downward,
            self._matched_indices,
            self._matched_prices,
            self._matched_qtys,
            self._liquidities,
            self._reasons,
        )
        self.matcher_execution_seconds += max(perf_counter() - started, 0.0)
        started = perf_counter()
        matches = tuple(
            CompiledOrderMatch(
                order_index=int(self._matched_indices[index]),
                price=float(self._matched_prices[index]),
                qty=float(self._matched_qtys[index]),
                liquidity=(
                    Liquidity.MAKER if int(self._liquidities[index]) == 0 else Liquidity.TAKER
                ),
                reason=(
                    "limit"
                    if int(self._reasons[index]) == 0
                    else "stop"
                    if int(self._reasons[index]) == 1
                    else "stop_limit"
                ),
            )
            for index in range(matched_count)
        )
        self.match_result_projection_seconds += max(perf_counter() - started, 0.0)
        return matches

    def _match_small_order_reference(
        self,
        orders: Sequence[Order],
        candle: Candle,
        *,
        bar_index: int,
        conservative: bool,
        participation: float | None,
        fill_config: FillConfig,
        slippage: SlippageModel,
    ) -> tuple[CompiledOrderMatch, ...]:
        eligible = [
            (index, order)
            for index, order in enumerate(orders)
            if order.is_active
            and order.type is not OrderType.MARKET
            and (not conservative or order.created_bar < bar_index)
        ]
        upward = sorted(
            (item for item in eligible if _hits_high_leg(item[1])),
            key=lambda item: _trigger_price(item[1]),
        )
        downward = sorted(
            (item for item in eligible if not _hits_high_leg(item[1])),
            key=lambda item: _trigger_price(item[1]),
            reverse=True,
        )
        first_pass, second_pass = (
            (upward, downward) if candle.close <= candle.open else (downward, upward)
        )
        matches: list[CompiledOrderMatch] = []
        for order_index, order in (*first_pass, *second_pass):
            resolved = resolve_fill(
                order,
                candle,
                fill_config,
                slippage,
                market_ref_price=candle.open,
            )
            if not resolved.filled:
                continue
            qty = order.remaining_qty
            if participation is not None and candle.volume > 0.0:
                qty = min(qty, participation * candle.volume)
            if qty <= 0.0:
                continue
            matches.append(
                CompiledOrderMatch(
                    order_index=order_index,
                    price=float(resolved.price),
                    qty=float(qty),
                    liquidity=resolved.liquidity,
                    reason=resolved.reason,
                )
            )
        return tuple(matches)


def _order_type_code(order_type: OrderType) -> int:
    if order_type is OrderType.LIMIT:
        return 0
    if order_type is OrderType.STOP:
        return 1
    if order_type is OrderType.STOP_LIMIT:
        return 2
    return 3


def _hits_high_leg(order: Order) -> bool:
    if order.type is OrderType.LIMIT:
        return order.side is Side.SELL
    if order.type in (OrderType.STOP, OrderType.STOP_LIMIT):
        return order.side is Side.BUY
    return False


def _trigger_price(order: Order) -> float:
    if order.type is OrderType.LIMIT:
        return float(order.price or 0.0)
    return float(order.stop_price or order.price or 0.0)


@njit(cache=False, nogil=True)
def _match_resting_orders(
    order_types,
    sides,
    prices,
    stops,
    remaining,
    created_bars,
    candle_open,
    candle_high,
    candle_low,
    candle_close,
    candle_volume,
    bar_index,
    conservative,
    fill_on_touch,
    fill_gaps_at_open,
    participation,
    slippage_fraction,
    upward,
    downward,
    matched_indices,
    matched_prices,
    matched_qtys,
    liquidities,
    reasons,
):
    """Numba kernel mirroring ``resolve_fill`` and engine leg ordering."""
    count = order_types.size
    upward_count = 0
    downward_count = 0

    for index in range(count):
        if remaining[index] <= 0.0:
            continue
        if conservative != 0 and created_bars[index] >= bar_index:
            continue
        order_type = order_types[index]
        if order_type == 0:
            is_upward = sides[index] < 0
        elif order_type == 1 or order_type == 2:
            is_upward = sides[index] > 0
        else:
            continue

        key = prices[index] if order_type == 0 else stops[index]
        if is_upward:
            insert_at = upward_count
            while insert_at > 0:
                previous = upward[insert_at - 1]
                previous_key = prices[previous] if order_types[previous] == 0 else stops[previous]
                if previous_key <= key:
                    break
                upward[insert_at] = previous
                insert_at -= 1
            upward[insert_at] = index
            upward_count += 1
        else:
            insert_at = downward_count
            while insert_at > 0:
                previous = downward[insert_at - 1]
                previous_key = prices[previous] if order_types[previous] == 0 else stops[previous]
                if previous_key >= key:
                    break
                downward[insert_at] = previous
                insert_at -= 1
            downward[insert_at] = index
            downward_count += 1

    matched_count = 0
    down_bar = 1 if candle_close <= candle_open else 0

    for pass_index in range(2):
        use_upward = (pass_index == 0 and down_bar == 1) or (pass_index == 1 and down_bar == 0)
        if use_upward:
            selected = upward
            selected_count = upward_count
        else:
            selected = downward
            selected_count = downward_count

        for selected_index in range(selected_count):
            index = selected[selected_index]
            order_type = order_types[index]
            side = sides[index]
            filled = False
            fill_price = 0.0
            liquidity = 0
            reason = 0

            if order_type == 0:
                level = prices[index]
                if side > 0:
                    filled = candle_low <= level if fill_on_touch != 0 else candle_low < level
                    if filled and fill_gaps_at_open != 0 and candle_open < level:
                        fill_price = candle_open
                    else:
                        fill_price = level
                else:
                    filled = candle_high >= level if fill_on_touch != 0 else candle_high > level
                    if filled and fill_gaps_at_open != 0 and candle_open > level:
                        fill_price = candle_open
                    else:
                        fill_price = level
            elif order_type == 1 or order_type == 2:
                stop = stops[index]
                triggered = candle_high >= stop if side > 0 else candle_low <= stop
                if triggered:
                    if order_type == 1:
                        filled = True
                        reference = max(stop, candle_open) if side > 0 else min(stop, candle_open)
                        fill_price = (
                            reference * (1.0 + slippage_fraction)
                            if side > 0
                            else reference * (1.0 - slippage_fraction)
                        )
                        liquidity = 1
                        reason = 1
                    else:
                        level = prices[index] if not np.isnan(prices[index]) else stop
                        if side > 0:
                            filled = (
                                candle_low <= level if fill_on_touch != 0 else candle_low < level
                            )
                            if filled and fill_gaps_at_open != 0 and candle_open < level:
                                fill_price = candle_open
                            else:
                                fill_price = level
                        else:
                            filled = (
                                candle_high >= level if fill_on_touch != 0 else candle_high > level
                            )
                            if filled and fill_gaps_at_open != 0 and candle_open > level:
                                fill_price = candle_open
                            else:
                                fill_price = level
                        liquidity = 1
                        reason = 2

            if not filled:
                continue
            qty = remaining[index]
            if participation > 0.0 and candle_volume > 0.0:
                qty = min(qty, participation * candle_volume)
            if qty <= 0.0:
                continue
            matched_indices[matched_count] = index
            matched_prices[matched_count] = fill_price
            matched_qtys[matched_count] = qty
            liquidities[matched_count] = liquidity
            reasons[matched_count] = reason
            matched_count += 1

    return matched_count
