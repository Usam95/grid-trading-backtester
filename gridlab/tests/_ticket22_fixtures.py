"""Shared, non-collected fixture builders for the Ticket 22 test modules.

Mirrors the exact seed/adaptation-item construction patterns already
established in `test_ticket21_online_runtime.py` so the operator-command
tests below exercise the real canonical/runtime types rather than shape-only
doubles. Intentionally not named `test_*` so pytest does not collect it as a
test module in its own right.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from gridlab.api.canonical_translation import characterize_legacy_backtest
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState, EvidenceQuality, PriorDecisionEvidence
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.initial_epoch import (
    BootstrapEvidence,
    PlanAdmissionContext,
    derive_initial_epoch,
)
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.safety import (
    CapitalCommitmentFacts,
    ClockEvidence,
    EvidenceClass,
    EvidenceCondition,
    FreshnessEvidence,
    LifecycleFacts,
    LossFacts,
    RangeCondition,
    SafetyRecoveryFacts,
    SymbolCondition,
    VenueConditionEvidence,
    evaluate_safety_posture,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import IngressCapacityPolicy, RuntimeSeed, SQLiteModeIsolatedRuntime, make_adaptation_ingress_item

UTC = timezone.utc
BOUNDARY = datetime(2025, 1, 2, 8, 0, tzinfo=UTC)


def exact(value: str, kind: str = "quote_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def active_fixture():
    legacy = characterize_legacy_backtest(
        symbol="BTCEUR",
        decision_time=DomainTime(datetime(2025, 1, 2, 0, 0, tzinfo=UTC)),
        quality=EvidenceQuality.ADMITTED,
    )
    active = derive_initial_epoch(
        configuration=legacy.configuration,
        observation=legacy.observation,
        decision_time=legacy.event.received_time,
        activation_price=legacy.observation.reference_price,
        derivation_causation_id=legacy.event.event_id,
        venue_rules=legacy.epoch.venue_rules,
        bootstrap_evidence=BootstrapEvidence.incomplete(),
    )
    assert active.epoch is not None
    return replace(legacy, epoch=active.epoch)


def safety(*, clock: ClockEvidence | None = None) -> object:
    decision_time = DomainTime(BOUNDARY)
    freshness = tuple(
        FreshnessEvidence(
            schema_version="freshness-evidence/v1",
            evidence_class=evidence_class,
            condition=EvidenceCondition.HEALTHY,
            observed_at=DomainTime(BOUNDARY - timedelta(seconds=1)),
            evidence_id=f"sha256:{evidence_class.value[0].lower() * 64}",
        )
        for evidence_class in EvidenceClass
    )
    return evaluate_safety_posture(
        decision_time=decision_time,
        capital=CapitalCommitmentFacts(
            schema_version="capital-commitment-facts/v1",
            allocation_fingerprint="sha256:" + "1" * 64,
            epoch_id="sha256:" + "2" * 64,
            capital_envelope=exact("250"),
            committed_principal=exact("40"),
            fee_reserve=exact("5"),
            projected_obligation_fees=exact("1"),
            projected_terminal_fees=exact("1"),
            exposure_increasing_buy_principals=(exact("20"),),
            effective_managed_orders=4,
            foreign_open_orders=0,
            authenticated_order_limit=100,
            current_inventory=exact("0.60000000", "base_quantity"),
            pending_buy_inventory=exact("0.00000000", "base_quantity"),
            transition_bootstrap_inventory=exact("0.00000000", "base_quantity"),
            proposed_maximum_inventory=exact("0.80000000", "base_quantity"),
            maximum_planned_inventory=exact("0.80000000", "base_quantity"),
        ),
        loss=LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=exact("250"),
            risk_day_baseline=exact("250"),
            run_high_water_mark=exact("250"),
            conservative_liquidation_equity=exact("249"),
            prior_daily_loss_latched=False,
            prior_run_drawdown_latched=False,
            guardrail_recovery_approved=False,
            global_stop_latched=False,
        ),
        freshness=freshness,
        clock=clock
        or ClockEvidence(
            schema_version="clock-evidence/v1",
            condition=EvidenceCondition.HEALTHY,
            request_sent_at=DomainTime(BOUNDARY - timedelta(milliseconds=100)),
            response_received_at=decision_time,
            venue_time=DomainTime(BOUNDARY - timedelta(milliseconds=50)),
            scheduling_delay=exact("0.025000", "duration_seconds"),
            authenticated_timestamp_rejected=False,
            evidence_id="sha256:" + "c" * 64,
        ),
        lifecycle=LifecycleFacts(
            schema_version="lifecycle-facts/v1",
            grid_lifecycle="ACTIVE",
            adaptation_state=active_fixture().epoch.decision.state,
            epoch_transition_state="IDLE",
            runtime_lifecycle="OPERATING",
            reconciliation_state="RECONCILED",
        ),
        recovery=SafetyRecoveryFacts(
            schema_version="safety-recovery-facts/v1",
            prior_frozen_latched=False,
            frozen_recovery_approved=False,
        ),
        range_condition=RangeCondition.IN_RANGE,
        recovery_obligations=(),
        venue=VenueConditionEvidence(
            schema_version="venue-condition-evidence/v1",
            condition=SymbolCondition.TRADING,
            observed_at=decision_time,
            evidence_id="sha256:" + "d" * 64,
            source="canonical-fixture",
            wind_down_deadline=None,
        ),
        prior_global_stop_latched=False,
    )


def inventory_basis() -> InventoryBasis:
    return InventoryBasis(
        basis_id="sha256:" + "3" * 64,
        source="canonical-reconciliation",
        base_asset="BTC",
        quantity=exact("0.60000000", "base_quantity"),
        authoritative=True,
        reconciled_at=DomainTime(BOUNDARY),
    )


def runtime_seed(*, environment: str = "fake", run_id: str | None = None) -> RuntimeSeed:
    active = active_fixture()
    return RuntimeSeed(
        schema_version="mode-isolated-runtime-seed/v1",
        run_id=run_id or content_identity("ticket-22-runtime/v1", {"symbol": "BTCEUR"}),
        environment=environment,
        active_epoch=active.epoch,
        active_epoch_started_at=DomainTime(BOUNDARY - timedelta(hours=8)),
        last_transition_completed_at=DomainTime(BOUNDARY - timedelta(hours=12)),
        transitions_in_current_day=0,
        venue_rules=replace(
            active.epoch.venue_rules,
            observed_at=DomainTime(BOUNDARY),
            foreign_open_orders=0,
        ),
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        admission_context=PlanAdmissionContext(
            schema_version="plan-admission-context/v1",
            still_effective_quote_commitment=exact("40"),
            still_effective_inventory_commitment=exact("0.00000000", "base_quantity"),
            still_effective_order_count=2,
        ),
        safety=safety(),
        inventory_basis=inventory_basis(),
        old_orders=(),
        late_fill_postings=(),
        request_submitted=True,
        cancellation_submitted=True,
        reconciliation_complete=True,
        activation_committed=False,
        replacement_order_ids=(),
        grid_lifecycle="ACTIVE",
    )


def ingress_policy(**changes: object) -> IngressCapacityPolicy:
    payload = {
        "schema_version": "runtime-ingress-capacity-policy/v1",
        "max_items": 8,
        "max_bytes": 200_000,
        "max_oldest_age": timedelta(minutes=5),
        "max_persistence_latency": timedelta(seconds=30),
        "max_freshness": timedelta(seconds=30),
        "min_disk_headroom_bytes": 1,
    }
    payload.update(changes)
    return IngressCapacityPolicy(**payload)


def adaptation_item(
    *,
    event_time: datetime = BOUNDARY,
    trend: str = "0.0000",
    volatility: str = "0.0300",
) -> object:
    active = active_fixture()
    decision_time = DomainTime(event_time)
    observation = replace(
        active.observation,
        event_time=decision_time,
        window_start=DomainTime(event_time - timedelta(hours=24)),
        window_end=decision_time,
        trend=ExactDecimal.parse(trend, kind="ratio"),
        volatility=ExactDecimal.parse(volatility, kind="ratio"),
        prior_decision=PriorDecisionEvidence(
            state=active.epoch.decision.state,
            decision_id=active.epoch.decision.decision_id,
            decision_time=DomainTime(event_time - timedelta(hours=7)),
        ),
        confirmations=tuple(
            replace(
                confirmation,
                state=AdaptationState.RANGE_HIGH_VOLATILITY,
                decision_time=DomainTime(event_time - timedelta(minutes=3 - index)),
            )
            for index, confirmation in enumerate(active.observation.confirmations, start=1)
        ),
    )
    event = CanonicalEvent.create(
        schema=observation.schema_version,
        source=observation.source,
        source_event_key=observation.observation_id,
        source_sequence=observation.sequence_end,
        event_time=observation.event_time,
        received_time=DomainTime(event_time + timedelta(seconds=1)),
        correlation_id=f"ticket-22:{observation.observation_id}",
        causation_id=None,
        payload={
            "observation_id": observation.observation_id,
            "trend": observation.trend,
            "volatility": observation.volatility,
            "reference_price": observation.reference_price,
        },
    )
    return make_adaptation_ingress_item(event, observation)


def runtime(tmp_path, *, environment: str = "fake", run_id: str | None = None, **policy_changes: object) -> SQLiteModeIsolatedRuntime:
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket22-runtime.db",
        seed=runtime_seed(environment=environment, run_id=run_id),
        ingress_policy=ingress_policy(**policy_changes),
    )
