"""Pure accepted-order transaction assembly for Engineering Paper.

The caller persists the returned snapshot and allocation batches inside its
existing SQLite transaction. This module performs no I/O and applies no
economic effects itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from gridlab.accounting.allocation import AllocationProjection, PostingBatch
from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import ManagedCommandIntent
from gridlab.runtime.paper import (
    PaperExecutionState,
    PaperSimulationSnapshot,
)
from gridlab.runtime.paper_acceptance import PaperOrderAcceptedTermsV1
from gridlab.runtime.paper_economics import accepted_order_posting
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy


@dataclass(frozen=True, slots=True)
class PaperAcceptedOrderTransaction:
    """One validated simulator checkpoint plus canonical allocation postings."""

    transaction_id: str
    accepted_terms_id: str
    policy_identity: str
    snapshot: PaperSimulationSnapshot
    allocation_batches: tuple[PostingBatch, ...]


def build_paper_accepted_order_transaction(
    *,
    command: ManagedCommandIntent,
    accepted: PaperOrderAcceptedTermsV1,
    profile: EngineeringPaperProfile,
    policy: EngineeringPaperExecutionPolicy,
    allocation: AllocationProjection,
    snapshot: PaperSimulationSnapshot,
    processing_position: int,
    venue_minimum_quantity: ExactDecimal,
) -> PaperAcceptedOrderTransaction:
    """Validate and assemble accepted Paper effects without writing or applying them."""
    if command.schema_version != "runtime-command-intent/v2" or command.online_order_intent is None:
        raise ValueError("accepted Paper transaction requires an exact v2 command")
    if not isinstance(accepted, PaperOrderAcceptedTermsV1):
        raise TypeError("accepted Paper transaction requires canonical accepted terms")
    if not isinstance(profile, EngineeringPaperProfile):
        raise TypeError(
            "accepted Paper transaction requires the explicit Engineering Paper profile"
        )
    if not isinstance(policy, EngineeringPaperExecutionPolicy):
        raise TypeError("accepted Paper transaction requires the explicit Paper policy")
    if not isinstance(snapshot, PaperSimulationSnapshot):
        raise TypeError("accepted Paper transaction requires a simulator snapshot")
    if not isinstance(allocation, AllocationProjection) or not allocation.last_invariants.passed:
        raise ValueError("accepted Paper transaction requires a valid canonical allocation")

    intent = command.online_order_intent
    context = intent.run_context
    if (
        accepted.command_id != command.command_id
        or accepted.strategy_intent_id != command.strategy_intent_id
        or accepted.managed_order_id != command.managed_order_id
        or accepted.online_order_intent != intent
        or accepted.accepted_price != command.price
        or accepted.accepted_base_quantity != command.quantity
        or command.active_epoch_id != intent.grid_plan_epoch_id
    ):
        raise ValueError("accepted terms do not match exact command identity and terms")
    if (
        policy.evidence_authority != "NON_QUALIFYING"
        or policy.base_asset != context.base_asset
        or policy.quote_asset != context.quote_asset
        or profile.profile_identity != context.profile_identity
        or profile.simulator_identity != policy.identity
        or profile.market_data_policy_identity != snapshot.market_data_policy_identity
        or (allocation.run_id, allocation.allocation_id) != (context.run_id, context.allocation_id)
    ):
        raise ValueError("Paper profile or policy does not match the non-qualifying run")
    if (
        snapshot.schema_version != "paper-simulation-snapshot/v2"
        or snapshot.execution_profile != "ENGINEERING_PAPER"
        or snapshot.fee_rate != policy.fee_rate
        or snapshot.fee_asset != policy.fee_asset
        or snapshot.base_asset != policy.base_asset
        or snapshot.quote_asset != policy.quote_asset
        or snapshot.state.participation_cap != policy.participation_cap
    ):
        raise ValueError("Paper snapshot assumptions differ from the explicit policy")

    matching = [
        order for order in snapshot.state.orders if order.order_id == command.managed_order_id
    ]
    if len(matching) != 1:
        raise ValueError("Paper snapshot must contain exactly one accepted managed order")
    order = matching[0]
    acceptance_evidence = tuple(
        reference
        for reference in order.acknowledgements
        if reference.kind.value == "ORDER_ACCEPTANCE"
    )
    if (
        order.schema_version != "paper-order-record/v2"
        or order.execution_mode != "PAPER_SIMULATED"
        or order.state is not PaperExecutionState.ACKNOWLEDGED
        or order.accepted_order_id != accepted.venue_order_id
        or order.symbol != context.symbol
        or order.side != command.side
        or order.quantity != accepted.accepted_base_quantity.decimal
        or order.limit_price != accepted.accepted_price.decimal
        or order.strategy_intent_id != accepted.strategy_intent_id
        or order.epoch_id != intent.grid_plan_epoch_id
        or order.rung_id != intent.rung_id
        or order.paired_rung_id != intent.paired_rung_id
        or len(acceptance_evidence) != 1
        or acceptance_evidence[0].event_time != accepted.accepted_at
        or acceptance_evidence[0].event_id != accepted.venue_order_id
    ):
        raise ValueError(
            "Paper snapshot order differs from exact accepted identity, terms, or time"
        )
    allocation_posting = accepted_order_posting(
        command=command,
        accepted=accepted,
        allocation=allocation,
        policy=policy,
        processing_position=processing_position,
        venue_minimum_quantity=venue_minimum_quantity,
    )
    batches = tuple(
        batch
        for batch in (allocation_posting.managed_order_batch, allocation_posting.binding_batch)
        if batch is not None
    )
    if not batches:
        raise ValueError("accepted Paper transaction requires canonical allocation evidence")
    if any(
        batch.run_id != context.run_id
        or batch.allocation_id != context.allocation_id
        or any(item.grid_plan_epoch_id != intent.grid_plan_epoch_id for item in batch.postings)
        or (
            batch.managed_order_evidence is not None
            and batch.managed_order_evidence.grid_plan_epoch_id != intent.grid_plan_epoch_id
        )
        or (
            batch.paired_order_binding_evidence is not None
            and batch.paired_order_binding_evidence.grid_plan_epoch_id != intent.grid_plan_epoch_id
        )
        or (
            batch.replacement_order_binding_evidence is not None
            and batch.replacement_order_binding_evidence.grid_plan_epoch_id
            != intent.grid_plan_epoch_id
        )
        for batch in batches
    ):
        raise ValueError("allocation batches do not match the accepted run and grid plan epoch")

    transaction_id = content_identity(
        "engineering-paper-accepted-order-transaction/v1",
        {
            "accepted_terms_id": accepted.accepted_terms_id,
            "policy_identity": policy.identity,
            "snapshot": snapshot,
            "allocation_batches": batches,
        },
    )
    return PaperAcceptedOrderTransaction(
        transaction_id=transaction_id,
        accepted_terms_id=accepted.accepted_terms_id,
        policy_identity=policy.identity,
        snapshot=snapshot,
        allocation_batches=batches,
    )
