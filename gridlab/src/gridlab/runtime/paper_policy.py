"""Explicit, immutable assumptions for non-qualifying Engineering Paper runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property
from typing import Literal

from gridlab.canonical._identity import content_identity


@dataclass(frozen=True)
class EngineeringPaperExecutionPolicy:
    fee_rate: Decimal
    fee_asset: str
    base_asset: str
    quote_asset: str
    participation_cap: Decimal
    queue_ahead: Decimal
    max_open_orders: int
    initial_roles: tuple[str, ...]
    schema_version: Literal["engineering-paper-execution-policy/v1"] = field(
        default="engineering-paper-execution-policy/v1", init=False
    )
    evidence_authority: Literal["NON_QUALIFYING"] = field(default="NON_QUALIFYING", init=False)

    def __post_init__(self) -> None:
        for name in ("fee_rate", "participation_cap", "queue_ahead"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite exact Decimal")
        if self.fee_rate < 0 or self.participation_cap <= 0 or self.queue_ahead < 0:
            raise ValueError("Paper fee, participation, and queue assumptions are invalid")
        if not self.base_asset or not self.quote_asset or self.base_asset == self.quote_asset:
            raise ValueError("Paper policy requires distinct explicit base and quote assets")
        if self.fee_asset not in {self.base_asset, self.quote_asset}:
            raise ValueError("Paper fee asset must be the configured base or quote asset")
        if self.max_open_orders <= 0:
            raise ValueError("Paper max open orders must be positive")
        object.__setattr__(self, "initial_roles", tuple(self.initial_roles))
        if not self.initial_roles or any(
            role not in {"BUY", "SELL"} for role in self.initial_roles
        ):
            raise ValueError("Paper initial order roles must be explicit BUY or SELL")
        if len(set(self.initial_roles)) != len(self.initial_roles):
            raise ValueError("Paper initial order roles must be unique")

    @property
    def fee_policy_id(self) -> str:
        return content_identity(
            "engineering-paper-fee-policy/v1",
            {"fee_rate": self.fee_rate, "fee_asset": self.fee_asset},
        )

    @cached_property
    def identity(self) -> str:
        return content_identity(self.schema_version, self)

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "evidence_authority": self.evidence_authority,
            "fee_rate": str(self.fee_rate),
            "fee_asset": self.fee_asset,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "participation_cap": str(self.participation_cap),
            "queue_ahead": str(self.queue_ahead),
            "max_open_orders": self.max_open_orders,
            "initial_roles": list(self.initial_roles),
            "identity": self.identity,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> EngineeringPaperExecutionPolicy:
        if set(payload) != {
            "schema_version",
            "evidence_authority",
            "fee_rate",
            "fee_asset",
            "base_asset",
            "quote_asset",
            "participation_cap",
            "queue_ahead",
            "max_open_orders",
            "initial_roles",
            "identity",
        }:
            raise ValueError("Paper execution policy payload has missing or unknown fields")
        if payload["schema_version"] != "engineering-paper-execution-policy/v1":
            raise ValueError("unsupported Paper execution policy schema")
        if payload["evidence_authority"] != "NON_QUALIFYING":
            raise ValueError("Paper policy cannot gain qualifying authority")
        max_orders = payload["max_open_orders"]
        roles = payload["initial_roles"]
        if not isinstance(max_orders, (int, str, float)) or not isinstance(roles, (list, tuple)):
            raise ValueError("invalid Paper order limit or roles")
        result = cls(
            fee_rate=Decimal(str(payload["fee_rate"])),
            fee_asset=str(payload["fee_asset"]),
            base_asset=str(payload["base_asset"]),
            quote_asset=str(payload["quote_asset"]),
            participation_cap=Decimal(str(payload["participation_cap"])),
            queue_ahead=Decimal(str(payload["queue_ahead"])),
            max_open_orders=int(max_orders),
            initial_roles=tuple(roles),
        )
        if payload["identity"] != result.identity:
            raise ValueError("Paper execution policy identity differs from payload")
        return result
