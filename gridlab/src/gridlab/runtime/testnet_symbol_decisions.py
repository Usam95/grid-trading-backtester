"""Pure per-grid Testnet proposal construction and fair closed-candle scheduling.

This module deliberately has no transport, persistence, dispatch, or operator
authority. It turns already validated profile and market evidence into a
canonical plan/proposal and schedules eligible candle inputs for that work.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext

from gridlab.accounting.allocation import AllocationProjection
from gridlab.canonical._identity import content_identity
from gridlab.canonical.candle_simulation import CandleBar, build_observation_from_closed_candles
from gridlab.canonical.configuration import StrategyConfiguration
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import (
    BootstrapEvidence,
    PlanAdmissionContext,
    derive_initial_epoch_with_economic_diagnostic,
)
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecision,
    OrderDecisionInput,
    decide_initial_orders,
)
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import SafetyEvaluation
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import BestBidOffer, DepthDerivedBBOObservation, MarketEventKind
from gridlab.runtime.binance_public import BinancePublicMarketEvent
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_bootstrap_policy import TestnetGridBootstrapPolicy


@dataclass(frozen=True, slots=True)
class TestnetSymbolVenueRules:
    """Venue rule evidence explicitly associated with one symbol."""

    symbol: str
    evidence: VenueRuleEvidence
    __test__ = False


@dataclass(frozen=True, slots=True)
class TestnetClosedCandleWindow:
    """One symbol's ordered closed candles from one public stream generation."""

    symbol: str
    generation_identity: str
    interval: str
    candles: tuple[CandleBar, ...]
    received_at: DomainTime
    __test__ = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "candles", tuple(self.candles))
        if not self.symbol or not self.generation_identity:
            raise ValueError("closed-candle window requires symbol and stream generation")
        if self.interval != "1m":
            raise ValueError("Testnet strategy currently supports only closed 1m candles")
        if not self.candles:
            raise ValueError("closed-candle window cannot be empty")
        if self.received_at.value < self.candles[-1].closed_at.value:
            raise ValueError("closed-candle receipt time cannot precede its close time")
        if any(not candle.complete for candle in self.candles):
            raise ValueError("Testnet strategy accepts only complete closed candles")
        for previous, current in zip(self.candles, self.candles[1:]):
            if current.sequence != previous.sequence + 1:
                raise ValueError("closed-candle source sequence has a gap or duplicate")
            if current.closed_at.value - previous.closed_at.value != timedelta(minutes=1):
                raise ValueError("closed 1m candles must have continuous close times")


@dataclass(frozen=True, slots=True)
class TestnetGridProposal:
    """Canonical initial-order decision with its grid and source provenance."""

    grid_id: str
    symbol: str
    allocation_id: str
    run_id: str
    effective_profile_id: str
    strategy_configuration: StrategyConfiguration
    epoch: GridPlanEpoch
    cause: DecisionCause
    decision: OrderDecision
    local_max_open_buy_notional: ExactDecimal
    economic_diagnostic: object | None
    __test__ = False


class TestnetGridPlanRefused(ValueError):
    """The canonical activation gates refused this grid's exact proposal."""


def build_testnet_grid_proposal(
    *,
    profile: TestnetGridProfile,
    policy: TestnetGridBootstrapPolicy,
    candles: TestnetClosedCandleWindow,
    venue_rules: TestnetSymbolVenueRules,
    bootstrap_evidence: BootstrapEvidence,
    allocation: AllocationProjection,
    safety: SafetyEvaluation,
    run_id: str,
    allocation_id: str,
    decision_time: DomainTime,
) -> TestnetGridProposal:
    """Resolve one profile and produce an exact canonical proposal without I/O."""
    if not isinstance(profile, TestnetGridProfile):
        raise TypeError("Testnet grid proposal requires an IDS-validated TestnetGridProfile")
    if candles.symbol != profile.symbol or venue_rules.symbol != profile.symbol:
        raise ValueError("Testnet profile, candles, and venue rules must name the same symbol")
    if venue_rules.evidence.environment != "testnet":
        raise ValueError("Testnet grid proposals require Testnet venue rules")
    if (
        not venue_rules.evidence.spot_trading_allowed
        or not venue_rules.evidence.limit_maker_supported
    ):
        raise ValueError("Testnet symbol rules do not permit the supported Spot maker strategy")
    if allocation.run_id != run_id or allocation.allocation_id != allocation_id:
        raise ValueError("allocation projection does not match the grid run and allocation")
    if safety.decision_time != decision_time:
        raise ValueError("safety evaluation must use this proposal decision time")
    latest = candles.candles[-1]
    if (
        latest.closed_at.value > decision_time.value
        or candles.received_at.value > decision_time.value
    ):
        raise ValueError("Testnet proposal cannot use future-dated market evidence")
    freshness_limit = policy.adaptation_policy.maximum_observation_age
    if (
        decision_time.value - latest.closed_at.value > freshness_limit
        or decision_time.value - candles.received_at.value > freshness_limit
    ):
        raise ValueError("Testnet proposal market evidence is stale")
    reference = latest.close.decimal
    configuration = StrategyConfiguration(
        schema_version="strategy-configuration/v1",
        symbol=profile.symbol,
        base_asset=profile.symbol.removesuffix("USDT"),
        quote_asset="USDT",
        adaptation_policy=policy.adaptation_policy,
        rung_count=profile.level_count_including_bounds,
        spacing=profile.spacing,
        fixed_quote_principal=profile.principal_quote,
        maker_fee=policy.maker_fee,
        taker_fee=policy.taker_fee,
        maximum_quote_capital=profile.allocated_quote,
        fee_reserve=profile.fee_reserve_quote,
        stop_price=_scaled_price(reference, policy.stop_price_ratio),
        lower_bound_limit=_scaled_price(reference, policy.lower_bound_ratio),
        upper_bound_limit=_scaled_price(reference, policy.upper_bound_ratio),
        execution_policy_id=content_identity(
            "testnet-grid-execution-policy/v1",
            {
                "bootstrap_policy_id": policy.policy_id,
                "local_max_open_buy_notional": profile.local_max_open_buy_notional,
            },
        ),
        risk_profile_id=content_identity(
            "testnet-grid-risk-profile/v1",
            {
                "grid_id": profile.grid_id,
                "allocation_id": allocation_id,
                "effective_profile_id": profile.effective_profile_id,
                "allocated_quote": profile.allocated_quote,
                "fee_reserve": profile.fee_reserve_quote,
            },
        ),
    )
    observation = build_observation_from_closed_candles(
        policy=policy.adaptation_policy,
        candles=candles.candles,
        decision_time=decision_time,
        source=EventSource(
            system="binance-testnet-public",
            stream=f"kline_{candles.interval}:{profile.symbol}:{candles.generation_identity}",
        ),
    )
    cause_id = content_identity(
        "testnet-grid-candle-cause/v1",
        {
            "grid_id": profile.grid_id,
            "symbol": profile.symbol,
            "generation": candles.generation_identity,
            "interval": candles.interval,
            "sequence": latest.sequence,
            "closed_at": latest.closed_at,
            "effective_profile_id": profile.effective_profile_id,
        },
    )
    initial_roles = ("BUY",)
    activation, diagnostic = derive_initial_epoch_with_economic_diagnostic(
        configuration=configuration,
        observation=observation,
        decision_time=decision_time,
        activation_price=observation.reference_price,
        derivation_causation_id=cause_id,
        venue_rules=venue_rules.evidence,
        bootstrap_evidence=bootstrap_evidence,
        admission_context=PlanAdmissionContext.initial(),
        initial_roles=initial_roles,
    )
    if activation.epoch is None or not activation.ladder_placement_allowed:
        reasons = dict.fromkeys(
            gate.reason
            for gate in activation.gates
            if getattr(gate.outcome, "value", None) != "PASSED"
        )
        raise TestnetGridPlanRefused("canonical Testnet plan was refused: " + ", ".join(reasons))

    cause = DecisionCause(
        schema_version="decision-cause/v1",
        kind=DecisionKind.INITIAL,
        event_id=cause_id,
        source_system="binance-testnet-public",
        source_stream=f"kline_{candles.interval}:{profile.symbol}:{candles.generation_identity}",
        source_sequence=latest.sequence,
        generation_id=candles.generation_identity,
    )
    fee_policy_id = content_identity(
        "testnet-grid-fee-policy/v1",
        {
            "bootstrap_policy_id": policy.policy_id,
            "maker_fee": policy.maker_fee,
            "taker_fee": policy.taker_fee,
            "fee_reserve": profile.fee_reserve_quote,
        },
    )
    decision = decide_initial_orders(
        OrderDecisionInput(
            schema_version="order-decision-input/v2",
            run_id=run_id,
            allocation_id=allocation_id,
            epoch=activation.epoch,
            allocation=allocation,
            cause=cause,
            fee_policy_id=fee_policy_id,
            initial_roles=initial_roles,
            safety_evaluation=safety,
        )
    )
    return TestnetGridProposal(
        grid_id=profile.grid_id,
        symbol=profile.symbol,
        allocation_id=allocation_id,
        run_id=run_id,
        effective_profile_id=profile.effective_profile_id,
        strategy_configuration=configuration,
        epoch=activation.epoch,
        cause=cause,
        decision=decision,
        local_max_open_buy_notional=profile.local_max_open_buy_notional,
        economic_diagnostic=diagnostic,
    )


@dataclass(frozen=True, slots=True)
class TestnetCandleInput:
    grid_id: str
    symbol: str
    generation_identity: str
    candle: CandleBar
    received_at: DomainTime
    __test__ = False


@dataclass(frozen=True, slots=True)
class TestnetFeedEnqueueResult:
    accepted: bool
    reason: str
    __test__ = False


@dataclass(frozen=True, slots=True)
class TestnetScheduledCandle:
    market_input: TestnetCandleInput
    decision_key: str
    new_exposure_allowed: bool
    refusal_reason: str | None = None
    __test__ = False


@dataclass(slots=True)
class _GridQueue:
    symbol: str
    generation_identity: str
    last_sequence: int | None
    last_closed_at: DomainTime | None
    pending: list[TestnetCandleInput]
    blocked_reason: str | None = None
    blocked_gap: tuple[int, int] | None = None


class TestnetSymbolFeedScheduler:
    """Bounded round-robin feed handoff; it never owns settlement or dispatch."""

    __test__ = False

    def __init__(
        self,
        *,
        maximum_pending_per_grid: int = 64,
        maximum_market_age: timedelta = timedelta(minutes=2),
    ) -> None:
        if maximum_pending_per_grid < 1:
            raise ValueError("per-grid feed queue bound must be positive")
        if maximum_market_age <= timedelta(0):
            raise ValueError("market freshness bound must be positive")
        self._maximum_pending_per_grid = maximum_pending_per_grid
        self._maximum_market_age = maximum_market_age
        self._queues: dict[str, _GridQueue] = {}
        self._ready_order: deque[str] = deque()
        self._symbol_owner: dict[str, str] = {}
        self._shared_failure: str | None = None

    def register_grid(
        self,
        *,
        grid_id: str,
        symbol: str,
        generation_identity: str,
        last_sequence: int | None = None,
        last_closed_at: DomainTime | None = None,
    ) -> None:
        if not grid_id or not symbol or not generation_identity:
            raise ValueError("feed registration requires grid, symbol, and generation identities")
        if grid_id in self._queues or symbol in self._symbol_owner:
            raise ValueError("each active Testnet grid and symbol must be registered once")
        if last_sequence is not None and last_sequence <= 0:
            raise ValueError("last processed candle sequence must be positive")
        self._queues[grid_id] = _GridQueue(
            symbol=symbol,
            generation_identity=generation_identity,
            last_sequence=last_sequence,
            last_closed_at=last_closed_at,
            pending=[],
        )
        self._symbol_owner[symbol] = grid_id
        self._ready_order.append(grid_id)

    def enqueue(self, market_input: TestnetCandleInput) -> TestnetFeedEnqueueResult:
        queue = self._queues.get(market_input.grid_id)
        if queue is None or market_input.symbol != queue.symbol:
            return TestnetFeedEnqueueResult(False, "grid_symbol_binding_mismatch")
        if market_input.generation_identity != queue.generation_identity:
            return TestnetFeedEnqueueResult(False, "market_generation_mismatch")
        if not market_input.candle.complete:
            return TestnetFeedEnqueueResult(False, "candle_not_closed")
        if market_input.received_at.value < market_input.candle.closed_at.value:
            return TestnetFeedEnqueueResult(False, "market_receipt_precedes_candle_close")
        if queue.blocked_reason is not None and queue.blocked_gap is None:
            return TestnetFeedEnqueueResult(False, queue.blocked_reason)
        sequence = market_input.candle.sequence
        if queue.last_sequence is not None and sequence <= queue.last_sequence:
            return TestnetFeedEnqueueResult(False, "duplicate_or_old_candle")
        for pending in queue.pending:
            if pending.candle.sequence == sequence:
                reason = (
                    "duplicate_candle"
                    if pending.candle == market_input.candle
                    else "conflicting_candle_sequence"
                )
                if reason == "conflicting_candle_sequence":
                    queue.blocked_reason = reason
                    queue.blocked_gap = None
                return TestnetFeedEnqueueResult(False, reason)
        if len(queue.pending) >= self._maximum_pending_per_grid:
            queue.blocked_reason = "symbol_feed_queue_overflow"
            queue.blocked_gap = None
            return TestnetFeedEnqueueResult(False, queue.blocked_reason)
        queue.pending.append(market_input)
        queue.pending.sort(key=lambda item: item.candle.sequence)
        if queue.blocked_gap is not None:
            expected, _received = queue.blocked_gap
            if any(item.candle.sequence == expected for item in queue.pending):
                queue.blocked_gap = None
                queue.blocked_reason = None
        return TestnetFeedEnqueueResult(True, "accepted")

    def set_shared_evidence_failure(self, reason: str | None) -> None:
        if reason is not None and not reason.strip():
            raise ValueError("shared evidence failure reason must be non-empty")
        self._shared_failure = reason

    def reset_grid(
        self,
        *,
        grid_id: str,
        generation_identity: str,
        after_sequence: int | None,
        after_closed_at: DomainTime | None,
    ) -> None:
        """Resume one held feed only after caller supplies a recovered watermark."""
        queue = self._queues[grid_id]
        if not generation_identity:
            raise ValueError("recovered market generation identity is required")
        if after_sequence is not None and after_sequence <= 0:
            raise ValueError("recovered candle watermark must be positive")
        if (
            generation_identity == queue.generation_identity
            and queue.last_sequence is not None
            and (after_sequence is None or after_sequence < queue.last_sequence)
        ):
            raise ValueError("same-generation recovery cannot roll back the candle watermark")
        if queue.last_closed_at is not None and (
            after_closed_at is None or after_closed_at.value < queue.last_closed_at.value
        ):
            raise ValueError("recovered candle close time cannot regress")
        queue.generation_identity = generation_identity
        queue.last_sequence = after_sequence
        queue.last_closed_at = after_closed_at
        queue.pending.clear()
        queue.blocked_reason = None
        queue.blocked_gap = None

    def next_candle(self, *, now: DomainTime) -> TestnetScheduledCandle | None:
        """Return one fair item; shared failure blocks only new exposure work."""
        for _ in range(len(self._ready_order)):
            grid_id = self._ready_order.popleft()
            self._ready_order.append(grid_id)
            queue = self._queues[grid_id]
            if queue.blocked_reason is not None or not queue.pending:
                continue
            market_input = queue.pending[0]
            candle = market_input.candle
            if queue.last_sequence is not None:
                expected = queue.last_sequence + 1
                if candle.sequence > expected:
                    queue.blocked_reason = "symbol_candle_sequence_gap"
                    queue.blocked_gap = (expected, candle.sequence)
                    return TestnetScheduledCandle(
                        market_input,
                        _decision_key(market_input),
                        False,
                        queue.blocked_reason,
                    )
                if candle.sequence < expected:
                    queue.pending.pop(0)
                    return TestnetScheduledCandle(
                        market_input,
                        _decision_key(market_input),
                        False,
                        "duplicate_or_old_candle",
                    )
                if queue.last_closed_at is not None and (
                    candle.closed_at.value - queue.last_closed_at.value != timedelta(minutes=1)
                ):
                    queue.blocked_reason = "symbol_candle_time_gap"
                    # The sequence is present but its event time is invalid; only
                    # an explicit continuity recovery can establish a new base.
                    queue.blocked_gap = None
                    return TestnetScheduledCandle(
                        market_input,
                        _decision_key(market_input),
                        False,
                        queue.blocked_reason,
                    )
            age = now.value - market_input.received_at.value
            if age < timedelta(0) or age > self._maximum_market_age:
                queue.pending.pop(0)
                queue.blocked_reason = "symbol_market_evidence_stale"
                queue.blocked_gap = None
                return TestnetScheduledCandle(
                    market_input,
                    _decision_key(market_input),
                    False,
                    queue.blocked_reason,
                )
            candle_age = now.value - candle.closed_at.value
            if candle_age < timedelta(0) or candle_age > self._maximum_market_age:
                queue.pending.pop(0)
                queue.blocked_reason = "symbol_closed_candle_stale"
                queue.blocked_gap = None
                return TestnetScheduledCandle(
                    market_input,
                    _decision_key(market_input),
                    False,
                    queue.blocked_reason,
                )
            queue.pending.pop(0)
            queue.last_sequence = candle.sequence
            queue.last_closed_at = candle.closed_at
            shared_failure = self._shared_failure
            return TestnetScheduledCandle(
                market_input,
                _decision_key(market_input),
                shared_failure is None,
                None if shared_failure is None else f"shared_evidence_failed:{shared_failure}",
            )
        return None


class TestnetSymbolMarketRouter:
    """Route already-normalized public evidence without sharing symbol state."""

    __test__ = False

    def __init__(
        self,
        *,
        profiles: tuple[TestnetGridProfile, ...],
        generation_by_symbol: dict[str, str],
        scheduler: TestnetSymbolFeedScheduler | None = None,
    ) -> None:
        if not profiles or len({profile.symbol for profile in profiles}) != len(profiles):
            raise ValueError("market routing requires distinct active grid symbols")
        if set(generation_by_symbol) != {profile.symbol for profile in profiles}:
            raise ValueError("one active market generation is required per profile symbol")
        self._profile_by_symbol = {profile.symbol: profile for profile in profiles}
        self._generation_by_symbol = dict(generation_by_symbol)
        self.scheduler = scheduler or TestnetSymbolFeedScheduler()
        for profile in profiles:
            self.scheduler.register_grid(
                grid_id=profile.grid_id,
                symbol=profile.symbol,
                generation_identity=generation_by_symbol[profile.symbol],
            )
        self._quote_by_symbol: dict[str, BestBidOffer] = {}
        self._depth_by_symbol: dict[str, DepthDerivedBBOObservation] = {}

    def receive_market_event(self, event: BinancePublicMarketEvent) -> TestnetFeedEnqueueResult:
        """Accept only typed events normalized by the Binance public ingress."""
        profile = self._profile_by_symbol.get(event.symbol)
        if profile is None:
            return TestnetFeedEnqueueResult(False, "unknown_market_symbol")
        if event.generation_identity != self._generation_by_symbol[event.symbol]:
            return TestnetFeedEnqueueResult(False, "market_generation_mismatch")
        if event.kind is MarketEventKind.KLINE and event.closed_kline is not None:
            if event.closed_kline.received_time != event.received_time:
                return TestnetFeedEnqueueResult(False, "market_event_receipt_mismatch")
            return self.scheduler.enqueue(
                TestnetCandleInput(
                    grid_id=profile.grid_id,
                    symbol=event.symbol,
                    generation_identity=event.generation_identity,
                    candle=event.closed_kline.candle_bar,
                    received_at=event.received_time,
                )
            )
        if event.kind is MarketEventKind.BBO and event.book_ticker is not None:
            quote = event.best_bid_offer
            if quote is None:
                return TestnetFeedEnqueueResult(False, "market_quote_missing")
            if (
                quote.symbol != event.symbol
                or event.book_ticker.source_sequence_scope != event.source_sequence_scope
                or quote.source_sequence != event.source_sequence
                or quote.received_time != event.received_time
            ):
                return TestnetFeedEnqueueResult(False, "market_quote_scope_mismatch")
            previous = self._quote_by_symbol.get(event.symbol)
            if previous is not None and (
                quote.source_sequence <= previous.source_sequence
                or quote.received_time.value < previous.received_time.value
            ):
                return TestnetFeedEnqueueResult(False, "market_quote_out_of_order")
            self._quote_by_symbol[event.symbol] = quote
            return TestnetFeedEnqueueResult(True, "quote_updated")
        return TestnetFeedEnqueueResult(False, "market_event_kind_not_routable")

    def receive_depth_observation(
        self, observation: DepthDerivedBBOObservation
    ) -> TestnetFeedEnqueueResult:
        """Retain accepted depth separately; it never becomes executable quote freshness."""
        if observation.symbol not in self._profile_by_symbol:
            return TestnetFeedEnqueueResult(False, "unknown_market_symbol")
        if (
            observation.transport_generation_identity
            != self._generation_by_symbol[observation.symbol]
        ):
            return TestnetFeedEnqueueResult(False, "market_generation_mismatch")
        previous = self._depth_by_symbol.get(observation.symbol)
        if previous is not None and (
            observation.source_sequence <= previous.source_sequence
            or observation.received_time.value < previous.received_time.value
        ):
            return TestnetFeedEnqueueResult(False, "market_depth_out_of_order")
        self._depth_by_symbol[observation.symbol] = observation
        return TestnetFeedEnqueueResult(True, "depth_evidence_updated")

    def rebind_after_verified_overlap(
        self,
        *,
        symbol: str,
        generation_identity: str,
        after_sequence: int | None,
        after_closed_at: DomainTime | None,
    ) -> None:
        """Rotate one symbol after its caller verifies overlap continuity."""
        if symbol not in self._profile_by_symbol:
            raise ValueError("cannot rebind an unregistered Testnet market symbol")
        if not generation_identity:
            raise ValueError("verified market generation identity is required")
        profile = self._profile_by_symbol[symbol]
        self.scheduler.reset_grid(
            grid_id=profile.grid_id,
            generation_identity=generation_identity,
            after_sequence=after_sequence,
            after_closed_at=after_closed_at,
        )
        self._generation_by_symbol[symbol] = generation_identity
        self._quote_by_symbol.pop(symbol, None)
        self._depth_by_symbol.pop(symbol, None)

    def latest_quote(self, symbol: str) -> BestBidOffer | None:
        """Return latest routed BBO; the caller must apply its freshness policy."""
        return self._quote_by_symbol.get(symbol)

    def accepted_depth(self, symbol: str) -> DepthDerivedBBOObservation | None:
        return self._depth_by_symbol.get(symbol)


def _scaled_price(reference: Decimal, ratio: ExactDecimal) -> ExactDecimal:
    with localcontext() as context:
        context.prec = max(
            28, len(reference.as_tuple().digits) + len(ratio.decimal.as_tuple().digits) + 2
        )
        value = reference * ratio.decimal
    return ExactDecimal.parse(format(value, "f"), kind="price")


def _decision_key(market_input: TestnetCandleInput) -> str:
    return content_identity(
        "testnet-symbol-candle-decision-key/v1",
        {
            "grid_id": market_input.grid_id,
            "symbol": market_input.symbol,
            "generation_identity": market_input.generation_identity,
            "sequence": market_input.candle.sequence,
            "closed_at": market_input.candle.closed_at,
        },
    )
