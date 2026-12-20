"""Translate a reconciled campaign snapshot into canonical transition inputs."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState as State,
    ReservationState,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import (
    AdaptationObservation,
    PriorDecisionEvidence,
    decide_adaptation,
)
from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
from gridlab.canonical.epoch_transition import (
    EpochTransitionFacts,
    LateFillPosting,
    ManagedOrderState,
    OldEpochOrder,
)
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import (
    ActivationGateOutcome,
    BootstrapEvidence,
    PlanAdmissionContext,
    _ReservedAdmission,
    derive_initial_epoch_with_economic_diagnostic,
)
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.plan import GridPlanEpoch
from gridlab.canonical.safety import (
    AllowedCommandClass,
    ClockEvidence,
    EvidenceClass,
    SafetyEvaluation,
    SafetyPosture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_campaign_settlement import TestnetCampaignCheckpoint
from gridlab.runtime.testnet_campaign_strategy import (
    CampaignDecisionSafety,
    CampaignLossBaselines,
    build_campaign_decision_safety,
    validate_pinned_venue_rules_refresh,
)
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_symbol_decisions import TestnetGridProposal


def range_retirement_allowed(safety: SafetyEvaluation) -> bool:
    """An exhausted source may retire obsolete BUYs, never grant new exposure."""
    allowed = set(safety.allowed_command_classes)
    return (
        safety.posture is SafetyPosture.REDUCE_ONLY
        and safety.reason_codes == ("range_exhausted",)
        and len(safety.hazards) == 1
        and safety.hazards[0].code == "range_exhausted"
        and safety.hazards[0].posture is SafetyPosture.REDUCE_ONLY
        and not (
            safety.global_stop_latched or safety.daily_loss_latched or safety.run_drawdown_latched
        )
        and not safety.placement_allowed
        and safety.replacement_allowed
        and AllowedCommandClass.PLACEMENT not in allowed
        and AllowedCommandClass.EXPOSURE_INCREASING not in allowed
        and {
            AllowedCommandClass.CANCELLATION,
            AllowedCommandClass.RECONCILIATION,
            AllowedCommandClass.INVENTORY_REDUCING,
            AllowedCommandClass.REPLACEMENT,
        }
        <= allowed
    )


def successor_authority(safety: SafetyEvaluation) -> bool:
    return (
        safety.posture is SafetyPosture.NORMAL
        and safety.placement_allowed
        and safety.replacement_allowed
        and not (
            safety.global_stop_latched or safety.daily_loss_latched or safety.run_drawdown_latched
        )
        and {
            AllowedCommandClass.RECONCILIATION,
            AllowedCommandClass.EXPOSURE_INCREASING,
            AllowedCommandClass.PLACEMENT,
            AllowedCommandClass.REPLACEMENT,
        }
        <= set(safety.allowed_command_classes)
    )


def _maker_available(epoch, quote):
    if quote is None:
        return False
    ask = Decimal(quote.ask_price)
    return (
        ask.is_finite()
        and ask > 0
        and all(
            (rung.buy_price or rung.price).decimal < ask
            for rung in epoch.plan.rungs
            if rung.role == "BUY"
        )
    )


class SuccessorRangeExhausted(ValueError):
    """Only a range-only REDUCE_ONLY verdict can trigger this temporary hold."""

    def __init__(self, bid: str):
        super().__init__("successor safety refused: range_exhausted")
        self.bid = bid


class SuccessorEvidenceHold(ValueError):
    """A transient, nonfinancial refusal of successor authority."""

    def __init__(self, reasons: tuple[str, ...]):
        super().__init__(f"successor evidence hold: {reasons}")
        self.reasons = reasons


_TRANSIENT_SUCCESSOR_REASONS = frozenset(
    {
        "valuation_evidence_missing_or_stale",
        "strategy_input_missing_or_stale",
        "private_stream_continuity_unhealthy",
        "authenticated_control_path_unavailable",
        "clock_evidence_missing_or_stale",
        "clock_observation_unhealthy",
        "uncertain_adaptation_evidence",
        "confirmed_downtrend",
        "range_exhausted",
    }
)


def _transient_successor_refusal(result, epoch) -> bool:
    reasons = frozenset(result.safety.reason_codes)
    return (
        not result.safety.global_stop_latched
        and reasons <= _TRANSIENT_SUCCESSOR_REASONS
        and (
            bool(reasons)
            or result.adaptation.state is not epoch.decision.state
            or not result.adaptation.permits_exposure_increasing_buy
        )
    )


@dataclass(frozen=True)
class SuccessorReview:
    """Re-evaluate the exact proposed range with current account and market evidence."""

    profile: TestnetGridProfile
    allocation: AllocationProjection
    market: TestnetCampaignProposalInputs
    checkpoint: TestnetCampaignCheckpoint
    at: DomainTime
    loss_baselines: CampaignLossBaselines
    clock: ClockEvidence
    private_stream_observed_at: DomainTime | None
    control_path_observed_at: DomainTime

    def evaluate(self, epoch: GridPlanEpoch) -> SafetyEvaluation:
        quote = self.market.best_bid_offer
        if (
            self.market.refusal_reason is not None
            or quote is None
            or self.market.candles is None
            or self.market.candles.candles[-1].closed_at != epoch.observation.event_time
            or self.market.candles.candles[-1].close.decimal != epoch.plan.reference_price.decimal
            or not self.allocation.last_invariants.passed
            or not self.checkpoint.ready_for_admission
            or not self.checkpoint.source_coverage_complete
            or not timedelta(0)
            <= self.at.value - self.checkpoint.cutoff.value
            <= timedelta(seconds=5)
            or epoch.configuration.symbol != self.profile.symbol
            or not epoch.predecessor_epoch_id
            or not _maker_available(epoch, quote)
        ):
            raise ValueError("successor requires fresh evidence and non-crossing BUYs")
        result = build_campaign_decision_safety(
            self.profile,
            self.allocation,
            self.market,
            self.checkpoint,
            epoch=epoch,
            at=self.at,
            loss_baselines=self.loss_baselines,
            clock=self.clock,
            private_stream_observed_at=self.private_stream_observed_at,
            control_path_observed_at=self.control_path_observed_at,
        )
        if (
            range_retirement_allowed(result.safety)
            and result.adaptation.state is epoch.decision.state
            and result.adaptation.permits_exposure_increasing_buy
        ):
            raise SuccessorRangeExhausted(quote.bid_price)
        if (
            not successor_authority(result.safety)
            or result.adaptation.state is not epoch.decision.state
            or not result.adaptation.permits_exposure_increasing_buy
        ):
            if _transient_successor_refusal(result, epoch):
                raise SuccessorEvidenceHold(result.safety.reason_codes)
            raise ValueError(f"successor safety refused: {result.safety.reason_codes}")
        return result.safety


def _orders(
    allocation: AllocationProjection, epoch: GridPlanEpoch, request_fill_ids: frozenset[str]
) -> tuple[tuple[OldEpochOrder, ...], tuple[LateFillPosting, ...], int]:
    base = epoch.configuration.base_asset
    orders = {o.order_id: o for o in allocation.managed_orders}
    fills = {f.fill_id: f for f in allocation.fills}
    if (
        len(orders) != len(allocation.managed_orders)
        or len(fills) != len(allocation.fills)
        or not request_fill_ids <= fills.keys()
    ):
        raise ValueError("ambiguous order or fill history")
    late = []
    intervening = set()
    for fid, fill in fills.items():
        owner = orders.get(fill.order_id)
        if not owner or not (
            fill.origin_epoch_id == fill.grid_plan_epoch_id == owner.grid_plan_epoch_id
            and owner.side == fill.side
        ):
            raise ValueError("fill origin differs from order")
        if fid not in request_fill_ids:
            intervening.add(fill.order_id)
            late.append(
                LateFillPosting(fid, fill.order_id, fill.origin_epoch_id, fill.grid_plan_epoch_id)
            )
    active = [r for r in allocation.reservations if r.state != ReservationState.RECONCILED_TERMINAL]
    reserved = {r.order_id: r for r in active}
    if len(active) != len(reserved):
        raise ValueError("ambiguous reservations")
    old = []
    total = Fraction()
    lots = set()
    for oid, order in orders.items():
        if order.state is State.SUPPRESSED:
            if not (
                order.side == "BUY"
                and not order.cumulative_base_quantity
                and any(
                    c.replacement_order_id == oid
                    and c.origin_epoch_id == order.grid_plan_epoch_id
                    and oid
                    == content_identity("fixed-principal-replacement/v1", c.pair_obligation_id)
                    for c in allocation.completed_cycles
                )
            ):
                raise ValueError("unverified suppressed BUY")
            continue
        terminal = order.state in (State.FILLED, State.CANCELLED)
        if terminal and order.grid_plan_epoch_id != epoch.epoch_id:
            if oid not in intervening:
                continue
            if order.side != "SELL" or order.state != State.FILLED:
                raise ValueError("invalid prior epoch terminal fill")
        if not terminal:
            if order.side != "SELL" or order.state not in (State.ACTIVE, State.PARTIALLY_FILLED):
                raise ValueError("transition requires terminal BUYs and known SELLs")
            reservation = reserved.pop(oid, None)
            pairs = [p for p in allocation.pair_obligations if p.paired_order_id == oid]
            if not (
                reservation
                and reservation.state == ReservationState.ACTIVE
                and reservation.native_asset == base
                and reservation.grid_plan_epoch_id == order.grid_plan_epoch_id
                and len(pairs) == 1
                and pairs[0].origin_epoch_id == order.grid_plan_epoch_id
                and pairs[0].obligation_id == order.paired_obligation_id
                and pairs[0].lot_id == order.lot_id
                and order.lot_id not in lots
                and 0
                < reservation.quantity
                == Fraction(order.requested_base_quantity)
                - Fraction(order.cumulative_base_quantity)
                == Fraction(pairs[0].cumulative_net_base_quantity)
                - Fraction(pairs[0].cumulative_sold_base_quantity)
            ):
                raise ValueError("SELL requires exact paired inventory and reservation")
            lots.add(order.lot_id)
            total += Fraction(reservation.quantity)
        old.append(
            OldEpochOrder(
                oid,
                order.grid_plan_epoch_id,
                order.side,
                ManagedOrderState(order.state.value) if terminal else ManagedOrderState.OPEN,
                order.side == "BUY",
                order.side == "SELL",
                terminal,
                False,
            )
        )
    if (
        reserved
        or total != allocation.balance(base)
        or total != allocation.balance(base, Account.RESERVED)
        or allocation.balance("USDT", Account.RESERVED)
        or any(lot.inventory_quantity or lot.retained_quantity for lot in allocation.lots)
    ):
        raise ValueError("unmatched inventory or reservation")
    return tuple(old), tuple(late), len(active)


def _observation(
    proposal: TestnetGridProposal, market: TestnetCampaignProposalInputs, at: DomainTime
) -> AdaptationObservation:
    epoch = proposal.epoch
    window = market.candles
    if window is None:
        raise ValueError("closed candles required")
    policy = epoch.configuration.adaptation_policy
    prior = epoch.decision
    observation = build_observation_from_closed_candles(
        policy=policy,
        candles=window.candles,
        decision_time=at,
        source=EventSource(
            "binance-testnet-public",
            f"kline_{window.interval}:{proposal.symbol}:{window.generation_identity}",
        ),
        prior_decision=PriorDecisionEvidence(
            state=prior.state, decision_id=prior.decision_id, decision_time=prior.decision_time
        )
        if prior.decision_time.value <= window.candles[-1].closed_at.value
        else None,
    )
    return observation


def successor_fits(
    proposal: TestnetGridProposal,
    market: TestnetCampaignProposalInputs,
    allocation: AllocationProjection,
    at: DomainTime,
    *,
    refusal: dict[str, object] | None = None,
) -> bool:
    """Veto predictable failures and report operands from the same canonical evaluation."""
    epoch = proposal.epoch
    observation = _observation(proposal, market, at)
    if refusal is not None:
        refusal.clear()
    if market.rules is None:
        if refusal is not None:
            refusal.update(
                at=at.identity_payload(), gate="venue_rules", gate_reason="missing_rules"
            )
        return False
    base = allocation.balance(epoch.configuration.base_asset)
    preview, diagnostic = derive_initial_epoch_with_economic_diagnostic(
        configuration=epoch.configuration,
        observation=observation,
        decision_time=at,
        activation_price=observation.reference_price,
        derivation_causation_id=content_identity("testnet-epoch-preflight/v1", observation),
        venue_rules=market.rules.evidence,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        admission_context=_ReservedAdmission(
            "plan-admission-context/v1",
            ExactDecimal.parse("0", kind="quote_quantity"),
            ExactDecimal.parse(format(base, "f"), kind="base_quantity"),
            sum(
                r.state != ReservationState.RECONCILED_TERMINAL
                and r.native_asset == epoch.configuration.base_asset
                for r in allocation.reservations
            ),
            epoch,
        ),
        initial_roles=("BUY",),
    )
    if preview.epoch is not None and not _maker_available(preview.epoch, market.best_bid_offer):
        if refusal is not None:
            refusal.update(
                at=at.identity_payload(),
                gate="maker_price",
                gate_reason="successor_buy_not_executable",
                ask=market.best_bid_offer.ask_price if market.best_bid_offer else None,
                reference=format(observation.reference_price.decimal, "f"),
                buy_prices=[
                    format((rung.buy_price or rung.price).decimal, "f")
                    for rung in preview.epoch.plan.rungs
                    if rung.role == "BUY"
                ],
            )
        return False
    if preview.epoch is not None and market.best_bid_offer is not None:
        # Match the canonical range condition before retiring any source BUYs.
        plan = preview.epoch.plan
        bid = Decimal(market.best_bid_offer.bid_price)
        if not bid.is_finite() or not plan.lower.decimal < bid < plan.upper.decimal:
            if refusal is not None:
                refusal.update(
                    at=at.identity_payload(),
                    gate="successor_safety",
                    gate_reason="range_exhausted",
                    bid=market.best_bid_offer.bid_price,
                    lower=format(plan.lower.decimal, "f"),
                    upper=format(plan.upper.decimal, "f"),
                )
            return False
    if preview.epoch is None and refusal is not None:
        gate = next(
            (g for g in preview.gates if g.outcome is not ActivationGateOutcome.PASSED),
            None,
        )
        asset = epoch.configuration.base_asset
        ceiling = epoch.plan.maximum_planned_inventory
        refusal.update(
            at=at.identity_payload(),
            gate=gate.name if gate else None,
            gate_reason=gate.reason if gate else None,
            source_epoch_id=epoch.epoch_id,
            source_reference=format(epoch.plan.reference_price.decimal, "f"),
            reference=format(observation.reference_price.decimal, "f"),
            base_asset=asset,
            base_holdings=format(base, "f"),
            reserved_base=format(allocation.balance(asset, Account.RESERVED), "f"),
            retained_base=format(allocation.balance(asset, Account.RETAINED), "f"),
            maximum_planned_inventory=format(ceiling.decimal, "f") if ceiling else None,
            buy_quantities=[
                format(row.quantized_quantity.decimal, "f") if row.quantized_quantity else None
                for row in diagnostic.rung_evaluations
                if row.rung.role == "BUY"
            ]
            if diagnostic
            else None,
        )
    return preview.epoch is not None


def build_epoch_facts(
    *,
    proposal: TestnetGridProposal,
    allocation: AllocationProjection,
    market: TestnetCampaignProposalInputs,
    decision_safety: CampaignDecisionSafety,
    checkpoint: TestnetCampaignCheckpoint,
    request_fill_ids: frozenset[str],
    at: DomainTime,
    requested_at: DomainTime,
    started_at: DomainTime,
    last_completed_at: DomainTime | None,
    transitions_today: int,
    previous_epochs: tuple[GridPlanEpoch, ...],
) -> EpochTransitionFacts:
    """Require caller-supplied request history and a fresh safety evaluation for this checkpoint."""
    epoch = proposal.epoch
    base = epoch.configuration.base_asset
    if not (
        started_at.value <= requested_at.value <= at.value
        and checkpoint.cutoff == at
        and checkpoint.ready_for_admission
        and checkpoint.source_coverage_complete
        and allocation.last_invariants.passed
        and allocation.run_id == proposal.run_id
        and allocation.allocation_id == proposal.allocation_id
        and dict(checkpoint.allocation_fingerprints).get(proposal.grid_id) == allocation.fingerprint
    ):
        raise ValueError("fresh reconciled allocation required")
    window = market.candles
    quote = market.best_bid_offer
    observed = {item.evidence_class: item.evidence_id for item in decision_safety.safety.freshness}
    if not (
        window
        and quote
        and len(window.candles) >= 2
        and window.received_at.value <= at.value
        and observed.get(EvidenceClass.VALUATION) == quote.content_identity
        and observed.get(EvidenceClass.STRATEGY_INPUT)
        == content_identity("testnet-campaign-market-window/v1", window)
        and decision_safety.loss_baselines.run_id == allocation.run_id
        and decision_safety.loss_baselines.allocation_id == allocation.allocation_id
        and market.refusal_reason is None
        and window.symbol
        == quote.symbol
        == market.rules.symbol
        == proposal.symbol
        == epoch.configuration.symbol
        and decision_safety.safety.decision_time == at
        and decision_safety.refreshed_venue_rules
        == validate_pinned_venue_rules_refresh(
            epoch.venue_rules, market.rules.evidence, symbol=proposal.symbol, at=at
        )
    ):
        raise ValueError("fresh matching campaign safety and market required")
    observation = _observation(proposal, market, at)
    if (
        decide_adaptation(epoch.configuration.adaptation_policy, observation, at)
        != decision_safety.adaptation
    ):
        raise ValueError("campaign adaptation does not match market evidence")
    old, late, count = _orders(allocation, epoch, request_fill_ids)
    quantity = ExactDecimal.parse(format(allocation.balance(base), "f"), kind="base_quantity")
    basis = InventoryBasis(
        content_identity(
            "testnet-campaign-inventory-basis/v1",
            {
                "allocation": allocation.fingerprint,
                "checkpoint": checkpoint.checkpoint_id,
                "at": at,
            },
        ),
        "canonical-testnet-campaign-allocation",
        base,
        quantity,
        True,
        checkpoint.cutoff,
    )
    closes = tuple((c.closed_at, c.close.decimal) for c in window.candles[-2:])
    return EpochTransitionFacts(
        schema_version="epoch-transition-facts/v1",
        decision_time=at,
        active_epoch=epoch,
        active_epoch_started_at=started_at,
        last_transition_completed_at=last_completed_at,
        transitions_in_current_day=transitions_today,
        observation=observation,
        derivation_causation_id=content_identity(
            "testnet-transition-derivation/v1",
            {
                "basis": basis.basis_id,
                "requested_at": requested_at,
                "source": epoch.epoch_id,
                "decision": decision_safety.adaptation.decision_id,
                "request_fill_ids": sorted(request_fill_ids),
                "recenter_closes": [(time, format(price, "f")) for time, price in closes],
            },
        ),
        venue_rules=market.rules.evidence,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        admission_context=PlanAdmissionContext(
            "plan-admission-context/v1",
            ExactDecimal.parse("0", kind="quote_quantity"),
            quantity,
            count,
        ),
        safety=decision_safety.safety,
        inventory_basis=basis,
        old_orders=old,
        late_fill_postings=late,
        request_submitted=True,
        cancellation_submitted=True,
        reconciliation_complete=True,
        activation_committed=False,
        transition_requested_at=requested_at,
        previous_epochs=previous_epochs,
        recenter_closes=closes,
    )
