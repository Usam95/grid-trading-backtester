"""Conservative deterministic replay over official individual-trade evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Mapping, Sequence

from gridlab.data.binance_high_frequency import IndividualTrade


def _decimal(value: object, field: str, *, zero_allowed: bool = True) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a source-exact decimal") from exc
    minimum_ok = result >= 0 if zero_allowed else result > 0
    if not result.is_finite() or not minimum_ok:
        raise ValueError(f"{field} is outside its accepted range")
    return result


def _signed_decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a source-exact decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


def _utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _identity(schema: str, value: object) -> str:
    raw = json.dumps(
        {"schema": schema, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


@dataclass(frozen=True, slots=True)
class EventReplayPolicy:
    schema: str
    participation: Decimal
    queue_ahead: Decimal
    strict_trade_through: bool = True

    @classmethod
    def create(cls, *, participation: object, queue_ahead: object) -> EventReplayPolicy:
        return cls(
            schema="promotion-fill-policy/v1",
            participation=_decimal(participation, "participation", zero_allowed=False),
            queue_ahead=_decimal(queue_ahead, "queue ahead"),
        )

    def __post_init__(self) -> None:
        if self.schema != "promotion-fill-policy/v1":
            raise ValueError("unsupported event replay policy")
        if not Decimal("0") < self.participation <= Decimal("0.05"):
            raise ValueError("promotion participation cannot exceed 5%")
        if self.queue_ahead < 0:
            raise ValueError("queue ahead cannot be negative")
        if not self.strict_trade_through:
            raise ValueError("promotion replay requires strict trade-through")


@dataclass(frozen=True, slots=True)
class RestingLimitOrder:
    order_id: str
    side: str
    limit_price: Decimal
    quantity: Decimal
    acknowledged_at: datetime
    acknowledgement_sequence: int = 0

    @classmethod
    def create(
        cls,
        order_id: str,
        side: str,
        limit_price: object,
        quantity: object,
        *,
        acknowledged_at: datetime,
        acknowledgement_sequence: int = 0,
    ) -> RestingLimitOrder:
        return cls(
            order_id=order_id,
            side=side,
            limit_price=_decimal(limit_price, "limit price", zero_allowed=False),
            quantity=_decimal(quantity, "quantity", zero_allowed=False),
            acknowledged_at=_utc(acknowledged_at, "acknowledged_at"),
            acknowledgement_sequence=acknowledgement_sequence,
        )

    def __post_init__(self) -> None:
        if not self.order_id:
            raise ValueError("order id is required")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("order side must be BUY or SELL")
        if self.limit_price <= 0 or self.quantity <= 0:
            raise ValueError("order price and quantity must be positive")
        object.__setattr__(self, "acknowledged_at", _utc(self.acknowledged_at, "acknowledged_at"))
        if self.acknowledgement_sequence < 0:
            raise ValueError("acknowledgement sequence must be non-negative")


@dataclass(frozen=True, slots=True)
class ReplayedOrder:
    order_id: str
    cumulative_filled: Decimal
    remaining: Decimal
    queue_remaining: Decimal
    partial_fill_count: int


@dataclass(frozen=True, slots=True)
class TradeReplayEvidence:
    trade_id: int
    classification: str
    eligible_volume: Decimal
    consumed_volume: Decimal
    filled_volume: Decimal


@dataclass(frozen=True, slots=True)
class EventReplayResult:
    replay_id: str
    closed_at: datetime
    orders: Mapping[str, ReplayedOrder]
    trade_evidence: tuple[TradeReplayEvidence, ...]
    consumed_trade_volume: Mapping[int, Decimal]
    excluded_trade_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class DevelopmentFidelityReport:
    report_id: str
    minute_dataset_id: str
    event_dataset_id: str
    differences: Mapping[str, Decimal]
    development_only: bool = True
    holdout_exposed: bool = False


def _trade_through(order: RestingLimitOrder, trade: IndividualTrade) -> bool:
    if order.side == "BUY":
        return trade.price < order.limit_price
    return trade.price > order.limit_price


def _maker_side_matches(order: RestingLimitOrder, trade: IndividualTrade) -> bool:
    return trade.buyer_is_maker if order.side == "BUY" else not trade.buyer_is_maker


def replay_individual_trades(
    orders: Sequence[RestingLimitOrder],
    trades: Sequence[IndividualTrade],
    policy: EventReplayPolicy,
    *,
    closed_at: datetime,
) -> EventReplayResult:
    """Replay one closed observation without reusing any admitted trade volume."""
    boundary = _utc(closed_at, "closed_at")
    order_ids = [order.order_id for order in orders]
    if len(set(order_ids)) != len(order_ids):
        raise ValueError("event replay order ids must be unique")
    ordered_orders = sorted(
        orders,
        key=lambda order: (
            order.acknowledged_at,
            order.acknowledgement_sequence,
            order.order_id,
        ),
    )
    included = sorted(
        (trade for trade in trades if trade.event_time <= boundary),
        key=lambda trade: (trade.event_time, trade.trade_id, trade.source_row),
    )
    excluded = tuple(
        trade.trade_id
        for trade in sorted(trades, key=lambda item: (item.event_time, item.trade_id))
        if trade.event_time > boundary
    )
    cumulative = {order.order_id: Decimal("0") for order in ordered_orders}
    queue = {order.order_id: policy.queue_ahead for order in ordered_orders}
    partials = {order.order_id: 0 for order in ordered_orders}
    evidence: list[TradeReplayEvidence] = []
    consumed_by_trade: dict[int, Decimal] = {}

    for trade in included:
        available = trade.quantity * policy.participation
        initial_available = available
        filled = Decimal("0")
        classification = "NO_ELIGIBLE_ORDER"
        for order in ordered_orders:
            if cumulative[order.order_id] >= order.quantity:
                continue
            if trade.event_time <= order.acknowledged_at:
                if classification == "NO_ELIGIBLE_ORDER":
                    classification = "NOT_ACKNOWLEDGED_RESTING"
                continue
            if trade.price == order.limit_price:
                if classification in {"NO_ELIGIBLE_ORDER", "NOT_ACKNOWLEDGED_RESTING"}:
                    classification = "AT_PRICE_NO_QUEUE_PROOF"
                continue
            if not _trade_through(order, trade):
                if classification in {"NO_ELIGIBLE_ORDER", "NOT_ACKNOWLEDGED_RESTING"}:
                    classification = "NO_TRADE_THROUGH"
                continue
            if not _maker_side_matches(order, trade):
                if classification in {
                    "NO_ELIGIBLE_ORDER",
                    "NOT_ACKNOWLEDGED_RESTING",
                    "NO_TRADE_THROUGH",
                }:
                    classification = "MAKER_SIDE_MISMATCH"
                continue
            if available <= 0:
                classification = "PARTICIPATION_EXHAUSTED"
                break
            if queue[order.order_id] > 0:
                queue_consumed = min(queue[order.order_id], available)
                queue[order.order_id] -= queue_consumed
                available -= queue_consumed
                classification = "QUEUE_AHEAD"
            if available <= 0:
                break
            remaining = order.quantity - cumulative[order.order_id]
            fill = min(remaining, available)
            cumulative[order.order_id] += fill
            available -= fill
            filled += fill
            partials[order.order_id] += 1
            classification = (
                "FILLED" if cumulative[order.order_id] == order.quantity else "PARTIAL_FILL"
            )
        consumed = initial_available - available
        consumed_by_trade[trade.trade_id] = consumed
        evidence.append(
            TradeReplayEvidence(
                trade_id=trade.trade_id,
                classification=classification,
                eligible_volume=initial_available,
                consumed_volume=consumed,
                filled_volume=filled,
            )
        )

    states = {
        order.order_id: ReplayedOrder(
            order_id=order.order_id,
            cumulative_filled=cumulative[order.order_id],
            remaining=order.quantity - cumulative[order.order_id],
            queue_remaining=queue[order.order_id],
            partial_fill_count=partials[order.order_id],
        )
        for order in ordered_orders
    }
    payload = {
        "closed_at": boundary,
        "policy": policy,
        "orders": ordered_orders,
        "trades": included,
        "states": states,
        "excluded_trade_ids": excluded,
    }
    return EventReplayResult(
        replay_id=_identity("individual-trade-replay/v1", payload),
        closed_at=boundary,
        orders=MappingProxyType(states),
        trade_evidence=tuple(evidence),
        consumed_trade_volume=MappingProxyType(consumed_by_trade),
        excluded_trade_ids=excluded,
    )


def compare_development_fidelity(
    *,
    minute: Mapping[str, object],
    event: Mapping[str, object],
    minute_dataset_id: str,
    event_dataset_id: str,
) -> DevelopmentFidelityReport:
    """Explain minute/event differences without opening promotion holdout data."""
    dimensions = (
        "return",
        "max_drawdown",
        "fills",
        "cycles",
        "ending_inventory",
        "cost",
        "decisions",
    )
    missing = [name for name in dimensions if name not in minute or name not in event]
    if missing:
        raise ValueError(f"fidelity report is missing dimensions: {missing}")
    differences = {
        name: _signed_decimal(event[name], f"event {name}")
        - _signed_decimal(minute[name], f"minute {name}")
        for name in dimensions
    }
    payload = {
        "minute_dataset_id": minute_dataset_id,
        "event_dataset_id": event_dataset_id,
        "minute": dict(minute),
        "event": dict(event),
        "differences": differences,
        "development_only": True,
        "holdout_exposed": False,
    }
    return DevelopmentFidelityReport(
        report_id=_identity("development-fidelity-report/v1", payload),
        minute_dataset_id=minute_dataset_id,
        event_dataset_id=event_dataset_id,
        differences=MappingProxyType(differences),
    )
