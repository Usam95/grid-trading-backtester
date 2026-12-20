"""Versioned exact order decisions shared by historical and online adapters.

This module describes requested strategy orders. It does not accept orders,
book fills, or mutate the allocation projection.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import TYPE_CHECKING, Any, TypeVar, cast

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    FillRecord,
    ManagedOrderRecord,
    ManagedOrderState,
    ReservationState,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.epoch_transition import (
    EpochTransitionEvaluation,
    PaperEpochTransitionEvaluationV2,
    TransitionPhase,
)
from gridlab.canonical.plan import GridPlanEpoch
from gridlab.canonical.safety import (
    AllowedCommandClass,
    EngineeringPaperSafetyEvaluationV1,
    EvidenceCondition,
    SafetyEvaluation,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.core.enums import Side
from gridlab.execution.exchange_rules import ExchangeQuantizer


class DecisionKind(StrEnum):
    INITIAL = "INITIAL"
    FILL = "FILL"


@dataclass(frozen=True, slots=True)
class DecisionCause:
    schema_version: str
    kind: DecisionKind
    event_id: str
    source_system: str
    source_stream: str
    source_sequence: int
    generation_id: str
    fill_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "decision-cause/v1":
            raise ValueError("unsupported decision cause schema")
        if not all((self.event_id, self.source_system, self.source_stream, self.generation_id)):
            raise ValueError("decision cause requires source and event identities")
        if self.source_sequence < 0:
            raise ValueError("decision cause sequence must be non-negative")
        if (self.kind is DecisionKind.FILL) != bool(self.fill_id):
            raise ValueError("fill cause must identify exactly one fill")


@dataclass(frozen=True, slots=True)
class OrderDecisionInput:
    schema_version: str
    run_id: str
    allocation_id: str
    epoch: GridPlanEpoch
    allocation: AllocationProjection
    cause: DecisionCause
    fee_policy_id: str
    initial_roles: tuple[str, ...]
    transition_evaluation: EpochTransitionEvaluation | PaperEpochTransitionEvaluationV2 | None = (
        None
    )
    safety_evaluation: SafetyEvaluation | EngineeringPaperSafetyEvaluationV1 | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {
            "order-decision-input/v1",
            "order-decision-input/v2",
            "order-decision-input/v3",
        }:
            raise ValueError("unsupported order decision input schema")
        if (
            self.schema_version == "order-decision-input/v1"
            and self.transition_evaluation is not None
        ):
            raise ValueError("v1 order decision inputs cannot carry transition evidence")
        if self.schema_version == "order-decision-input/v1" and self.safety_evaluation is not None:
            raise ValueError("v1 order decision inputs cannot carry safety evaluation")
        if self.schema_version == "order-decision-input/v3":
            if (
                self.safety_evaluation is None
                or type(self.safety_evaluation) is not EngineeringPaperSafetyEvaluationV1
            ):
                raise TypeError(
                    "v3 Paper order decisions require EngineeringPaperSafetyEvaluationV1"
                )
            if self.transition_evaluation is not None:
                if type(self.transition_evaluation) is not PaperEpochTransitionEvaluationV2:
                    raise TypeError("v3 Paper decisions require Paper-bound transition evidence")
                if (
                    self.transition_evaluation.paper_safety_fingerprint
                    != self.safety_evaluation.fingerprint
                    or self.transition_evaluation.paper_input_fingerprint
                    != self.safety_evaluation.paper_input_fingerprint
                ):
                    raise ValueError("Paper transition evidence does not bind the decision safety")
        elif (
            self.safety_evaluation is not None
            and type(self.safety_evaluation) is not SafetyEvaluation
        ):
            raise TypeError("formal order decisions require a formal SafetyEvaluation")
        elif (
            self.transition_evaluation is not None
            and type(self.transition_evaluation) is not EpochTransitionEvaluation
        ):
            raise TypeError("formal order decisions require a formal EpochTransitionEvaluation")
        if not self.run_id or not self.allocation_id or not self.fee_policy_id:
            raise ValueError("run, allocation, and fee-policy identities are required")
        object.__setattr__(self, "initial_roles", tuple(self.initial_roles))
        if not self.initial_roles or any(
            role not in {"BUY", "SELL"} for role in self.initial_roles
        ):
            raise ValueError("explicit supported initial order roles are required")
        if len(set(self.initial_roles)) != len(self.initial_roles):
            raise ValueError("initial order roles must be unique")
        if (self.allocation.run_id, self.allocation.allocation_id) != (
            self.run_id,
            self.allocation_id,
        ):
            raise ValueError("allocation projection identity does not match decision input")

    @property
    def fingerprint(self) -> str:
        if self.schema_version == "order-decision-input/v1":
            # Preserve the committed v1 payload after adding transition evidence.
            # The original allocation did not have these two later ledger fields.
            # Keep their full representation whenever either carries evidence.
            allocation = self.allocation
            extended = bool(allocation.replacement_suppressions or allocation.fill_event_contexts)
            allocation_payload = {
                field.name: getattr(allocation, field.name)
                for field in fields(allocation)
                if extended or field.name not in {"replacement_suppressions", "fill_event_contexts"}
            }
            return content_identity(
                "order-decision-input/v1",
                {
                    "schema_version": self.schema_version,
                    "run_id": self.run_id,
                    "allocation_id": self.allocation_id,
                    "epoch": self.epoch,
                    "allocation": allocation_payload,
                    "cause": self.cause,
                    "fee_policy_id": self.fee_policy_id,
                    "initial_roles": self.initial_roles,
                },
            )
        if self.schema_version == "order-decision-input/v2":
            return content_identity("order-decision-input/v2", self)
        return content_identity("order-decision-input/v3", self)


@dataclass(frozen=True, slots=True)
class ExactOrderIntent:
    schema_version: str
    strategy_intent_id: str
    run_id: str
    allocation_id: str
    epoch_id: str
    rung_id: str
    paired_rung_id: str
    role: str
    side: str
    price: ExactDecimal
    paired_price: ExactDecimal
    base_quantity: ExactDecimal
    fixed_quote_principal: ExactDecimal
    fee_asset: str | None
    fee_quantity: ExactDecimal | None
    net_base_quantity: ExactDecimal | None
    venue_rules_id: str
    fee_policy_id: str
    cause_id: str
    origin_order_id: str | None = None
    lot_id: str | None = None
    paired_obligation_id: str | None = None
    cycle_id: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "exact-order-intent/v1":
            raise ValueError("unsupported exact order intent schema")
        if self.side not in {"BUY", "SELL"} or self.role not in {
            "initial_buy",
            "initial_sell",
            "paired_sell",
            "replacement_buy",
        }:
            raise ValueError("unsupported exact order intent role or side")
        if any(
            value.kind != "price" or value.decimal <= 0 for value in (self.price, self.paired_price)
        ):
            raise ValueError("order intent prices must be positive exact prices")
        if self.base_quantity.kind != "base_quantity" or self.base_quantity.decimal <= 0:
            raise ValueError("order intent quantity must be positive exact base quantity")
        if (
            self.fixed_quote_principal.kind != "quote_quantity"
            or self.fixed_quote_principal.decimal <= 0
        ):
            raise ValueError("order intent principal must be positive exact quote quantity")
        fill_values = (self.fee_asset, self.fee_quantity, self.net_base_quantity)
        if any(value is not None for value in fill_values) and not all(
            value is not None for value in fill_values
        ):
            raise ValueError("fill provenance fee and net quantity facts must be complete")
        if self.fee_quantity is not None and (
            self.fee_quantity.kind != "native_asset_quantity" or self.fee_quantity.decimal < 0
        ):
            raise ValueError("fill fee must be non-negative native asset quantity")
        if self.net_base_quantity is not None and (
            self.net_base_quantity.kind != "base_quantity" or self.net_base_quantity.decimal <= 0
        ):
            raise ValueError("fill net quantity must be positive base quantity")
        if self.fee_asset is not None and not self.fee_asset:
            raise ValueError("fill fee asset identity is required")

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "strategy_intent_id": self.strategy_intent_id,
            "run_id": self.run_id,
            "allocation_id": self.allocation_id,
            "epoch_id": self.epoch_id,
            "rung_id": self.rung_id,
            "paired_rung_id": self.paired_rung_id,
            "role": self.role,
            "side": self.side,
            "price": self.price.to_payload(),
            "paired_price": self.paired_price.to_payload(),
            "base_quantity": self.base_quantity.to_payload(),
            "fixed_quote_principal": self.fixed_quote_principal.to_payload(),
            "fee_asset": self.fee_asset,
            "fee_quantity": self.fee_quantity.to_payload() if self.fee_quantity else None,
            "net_base_quantity": self.net_base_quantity.to_payload()
            if self.net_base_quantity
            else None,
            "venue_rules_id": self.venue_rules_id,
            "fee_policy_id": self.fee_policy_id,
            "cause_id": self.cause_id,
            "origin_order_id": self.origin_order_id,
            "lot_id": self.lot_id,
            "paired_obligation_id": self.paired_obligation_id,
            "cycle_id": self.cycle_id,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> ExactOrderIntent:
        required = {
            "schema_version",
            "strategy_intent_id",
            "run_id",
            "allocation_id",
            "epoch_id",
            "rung_id",
            "paired_rung_id",
            "role",
            "side",
            "price",
            "paired_price",
            "base_quantity",
            "fixed_quote_principal",
            "fee_asset",
            "fee_quantity",
            "net_base_quantity",
            "venue_rules_id",
            "fee_policy_id",
            "cause_id",
            "origin_order_id",
            "lot_id",
            "paired_obligation_id",
            "cycle_id",
        }
        if set(payload) != required:
            raise ValueError("exact intent payload has missing or unknown fields")
        raw = cast(dict[str, Any], payload)
        result = cls(
            schema_version=raw["schema_version"],
            strategy_intent_id=raw["strategy_intent_id"],
            run_id=raw["run_id"],
            allocation_id=raw["allocation_id"],
            epoch_id=raw["epoch_id"],
            rung_id=raw["rung_id"],
            paired_rung_id=raw["paired_rung_id"],
            role=raw["role"],
            side=raw["side"],
            price=ExactDecimal.from_payload(raw["price"]),
            paired_price=ExactDecimal.from_payload(raw["paired_price"]),
            base_quantity=ExactDecimal.from_payload(raw["base_quantity"]),
            fixed_quote_principal=ExactDecimal.from_payload(raw["fixed_quote_principal"]),
            fee_asset=raw["fee_asset"],
            fee_quantity=(
                ExactDecimal.from_payload(raw["fee_quantity"])
                if raw["fee_quantity"] is not None
                else None
            ),
            net_base_quantity=(
                ExactDecimal.from_payload(raw["net_base_quantity"])
                if raw["net_base_quantity"] is not None
                else None
            ),
            venue_rules_id=raw["venue_rules_id"],
            fee_policy_id=raw["fee_policy_id"],
            cause_id=raw["cause_id"],
            origin_order_id=raw["origin_order_id"],
            lot_id=raw["lot_id"],
            paired_obligation_id=raw["paired_obligation_id"],
            cycle_id=raw["cycle_id"],
        )
        if result.strategy_intent_id != _strategy_intent_id(result):
            raise ValueError("exact intent identity does not match its payload")
        return result


@dataclass(frozen=True, slots=True)
class OrderDecision:
    schema_version: str
    decision_id: str
    input_fingerprint: str
    intents: tuple[ExactOrderIntent, ...]
    refusal_reason: str | None = None
    evidence_authority: str | None = None
    profile_kind: str | None = None
    input_schema_version: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in {"order-decision/v1", "order-decision/v2"}:
            raise ValueError("unsupported order decision schema")
        if self.schema_version == "order-decision/v1" and any(
            value is not None
            for value in (self.evidence_authority, self.profile_kind, self.input_schema_version)
        ):
            raise ValueError("formal order decisions cannot carry Paper authority metadata")
        if self.schema_version == "order-decision/v2" and (
            self.evidence_authority != "NON_QUALIFYING"
            or self.profile_kind != "ENGINEERING_PAPER"
            or self.input_schema_version != "order-decision-input/v3"
        ):
            raise ValueError("Paper order decisions require fixed non-qualifying provenance")
        object.__setattr__(self, "intents", tuple(self.intents))
        if self.refusal_reason is not None and not self.refusal_reason:
            raise ValueError("order decision refusal reason cannot be empty")
        if self.refusal_reason is not None and self.intents:
            raise ValueError("refused order decisions cannot expose executable intents")

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "decision_id": self.decision_id,
            "input_fingerprint": self.input_fingerprint,
            "intents": [intent.to_payload() for intent in self.intents],
            "refusal_reason": self.refusal_reason,
        }
        if self.schema_version == "order-decision/v2":
            payload.update(
                evidence_authority=self.evidence_authority,
                profile_kind=self.profile_kind,
                input_schema_version=self.input_schema_version,
            )
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> OrderDecision:
        common_fields = {
            "schema_version",
            "decision_id",
            "input_fingerprint",
            "intents",
            "refusal_reason",
        }
        schema = payload.get("schema_version")
        if schema not in {"order-decision/v1", "order-decision/v2"}:
            raise ValueError("unsupported order decision payload schema")
        expected_fields = (
            common_fields
            if schema == "order-decision/v1"
            else common_fields | {"evidence_authority", "profile_kind", "input_schema_version"}
        )
        if set(payload) != expected_fields:
            raise ValueError("order decision payload has missing or unknown fields")
        intents_payload = payload["intents"]
        if not isinstance(intents_payload, list):
            raise ValueError("order decision intents must be a list")
        raw = cast(dict[str, Any], payload)
        result = cls(
            schema_version=raw["schema_version"],
            decision_id=raw["decision_id"],
            input_fingerprint=raw["input_fingerprint"],
            intents=tuple(ExactOrderIntent.from_payload(item) for item in intents_payload),
            refusal_reason=raw["refusal_reason"],
            evidence_authority=raw.get("evidence_authority"),
            profile_kind=raw.get("profile_kind"),
            input_schema_version=raw.get("input_schema_version"),
        )
        expected_id = _decision_identity(
            result.schema_version,
            result.input_fingerprint,
            result.intents,
            result.refusal_reason,
        )
        if result.decision_id != expected_id:
            raise ValueError("order decision identity does not match its payload")
        return result


def _decision_schema(request: OrderDecisionInput) -> str:
    return (
        "order-decision/v2"
        if request.schema_version == "order-decision-input/v3"
        else "order-decision/v1"
    )


def _decision_identity(
    schema_version: str,
    input_fingerprint: str,
    intents: tuple[ExactOrderIntent, ...],
    refusal_reason: str | None,
) -> str:
    if schema_version == "order-decision/v1":
        payload = (
            (input_fingerprint, (), refusal_reason)
            if refusal_reason
            else (input_fingerprint, intents)
        )
        return content_identity("order-decision/v1", payload)
    return content_identity(
        "order-decision/v2",
        {
            "input_fingerprint": input_fingerprint,
            "intents": () if refusal_reason else intents,
            "refusal_reason": refusal_reason,
            "evidence_authority": "NON_QUALIFYING",
            "profile_kind": "ENGINEERING_PAPER",
            "input_schema_version": "order-decision-input/v3",
        },
    )


def _refuse(request: OrderDecisionInput, reason: str) -> OrderDecision:
    schema_version = _decision_schema(request)
    return OrderDecision(
        schema_version=schema_version,
        decision_id=_decision_identity(schema_version, request.fingerprint, (), reason),
        input_fingerprint=request.fingerprint,
        intents=(),
        refusal_reason=reason,
        evidence_authority="NON_QUALIFYING" if schema_version == "order-decision/v2" else None,
        profile_kind="ENGINEERING_PAPER" if schema_version == "order-decision/v2" else None,
        input_schema_version=request.schema_version
        if schema_version == "order-decision/v2"
        else None,
    )


def _intent(
    request: OrderDecisionInput,
    *,
    rung_id: str,
    paired_rung_id: str,
    role: str,
    side: str,
    price: Decimal,
    paired_price: Decimal,
    quantity: Decimal,
    principal: Decimal,
    cause_id: str,
    origin_order_id: str | None = None,
    lot_id: str | None = None,
    obligation_id: str | None = None,
    cycle_id: str | None = None,
    fee_asset: str | None = None,
    fee_quantity: Decimal | None = None,
    net_base_quantity: Decimal | None = None,
) -> ExactOrderIntent:
    result = ExactOrderIntent(
        schema_version="exact-order-intent/v1",
        strategy_intent_id="pending",
        run_id=request.run_id,
        allocation_id=request.allocation_id,
        epoch_id=request.epoch.epoch_id,
        rung_id=rung_id,
        paired_rung_id=paired_rung_id,
        role=role,
        side=side,
        price=ExactDecimal.parse(format(price, "f"), kind="price"),
        paired_price=ExactDecimal.parse(format(paired_price, "f"), kind="price"),
        base_quantity=ExactDecimal.parse(format(quantity, "f"), kind="base_quantity"),
        fixed_quote_principal=ExactDecimal.parse(format(principal, "f"), kind="quote_quantity"),
        fee_asset=fee_asset,
        fee_quantity=(
            ExactDecimal.parse(format(fee_quantity, "f"), kind="native_asset_quantity")
            if fee_quantity is not None
            else None
        ),
        net_base_quantity=(
            ExactDecimal.parse(format(net_base_quantity, "f"), kind="base_quantity")
            if net_base_quantity is not None
            else None
        ),
        venue_rules_id=request.epoch.venue_rules.evidence_id,
        fee_policy_id=request.fee_policy_id,
        cause_id=cause_id,
        origin_order_id=origin_order_id,
        lot_id=lot_id,
        paired_obligation_id=obligation_id,
        cycle_id=cycle_id,
    )
    return replace(result, strategy_intent_id=_strategy_intent_id(result))


def _strategy_intent_id(intent: ExactOrderIntent) -> str:
    payload = (
        intent.run_id,
        intent.allocation_id,
        intent.epoch_id,
        intent.fee_policy_id,
        intent.rung_id,
        intent.paired_rung_id,
        intent.role,
        intent.side,
        str(intent.price.decimal),
        str(intent.paired_price.decimal),
        str(intent.base_quantity.decimal),
        intent.cause_id,
        intent.origin_order_id,
        intent.lot_id,
        intent.paired_obligation_id,
        intent.cycle_id,
        intent.fee_asset,
        str(intent.fee_quantity.decimal) if intent.fee_quantity else "None",
        str(intent.net_base_quantity.decimal) if intent.net_base_quantity else "None",
    )
    return content_identity("strategy-order-intent/v1", payload)


def _decision(request: OrderDecisionInput, intents: tuple[ExactOrderIntent, ...]) -> OrderDecision:
    schema_version = _decision_schema(request)
    return OrderDecision(
        schema_version=schema_version,
        decision_id=_decision_identity(schema_version, request.fingerprint, intents, None),
        input_fingerprint=request.fingerprint,
        intents=intents,
        evidence_authority="NON_QUALIFYING" if schema_version == "order-decision/v2" else None,
        profile_kind="ENGINEERING_PAPER" if schema_version == "order-decision/v2" else None,
        input_schema_version=request.schema_version
        if schema_version == "order-decision/v2"
        else None,
    )


def _venue_terms_valid(
    request: OrderDecisionInput, price: Decimal, quantity: Decimal, *, side: str
) -> bool:
    rules = request.epoch.venue_rules
    venue_side = Side.BUY if side == "BUY" else Side.SELL
    return (
        price > 0
        and ExchangeQuantizer.quantize_exact_price(price, rules.tick_size.decimal, side=venue_side)
        == price
        and price >= rules.minimum_price.decimal
        and (rules.maximum_price is None or price <= rules.maximum_price.decimal)
        and quantity > 0
        and quantity % rules.step_size.decimal == 0
        and quantity >= rules.minimum_quantity.decimal
        and (rules.maximum_quantity is None or quantity <= rules.maximum_quantity.decimal)
        and quantity * price >= rules.minimum_notional.decimal
        and (rules.maximum_notional is None or quantity * price <= rules.maximum_notional.decimal)
    )


def _v2_safety_input_refusal(request: OrderDecisionInput) -> str | None:
    if request.schema_version not in {"order-decision-input/v2", "order-decision-input/v3"}:
        return None
    safety = request.safety_evaluation
    if safety is None:
        return "order_decision_safety_evaluation_required"
    paper = request.schema_version == "order-decision-input/v3"
    transition = request.transition_evaluation
    if paper and transition is not None:
        if type(transition) is not PaperEpochTransitionEvaluationV2:
            return "paper_transition_evaluation_required"
        if (
            type(safety) is not EngineeringPaperSafetyEvaluationV1
            or transition.paper_safety_fingerprint != safety.fingerprint
            or transition.paper_input_fingerprint != safety.paper_input_fingerprint
        ):
            return "paper_transition_safety_identity_mismatch"
        transition = transition.transition
    elif transition is not None and type(transition) is not EpochTransitionEvaluation:
        return "formal_transition_evaluation_required"
    decision_time = safety.paper_decision_time if paper else safety.decision_time
    lifecycle = safety.paper_lifecycle if paper else safety.lifecycle
    if transition is not None:
        if decision_time != transition.decision_time:
            return "safety_transition_time_mismatch"
        downtrend_recovery = (
            transition.refusal_reason == "downtrend_recovery_only"
            and transition.current_phase is TransitionPhase.ACTIVE
            and transition.decision.state.value == "TREND_DOWN"
        )
        if (
            transition.refusal_reason not in {None, "no_change_confirmed"}
            and not downtrend_recovery
        ):
            return "transition_evaluation_refused"
        if transition.proposed_epoch_id == request.epoch.epoch_id:
            if transition.decision.state.value != request.epoch.decision.state.value:
                return "transition_adaptation_state_mismatch"
        elif lifecycle.adaptation_state.value != request.epoch.decision.state.value:
            return "safety_adaptation_state_mismatch"
    elif lifecycle.adaptation_state.value != request.epoch.decision.state.value:
        return "safety_adaptation_state_mismatch"
    epoch_observation = getattr(request.epoch, "observation", None)
    if (
        transition is None
        and epoch_observation is not None
        and decision_time.value < epoch_observation.event_time.value
    ):
        return "safety_evaluation_stale_for_epoch"
    if paper:
        if safety.environment != "ENGINEERING_PAPER" or safety.authority != "NON_QUALIFYING":
            return "paper_safety_authority_invalid"
        if (
            safety.execution_evidence.allocation_fingerprint != request.allocation.fingerprint
            or safety.execution_evidence.allocation_processing_position
            != request.allocation.processing_position
        ):
            return "paper_execution_evidence_allocation_mismatch"
        if safety.execution_evidence.condition_at(decision_time) is not EvidenceCondition.HEALTHY:
            return "paper_execution_evidence_not_current"
    return None


def decide_initial_orders(request: OrderDecisionInput) -> OrderDecision:
    """Produce initial plan orders; bootstrap or unbacked SELLs fail closed."""
    return _decide_initial_orders(request, frozenset())


def _closed_carried_exit(
    allocation: AllocationProjection, transition: EpochTransitionEvaluation, oid: str, origin: str
) -> bool:
    """A late SELL from a previous epoch must be settled, with its rebuy suppressed."""
    order = _unique(allocation.managed_orders, lambda item: item.order_id == oid)
    pair = _unique(allocation.pair_obligations, lambda item: item.paired_order_id == oid)
    reserve = _unique(allocation.reservations, lambda item: item.order_id == oid)
    if not (order and pair and reserve):
        return False
    cycle = _unique(
        allocation.completed_cycles, lambda item: item.pair_obligation_id == pair.obligation_id
    )
    if not cycle:
        return False
    replacement = _unique(
        allocation.managed_orders, lambda item: item.order_id == cycle.replacement_order_id
    )
    postings = [p for p in transition.late_fill_postings if p.order_id == oid]
    late = {p.fill_id for p in postings}
    fills = [f for f in allocation.fills if f.order_id == oid]
    return (
        order.side == "SELL"
        and order.state is ManagedOrderState.FILLED
        and order.grid_plan_epoch_id == pair.origin_epoch_id == cycle.origin_epoch_id == origin
        and order.paired_obligation_id == pair.obligation_id
        and order.lot_id == pair.lot_id == cycle.lot_id
        and cycle.cycle_id == content_identity("completed-grid-cycle/v1", pair.obligation_id)
        and reserve.grid_plan_epoch_id == origin
        and reserve.native_asset == order.base_asset
        and reserve.state is ReservationState.RECONCILED_TERMINAL
        and reserve.quantity == 0
        and replacement is not None
        and replacement.order_id
        == content_identity("fixed-principal-replacement/v1", pair.obligation_id)
        and replacement.grid_plan_epoch_id == origin
        and replacement.side == "BUY"
        and replacement.state is ManagedOrderState.SUPPRESSED
        and not replacement.cumulative_base_quantity
        and 0 < len(late) == len(postings)
        and all(p.original_epoch_id == p.posting_epoch_id == origin for p in postings)
        and len({f.fill_id for f in fills}) == len(fills)
        and late <= {f.fill_id for f in fills}
        and any(f.fill_id in late and f.order_state is ManagedOrderState.FILLED for f in fills)
        and all(
            f.side == "SELL"
            and f.origin_epoch_id == f.grid_plan_epoch_id == origin
            and f.lot_id == pair.lot_id
            and f.paired_obligation_id == pair.obligation_id
            for f in fills
        )
        and 0
        < sum(Fraction(f.base_quantity) for f in fills)
        == order.requested_base_quantity
        == order.cumulative_base_quantity
        == pair.paired_base_quantity
        == pair.cumulative_sold_base_quantity
    )


def decide_reconciled_successor(request: OrderDecisionInput) -> OrderDecision:
    """Keep only reconciled, fully reserved paired exits from previous epochs."""
    from fractions import Fraction
    from gridlab.accounting.allocation import ReservationState

    transition = request.transition_evaluation
    if (
        request.schema_version != "order-decision-input/v2"
        or request.initial_roles != ("BUY",)
        or transition is None
        or type(transition) is not EpochTransitionEvaluation
        or not request.epoch.predecessor_epoch_id
        or not request.allocation.last_invariants.passed
    ):
        return _refuse(request, "successor_evidence_required")
    preserved = set()
    closed_carried = set()
    lots = set()
    total = Fraction(0)
    for old in transition.old_orders:
        if old.terminal_proven:
            if old.epoch_id != transition.active_epoch_id:
                if not (
                    old.side == "SELL"
                    and old.inventory_reducing
                    and not old.exposure_increasing
                    and not old.outcome_unknown
                    and old.state.value == "FILLED"
                    and _closed_carried_exit(
                        request.allocation, transition, old.order_id, old.epoch_id
                    )
                ):
                    return _refuse(request, "carried_sell_retirement_unproven")
                closed_carried.add(old.order_id)
            continue
        matching = [o for o in request.allocation.managed_orders if o.order_id == old.order_id]
        reservations = [
            r
            for r in request.allocation.reservations
            if r.order_id == old.order_id and r.state is ReservationState.ACTIVE
        ]
        pairs = [
            p for p in request.allocation.pair_obligations if p.paired_order_id == old.order_id
        ]
        if not (len(matching) == len(reservations) == len(pairs) == 1):
            return _refuse(request, "successor_sell_ownership_unproven")
        order, reserve, pair = matching[0], reservations[0], pairs[0]
        if not (
            old.side == order.side == "SELL"
            and old.inventory_reducing
            and not old.exposure_increasing
            and not old.outcome_unknown
            and old.state.value == "OPEN"
            and order.state in (ManagedOrderState.ACTIVE, ManagedOrderState.PARTIALLY_FILLED)
            and old.epoch_id
            == order.grid_plan_epoch_id
            == reserve.grid_plan_epoch_id
            == pair.origin_epoch_id
            and order.lot_id == pair.lot_id
            and pair.lot_id not in lots
            and reserve.native_asset == order.base_asset == request.epoch.configuration.base_asset
            and Fraction(reserve.quantity) > 0
            and Fraction(reserve.quantity)
            == Fraction(order.requested_base_quantity) - Fraction(order.cumulative_base_quantity)
            == Fraction(pair.paired_base_quantity) - Fraction(pair.cumulative_sold_base_quantity)
        ):
            return _refuse(request, "successor_sell_reservation_mismatch")
        total += Fraction(reserve.quantity)
        lots.add(pair.lot_id)
        preserved.add(old.order_id)
    if total != Fraction(transition.inventory_basis.quantity.decimal):
        return _refuse(request, "successor_inventory_mismatch")
    return _decide_initial_orders(request, frozenset(preserved), frozenset(closed_carried))


def _decide_initial_orders(
    request: OrderDecisionInput,
    preserved: frozenset[str],
    closed_carried: frozenset[str] = frozenset(),
) -> OrderDecision:
    if request.cause.kind is not DecisionKind.INITIAL:
        return _refuse(request, "initial_decision_requires_initial_cause")
    epoch = request.epoch
    if epoch.schema_version != "grid-plan-epoch/v2":
        return _refuse(request, "unsupported_legacy_epoch")
    if epoch.plan.bootstrap_obligation is not None and "SELL" in request.initial_roles:
        return _refuse(request, "bootstrap_rung_provenance_unavailable")
    rungs = epoch.plan.rungs
    effective_states = {
        ManagedOrderState.ACTIVE,
        ManagedOrderState.PARTIALLY_FILLED,
        ManagedOrderState.CANCELLATION_PENDING,
        ManagedOrderState.OUTCOME_UNKNOWN,
    }
    effective_orders = tuple(
        order for order in request.allocation.managed_orders if order.state in effective_states
    )
    if any(
        order.grid_plan_epoch_id != epoch.epoch_id and order.order_id not in preserved
        for order in effective_orders
    ):
        return _refuse(request, "prior_epoch_managed_orders_unreconciled")
    previous_epoch_orders = tuple(
        order
        for order in request.allocation.managed_orders
        if order.grid_plan_epoch_id != epoch.epoch_id
    )
    if request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}:
        if epoch.predecessor_epoch_id is None and request.transition_evaluation is not None:
            return _refuse(request, "transition_evidence_without_predecessor_epoch")
    if (
        request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
        and epoch.predecessor_epoch_id is not None
    ):
        transition = request.transition_evaluation
        if isinstance(transition, PaperEpochTransitionEvaluationV2):
            transition = transition.transition
        if transition is None:
            return _refuse(request, "prior_epoch_transition_evidence_required")
        if (
            transition.schema_version != "epoch-transition-evaluation/v1"
            or transition.active_epoch_id != epoch.predecessor_epoch_id
            or transition.proposed_epoch_id != epoch.epoch_id
            or transition.proposed_epoch != epoch
            or transition.refusal_reason is not None
            or transition.current_phase is not TransitionPhase.ACTIVE
            or transition.replacement_activation is None
            or not transition.replacement_activation.ladder_placement_allowed
        ):
            return _refuse(request, "replacement_epoch_not_activated_for_placement")
        transition_orders = tuple(
            order
            for order in previous_epoch_orders
            if order.grid_plan_epoch_id == transition.active_epoch_id
            or order.order_id in closed_carried
        )
        retired = tuple(order for order in transition.old_orders if order.order_id not in preserved)
        evaluated_ids = {order.order_id for order in retired}
        transition_order_ids = {order.order_id for order in transition_orders}
        if not evaluated_ids.issubset(transition_order_ids) or any(
            not old_order.terminal_proven or old_order.outcome_unknown for old_order in retired
        ):
            return _refuse(request, "prior_epoch_orders_not_fully_reconciled")
        allocation_orders_by_id = {order.order_id: order for order in transition_orders}
        if any(
            allocation_orders_by_id[old_order.order_id].state.value not in {"CANCELLED", "FILLED"}
            or allocation_orders_by_id[old_order.order_id].state.value != old_order.state.value
            for old_order in retired
        ):
            return _refuse(request, "prior_epoch_order_state_mismatch")
        if any(
            posting.posting_epoch_id != posting.original_epoch_id
            for posting in transition.late_fill_postings
        ):
            return _refuse(request, "prior_epoch_late_fill_identity_mismatch")
    if request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}:
        safety_refusal = _v2_safety_input_refusal(request)
        if safety_refusal is not None:
            return _refuse(request, safety_refusal)
        safety = request.safety_evaluation
        assert safety is not None
        placement_allowed = (
            safety.paper_placement_allowed
            if request.schema_version == "order-decision-input/v3"
            else safety.placement_allowed
        )
        allowed_classes = (
            safety.paper_allowed_command_classes
            if request.schema_version == "order-decision-input/v3"
            else safety.allowed_command_classes
        )
        if not placement_allowed:
            return _refuse(request, "safety_policy_blocks_initial_placement")
        allowed = set(allowed_classes)
        if (
            "BUY" in request.initial_roles
            and AllowedCommandClass.EXPOSURE_INCREASING not in allowed
        ):
            return _refuse(request, "safety_policy_blocks_exposure_increasing_buy")
        if (
            "SELL" in request.initial_roles
            and AllowedCommandClass.INVENTORY_REDUCING not in allowed
        ):
            return _refuse(request, "safety_policy_blocks_inventory_reduction")
        if epoch.decision.state.value == "UNCERTAIN":
            return _refuse(request, "adaptation_policy_frozen")
        if "BUY" in request.initial_roles and not epoch.decision.permits_exposure_increasing_buy:
            return _refuse(request, "adaptation_policy_blocks_exposure_increasing_buy")
    intents: list[ExactOrderIntent] = []
    initial_order_rungs: set[str] = set()
    initial_paired_rungs: set[str] = set()
    buy_principal = Decimal("0")
    for obligation in epoch.plan.obligations:
        rung = rungs[obligation.rung_index]
        if (
            obligation.role != rung.role
            or obligation.fixed_quote_principal != epoch.configuration.fixed_quote_principal
        ):
            return _refuse(request, "epoch_obligation_configuration_mismatch")
        if rung.role == "INACTIVE" or rung.role not in request.initial_roles:
            continue
        if obligation.base_quantity is None:
            return _refuse(request, "obligation_base_quantity_missing")
        side = rung.role
        if side == "BUY":
            if rung.buy_price is None:
                return _refuse(request, "directional_buy_price_missing")
            paired = rungs[rung.index + 1] if rung.index + 1 < len(rungs) else None
            if paired is None or paired.sell_price is None:
                return _refuse(request, "paired_sell_rung_unavailable")
            price, paired_price = rung.buy_price.decimal, paired.sell_price.decimal
            role = "initial_buy"
            lot_id = None
            buy_principal += obligation.fixed_quote_principal.decimal
        else:
            if rung.sell_price is None:
                return _refuse(request, "directional_sell_price_missing")
            paired = rungs[rung.index - 1] if rung.index > 0 else None
            if paired is None or paired.buy_price is None:
                return _refuse(request, "paired_buy_rung_unavailable")
            price, paired_price = rung.sell_price.decimal, paired.buy_price.decimal
            role = "initial_sell"
            lots = tuple(
                lot
                for lot in request.allocation.lots
                if lot.native_asset == epoch.configuration.base_asset
                and lot.inventory_quantity >= obligation.base_quantity.decimal
            )
            if len(lots) != 1:
                return _refuse(request, "initial_sell_inventory_lot_missing_or_ambiguous")
            lot_id = lots[0].lot_id
        qty = obligation.base_quantity.decimal
        if not _venue_terms_valid(request, price, qty, side=side):
            return _refuse(request, "obligation_quantity_violates_venue_rules")
        rung_id = f"rung:{rung.index}"
        paired_rung_id = f"rung:{paired.index}"
        # A later initial order cannot occupy an earlier intent's paired rung,
        # and its paired rung cannot occupy an earlier intent's source rung.
        # Testnet M3 starts BUY-only, so its selected paired targets are unique.
        # Mixed-side callers may still share a paired target; their follow-ons
        # remain subject to the existing fill-time rung-occupancy checks.
        if (
            rung_id in initial_order_rungs
            or rung_id in initial_paired_rungs
            or paired_rung_id in initial_order_rungs
        ):
            continue
        intents.append(
            _intent(
                request,
                rung_id=rung_id,
                paired_rung_id=paired_rung_id,
                role=role,
                side=side,
                price=price,
                paired_price=paired_price,
                quantity=qty,
                principal=obligation.fixed_quote_principal.decimal,
                cause_id=request.cause.event_id,
                lot_id=lot_id,
            )
        )
        initial_order_rungs.add(rung_id)
        initial_paired_rungs.add(paired_rung_id)
    if not any(item.role in request.initial_roles for item in epoch.plan.obligations):
        return _refuse(request, "initial_policy_has_no_matching_epoch_obligations")
    if buy_principal > request.allocation.balance(
        epoch.configuration.quote_asset, Account.AVAILABLE
    ):
        return _refuse(request, "initial_buy_quote_allocation_insufficient")
    sell_quantity = sum(
        (
            item.base_quantity.decimal
            for item in epoch.plan.obligations
            if item.role == "SELL"
            and item.role in request.initial_roles
            and item.base_quantity is not None
        ),
        Decimal("0"),
    )
    if sell_quantity > request.allocation.balance(
        epoch.configuration.base_asset, Account.INVENTORY
    ):
        return _refuse(request, "initial_sell_backing_inventory_insufficient")
    max_orders = epoch.venue_rules.max_open_orders
    if any(
        order.grid_plan_epoch_id == epoch.epoch_id
        and order.rung_id in {intent.rung_id for intent in intents}
        for order in effective_orders
    ):
        return _refuse(request, "initial_rung_already_occupied")
    if any(
        order.grid_plan_epoch_id == epoch.epoch_id
        and order.rung_id in {intent.paired_rung_id for intent in intents}
        for order in effective_orders
    ):
        return _refuse(request, "initial_paired_rung_already_occupied")
    if any(
        order.grid_plan_epoch_id == epoch.epoch_id
        and order.paired_rung_id in {intent.rung_id for intent in intents}
        for order in effective_orders
    ):
        return _refuse(request, "initial_rung_reserved_by_existing_pair")
    open_count = len(effective_orders) + epoch.venue_rules.foreign_open_orders
    if max_orders is not None and open_count + len(intents) > max_orders:
        return _refuse(request, "venue_open_order_limit_exceeded")
    return _decision(request, tuple(intents))


if TYPE_CHECKING:
    Item = TypeVar("Item")


def _unique(items: tuple[Item, ...], predicate: Callable[[Item], bool]) -> Item | None:
    matches = tuple(item for item in items if predicate(item))
    return matches[0] if len(matches) == 1 else None


def is_terminal_partial_buy(allocation: AllocationProjection, fill: FillRecord) -> bool:
    """Select one stable trade anchor only after the remaining BUY is reconciled."""
    if fill.side != "BUY" or fill.order_state is not ManagedOrderState.PARTIALLY_FILLED:
        return False
    order = _unique(allocation.managed_orders, lambda item: item.order_id == fill.order_id)
    reserve = _unique(allocation.reservations, lambda item: item.order_id == fill.order_id)
    pair = _unique(allocation.pair_obligations, lambda item: item.origin_order_id == fill.order_id)
    lot = _unique(allocation.lots, lambda item: item.lot_id == fill.lot_id)
    if (
        order is None
        or order.state is not ManagedOrderState.CANCELLED
        or order.side != "BUY"
        or not 0 < order.cumulative_base_quantity < order.requested_base_quantity
        or order.venue_quantity_step <= 0
        or reserve is None
        or reserve.state is not ReservationState.RECONCILED_TERMINAL
        or reserve.quantity != 0
        or reserve.native_asset != order.quote_asset
        or reserve.grid_plan_epoch_id != order.grid_plan_epoch_id
        or pair is None
        or pair.origin_epoch_id != order.grid_plan_epoch_id
        or pair.base_asset != order.base_asset
        or pair.quote_asset != order.quote_asset
        or pair.origin_rung_id != order.rung_id
        or pair.paired_rung_id != order.paired_rung_id
        or pair.fixed_quote_principal != order.fixed_quote_principal
        or pair.obligation_id
        != content_identity(
            "cumulative-pair-obligation/v1",
            {
                "run_id": allocation.run_id,
                "allocation_id": allocation.allocation_id,
                "origin_epoch_id": order.grid_plan_epoch_id,
                "origin_rung_id": order.rung_id,
                "origin_order_id": order.order_id,
            },
        )
        or pair.lot_id != order.lot_id
        or pair.cumulative_sold_base_quantity != 0
        or pair.proceeds_quote_quantity != 0
        or pair.paired_base_quantity <= 0
        or pair.paired_base_quantity < order.venue_minimum_quantity
        or lot is None
        or lot.native_asset != order.base_asset
        or lot.origin_epoch_id != order.grid_plan_epoch_id
        or lot.retained_quantity != 0
        or any(r.order_id == pair.paired_order_id for r in allocation.reservations)
    ):
        return False
    sell = _unique(allocation.managed_orders, lambda item: item.order_id == pair.paired_order_id)
    if (
        sell is None
        or sell.state is not ManagedOrderState.ACTIVE
        or sell.side != "SELL"
        or sell.grid_plan_epoch_id != order.grid_plan_epoch_id
        or sell.base_asset != order.base_asset
        or sell.quote_asset != order.quote_asset
        or sell.paired_price != order.paired_price
        or sell.paired_obligation_id != pair.obligation_id
        or sell.lot_id != order.lot_id
        or sell.requested_base_quantity != pair.paired_base_quantity
        or sell.cumulative_base_quantity != 0
        or sell.order_id
        != content_identity(
            "cumulative-paired-order/v2",
            {
                "obligation_id": pair.obligation_id,
                "remaining_quantity": format(pair.paired_base_quantity, "f"),
            },
        )
    ):
        return False
    trades = [item for item in allocation.fills if item.order_id == order.order_id]
    if not trades or min(trades, key=lambda item: item.fill_id) != fill:
        return False
    gross = net = quote = Fraction(0)
    fees: dict[str, Fraction] = {}
    seen: set[str] = set()
    for trade in trades:
        if (
            trade.fill_id in seen
            or trade.side != "BUY"
            or trade.order_state is not ManagedOrderState.PARTIALLY_FILLED
            or trade.grid_plan_epoch_id != order.grid_plan_epoch_id
            or trade.origin_epoch_id != order.grid_plan_epoch_id
            or trade.lot_id != order.lot_id
            or trade.base_asset != order.base_asset
            or trade.quote_asset != order.quote_asset
            or trade.fee_quantity < 0
            or trade.quote_quantity <= 0
            or trade.net_base_quantity <= 0
        ):
            return False
        seen.add(trade.fill_id)
        fee = Fraction(trade.fee_quantity)
        if fee:
            fees[trade.fee_asset] = fees.get(trade.fee_asset, Fraction(0)) + fee
        acquired = Fraction(trade.base_quantity) - (
            fee if trade.fee_asset == order.base_asset else 0
        )
        if acquired != trade.net_base_quantity:
            return False
        gross += Fraction(trade.base_quantity)
        net += acquired
        quote += Fraction(trade.quote_quantity)
    step = Fraction(order.venue_quantity_step)
    return (
        gross == order.cumulative_base_quantity
        and quote == pair.acquisition_quote_quantity
        and tuple(sorted(fees.items())) == pair.attributable_fees
        and net == order.cumulative_net_base_quantity == pair.cumulative_net_base_quantity
        and net == lot.inventory_quantity
        and (net // step) * step == pair.paired_base_quantity
        and net - Fraction(pair.paired_base_quantity) == pair.residual_base_quantity
    )


def decide_fill_reaction(request: OrderDecisionInput) -> OrderDecision:
    """Describe the canonical paired/replacement order already proven by allocation."""
    if (
        request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
        and request.epoch.decision.state.value == "UNCERTAIN"
    ):
        return _refuse(request, "adaptation_policy_frozen")
    transition = request.transition_evaluation
    if isinstance(transition, PaperEpochTransitionEvaluationV2):
        transition = transition.transition
    safety = request.safety_evaluation
    safety_refusal = _v2_safety_input_refusal(request)
    if safety_refusal is not None:
        return _refuse(request, safety_refusal)
    if (
        request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
        and transition is None
    ):
        return _refuse(request, "fill_decision_transition_evidence_required")
    transition_phases = {
        TransitionPhase.TRANSITION_REQUESTED,
        TransitionPhase.OLD_EXPOSURE_BLOCKED,
        TransitionPhase.CANCELLING,
        TransitionPhase.RECONCILING,
        TransitionPhase.DERIVING,
        TransitionPhase.VALIDATING,
        TransitionPhase.BOOTSTRAPPING,
        TransitionPhase.ACTIVATING,
    }
    transition_in_progress = False
    if (
        request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
        and transition is not None
    ):
        if transition.current_phase is TransitionPhase.ACTIVE:
            if transition.proposed_epoch_id not in {None, request.epoch.epoch_id}:
                return _refuse(request, "fill_reaction_epoch_transition_not_activated")
            if (
                transition.proposed_epoch_id is not None
                and transition.active_epoch_id == request.epoch.epoch_id
            ):
                return _refuse(request, "fill_reaction_epoch_transition_not_activated")
            if request.epoch.epoch_id != transition.active_epoch_id:
                if transition.proposed_epoch_id != request.epoch.epoch_id:
                    return _refuse(request, "transition_evaluation_epoch_mismatch")
        elif transition.active_epoch_id != request.epoch.epoch_id:
            return _refuse(request, "transition_evaluation_epoch_mismatch")
        transition_in_progress = transition.current_phase in transition_phases
    buy_permission = (
        transition.decision.permits_exposure_increasing_buy
        if (
            transition is not None
            and (transition_in_progress or transition.refusal_reason == "downtrend_recovery_only")
        )
        else request.epoch.decision.permits_exposure_increasing_buy
    )
    cause = request.cause
    if cause.kind is not DecisionKind.FILL or cause.fill_id is None:
        return _refuse(request, "fill_decision_requires_fill_cause")
    projection = request.allocation
    fill = _unique(projection.fills, lambda item: item.fill_id == cause.fill_id)
    if not isinstance(fill, FillRecord):
        return _refuse(request, "fill_identity_missing_or_ambiguous")
    if fill.order_state is ManagedOrderState.PARTIALLY_FILLED:
        if not (
            request.schema_version == "order-decision-input/v2"
            and request.epoch.venue_rules.environment == "testnet"
            and cause.source_system == "binance-testnet-private"
            and cause.event_id == fill.fill_id
            and transition is not None
            and transition.inventory_basis.authoritative
            and transition.inventory_basis.reconciled_at is not None
            and transition.permissions.inventory_reduction_allowed
            and is_terminal_partial_buy(projection, fill)
        ):
            return _refuse(request, "partial_grid_fills_are_not_supported")
    elif fill.order_state is not ManagedOrderState.FILLED:
        return _refuse(request, "fill_order_not_terminal_filled")
    order = _unique(projection.managed_orders, lambda item: item.order_id == fill.order_id)
    if not isinstance(order, ManagedOrderRecord):
        return _refuse(request, "origin_order_identity_missing_or_ambiguous")
    if (fill.grid_plan_epoch_id, order.grid_plan_epoch_id) != (
        request.epoch.epoch_id,
        request.epoch.epoch_id,
    ):
        return _refuse(request, "fill_epoch_mismatch")
    if (fill.side, order.side, fill.lot_id, order.lot_id) != (
        order.side,
        order.side,
        order.lot_id,
        order.lot_id,
    ):
        return _refuse(request, "fill_order_or_lot_mismatch")
    if (
        fill.base_asset != request.epoch.configuration.base_asset
        or fill.quote_asset != request.epoch.configuration.quote_asset
    ):
        return _refuse(request, "fill_asset_mismatch")
    if fill.fee_quantity < 0 or fill.net_base_quantity <= 0:
        return _refuse(request, "fill_fee_or_net_base_invalid")

    if fill.side == "BUY":
        if (
            request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
            and safety is not None
            and AllowedCommandClass.INVENTORY_REDUCING
            not in (
                safety.paper_allowed_command_classes
                if request.schema_version == "order-decision-input/v3"
                else safety.allowed_command_classes
            )
        ):
            return _refuse(request, "safety_policy_blocks_inventory_reduction")
        if (
            transition_in_progress
            and transition is not None
            and not transition.permissions.inventory_reduction_allowed
        ):
            return _refuse(request, "transition_blocks_inventory_reduction")
        obligation = _unique(
            projection.pair_obligations, lambda item: item.origin_order_id == fill.order_id
        )
        if (
            obligation is None
            or obligation.origin_order_id != fill.order_id
            or obligation.lot_id != fill.lot_id
        ):
            return _refuse(request, "buy_fill_pair_obligation_mismatch")
        if (
            order.side != "BUY"
            or obligation.origin_epoch_id != request.epoch.epoch_id
            or obligation.origin_rung_id != order.rung_id
            or obligation.paired_rung_id != order.paired_rung_id
            or obligation.fixed_quote_principal != order.fixed_quote_principal
            or order.fixed_quote_principal
            != request.epoch.configuration.fixed_quote_principal.decimal
        ):
            return _refuse(request, "buy_fill_order_terms_mismatch")
        remaining_quantity = (
            obligation.paired_base_quantity - obligation.cumulative_sold_base_quantity
        )
        expected_pair_order_id = content_identity(
            "cumulative-paired-order/v2",
            {
                "obligation_id": obligation.obligation_id,
                "remaining_quantity": format(remaining_quantity, "f"),
            },
        )
        if obligation.paired_order_id != expected_pair_order_id:
            return _refuse(request, "paired_order_identity_mismatch")
        obligation_id = obligation.obligation_id
        paired_order_id = obligation.paired_order_id
        if (
            projection.last_batch is not None
            and projection.last_batch.paired_order_binding_evidence is not None
            and projection.last_batch.paired_order_binding_evidence.obligation_id == obligation_id
        ):
            return _refuse(request, "paired_order_already_bound")
        paired_order = _unique(
            projection.managed_orders, lambda item: item.order_id == paired_order_id
        )
        if (
            not isinstance(paired_order, ManagedOrderRecord)
            or paired_order.state is not ManagedOrderState.ACTIVE
        ):
            return _refuse(request, "paired_sell_order_not_active")
        if (
            paired_order.paired_obligation_id != obligation.obligation_id
            or paired_order.lot_id != fill.lot_id
        ):
            return _refuse(request, "paired_sell_order_provenance_mismatch")
        if (
            paired_order.side != "SELL"
            or paired_order.rung_id != obligation.paired_rung_id
            or paired_order.fixed_quote_principal != obligation.fixed_quote_principal
            or not _venue_terms_valid(
                request,
                paired_order.paired_price,
                paired_order.requested_base_quantity,
                side="SELL",
            )
        ):
            return _refuse(request, "paired_sell_order_terms_mismatch")
        # A terminally filled managed order may be composed of several
        # authenticated trade executions. The final FillRecord is only the
        # last trade, while the paired SELL is sized against all net base
        # acquired for the order (including base-asset commissions).
        if paired_order.requested_base_quantity > order.cumulative_net_base_quantity:
            return _refuse(request, "paired_sell_exceeds_net_acquired_base")
        origin_buy_price = _rung_price(request, order.rung_id, "BUY")
        if origin_buy_price <= 0:
            return _refuse(request, "origin_buy_rung_price_unavailable")
        intent = _intent(
            request,
            rung_id=paired_order.rung_id,
            paired_rung_id=paired_order.paired_rung_id,
            role="paired_sell",
            side="SELL",
            price=paired_order.paired_price,
            paired_price=origin_buy_price,
            quantity=paired_order.requested_base_quantity,
            principal=paired_order.fixed_quote_principal,
            cause_id=cause.event_id,
            origin_order_id=fill.order_id,
            lot_id=fill.lot_id,
            obligation_id=obligation.obligation_id,
            fee_asset=fill.fee_asset,
            fee_quantity=fill.fee_quantity,
            net_base_quantity=fill.net_base_quantity,
        )
        return _decision(request, (intent,))

    if fill.side == "SELL":
        if (
            request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
            and safety is not None
        ):
            replacement_allowed = (
                safety.paper_replacement_allowed
                if request.schema_version == "order-decision-input/v3"
                else safety.replacement_allowed
            )
            allowed_classes = (
                safety.paper_allowed_command_classes
                if request.schema_version == "order-decision-input/v3"
                else safety.allowed_command_classes
            )
            if not replacement_allowed or AllowedCommandClass.REPLACEMENT not in allowed_classes:
                return _refuse(request, "safety_policy_blocks_exposure_increasing_replacement")
        if (
            transition_in_progress
            and transition is not None
            and not transition.permissions.replacement_allowed
        ):
            return _refuse(request, "transition_blocks_exposure_increasing_replacement")
        if (
            request.schema_version in {"order-decision-input/v2", "order-decision-input/v3"}
            and not buy_permission
        ):
            return _refuse(request, "adaptation_policy_blocks_exposure_increasing_buy")
        if not fill.paired_obligation_id:
            return _refuse(request, "sell_fill_pair_obligation_missing")
        obligation = _unique(
            projection.pair_obligations,
            lambda item: item.obligation_id == fill.paired_obligation_id,
        )
        if (
            obligation is None
            or obligation.paired_order_id != fill.order_id
            or obligation.lot_id != fill.lot_id
        ):
            return _refuse(request, "sell_fill_pair_obligation_mismatch")
        if (
            order.side != "SELL"
            or order.rung_id != obligation.paired_rung_id
            or order.fixed_quote_principal != obligation.fixed_quote_principal
            or order.paired_obligation_id != obligation.obligation_id
            or not _venue_terms_valid(
                request,
                order.paired_price,
                order.requested_base_quantity,
                side="SELL",
            )
        ):
            return _refuse(request, "sell_fill_order_terms_mismatch")
        if obligation.cumulative_sold_base_quantity != obligation.paired_base_quantity:
            return _refuse(request, "paired_sell_cycle_incomplete")
        if fill.paired_obligation_id != obligation.obligation_id:
            return _refuse(request, "sell_fill_obligation_identity_mismatch")
        cycle = _unique(
            projection.completed_cycles,
            lambda item: item.pair_obligation_id == obligation.obligation_id,
        )
        if cycle is None:
            return _refuse(request, "completed_cycle_identity_missing_or_ambiguous")
        if cycle.cycle_id != content_identity("completed-grid-cycle/v1", obligation.obligation_id):
            return _refuse(request, "completed_cycle_identity_mismatch")
        if cycle.replacement_order_id != content_identity(
            "fixed-principal-replacement/v1", obligation.obligation_id
        ):
            return _refuse(request, "replacement_order_identity_mismatch")
        if (
            projection.last_batch is not None
            and projection.last_batch.replacement_order_binding_evidence is not None
            and projection.last_batch.replacement_order_binding_evidence.cycle_id == cycle.cycle_id
        ):
            return _refuse(request, "replacement_order_already_bound")
        replacement = _unique(
            projection.managed_orders, lambda item: item.order_id == cycle.replacement_order_id
        )
        if (
            not isinstance(replacement, ManagedOrderRecord)
            or replacement.state is not ManagedOrderState.ACTIVE
        ):
            return _refuse(request, "replacement_buy_order_not_active")
        if (replacement.side, replacement.rung_id, replacement.fixed_quote_principal) != (
            "BUY",
            obligation.origin_rung_id,
            obligation.fixed_quote_principal,
        ):
            return _refuse(request, "replacement_buy_order_provenance_mismatch")
        origin_order = _unique(
            projection.managed_orders, lambda item: item.order_id == obligation.origin_order_id
        )
        if not isinstance(origin_order, ManagedOrderRecord):
            return _refuse(request, "replacement_origin_order_missing_or_ambiguous")
        replacement_price = _rung_price(request, replacement.rung_id, "BUY")
        if replacement_price <= 0:
            return _refuse(request, "replacement_buy_rung_price_unavailable")
        if (
            replacement.fixed_quote_principal
            != request.epoch.configuration.fixed_quote_principal.decimal
            or replacement.requested_base_quantity != origin_order.requested_base_quantity
            or replacement.paired_price != origin_order.paired_price
            or not _venue_terms_valid(
                request, replacement_price, replacement.requested_base_quantity, side="BUY"
            )
        ):
            return _refuse(request, "replacement_buy_order_terms_mismatch")
        intent = _intent(
            request,
            rung_id=replacement.rung_id,
            paired_rung_id=replacement.paired_rung_id,
            role="replacement_buy",
            side="BUY",
            price=replacement_price,
            paired_price=replacement.paired_price,
            quantity=replacement.requested_base_quantity,
            principal=replacement.fixed_quote_principal,
            cause_id=cause.event_id,
            origin_order_id=obligation.origin_order_id,
            lot_id=replacement.lot_id,
            obligation_id=obligation.obligation_id,
            cycle_id=cycle.cycle_id,
            fee_asset=fill.fee_asset,
            fee_quantity=fill.fee_quantity,
            net_base_quantity=fill.net_base_quantity,
        )
        return _decision(request, (intent,))
    return _refuse(request, "unsupported_fill_side")


def _rung_price(request: OrderDecisionInput, rung_id: str, side: str) -> Decimal:
    """Resolve requested own-side price from the exact active epoch."""
    prefix, separator, raw_index = rung_id.partition(":")
    if prefix != "rung" or not separator or not raw_index.isdigit():
        return Decimal("0")
    index = int(raw_index)
    if index >= len(request.epoch.plan.rungs):
        return Decimal("0")
    rung = request.epoch.plan.rungs[index]
    price = rung.buy_price if side == "BUY" else rung.sell_price
    if price is None:
        return Decimal("0")
    return price.decimal
