"""Translate one exact, non-qualifying Engineering Paper fill to allocation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    PostingBatch,
    ReservationState,
    cumulative_grid_fill_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import (
    BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
    BinanceAggregateTradeObservationRecord,
)
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.contracts import ManagedCommandIntent
from gridlab.runtime.paper import (
    PaperEvidenceKind,
    PaperExecutionState,
    PaperFillRecord,
    PaperSimulationEngine,
    PaperSimulationSnapshot,
)
from gridlab.runtime.paper_acceptance import PaperOrderAcceptedTermsV1
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_snapshot_codec import encode_snapshot
from gridlab.runtime.paper_store import _OwnedPaperMarketTransition


def _quantity(value: Decimal) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind="native_asset_quantity")


@dataclass(frozen=True, slots=True)
class _ExternalPaperFillPrior:
    snapshot: PaperSimulationSnapshot
    identity: str


def paper_fill_batch(
    *,
    fill: PaperFillRecord,
    accepted: PaperOrderAcceptedTermsV1,
    command: ManagedCommandIntent,
    profile: EngineeringPaperProfile,
    policy: EngineeringPaperExecutionPolicy,
    allocation: AllocationProjection,
    market: BinanceAggregateTradeObservationRecord,
    expected_generation_identity: str,
    prior_snapshot: PaperSimulationSnapshot,
    prior_snapshot_identity: str,
    processing_position: int,
) -> PostingBatch:
    """Build a canonical fill batch after binding all Paper and market identities.

    This function is deliberately pure. It supports a single full fill and raises
    before producing evidence when any identity, fee, or trade-through check fails.
    """
    return _build_paper_fill_batch(
        fill=fill,
        accepted=accepted,
        command=command,
        profile=profile,
        policy=policy,
        allocation=allocation,
        market=market,
        expected_generation_identity=expected_generation_identity,
        prior=_ExternalPaperFillPrior(prior_snapshot, prior_snapshot_identity),
        processing_position=processing_position,
    )


def _paper_fill_batch_from_owned_transition(
    *,
    fill: PaperFillRecord,
    accepted: PaperOrderAcceptedTermsV1,
    command: ManagedCommandIntent,
    profile: EngineeringPaperProfile,
    policy: EngineeringPaperExecutionPolicy,
    allocation: AllocationProjection,
    market: BinanceAggregateTradeObservationRecord,
    expected_generation_identity: str,
    transition: _OwnedPaperMarketTransition,
    processing_position: int,
) -> PostingBatch:
    transition.assert_bound(fill, market)
    return _build_paper_fill_batch(
        fill=fill,
        accepted=accepted,
        command=command,
        profile=profile,
        policy=policy,
        allocation=allocation,
        market=market,
        expected_generation_identity=expected_generation_identity,
        prior=transition,
        processing_position=processing_position,
    )


def _build_paper_fill_batch(
    *,
    fill: PaperFillRecord,
    accepted: PaperOrderAcceptedTermsV1,
    command: ManagedCommandIntent,
    profile: EngineeringPaperProfile,
    policy: EngineeringPaperExecutionPolicy,
    allocation: AllocationProjection,
    market: BinanceAggregateTradeObservationRecord,
    expected_generation_identity: str,
    prior: _ExternalPaperFillPrior | _OwnedPaperMarketTransition,
    processing_position: int,
) -> PostingBatch:
    prior_snapshot = prior.snapshot
    prior_snapshot_identity = (
        prior.identity if isinstance(prior, _ExternalPaperFillPrior) else prior.snapshot_identity
    )
    if command.schema_version != "runtime-command-intent/v2" or command.online_order_intent is None:
        raise ValueError("Paper fill requires a persisted v2 canonical command")
    intent = command.online_order_intent
    context = intent.run_context
    if (
        command.command_id != accepted.command_id
        or command.managed_order_id != accepted.managed_order_id
        or command.strategy_intent_id != accepted.strategy_intent_id
        or intent != accepted.online_order_intent
        or command.active_epoch_id != intent.grid_plan_epoch_id
        or command.side != fill_side(fill, command)
    ):
        raise ValueError("Paper fill, accepted terms, and command identities differ")
    if policy.evidence_authority != "NON_QUALIFYING":
        raise ValueError("Paper execution policy must remain non-qualifying")
    if (
        profile.profile_identity != context.profile_identity
        or profile.simulator_identity != policy.identity
        or profile.market_data_policy_identity != market.policy_identity
        or policy.base_asset != context.base_asset
        or policy.quote_asset != context.quote_asset
        or context.symbol != market.observation.aggregate_trade.symbol
    ):
        raise ValueError(
            "Paper profile, execution, or market policy differs from the canonical run"
        )
    if (
        not expected_generation_identity
        or market.generation.source_identity != expected_generation_identity
    ):
        raise ValueError("market generation differs from the admitted Paper run generation")
    if not isinstance(prior_snapshot, PaperSimulationSnapshot):
        raise ValueError("Paper fill requires the exact persisted prior simulator snapshot")
    if prior_snapshot.schema_version != "paper-simulation-snapshot/v2":
        raise ValueError("Paper fill requires a versioned Engineering Paper snapshot")
    if isinstance(prior, _ExternalPaperFillPrior):
        try:
            snapshot_payload = encode_snapshot(prior_snapshot)
            snapshot_identity = json.loads(snapshot_payload)["identity"]
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("prior Paper simulator snapshot is not canonical") from exc
        if not prior_snapshot_identity or snapshot_identity != prior_snapshot_identity:
            raise ValueError("prior Paper snapshot identity differs from persisted evidence")
    if (
        prior_snapshot.execution_profile != "ENGINEERING_PAPER"
        or prior_snapshot.fee_rate != policy.fee_rate
        or prior_snapshot.fee_asset != policy.fee_asset
        or prior_snapshot.base_asset != policy.base_asset
        or prior_snapshot.quote_asset != policy.quote_asset
        or prior_snapshot.market_data_policy_identity != profile.market_data_policy_identity
        or prior_snapshot.state.participation_cap != policy.participation_cap
    ):
        raise ValueError("prior Paper snapshot assumptions differ from the run policy")
    if processing_position <= allocation.processing_position:
        raise ValueError("fill processing position must advance the allocation projection")

    if fill.schema_version != "paper-fill-record/v1" or fill.execution_mode != "PAPER_SIMULATED":
        raise ValueError("unsupported or non-Paper fill record")
    if fill.state is not PaperExecutionState.FILLED:
        raise ValueError("partial_grid_fills_are_not_supported")
    if fill.order_id != command.managed_order_id:
        raise ValueError("Paper fill order identity differs from the accepted managed order")
    if fill.quantity != accepted.accepted_base_quantity.decimal:
        raise ValueError("Paper fill quantity must equal the exact accepted full quantity")
    observation = market.observation
    trade = observation.aggregate_trade
    if (
        market.generation.source_name != "binance-public"
        or market.generation.continuity != "new"
        or market.generation.predecessor_identity is not None
        or market.generation.ended_at is not None
        or observation.schema_version != "binance-aggregate-trade-rest-observation/v2"
        or observation.endpoint != BINANCE_AGGREGATE_TRADES_REST_ENDPOINT
    ):
        raise ValueError("market evidence is not a supported REST-reconciled aggregate trade")
    if trade.symbol != context.symbol or Decimal(trade.quantity) <= 0:
        raise ValueError("aggregate trade does not match the canonical Paper market")
    try:
        source_row = json.loads(observation.source_row_payload)
    except (TypeError, ValueError) as exc:
        raise ValueError("REST aggregate trade source row is not valid JSON") from exc
    expected_row = {
        "a": trade.aggregate_id,
        "p": trade.price,
        "q": trade.quantity,
        "f": trade.first_trade_id,
        "l": trade.last_trade_id,
        "T": int(trade.trade_time.value.timestamp() * 1000),
        "m": trade.buyer_is_maker,
        "M": trade.is_best_match,
    }
    if not isinstance(source_row, dict) or any(
        type(source_row.get(key)) is not type(value) or source_row.get(key) != value
        for key, value in expected_row.items()
    ):
        raise ValueError("REST aggregate trade source row differs from its normalized trade")
    if not market.policy_identity.startswith("sha256:"):
        raise ValueError("REST aggregate trade policy identity is malformed")
    trade_price = Decimal(trade.price)
    accepted_price = accepted.accepted_price.decimal
    if fill.price != trade_price:
        raise ValueError("Paper fill execution price differs from its aggregate trade evidence")
    crossed = (
        trade_price < accepted_price if command.side == "BUY" else trade_price > accepted_price
    )
    if not crossed:
        raise ValueError("aggregate trade did not trade through the accepted limit price")
    reference = _single_trade_reference(fill)
    details = dict(reference.details)
    reconciliation_id = content_identity(
        "paper-aggregate-trade-reconciliation-evidence/v1",
        {
            "policy_identity": market.policy_identity,
            "generation_identity": market.generation.source_identity,
            "request_identity": observation.request_identity,
            "page_identity": observation.page_identity,
            "aggregate_trade_identity": trade.normalized_content_identity,
        },
    )
    if (
        reference.event_id != trade.source_event_key
        or reference.source_event_key != trade.source_event_key
        or reference.source_sequence != trade.aggregate_id
        or reference.event_time != trade.trade_time
        or details.get("market_data_generation_identity") != market.generation.source_identity
        or details.get("source_policy_identity") != market.policy_identity
        or details.get("reconciliation_identity") != reconciliation_id
    ):
        raise ValueError("Paper fill evidence IDs do not bind the REST observation")
    expected_fill_id = content_identity(
        "paper-fill-record/v1", {"order_id": fill.order_id, "event": reference.evidence_id}
    )
    if fill.fill_id != expected_fill_id:
        raise ValueError("Paper fill identity differs from its exact evidence reference")
    order = allocation.managed_order(accepted.venue_order_id)
    active_reservations = tuple(
        item
        for item in allocation.reservations
        if item.order_id == accepted.venue_order_id and item.state is ReservationState.ACTIVE
    )
    if len(active_reservations) != 1:
        raise ValueError("accepted Paper fill requires one active canonical reservation")
    reservation = active_reservations[0]
    expected_reservation_asset = policy.quote_asset if command.side == "BUY" else policy.base_asset
    if (
        reservation.grid_plan_epoch_id != intent.grid_plan_epoch_id
        or reservation.native_asset != expected_reservation_asset
    ):
        raise ValueError("accepted Paper reservation differs from the exact order identity")
    expected_lot_id = intent.inventory_lot_id
    if intent.role == "origin_buy" and intent.paired_cycle_id is None:
        expected_lot_id = content_identity(
            "engineering-paper-inventory-lot/v1",
            {"paper_venue_order_id": accepted.venue_order_id},
        )
    if (
        allocation.run_id != context.run_id
        or allocation.allocation_id != context.allocation_id
        or order.grid_plan_epoch_id != intent.grid_plan_epoch_id
        or order.rung_id != intent.rung_id
        or order.side != intent.side
        or order.base_asset != policy.base_asset
        or order.quote_asset != policy.quote_asset
        or order.requested_base_quantity != accepted.accepted_base_quantity.decimal
        or expected_lot_id is None
        or order.lot_id != expected_lot_id
        or order.paired_obligation_id != intent.paired_obligation_id
        or order.state not in {ManagedOrderState.ACTIVE, ManagedOrderState.PARTIALLY_FILLED}
    ):
        raise ValueError("accepted venue order is not bound to the canonical allocation projection")
    if intent.role == "paired_sell":
        obligation = next(
            (
                item
                for item in allocation.pair_obligations
                if item.obligation_id == intent.paired_obligation_id
            ),
            None,
        )
        if obligation is None or obligation.paired_order_id != accepted.venue_order_id:
            raise ValueError("accepted venue order is not bound to its paired rung obligation")

    # External fills must be replayed; the owned path binds the actual transition.
    prior_order = next(
        (item for item in prior_snapshot.state.orders if item.order_id == command.managed_order_id),
        None,
    )
    if (
        prior_order is None
        or prior_order.schema_version != "paper-order-record/v2"
        or prior_order.accepted_order_id != accepted.venue_order_id
        or prior_order.strategy_intent_id != accepted.strategy_intent_id
        or prior_order.epoch_id != intent.grid_plan_epoch_id
        or prior_order.rung_id != intent.rung_id
        or prior_order.side != command.side
        or prior_order.quantity != accepted.accepted_base_quantity.decimal
        or prior_order.limit_price != accepted.accepted_price.decimal
        or prior_order.state is not PaperExecutionState.ACKNOWLEDGED
    ):
        raise ValueError("prior Paper snapshot does not contain this exact accepted open order")
    if isinstance(prior, _ExternalPaperFillPrior):
        try:
            replay_engine = PaperSimulationEngine.restore(
                prior_snapshot,
                max_open_orders=policy.max_open_orders,
            )
            replayed_fills = replay_engine.process_market_event(market)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "prior Paper snapshot cannot deterministically process this market event"
            ) from exc
        if replayed_fills != (fill,):
            raise ValueError("Paper fill differs from deterministic prior-snapshot replay")
    else:
        prior.assert_bound(fill, market)

    quantity = fill.quantity
    quote = quantity * fill.price
    fee_basis = quantity if policy.fee_asset == policy.base_asset else quote
    expected_fee = fee_basis * policy.fee_rate
    if not fill.fee.is_finite() or fill.fee != expected_fee:
        raise ValueError("Paper fill fee differs from the configured fee asset policy")
    fill_id = content_identity(
        "engineering-paper-canonical-fill/v1",
        {"paper_fill_id": fill.fill_id, "accepted_terms_id": accepted.accepted_terms_id},
    )
    source_id = content_identity("engineering-paper-fill-posting/v1", fill_id)
    return cumulative_grid_fill_batch(
        run_id=context.run_id,
        allocation_id=context.allocation_id,
        grid_plan_epoch_id=intent.grid_plan_epoch_id,
        source_event_id=source_id,
        event_time=reference.event_time,
        processing_position=processing_position,
        side=command.side,
        base_asset=policy.base_asset,
        quote_asset=policy.quote_asset,
        base_quantity=_quantity(quantity),
        quote_quantity=_quantity(quote),
        fee_asset=policy.fee_asset,
        fee_quantity=_quantity(fill.fee),
        order_id=accepted.venue_order_id,
        fill_id=fill_id,
        lot_id=order.lot_id,
        origin_epoch_id=order.grid_plan_epoch_id,
        order_state=ManagedOrderState.FILLED,
        paired_obligation_id=order.paired_obligation_id,
        reservation_obligation_id=reservation.obligation_id,
        reservation_quantity=_quantity(reservation.quantity),
        bootstrap_requirement_release_quantity=(
            _quantity(reservation.quantity) if command.side == "SELL" else None
        ),
    )


def _single_trade_reference(fill: PaperFillRecord):
    if len(fill.evidence) != 1:
        raise ValueError("Paper full fill requires exactly one REST trade evidence reference")
    reference = fill.evidence[0]
    if (
        reference.kind is not PaperEvidenceKind.TRADE
        or reference.schema_version != "paper-evidence-reference/v2"
    ):
        raise ValueError("Paper full fill requires typed REST aggregate trade evidence")
    return reference


def fill_side(fill: PaperFillRecord, command: ManagedCommandIntent) -> str:
    """The fill schema carries no side; command identity is the sole source."""
    if fill.order_id != command.managed_order_id:
        raise ValueError("Paper fill does not belong to this managed command")
    return command.side
