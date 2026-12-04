from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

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
from gridlab.runtime import (
    BackpressureConsequence,
    CommandAcknowledgement,
    CommandIntentKind,
    CommandLifecycle,
    DecisionReadiness,
    DeterministicFakeVenueAdapter,
    FakeVenuePlan,
    IngressCapacityPolicy,
    RuntimeCrashBoundary,
    RuntimePhase,
    RuntimeProjection,
    RuntimeSeed,
    SQLiteModeIsolatedRuntime,
    VenueOrderState,
    make_adaptation_ingress_item,
)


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


def safety() -> object:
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
        clock=ClockEvidence(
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


def runtime_seed() -> RuntimeSeed:
    active = active_fixture()
    return RuntimeSeed(
        schema_version="mode-isolated-runtime-seed/v1",
        run_id=content_identity("ticket-21-runtime/v1", {"symbol": "BTCEUR"}),
        environment="fake",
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
        correlation_id=f"ticket-21:{observation.observation_id}",
        causation_id=None,
        payload={
            "observation_id": observation.observation_id,
            "trend": observation.trend,
            "volatility": observation.volatility,
            "reference_price": observation.reference_price,
        },
    )
    return make_adaptation_ingress_item(event, observation)


def runtime(tmp_path, **policy_changes: object) -> SQLiteModeIsolatedRuntime:
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket21-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(**policy_changes),
    )


def test_persisted_v1_active_epoch_reopens_frozen_pending_reconciliation(tmp_path) -> None:
    legacy = characterize_legacy_backtest(
        symbol="BTCEUR",
        decision_time=DomainTime(datetime(2025, 1, 2, 0, 0, tzinfo=UTC)),
        quality=EvidenceQuality.ADMITTED,
    )
    seed = replace(
        runtime_seed(),
        active_epoch=legacy.epoch,
        venue_rules=replace(
            legacy.epoch.venue_rules,
            observed_at=DomainTime(BOUNDARY),
            foreign_open_orders=0,
        ),
    )
    path = tmp_path / "legacy-v1-runtime.db"
    store = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
    )

    historical_initial = RuntimeProjection.initial(seed)
    first = store.projection()
    assert historical_initial.runtime_phase is RuntimePhase.OPERATING
    assert historical_initial.dispatch_interlock_active is False
    assert first.runtime_phase is RuntimePhase.FROZEN_READY
    assert first.decision_readiness is DecisionReadiness.FROZEN_STARTUP
    assert first.dispatch_interlock_active is True
    original_seed_id = seed.seed_id

    with sqlite3.connect(path) as connection:
        row = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()
        initial_payload = json.loads(row[0])
        assert initial_payload["runtime_phase"] == RuntimePhase.OPERATING.value
        assert initial_payload["replay_fingerprint"] == historical_initial.fingerprint
        initial_snapshot_json = row[0]
        old_seed_id = connection.execute(
            "SELECT seed_id FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()[0]
    assert old_seed_id == original_seed_id

    admitted = store.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert admitted.admitted is True
    processed = store.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert processed is not None
    assert processed.projection.runtime_phase is RuntimePhase.FROZEN_READY
    assert processed.projection.dispatch_interlock_active is True
    assert store.projection().processing_sequence == 1
    assert store.rebuild_projection() == store.projection()

    reopened_store = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
    )
    reopened = reopened_store.projection()
    assert reopened.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.decision_readiness is DecisionReadiness.FROZEN_STARTUP
    assert reopened.dispatch_interlock_active is True
    assert reopened_store.rebuild_projection() == reopened
    adapter = DeterministicFakeVenueAdapter()
    assert reopened_store.dispatch_next(
        adapter,
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    ) is None
    assert adapter.dispatch_count == 0
    assert seed.seed_id == original_seed_id
    with sqlite3.connect(path) as connection:
        snapshot_after_reopen = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()[0]
        seed_id_after_reopen = connection.execute(
            "SELECT seed_id FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()[0]
        journal_count = connection.execute(
            "SELECT COUNT(*) FROM runtime_journal"
        ).fetchone()[0]
    assert snapshot_after_reopen != initial_snapshot_json
    assert seed_id_after_reopen == old_seed_id
    assert journal_count == 1


def test_transport_callbacks_only_admit_inputs_and_do_not_mutate_authoritative_state_directly(
    tmp_path,
) -> None:
    isolated = runtime(tmp_path)
    item = adaptation_item()

    receipt = isolated.admit_transport_observation(
        item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    assert receipt.admitted is True
    assert isolated.projection().processing_sequence == 0
    assert isolated.command_states() == ()
    assert len(isolated.pending_ingress()) == 1

    entry = isolated.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )

    assert entry is not None
    assert isolated.projection().processing_sequence == 1
    assert len(isolated.command_states()) == 1
    assert isolated.pending_ingress() == ()


def test_bounded_admission_measures_backpressure_and_exposes_explicit_consequences(tmp_path) -> None:
    gap_runtime = runtime(tmp_path / "gap", max_items=1)
    first = adaptation_item()
    first_receipt = gap_runtime.admit_transport_observation(
        first,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    second_receipt = gap_runtime.admit_transport_observation(
        adaptation_item(event_time=BOUNDARY + timedelta(minutes=1)),
        committed_at=DomainTime(BOUNDARY + timedelta(minutes=1, seconds=2)),
    )

    assert first_receipt.backpressure.pending_items == 1
    assert first_receipt.backpressure.pending_bytes > 0
    assert first_receipt.backpressure.persistence_latency == timedelta(seconds=1)
    assert first_receipt.backpressure.freshness == timedelta(seconds=2)
    assert first_receipt.backpressure.disk_headroom_bytes > 0
    assert second_receipt.admitted is False
    assert second_receipt.backpressure.consequence is BackpressureConsequence.DECLARE_GAP
    assert len(gap_runtime.pending_ingress()) == 1

    freeze_runtime = runtime(
        tmp_path / "freeze",
        max_freshness=timedelta(seconds=5),
        max_persistence_latency=timedelta(seconds=5),
    )
    stale_receipt = freeze_runtime.admit_transport_observation(
        adaptation_item(event_time=BOUNDARY - timedelta(minutes=1)),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    assert stale_receipt.admitted is False
    assert stale_receipt.backpressure.consequence is BackpressureConsequence.FREEZE_RUNTIME
    assert stale_receipt.backpressure.freshness >= timedelta(minutes=1)
    assert stale_receipt.backpressure.persistence_latency >= timedelta(minutes=1)


@pytest.mark.parametrize(
    "boundary",
    (
        RuntimeCrashBoundary.CONSEQUENCE_COMPUTED,
        RuntimeCrashBoundary.PROJECTION_UPDATED,
        RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN,
    ),
)
def test_processing_transaction_commits_input_projection_and_outbox_atomically(
    tmp_path,
    boundary: RuntimeCrashBoundary,
) -> None:
    isolated = runtime(tmp_path / boundary.value)
    item = adaptation_item()
    isolated.admit_transport_observation(
        item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    with pytest.raises(RuntimeError, match=boundary.value):
        isolated.process_next(
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            crash_after=boundary,
        )

    assert isolated.projection().processing_sequence == 0
    assert isolated.command_states() == ()
    assert len(isolated.pending_ingress()) == 1

    recovered = isolated.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )

    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.processing_sequence == 1
    assert len(recovered.command_states) == 1
    assert recovered.command_states[0].lifecycle is CommandLifecycle.COMMITTED
    assert isolated.rebuild_projection() == recovered


def test_commands_have_durable_managed_identities_and_lifecycles_independent_of_venue_state(
    tmp_path,
) -> None:
    isolated = runtime(tmp_path)
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    command = isolated.command_states()[0]

    assert command.command_id != command.managed_order_id
    assert command.intent.command_kind is CommandIntentKind.BOOTSTRAP_BUY
    assert command.lifecycle is CommandLifecycle.DISPATCH_READY

    adapter = DeterministicFakeVenueAdapter(
        {
            CommandIntentKind.BOOTSTRAP_BUY: FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="accepted_open_by_fake_venue",
            )
        }
    )
    acknowledgement = isolated.dispatch_next(
        adapter,
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )
    assert acknowledgement is not None
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.DISPATCHING

    isolated.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )
    isolated.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )
    acknowledged = isolated.command_states()[0]

    assert acknowledged.lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED
    assert acknowledged.venue_order_state is VenueOrderState.OPEN
    assert acknowledged.venue_order_id is not None


def test_runtime_lifecycle_remains_distinct_from_grid_lifecycle_safety_and_readiness(
    tmp_path,
) -> None:
    isolated = runtime(tmp_path)
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )

    operating = isolated.projection()
    frozen = isolated.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=4)))

    assert operating.runtime_phase is RuntimePhase.OPERATING
    assert operating.grid_lifecycle == "ACTIVE"
    assert operating.safety_posture.value == "NORMAL"
    assert operating.decision_readiness is DecisionReadiness.WAITING_COMMAND
    assert frozen.runtime_phase is RuntimePhase.FROZEN_READY
    assert frozen.grid_lifecycle == "ACTIVE"
    assert frozen.safety_posture.value == "NORMAL"
    assert frozen.decision_readiness is DecisionReadiness.FROZEN_STARTUP


@pytest.mark.parametrize(
    ("boundary", "expected_lifecycle"),
    (
        (RuntimeCrashBoundary.INPUT_ADMITTED, CommandLifecycle.COMMITTED),
        (RuntimeCrashBoundary.CONSEQUENCE_COMPUTED, CommandLifecycle.COMMITTED),
        (RuntimeCrashBoundary.PROJECTION_UPDATED, CommandLifecycle.COMMITTED),
        (RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN, CommandLifecycle.COMMITTED),
        (RuntimeCrashBoundary.DISPATCH_ATTEMPTED, CommandLifecycle.OUTCOME_UNKNOWN),
        (RuntimeCrashBoundary.DISPATCH_ACKNOWLEDGED, CommandLifecycle.CONFIRMED_ACCEPTED),
    ),
)
def test_crash_recovery_replays_exactly_reconstructs_ambiguity_and_stops_frozen_ready(
    tmp_path,
    boundary: RuntimeCrashBoundary,
    expected_lifecycle: CommandLifecycle,
) -> None:
    isolated = runtime(tmp_path / boundary.value)
    adapter = DeterministicFakeVenueAdapter()
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    if boundary is RuntimeCrashBoundary.INPUT_ADMITTED:
        pass
    elif boundary in {
        RuntimeCrashBoundary.CONSEQUENCE_COMPUTED,
        RuntimeCrashBoundary.PROJECTION_UPDATED,
        RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN,
    }:
        with pytest.raises(RuntimeError, match=boundary.value):
            isolated.process_next(
                committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
                crash_after=boundary,
            )
    else:
        isolated.process_next(
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
        if boundary is RuntimeCrashBoundary.DISPATCH_ATTEMPTED:
            with pytest.raises(RuntimeError, match=boundary.value):
                isolated.dispatch_next(
                    adapter,
                    dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
                    crash_after=boundary,
                )
        else:
            acknowledgement = isolated.dispatch_next(
                adapter,
                dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
            )
            assert acknowledgement is not None
            isolated.admit_transport_observation(
                acknowledgement,
                committed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
            )

    recovered = isolated.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )
    rebuilt = isolated.rebuild_projection()

    assert recovered == rebuilt
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert all(command.lifecycle is not CommandLifecycle.DISPATCHING for command in recovered.command_states)
    assert len(recovered.command_states) == 1
    assert recovered.command_states[0].lifecycle is expected_lifecycle
    if boundary in {
        RuntimeCrashBoundary.INPUT_ADMITTED,
        RuntimeCrashBoundary.CONSEQUENCE_COMPUTED,
        RuntimeCrashBoundary.PROJECTION_UPDATED,
        RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN,
    }:
        assert adapter.dispatch_count == 0
    elif boundary is RuntimeCrashBoundary.DISPATCH_ATTEMPTED:
        assert adapter.dispatch_count == 0
        assert recovered.command_states[0].venue_order_state is VenueOrderState.UNKNOWN
    else:
        assert adapter.dispatch_count == 1
        assert recovered.command_states[0].venue_order_id is not None
