"""Exact decision adapter for the isolated Engineering Paper runtime.

This module adapts canonical requested orders only. It does not dispatch orders,
accept venue terms, or create accounting effects.
"""

from __future__ import annotations

from dataclasses import dataclass

from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import (
    DecisionKind,
    ExactOrderIntent,
    OrderDecision,
    OrderDecisionInput,
    _refuse as canonical_refuse,
    decide_fill_reaction,
    decide_initial_orders,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import GridPlanEpoch
from gridlab.runtime.engineering_context import (
    CanonicalOnlineOrderIntentV1,
    EngineeringPaperRunContext,
)
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.contracts import (
    CommandIntentKind,
    ManagedCommandIntent,
    RuntimeSeed,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.canonical.safety import (
    EngineeringPaperSafetyEvaluationV1,
    EvidenceCondition,
)


@dataclass(frozen=True, slots=True)
class OnlineOrderIntentBinding:
    """Preserve the strategy-intent identity beside its runtime intent."""

    strategy_intent_id: str
    intent: CanonicalOnlineOrderIntentV1

    def __post_init__(self) -> None:
        if not self.strategy_intent_id.startswith("sha256:"):
            raise ValueError("strategy intent identity must be a content identity")


@dataclass(frozen=True, slots=True)
class OnlineOrderDecisionResult:
    """Decision and any safely mapped Engineering Paper order intents."""

    seed_identity: str
    run_context_identity: str
    epoch_identity: str
    allocation_identity: str
    decision: OrderDecision
    intents: tuple[OnlineOrderIntentBinding, ...]
    refusal_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "intents", tuple(self.intents))
        if self.refusal_reason is not None and self.intents:
            raise ValueError("refused online decisions cannot expose executable intents")


def decide_online_orders(
    *,
    seed: RuntimeSeed,
    profile: EngineeringPaperProfile,
    run_context: EngineeringPaperRunContext,
    request: OrderDecisionInput,
    correlation_id: str | None,
    active_epoch: GridPlanEpoch | None = None,
    decision_time: DomainTime | None = None,
    journal_position: int | None = None,
) -> OnlineOrderDecisionResult:
    """Run Ticket 117's exact producer after binding all declared identities.

    The runtime supplies correlation identity. Managed-order identity is derived
    from the accepted canonical decision identity by the v2 identity contract.
    Missing economic provenance or any context mismatch returns a refusal.
    """
    durable_active_epoch = seed.active_epoch if active_epoch is None else active_epoch
    refusal = _binding_refusal(
        seed,
        profile,
        run_context,
        request,
        active_epoch=durable_active_epoch,
        decision_time=decision_time,
        journal_position=journal_position,
    )
    if refusal is not None:
        return _result(
            seed,
            run_context,
            request,
            _refused(request, refusal),
            (),
            refusal,
            active_epoch=durable_active_epoch,
        )

    if request.cause.kind is DecisionKind.INITIAL:
        decision = decide_initial_orders(request)
    elif request.cause.kind is DecisionKind.FILL:
        decision = decide_fill_reaction(request)
    else:  # defensive against future DecisionKind additions
        decision = _refused(request, "unsupported_online_decision_cause")
    if decision.refusal_reason is not None:
        return _result(
            seed,
            run_context,
            request,
            decision,
            (),
            decision.refusal_reason,
            active_epoch=durable_active_epoch,
        )
    if not correlation_id or not correlation_id.startswith("sha256:"):
        return _result(
            seed,
            run_context,
            request,
            decision,
            (),
            "online_correlation_identity_required",
            active_epoch=durable_active_epoch,
        )

    mapped: list[OnlineOrderIntentBinding] = []
    try:
        for requested in decision.intents:
            mapped.append(
                _map_intent(
                    requested,
                    context=run_context,
                    quantity_step=durable_active_epoch.venue_rules.step_size,
                    correlation_id=correlation_id,
                )
            )
    except ValueError as exc:
        return _result(
            seed,
            run_context,
            request,
            decision,
            (),
            str(exc),
            active_epoch=durable_active_epoch,
        )
    return _result(
        seed,
        run_context,
        request,
        decision,
        tuple(mapped),
        None,
        active_epoch=durable_active_epoch,
    )


def to_managed_command_intents(
    result: OnlineOrderDecisionResult,
) -> tuple[ManagedCommandIntent, ...]:
    """Convert mapped canonical orders to provenance-bearing runtime commands."""
    if result.refusal_reason is not None or result.decision.refusal_reason is not None:
        raise ValueError("cannot convert a refused online order decision")
    if tuple(item.strategy_intent_id for item in result.intents) != tuple(
        item.strategy_intent_id for item in result.decision.intents
    ):
        raise ValueError("mapped online intents do not match the exact decision")
    return tuple(
        ManagedCommandIntent(
            schema_version="runtime-command-intent/v2",
            environment="ENGINEERING_PAPER",
            command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
            causation_id=binding.intent.causation_id,
            correlation_id=binding.intent.correlation_id,
            active_epoch_id=binding.intent.grid_plan_epoch_id,
            proposed_epoch_id=None,
            managed_order_id=binding.intent.managed_order_id,
            side=binding.intent.side,
            quantity=binding.intent.base_quantity,
            price=binding.intent.limit_price,
            order_style="LIMIT",
            strategy_intent_id=binding.strategy_intent_id,
            online_order_intent=binding.intent,
            exact_order_intent=requested,
        )
        for requested, binding in zip(result.decision.intents, result.intents, strict=True)
    )


def _binding_refusal(
    seed: RuntimeSeed,
    profile: EngineeringPaperProfile,
    context: EngineeringPaperRunContext,
    request: OrderDecisionInput,
    *,
    active_epoch: GridPlanEpoch,
    decision_time: DomainTime | None,
    journal_position: int | None,
) -> str | None:
    if request.schema_version not in {
        "order-decision-input/v2",
        "order-decision-input/v3",
    }:
        return "online_safety_evaluation_required"
    if request.schema_version == "order-decision-input/v2":
        if request.safety_evaluation != seed.safety:
            return "online_safety_evaluation_mismatch"
    else:
        if seed.environment != "ENGINEERING_PAPER":
            return "online_paper_environment_mismatch"
        paper_safety = request.safety_evaluation
        if type(paper_safety) is not EngineeringPaperSafetyEvaluationV1:
            return "online_paper_safety_evaluation_required"
        if decision_time is None or journal_position is None or journal_position <= 0:
            return "online_paper_safety_position_required"
        if paper_safety.paper_decision_time != decision_time:
            return "online_paper_decision_time_mismatch"
        evidence = paper_safety.execution_evidence
        if evidence.runtime_journal_position != journal_position:
            return "online_paper_journal_position_mismatch"
        if evidence.run_context_fingerprint != context.identity:
            return "online_paper_run_context_mismatch"
        if evidence.profile_fingerprint != profile.profile_identity:
            return "online_paper_profile_mismatch"
        if evidence.policy_fingerprint != profile.simulator_identity:
            return "online_paper_policy_mismatch"
        if evidence.market_policy_fingerprint != profile.market_data_policy_identity:
            return "online_paper_market_policy_mismatch"
        if evidence.market_generation != request.cause.generation_id:
            return "online_paper_market_generation_mismatch"
        if evidence.allocation_fingerprint != request.allocation.fingerprint:
            return "online_paper_allocation_mismatch"
        if evidence.condition_at(decision_time) is not EvidenceCondition.HEALTHY:
            return "online_paper_execution_evidence_not_fresh"
    if context.profile_identity != profile.profile_identity:
        return "online_profile_identity_mismatch"
    if context.strategy_configuration_identity != profile.strategy_configuration_identity:
        return "online_profile_configuration_identity_mismatch"
    if seed.run_id != context.run_id or request.run_id != context.run_id:
        return "online_run_identity_mismatch"
    if request.epoch != active_epoch:
        return "online_active_epoch_mismatch"
    configuration = active_epoch.configuration
    if context.strategy_configuration_identity != configuration.configuration_id:
        return "online_configuration_identity_mismatch"
    if (context.symbol, context.base_asset, context.quote_asset) != (
        configuration.symbol,
        configuration.base_asset,
        configuration.quote_asset,
    ):
        return "online_asset_identity_mismatch"
    if not (context.allocation_id == request.allocation_id == request.allocation.allocation_id):
        return "online_allocation_identity_mismatch"
    if request.allocation.run_id != seed.run_id:
        return "online_allocation_run_identity_mismatch"
    if request.epoch.epoch_id != active_epoch.epoch_id:
        return "online_epoch_identity_mismatch"
    return None


def _map_intent(
    requested: ExactOrderIntent,
    *,
    context: EngineeringPaperRunContext,
    quantity_step: ExactDecimal,
    correlation_id: str,
) -> OnlineOrderIntentBinding:
    if requested.run_id != context.run_id:
        raise ValueError("online_intent_run_identity_mismatch")
    if requested.allocation_id != context.allocation_id:
        raise ValueError("online_intent_allocation_identity_mismatch")
    role_by_exact_role = {
        "initial_buy": "origin_buy",
        "initial_sell": "seeded_sell",
        "paired_sell": "paired_sell",
        "replacement_buy": "origin_buy",
    }
    role = role_by_exact_role.get(requested.role)
    if role is None:
        raise ValueError(f"online_exact_role_unsupported:{requested.role}")
    managed_order_id = content_identity(
        "managed-order-identity/v2",
        {
            "run_context_id": context.identity,
            "strategy_intent_id": requested.strategy_intent_id,
        },
    )
    intent = CanonicalOnlineOrderIntentV1(
        run_context=context,
        grid_plan_epoch_id=requested.epoch_id,
        rung_id=requested.rung_id,
        paired_rung_id=requested.paired_rung_id,
        managed_order_id=managed_order_id,
        role=role,
        side=requested.side,
        base_quantity=requested.base_quantity,
        limit_price=requested.price,
        fixed_quote_principal=requested.fixed_quote_principal,
        venue_quantity_step=quantity_step,
        causation_id=requested.cause_id,
        correlation_id=correlation_id,
        origin_order_id=requested.origin_order_id,
        inventory_lot_id=requested.lot_id,
        paired_obligation_id=requested.paired_obligation_id,
        paired_cycle_id=requested.cycle_id,
    )
    return OnlineOrderIntentBinding(
        strategy_intent_id=requested.strategy_intent_id,
        intent=intent,
    )


def _result(
    seed: RuntimeSeed,
    context: EngineeringPaperRunContext,
    request: OrderDecisionInput,
    decision: OrderDecision,
    intents: tuple[OnlineOrderIntentBinding, ...],
    refusal_reason: str | None,
    *,
    active_epoch: GridPlanEpoch | None = None,
) -> OnlineOrderDecisionResult:
    return OnlineOrderDecisionResult(
        seed_identity=seed.seed_id,
        run_context_identity=context.identity,
        epoch_identity=(active_epoch or seed.active_epoch).epoch_id,
        allocation_identity=request.allocation.fingerprint,
        decision=decision,
        intents=intents,
        refusal_reason=refusal_reason,
    )


def _refused(request: OrderDecisionInput, reason: str) -> OrderDecision:
    return canonical_refuse(request, reason)
