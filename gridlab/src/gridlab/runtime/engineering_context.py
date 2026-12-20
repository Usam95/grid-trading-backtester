from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final, Literal

from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal


_CONTEXT_SCHEMA: Final = "engineering-paper-run-context/v1"
_ORDER_INTENT_SCHEMA: Final = "engineering-paper-canonical-online-order-intent/v1"


def _require_text(field_name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field_name} is required")


def _require_content_identity(field_name: str, value: str) -> None:
    _require_text(field_name, value)
    if not value.startswith("sha256:"):
        raise ValueError(f"{field_name} must be a content identity")


def _require_exact_decimal(
    field_name: str,
    value: ExactDecimal,
    *,
    kind: str,
    positive: bool = False,
) -> None:
    if not isinstance(value, ExactDecimal):
        raise TypeError(f"{field_name} must be an ExactDecimal")
    if value.kind != kind:
        raise ValueError(f"{field_name} must use {kind}")
    if positive and value.decimal <= 0:
        raise ValueError(f"{field_name} must be positive")
    if not positive and value.decimal < 0:
        raise ValueError(f"{field_name} must be non-negative")


def _payload_fields(
    payload: dict[str, Any],
    *,
    schema: str,
    fields: frozenset[str],
) -> None:
    if not isinstance(payload, dict):
        raise TypeError("serialized runtime context must be an object")
    keys = frozenset(payload)
    if keys not in {fields, fields | {"identity"}}:
        raise ValueError("serialized runtime context fields are incomplete or unsupported")
    if payload.get("schema") != schema:
        raise ValueError("unsupported runtime context schema")


def _payload_decimal(payload: dict[str, Any], field_name: str) -> ExactDecimal:
    value = payload[field_name]
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an exact decimal payload")
    return ExactDecimal.from_payload(value)


@dataclass(frozen=True, slots=True)
class EngineeringPaperRunContext:
    run_id: str
    profile_identity: str
    strategy_configuration_identity: str
    symbol: str
    base_asset: str
    quote_asset: str
    allocation_id: str
    allocation_source_identity: str
    base_allocation_commitment: ExactDecimal
    quote_allocation_commitment: ExactDecimal
    initial_base_holdings: ExactDecimal
    initial_quote_holdings: ExactDecimal
    schema_version: Literal["engineering-paper-run-context/v1"] = field(
        default=_CONTEXT_SCHEMA,
        init=False,
    )
    profile_kind: Literal["ENGINEERING_PAPER"] = field(
        default="ENGINEERING_PAPER",
        init=False,
    )
    evidence_authority: Literal["NON_QUALIFYING"] = field(
        default="NON_QUALIFYING",
        init=False,
    )

    def __post_init__(self) -> None:
        for field_name in (
            "run_id",
            "profile_identity",
            "strategy_configuration_identity",
            "allocation_id",
            "allocation_source_identity",
        ):
            _require_content_identity(field_name, getattr(self, field_name))
        for field_name in (
            "symbol",
            "base_asset",
            "quote_asset",
        ):
            _require_text(field_name, getattr(self, field_name))
        if self.base_asset == self.quote_asset:
            raise ValueError("base and quote assets must differ")

        exact_fields = (
            ("base_allocation_commitment", self.base_allocation_commitment, "base_quantity"),
            ("quote_allocation_commitment", self.quote_allocation_commitment, "quote_quantity"),
            ("initial_base_holdings", self.initial_base_holdings, "base_quantity"),
            ("initial_quote_holdings", self.initial_quote_holdings, "quote_quantity"),
        )
        for field_name, value, kind in exact_fields:
            _require_exact_decimal(field_name, value, kind=kind)
        if (
            self.base_allocation_commitment.decimal == 0
            and self.quote_allocation_commitment.decimal == 0
        ):
            raise ValueError("at least one native-asset allocation commitment is required")
        if self.initial_base_holdings.decimal > self.base_allocation_commitment.decimal:
            raise ValueError("initial base holdings exceed the allocation commitment")
        if self.initial_quote_holdings.decimal > self.quote_allocation_commitment.decimal:
            raise ValueError("initial quote holdings exceed the allocation commitment")

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": self.schema_version,
            "profile_kind": self.profile_kind,
            "evidence_authority": self.evidence_authority,
            "run_id": self.run_id,
            "profile_identity": self.profile_identity,
            "strategy_configuration_identity": self.strategy_configuration_identity,
            "symbol": self.symbol,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "allocation_id": self.allocation_id,
            "allocation_source_identity": self.allocation_source_identity,
            "base_allocation_commitment": self.base_allocation_commitment.to_payload(),
            "quote_allocation_commitment": self.quote_allocation_commitment.to_payload(),
            "initial_base_holdings": self.initial_base_holdings.to_payload(),
            "initial_quote_holdings": self.initial_quote_holdings.to_payload(),
        }

    @property
    def identity(self) -> str:
        return content_identity(self.schema_version, self.to_payload())

    def evidence_metadata(self) -> dict[str, Any]:
        payload = self.to_payload()
        payload["identity"] = content_identity(self.schema_version, payload)
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> EngineeringPaperRunContext:
        fields = frozenset(
            {
                "schema",
                "profile_kind",
                "evidence_authority",
                "run_id",
                "profile_identity",
                "strategy_configuration_identity",
                "symbol",
                "base_asset",
                "quote_asset",
                "allocation_id",
                "allocation_source_identity",
                "base_allocation_commitment",
                "quote_allocation_commitment",
                "initial_base_holdings",
                "initial_quote_holdings",
            }
        )
        _payload_fields(payload, schema=_CONTEXT_SCHEMA, fields=fields)
        if (
            payload["profile_kind"] != "ENGINEERING_PAPER"
            or payload["evidence_authority"] != "NON_QUALIFYING"
        ):
            raise ValueError("Engineering Paper context authority is immutable")
        context = cls(
            run_id=payload["run_id"],
            profile_identity=payload["profile_identity"],
            strategy_configuration_identity=payload["strategy_configuration_identity"],
            symbol=payload["symbol"],
            base_asset=payload["base_asset"],
            quote_asset=payload["quote_asset"],
            allocation_id=payload["allocation_id"],
            allocation_source_identity=payload["allocation_source_identity"],
            base_allocation_commitment=_payload_decimal(
                payload,
                "base_allocation_commitment",
            ),
            quote_allocation_commitment=_payload_decimal(
                payload,
                "quote_allocation_commitment",
            ),
            initial_base_holdings=_payload_decimal(payload, "initial_base_holdings"),
            initial_quote_holdings=_payload_decimal(payload, "initial_quote_holdings"),
        )
        if "identity" in payload and payload["identity"] != context.identity:
            raise ValueError("Engineering Paper run context identity does not match its payload")
        return context


@dataclass(frozen=True, slots=True)
class CanonicalOnlineOrderIntentV1:
    run_context: EngineeringPaperRunContext
    grid_plan_epoch_id: str
    rung_id: str
    paired_rung_id: str
    managed_order_id: str
    role: Literal["origin_buy", "seeded_sell", "paired_sell"]
    side: Literal["BUY", "SELL"]
    base_quantity: ExactDecimal
    limit_price: ExactDecimal
    fixed_quote_principal: ExactDecimal
    venue_quantity_step: ExactDecimal
    causation_id: str
    correlation_id: str
    origin_order_id: str | None = None
    inventory_lot_id: str | None = None
    paired_obligation_id: str | None = None
    paired_cycle_id: str | None = None
    schema_version: Literal["engineering-paper-canonical-online-order-intent/v1"] = field(
        default=_ORDER_INTENT_SCHEMA, init=False
    )
    profile_kind: Literal["ENGINEERING_PAPER"] = field(
        default="ENGINEERING_PAPER",
        init=False,
    )
    evidence_authority: Literal["NON_QUALIFYING"] = field(
        default="NON_QUALIFYING",
        init=False,
    )

    def __post_init__(self) -> None:
        if not isinstance(self.run_context, EngineeringPaperRunContext):
            raise TypeError("canonical online order intent requires a run context")
        _require_content_identity("grid_plan_epoch_id", self.grid_plan_epoch_id)
        _require_text("rung_id", self.rung_id)
        _require_text("paired_rung_id", self.paired_rung_id)
        _require_content_identity("managed_order_id", self.managed_order_id)
        _require_content_identity("causation_id", self.causation_id)
        _require_content_identity("correlation_id", self.correlation_id)
        for field_name in (
            "origin_order_id",
            "inventory_lot_id",
            "paired_obligation_id",
            "paired_cycle_id",
        ):
            value = getattr(self, field_name)
            if value is not None:
                _require_content_identity(field_name, value)

        if self.role not in {"origin_buy", "seeded_sell", "paired_sell"}:
            raise ValueError("unsupported canonical online order role")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("canonical online order side must be BUY or SELL")

        _require_exact_decimal(
            "base_quantity",
            self.base_quantity,
            kind="base_quantity",
            positive=True,
        )
        _require_exact_decimal(
            "limit_price",
            self.limit_price,
            kind="price",
            positive=True,
        )
        _require_exact_decimal(
            "fixed_quote_principal",
            self.fixed_quote_principal,
            kind="quote_quantity",
            positive=True,
        )
        _require_exact_decimal(
            "venue_quantity_step",
            self.venue_quantity_step,
            kind="quantity_increment",
            positive=True,
        )
        if self.base_quantity.decimal % self.venue_quantity_step.decimal != 0:
            raise ValueError("base quantity does not conform to the venue quantity step")

        if self.role == "origin_buy":
            if self.side != "BUY":
                raise ValueError("origin buy intent must use BUY side")
            if self.paired_cycle_id is None and any(
                (
                    self.origin_order_id,
                    self.inventory_lot_id,
                    self.paired_obligation_id,
                )
            ):
                raise ValueError("origin buy paired provenance requires a paired cycle")
            if self.paired_cycle_id is not None and not all(
                (self.inventory_lot_id, self.paired_obligation_id)
            ):
                raise ValueError(
                    "replacement buy requires its paired cycle, inventory lot, and obligation"
                )
        elif self.role == "seeded_sell":
            if self.side != "SELL":
                raise ValueError("seeded sell intent must use SELL side")
            if not self.inventory_lot_id:
                raise ValueError("seeded sell requires an inventory lot")
            if any((self.origin_order_id, self.paired_obligation_id, self.paired_cycle_id)):
                raise ValueError("seeded sell cannot carry paired-order provenance")
        else:
            if self.side != "SELL":
                raise ValueError("paired sell intent must use SELL side")
            if not all(
                (
                    self.origin_order_id,
                    self.inventory_lot_id,
                    self.paired_obligation_id,
                )
            ):
                raise ValueError(
                    "paired sell requires its origin order, inventory lot, and paired obligation"
                )

        if self.role != "paired_sell":
            notional = self.base_quantity.decimal * self.limit_price.decimal
            next_step_notional = (
                self.base_quantity.decimal + self.venue_quantity_step.decimal
            ) * self.limit_price.decimal
            if (
                notional > self.fixed_quote_principal.decimal
                or next_step_notional <= self.fixed_quote_principal.decimal
            ):
                raise ValueError(
                    "base quantity does not satisfy the exact fixed quote principal and step"
                )

    @property
    def run_context_identity(self) -> str:
        return self.run_context.identity

    @property
    def run_id(self) -> str:
        return self.run_context.run_id

    @property
    def allocation_id(self) -> str:
        return self.run_context.allocation_id

    @property
    def symbol(self) -> str:
        return self.run_context.symbol

    @property
    def base_asset(self) -> str:
        return self.run_context.base_asset

    @property
    def quote_asset(self) -> str:
        return self.run_context.quote_asset

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": self.schema_version,
            "profile_kind": self.profile_kind,
            "evidence_authority": self.evidence_authority,
            "run_context": self.run_context.evidence_metadata(),
            "grid_plan_epoch_id": self.grid_plan_epoch_id,
            "rung_id": self.rung_id,
            "paired_rung_id": self.paired_rung_id,
            "managed_order_id": self.managed_order_id,
            "role": self.role,
            "side": self.side,
            "base_quantity": self.base_quantity.to_payload(),
            "limit_price": self.limit_price.to_payload(),
            "fixed_quote_principal": self.fixed_quote_principal.to_payload(),
            "venue_quantity_step": self.venue_quantity_step.to_payload(),
            "causation_id": self.causation_id,
            "correlation_id": self.correlation_id,
            "origin_order_id": self.origin_order_id,
            "inventory_lot_id": self.inventory_lot_id,
            "paired_obligation_id": self.paired_obligation_id,
            "paired_cycle_id": self.paired_cycle_id,
        }

    @property
    def identity(self) -> str:
        return content_identity(self.schema_version, self.to_payload())

    def evidence_metadata(self) -> dict[str, Any]:
        payload = self.to_payload()
        payload["identity"] = content_identity(self.schema_version, payload)
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> CanonicalOnlineOrderIntentV1:
        fields = frozenset(
            {
                "schema",
                "profile_kind",
                "evidence_authority",
                "run_context",
                "grid_plan_epoch_id",
                "rung_id",
                "paired_rung_id",
                "managed_order_id",
                "role",
                "side",
                "base_quantity",
                "limit_price",
                "fixed_quote_principal",
                "venue_quantity_step",
                "causation_id",
                "correlation_id",
                "origin_order_id",
                "inventory_lot_id",
                "paired_obligation_id",
                "paired_cycle_id",
            }
        )
        _payload_fields(payload, schema=_ORDER_INTENT_SCHEMA, fields=fields)
        if (
            payload["profile_kind"] != "ENGINEERING_PAPER"
            or payload["evidence_authority"] != "NON_QUALIFYING"
        ):
            raise ValueError("Engineering Paper order authority is immutable")
        run_context_payload = payload["run_context"]
        if not isinstance(run_context_payload, dict):
            raise ValueError("canonical order intent run context must be an object")
        intent = cls(
            run_context=EngineeringPaperRunContext.from_payload(run_context_payload),
            grid_plan_epoch_id=payload["grid_plan_epoch_id"],
            rung_id=payload["rung_id"],
            paired_rung_id=payload["paired_rung_id"],
            managed_order_id=payload["managed_order_id"],
            role=payload["role"],
            side=payload["side"],
            base_quantity=_payload_decimal(payload, "base_quantity"),
            limit_price=_payload_decimal(payload, "limit_price"),
            fixed_quote_principal=_payload_decimal(payload, "fixed_quote_principal"),
            venue_quantity_step=_payload_decimal(payload, "venue_quantity_step"),
            causation_id=payload["causation_id"],
            correlation_id=payload["correlation_id"],
            origin_order_id=payload["origin_order_id"],
            inventory_lot_id=payload["inventory_lot_id"],
            paired_obligation_id=payload["paired_obligation_id"],
            paired_cycle_id=payload["paired_cycle_id"],
        )
        if "identity" in payload and payload["identity"] != intent.identity:
            raise ValueError("canonical online order intent identity does not match its payload")
        return intent
