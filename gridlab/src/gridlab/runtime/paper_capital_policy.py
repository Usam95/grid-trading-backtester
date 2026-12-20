"""Explicit static capital bounds for non-qualifying Engineering Paper.

This policy records run-scoped limits. Current allocation balances, active
reservations, managed orders, and effective commitments remain mutable facts
that must be read from the canonical allocation projection for each decision.
The local simulator order limit is deliberately distinct from an authenticated
venue limit; this module makes no claim about private account state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal


MAX_SUPPORTED_LOCAL_SIMULATOR_ORDERS = 20


@dataclass(frozen=True, slots=True)
class PaperCapitalSafetyPolicy:
    """Immutable run-scoped bounds and their explicit source commitment.

    ``source_commitment_value`` is the exact run-bound commitment declared by
    ``source_commitment_identity``. It is not a substitute for the current
    effective quote commitment, which changes with allocation and order state.
    Callers must derive that current value from persisted canonical facts.
    """

    run_id: str
    allocation_id: str
    epoch_id: str
    base_asset: str
    quote_asset: str
    source_commitment_identity: str
    source_commitment_value: ExactDecimal
    capital_envelope: ExactDecimal
    fee_reserve: ExactDecimal
    projected_obligation_fees: ExactDecimal
    projected_terminal_fees: ExactDecimal
    proposed_maximum_inventory: ExactDecimal
    maximum_planned_inventory: ExactDecimal
    simulator_policy_identity: str
    local_simulator_max_order_count: int
    schema_version: Literal["engineering-paper-capital-safety-policy/v1"] = field(
        default="engineering-paper-capital-safety-policy/v1", init=False
    )
    evidence_authority: Literal["NON_QUALIFYING"] = field(default="NON_QUALIFYING", init=False)

    def __post_init__(self) -> None:
        for label, identity in (
            ("run", self.run_id),
            ("allocation", self.allocation_id),
            ("epoch", self.epoch_id),
            ("commitment source", self.source_commitment_identity),
            ("simulator policy", self.simulator_policy_identity),
        ):
            if not _is_sha256_identity(identity):
                raise ValueError(f"Paper capital {label} identity must be sha256")
        if not self.base_asset or not self.quote_asset or self.base_asset == self.quote_asset:
            raise ValueError("Paper capital policy requires distinct base and quote assets")
        for label, value in (
            ("source commitment", self.source_commitment_value),
            ("capital envelope", self.capital_envelope),
            ("fee reserve", self.fee_reserve),
            ("projected obligation fees", self.projected_obligation_fees),
            ("projected terminal fees", self.projected_terminal_fees),
        ):
            _require_nonnegative_exact(value, "quote_quantity", label)
        for label, value in (
            ("proposed maximum inventory", self.proposed_maximum_inventory),
            ("maximum planned inventory", self.maximum_planned_inventory),
        ):
            _require_nonnegative_exact(value, "base_quantity", label)
        if self.proposed_maximum_inventory.decimal > self.maximum_planned_inventory.decimal:
            raise ValueError("proposed maximum inventory cannot exceed the planned inventory bound")
        if (
            type(self.local_simulator_max_order_count) is not int
            or not 1 <= self.local_simulator_max_order_count <= MAX_SUPPORTED_LOCAL_SIMULATOR_ORDERS
        ):
            raise ValueError("local simulator order limit must be within the supported range 1..20")

    @property
    def identity(self) -> str:
        return content_identity(self.schema_version, self)

    def assert_matches_run(
        self,
        *,
        run_id: str,
        allocation_id: str,
        epoch_id: str,
        base_asset: str,
        quote_asset: str,
        simulator_policy_identity: str,
        simulator_max_open_orders: int,
    ) -> None:
        """Reject reuse across run, epoch, assets, or simulator assumptions."""
        if (self.run_id, self.allocation_id, self.epoch_id) != (
            run_id,
            allocation_id,
            epoch_id,
        ):
            raise ValueError("Paper capital policy does not match the persisted run binding")
        if (self.base_asset, self.quote_asset) != (base_asset, quote_asset):
            raise ValueError("Paper capital policy assets do not match the run binding")
        if self.simulator_policy_identity != simulator_policy_identity:
            raise ValueError("Paper capital policy simulator identity does not match")
        if (
            type(simulator_max_open_orders) is not int
            or simulator_max_open_orders != self.local_simulator_max_order_count
        ):
            raise ValueError("Paper capital policy local simulator order limit does not match")

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "evidence_authority": self.evidence_authority,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "epoch_id": self.epoch_id,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "source_commitment_identity": self.source_commitment_identity,
            "source_commitment_value": self.source_commitment_value.to_payload(),
            "capital_envelope": self.capital_envelope.to_payload(),
            "fee_reserve": self.fee_reserve.to_payload(),
            "projected_obligation_fees": self.projected_obligation_fees.to_payload(),
            "projected_terminal_fees": self.projected_terminal_fees.to_payload(),
            "proposed_maximum_inventory": self.proposed_maximum_inventory.to_payload(),
            "maximum_planned_inventory": self.maximum_planned_inventory.to_payload(),
            "simulator_policy_identity": self.simulator_policy_identity,
            "local_simulator_max_order_count": self.local_simulator_max_order_count,
            "identity": self.identity,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> PaperCapitalSafetyPolicy:
        expected = {
            "schema_version",
            "evidence_authority",
            "run_id",
            "allocation_id",
            "epoch_id",
            "base_asset",
            "quote_asset",
            "source_commitment_identity",
            "source_commitment_value",
            "capital_envelope",
            "fee_reserve",
            "projected_obligation_fees",
            "projected_terminal_fees",
            "proposed_maximum_inventory",
            "maximum_planned_inventory",
            "simulator_policy_identity",
            "local_simulator_max_order_count",
            "identity",
        }
        if set(payload) != expected:
            raise ValueError("Paper capital policy payload has missing or unknown fields")
        if payload["schema_version"] != "engineering-paper-capital-safety-policy/v1":
            raise ValueError("unsupported Paper capital policy schema")
        if payload["evidence_authority"] != "NON_QUALIFYING":
            raise ValueError("Paper capital policy cannot gain qualifying authority")
        exact_fields = (
            "source_commitment_value",
            "capital_envelope",
            "fee_reserve",
            "projected_obligation_fees",
            "projected_terminal_fees",
            "proposed_maximum_inventory",
            "maximum_planned_inventory",
        )
        exact: dict[str, dict[str, object]] = {}
        for name in exact_fields:
            value = payload[name]
            if not isinstance(value, dict):
                raise ValueError("Paper capital policy exact values must be typed payloads")
            exact[name] = value
        order_limit = payload["local_simulator_max_order_count"]
        if type(order_limit) is not int:
            raise ValueError("local simulator order limit must be within the supported range 1..20")
        result = cls(
            run_id=str(payload["run_id"]),
            allocation_id=str(payload["allocation_id"]),
            epoch_id=str(payload["epoch_id"]),
            base_asset=str(payload["base_asset"]),
            quote_asset=str(payload["quote_asset"]),
            source_commitment_identity=str(payload["source_commitment_identity"]),
            source_commitment_value=ExactDecimal.from_payload(exact["source_commitment_value"]),
            capital_envelope=ExactDecimal.from_payload(exact["capital_envelope"]),
            fee_reserve=ExactDecimal.from_payload(exact["fee_reserve"]),
            projected_obligation_fees=ExactDecimal.from_payload(exact["projected_obligation_fees"]),
            projected_terminal_fees=ExactDecimal.from_payload(exact["projected_terminal_fees"]),
            proposed_maximum_inventory=ExactDecimal.from_payload(
                exact["proposed_maximum_inventory"]
            ),
            maximum_planned_inventory=ExactDecimal.from_payload(exact["maximum_planned_inventory"]),
            simulator_policy_identity=str(payload["simulator_policy_identity"]),
            local_simulator_max_order_count=order_limit,
        )
        if payload["identity"] != result.identity:
            raise ValueError("Paper capital policy identity differs from payload")
        return result


def _require_nonnegative_exact(value: ExactDecimal, kind: str, label: str) -> None:
    if not isinstance(value, ExactDecimal) or value.kind != kind or value.decimal < 0:
        raise ValueError(f"Paper {label} must be a non-negative exact {kind}")


def _is_sha256_identity(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in value[7:])
    )
