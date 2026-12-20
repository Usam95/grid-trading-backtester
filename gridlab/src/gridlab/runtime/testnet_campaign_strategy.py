"""Canonical current-market safety and fill decisions for Testnet campaigns.

This module is pure: it consumes already validated campaign, market and
checkpoint evidence. It never derives or activates a replacement grid plan.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Iterable
from gridlab.canonical.plan import GridPlanEpoch

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    ValuationObservation,
    conservative_liquidation_equity,
    current_grid_equity,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import (
    AdaptationDecision,
    PriorDecisionEvidence,
    decide_adaptation,
)
from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
from gridlab.canonical.epoch_transition import (
    EpochTransitionEvaluation,
    TransitionPermissions,
    TransitionPhase,
)
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecisionInput,
    is_terminal_partial_buy,
)
from gridlab.canonical.safety import (
    AllowedCommandClass,
    CapitalCommitmentFacts,
    ClockEvidence,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    LossFacts,
    RangeCondition,
    SafetyEvaluation,
    SafetyRecoveryFacts,
    SymbolCondition,
    VenueConditionEvidence,
    evaluate_safety_posture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet_campaign_settlement import TestnetCampaignCheckpoint
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs
from gridlab.runtime.testnet_bootstrap_policy import (
    TestnetGridBootstrapPolicy,
    default_testnet_bootstrap_policy,
)
from gridlab.runtime.testnet_symbol_decisions import TestnetGridProposal
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_rules import testnet_exchange_info_source
from gridlab.runtime.contracts import TestnetExecution


_QUOTE_ASSET = "USDT"
_MAX_QUOTE_AGE = timedelta(seconds=5)
_MAX_STRATEGY_RECEIPT_AGE = timedelta(seconds=15)
_MAX_CANDLE_CLOSE_AGE = timedelta(seconds=75)
_MAX_PRIVATE_AGE = timedelta(seconds=30)
_MAX_CONTROL_AGE = timedelta(seconds=10)
_MAX_VENUE_RULE_AGE = timedelta(minutes=15)
_EFFECTIVE_ORDERS = frozenset(
    {
        ManagedOrderState.ACTIVE,
        ManagedOrderState.PARTIALLY_FILLED,
        ManagedOrderState.CANCELLATION_PENDING,
        ManagedOrderState.OUTCOME_UNKNOWN,
    }
)


@dataclass(frozen=True, slots=True)
class CampaignLossBaselines:
    """Monotonic run and UTC-day equity marks used by canonical safety."""

    schema_version: str
    run_id: str
    allocation_id: str
    quote_asset: str
    opened_at: DomainTime
    initial_equity: ExactDecimal
    risk_day: str
    risk_day_baseline: ExactDecimal
    run_high_water_mark: ExactDecimal
    latest_conservative_equity: ExactDecimal
    observed_at: DomainTime
    prior_daily_loss_latched: bool = False
    prior_run_drawdown_latched: bool = False
    global_stop_latched: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != "testnet-campaign-loss-baselines/v1":
            raise ValueError("unsupported campaign loss baseline schema")
        if not self.run_id or not self.allocation_id or not self.quote_asset:
            raise ValueError("campaign loss baselines require run, allocation and quote identities")
        if any(
            value.kind != "quote_quantity" or value.decimal <= 0
            for value in (
                self.initial_equity,
                self.risk_day_baseline,
                self.run_high_water_mark,
                self.latest_conservative_equity,
            )
        ):
            raise ValueError("campaign equity baselines must be positive quote quantities")
        if self.observed_at.value < self.opened_at.value:
            raise ValueError("campaign loss baseline observation predates its opening")

    @classmethod
    def open(
        cls,
        allocation: AllocationProjection,
        at: DomainTime,
        *,
        quote_asset: str = _QUOTE_ASSET,
    ) -> CampaignLossBaselines:
        if type(allocation) is not AllocationProjection or not allocation.last_invariants.passed:
            raise ValueError("campaign loss baselines require a valid canonical allocation")
        if allocation.managed_orders or allocation.fills or allocation.lots:
            raise ValueError("campaign loss baselines must open before trading or inventory exists")
        non_quote = tuple(
            item.native_asset
            for item in allocation.balances
            if item.native_asset != quote_asset and item.quantity != 0
        )
        if non_quote:
            raise ValueError("initial campaign allocation must contain only its quote asset")
        initial = allocation.balance(quote_asset)
        if initial <= 0:
            raise ValueError("initial campaign quote allocation must be positive")
        equity = ExactDecimal.parse(format(initial, "f"), kind="quote_quantity")
        day = at.value.date().isoformat()
        return cls(
            schema_version="testnet-campaign-loss-baselines/v1",
            run_id=allocation.run_id,
            allocation_id=allocation.allocation_id,
            quote_asset=quote_asset,
            opened_at=at,
            initial_equity=equity,
            risk_day=day,
            risk_day_baseline=equity,
            run_high_water_mark=equity,
            latest_conservative_equity=equity,
            observed_at=at,
        )

    def mark(
        self,
        allocation: AllocationProjection,
        *,
        at: DomainTime,
        best_bid_offer: BestBidOffer,
        additional_valuations: Iterable[ValuationObservation] = (),
    ) -> tuple[CampaignLossBaselines, LossFacts]:
        """Advance exact equity baselines from a fresh trusted BBO and marks."""
        if (allocation.run_id, allocation.allocation_id) != (self.run_id, self.allocation_id):
            raise ValueError("campaign loss baselines do not match the allocation")
        if at.value < self.observed_at.value or at.value < self.opened_at.value:
            raise ValueError("campaign loss marks must be monotonic")
        if not best_bid_offer.symbol.endswith(self.quote_asset):
            raise ValueError("campaign equity BBO must use the pinned quote asset")
        if at.value < best_bid_offer.received_time.value or (
            at.value - best_bid_offer.received_time.value > _MAX_QUOTE_AGE
        ):
            raise ValueError("campaign loss marks require a fresh BBO")
        try:
            bid = Decimal(best_bid_offer.bid_price)
        except (InvalidOperation, TypeError) as exc:
            raise ValueError("campaign equity requires an exact BBO bid") from exc
        if not bid.is_finite() or bid <= 0 or best_bid_offer.received_time.value > at.value:
            raise ValueError("campaign equity BBO is invalid or future dated")
        base_assets = {
            item.native_asset
            for item in allocation.balances
            if item.native_asset != self.quote_asset and item.quantity != 0
        }
        if len(base_assets) > 1:
            raise ValueError("campaign equity has unsupported unvalued native assets")
        bbo_base = best_bid_offer.symbol.removesuffix(self.quote_asset)
        if base_assets and base_assets != {bbo_base}:
            raise ValueError("campaign loss BBO does not match the allocation base asset")
        observations = list(additional_valuations)
        if base_assets:
            base_asset = next(iter(base_assets))
            if any(item.native_asset == base_asset for item in observations):
                raise ValueError("campaign base asset valuation must come from the trusted BBO")
            observations.append(
                ValuationObservation.create(
                    base_asset,
                    self.quote_asset,
                    format(bid, "f"),
                    format(bid, "f"),
                )
            )
        current = current_grid_equity(
            allocation,
            quote_asset=self.quote_asset,
            observations=observations,
        )
        conservative = conservative_liquidation_equity(
            allocation,
            quote_asset=self.quote_asset,
            observations=observations,
        )
        if current.amount is None or conservative.amount is None:
            raise ValueError("campaign loss safety requires complete native-asset valuations")
        current_value = ExactDecimal.parse(format(current.amount, "f"), kind="quote_quantity")
        conservative_value = ExactDecimal.parse(
            format(conservative.amount, "f"),
            kind="quote_quantity",
        )
        if conservative_value.decimal <= 0:
            raise ValueError("campaign conservative liquidation equity must remain positive")
        day = at.value.date().isoformat()
        day_baseline = current_value if day != self.risk_day else self.risk_day_baseline
        updated = replace(
            self,
            risk_day=day,
            risk_day_baseline=day_baseline,
            run_high_water_mark=ExactDecimal.parse(
                format(max(self.run_high_water_mark.decimal, current_value.decimal), "f"),
                kind="quote_quantity",
            ),
            latest_conservative_equity=conservative_value,
            observed_at=at,
        )
        loss = LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=self.initial_equity,
            risk_day_baseline=updated.risk_day_baseline,
            run_high_water_mark=updated.run_high_water_mark,
            conservative_liquidation_equity=conservative_value,
            prior_daily_loss_latched=updated.prior_daily_loss_latched,
            prior_run_drawdown_latched=updated.prior_run_drawdown_latched,
            guardrail_recovery_approved=False,
            global_stop_latched=updated.global_stop_latched,
        )
        return updated, loss

    def facts(self) -> LossFacts:
        """Return the last admitted loss facts when new valuation evidence is stale."""
        return LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=self.initial_equity,
            risk_day_baseline=self.risk_day_baseline,
            run_high_water_mark=self.run_high_water_mark,
            conservative_liquidation_equity=self.latest_conservative_equity,
            prior_daily_loss_latched=self.prior_daily_loss_latched,
            prior_run_drawdown_latched=self.prior_run_drawdown_latched,
            guardrail_recovery_approved=False,
            global_stop_latched=self.global_stop_latched,
        )

    def latch(self, safety: SafetyEvaluation) -> CampaignLossBaselines:
        """Persist canonical loss/terminal latches without clearing prior latches."""
        return replace(
            self,
            prior_daily_loss_latched=(self.prior_daily_loss_latched or safety.daily_loss_latched),
            prior_run_drawdown_latched=(
                self.prior_run_drawdown_latched or safety.run_drawdown_latched
            ),
            global_stop_latched=(self.global_stop_latched or safety.global_stop_latched),
        )


@dataclass(frozen=True, slots=True)
class CampaignDecisionSafety:
    safety: SafetyEvaluation
    adaptation: AdaptationDecision
    loss_baselines: CampaignLossBaselines
    loss_facts: LossFacts
    refreshed_venue_rules: VenueRuleEvidence


def validate_pinned_venue_rules_refresh(
    pinned: VenueRuleEvidence,
    refreshed: VenueRuleEvidence,
    *,
    symbol: str,
    at: DomainTime,
) -> VenueRuleEvidence:
    """Accept fresh provenance only when pinned venue economics are unchanged."""
    if type(pinned) is not VenueRuleEvidence or type(refreshed) is not VenueRuleEvidence:
        raise TypeError("venue-rule refresh requires canonical rule evidence")
    age = at.value - refreshed.observed_at.value
    if age < timedelta(0) or age > _MAX_VENUE_RULE_AGE:
        raise ValueError("refreshed venue rules are stale or from the future")
    if refreshed.environment != "testnet" or refreshed.source != testnet_exchange_info_source(
        symbol
    ):
        raise ValueError("refreshed venue rules lack matching Testnet exchangeInfo provenance")
    normalized = replace(refreshed, observed_at=pinned.observed_at, source=pinned.source)
    if normalized != pinned:
        raise ValueError("refreshed venue rule economics differ from the pinned epoch")
    return refreshed


def build_campaign_decision_safety(
    profile: TestnetGridProfile,
    allocation: AllocationProjection,
    market: TestnetCampaignProposalInputs,
    checkpoint: TestnetCampaignCheckpoint,
    *,
    epoch: GridPlanEpoch | None = None,
    loss_baselines: CampaignLossBaselines,
    clock: ClockEvidence,
    private_stream_observed_at: DomainTime | None,
    control_path_observed_at: DomainTime,
    at: DomainTime,
    policy: TestnetGridBootstrapPolicy | None = None,
    additional_valuations: Iterable[ValuationObservation] = (),
    prior_global_stop_latched: bool = False,
    runtime_lifecycle: str = "ACTIVE",
) -> CampaignDecisionSafety:
    """Evaluate current canonical adaptation and safety without changing epoch."""
    if type(profile) is not TestnetGridProfile or type(allocation) is not AllocationProjection:
        raise TypeError("campaign safety requires a pinned profile and canonical allocation")
    if type(checkpoint) is not TestnetCampaignCheckpoint or type(clock) is not ClockEvidence:
        raise TypeError("campaign safety requires typed checkpoint and clock evidence")
    if market.refusal_reason is not None:
        raise ValueError(f"campaign market evidence is held: {market.refusal_reason}")
    window = market.candles
    quote = market.best_bid_offer
    if window is None or type(quote) is not BestBidOffer:
        raise ValueError("campaign safety requires verified closed candles and a current BBO")
    if (window.symbol, quote.symbol, market.rules.symbol) != (
        profile.symbol,
        profile.symbol,
        profile.symbol,
    ):
        raise ValueError("campaign market evidence does not match the pinned profile symbol")
    if checkpoint.cutoff.value > at.value or not checkpoint.ready_for_admission:
        raise ValueError(
            "campaign safety requires a current, reconciliation-ready account checkpoint"
        )
    if allocation.run_id == "" or allocation.balance(_QUOTE_ASSET) < 0:
        raise ValueError("campaign safety allocation is invalid for the pinned grid profile")
    checkpoint_fingerprints = dict(checkpoint.allocation_fingerprints)
    if checkpoint_fingerprints.get(profile.grid_id) != allocation.fingerprint:
        raise ValueError("campaign checkpoint does not bind the committed grid allocation")
    checkpoint_grids = dict(checkpoint.grid_balances)
    actual_grid = checkpoint_grids.get(profile.grid_id)
    if actual_grid is None:
        raise ValueError("campaign checkpoint omits the pinned grid allocation")
    expected = {
        asset: allocation.balance(asset)
        for asset in {item.native_asset for item in allocation.balances}
    }
    observed = {asset: amount.decimal for asset, amount in actual_grid}
    if any(
        observed.get(asset, Decimal("0")) != amount for asset, amount in expected.items()
    ) or any(amount != expected.get(asset, Decimal("0")) for asset, amount in observed.items()):
        raise ValueError("campaign checkpoint grid balances differ from the committed allocation")
    if (
        at.value < quote.received_time.value
        or at.value - quote.received_time.value > _MAX_QUOTE_AGE
    ):
        quote_condition = EvidenceCondition.STALE
    else:
        quote_condition = EvidenceCondition.HEALTHY
    if (
        at.value < window.received_at.value
        or at.value - window.received_at.value > _MAX_STRATEGY_RECEIPT_AGE
    ):
        strategy_condition = EvidenceCondition.STALE
    elif (
        at.value < window.candles[-1].closed_at.value
        or at.value - window.candles[-1].closed_at.value > _MAX_CANDLE_CLOSE_AGE
    ):
        strategy_condition = EvidenceCondition.STALE
    else:
        strategy_condition = EvidenceCondition.HEALTHY
    adaptation_policy = (
        epoch.configuration.adaptation_policy
        if epoch is not None
        else (policy or default_testnet_bootstrap_policy()).adaptation_policy
    )
    previous_decision = getattr(epoch, "decision", None)
    # START and fills can re-evaluate the preview's latest closed candle.
    # Its observation cannot use a decision made after that candle closed.
    prior = None
    if (
        previous_decision is not None
        and previous_decision.decision_time.value <= window.candles[-1].closed_at.value
    ):
        prior = PriorDecisionEvidence(
            state=previous_decision.state,
            decision_id=previous_decision.decision_id,
            decision_time=previous_decision.decision_time,
        )
    observation = build_observation_from_closed_candles(
        policy=adaptation_policy,
        candles=window.candles,
        decision_time=at,
        source=EventSource(
            system="binance-testnet-public",
            stream=f"kline_{window.interval}:{profile.symbol}:{window.generation_identity}",
        ),
        prior_decision=prior,
    )
    adaptation = decide_adaptation(adaptation_policy, observation, at)
    if quote_condition is EvidenceCondition.HEALTHY:
        baselines, loss = loss_baselines.mark(
            allocation,
            at=at,
            best_bid_offer=quote,
            additional_valuations=additional_valuations,
        )
    else:
        baselines, loss = loss_baselines, loss_baselines.facts()
    if at.value < checkpoint.cutoff.value or at.value - checkpoint.cutoff.value > _MAX_QUOTE_AGE:
        valuation_condition = EvidenceCondition.STALE
    else:
        valuation_condition = quote_condition
    private_condition = (
        EvidenceCondition.MISSING
        if private_stream_observed_at is None
        else EvidenceCondition.STALE
        if private_stream_observed_at.value > at.value
        or at.value - private_stream_observed_at.value > _MAX_PRIVATE_AGE
        else EvidenceCondition.HEALTHY
    )
    control_condition = (
        EvidenceCondition.STALE
        if control_path_observed_at.value > at.value
        or at.value - control_path_observed_at.value > _MAX_CONTROL_AGE
        else EvidenceCondition.HEALTHY
    )
    evidence = tuple(
        sorted(
            (
                _freshness(
                    EvidenceClass.VALUATION,
                    valuation_condition,
                    quote.received_time,
                    quote.content_identity,
                ),
                _freshness(
                    EvidenceClass.STRATEGY_INPUT,
                    strategy_condition,
                    window.received_at,
                    content_identity("testnet-campaign-market-window/v1", window),
                ),
                _freshness(
                    EvidenceClass.PRIVATE_STREAM,
                    private_condition,
                    private_stream_observed_at,
                    content_identity(
                        "testnet-campaign-private-freshness/v1",
                        {
                            "generation": checkpoint.generation_id,
                            "observed_at": private_stream_observed_at,
                        },
                    ),
                ),
                _freshness(
                    EvidenceClass.CONTROL_PATH,
                    control_condition,
                    control_path_observed_at,
                    content_identity(
                        "testnet-campaign-control-freshness/v1",
                        {
                            "campaign": checkpoint.account_scope_id,
                            "observed_at": control_path_observed_at,
                        },
                    ),
                ),
                _freshness(
                    EvidenceClass.CLOCK,
                    clock.condition,
                    clock.response_received_at,
                    clock.evidence_id,
                ),
            ),
            key=lambda item: item.evidence_class.value,
        )
    )
    current_equity = current_grid_equity(
        allocation,
        quote_asset=_QUOTE_ASSET,
        observations=_market_valuations(profile, quote, additional_valuations),
    )
    if current_equity.amount is None:
        raise ValueError("campaign safety cannot value every owned native asset")
    capital = _capital_facts(
        profile=profile,
        allocation=allocation,
        epoch=epoch,
        rules=market.rules.evidence,
        price=Decimal(quote.bid_price),
    )
    lower = getattr(getattr(epoch, "plan", None), "lower", None)
    upper = getattr(getattr(epoch, "plan", None), "upper", None)
    if lower is None or upper is None:
        bounds_policy = policy or default_testnet_bootstrap_policy()
        reference = window.candles[-1].close.decimal
        lower_price = reference * bounds_policy.lower_bound_ratio.decimal
        upper_price = reference * bounds_policy.upper_bound_ratio.decimal
    else:
        lower_price, upper_price = lower.decimal, upper.decimal
    bid = Decimal(quote.bid_price)
    range_condition = (
        RangeCondition.BELOW_RANGE
        if bid <= lower_price
        else RangeCondition.ABOVE_RANGE
        if bid >= upper_price
        else RangeCondition.IN_RANGE
    )
    venue_rules = market.rules.evidence
    if epoch is not None:
        venue_rules = validate_pinned_venue_rules_refresh(
            getattr(epoch, "venue_rules", None),
            venue_rules,
            symbol=profile.symbol,
            at=at,
        )
    venue_condition = VenueConditionEvidence(
        schema_version="venue-condition-evidence/v1",
        condition=SymbolCondition.TRADING
        if venue_rules.symbol_status == "TRADING"
        else SymbolCondition.SUSPENDED,
        observed_at=venue_rules.observed_at,
        evidence_id=venue_rules.evidence_id,
        source=f"{venue_rules.source.system}:{venue_rules.source.stream}",
        wind_down_deadline=None,
    )
    safety = evaluate_safety_posture(
        decision_time=at,
        capital=capital,
        loss=loss,
        freshness=evidence,
        clock=clock,
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=adaptation.state,
            epoch_transition_state="IDLE",
            runtime_lifecycle=runtime_lifecycle,
            reconciliation_state="RECONCILED" if checkpoint.ready_for_admission else "UNRECONCILED",
        ),
        recovery=SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=False,
            frozen_recovery_approved=False,
        ),
        range_condition=range_condition,
        recovery_obligations=(),
        venue=venue_condition,
        prior_global_stop_latched=prior_global_stop_latched or baselines.global_stop_latched,
    )
    return CampaignDecisionSafety(
        safety,
        adaptation,
        baselines.latch(safety),
        loss,
        venue_rules,
    )


def build_campaign_fill_input(
    proposal: TestnetGridProposal,
    allocation: AllocationProjection,
    execution: TestnetExecution,
    market: TestnetCampaignProposalInputs,
    checkpoint: TestnetCampaignCheckpoint,
    *,
    loss_baselines: CampaignLossBaselines,
    clock: ClockEvidence,
    private_stream_observed_at: DomainTime | None,
    control_path_observed_at: DomainTime,
    at: DomainTime,
    additional_valuations: Iterable[ValuationObservation] = (),
    prior_global_stop_latched: bool = False,
    runtime_lifecycle: str = "ACTIVE",
) -> tuple[OrderDecisionInput, CampaignDecisionSafety]:
    """Bind a committed fill to current market, adaptation, safety and epoch."""
    if type(proposal) is not TestnetGridProposal or type(execution) is not TestnetExecution:
        raise TypeError(
            "campaign fill input requires a pinned proposal and authenticated execution"
        )
    if (
        execution.environment != "testnet"
        or execution.symbol != proposal.symbol
        or execution.generation_id != checkpoint.generation_id
        or execution.account_scope_id != checkpoint.account_scope_id
        or execution.received_time.value > at.value
    ):
        raise ValueError("campaign fill execution does not match the current account checkpoint")
    fill = _unique(allocation.fills, lambda item: item.fill_id == execution.execution_identity)
    if (
        fill is None
        or (
            fill.order_state is not ManagedOrderState.FILLED
            and not (
                execution.managed_order_id == fill.order_id
                and execution.received_time.value <= checkpoint.cutoff.value
                and fill.fee_asset == (execution.commission_asset or fill.quote_asset)
                and is_terminal_partial_buy(allocation, fill)
            )
        )
        or fill.side != execution.side
        or fill.base_quantity != execution.last_base_quantity.decimal
        or fill.quote_quantity != execution.last_quote_quantity.decimal
        or fill.fee_quantity != execution.commission_quantity.decimal
    ):
        raise ValueError("campaign fill input requires one exact committed terminal execution")
    decision_safety = build_campaign_decision_safety(
        _profile_for(proposal),
        allocation,
        market,
        checkpoint,
        epoch=proposal.epoch,
        loss_baselines=loss_baselines,
        clock=clock,
        private_stream_observed_at=private_stream_observed_at,
        control_path_observed_at=control_path_observed_at,
        at=at,
        additional_valuations=additional_valuations,
        prior_global_stop_latched=prior_global_stop_latched,
        runtime_lifecycle=runtime_lifecycle,
    )
    safety = decision_safety.safety
    transition = EpochTransitionEvaluation(
        schema_version="epoch-transition-evaluation/v1",
        decision_time=at,
        active_epoch_id=proposal.epoch.epoch_id,
        proposed_epoch_id=None,
        current_phase=TransitionPhase.ACTIVE,
        posture=safety.posture,
        decision=decision_safety.adaptation,
        gates=(),
        progress=(),
        permissions=TransitionPermissions(
            safety.placement_allowed,
            safety.replacement_allowed,
            AllowedCommandClass.CANCELLATION in safety.allowed_command_classes,
            AllowedCommandClass.RECONCILIATION in safety.allowed_command_classes,
            AllowedCommandClass.INVENTORY_REDUCING in safety.allowed_command_classes,
        ),
        inventory_basis=InventoryBasis(
            basis_id=content_identity(
                "testnet-campaign-inventory-basis/v1",
                {
                    "allocation": allocation.fingerprint,
                    "checkpoint": checkpoint.checkpoint_id,
                    "at": at,
                },
            ),
            source="canonical-testnet-campaign-allocation",
            base_asset=proposal.epoch.configuration.base_asset,
            quantity=ExactDecimal.parse(
                format(allocation.balance(proposal.epoch.configuration.base_asset), "f"),
                kind="base_quantity",
            ),
            authoritative=True,
            reconciled_at=checkpoint.cutoff,
        ),
        old_orders=(),
        late_fill_postings=(),
        refusal_reason=None,
        crash_safe=True,
        replacement_activation=None,
        proposed_epoch=None,
        restart_boundaries=(),
    )
    cause = DecisionCause(
        schema_version="decision-cause/v1",
        kind=DecisionKind.FILL,
        event_id=execution.execution_identity,
        source_system="binance-testnet-private",
        source_stream=execution.source_channel,
        source_sequence=execution.trade_id,
        generation_id=execution.generation_id,
        fill_id=execution.execution_identity,
    )
    fee_policy_id = next(
        (intent.fee_policy_id for intent in proposal.decision.intents),
        content_identity(
            "testnet-campaign-fee-policy/v1",
            {
                "configuration": proposal.strategy_configuration.configuration_id,
                "fee_reserve": proposal.strategy_configuration.fee_reserve,
            },
        ),
    )
    return OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch=proposal.epoch,
        allocation=allocation,
        cause=cause,
        fee_policy_id=fee_policy_id,
        initial_roles=("BUY",),
        transition_evaluation=transition,
        safety_evaluation=safety,
    ), decision_safety


def initial_campaign_safety(
    profile: TestnetGridProfile,
    market: TestnetCampaignProposalInputs,
    allocation: AllocationProjection,
    checkpoint: TestnetCampaignCheckpoint,
    *,
    loss_baselines: CampaignLossBaselines,
    clock: ClockEvidence,
    private_stream_observed_at: DomainTime | None,
    control_path_observed_at: DomainTime,
    at: DomainTime,
    policy: TestnetGridBootstrapPolicy | None = None,
    additional_valuations: Iterable[ValuationObservation] = (),
    prior_global_stop_latched: bool = False,
) -> CampaignDecisionSafety:
    """Evaluate canonical admission safety before building a pinned plan."""
    return build_campaign_decision_safety(
        profile,
        allocation,
        market,
        checkpoint,
        loss_baselines=loss_baselines,
        clock=clock,
        private_stream_observed_at=private_stream_observed_at,
        control_path_observed_at=control_path_observed_at,
        at=at,
        policy=policy,
        additional_valuations=additional_valuations,
        prior_global_stop_latched=prior_global_stop_latched,
        runtime_lifecycle="READY_TO_START",
    )


def _freshness(
    evidence_class: EvidenceClass,
    condition: EvidenceCondition,
    observed_at: DomainTime | None,
    evidence_id: str,
) -> FreshnessEvidence:
    return FreshnessEvidence(
        schema_version="freshness-evidence/v1",
        evidence_class=evidence_class,
        condition=condition,
        observed_at=observed_at,
        evidence_id=evidence_id,
    )


def _market_valuations(
    profile: TestnetGridProfile,
    quote: BestBidOffer,
    additional: Iterable[ValuationObservation],
) -> tuple[ValuationObservation, ...]:
    values = tuple(additional)
    base = profile.symbol.removesuffix(_QUOTE_ASSET)
    if any(item.native_asset == base for item in values):
        raise ValueError("base asset valuation must be derived from its current Testnet BBO")
    bid = Decimal(quote.bid_price)
    return (
        *values,
        ValuationObservation.create(base, _QUOTE_ASSET, format(bid, "f"), format(bid, "f")),
    )


def _capital_facts(*, profile, allocation, epoch, rules, price):
    if rules.max_open_orders is None or rules.max_open_orders <= 0:
        raise ValueError("campaign safety requires an authenticated venue open-order limit")
    base_asset = profile.symbol.removesuffix(_QUOTE_ASSET)
    current_inventory = allocation.balance(base_asset)
    committed_principal = (
        allocation.balance(_QUOTE_ASSET, Account.RESERVED) + current_inventory * price
    )
    active_orders = tuple(
        order for order in allocation.managed_orders if order.state in _EFFECTIVE_ORDERS
    )
    pending_buy = sum(
        (
            max(Decimal("0"), order.requested_base_quantity - order.cumulative_base_quantity)
            for order in active_orders
            if order.side == "BUY"
        ),
        Decimal("0"),
    )
    if epoch is not None:
        plan = epoch.plan
        if plan.maximum_planned_inventory is None:
            raise ValueError("pinned campaign epoch lacks maximum planned inventory")
        maximum_inventory = plan.maximum_planned_inventory.decimal
        obligations = plan.obligations
        projected_fees = sum(
            (
                item.fixed_quote_principal.decimal * epoch.configuration.taker_fee.decimal
                for item in obligations
            ),
            Decimal("0"),
        )
        buy_principals = tuple(
            item.fixed_quote_principal for item in obligations if item.role == "BUY"
        )
        terminal_fee = maximum_inventory * price * epoch.configuration.taker_fee.decimal
        epoch_id = epoch.epoch_id
    else:
        policy = default_testnet_bootstrap_policy()
        count = max(1, profile.level_count_including_bounds - 1)
        buy_count = max(1, (profile.level_count_including_bounds - 1) // 2)
        projected_fees = profile.principal_quote.decimal * policy.taker_fee.decimal * 2 * count
        lower_price = price * policy.lower_bound_ratio.decimal
        maximum_inventory = (
            current_inventory + buy_count * profile.principal_quote.decimal / lower_price
        )
        buy_principals = tuple(profile.principal_quote for _ in range(buy_count))
        terminal_fee = maximum_inventory * price * policy.taker_fee.decimal
        epoch_id = content_identity(
            "testnet-campaign-initial-safety-epoch/v1",
            {
                "profile": profile.effective_profile_id,
                "allocation": allocation.fingerprint,
                "price": format(price, "f"),
            },
        )
    maximum_exact = ExactDecimal.parse(format(maximum_inventory, "f"), kind="base_quantity")
    return CapitalCommitmentFacts(
        schema_version="capital-commitment-facts/v1",
        allocation_fingerprint=allocation.fingerprint,
        epoch_id=epoch_id,
        capital_envelope=profile.allocated_quote,
        committed_principal=ExactDecimal.parse(
            format(committed_principal, "f"), kind="quote_quantity"
        ),
        fee_reserve=profile.fee_reserve_quote,
        projected_obligation_fees=ExactDecimal.parse(
            format(projected_fees, "f"), kind="quote_quantity"
        ),
        projected_terminal_fees=ExactDecimal.parse(
            format(terminal_fee, "f"), kind="quote_quantity"
        ),
        exposure_increasing_buy_principals=buy_principals,
        effective_managed_orders=len(active_orders),
        foreign_open_orders=rules.foreign_open_orders,
        authenticated_order_limit=rules.max_open_orders,
        current_inventory=ExactDecimal.parse(format(current_inventory, "f"), kind="base_quantity"),
        pending_buy_inventory=ExactDecimal.parse(format(pending_buy, "f"), kind="base_quantity"),
        transition_bootstrap_inventory=ExactDecimal.parse("0", kind="base_quantity"),
        proposed_maximum_inventory=maximum_exact,
        maximum_planned_inventory=maximum_exact,
    )


def _profile_for(proposal: TestnetGridProposal) -> TestnetGridProfile:
    return TestnetGridProfile(
        grid_id=proposal.grid_id,
        symbol=proposal.symbol,
        allocation_id=proposal.allocation_id,
        allocated_quote=proposal.strategy_configuration.maximum_quote_capital,
        level_count_including_bounds=proposal.strategy_configuration.rung_count,
        spacing=proposal.strategy_configuration.spacing,
        principal_quote=proposal.strategy_configuration.fixed_quote_principal,
        fee_reserve_quote=proposal.strategy_configuration.fee_reserve,
        local_max_open_buy_notional=proposal.local_max_open_buy_notional,
        candle_interval="1m",
    )


def _unique(values, predicate):
    matches = tuple(item for item in values if predicate(item))
    return matches[0] if len(matches) == 1 else None
