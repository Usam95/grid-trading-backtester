"""Pure local construction of an accepted Engineering Paper order transaction."""

from __future__ import annotations

from dataclasses import dataclass

from gridlab.accounting.allocation import AllocationProjection
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.contracts import (
    CommandAcknowledgement,
    CommandDispatchObservation,
    ManagedCommandIntent,
    VenueOrderState,
)
from gridlab.runtime.paper import (
    PaperExecutionState,
    PaperOrderRequest,
    PaperSimulationEngine,
    PaperSimulationSnapshot,
)
from gridlab.runtime.paper_acceptance import (
    PaperOrderAcceptedTermsV1,
    accept_exact_paper_order,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_transaction import (
    PaperAcceptedOrderTransaction,
    build_paper_accepted_order_transaction,
)


@dataclass(frozen=True, slots=True)
class LocalPaperAcceptance:
    """The local dispatch acknowledgement, accepted terms, and economic post."""

    observation: CommandDispatchObservation
    accepted_terms: PaperOrderAcceptedTermsV1
    transaction: PaperAcceptedOrderTransaction


def build_local_paper_acceptance(
    *,
    command: ManagedCommandIntent,
    prior_snapshot: PaperSimulationSnapshot,
    profile: EngineeringPaperProfile,
    policy: EngineeringPaperExecutionPolicy,
    allocation: AllocationProjection,
    context: EngineeringPaperRunContext,
    dispatched_at: DomainTime,
    processing_position: int,
    venue_minimum_quantity: ExactDecimal,
) -> LocalPaperAcceptance:
    """Simulate one exact v2 order and assemble its transaction without I/O.

    The returned snapshot is the simulator's post-submit checkpoint. The
    caller remains responsible for atomically persisting it with the returned
    allocation batches.
    """
    if command.schema_version != "runtime-command-intent/v2" or command.online_order_intent is None:
        raise ValueError("local Paper acceptance requires an exact v2 command")
    if not isinstance(prior_snapshot, PaperSimulationSnapshot):
        raise TypeError("local Paper acceptance requires a prior simulator snapshot")
    if not isinstance(profile, EngineeringPaperProfile):
        raise TypeError("local Paper acceptance requires the explicit Engineering Paper profile")
    if not isinstance(policy, EngineeringPaperExecutionPolicy):
        raise TypeError("local Paper acceptance requires the explicit Paper policy")
    if not isinstance(context, EngineeringPaperRunContext):
        raise TypeError("local Paper acceptance requires the explicit run context")
    if not isinstance(allocation, AllocationProjection) or not allocation.last_invariants.passed:
        raise ValueError("local Paper acceptance requires a valid canonical allocation")
    if not isinstance(dispatched_at, DomainTime):
        raise TypeError("local Paper acceptance requires a typed dispatch time")
    intent = command.online_order_intent
    if (
        intent.run_context != context
        or context.profile_identity != profile.profile_identity
        or profile.simulator_identity != policy.identity
        or context.base_asset != policy.base_asset
        or context.quote_asset != policy.quote_asset
        or (allocation.run_id, allocation.allocation_id) != (context.run_id, context.allocation_id)
    ):
        raise ValueError("Paper command, context, profile, and policy identities differ")
    if command.price is None:
        raise ValueError("local Paper acceptance requires an exact command price")
    if any(order.order_id == command.managed_order_id for order in prior_snapshot.state.orders):
        raise ValueError("local Paper acceptance refuses a duplicate managed order")
    if prior_snapshot.execution_profile != "ENGINEERING_PAPER":
        raise ValueError("local Paper acceptance requires an Engineering Paper snapshot")
    if (
        prior_snapshot.fee_rate != policy.fee_rate
        or prior_snapshot.fee_asset != policy.fee_asset
        or prior_snapshot.base_asset != policy.base_asset
        or prior_snapshot.quote_asset != policy.quote_asset
        or prior_snapshot.market_data_policy_identity != profile.market_data_policy_identity
        or prior_snapshot.state.participation_cap != policy.participation_cap
    ):
        raise ValueError("prior snapshot assumptions differ from the explicit Paper policy")

    simulator = PaperSimulationEngine.restore(
        prior_snapshot,
        max_open_orders=policy.max_open_orders,
    )
    submitted = simulator.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id=command.managed_order_id,
            symbol=context.symbol,
            side=command.side,
            quantity=command.quantity.decimal,
            limit_price=command.price.decimal,
            submitted_at=dispatched_at,
            queue_ahead=policy.queue_ahead,
            strategy_intent_id=command.strategy_intent_id,
            epoch_id=intent.grid_plan_epoch_id,
            rung_id=intent.rung_id,
            paired_rung_id=intent.paired_rung_id,
        )
    )
    if (
        submitted.schema_version != "paper-order-record/v2"
        or submitted.state is not PaperExecutionState.ACKNOWLEDGED
        or submitted.accepted_order_id is None
        or submitted.accepted_price is None
        or submitted.accepted_quantity is None
    ):
        raise ValueError("local Paper simulator did not accept the requested order")
    observation = CommandDispatchObservation(
        schema_version="runtime-command-dispatch-observation/v1",
        command_id=command.command_id,
        managed_order_id=command.managed_order_id,
        acknowledgement=CommandAcknowledgement.ACCEPTED,
        venue_order_id=submitted.accepted_order_id,
        venue_order_state=VenueOrderState.OPEN,
        observed_at=dispatched_at,
        reason="engineering_paper_simulator_accepted",
        attempt_number=1,
    )
    accepted = accept_exact_paper_order(
        command=command,
        observation=observation,
        accepted_price=ExactDecimal.parse(str(submitted.accepted_price), kind="price"),
        accepted_base_quantity=ExactDecimal.parse(
            str(submitted.accepted_quantity), kind="base_quantity"
        ),
    )
    transaction = build_paper_accepted_order_transaction(
        command=command,
        accepted=accepted,
        profile=profile,
        policy=policy,
        allocation=allocation,
        snapshot=simulator.snapshot(),
        processing_position=processing_position,
        venue_minimum_quantity=venue_minimum_quantity,
    )
    return LocalPaperAcceptance(observation, accepted, transaction)
