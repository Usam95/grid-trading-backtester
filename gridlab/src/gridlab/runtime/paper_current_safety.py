"""Assemble current Engineering Paper safety from explicit persisted evidence.

This is a pure boundary: loaders supply typed, transaction-consistent records;
this module validates their bindings and delegates policy to the canonical
Paper evaluator. It does not read storage, infer missing facts, or authorize a
runtime start.
"""

from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field, fields
from datetime import timedelta

from gridlab.accounting.allocation import AllocationProjection
from gridlab.canonical._identity import (
    content_identity,
    identity_payload as canonical_identity_payload,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import (
    EngineeringPaperLocalExecutionEvidenceV1,
    EngineeringPaperSafetyEvaluationV1,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    RangeCondition,
    RecoveryObligation,
    SafetyRecoveryFacts,
    evaluate_engineering_paper_safety_posture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_safety_source import (
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourcePolicyV1,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.binance_public import BinanceAggregateTradeReconciliationPolicy
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_capital import (
    PaperCapitalCommitmentEvidenceV1,
    build_paper_capital_commitment_facts,
    current_paper_capital_source_identity,
)
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_clock_venue import (
    _current_venue_rules_from_validated_exchange_info,
    map_paper_clock_and_venue_evidence,
)
from gridlab.runtime.paper_safety_inputs import (
    PaperLiquidationCostPolicyV1,
    PaperLossBaselinesV1,
    PaperMarketBindingV1,
    PaperValuationLossEvidenceV2,
    build_paper_valuation_loss_evidence,
)


@dataclass(frozen=True, slots=True)
class PaperCurrentSafetyInputsV2:
    """All current decision inputs explicitly loaded from persisted evidence."""

    schema_version: str
    decision_time: DomainTime
    allocation: AllocationProjection
    active_epoch: GridPlanEpoch
    run_context: EngineeringPaperRunContext
    profile: EngineeringPaperProfile
    capital_policy: PaperCapitalSafetyPolicy
    capital_evidence: PaperCapitalCommitmentEvidenceV1
    market_binding: PaperMarketBindingV1
    market_data_policy: BinanceAggregateTradeReconciliationPolicy
    depth_observation: DepthDerivedBBOObservation
    loss_baselines: PaperLossBaselinesV1
    liquidation_cost_policy: PaperLiquidationCostPolicyV1
    maximum_valuation_age_seconds: int
    server_time_evidence: BinanceServerTimeEvidenceV1
    exchange_info_evidence: BinanceExchangeInfoEvidenceV1
    clock_policy: BinanceSafetySourcePolicyV1
    scheduling_delay: ExactDecimal
    execution_evidence: EngineeringPaperLocalExecutionEvidenceV1
    run_context_fingerprint: str
    profile_fingerprint: str
    paper_snapshot_fingerprint: str
    runtime_journal_position: int
    lifecycle: LifecycleFacts
    recovery: SafetyRecoveryFacts
    range_condition: RangeCondition
    recovery_obligations: tuple[RecoveryObligation, ...]
    other_freshness: tuple[FreshnessEvidence, ...]
    prior_global_stop_latched: bool
    pending_buy_decisions: tuple[ExactOrderIntent, ...] = ()
    execution_policy: EngineeringPaperExecutionPolicy | None = None

    def identity_payload(self) -> dict[str, object]:
        """Return every decision input, replacing raw source bytes with their digests."""
        payload: dict[str, object] = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in {"server_time_evidence", "exchange_info_evidence"}:
                value = value.identity
            else:
                value = canonical_identity_payload(value)
            payload[field.name] = value
        return payload

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-current-safety-inputs/v2":
            raise ValueError("unsupported current Paper safety input schema")
        typed_inputs = (
            (self.allocation, AllocationProjection, "allocation projection"),
            (self.active_epoch, GridPlanEpoch, "active epoch"),
            (self.run_context, EngineeringPaperRunContext, "run context"),
            (self.profile, EngineeringPaperProfile, "profile"),
            (self.capital_policy, PaperCapitalSafetyPolicy, "capital policy"),
            (self.capital_evidence, PaperCapitalCommitmentEvidenceV1, "capital evidence"),
            (self.market_binding, PaperMarketBindingV1, "market binding"),
            (
                self.market_data_policy,
                BinanceAggregateTradeReconciliationPolicy,
                "market freshness policy",
            ),
            (self.depth_observation, DepthDerivedBBOObservation, "depth observation"),
            (self.loss_baselines, PaperLossBaselinesV1, "loss baselines"),
            (self.liquidation_cost_policy, PaperLiquidationCostPolicyV1, "liquidation policy"),
            (self.server_time_evidence, BinanceServerTimeEvidenceV1, "server-time evidence"),
            (self.exchange_info_evidence, BinanceExchangeInfoEvidenceV1, "exchange-info evidence"),
            (self.clock_policy, BinanceSafetySourcePolicyV1, "clock policy"),
            (
                self.execution_evidence,
                EngineeringPaperLocalExecutionEvidenceV1,
                "execution evidence",
            ),
            (self.lifecycle, LifecycleFacts, "lifecycle facts"),
            (self.recovery, SafetyRecoveryFacts, "recovery facts"),
        )
        for value, expected, label in typed_inputs:
            if type(value) is not expected:
                raise TypeError(f"current Paper safety requires typed {label}")
        if (
            self.market_data_policy.identity != self.profile.market_data_policy_identity
            or self.market_binding.market_policy_identity
            != self.profile.market_data_policy_identity
        ):
            raise ValueError(
                "current Paper market freshness policy identity does not match profile"
            )
        if not isinstance(self.decision_time, DomainTime):
            raise TypeError("current Paper safety requires an explicit decision time")
        if (
            not isinstance(self.scheduling_delay, ExactDecimal)
            or self.scheduling_delay.kind != "duration_seconds"
        ):
            raise TypeError("current Paper safety requires a typed scheduler delay")
        if any(
            type(value) is not str or not value.startswith("sha256:")
            for value in (
                self.run_context_fingerprint,
                self.profile_fingerprint,
                self.paper_snapshot_fingerprint,
            )
        ):
            raise ValueError("persisted run, profile, and snapshot fingerprints are required")
        if type(self.runtime_journal_position) is not int or self.runtime_journal_position < 0:
            raise ValueError("persisted runtime journal position is required")
        if (
            type(self.maximum_valuation_age_seconds) is not int
            or self.maximum_valuation_age_seconds <= 0
        ):
            raise ValueError("maximum valuation age must be an explicit positive number of seconds")
        if type(self.prior_global_stop_latched) is not bool:
            raise TypeError("prior global stop latch must be explicit")
        object.__setattr__(self, "recovery_obligations", tuple(self.recovery_obligations))
        object.__setattr__(self, "other_freshness", tuple(self.other_freshness))
        if any(type(item) is not FreshnessEvidence for item in self.other_freshness):
            raise TypeError("current Paper safety freshness inputs must be typed evidence")
        if not isinstance(self.pending_buy_decisions, tuple) or any(
            type(item) is not ExactOrderIntent or item.side != "BUY"
            for item in self.pending_buy_decisions
        ):
            raise TypeError("current pending buy decisions must be a tuple of typed BUY intents")
        if self.execution_policy is not None:
            if type(self.execution_policy) is not EngineeringPaperExecutionPolicy:
                raise TypeError("current Paper safety execution policy must be explicitly typed")
            if (
                self.execution_policy.identity != self.profile.simulator_identity
                or self.execution_policy.base_asset != self.run_context.base_asset
                or self.execution_policy.quote_asset != self.run_context.quote_asset
            ):
                raise ValueError(
                    "current Paper safety execution policy differs from its profile/context"
                )
        classes = [item.evidence_class for item in self.other_freshness]
        if EvidenceClass.STRATEGY_INPUT not in classes or not set(classes) <= {
            EvidenceClass.STRATEGY_INPUT,
            EvidenceClass.CONTROL_PATH,
        }:
            raise ValueError(
                "explicit strategy freshness and optional control-path evidence are required"
            )
        if len(classes) != len(set(classes)):
            raise ValueError("current Paper safety has duplicate freshness classes")


@dataclass(frozen=True, slots=True)
class PaperCurrentSafetyBundleV1:
    schema_version: str
    input_identity: str
    capital_evidence: PaperCapitalCommitmentEvidenceV1
    valuation_evidence: PaperValuationLossEvidenceV2
    execution_evidence: EngineeringPaperLocalExecutionEvidenceV1
    safety: EngineeringPaperSafetyEvaluationV1

    def __post_init__(self) -> None:
        if self.schema_version != "engineering-paper-current-safety-bundle/v1":
            raise ValueError("unsupported current Paper safety bundle schema")
        if not self.input_identity.startswith("sha256:"):
            raise ValueError("Paper safety bundle requires source identity")
        if self.safety.execution_evidence != self.execution_evidence:
            raise ValueError("Paper safety bundle execution evidence differs from evaluation")


def _derive_current_capital(
    *,
    allocation: AllocationProjection,
    epoch: GridPlanEpoch,
    context: EngineeringPaperRunContext,
    policy: PaperCapitalSafetyPolicy,
    quote_commitment: ExactDecimal,
    pending_buys: tuple[ExactOrderIntent, ...],
    execution_policy: EngineeringPaperExecutionPolicy | None,
) -> PaperCapitalCommitmentEvidenceV1:
    source_identity = current_paper_capital_source_identity(
        initial_source_identity=policy.source_commitment_identity,
        initial_source_value=policy.source_commitment_value,
        allocation_fingerprint=allocation.fingerprint,
        current_quote_commitment=quote_commitment,
    )
    return build_paper_capital_commitment_facts(
        allocation=allocation,
        expected_run_id=context.run_id,
        expected_allocation_id=context.allocation_id,
        epoch_id=epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        capital_envelope=policy.capital_envelope,
        still_effective_quote_commitment=quote_commitment,
        still_effective_quote_commitment_source_identity=source_identity,
        fee_reserve=policy.fee_reserve,
        projected_obligation_fees=policy.projected_obligation_fees,
        projected_terminal_fees=policy.projected_terminal_fees,
        authenticated_order_limit=policy.local_simulator_max_order_count,
        foreign_open_orders=0,
        transition_active=False,
        bootstrap_active=False,
        transition_bootstrap_inventory=ExactDecimal.parse("0", kind="base_quantity"),
        proposed_maximum_inventory=policy.proposed_maximum_inventory,
        maximum_planned_inventory=policy.maximum_planned_inventory,
        pending_buy_decisions=pending_buys,
        fee_asset=execution_policy.fee_asset if execution_policy else None,
        fee_rate=(
            ExactDecimal.parse(format(execution_policy.fee_rate, "f"), kind="rate")
            if execution_policy
            else None
        ),
    )


@dataclass(frozen=True, slots=True)
class _PaperCurrentSafetyConstruction:
    allocation: AllocationProjection
    epoch: GridPlanEpoch
    context: EngineeringPaperRunContext
    policy: PaperCapitalSafetyPolicy
    quote_commitment: ExactDecimal
    pending_buys: tuple[ExactOrderIntent, ...]
    execution_policy: EngineeringPaperExecutionPolicy | None
    capital_evidence: PaperCapitalCommitmentEvidenceV1 = dataclass_field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "capital_evidence",
            _derive_current_capital(
                allocation=self.allocation,
                epoch=self.epoch,
                context=self.context,
                policy=self.policy,
                quote_commitment=self.quote_commitment,
                pending_buys=self.pending_buys,
                execution_policy=self.execution_policy,
            ),
        )

    def build(self, inputs: PaperCurrentSafetyInputsV2) -> PaperCurrentSafetyBundleV1:
        return self.build_with_venue_rules(inputs)[0]

    def build_with_venue_rules(
        self, inputs: PaperCurrentSafetyInputsV2
    ) -> tuple[PaperCurrentSafetyBundleV1, VenueRuleEvidence]:
        return _build_paper_current_safety_bundle(inputs, self)

    def assert_bound(self, inputs: PaperCurrentSafetyInputsV2) -> None:
        if (
            inputs.allocation is not self.allocation
            or inputs.active_epoch is not self.epoch
            or inputs.run_context is not self.context
            or inputs.capital_policy is not self.policy
            or inputs.execution_policy is not self.execution_policy
            or inputs.pending_buy_decisions != self.pending_buys
            or inputs.capital_evidence is not self.capital_evidence
        ):
            raise ValueError("current Paper safety inputs differ from their capital sources")


def build_paper_current_safety_bundle(
    inputs: PaperCurrentSafetyInputsV2,
) -> PaperCurrentSafetyBundleV1:
    """Validate provenance, derive current facts, and evaluate Paper safety."""
    if type(inputs) is not PaperCurrentSafetyInputsV2:
        raise TypeError("current Paper safety requires typed persisted inputs")
    return _build_paper_current_safety_bundle(inputs, None)[0]


def _build_paper_current_safety_bundle(
    inputs: PaperCurrentSafetyInputsV2,
    construction: _PaperCurrentSafetyConstruction | None,
) -> tuple[PaperCurrentSafetyBundleV1, VenueRuleEvidence]:
    allocation = inputs.allocation
    policy = inputs.capital_policy
    capital = inputs.capital_evidence
    epoch = inputs.active_epoch
    execution = inputs.execution_evidence
    if not isinstance(allocation, AllocationProjection) or not allocation.last_invariants.passed:
        raise ValueError("current allocation projection is absent or invalid")
    epoch_id = epoch.epoch_id
    context = inputs.run_context
    profile = inputs.profile
    profile_identity = profile.profile_identity
    allocation_fingerprint = allocation.fingerprint
    if (context.run_id, context.allocation_id) != (allocation.run_id, allocation.allocation_id):
        raise ValueError("persisted run context does not match the current allocation")
    if context.profile_identity != profile_identity:
        raise ValueError("persisted run context does not bind the supplied Paper profile")
    if inputs.run_context_fingerprint != context.identity:
        raise ValueError("explicit run-context fingerprint does not match persisted context")
    if inputs.profile_fingerprint != profile_identity:
        raise ValueError("explicit profile fingerprint does not match persisted profile")
    if context.strategy_configuration_identity != profile.strategy_configuration_identity:
        raise ValueError("persisted Paper profile configuration differs from the run context")
    if (context.symbol, context.base_asset, context.quote_asset) != (
        inputs.market_binding.symbol,
        inputs.market_binding.base_asset,
        inputs.market_binding.quote_asset,
    ):
        raise ValueError("persisted market binding differs from the run context")
    if policy.simulator_policy_identity != profile.simulator_identity:
        raise ValueError("Paper capital policy simulator identity differs from persisted profile")
    if policy.simulator_policy_identity != inputs.execution_evidence.policy_fingerprint:
        raise ValueError("local execution evidence does not bind the Paper simulator policy")
    policy.assert_matches_run(
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch_id=epoch_id,
        base_asset=policy.base_asset,
        quote_asset=policy.quote_asset,
        simulator_policy_identity=policy.simulator_policy_identity,
        simulator_max_open_orders=policy.local_simulator_max_order_count,
    )
    if (capital.run_id, capital.allocation_id, capital.epoch_id) != (
        allocation.run_id,
        allocation.allocation_id,
        epoch_id,
    ):
        raise ValueError("capital evidence does not match the current run, allocation, and epoch")
    if capital.allocation_fingerprint != allocation_fingerprint:
        raise ValueError("capital evidence is stale for the current allocation projection")
    if (policy.base_asset, policy.quote_asset) != (
        inputs.market_binding.base_asset,
        inputs.market_binding.quote_asset,
    ):
        raise ValueError("Paper capital policy assets differ from persisted market binding")
    expected_capital_source_identity = current_paper_capital_source_identity(
        initial_source_identity=policy.source_commitment_identity,
        initial_source_value=policy.source_commitment_value,
        allocation_fingerprint=allocation_fingerprint,
        current_quote_commitment=capital.source_quote_commitment,
    )
    if capital.source_identity != expected_capital_source_identity:
        raise ValueError(
            "current capital commitment source is not bound to the policy and allocation"
        )
    facts = capital.capital_facts
    if (
        facts.capital_envelope != policy.capital_envelope
        or facts.fee_reserve != policy.fee_reserve
        or facts.projected_obligation_fees != policy.projected_obligation_fees
        or facts.projected_terminal_fees != policy.projected_terminal_fees
        or facts.proposed_maximum_inventory != policy.proposed_maximum_inventory
        or facts.maximum_planned_inventory != policy.maximum_planned_inventory
        or facts.authenticated_order_limit != policy.local_simulator_max_order_count
    ):
        raise ValueError("current capital facts differ from persisted Paper policy bounds")
    if construction is None:
        expected_capital = _derive_current_capital(
            allocation=allocation,
            epoch=epoch,
            context=context,
            policy=policy,
            quote_commitment=capital.source_quote_commitment,
            pending_buys=inputs.pending_buy_decisions,
            execution_policy=inputs.execution_policy,
        )
    else:
        construction.assert_bound(inputs)
        expected_capital = construction.capital_evidence
    if capital.capital_facts != expected_capital.capital_facts:
        raise ValueError("current capital facts do not match the canonical allocation projection")
    if (execution.allocation_fingerprint, execution.allocation_processing_position) != (
        allocation_fingerprint,
        allocation.processing_position,
    ):
        raise ValueError("local execution evidence is stale for the current allocation")
    if (
        execution.run_context_fingerprint != inputs.run_context_fingerprint
        or execution.profile_fingerprint != inputs.profile_fingerprint
        or execution.paper_snapshot_fingerprint != inputs.paper_snapshot_fingerprint
        or execution.runtime_journal_position != inputs.runtime_journal_position
    ):
        raise ValueError("local execution evidence is stale for the current persisted run state")
    if execution.policy_fingerprint != profile.simulator_identity:
        raise ValueError("local execution evidence does not bind the persisted simulator policy")
    if inputs.prior_global_stop_latched != inputs.loss_baselines.global_stop_latched:
        raise ValueError("global stop latch differs from persisted loss baseline evidence")
    if (
        execution.market_policy_fingerprint != inputs.market_binding.market_policy_identity
        or execution.market_generation != inputs.market_binding.market_generation_identity
    ):
        raise ValueError("local execution evidence market binding is stale")

    valuation = build_paper_valuation_loss_evidence(
        allocation=allocation,
        expected_run_id=allocation.run_id,
        expected_allocation_id=allocation.allocation_id,
        market_binding=inputs.market_binding,
        expected_market_policy_identity=inputs.market_binding.market_policy_identity,
        market_data_policy=inputs.market_data_policy,
        observation=inputs.depth_observation,
        decision_time=inputs.decision_time,
        maximum_age=timedelta(seconds=inputs.maximum_valuation_age_seconds),
        loss_baselines=inputs.loss_baselines,
        liquidation_cost_policy=inputs.liquidation_cost_policy,
    )
    clock, venue = map_paper_clock_and_venue_evidence(
        server_time=inputs.server_time_evidence,
        exchange_info=inputs.exchange_info_evidence,
        policy=inputs.clock_policy,
        decision_time=inputs.decision_time,
        scheduling_delay=inputs.scheduling_delay,
        epoch=epoch,
    )
    freshness = (
        valuation.freshness,
        *inputs.other_freshness,
        FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=EvidenceClass.CLOCK,
            condition=clock.condition,
            observed_at=clock.response_received_at,
            evidence_id=clock.evidence_id,
        ),
        FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=EvidenceClass.PRIVATE_STREAM,
            condition=EvidenceCondition.MISSING,
            observed_at=None,
            evidence_id=content_identity(
                "engineering-paper-private-stream-absent/v1",
                {"run_id": allocation.run_id, "decision_time": inputs.decision_time},
            ),
        ),
    )
    safety = evaluate_engineering_paper_safety_posture(
        decision_time=inputs.decision_time,
        capital=facts,
        loss=valuation.loss_facts,
        freshness=freshness,
        clock=clock,
        lifecycle=inputs.lifecycle,
        recovery=inputs.recovery,
        range_condition=inputs.range_condition,
        recovery_obligations=inputs.recovery_obligations,
        venue=venue,
        prior_global_stop_latched=inputs.prior_global_stop_latched,
        execution_evidence=execution,
    )
    identity = content_identity("engineering-paper-current-safety-input-identity/v2", inputs)
    return (
        PaperCurrentSafetyBundleV1(
            schema_version="engineering-paper-current-safety-bundle/v1",
            input_identity=identity,
            capital_evidence=capital,
            valuation_evidence=valuation,
            execution_evidence=execution,
            safety=safety,
        ),
        _current_venue_rules_from_validated_exchange_info(inputs.exchange_info_evidence, epoch),
    )
