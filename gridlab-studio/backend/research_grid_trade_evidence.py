"""Ticket 58 grid and trade evidence, projected only from canonical engine records.

The module never reconstructs fills, cycles, fees, or disposal from candle
crossings, equity curves, or holdings.  Every dimension is either computed from
an exact canonical record or returned as an explicit unavailable dimension.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast

from gridlab.accounting.allocation import (
    AllocationProjection,
    FillRecord,
    ManagedOrderRecord,
)
from gridlab.core.events import (
    LiquidationEvent,
    OrderCancelledEvent,
    OrderFilledEvent,
    OrderPlacedEvent,
)
from gridlab.core.models import Candle

from backend.schemas import (
    GRID_TRADE_EVIDENCE_SCHEMA_VERSION,
    GRID_TRADE_SAMPLING_POLICY,
    GridLabEpochEvidence,
    GridLabTransitionPostureEvidence,
    GridTradeAccountingCheckpoint,
    GridTradeAdaptationState,
    GridTradeAmount,
    GridTradeBalance,
    GridTradeCandlePoint,
    GridTradeComputed,
    GridTradeCycle,
    GridTradeEpochRecord,
    GridTradeEvidenceSection,
    GridTradeExactBar,
    GridTradeExactSourceComputed,
    GridTradeFeeComputed,
    GridTradeFeeUnavailable,
    GridTradeFill,
    GridTradeIdentity,
    GridTradeInventoryCheckpoint,
    GridTradeObligation,
    GridTradeOrder,
    GridTradePerformanceLink,
    GridTradeReasonCode,
    GridTradeRung,
    GridTradeSafetyEvent,
    GridTradeSampling,
    GridTradeSectionUnavailable,
    GridTradeTerminalDisposal,
    GridTradeTransition,
    GridTradeUnavailable,
)

DEFAULT_GRID_TRADE_POINT_BUDGET = 2048
GRID_TRADE_EVENT_REFERENCE_BUDGET = 50_000
GRID_TRADE_SECTION_BYTE_BUDGET = 1 * 1024 * 1024
# Declared full-history cap for a one-minute, one-year result.
EXACT_SOURCE_BAR_BUDGET = 525_600
MAX_EXACT_BARS_PER_REQUEST = 4096
_QUANTITY_TOLERANCE = 1e-9
_DISPOSAL_FILL_REASONS = frozenset({"flatten", "liquidation"})


class GridTradeBudgetExceeded(ValueError):
    """Material event anchors cannot be retained inside the declared point budget."""


@dataclass(frozen=True, slots=True)
class GridTradeSourceEvidence:
    symbol: str
    base_asset: str
    quote_asset: str
    dataset_identity: str
    range_identity: str
    execution_identity: str
    candles: Sequence[Candle]
    equity: Sequence[float]
    events: Sequence[object]
    engine_fill_count: int
    final_base_holdings: Decimal
    final_base_holdings_status: str
    allocation_projection: AllocationProjection | None
    accounting_unavailable_reason: str | None
    epoch_records: Sequence[GridLabEpochEvidence] | None
    transition_records: Sequence[GridLabEpochEvidence] | None
    posture_evidence: GridLabTransitionPostureEvidence | None
    # A regime adaptation policy produced adaptation states and transitions.
    adaptation_policy_present: bool


def grid_trade_source_from_engine(
    result: Any,
    candles: Sequence[Candle],
    *,
    symbol: str,
    base_asset: str,
    quote_asset: str,
    dataset_identity: str,
    range_identity: str,
    execution_identity: str,
    epoch_records: Sequence[GridLabEpochEvidence] | None,
    transition_records: Sequence[GridLabEpochEvidence] | None,
    posture_evidence: GridLabTransitionPostureEvidence | None,
    adaptation_policy_present: bool = False,
) -> GridTradeSourceEvidence:
    """Adapt one canonical ``EngineResult`` without copying or deriving its facts."""
    projection = result.allocation_projection
    return GridTradeSourceEvidence(
        symbol=symbol,
        base_asset=base_asset,
        quote_asset=quote_asset,
        dataset_identity=dataset_identity,
        range_identity=range_identity,
        execution_identity=execution_identity,
        candles=candles,
        equity=result.equity,
        events=result.events,
        engine_fill_count=len(result.fills),
        final_base_holdings=result.final_base_holdings,
        final_base_holdings_status=result.end_of_run_base_holdings_status,
        allocation_projection=projection,
        accounting_unavailable_reason=None
        if projection is not None
        else result.paired_cycle_evidence_unavailable_reason,
        epoch_records=epoch_records,
        transition_records=transition_records,
        posture_evidence=posture_evidence,
        adaptation_policy_present=adaptation_policy_present,
    )


def plan_candle_segments(
    bar_count: int,
    anchor_bars: Iterable[int],
    point_budget: int,
) -> tuple[list[tuple[int, int]], int]:
    """Return ordered inclusive bar segments and the bucket size for non-event runs.

    Anchors, the first bar, and the last bar are always singleton exact segments.
    Only maximal runs of non-anchor bars are bucketed.  The smallest bucket size
    that keeps the segment count inside ``point_budget`` is chosen, so the plan is
    deterministic for identical inputs.
    """
    if bar_count <= 0:
        raise ValueError("candle sampling requires at least one source bar")
    if point_budget < 1:
        raise ValueError("candle point budget must be positive")
    if bar_count <= point_budget:
        return [(index, index) for index in range(bar_count)], 1

    anchors = sorted(
        {bar for bar in anchor_bars if 0 <= bar < bar_count} | {0, bar_count - 1}
    )
    fixed = len(anchors)
    if fixed > point_budget:
        raise GridTradeBudgetExceeded(
            f"{fixed} material event-bearing bars exceed the {point_budget}-point budget"
        )

    runs: list[tuple[int, int]] = []
    previous = -1
    for anchor in anchors:
        if anchor - previous > 1:
            runs.append((previous + 1, anchor - 1))
        previous = anchor
    if previous < bar_count - 1:
        runs.append((previous + 1, bar_count - 1))
    if fixed + len(runs) > point_budget:
        raise GridTradeBudgetExceeded(
            f"{fixed + len(runs)} minimum segments exceed the {point_budget}-point budget"
        )

    lengths = [end - start + 1 for start, end in runs]

    def segment_count(size: int) -> int:
        return fixed + sum(-(-length // size) for length in lengths)

    low, high = 1, max(lengths)
    while low < high:
        middle = (low + high) // 2
        if segment_count(middle) <= point_budget:
            high = middle
        else:
            low = middle + 1
    bucket = low

    segments = [(anchor, anchor) for anchor in anchors]
    for start, end in runs:
        cursor = start
        while cursor <= end:
            stop = min(end, cursor + bucket - 1)
            segments.append((cursor, stop))
            cursor = stop + 1
    segments.sort()
    return segments, bucket


def _text(value: float | Decimal | int) -> str:
    if isinstance(value, Decimal):
        rendered = format(value, "f")
    else:
        rendered = format(Decimal(repr(float(value))), "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _digest(*parts: object) -> str:
    payload = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _unavailable(
    reason: GridTradeReasonCode, detail: str, source_identity: str | None = None
) -> GridTradeUnavailable:
    return GridTradeUnavailable(
        reason_code=reason, detail=detail, source_identity=source_identity
    )


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _quantities_match(left: float, right: float) -> bool:
    return abs(left - right) <= _QUANTITY_TOLERANCE * max(1.0, abs(right))


def _computed(item_type: type[Any], **fields: Any) -> GridTradeComputed[Any]:
    """Build the parameterised computed dimension so discriminated unions validate it."""
    computed_type: Any = GridTradeComputed.__class_getitem__(item_type)
    return computed_type(**fields)


def build_grid_trade_evidence(
    source: GridTradeSourceEvidence,
    *,
    point_budget: int = DEFAULT_GRID_TRADE_POINT_BUDGET,
) -> GridTradeEvidenceSection | GridTradeSectionUnavailable:
    """Project one result's canonical records into the typed Ticket 58 section."""
    candles = list(source.candles)
    bar_count = len(candles)
    if bar_count == 0:
        return GridTradeSectionUnavailable(
            reason_code="run_incomplete_trace",
            detail="The canonical run recorded no source bars.",
        )
    if len(source.equity) != bar_count:
        return GridTradeSectionUnavailable(
            reason_code="source_identity_mismatch",
            detail="The equity series and source candles do not describe the same bars.",
        )

    epochs = list(source.epoch_records) if source.epoch_records is not None else None
    transitions = (
        list(source.transition_records)
        if source.transition_records is not None
        else None
    )
    posture = source.posture_evidence
    material_reference_count = (
        len(source.events)
        + len(epochs or ())
        + len(transitions or ())
        + len(posture.blocked_postures if posture is not None else ())
    )
    if material_reference_count > GRID_TRADE_EVENT_REFERENCE_BUDGET:
        return GridTradeSectionUnavailable(
            reason_code="event_budget_exceeded",
            detail=(
                f"{material_reference_count} canonical references exceed the "
                f"{GRID_TRADE_EVENT_REFERENCE_BUDGET}-reference evidence budget."
            ),
        )

    placed: dict[str, tuple[int, OrderPlacedEvent]] = {}
    cancelled: dict[str, tuple[int, OrderCancelledEvent]] = {}
    fill_events: list[tuple[int, OrderFilledEvent]] = []
    liquidations: list[tuple[int, LiquidationEvent]] = []
    for index, event in enumerate(source.events):
        if isinstance(event, OrderPlacedEvent):
            placed[event.order_id] = (index, event)
        elif isinstance(event, OrderCancelledEvent):
            cancelled[event.order_id] = (index, event)
        elif isinstance(event, OrderFilledEvent):
            fill_events.append((index, event))
        elif isinstance(event, LiquidationEvent):
            liquidations.append((index, event))

    trace_identity = _digest(
        source.dataset_identity,
        source.range_identity,
        source.execution_identity,
        bar_count,
        len(source.events),
        source.allocation_projection.replay_fingerprint
        if source.allocation_projection is not None
        else None,
    )

    def dimension_identity(name: str) -> str:
        return _digest(trace_identity, name)

    projection = source.allocation_projection
    accounting_reason = (
        source.accounting_unavailable_reason or "accounting_projection_unavailable"
    )
    managed: dict[str, ManagedOrderRecord] = (
        {record.order_id: record for record in projection.managed_orders}
        if projection is not None
        else {}
    )
    fill_ids_by_order: dict[str, list[str]] = defaultdict(list)
    for index, event in fill_events:
        fill_ids_by_order[event.fill.order_id].append(f"fill-event:{index}")

    fee_by_fill_event: dict[int, Any] = {}
    ledger_by_fill_event: dict[int, FillRecord] = {}
    fills_per_order: dict[str, list[tuple[int, OrderFilledEvent]]] = defaultdict(list)
    for index, event in fill_events:
        fills_per_order[event.fill.order_id].append((index, event))
    records_per_order: dict[str, list[FillRecord]] = defaultdict(list)
    if projection is not None:
        for record in projection.fills:
            records_per_order[record.order_id].append(record)
    for order_id, engine_fills in fills_per_order.items():
        records = records_per_order.get(order_id, [])
        counts_match = len(records) == len(engine_fills)
        for position, (index, event) in enumerate(engine_fills):
            if projection is None:
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="accounting_projection_unavailable",
                    detail=f"Fee identity requires the canonical allocation projection: {accounting_reason}.",
                )
                continue
            if not counts_match or not _quantities_match(
                float(records[position].base_quantity), event.fill.qty
            ):
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="fill_not_bound_to_allocation_projection",
                    detail="The engine fill could not be bound one-to-one to an allocation ledger entry.",
                )
                continue
            record = records[position]
            ledger_by_fill_event[index] = record
            if not _quantities_match(float(record.fee_quantity), event.fill.fee):
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="fee_source_mismatch",
                    detail="The allocation ledger fee disagrees with the canonical engine fill fee.",
                )
                continue
            if event.fill.fee_asset is None:
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="fee_asset_not_recorded_by_canonical_source",
                    detail=(
                        "The canonical fill records a fee amount without an asset, so the "
                        "allocation-ledger denomination is not presented as observed."
                    ),
                )
                continue
            if event.fill.fee_asset not in {source.quote_asset, source.base_asset}:
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="non_quote_fee_asset_not_supported_by_canonical_engine",
                    detail=(
                        "The canonical simulator has no declared funding or valuation for "
                        "this fee asset."
                    ),
                )
                continue
            if record.fee_asset != event.fill.fee_asset:
                fee_by_fill_event[index] = GridTradeFeeUnavailable(
                    reason_code="fee_source_mismatch",
                    detail=(
                        "The canonical fill fee asset disagrees with its allocation-ledger "
                        "fee asset."
                    ),
                )
                continue
            fee_by_fill_event[index] = GridTradeFeeComputed(
                asset=event.fill.fee_asset,
                amount=_text(event.fill.fee),
            )

    order_quantity = {
        order_id: float(event.qty) for order_id, (_, event) in placed.items()
    }
    cumulative: dict[str, float] = defaultdict(float)
    fills_dimension_items: list[GridTradeFill] = []
    fills_mismatch = len(fill_events) != source.engine_fill_count
    sequence_in_order: dict[str, int] = defaultdict(int)
    for index, event in fill_events:
        fill: Any = event.fill
        sequence_in_order[fill.order_id] += 1
        cumulative[fill.order_id] += fill.qty
        remaining = order_quantity.get(fill.order_id)
        if remaining is None:
            fill_kind: Literal["partial", "complete", "unknown"] = "unknown"
        elif cumulative[fill.order_id] >= remaining - _QUANTITY_TOLERANCE * max(
            1.0, remaining
        ):
            fill_kind = "complete"
        else:
            fill_kind = "partial"
        order_record = managed.get(fill.order_id)
        ledger = ledger_by_fill_event.get(index)
        fills_dimension_items.append(
            GridTradeFill(
                fill_event_id=f"fill-event:{index}",
                order_id=fill.order_id,
                sequence_in_order=sequence_in_order[fill.order_id],
                bar_index=event.bar_index,
                timestamp=event.timestamp,
                side=_enum_value(fill.side),
                price=_text(fill.price),
                base_quantity=_text(fill.qty),
                quote_quantity=_text(fill.price * fill.qty),
                fill_kind=fill_kind,
                reason=fill.reason,
                grid_plan_epoch_id=order_record.grid_plan_epoch_id
                if order_record
                else None,
                rung_id=order_record.rung_id if order_record else None,
                lot_id=order_record.lot_id if order_record else None,
                ledger_entry_id=ledger.fill_id if ledger else None,
                paired_obligation_id=order_record.paired_obligation_id
                if order_record
                else None,
                fee=fee_by_fill_event[index],
            )
        )
    if fills_mismatch:
        fills_dimension: Any = _unavailable(
            "source_identity_mismatch",
            "The engine fill-event count does not equal the canonical fill count.",
        )
    else:
        fills_dimension = _computed(
            GridTradeFill,
            source_identity=dimension_identity("fills"),
            items=fills_dimension_items,
        )

    orders_dimension: Any
    rungs_dimension: Any
    if projection is None:
        orders_dimension = _unavailable(
            "accounting_projection_unavailable",
            f"Managed order attribution is unavailable: {accounting_reason}.",
        )
        rungs_dimension = orders_dimension
    else:
        orders_items = []
        for order_id, (index, event) in placed.items():
            record = managed.get(order_id)
            cancel = cancelled.get(order_id)
            orders_items.append(
                GridTradeOrder(
                    order_id=order_id,
                    managed=record is not None,
                    grid_plan_epoch_id=record.grid_plan_epoch_id if record else None,
                    rung_id=record.rung_id if record else None,
                    paired_rung_id=record.paired_rung_id if record else None,
                    side=_enum_value(event.side),
                    price=_text(event.price),
                    quantity=_text(event.qty),
                    placed_event_id=f"placed-event:{index}",
                    placed_bar_index=event.bar_index,
                    placed_timestamp=event.timestamp,
                    final_state=_enum_value(record.state) if record else None,
                    cancelled_event_id=f"cancelled-event:{cancel[0]}"
                    if cancel
                    else None,
                    cancelled_bar_index=cancel[1].bar_index if cancel else None,
                    cancel_reason=cancel[1].reason if cancel else None,
                    fill_event_ids=fill_ids_by_order.get(order_id, []),
                    paired_obligation_id=record.paired_obligation_id
                    if record
                    else None,
                    lot_id=record.lot_id if record else None,
                )
            )
        orders_dimension = _computed(
            GridTradeOrder,
            source_identity=dimension_identity("orders"),
            items=orders_items,
        )

        rung_groups: dict[tuple[str, str], list[ManagedOrderRecord]] = defaultdict(list)
        for record in projection.managed_orders:
            rung_groups[(record.grid_plan_epoch_id, record.rung_id)].append(record)
        rung_items = []
        for (epoch_id, rung_id), records in sorted(rung_groups.items()):
            first = records[0]
            rung_items.append(
                GridTradeRung(
                    rung_id=rung_id,
                    grid_plan_epoch_id=epoch_id,
                    side=first.side,
                    paired_rung_id=first.paired_rung_id,
                    placed_prices=sorted(
                        {
                            _text(placed[item.order_id][1].price)
                            for item in records
                            if item.order_id in placed
                        }
                    ),
                    requested_base_quantities=sorted(
                        {_text(item.requested_base_quantity) for item in records}
                    ),
                    fixed_quote_principals=sorted(
                        {_text(item.fixed_quote_principal) for item in records}
                    ),
                    managed_order_ids=sorted(item.order_id for item in records),
                )
            )
        if projection.managed_orders:
            rungs_dimension = _computed(
                GridTradeRung,
                source_identity=dimension_identity("rungs"),
                items=rung_items,
            )
        else:
            rungs_dimension = _unavailable(
                "not_recorded_by_canonical_source",
                "No managed rung orders were recorded. Inspect any recorded plan "
                "prices separately from accepted orders.",
            )

    epochs_dimension: Any
    adaptation_states: Any
    transitions_dimension: Any
    if epochs is None:
        epochs_dimension = _unavailable(
            "run_incomplete_trace", "Grid plan epoch records are absent for this run."
        )
        adaptation_states = _unavailable(
            "run_incomplete_trace", "Adaptation states are absent for this run."
        )
        transitions_dimension = _unavailable(
            "run_incomplete_trace", "Adaptation transitions are absent for this run."
        )
    else:
        epochs_dimension = _computed(
            GridTradeEpochRecord,
            source_identity=dimension_identity("epochs"),
            items=[
                GridTradeEpochRecord(
                    epoch_record_id=f"epoch-record:{index}",
                    grid_plan_epoch_id=record.grid_plan_epoch_id,
                    planned_prices=[
                        _text(price)
                        for price in (record.validation_details or {}).get(
                            "planned_prices", ()
                        )
                    ],
                    epoch_index=record.epoch_index,
                    previous_epoch_index=record.previous_epoch_index,
                    status=record.status,
                    bar_index=record.bar_index,
                    timestamp=record.timestamp,
                    reason=record.reason,
                    lower=record.lower,
                    upper=record.upper,
                    levels=record.levels,
                )
                for index, record in enumerate(epochs)
                if record.grid_plan_epoch_id is not None
            ],
        )
        adaptation_states = _computed(
            GridTradeAdaptationState,
            source_identity=dimension_identity("adaptation_states"),
            items=[
                GridTradeAdaptationState(
                    epoch_record_id=f"epoch-record:{index}",
                    bar_index=record.bar_index,
                    timestamp=record.timestamp,
                    regime_state=record.regime_state,
                    confirmed_state=record.confirmed_state,
                    candidate_state=record.candidate_state,
                    decision_outcome=record.decision_outcome,
                    requested_action=record.requested_action,
                    status=record.status,
                )
                for index, record in enumerate(epochs)
            ],
        )
    if transitions is None:
        transitions_dimension = _unavailable(
            "run_incomplete_trace", "Adaptation transitions are absent for this run."
        )
    else:
        transitions_dimension = _computed(
            GridTradeTransition,
            source_identity=dimension_identity("adaptation_transitions"),
            items=[
                GridTradeTransition(
                    transition_id=f"transition-record:{index}",
                    bar_index=record.bar_index,
                    timestamp=record.timestamp,
                    from_epoch_index=record.transition_from_epoch_index,
                    to_epoch_index=record.activated_epoch_index,
                    decision_outcome=record.decision_outcome,
                    status=record.status,
                    reason=record.failure_reason
                    or record.validation_reason
                    or record.reason,
                    regime_state=record.regime_state,
                    validation_passed=record.validation_passed,
                )
                for index, record in enumerate(transitions)
            ],
        )

    if not source.adaptation_policy_present:
        adaptation_states = _unavailable(
            "not_recorded_by_canonical_source",
            "No regime adaptation policy ran for this run, so no adaptation states were recorded.",
        )
        transitions_dimension = _unavailable(
            "not_recorded_by_canonical_source",
            "No regime adaptation policy ran for this run, so no adaptation transitions were recorded.",
        )
    if projection is None:
        cycles_dimension: Any = _unavailable(
            "accounting_projection_unavailable",
            f"Paired cycles are unavailable: {accounting_reason}.",
        )
        obligations_dimension: Any = cycles_dimension
    else:
        obligations_by_id = {
            item.obligation_id: item for item in projection.pair_obligations
        }
        obligations_dimension = _computed(
            GridTradeObligation,
            source_identity=dimension_identity("obligations"),
            items=[
                GridTradeObligation(
                    obligation_id=item.obligation_id,
                    origin_order_id=item.origin_order_id,
                    origin_epoch_id=item.origin_epoch_id,
                    origin_rung_id=item.origin_rung_id,
                    paired_rung_id=item.paired_rung_id,
                    paired_order_id=item.paired_order_id,
                    lot_id=item.lot_id,
                    fixed_quote_principal=_text(item.fixed_quote_principal),
                    paired_base_quantity=_text(item.paired_base_quantity),
                    cumulative_net_base_quantity=_text(
                        item.cumulative_net_base_quantity
                    ),
                    cumulative_sold_base_quantity=_text(
                        item.cumulative_sold_base_quantity
                    ),
                    residual_base_quantity=_text(item.residual_base_quantity),
                    acquisition_quote_quantity=_text(item.acquisition_quote_quantity),
                    proceeds_quote_quantity=_text(item.proceeds_quote_quantity),
                    attributable_fees=[
                        GridTradeAmount(asset=asset, amount=_text(amount))
                        for asset, amount in item.attributable_fees
                    ],
                )
                for item in projection.pair_obligations
            ],
        )
        cycles_dimension = _computed(
            GridTradeCycle,
            source_identity=dimension_identity("cycles"),
            items=[
                GridTradeCycle(
                    cycle_id=cycle.cycle_id,
                    pair_obligation_id=cycle.pair_obligation_id,
                    origin_epoch_id=cycle.origin_epoch_id,
                    origin_order_id=obligations_by_id[
                        cycle.pair_obligation_id
                    ].origin_order_id
                    if cycle.pair_obligation_id in obligations_by_id
                    else None,
                    replacement_order_id=cycle.replacement_order_id,
                    lot_id=cycle.lot_id,
                    origin_fill_event_ids=fill_ids_by_order.get(
                        obligations_by_id[cycle.pair_obligation_id].origin_order_id, []
                    )
                    if cycle.pair_obligation_id in obligations_by_id
                    else [],
                    closing_fill_event_ids=fill_ids_by_order.get(
                        cycle.replacement_order_id, []
                    ),
                    acquisition_quote_quantity=_text(cycle.acquisition_quote_quantity),
                    proceeds_quote_quantity=_text(cycle.proceeds_quote_quantity),
                    realized_quote_result=_text(cycle.realized_quote_result),
                    fixed_quote_principal=_text(cycle.fixed_quote_principal),
                    attributable_fees=[
                        GridTradeAmount(asset=asset, amount=_text(amount))
                        for asset, amount in cycle.attributable_fees
                    ],
                )
                for cycle in projection.completed_cycles
            ],
        )

    triggering_ids = [
        f"fill-event:{index}"
        for index, event in fill_events
        if event.fill.reason in _DISPOSAL_FILL_REASONS
    ] + [f"liquidation-event:{index}" for index, _ in liquidations]
    terminal_disposal = _computed(
        GridTradeTerminalDisposal,
        source_identity=dimension_identity("terminal_disposal"),
        items=[
            GridTradeTerminalDisposal(
                status="triggered" if triggering_ids else "not_triggered",
                triggering_event_ids=triggering_ids,
                final_base_holdings=_text(source.final_base_holdings),
                final_base_holdings_status=source.final_base_holdings_status,
                residual_classifications=[
                    item.classification for item in projection.residuals
                ]
                if projection is not None
                else None,
            )
        ],
    )

    last_bar = candles[-1]
    if projection is None:
        inventory_dimension: Any = _unavailable(
            "accounting_projection_unavailable",
            f"Inventory checkpoints are unavailable: {accounting_reason}.",
        )
        accounting_dimension: Any = inventory_dimension
    else:
        inventory_dimension = _computed(
            GridTradeInventoryCheckpoint,
            source_identity=dimension_identity("inventory_checkpoints"),
            coverage="partial",
            detail="Only the terminal canonical balance checkpoint is recorded; per-bar balances are not.",
            items=[
                GridTradeInventoryCheckpoint(
                    checkpoint_id="terminal",
                    bar_index=bar_count - 1,
                    timestamp=last_bar.timestamp,
                    balances=[
                        GridTradeBalance(
                            native_asset=balance.native_asset,
                            account=_enum_value(balance.account),
                            quantity=_text(balance.quantity),
                        )
                        for balance in projection.balances
                    ],
                )
            ],
        )
        accounting_dimension = _computed(
            GridTradeAccountingCheckpoint,
            source_identity=dimension_identity("accounting_checkpoints"),
            coverage="partial",
            detail="Only the terminal canonical projection checkpoint is recorded; intermediate checkpoints are not.",
            items=[
                GridTradeAccountingCheckpoint(
                    checkpoint_id="terminal",
                    bar_index=bar_count - 1,
                    timestamp=last_bar.timestamp,
                    processing_position=projection.processing_position,
                    replay_fingerprint=projection.replay_fingerprint,
                )
            ],
        )

    safety_items: list[GridTradeSafetyEvent] = [
        GridTradeSafetyEvent(
            event_id=f"liquidation-event:{index}",
            kind="liquidation",
            bar_index=event.bar_index,
            timestamp=event.timestamp,
            reason="liquidation",
            source_reference=f"engine-event:{index}",
        )
        for index, event in liquidations
    ]
    safety_coverage: Literal["complete", "partial"] = "complete"
    safety_detail: str | None = None
    if posture is not None:
        safety_items.extend(
            GridTradeSafetyEvent(
                event_id=f"posture-interval:{interval.first_record_index}-{interval.last_record_index}",
                kind="blocked_exposure_interval",
                bar_index=interval.first_bar_index,
                last_bar_index=interval.last_bar_index,
                timestamp=interval.first_timestamp,
                reason=interval.effective_reason,
                source_reference=f"posture-evidence:{posture.evidence_id}",
            )
            for interval in posture.blocked_postures
        )
    else:
        safety_coverage = "partial"
        safety_detail = "Blocked-exposure intervals are absent because posture evidence is not recorded."
    if epochs is None:
        safety_coverage = "partial"
        safety_detail = (
            "Late-fill safety records are absent because the run trace is incomplete."
        )
    else:
        safety_items.extend(
            GridTradeSafetyEvent(
                event_id=f"late-fill-record:{index}",
                kind="late_fill_during_cancellation",
                bar_index=record.bar_index,
                timestamp=record.timestamp,
                reason=record.reason,
                source_reference=f"epoch-record:{index}",
            )
            for index, record in enumerate(epochs)
            if record.had_late_fill_during_cancellation
        )
    safety_dimension = _computed(
        GridTradeSafetyEvent,
        source_identity=dimension_identity("safety_events"),
        coverage=safety_coverage,
        detail=safety_detail,
        items=safety_items,
    )

    anchors: dict[int, list[str]] = defaultdict(list)

    def anchor(bar: int | None, event_id: str) -> None:
        if bar is not None and 0 <= bar < bar_count:
            anchors[bar].append(event_id)

    for index, event in placed.values():
        anchor(event.bar_index, f"placed-event:{index}")
    for index, event in cancelled.values():
        anchor(event.bar_index, f"cancelled-event:{index}")
    for index, event in fill_events:
        anchor(event.bar_index, f"fill-event:{index}")
    for index, event in liquidations:
        anchor(event.bar_index, f"liquidation-event:{index}")
    for index, record in enumerate(epochs or ()):
        anchor(record.bar_index, f"epoch-record:{index}")
    for index, record in enumerate(transitions or ()):
        anchor(record.bar_index, f"transition-record:{index}")
    if posture is not None:
        for interval in posture.blocked_postures:
            anchor(
                interval.first_bar_index,
                f"posture-interval:{interval.first_record_index}-{interval.last_record_index}",
            )
            anchor(
                interval.last_bar_index,
                f"posture-interval:{interval.first_record_index}-{interval.last_record_index}",
            )
    epoch_records = epochs or ()
    for index in (
        i
        for i, record in enumerate(epoch_records)
        if record.had_late_fill_during_cancellation
    ):
        anchor(epoch_records[index].bar_index, f"late-fill-record:{index}")
    for bar in list(anchors):
        anchors[bar] = list(dict.fromkeys(anchors[bar]))
    if bar_count <= EXACT_SOURCE_BAR_BUDGET:
        exact_bars = [
            GridTradeExactBar(
                bar_index=index,
                timestamp=candle.timestamp,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                volume=candle.volume,
                equity_at_end=float(source.equity[index]),
                event_anchor_ids=list(anchors.get(index, [])),
            )
            for index, candle in enumerate(candles)
        ]
        exact_source: Any = GridTradeExactSourceComputed(
            bar_count=bar_count,
            max_bars_per_request=MAX_EXACT_BARS_PER_REQUEST,
        )
    else:
        exact_bars = []
        exact_source = _unavailable(
            "exact_source_budget_exceeded",
            f"{bar_count} source bars exceed the {EXACT_SOURCE_BAR_BUDGET}-bar exact-source "
            "budget, so aggregate points cannot be expanded to exact bars.",
        )

    try:
        segments, bucket = plan_candle_segments(bar_count, anchors.keys(), point_budget)
    except GridTradeBudgetExceeded as exc:
        return GridTradeSectionUnavailable(
            reason_code="event_budget_exceeded", detail=str(exc)
        )

    points: list[GridTradeCandlePoint] = []
    for start, end in segments:
        if start == end:
            source_candle = candles[start]
            points.append(
                GridTradeCandlePoint(
                    point_id=f"bar:{start}",
                    kind="exact",
                    start_bar_index=start,
                    end_bar_index=start,
                    bar_count=1,
                    start_timestamp=source_candle.timestamp,
                    end_timestamp=source_candle.timestamp,
                    open=source_candle.open,
                    high=source_candle.high,
                    low=source_candle.low,
                    close=source_candle.close,
                    volume=source_candle.volume,
                    equity_at_end=float(source.equity[start]),
                    event_anchor_ids=anchors.get(start, []),
                )
            )
            continue
        window = candles[start : end + 1]
        points.append(
            GridTradeCandlePoint(
                point_id=f"aggregate:{start}-{end}",
                kind="aggregate",
                start_bar_index=start,
                end_bar_index=end,
                bar_count=end - start + 1,
                start_timestamp=window[0].timestamp,
                end_timestamp=window[-1].timestamp,
                open=window[0].open,
                high=max(candle.high for candle in window),
                low=min(candle.low for candle in window),
                close=window[-1].close,
                volume=sum(candle.volume for candle in window),
                equity_at_end=float(source.equity[end]),
            )
        )
    exact_count = sum(1 for point in points if point.kind == "exact")
    candles_dimension = _computed(
        GridTradeCandlePoint,
        source_identity=dimension_identity("candles"),
        detail=(
            f"Returned {len(points)} points from {bar_count} source bars; "
            f"{len(points) - exact_count} aggregate points are not exact candles."
        ),
        items=points,
    )
    sampling = GridTradeSampling(
        policy=cast(
            Literal["event-anchored-ohlcv-buckets/v1"],
            GRID_TRADE_SAMPLING_POLICY,
        ),
        point_budget=point_budget,
        source_bar_count=bar_count,
        retained_point_count=len(points),
        exact_point_count=exact_count,
        aggregate_point_count=len(points) - exact_count,
        event_anchor_bar_count=len(anchors),
        bucket_size_bars=bucket,
        aggregation=(
            "Event-bearing bars and the first and last bars are exact. Each non-event run is "
            "split into contiguous buckets of bucket_size_bars; a bucket keeps the first open, "
            "maximum high, minimum low, last close, summed volume, and source start/end."
        ),
    )

    performance_dimension = _computed(
        GridTradePerformanceLink,
        source_identity=dimension_identity("performance"),
        items=[
            GridTradePerformanceLink(
                linked_section="performance",
                series_channel="equity_at_end",
                bar_count=bar_count,
                final_equity=_text(source.equity[-1]),
            )
        ],
    )

    identity = GridTradeIdentity(
        symbol=source.symbol,
        base_asset=source.base_asset,
        quote_asset=source.quote_asset,
        dataset_identity=source.dataset_identity,
        range_identity=source.range_identity,
        execution_identity=source.execution_identity,
        admitted_start=candles[0].timestamp,
        admitted_end=last_bar.timestamp,
        source_trace_identity=trace_identity,
    )
    section = GridTradeEvidenceSection(
        schema_version=cast(
            Literal["grid-trade-evidence/v1"], GRID_TRADE_EVIDENCE_SCHEMA_VERSION
        ),
        identity=identity,
        sampling=sampling,
        candles=candles_dimension,
        epochs=epochs_dimension,
        rungs=rungs_dimension,
        orders=orders_dimension,
        fills=fills_dimension,
        cycles=cycles_dimension,
        obligations=obligations_dimension,
        terminal_disposal=terminal_disposal,
        inventory_checkpoints=inventory_dimension,
        accounting_checkpoints=accounting_dimension,
        adaptation_states=adaptation_states,
        adaptation_transitions=transitions_dimension,
        safety_events=safety_dimension,
        performance=performance_dimension,
        exact_source=exact_source,
        exact_bars=exact_bars,
    )
    # Exact bars are bounded by EXACT_SOURCE_BAR_BUDGET; the serialization budget governs the rest.
    serialized_bytes = len(
        section.model_copy(update={"exact_bars": []}).model_dump_json().encode("utf-8")
    )
    if serialized_bytes > GRID_TRADE_SECTION_BYTE_BUDGET:
        return GridTradeSectionUnavailable(
            reason_code="serialization_budget_exceeded",
            detail=(
                f"The typed trace is {serialized_bytes} bytes, above the "
                f"{GRID_TRADE_SECTION_BYTE_BUDGET}-byte section budget."
            ),
        )
    return section


def exact_bar_slice(
    stored: Sequence[Mapping[str, Any]], start_bar_index: int, end_bar_index: int
) -> list[GridTradeExactBar]:
    """Validate and return one inclusive exact bar range from stored bars.

    Only the requested slice is validated into models, so a large stored partition is
    never fully materialised for a small request.  A gap or misnumbered bar raises.
    """
    if start_bar_index < 0 or end_bar_index < start_bar_index:
        raise ValueError("the exact bar range must be non-negative and ordered")
    if end_bar_index - start_bar_index + 1 > MAX_EXACT_BARS_PER_REQUEST:
        raise ValueError(
            f"the exact bar range exceeds the {MAX_EXACT_BARS_PER_REQUEST}-bar request budget"
        )
    selected = list(stored[start_bar_index : end_bar_index + 1])
    if len(selected) != end_bar_index - start_bar_index + 1 or any(
        item.get("bar_index") != start_bar_index + offset
        for offset, item in enumerate(selected)
    ):
        raise ValueError(
            "the stored exact bars are not contiguous at the requested range"
        )
    return [GridTradeExactBar.model_validate(item) for item in selected]


def legacy_grid_trade_unavailable() -> GridTradeSectionUnavailable:
    """The explicit section payload for artifacts written before the Ticket 58 trace."""
    return GridTradeSectionUnavailable(
        reason_code="legacy_artifact_without_grid_trade_trace",
        detail=(
            "This immutable artifact predates the canonical grid and trade trace. Its "
            "fills, orders, and cycles are not reconstructed from other sections."
        ),
    )
