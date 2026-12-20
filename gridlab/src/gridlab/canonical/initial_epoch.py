from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from enum import Enum
from fractions import Fraction

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import (
    AdaptationObservation,
    AdaptationState,
    decide_adaptation,
)
from gridlab.canonical.configuration import Spacing, StrategyConfiguration
from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import (
    AllocationAssumptions,
    BootstrapObligation,
    DerivedGridPlan,
    GridObligation,
    GridPlanEpoch,
    QuantizedRung,
    VenueRuleEvidence,
)
from gridlab.canonical.values import ExactDecimal


class ActivationLifecycle(str, Enum):
    REJECTED = "REJECTED"
    BOOTSTRAPPING = "BOOTSTRAPPING"
    ACTIVE = "ACTIVE"


class ActivationGateOutcome(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class ActivationGate:
    name: str
    outcome: ActivationGateOutcome
    reason: str

    def __post_init__(self) -> None:
        if not self.name or not self.reason:
            raise ValueError("activation gate name and reason are required")


@dataclass(frozen=True, slots=True)
class BootstrapEvidence:
    schema_version: str
    complete: bool
    net_base_confirmed: ExactDecimal
    evidence_id: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "bootstrap-evidence/v1":
            raise ValueError("unsupported bootstrap evidence schema")
        if self.net_base_confirmed.kind != "base_quantity" or self.net_base_confirmed.decimal < 0:
            raise ValueError("confirmed bootstrap inventory must be non-negative base quantity")
        if self.complete and not self.evidence_id:
            raise ValueError("complete bootstrap evidence requires an identity")

    @classmethod
    def incomplete(cls) -> BootstrapEvidence:
        return cls(
            schema_version="bootstrap-evidence/v1",
            complete=False,
            net_base_confirmed=ExactDecimal.parse("0", kind="base_quantity"),
            evidence_id=None,
        )


VENUE_RULE_MAX_AGE_SECONDS = 15 * 60
RESEARCH_PRINCIPAL_POINTS = tuple(Decimal(value) for value in range(10, 21))


@dataclass(frozen=True, slots=True)
class PlanAdmissionContext:
    schema_version: str
    still_effective_quote_commitment: ExactDecimal
    still_effective_inventory_commitment: ExactDecimal
    still_effective_order_count: int

    def __post_init__(self) -> None:
        if self.schema_version != "plan-admission-context/v1":
            raise ValueError("unsupported plan admission context schema")
        if (
            self.still_effective_quote_commitment.kind != "quote_quantity"
            or self.still_effective_quote_commitment.decimal < 0
        ):
            raise ValueError("still-effective quote commitment must be non-negative")
        if (
            self.still_effective_inventory_commitment.kind != "base_quantity"
            or self.still_effective_inventory_commitment.decimal < 0
        ):
            raise ValueError("still-effective inventory commitment must be non-negative")
        if self.still_effective_order_count < 0:
            raise ValueError("still-effective order count must be non-negative")

    @classmethod
    def initial(cls) -> PlanAdmissionContext:
        return cls(
            schema_version="plan-admission-context/v1",
            still_effective_quote_commitment=ExactDecimal.parse("0", kind="quote_quantity"),
            still_effective_inventory_commitment=ExactDecimal.parse("0", kind="base_quantity"),
            still_effective_order_count=0,
        )


@dataclass(frozen=True, slots=True)
class _ReservedAdmission(PlanAdmissionContext):
    predecessor: GridPlanEpoch


def _inventory_fits(context: PlanAdmissionContext, additional: Decimal) -> bool:
    limit = additional
    if isinstance(context, _ReservedAdmission):
        bound = context.predecessor.plan.maximum_planned_inventory
        if bound is None:
            return False
        limit = bound.decimal
    return Fraction(context.still_effective_inventory_commitment.decimal) + Fraction(
        additional
    ) <= Fraction(limit)


@dataclass(frozen=True, slots=True)
class PlanAdmissionAssessment:
    schema_version: str
    capital_envelope: ExactDecimal
    still_effective_quote_commitment: ExactDecimal
    proposed_quote_commitment: ExactDecimal
    bootstrap_quote_commitment: ExactDecimal
    total_quote_commitment: ExactDecimal
    fee_reserve: ExactDecimal
    still_effective_inventory_commitment: ExactDecimal
    additional_bootstrap_inventory: ExactDecimal
    maximum_planned_inventory: ExactDecimal
    total_worst_case_inventory: ExactDecimal
    still_effective_order_count: int
    proposed_order_count: int
    total_order_count: int
    venue_order_capacity: int | None
    foreign_open_orders: int

    def __post_init__(self) -> None:
        if self.schema_version != "plan-admission-assessment/v1":
            raise ValueError("unsupported plan admission assessment schema")
        quote_values = (
            self.capital_envelope,
            self.still_effective_quote_commitment,
            self.proposed_quote_commitment,
            self.bootstrap_quote_commitment,
            self.total_quote_commitment,
            self.fee_reserve,
        )
        if any(value.kind != "quote_quantity" or value.decimal < 0 for value in quote_values):
            raise ValueError("plan admission quote values must be non-negative quote quantities")
        inventory_values = (
            self.still_effective_inventory_commitment,
            self.additional_bootstrap_inventory,
            self.maximum_planned_inventory,
            self.total_worst_case_inventory,
        )
        if any(value.kind != "base_quantity" or value.decimal < 0 for value in inventory_values):
            raise ValueError("plan admission inventory values must be non-negative base quantities")
        counts = (
            self.still_effective_order_count,
            self.proposed_order_count,
            self.total_order_count,
            self.foreign_open_orders,
        )
        if any(count < 0 for count in counts):
            raise ValueError("plan admission order counts must be non-negative")
        if self.venue_order_capacity is not None and self.venue_order_capacity <= 0:
            raise ValueError("venue order capacity must be positive when provided")


@dataclass(frozen=True, slots=True)
class AdjacentCycleEconomics:
    schema_version: str
    buy_rung_index: int
    sell_rung_index: int
    buy_price: ExactDecimal
    sell_price: ExactDecimal
    cycle_quantity: ExactDecimal
    net_margin: ExactDecimal
    positive: bool
    reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "adjacent-cycle-economics/v1":
            raise ValueError("unsupported adjacent-cycle economics schema")
        if (
            self.buy_rung_index < 0
            or self.sell_rung_index < 0
            or self.buy_rung_index >= self.sell_rung_index
        ):
            raise ValueError("adjacent-cycle rung indices are invalid")
        if (
            self.buy_price.kind != "price"
            or self.sell_price.kind != "price"
            or self.buy_price.decimal <= 0
            or self.sell_price.decimal <= 0
        ):
            raise ValueError("adjacent-cycle prices must be positive exact prices")
        if self.cycle_quantity.kind != "base_quantity" or self.cycle_quantity.decimal <= 0:
            raise ValueError("adjacent-cycle quantity must be a positive base quantity")
        if self.net_margin.kind != "quote_quantity":
            raise ValueError("adjacent-cycle net margin must use quote quantity")
        if not self.reason:
            raise ValueError("adjacent-cycle economics reason is required")


@dataclass(frozen=True, slots=True)
class AdjacentCycleEconomicDiagnostic:
    buy_rung_index: int
    sell_rung_index: int
    intended_buy_price: ExactDecimal
    quantized_buy_price: ExactDecimal
    intended_sell_price: ExactDecimal
    quantized_sell_price: ExactDecimal
    buy_quantity_before_rounding: ExactDecimal
    buy_quantity: ExactDecimal
    buy_quantity_rounding_residual: ExactDecimal
    sell_quantity_before_rounding: ExactDecimal
    net_sell_quantity: ExactDecimal
    sell_quantity_rounding_residual: ExactDecimal
    minimum_quantity: ExactDecimal
    minimum_quantity_met: bool
    gross_buy_cost: ExactDecimal
    assumed_buy_fee_quote: ExactDecimal
    buy_cost_after_assumed_fee: ExactDecimal
    gross_sell_proceeds: ExactDecimal
    assumed_sell_fee_quote: ExactDecimal
    sell_proceeds_after_assumed_fee: ExactDecimal
    buy_notional: ExactDecimal
    paired_sell_notional: ExactDecimal
    buy_minimum_notional_met: bool
    paired_sell_minimum_notional_met: bool
    maker_fee_rate: ExactDecimal
    tick_size: ExactDecimal
    step_size: ExactDecimal
    minimum_notional: ExactDecimal
    execution_rounding_allowance: ExactDecimal
    required_safety_margin: ExactDecimal
    net_cycle_margin: ExactDecimal
    required_minimum_margin: ExactDecimal
    required_inequality: str
    shortfall: ExactDecimal
    economic_status: str


@dataclass(frozen=True, slots=True)
class InitialEpochRungDiagnostic:
    rung: QuantizedRung
    intended_price: ExactDecimal
    principal_per_rung: ExactDecimal
    quantity_before_rounding: ExactDecimal | None
    quantized_quantity: ExactDecimal | None
    quantity_rounding_residual: ExactDecimal | None
    notional: ExactDecimal | None
    evaluation_status: str
    rejection_reason: str | None


@dataclass(frozen=True, slots=True)
class InitialEpochEconomicDiagnostic:
    schema_version: str
    symbol: str
    observation_id: str
    market_source_system: str
    market_source_stream: str
    reference_price: ExactDecimal
    observation_time: DomainTime
    decision_time: DomainTime
    activation_price: ExactDecimal
    grid_lower: ExactDecimal
    grid_upper: ExactDecimal
    grid_width: ExactDecimal
    spacing: Spacing
    rung_count: int
    rung_evaluations: tuple[InitialEpochRungDiagnostic, ...]
    evaluation_reasons: tuple[str, ...]
    initial_order_roles: tuple[str, ...]
    initial_order_count: int
    initial_buy_order_count: int
    planned_buy_rung_count: int
    planned_sell_rung_count: int
    principal_per_rung: ExactDecimal
    initial_buy_principal: ExactDecimal
    buy_principal_commitment: ExactDecimal
    bootstrap_quote_commitment: ExactDecimal
    existing_quote_commitment: ExactDecimal
    total_quote_reservation: ExactDecimal
    fee_reserve: ExactDecimal
    quote_envelope: ExactDecimal
    quote_reservation_complete: bool
    quote_envelope_passes: bool | None
    venue_rules_id: str
    venue_environment: str
    venue_source_system: str
    venue_source_stream: str
    venue_rules_observed_at: DomainTime
    tick_size: ExactDecimal
    step_size: ExactDecimal
    minimum_price: ExactDecimal
    maximum_price: ExactDecimal | None
    minimum_quantity: ExactDecimal
    maximum_quantity: ExactDecimal | None
    minimum_notional: ExactDecimal
    maximum_notional: ExactDecimal | None
    maker_fee_rate: ExactDecimal
    taker_fee_rate: ExactDecimal
    fee_asset_treatment: str
    cycles: tuple[AdjacentCycleEconomicDiagnostic, ...]
    economic_status: str


@dataclass(frozen=True, slots=True)
class PrincipalFeasibilityPoint:
    principal: ExactDecimal
    feasible: bool
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "reasons", tuple(self.reasons))
        if self.principal.kind != "quote_quantity" or self.principal.decimal <= 0:
            raise ValueError("feasibility principal must be a positive quote quantity")
        if self.feasible and self.reasons:
            raise ValueError("feasible principal points cannot carry rejection reasons")
        if not self.feasible and not self.reasons:
            raise ValueError("infeasible principal points must explain their rejection")


@dataclass(frozen=True, slots=True)
class PrincipalFeasibilityReport:
    schema_version: str
    points: tuple[PrincipalFeasibilityPoint, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "points", tuple(self.points))
        if self.schema_version != "principal-feasibility-report/v1":
            raise ValueError("unsupported principal feasibility report schema")
        if not self.points:
            raise ValueError("principal feasibility points are required")


@dataclass(frozen=True, slots=True)
class PostOnlyRetryPolicy:
    schema_version: str
    order_type: str
    max_attempts: int
    retry_delays: tuple[ExactDecimal, ...]
    max_price_displacement_ratio: ExactDecimal
    max_adjacent_gap_fraction: ExactDecimal
    exhaustion_posture: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "retry_delays", tuple(self.retry_delays))
        if self.schema_version != "post-only-retry-policy/v1":
            raise ValueError("unsupported post-only retry policy schema")
        if self.order_type != "LIMIT_MAKER":
            raise ValueError("ordinary order type must remain LIMIT_MAKER")
        if self.max_attempts != 3 or self.exhaustion_posture != "REDUCE_ONLY":
            raise ValueError("post-only retry policy must preserve the accepted bounds")
        if len(self.retry_delays) != 2 or tuple(delay.decimal for delay in self.retry_delays) != (
            Decimal("0.25"),
            Decimal("1"),
        ):
            raise ValueError("post-only retry delays must remain 250 ms then one second")
        if any(
            delay.kind != "duration_seconds" or delay.decimal <= 0 for delay in self.retry_delays
        ):
            raise ValueError("post-only retry delays must be positive exact durations")
        if (
            self.max_price_displacement_ratio.kind != "ratio"
            or self.max_adjacent_gap_fraction.kind != "ratio"
            or self.max_price_displacement_ratio.decimal != Decimal("0.0025")
            or self.max_adjacent_gap_fraction.decimal != Decimal("0.25")
        ):
            raise ValueError("post-only retry displacement limits must match the accepted policy")

    @classmethod
    def accepted(cls) -> PostOnlyRetryPolicy:
        return cls(
            schema_version="post-only-retry-policy/v1",
            order_type="LIMIT_MAKER",
            max_attempts=3,
            retry_delays=(
                ExactDecimal.parse("0.25", kind="duration_seconds"),
                ExactDecimal.parse("1", kind="duration_seconds"),
            ),
            max_price_displacement_ratio=ExactDecimal.parse("0.0025", kind="ratio"),
            max_adjacent_gap_fraction=ExactDecimal.parse("0.25", kind="ratio"),
            exhaustion_posture="REDUCE_ONLY",
        )


@dataclass(frozen=True, slots=True)
class RuleFeeContract:
    schema_version: str
    venue_rule_evidence_id: str
    maker_fee: ExactDecimal
    taker_fee: ExactDecimal

    def __post_init__(self) -> None:
        if self.schema_version != "rule-fee-contract/v1":
            raise ValueError("unsupported rule/fee contract schema")
        if not self.venue_rule_evidence_id.startswith("sha256:"):
            raise ValueError("rule/fee contract requires a venue-rule evidence identity")
        if (
            self.maker_fee.kind != "fee_rate"
            or self.taker_fee.kind != "fee_rate"
            or self.maker_fee.decimal < 0
            or self.taker_fee.decimal < 0
        ):
            raise ValueError("rule/fee contract requires non-negative fee rates")

    @property
    def contract_id(self) -> str:
        return content_identity("rule-fee-contract/v1", self)


@dataclass(frozen=True, slots=True)
class InitialEpochActivation:
    schema_version: str
    lifecycle: ActivationLifecycle
    decision_state: AdaptationState
    gates: tuple[ActivationGate, ...]
    admission_context: PlanAdmissionContext
    admission_assessment: PlanAdmissionAssessment | None
    adjacent_cycle_economics: tuple[AdjacentCycleEconomics, ...]
    principal_feasibility: PrincipalFeasibilityReport
    post_only_retry_policy: PostOnlyRetryPolicy
    rule_fee_contract: RuleFeeContract
    derived_width: ExactDecimal | None
    epoch: GridPlanEpoch | None
    bootstrap_obligation: BootstrapObligation | None
    maximum_planned_inventory: ExactDecimal | None
    bootstrap_evidence: BootstrapEvidence
    ladder_placement_allowed: bool
    activation_pending: bool = False
    automatically_armed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "gates", tuple(self.gates))
        object.__setattr__(self, "adjacent_cycle_economics", tuple(self.adjacent_cycle_economics))
        if self.schema_version != "initial-epoch-activation/v1":
            raise ValueError("unsupported initial epoch activation schema")
        if not self.gates:
            raise ValueError("initial epoch activation gates are required")
        if self.activation_pending or self.automatically_armed:
            raise ValueError("initial activation cannot remain pending or automatically armed")
        if self.lifecycle is ActivationLifecycle.REJECTED:
            if self.epoch is not None or self.ladder_placement_allowed:
                raise ValueError("rejected activation cannot retain an epoch or ladder authority")
        elif self.epoch is None or self.bootstrap_obligation is None:
            raise ValueError("non-rejected activation requires an obligation-backed epoch")
        if self.lifecycle is ActivationLifecycle.ACTIVE and not self.ladder_placement_allowed:
            raise ValueError("active initial epoch must permit ladder placement")
        if self.lifecycle is ActivationLifecycle.BOOTSTRAPPING and self.ladder_placement_allowed:
            raise ValueError("bootstrapping cannot permit ladder placement")

    @property
    def replay_fingerprint(self) -> str:
        return content_identity("initial-epoch-activation/v1", self)


def _exact(value: Decimal, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind=kind)


@dataclass(frozen=True, slots=True)
class _PrincipalEvaluation:
    obligations: tuple[GridObligation, ...]
    buy_principal: Decimal
    bootstrap_inventory: Decimal
    bootstrap_quote_commitment: Decimal
    maximum_inventory: Decimal
    rung_diagnostics: tuple[InitialEpochRungDiagnostic, ...]
    obligations_complete: bool
    cycle_economics: tuple[AdjacentCycleEconomics, ...]
    cycle_diagnostics: tuple[AdjacentCycleEconomicDiagnostic, ...]
    reasons: tuple[str, ...]


def _round_to_increment(
    value: Decimal,
    increment: Decimal,
    *,
    rounding: str,
) -> Decimal:
    units = (value / increment).to_integral_value(rounding=rounding)
    return units * increment


def _rejected(
    *,
    decision_state: AdaptationState,
    reason: str,
    bootstrap_evidence: BootstrapEvidence,
    admission_context: PlanAdmissionContext,
    principal_feasibility: PrincipalFeasibilityReport,
    post_only_retry_policy: PostOnlyRetryPolicy,
    rule_fee_contract: RuleFeeContract,
    gates: tuple[ActivationGate, ...] = (),
) -> InitialEpochActivation:
    return InitialEpochActivation(
        schema_version="initial-epoch-activation/v1",
        lifecycle=ActivationLifecycle.REJECTED,
        decision_state=decision_state,
        gates=gates
        + (
            ActivationGate(
                "activation_eligibility",
                ActivationGateOutcome.FAILED,
                reason,
            ),
        ),
        admission_context=admission_context,
        admission_assessment=None,
        adjacent_cycle_economics=(),
        principal_feasibility=principal_feasibility,
        post_only_retry_policy=post_only_retry_policy,
        rule_fee_contract=rule_fee_contract,
        derived_width=None,
        epoch=None,
        bootstrap_obligation=None,
        maximum_planned_inventory=None,
        bootstrap_evidence=bootstrap_evidence,
        ladder_placement_allowed=False,
    )


def _derive_bounds(
    configuration: StrategyConfiguration,
    state: AdaptationState,
    reference_price: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    policy = configuration.adaptation_policy
    width = (
        policy.high_volatility_width.decimal
        if state is AdaptationState.RANGE_HIGH_VOLATILITY
        else policy.normal_width.decimal
    )
    width = min(width, policy.maximum_width.decimal)
    center = reference_price
    if state is AdaptationState.TREND_UP:
        center *= Decimal("1") + policy.maximum_upward_shift.decimal
    lower = max(
        center * (Decimal("1") - width),
        configuration.lower_bound_limit.decimal,
    )
    upper = min(
        center * (Decimal("1") + width),
        configuration.upper_bound_limit.decimal,
    )
    if lower >= upper:
        raise ValueError("immutable policy limits collapse the derived bounds")
    return lower, upper, width


def _derive_geometry(
    lower: Decimal,
    upper: Decimal,
    rung_count: int,
    spacing: Spacing,
) -> tuple[Decimal, ...]:
    if spacing is Spacing.ARITHMETIC:
        step = (upper - lower) / Decimal(rung_count - 1)
        return tuple(
            lower if index == 0 else upper if index == rung_count - 1 else lower + step * index
            for index in range(rung_count)
        )
    with localcontext() as context:
        context.prec = 50
        ratio = (upper / lower) ** (Decimal(1) / Decimal(rung_count - 1))
        return tuple(
            lower if index == 0 else upper if index == rung_count - 1 else lower * ratio**index
            for index in range(rung_count)
        )


def _venue_rules_gate(
    venue_rules: VenueRuleEvidence,
    *,
    decision_time: DomainTime,
) -> ActivationGate:
    age = decision_time.value - venue_rules.observed_at.value
    if age < timedelta(0):
        reason = "venue_rules_observed_in_the_future"
        outcome = ActivationGateOutcome.FAILED
    elif age > timedelta(seconds=VENUE_RULE_MAX_AGE_SECONDS):
        reason = "venue_rules_are_stale"
        outcome = ActivationGateOutcome.FAILED
    elif venue_rules.contradictory:
        reason = "venue_rules_are_contradictory"
        outcome = ActivationGateOutcome.FAILED
    elif venue_rules.symbol_status != "TRADING":
        reason = f"venue_rules_symbol_{venue_rules.symbol_status.lower()}"
        outcome = ActivationGateOutcome.FAILED
    elif not venue_rules.spot_trading_allowed:
        reason = "venue_rules_spot_trading_unsupported"
        outcome = ActivationGateOutcome.FAILED
    elif not venue_rules.limit_maker_supported:
        reason = "venue_rules_post_only_unsupported"
        outcome = ActivationGateOutcome.FAILED
    else:
        reason = "venue_rules_are_current_and_supported"
        outcome = ActivationGateOutcome.PASSED
    return ActivationGate("venue_rule_contract", outcome, reason)


def evaluate_adjacent_maker_cycle(
    *,
    left: QuantizedRung,
    right: QuantizedRung,
    buy_quantity: Decimal,
    principal: Decimal,
    maker_fee: ExactDecimal,
    venue_rules: VenueRuleEvidence,
    intended_buy_price: Decimal | None = None,
    intended_sell_price: Decimal | None = None,
) -> AdjacentCycleEconomicDiagnostic:
    """Apply the canonical rounded, conservative fee model to a specific pair."""
    if right.sell_price is None:
        raise ValueError("the paired rung has no directional SELL price")
    buy_quantity_before_rounding = principal / left.price.decimal
    sell_quantity_before_rounding = buy_quantity * (Decimal("1") - maker_fee.decimal)
    acquired = _round_to_increment(
        sell_quantity_before_rounding,
        venue_rules.step_size.decimal,
        rounding=ROUND_FLOOR,
    )
    execution_allowance = venue_rules.tick_size.decimal * acquired * Decimal("2")
    safety_margin = venue_rules.tick_size.decimal * acquired
    gross_buy_cost = left.price.decimal * buy_quantity
    buy_cost = gross_buy_cost * (Decimal("1") + maker_fee.decimal)
    assumed_buy_fee_quote = buy_cost - gross_buy_cost
    gross_sell_proceeds = right.sell_price.decimal * acquired
    sell_proceeds = gross_sell_proceeds * (Decimal("1") - maker_fee.decimal)
    assumed_sell_fee_quote = gross_sell_proceeds - sell_proceeds
    net_margin = sell_proceeds - buy_cost - execution_allowance - safety_margin
    positive = net_margin > 0
    minimum_quantity_met = acquired >= venue_rules.minimum_quantity.decimal
    if intended_buy_price is None:
        intended_buy_price = left.price.decimal
    if intended_sell_price is None:
        intended_sell_price = right.sell_price.decimal
    return AdjacentCycleEconomicDiagnostic(
        buy_rung_index=left.index,
        sell_rung_index=right.index,
        intended_buy_price=_exact(intended_buy_price, "price"),
        quantized_buy_price=left.buy_price or left.price,
        intended_sell_price=_exact(intended_sell_price, "price"),
        quantized_sell_price=right.sell_price,
        buy_quantity_before_rounding=_exact(buy_quantity_before_rounding, "base_quantity"),
        buy_quantity=_exact(buy_quantity, "base_quantity"),
        buy_quantity_rounding_residual=_exact(
            buy_quantity_before_rounding - buy_quantity, "base_quantity"
        ),
        sell_quantity_before_rounding=_exact(sell_quantity_before_rounding, "base_quantity"),
        net_sell_quantity=_exact(acquired, "base_quantity"),
        sell_quantity_rounding_residual=_exact(
            sell_quantity_before_rounding - acquired, "base_quantity"
        ),
        minimum_quantity=venue_rules.minimum_quantity,
        minimum_quantity_met=minimum_quantity_met,
        gross_buy_cost=_exact(gross_buy_cost, "quote_quantity"),
        assumed_buy_fee_quote=_exact(assumed_buy_fee_quote, "quote_quantity"),
        buy_cost_after_assumed_fee=_exact(buy_cost, "quote_quantity"),
        gross_sell_proceeds=_exact(gross_sell_proceeds, "quote_quantity"),
        assumed_sell_fee_quote=_exact(assumed_sell_fee_quote, "quote_quantity"),
        sell_proceeds_after_assumed_fee=_exact(sell_proceeds, "quote_quantity"),
        buy_notional=_exact(gross_buy_cost, "quote_quantity"),
        paired_sell_notional=_exact(gross_sell_proceeds, "quote_quantity"),
        buy_minimum_notional_met=gross_buy_cost >= venue_rules.minimum_notional.decimal,
        paired_sell_minimum_notional_met=(
            gross_sell_proceeds >= venue_rules.minimum_notional.decimal
        ),
        maker_fee_rate=maker_fee,
        tick_size=venue_rules.tick_size,
        step_size=venue_rules.step_size,
        minimum_notional=venue_rules.minimum_notional,
        execution_rounding_allowance=_exact(execution_allowance, "quote_quantity"),
        required_safety_margin=_exact(safety_margin, "quote_quantity"),
        net_cycle_margin=_exact(net_margin, "quote_quantity"),
        required_minimum_margin=_exact(Decimal("0"), "quote_quantity"),
        required_inequality="net_cycle_margin > 0",
        shortfall=_exact(max(Decimal("0"), -net_margin), "quote_quantity"),
        economic_status=(
            "REJECTED_FILTER" if not minimum_quantity_met else "PASS" if positive else "REJECTED"
        ),
    )


def _evaluate_principal(
    *,
    principal: Decimal,
    quantized_rungs: tuple[QuantizedRung, ...],
    configuration: StrategyConfiguration,
    venue_rules: VenueRuleEvidence,
    admission_context: PlanAdmissionContext,
    activation_price: Decimal,
    intended_rung_prices: tuple[Decimal, ...] | None = None,
) -> _PrincipalEvaluation:
    reasons: list[str] = []
    obligations: list[GridObligation] = []
    rung_diagnostics: list[InitialEpochRungDiagnostic] = []
    buy_principal = Decimal("0")
    bootstrap_inventory = Decimal("0")
    cycle_economics: list[AdjacentCycleEconomics] = []
    cycle_diagnostics: list[AdjacentCycleEconomicDiagnostic] = []
    quantities_by_rung: dict[int, Decimal] = {}

    def record_rung(
        rung: QuantizedRung,
        *,
        status: str,
        reason: str | None = None,
        quantity_before_rounding: Decimal | None = None,
        quantity: Decimal | None = None,
        notional: Decimal | None = None,
    ) -> None:
        intended_price = (
            intended_rung_prices[rung.index]
            if intended_rung_prices is not None
            else rung.price.decimal
        )
        rung_diagnostics.append(
            InitialEpochRungDiagnostic(
                rung=rung,
                intended_price=_exact(intended_price, "price"),
                principal_per_rung=_exact(principal, "quote_quantity"),
                quantity_before_rounding=(
                    _exact(quantity_before_rounding, "base_quantity")
                    if quantity_before_rounding is not None
                    else None
                ),
                quantized_quantity=(
                    _exact(quantity, "base_quantity") if quantity is not None else None
                ),
                quantity_rounding_residual=(
                    _exact(quantity_before_rounding - quantity, "base_quantity")
                    if quantity_before_rounding is not None and quantity is not None
                    else None
                ),
                notional=(_exact(notional, "quote_quantity") if notional is not None else None),
                evaluation_status=status,
                rejection_reason=reason,
            )
        )

    for rung in quantized_rungs:
        if rung.role == "INACTIVE":
            record_rung(rung, status="NOT_REQUIRED")
            continue
        if rung.price.decimal < venue_rules.minimum_price.decimal:
            reason = "quantized_price_below_minimum_price"
            reasons.append(reason)
            record_rung(rung, status="REJECTED", reason=reason)
            continue
        if (
            venue_rules.maximum_price is not None
            and rung.price.decimal > venue_rules.maximum_price.decimal
        ):
            reason = "quantized_price_above_maximum_price"
            reasons.append(reason)
            record_rung(rung, status="REJECTED", reason=reason)
            continue
        quantity_before_rounding = principal / rung.price.decimal
        base_quantity = _round_to_increment(
            quantity_before_rounding,
            venue_rules.step_size.decimal,
            rounding=ROUND_FLOOR,
        )
        notional = rung.price.decimal * base_quantity
        if base_quantity <= 0:
            reason = "quantized_obligation_zero_quantity"
            reasons.append(reason)
            record_rung(
                rung,
                status="REJECTED",
                reason=reason,
                quantity_before_rounding=quantity_before_rounding,
                quantity=base_quantity,
                notional=notional,
            )
            continue
        if base_quantity < venue_rules.minimum_quantity.decimal:
            reason = "quantized_obligation_below_minimum_quantity"
            reasons.append(reason)
            record_rung(
                rung,
                status="REJECTED",
                reason=reason,
                quantity_before_rounding=quantity_before_rounding,
                quantity=base_quantity,
                notional=notional,
            )
            continue
        if (
            venue_rules.maximum_quantity is not None
            and base_quantity > venue_rules.maximum_quantity.decimal
        ):
            reason = "quantized_obligation_above_maximum_quantity"
            reasons.append(reason)
            record_rung(
                rung,
                status="REJECTED",
                reason=reason,
                quantity_before_rounding=quantity_before_rounding,
                quantity=base_quantity,
                notional=notional,
            )
            continue
        if notional < venue_rules.minimum_notional.decimal:
            reason = "quantized_obligation_below_minimum_notional"
            reasons.append(reason)
            record_rung(
                rung,
                status="REJECTED",
                reason=reason,
                quantity_before_rounding=quantity_before_rounding,
                quantity=base_quantity,
                notional=notional,
            )
            continue
        if (
            venue_rules.maximum_notional is not None
            and notional > venue_rules.maximum_notional.decimal
        ):
            reason = "quantized_obligation_above_maximum_notional"
            reasons.append(reason)
            record_rung(
                rung,
                status="REJECTED",
                reason=reason,
                quantity_before_rounding=quantity_before_rounding,
                quantity=base_quantity,
                notional=notional,
            )
            continue
        record_rung(
            rung,
            status="PASSED",
            quantity_before_rounding=quantity_before_rounding,
            quantity=base_quantity,
            notional=notional,
        )
        quantity = _exact(base_quantity, "base_quantity")
        obligations.append(
            GridObligation(
                rung_index=rung.index,
                role=rung.role,
                fixed_quote_principal=_exact(principal, "quote_quantity"),
                base_quantity=quantity,
            )
        )
        quantities_by_rung[rung.index] = base_quantity
        if rung.role == "BUY":
            buy_principal += principal
        else:
            bootstrap_inventory += base_quantity

    if reasons:
        return _PrincipalEvaluation(
            obligations=(),
            buy_principal=buy_principal,
            bootstrap_inventory=bootstrap_inventory,
            bootstrap_quote_commitment=Decimal("0"),
            maximum_inventory=Decimal("0"),
            rung_diagnostics=tuple(rung_diagnostics),
            obligations_complete=False,
            cycle_economics=(),
            cycle_diagnostics=(),
            reasons=tuple(dict.fromkeys(reasons)),
        )

    fee_denominator = Decimal("1") - configuration.taker_fee.decimal
    if fee_denominator <= 0:
        raise ValueError("taker fee must remain below one for bootstrap coverage")
    gross_bootstrap = _round_to_increment(
        bootstrap_inventory / fee_denominator,
        venue_rules.step_size.decimal,
        rounding=ROUND_CEILING,
    )
    bootstrap_quote_commitment = gross_bootstrap * activation_price
    buy_inventory = sum(
        quantity
        for rung_index, quantity in quantities_by_rung.items()
        if next(rung.role for rung in quantized_rungs if rung.index == rung_index) == "BUY"
    )
    maximum_inventory = bootstrap_inventory + buy_inventory

    for left, right in zip(quantized_rungs, quantized_rungs[1:]):
        if left.role != "BUY" or right.role not in {"SELL", "INACTIVE"}:
            continue
        assert right.sell_price is not None
        buy_quantity = quantities_by_rung[left.index]
        cycle = evaluate_adjacent_maker_cycle(
            left=left,
            right=right,
            buy_quantity=buy_quantity,
            principal=principal,
            maker_fee=configuration.maker_fee,
            venue_rules=venue_rules,
            intended_buy_price=intended_rung_prices[left.index]
            if intended_rung_prices is not None
            else None,
            intended_sell_price=intended_rung_prices[right.index]
            if intended_rung_prices is not None
            else None,
        )
        cycle_diagnostics.append(cycle)
        minimum_quantity_met = cycle.minimum_quantity_met
        acquired = cycle.net_sell_quantity.decimal
        net_margin = cycle.net_cycle_margin.decimal
        positive = net_margin > 0
        if not minimum_quantity_met:
            reasons.append("adjacent_cycle_quantity_below_minimum_quantity")
            continue
        cycle_economics.append(
            AdjacentCycleEconomics(
                schema_version="adjacent-cycle-economics/v1",
                buy_rung_index=left.index,
                sell_rung_index=right.index,
                buy_price=left.price,
                sell_price=right.sell_price,
                cycle_quantity=_exact(acquired, "base_quantity"),
                net_margin=_exact(net_margin, "quote_quantity"),
                positive=positive,
                reason=(
                    "adjacent_cycle_positive_after_fees_rounding_allowance_and_margin"
                    if positive
                    else "adjacent_cycle_not_positive_after_fees_rounding_allowance_and_margin"
                ),
            )
        )

    return _PrincipalEvaluation(
        obligations=tuple(obligations),
        buy_principal=buy_principal,
        bootstrap_inventory=bootstrap_inventory,
        bootstrap_quote_commitment=bootstrap_quote_commitment,
        maximum_inventory=maximum_inventory,
        rung_diagnostics=tuple(rung_diagnostics),
        obligations_complete=True,
        cycle_economics=tuple(cycle_economics),
        cycle_diagnostics=tuple(cycle_diagnostics),
        reasons=tuple(dict.fromkeys(reasons)),
    )


def _initial_epoch_economic_diagnostic(
    *,
    configuration: StrategyConfiguration,
    observation: AdaptationObservation,
    decision_time: DomainTime,
    activation_price: ExactDecimal,
    lower: Decimal,
    upper: Decimal,
    width: Decimal,
    intended_rung_prices: tuple[Decimal, ...],
    quantized_rungs: tuple[QuantizedRung, ...],
    initial_roles: tuple[str, ...],
    evaluation: _PrincipalEvaluation,
    admission_context: PlanAdmissionContext,
    venue_rules: VenueRuleEvidence,
) -> InitialEpochEconomicDiagnostic:
    initial_buy_order_count = sum(
        1 for rung in quantized_rungs if rung.role == "BUY" and "BUY" in initial_roles
    )
    initial_order_count = sum(1 for rung in quantized_rungs if rung.role in initial_roles)
    planned_buy_rung_count = sum(
        1 for obligation in evaluation.obligations if obligation.role == "BUY"
    )
    planned_sell_rung_count = sum(
        1 for obligation in evaluation.obligations if obligation.role == "SELL"
    )
    total_quote_commitment = (
        admission_context.still_effective_quote_commitment.decimal
        + evaluation.buy_principal
        + evaluation.bootstrap_quote_commitment
    )
    total_quote_reservation = total_quote_commitment + configuration.fee_reserve.decimal
    if not evaluation.cycle_diagnostics:
        economic_status = "NOT_EVALUATED"
    elif all(item.economic_status == "PASS" for item in evaluation.cycle_diagnostics):
        economic_status = "PASS"
    else:
        economic_status = "REJECTED"
    return InitialEpochEconomicDiagnostic(
        schema_version="initial-epoch-economic-diagnostic/v1",
        symbol=configuration.symbol,
        observation_id=observation.observation_id,
        market_source_system=observation.source.system,
        market_source_stream=observation.source.stream,
        reference_price=observation.reference_price,
        observation_time=observation.event_time,
        decision_time=decision_time,
        activation_price=activation_price,
        grid_lower=_exact(lower, "price"),
        grid_upper=_exact(upper, "price"),
        grid_width=_exact(width, "ratio"),
        spacing=configuration.spacing,
        rung_count=configuration.rung_count,
        rung_evaluations=evaluation.rung_diagnostics,
        evaluation_reasons=evaluation.reasons,
        initial_order_roles=initial_roles,
        initial_order_count=initial_order_count,
        initial_buy_order_count=initial_buy_order_count,
        planned_buy_rung_count=planned_buy_rung_count,
        planned_sell_rung_count=planned_sell_rung_count,
        principal_per_rung=configuration.fixed_quote_principal,
        initial_buy_principal=_exact(
            configuration.fixed_quote_principal.decimal * initial_buy_order_count,
            "quote_quantity",
        ),
        buy_principal_commitment=_exact(evaluation.buy_principal, "quote_quantity"),
        bootstrap_quote_commitment=_exact(evaluation.bootstrap_quote_commitment, "quote_quantity"),
        existing_quote_commitment=admission_context.still_effective_quote_commitment,
        total_quote_reservation=_exact(total_quote_reservation, "quote_quantity"),
        fee_reserve=configuration.fee_reserve,
        quote_envelope=configuration.maximum_quote_capital,
        quote_reservation_complete=evaluation.obligations_complete,
        quote_envelope_passes=(
            total_quote_reservation <= configuration.maximum_quote_capital.decimal
            if evaluation.obligations_complete
            else None
        ),
        venue_rules_id=venue_rules.evidence_id,
        venue_environment=venue_rules.environment,
        venue_source_system=venue_rules.source.system,
        venue_source_stream=venue_rules.source.stream,
        venue_rules_observed_at=venue_rules.observed_at,
        tick_size=venue_rules.tick_size,
        step_size=venue_rules.step_size,
        minimum_price=venue_rules.minimum_price,
        maximum_price=venue_rules.maximum_price,
        minimum_quantity=venue_rules.minimum_quantity,
        maximum_quantity=venue_rules.maximum_quantity,
        minimum_notional=venue_rules.minimum_notional,
        maximum_notional=venue_rules.maximum_notional,
        maker_fee_rate=configuration.maker_fee,
        taker_fee_rate=configuration.taker_fee,
        fee_asset_treatment=(
            "Rate-only contract; the canonical cycle adds the maker rate to gross BUY quote cost, "
            "reduces acquired base before SELL lot-step flooring, and deducts the maker rate "
            "from gross SELL quote proceeds. No actual fee asset is observed or inferred."
        ),
        cycles=evaluation.cycle_diagnostics,
        economic_status=economic_status,
    )


def _admission_failures(
    *,
    evaluation: _PrincipalEvaluation,
    configuration: StrategyConfiguration,
    venue_rules: VenueRuleEvidence,
    admission_context: PlanAdmissionContext,
) -> tuple[str, ...]:
    reasons: list[str] = []
    total_order_count = (
        admission_context.still_effective_order_count
        + venue_rules.foreign_open_orders
        + len(evaluation.obligations)
    )
    if venue_rules.max_open_orders is not None and total_order_count > venue_rules.max_open_orders:
        reasons.append("planned_orders_exceed_venue_capacity")
    total_quote_commitment = (
        admission_context.still_effective_quote_commitment.decimal
        + evaluation.buy_principal
        + evaluation.bootstrap_quote_commitment
    )
    if (
        total_quote_commitment + configuration.fee_reserve.decimal
        > configuration.maximum_quote_capital.decimal
    ):
        reasons.append("planned_obligations_exceed_capital_envelope")
    if not _inventory_fits(admission_context, evaluation.maximum_inventory):
        reasons.append("planned_inventory_exceeds_maximum_inventory")
    if any(not item.positive for item in evaluation.cycle_economics):
        reasons.append("adjacent_cycle_not_positive_after_fees_rounding_allowance_and_margin")
    return tuple(dict.fromkeys(reasons))


def _principal_feasibility(
    *,
    quantized_rungs: tuple[QuantizedRung, ...],
    configuration: StrategyConfiguration,
    venue_rules: VenueRuleEvidence,
    admission_context: PlanAdmissionContext,
    activation_price: Decimal,
) -> PrincipalFeasibilityReport:
    points = []
    for principal in RESEARCH_PRINCIPAL_POINTS:
        evaluation = _evaluate_principal(
            principal=principal,
            quantized_rungs=quantized_rungs,
            configuration=configuration,
            venue_rules=venue_rules,
            admission_context=admission_context,
            activation_price=activation_price,
        )
        points.append(
            PrincipalFeasibilityPoint(
                principal=_exact(principal, "quote_quantity"),
                feasible=not (
                    evaluation.reasons
                    or _admission_failures(
                        evaluation=evaluation,
                        configuration=configuration,
                        venue_rules=venue_rules,
                        admission_context=admission_context,
                    )
                ),
                reasons=evaluation.reasons
                or _admission_failures(
                    evaluation=evaluation,
                    configuration=configuration,
                    venue_rules=venue_rules,
                    admission_context=admission_context,
                ),
            )
        )
    return PrincipalFeasibilityReport(
        schema_version="principal-feasibility-report/v1",
        points=tuple(points),
    )


def _derive_initial_epoch(
    *,
    configuration: StrategyConfiguration,
    observation: AdaptationObservation,
    decision_time: DomainTime,
    activation_price: ExactDecimal,
    derivation_causation_id: str,
    venue_rules: VenueRuleEvidence,
    bootstrap_evidence: BootstrapEvidence,
    admission_context: PlanAdmissionContext | None = None,
    initial_roles: tuple[str, ...] = ("BUY", "SELL"),
    economic_diagnostic_sink: Callable[[InitialEpochEconomicDiagnostic], None] | None = None,
) -> InitialEpochActivation:
    # Import locally to keep canonical package initialization independent from
    # the legacy execution package's convenience exports.
    from gridlab.core.enums import Side
    from gridlab.execution.exchange_rules import ExchangeQuantizer

    if activation_price.kind != "price" or activation_price.decimal <= 0:
        raise ValueError("activation price must be a positive exact price")
    if (
        not isinstance(initial_roles, tuple)
        or not initial_roles
        or any(role not in {"BUY", "SELL"} for role in initial_roles)
        or len(initial_roles) != len(set(initial_roles))
    ):
        raise ValueError("initial order roles must be a unique explicit BUY/SELL tuple")
    context = admission_context or PlanAdmissionContext.initial()
    post_only_retry_policy = PostOnlyRetryPolicy.accepted()
    rule_fee_contract = RuleFeeContract(
        schema_version="rule-fee-contract/v1",
        venue_rule_evidence_id=venue_rules.evidence_id,
        maker_fee=configuration.maker_fee,
        taker_fee=configuration.taker_fee,
    )
    decision = decide_adaptation(
        configuration.adaptation_policy,
        observation,
        decision_time,
    )
    placeholder_quantized_rungs = (
        QuantizedRung(0, activation_price, "INACTIVE"),
        QuantizedRung(
            1, _exact(activation_price.decimal + venue_rules.tick_size.decimal, "price"), "SELL"
        ),
    )
    principal_feasibility = _principal_feasibility(
        quantized_rungs=placeholder_quantized_rungs,
        configuration=configuration,
        venue_rules=venue_rules,
        admission_context=context,
        activation_price=activation_price.decimal,
    )
    evidence_gate = ActivationGate(
        "quality_approved_past_only_evidence",
        (
            ActivationGateOutcome.PASSED
            if decision.state is not AdaptationState.UNCERTAIN
            else ActivationGateOutcome.FAILED
        ),
        decision.reason,
    )
    if decision.state is AdaptationState.UNCERTAIN:
        return _rejected(
            decision_state=decision.state,
            reason=decision.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate,),
        )
    venue_gate = _venue_rules_gate(venue_rules, decision_time=decision_time)
    if venue_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=venue_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate),
        )

    lower, upper, width = _derive_bounds(
        configuration,
        decision.state,
        observation.reference_price.decimal,
    )
    bounds_gate = ActivationGate(
        "activation_price_strictly_inside_bounds",
        (
            ActivationGateOutcome.PASSED
            if lower < activation_price.decimal < upper
            else ActivationGateOutcome.FAILED
        ),
        (
            "activation_price_inside_derived_bounds"
            if lower < activation_price.decimal < upper
            else "activation_price_at_or_outside_derived_bounds"
        ),
    )
    if bounds_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=bounds_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate, bounds_gate),
        )

    unquantized = _derive_geometry(
        lower,
        upper,
        configuration.rung_count,
        configuration.spacing,
    )
    quantized_rungs: list[QuantizedRung] = []
    obligations: list[GridObligation] = []
    for index, price in enumerate(unquantized):
        if decision.state is AdaptationState.TREND_DOWN:
            provisional_role = "SELL" if price > activation_price.decimal else "INACTIVE"
        else:
            provisional_role = (
                "BUY"
                if price < activation_price.decimal
                else "SELL"
                if price > activation_price.decimal
                else "INACTIVE"
            )
        buy_price = ExchangeQuantizer.quantize_exact_price(
            price,
            venue_rules.tick_size.decimal,
            side=Side.BUY,
        )
        sell_price = ExchangeQuantizer.quantize_exact_price(
            price,
            venue_rules.tick_size.decimal,
            side=Side.SELL,
        )
        quantized_price = sell_price if provisional_role == "SELL" else buy_price
        role = (
            "INACTIVE"
            if quantized_price == activation_price.decimal
            else "BUY"
            if provisional_role == "BUY"
            else "SELL"
            if provisional_role == "SELL"
            else "INACTIVE"
        )
        if isinstance(context, _ReservedAdmission) and role == "SELL":
            role = "INACTIVE"
            quantized_price = buy_price
        rung = QuantizedRung(
            index,
            _exact(quantized_price, "price"),
            role,
            buy_price=_exact(buy_price, "price"),
            sell_price=_exact(sell_price, "price"),
        )
        quantized_rungs.append(rung)
    prices = tuple(rung.price.decimal for rung in quantized_rungs)
    if prices != tuple(sorted(set(prices))):
        return _rejected(
            decision_state=decision.state,
            reason="venue_quantization_collapsed_rungs",
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate, bounds_gate),
        )
    quantized_rung_tuple = tuple(quantized_rungs)
    principal_feasibility = _principal_feasibility(
        quantized_rungs=quantized_rung_tuple,
        configuration=configuration,
        venue_rules=venue_rules,
        admission_context=context,
        activation_price=activation_price.decimal,
    )
    evaluation = _evaluate_principal(
        principal=configuration.fixed_quote_principal.decimal,
        quantized_rungs=quantized_rung_tuple,
        configuration=configuration,
        venue_rules=venue_rules,
        admission_context=context,
        activation_price=activation_price.decimal,
        intended_rung_prices=tuple(unquantized),
    )
    if economic_diagnostic_sink is not None:
        economic_diagnostic_sink(
            _initial_epoch_economic_diagnostic(
                configuration=configuration,
                observation=observation,
                decision_time=decision_time,
                activation_price=activation_price,
                lower=lower,
                upper=upper,
                width=width,
                intended_rung_prices=tuple(unquantized),
                quantized_rungs=quantized_rung_tuple,
                initial_roles=initial_roles,
                evaluation=evaluation,
                admission_context=context,
                venue_rules=venue_rules,
            )
        )
    if evaluation.reasons:
        return _rejected(
            decision_state=decision.state,
            reason=evaluation.reasons[0],
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate, bounds_gate),
        )
    obligations = list(evaluation.obligations)

    net_bootstrap = sum(
        (
            obligation.base_quantity.decimal
            for obligation in obligations
            if obligation.role == "SELL" and obligation.base_quantity is not None
        ),
        Decimal("0"),
    )
    gross_bootstrap = _round_to_increment(
        net_bootstrap / (Decimal("1") - configuration.taker_fee.decimal),
        venue_rules.step_size.decimal,
        rounding=ROUND_CEILING,
    )
    bootstrap_obligation = BootstrapObligation(
        schema_version="bootstrap-obligation/v1",
        net_base_required=_exact(net_bootstrap, "base_quantity"),
        gross_base_required=_exact(gross_bootstrap, "base_quantity"),
        fee_base_coverage=_exact(gross_bootstrap - net_bootstrap, "base_quantity"),
    )
    buy_inventory = sum(
        (
            obligation.base_quantity.decimal
            for obligation in obligations
            if obligation.role == "BUY" and obligation.base_quantity is not None
        ),
        Decimal("0"),
    )
    maximum_inventory = _exact(net_bootstrap + buy_inventory, "base_quantity")
    buy_principal = sum(
        (
            obligation.fixed_quote_principal.decimal
            for obligation in obligations
            if obligation.role == "BUY"
        ),
        Decimal("0"),
    )
    planned_quote = (
        context.still_effective_quote_commitment.decimal
        + buy_principal
        + (gross_bootstrap * activation_price.decimal)
    )
    capital_gate = ActivationGate(
        "capital_and_fee_coverage",
        (
            ActivationGateOutcome.PASSED
            if planned_quote + configuration.fee_reserve.decimal
            <= configuration.maximum_quote_capital.decimal
            else ActivationGateOutcome.FAILED
        ),
        (
            "planned_obligations_fit_capital_envelope"
            if planned_quote + configuration.fee_reserve.decimal
            <= configuration.maximum_quote_capital.decimal
            else "planned_obligations_exceed_capital_envelope"
        ),
    )
    if capital_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=capital_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate, bounds_gate, capital_gate),
        )
    capacity_gate = ActivationGate(
        "order_capacity",
        (
            ActivationGateOutcome.PASSED
            if venue_rules.max_open_orders is None
            or (
                context.still_effective_order_count
                + venue_rules.foreign_open_orders
                + len(obligations)
                <= venue_rules.max_open_orders
            )
            else ActivationGateOutcome.FAILED
        ),
        (
            "planned_orders_fit_venue_capacity"
            if venue_rules.max_open_orders is None
            or (
                context.still_effective_order_count
                + venue_rules.foreign_open_orders
                + len(obligations)
                <= venue_rules.max_open_orders
            )
            else "planned_orders_exceed_venue_capacity"
        ),
    )
    if capacity_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=capacity_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(evidence_gate, venue_gate, bounds_gate, capital_gate, capacity_gate),
        )
    inventory_gate = ActivationGate(
        "maximum_planned_inventory",
        (
            ActivationGateOutcome.PASSED
            if _inventory_fits(context, maximum_inventory.decimal)
            else ActivationGateOutcome.FAILED
        ),
        (
            "still_effective_inventory_fits_proposed_maximum"
            if _inventory_fits(context, maximum_inventory.decimal)
            else "planned_inventory_exceeds_maximum_inventory"
        ),
    )
    if inventory_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=inventory_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(
                evidence_gate,
                venue_gate,
                bounds_gate,
                capital_gate,
                capacity_gate,
                inventory_gate,
            ),
        )
    economics_gate = ActivationGate(
        "adjacent_cycle_economics",
        (
            ActivationGateOutcome.PASSED
            if all(item.positive for item in evaluation.cycle_economics)
            else ActivationGateOutcome.FAILED
        ),
        (
            "adjacent_cycles_are_strictly_positive"
            if all(item.positive for item in evaluation.cycle_economics)
            else "adjacent_cycle_not_positive_after_fees_rounding_allowance_and_margin"
        ),
    )
    if economics_gate.outcome is ActivationGateOutcome.FAILED:
        return _rejected(
            decision_state=decision.state,
            reason=economics_gate.reason,
            bootstrap_evidence=bootstrap_evidence,
            admission_context=context,
            principal_feasibility=principal_feasibility,
            post_only_retry_policy=post_only_retry_policy,
            rule_fee_contract=rule_fee_contract,
            gates=(
                evidence_gate,
                venue_gate,
                bounds_gate,
                capital_gate,
                capacity_gate,
                inventory_gate,
                economics_gate,
            ),
        )
    assessment = PlanAdmissionAssessment(
        schema_version="plan-admission-assessment/v1",
        capital_envelope=configuration.maximum_quote_capital,
        still_effective_quote_commitment=context.still_effective_quote_commitment,
        proposed_quote_commitment=_exact(
            buy_principal + gross_bootstrap * activation_price.decimal,
            "quote_quantity",
        ),
        bootstrap_quote_commitment=_exact(
            gross_bootstrap * activation_price.decimal,
            "quote_quantity",
        ),
        total_quote_commitment=_exact(planned_quote, "quote_quantity"),
        fee_reserve=configuration.fee_reserve,
        still_effective_inventory_commitment=context.still_effective_inventory_commitment,
        additional_bootstrap_inventory=_exact(gross_bootstrap, "base_quantity"),
        maximum_planned_inventory=maximum_inventory,
        total_worst_case_inventory=_exact(
            context.still_effective_inventory_commitment.decimal + maximum_inventory.decimal,
            "base_quantity",
        ),
        still_effective_order_count=context.still_effective_order_count,
        proposed_order_count=len(obligations),
        total_order_count=(
            context.still_effective_order_count + venue_rules.foreign_open_orders + len(obligations)
        ),
        venue_order_capacity=venue_rules.max_open_orders,
        foreign_open_orders=venue_rules.foreign_open_orders,
    )
    plan = DerivedGridPlan(
        schema_version="grid-plan/v2",
        lower=_exact(lower, "price"),
        upper=_exact(upper, "price"),
        reference_price=observation.reference_price,
        unquantized_rungs=tuple(_exact(value, "price") for value in unquantized),
        rungs=tuple(quantized_rungs),
        fixed_quote_principal=configuration.fixed_quote_principal,
        obligations=tuple(obligations),
        allocation_assumptions=AllocationAssumptions(
            quote_allocation=_exact(
                buy_principal + gross_bootstrap * activation_price.decimal,
                "quote_quantity",
            ),
            base_allocation=_exact(Decimal("0"), "base_quantity"),
            fee_reserve=configuration.fee_reserve,
        ),
        derivation_semantics=(
            f"adaptive-initial-obligation-backed-{configuration.spacing.value.lower()}/v2"
        ),
        activation_price=activation_price,
        bootstrap_obligation=bootstrap_obligation,
        maximum_planned_inventory=(
            _exact(
                context.still_effective_inventory_commitment.decimal + maximum_inventory.decimal,
                "base_quantity",
            )
            if isinstance(context, _ReservedAdmission)
            else maximum_inventory
        ),
    )
    epoch = GridPlanEpoch.derive(
        configuration=configuration,
        observation=observation,
        decision=decision,
        predecessor_epoch_id=None,
        derivation_causation_id=derivation_causation_id,
        venue_rules=venue_rules,
        plan=plan,
    )
    bootstrap_required = "SELL" in initial_roles
    bootstrap_complete = not bootstrap_required or (
        bootstrap_evidence.complete
        and bootstrap_evidence.net_base_confirmed.decimal
        >= bootstrap_obligation.net_base_required.decimal
    )
    bootstrap_gate = ActivationGate(
        "bootstrap_inventory_complete",
        (ActivationGateOutcome.PASSED if bootstrap_complete else ActivationGateOutcome.BLOCKED),
        (
            "no_initial_sell_orders_require_bootstrap_inventory"
            if not bootstrap_required
            else "required_backing_inventory_confirmed"
            if bootstrap_complete
            else "required_backing_inventory_not_confirmed"
        ),
    )
    return InitialEpochActivation(
        schema_version="initial-epoch-activation/v1",
        lifecycle=(
            ActivationLifecycle.ACTIVE if bootstrap_complete else ActivationLifecycle.BOOTSTRAPPING
        ),
        decision_state=decision.state,
        gates=(
            evidence_gate,
            venue_gate,
            bounds_gate,
            capital_gate,
            capacity_gate,
            inventory_gate,
            economics_gate,
            bootstrap_gate,
        ),
        admission_context=context,
        admission_assessment=assessment,
        adjacent_cycle_economics=evaluation.cycle_economics,
        principal_feasibility=principal_feasibility,
        post_only_retry_policy=post_only_retry_policy,
        rule_fee_contract=rule_fee_contract,
        derived_width=_exact(width, "ratio"),
        epoch=epoch,
        bootstrap_obligation=bootstrap_obligation,
        maximum_planned_inventory=plan.maximum_planned_inventory,
        bootstrap_evidence=bootstrap_evidence,
        ladder_placement_allowed=bootstrap_complete,
    )


def derive_initial_epoch_with_economic_diagnostic(
    *,
    configuration: StrategyConfiguration,
    observation: AdaptationObservation,
    decision_time: DomainTime,
    activation_price: ExactDecimal,
    derivation_causation_id: str,
    venue_rules: VenueRuleEvidence,
    bootstrap_evidence: BootstrapEvidence,
    admission_context: PlanAdmissionContext | None = None,
    initial_roles: tuple[str, ...] = ("BUY", "SELL"),
) -> tuple[InitialEpochActivation, InitialEpochEconomicDiagnostic | None]:
    """Return the ordinary activation and exact operands from its canonical plan evaluation.

    The diagnostic is observational: it is emitted from the same principal
    evaluation that gates activation and cannot change the resulting plan or
    lifecycle.
    """
    diagnostics: list[InitialEpochEconomicDiagnostic] = []
    activation = _derive_initial_epoch(
        configuration=configuration,
        observation=observation,
        decision_time=decision_time,
        activation_price=activation_price,
        derivation_causation_id=derivation_causation_id,
        venue_rules=venue_rules,
        bootstrap_evidence=bootstrap_evidence,
        admission_context=admission_context,
        initial_roles=initial_roles,
        economic_diagnostic_sink=diagnostics.append,
    )
    return activation, diagnostics[0] if diagnostics else None


def derive_initial_epoch(
    *,
    configuration: StrategyConfiguration,
    observation: AdaptationObservation,
    decision_time: DomainTime,
    activation_price: ExactDecimal,
    derivation_causation_id: str,
    venue_rules: VenueRuleEvidence,
    bootstrap_evidence: BootstrapEvidence,
    admission_context: PlanAdmissionContext | None = None,
    initial_roles: tuple[str, ...] = ("BUY", "SELL"),
) -> InitialEpochActivation:
    """Derive a canonical plan using the established activation API."""
    return _derive_initial_epoch(
        configuration=configuration,
        observation=observation,
        decision_time=decision_time,
        activation_price=activation_price,
        derivation_causation_id=derivation_causation_id,
        venue_rules=venue_rules,
        bootstrap_evidence=bootstrap_evidence,
        admission_context=admission_context,
        initial_roles=initial_roles,
    )
