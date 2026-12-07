"""Build source-bound valuation and loss inputs for Engineering Paper.

This module is a pure calculation seam. Callers must load the allocation,
market binding, and loss baselines from the run's authoritative persisted
records. The returned facts do not establish clock, venue, runtime, or complete
safety authority and are not connected to runtime order decisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from gridlab.accounting.allocation import (
    AllocationProjection,
    EquityProjection,
    ValuationObservation,
    conservative_liquidation_equity,
    current_grid_equity,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import (
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LossFacts,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import BinanceAggregateTradeReconciliationPolicy
from gridlab.runtime.market_data import DepthDerivedBBOObservation


@dataclass(frozen=True, slots=True)
class PaperMarketBindingV1:
    """Immutable market identity loaded from the run-bound persisted metadata."""

    schema_version: str
    symbol: str
    base_asset: str
    quote_asset: str
    market_policy_identity: str
    market_generation_identity: str
    depth_generation_identity: str

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-market-binding/v1":
            raise ValueError("unsupported Paper market binding schema")
        if not all((self.symbol, self.base_asset, self.quote_asset)):
            raise ValueError("Paper market binding requires symbol and assets")
        if self.base_asset == self.quote_asset:
            raise ValueError("Paper market binding assets must differ")
        if not all(
            (
                _is_sha256_identity(self.market_policy_identity),
                bool(self.market_generation_identity),
                _is_sha256_identity(self.depth_generation_identity),
            )
        ):
            raise ValueError("Paper market policy and depth identities must be sha256 identities")


@dataclass(frozen=True, slots=True)
class PaperLossBaselinesV1:
    """Exact loss baselines explicitly loaded from persisted run evidence."""

    schema_version: str
    initial_equity: ExactDecimal
    risk_day_baseline: ExactDecimal
    run_high_water_mark: ExactDecimal
    initial_equity_identity: str
    risk_day_baseline_identity: str
    run_high_water_mark_identity: str
    prior_daily_loss_latched: bool
    prior_run_drawdown_latched: bool
    guardrail_recovery_approved: bool
    global_stop_latched: bool

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-loss-baselines/v1":
            raise ValueError("unsupported Paper loss baseline schema")
        if any(
            value.kind != "quote_quantity" or value.decimal <= 0
            for value in (
                self.initial_equity,
                self.risk_day_baseline,
                self.run_high_water_mark,
            )
        ):
            raise ValueError("Paper loss baselines must be positive exact quote quantities")
        if any(
            not _is_sha256_identity(value)
            for value in (
                self.initial_equity_identity,
                self.risk_day_baseline_identity,
                self.run_high_water_mark_identity,
            )
        ):
            raise ValueError("Paper loss baseline identities must be sha256 identities")
        if any(
            type(value) is not bool
            for value in (
                self.prior_daily_loss_latched,
                self.prior_run_drawdown_latched,
                self.guardrail_recovery_approved,
                self.global_stop_latched,
            )
        ):
            raise TypeError("Paper loss latch facts must be explicit booleans")

    @property
    def identity(self) -> str:
        return content_identity("engineering-paper-loss-baselines/v1", self)


@dataclass(frozen=True, slots=True)
class PaperLiquidationCostPolicyV1:
    """Explicit quote-fee and adverse-price assumptions for liquidation value."""

    schema_version: str
    fee_asset: str
    quote_fee_rate: ExactDecimal
    price_impact_rate: ExactDecimal
    policy_identity: str

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-liquidation-cost-policy/v1":
            raise ValueError("unsupported Paper liquidation cost policy schema")
        if not self.fee_asset:
            raise ValueError("Paper liquidation fee asset is required")
        if any(
            value.kind != "rate" or not Decimal(0) <= value.decimal < Decimal(1)
            for value in (self.quote_fee_rate, self.price_impact_rate)
        ):
            raise ValueError("Paper liquidation cost rates must be in [0, 1)")
        if not _is_sha256_identity(self.policy_identity):
            raise ValueError("Paper liquidation cost policy identity is required")
        if self.policy_identity != self.identity:
            raise ValueError("Paper liquidation cost policy identity does not match its values")

    @property
    def identity(self) -> str:
        return content_identity(
            "engineering-paper-liquidation-cost-policy/v1",
            {
                "fee_asset": self.fee_asset,
                "quote_fee_rate": self.quote_fee_rate,
                "price_impact_rate": self.price_impact_rate,
            },
        )


@dataclass(frozen=True, slots=True)
class PaperValuationLossEvidenceV2:
    """Exact valuation and loss facts bound to one allocation and depth event."""

    schema_version: str
    allocation_run_id: str
    allocation_id: str
    allocation_fingerprint: str
    allocation_processing_position: int
    market_binding: PaperMarketBindingV1
    depth_observation_identity: str
    observed_at: DomainTime
    received_at: DomainTime
    decision_time: DomainTime
    maximum_age: timedelta
    maximum_future_skew: timedelta
    liquidation_cost_policy: PaperLiquidationCostPolicyV1
    valuation_observation: ValuationObservation
    current_equity: EquityProjection
    conservative_equity: EquityProjection
    freshness: FreshnessEvidence
    loss_baselines_identity: str
    loss_facts: LossFacts

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-valuation-loss-evidence/v2":
            raise ValueError("unsupported Paper valuation evidence schema")
        if not self.allocation_run_id or not self.allocation_id:
            raise ValueError("Paper valuation evidence requires allocation identities")
        if self.allocation_processing_position < 0:
            raise ValueError("allocation processing position must be non-negative")
        if any(
            not _is_sha256_identity(value)
            for value in (
                self.allocation_fingerprint,
                self.depth_observation_identity,
                self.loss_baselines_identity,
            )
        ):
            raise ValueError("Paper valuation evidence identities must be sha256 identities")
        if self.maximum_age <= timedelta(0):
            raise ValueError("Paper valuation maximum age must be positive")
        if self.maximum_future_skew < timedelta(0):
            raise ValueError("Paper valuation future-skew bound cannot be negative")
        if self.freshness.evidence_class is not EvidenceClass.VALUATION:
            raise ValueError("Paper valuation evidence requires valuation freshness")
        if self.freshness.condition is not EvidenceCondition.HEALTHY:
            raise ValueError("Paper valuation evidence must be fresh")

    @property
    def identity(self) -> str:
        return content_identity("engineering-paper-valuation-loss-evidence/v2", self)


def build_paper_valuation_loss_evidence(
    *,
    allocation: AllocationProjection,
    expected_run_id: str,
    expected_allocation_id: str,
    market_binding: PaperMarketBindingV1,
    expected_market_policy_identity: str,
    market_data_policy: BinanceAggregateTradeReconciliationPolicy,
    observation: DepthDerivedBBOObservation,
    decision_time: DomainTime,
    maximum_age: timedelta,
    loss_baselines: PaperLossBaselinesV1,
    liquidation_cost_policy: PaperLiquidationCostPolicyV1,
) -> PaperValuationLossEvidenceV2:
    """Build current and conservative equity from exact allocated assets and depth BBO.

    The known best-bid quantity is treated as the entire safely valued sell
    quantity. If allocated base holdings exceed that level, valuation fails
    closed; this does not interpolate unseen depth levels.
    """
    if not isinstance(allocation, AllocationProjection):
        raise TypeError("Paper valuation requires a canonical AllocationProjection")
    if not isinstance(market_binding, PaperMarketBindingV1):
        raise TypeError("Paper valuation requires a persisted market binding")
    if not isinstance(observation, DepthDerivedBBOObservation):
        raise TypeError("Paper valuation requires a depth-derived BBO observation")
    if type(market_data_policy) is not BinanceAggregateTradeReconciliationPolicy:
        raise TypeError("Paper valuation requires the run-bound market freshness policy")
    if not isinstance(loss_baselines, PaperLossBaselinesV1):
        raise TypeError("Paper valuation requires explicit exact loss baselines")
    if not isinstance(liquidation_cost_policy, PaperLiquidationCostPolicyV1):
        raise TypeError("Paper valuation requires an explicit liquidation cost policy")
    if allocation.run_id == "" or allocation.allocation_id == "":
        raise ValueError("allocation projection identity is incomplete")
    if allocation.run_id != expected_run_id or allocation.allocation_id != expected_allocation_id:
        raise ValueError("allocation projection does not match the persisted run binding")
    if (
        market_binding.market_policy_identity != expected_market_policy_identity
        or market_data_policy.identity != expected_market_policy_identity
    ):
        raise ValueError("Paper market policy identity does not match the persisted run binding")
    if not allocation.last_invariants.passed:
        raise ValueError("allocation projection invariants are not satisfied")
    if observation.symbol != market_binding.symbol:
        raise ValueError("depth observation symbol does not match the run-bound market")
    if observation.transport_generation_identity != market_binding.market_generation_identity:
        raise ValueError("depth observation market generation does not match the run binding")
    if observation.depth_generation_identity != market_binding.depth_generation_identity:
        raise ValueError("depth observation depth generation does not match the run binding")
    if observation.coverage_status != "WITHIN_INITIAL_SNAPSHOT":
        raise ValueError("depth observation does not prove known-level coverage")
    if observation.derivation_rule_version != "binance-depth-derived-bbo/v1":
        raise ValueError("unsupported depth-derived BBO rule")
    if maximum_age <= timedelta(0):
        raise ValueError("Paper valuation maximum age must be positive")
    maximum_future_skew = timedelta(seconds=market_data_policy.max_exchange_future_skew_seconds)
    if observation.event_time.value - observation.received_time.value > maximum_future_skew:
        raise ValueError("depth observation exceeds the configured exchange future skew")
    if observation.received_time.value > decision_time.value:
        raise ValueError("depth observation was received after the decision time")
    if decision_time.value - observation.event_time.value > maximum_age:
        raise ValueError("depth valuation observation is stale")
    if decision_time.value - observation.received_time.value > maximum_age:
        raise ValueError("depth valuation receipt is stale")

    owned_assets = {
        balance.native_asset
        for balance in allocation.balances
        if balance.quantity != 0
        and balance.account.value in {"AVAILABLE", "INVENTORY", "RESERVED", "RETAINED"}
    }
    allowed_assets = {market_binding.base_asset, market_binding.quote_asset}
    unsupported_assets = sorted(owned_assets - allowed_assets)
    if unsupported_assets:
        raise ValueError(f"unvalued allocation assets: {', '.join(unsupported_assets)}")
    base_holdings = allocation.balance(market_binding.base_asset)
    bid_quantity = Decimal(observation.bid_quantity)
    if base_holdings < 0:
        raise ValueError("allocated base holdings cannot be negative")
    if base_holdings > bid_quantity:
        raise ValueError("known best-bid quantity does not cover allocated base holdings")
    if liquidation_cost_policy.fee_asset != market_binding.quote_asset:
        raise ValueError("liquidation valuation requires an explicit quote-asset fee policy")

    bid = Decimal(observation.bid_price)
    ask = Decimal(observation.ask_price)
    midpoint = (bid + ask) / Decimal(2)
    conservative_rate = (
        bid
        * (Decimal(1) - liquidation_cost_policy.price_impact_rate.decimal)
        * (Decimal(1) - liquidation_cost_policy.quote_fee_rate.decimal)
    )
    valuation = ValuationObservation.create(
        market_binding.base_asset,
        market_binding.quote_asset,
        format(midpoint, "f"),
        format(conservative_rate, "f"),
    )
    current = current_grid_equity(
        allocation,
        quote_asset=market_binding.quote_asset,
        observations=(valuation,),
    )
    conservative = conservative_liquidation_equity(
        allocation,
        quote_asset=market_binding.quote_asset,
        observations=(valuation,),
    )
    if current.amount is None or conservative.amount is None:
        raise ValueError("allocation equity contains assets without source-bound valuation")

    loss_facts = LossFacts(
        schema_version="loss-facts/v1",
        initial_equity=loss_baselines.initial_equity,
        risk_day_baseline=loss_baselines.risk_day_baseline,
        run_high_water_mark=loss_baselines.run_high_water_mark,
        conservative_liquidation_equity=ExactDecimal.parse(
            format(conservative.amount, "f"), kind="quote_quantity"
        ),
        prior_daily_loss_latched=loss_baselines.prior_daily_loss_latched,
        prior_run_drawdown_latched=loss_baselines.prior_run_drawdown_latched,
        guardrail_recovery_approved=loss_baselines.guardrail_recovery_approved,
        global_stop_latched=loss_baselines.global_stop_latched,
    )
    market_observation_identity = observation.content_identity
    return PaperValuationLossEvidenceV2(
        schema_version="engineering-paper-valuation-loss-evidence/v2",
        allocation_run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        allocation_fingerprint=allocation.fingerprint,
        allocation_processing_position=allocation.processing_position,
        market_binding=market_binding,
        depth_observation_identity=market_observation_identity,
        observed_at=observation.event_time,
        received_at=observation.received_time,
        decision_time=decision_time,
        maximum_age=maximum_age,
        maximum_future_skew=maximum_future_skew,
        liquidation_cost_policy=liquidation_cost_policy,
        valuation_observation=valuation,
        current_equity=current,
        conservative_equity=conservative,
        freshness=FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=EvidenceClass.VALUATION,
            condition=EvidenceCondition.HEALTHY,
            observed_at=observation.event_time,
            evidence_id=market_observation_identity,
        ),
        loss_baselines_identity=loss_baselines.identity,
        loss_facts=loss_facts,
    )


def _is_sha256_identity(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in value[7:])
    )
