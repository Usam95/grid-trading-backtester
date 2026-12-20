"""Strategy -> engine commands (the command pattern).

A strategy never mutates account or order state directly. Instead, on each bar
it returns a list of `EngineAction` objects that the engine validates and
applies. This keeps the engine the single authority over money and order state,
and keeps strategies pure and testable.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from math import isfinite
from typing import Optional

from gridlab.core.enums import Side, OrderType, TimeInForce


@dataclass(frozen=True, slots=True)
class GridOrderIntent:
    """Strategy-declared grid provenance before the venue assigns an order id."""

    grid_plan_epoch_id: str
    rung_id: str
    paired_rung_id: str
    paired_price: float
    role: str
    origin_order_id: str | None = None
    fixed_quote_principal: Decimal | None = None
    strategy_intent_id: str | None = None

    def __post_init__(self) -> None:
        if not self.grid_plan_epoch_id or not self.rung_id or not self.paired_rung_id:
            raise ValueError("grid order intent requires epoch and rung identities")
        if (
            isinstance(self.paired_price, bool)
            or not isfinite(self.paired_price)
            or self.paired_price <= 0
        ):
            raise ValueError("grid order intent paired price must be positive")
        if self.role not in {"origin_buy", "paired_sell", "seeded_sell"}:
            raise ValueError("unsupported grid order intent role")
        if self.role == "paired_sell" and not self.origin_order_id:
            raise ValueError("paired sell intent requires its origin order identity")
        if (self.fixed_quote_principal is None) != (self.strategy_intent_id is None):
            raise ValueError(
                "exact grid intent requires both principal and strategy intent identity"
            )
        if self.fixed_quote_principal is not None:
            if not isinstance(self.fixed_quote_principal, Decimal):
                raise TypeError("exact fixed quote principal must be Decimal")
            if not self.fixed_quote_principal.is_finite() or self.fixed_quote_principal <= 0:
                raise ValueError("exact fixed quote principal must be positive and finite")
            if not self.strategy_intent_id:
                raise ValueError("exact grid intent requires strategy intent identity")


@dataclass(frozen=True, slots=True)
class ReplacementSuppressionIntent:
    """Strategy's explicit, causal refusal to issue a cycle replacement BUY."""

    causal_order_id: str
    grid_plan_epoch_id: str
    policy_decision_id: str
    policy_id: str
    reason: str
    observed_state: str
    classifier_version: str
    policy_config_id: str
    snapshot_identity: str
    bar_index: int

    def __post_init__(self) -> None:
        if not all(
            (
                self.causal_order_id,
                self.grid_plan_epoch_id,
                self.policy_decision_id,
                self.policy_id,
                self.reason,
                self.observed_state,
                self.classifier_version,
                self.policy_config_id,
                self.snapshot_identity,
            )
        ):
            raise ValueError(
                "replacement suppression intent requires complete policy and fill identity"
            )
        if self.bar_index < 0:
            raise ValueError("replacement suppression bar index must be non-negative")


class ActionType(str, Enum):
    PLACE_ORDER = "PLACE_ORDER"
    CANCEL_ORDER = "CANCEL_ORDER"
    CANCEL_ALL = "CANCEL_ALL"
    FLATTEN = "FLATTEN"  # market-close the whole position
    SUPPRESS_REPLACEMENT = "SUPPRESS_REPLACEMENT"


@dataclass(slots=True)
class EngineAction:
    """A single command from a strategy to the engine.

    Validation happens in __post_init__ so malformed actions fail fast at the
    point of creation rather than deep inside the engine loop.
    """

    type: ActionType

    # PLACE_ORDER fields
    side: Optional[Side] = None
    order_type: OrderType = OrderType.LIMIT
    price: Optional[float] = None
    stop_price: Optional[float] = None
    qty: Optional[float] = None
    tif: TimeInForce = TimeInForce.GTC
    reduce_only: bool = False
    client_tag: Optional[str] = None
    grid_intent: GridOrderIntent | None = None
    replacement_suppression: ReplacementSuppressionIntent | None = None

    # CANCEL_ORDER field
    order_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.type is ActionType.PLACE_ORDER:
            if self.side is None:
                raise ValueError("PLACE_ORDER requires a side")
            if self.qty is None or self.qty <= 0:
                raise ValueError(f"PLACE_ORDER requires qty > 0, got {self.qty!r}")
            if self.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and self.price is None:
                raise ValueError(f"{self.order_type} requires a limit price")
            if (
                self.order_type in (OrderType.STOP, OrderType.STOP_LIMIT)
                and self.stop_price is None
            ):
                raise ValueError(f"{self.order_type} requires a stop_price")
        elif self.type is ActionType.CANCEL_ORDER:
            if self.order_id is None:
                raise ValueError("CANCEL_ORDER requires an order_id")
        elif self.type is ActionType.SUPPRESS_REPLACEMENT:
            if self.replacement_suppression is None:
                raise ValueError("SUPPRESS_REPLACEMENT requires explicit policy evidence")

    # ---- ergonomic constructors -------------------------------------------

    @classmethod
    def place_limit(
        cls,
        side: Side,
        price: float,
        qty: float,
        *,
        reduce_only: bool = False,
        client_tag: str | None = None,
        grid_intent: GridOrderIntent | None = None,
        tif: TimeInForce = TimeInForce.GTC,
    ) -> "EngineAction":
        return cls(
            ActionType.PLACE_ORDER,
            side=side,
            order_type=OrderType.LIMIT,
            price=price,
            qty=qty,
            reduce_only=reduce_only,
            client_tag=client_tag,
            grid_intent=grid_intent,
            tif=tif,
        )

    @classmethod
    def place_market(
        cls, side: Side, qty: float, *, reduce_only: bool = False, client_tag: str | None = None
    ) -> "EngineAction":
        return cls(
            ActionType.PLACE_ORDER,
            side=side,
            order_type=OrderType.MARKET,
            qty=qty,
            reduce_only=reduce_only,
            client_tag=client_tag,
            tif=TimeInForce.IOC,
        )

    @classmethod
    def place_stop(
        cls,
        side: Side,
        stop_price: float,
        qty: float,
        *,
        reduce_only: bool = True,
        client_tag: str | None = None,
    ) -> "EngineAction":
        return cls(
            ActionType.PLACE_ORDER,
            side=side,
            order_type=OrderType.STOP,
            stop_price=stop_price,
            qty=qty,
            reduce_only=reduce_only,
            client_tag=client_tag,
            tif=TimeInForce.GTC,
        )

    @classmethod
    def cancel(cls, order_id: str) -> "EngineAction":
        return cls(ActionType.CANCEL_ORDER, order_id=order_id)

    @classmethod
    def cancel_all(cls) -> "EngineAction":
        return cls(ActionType.CANCEL_ALL)

    @classmethod
    def flatten(cls, client_tag: str | None = None) -> "EngineAction":
        return cls(ActionType.FLATTEN, client_tag=client_tag)

    @classmethod
    def suppress_replacement(cls, intent: ReplacementSuppressionIntent) -> "EngineAction":
        return cls(ActionType.SUPPRESS_REPLACEMENT, replacement_suppression=intent)
